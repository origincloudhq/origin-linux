#!/usr/bin/env python3
"""What boot-test.py serves to the instance: a registry with one small image,
and a stub of the metadata service.

Both listen on the host's loopback only. The instance reaches the registry
through QEMU's user network, whose gateway address is the host, and the
metadata stub at 169.254.169.254:80 through its primary network card: QEMU
runs this file for each connection there (guestfwd=...-cmd:), and

    boot_services.py relay PORT

passes the connection (its stdin and stdout are one socket) on to the stub.

Needs openssl, for the registry's certificate, and a static busybox (Debian's
busybox-static), for the image.
"""

import contextlib
import gzip
import hashlib
import io
import json
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IMAGE_FAMILY = "//compute.origincloudapis.eu/imageFamilies/origin-linux-13-container"
# The first schema version with sidecars.
SCHEMA_VERSION = 2
REPOSITORY = "origin-boot-test"
TAG = "1"

MANIFEST = "application/vnd.oci.image.manifest.v1+json"
CONFIG = "application/vnd.oci.image.config.v1+json"
LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"

# The layers of the test's image. Mounting an image gets harder with their
# number: supervisor 0.2.0 started none of four or more.
LAYERS = 8


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def static_busybox() -> bytes:
    path = shutil.which("busybox")
    data = Path(path).read_bytes() if path else b""
    if not data or b"/ld-linux" in data:
        sys.exit("the boot test needs a static busybox (Debian's busybox-static)")
    return data


def layer_tar(files: dict[str, bytes]) -> bytes:
    """A layer with these files, each in a directory of the root."""
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w") as t:
        for name, data in files.items():
            directory = tarfile.TarInfo(name.split("/")[0])
            directory.type, directory.mode = tarfile.DIRTYPE, 0o755
            t.addfile(directory)
            file = tarfile.TarInfo(name)
            file.size, file.mode = len(data), 0o755
            t.addfile(file, io.BytesIO(data))
    return tar.getvalue()


class TestImage:
    """An OCI image of LAYERS layers: /bin/busybox in the bottom one, and in
    each a file of its own, /layers/<number>, by which the container can tell
    that it has them all."""

    def __init__(self, busybox: bytes) -> None:
        tars = [layer_tar({f"layers/{number}": b"", **({"bin/busybox": busybox} if number == 1 else {})})
                for number in range(1, LAYERS + 1)]
        layers = [gzip.compress(tar, mtime=0) for tar in tars]
        config = json.dumps({
            "architecture": "amd64", "os": "linux", "config": {},
            "rootfs": {"type": "layers", "diff_ids": [digest(tar) for tar in tars]},
        }).encode()
        self.manifest = json.dumps({
            "schemaVersion": 2, "mediaType": MANIFEST,
            "config": {"mediaType": CONFIG, "digest": digest(config), "size": len(config)},
            "layers": [{"mediaType": LAYER, "digest": digest(layer), "size": len(layer)} for layer in layers],
        }).encode()
        self.blobs = {digest(blob): blob for blob in (config, *layers)}


class Handler(BaseHTTPRequestHandler):
    """Answers with what the server's answer() returns, and keeps a log."""

    def respond(self) -> None:
        status, content_type, body = self.server.answer(self.command, self.path, self.headers)
        self.server.requests.append(f"{self.command} {self.path} -> {status}")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if status == 200 and content_type == MANIFEST:
            self.send_header("Docker-Content-Digest", digest(body))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_PUT = respond

    def log_message(self, *args: object) -> None:
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests: list[str] = []

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> None:
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request: object, client_address: object) -> None:
        # Such as a client that doesn't trust the certificate.
        self.requests.append(f"a connection failed: {sys.exc_info()[1]}")

    def answer(self, method: str, path: str, headers) -> tuple[int, str, bytes]:
        raise NotImplementedError


class Registry(Server):
    """A registry, over HTTPS only, with one image. Its certificate is for
    `address`, the one the instance knows the host by, and is made for this run;
    it is self-signed, so `ca` (PEM), which the instance has to trust, is the
    certificate itself."""

    def __init__(self, image: TestImage, address: str, work: Path) -> None:
        super().__init__()
        self.image = image
        self.name = f"{address}:{self.port}/{REPOSITORY}:{TAG}"
        cert, key = work / "registry.pem", work / "registry.key"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-days", "2", "-subj", "/CN=origin-linux boot test registry",
             "-addext", f"subjectAltName=IP:{address}", "-keyout", str(key), "-out", str(cert)],
            check=True, capture_output=True)
        self.ca = cert.read_bytes()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        # The handshake is the connection's thread's, not the accepting one's.
        self.socket = context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def answer(self, method: str, path: str, headers) -> tuple[int, str, bytes]:
        manifests, blobs = f"/v2/{REPOSITORY}/manifests/", f"/v2/{REPOSITORY}/blobs/"
        path = path.split("?", 1)[0]
        if method in ("GET", "HEAD"):
            if path == "/v2/":
                return 200, "application/json", b"{}"
            if path in (manifests + TAG, manifests + digest(self.image.manifest)):
                return 200, MANIFEST, self.image.manifest
            if path.startswith(blobs) and path.removeprefix(blobs) in self.image.blobs:
                return 200, "application/octet-stream", self.image.blobs[path.removeprefix(blobs)]
        return 404, "application/json", b'{"errors": []}'


class Metadata(Server):
    """The paths of the metadata service the image uses: a session token, and
    the image config and the network document, which only a token gets. There is
    no network document (404) while `network` is None."""

    def __init__(self, config: dict, network: dict | None = None) -> None:
        super().__init__()
        self.network = network
        self.body = json.dumps({"imageFamily": IMAGE_FAMILY, "schemaVersion": SCHEMA_VERSION, "config": config}).encode()
        self.tokens: set[str] = set()
        self.configs_served = 0

    def answer(self, method: str, path: str, headers) -> tuple[int, str, bytes]:
        if (method, path) == ("PUT", "/latest/api/token"):
            ttl = headers.get("X-Origincloud-Metadata-Token-TTL-Seconds", "")
            if not ttl.isdecimal() or not 1 <= int(ttl) <= 21600:
                return 400, "text/plain", b"bad TTL"
            token = secrets.token_urlsafe(32)
            self.tokens.add(token)
            return 200, "text/plain", token.encode()
        if (method, path) == ("GET", "/origin/v1/image-config"):
            if headers.get("X-Origincloud-Metadata-Token") not in self.tokens:
                return 401, "text/plain", b"no valid token"
            self.configs_served += 1
            return 200, "application/json", self.body
        if (method, path) == ("GET", "/origin/v1/network"):
            if headers.get("X-Origincloud-Metadata-Token") not in self.tokens:
                return 401, "text/plain", b"no valid token"
            if self.network is not None:
                return 200, "application/json", json.dumps(self.network).encode()
        return 404, "text/plain", b"not found"


def relay(connection: socket.socket, port: int) -> None:
    """Pass a connection on to a port of the loopback, both ways, until the
    server has closed it."""
    connection.setblocking(True)  # whatever QEMU left it at
    server = socket.create_connection(("127.0.0.1", port))

    def pass_on(source: socket.socket, target: socket.socket) -> None:
        # Either side may be gone. No traceback: QEMU has made stderr the
        # connection too.
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                target.sendall(data)

    threading.Thread(target=pass_on, args=(connection, server), daemon=True).start()
    pass_on(server, connection)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "relay":
        sys.exit(__doc__)
    relay(socket.socket(fileno=0), int(sys.argv[2]))
