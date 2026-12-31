"""Tests of what the boot test serves to the instance (boot_services.py)."""

import gzip
import http.client
import io
import json
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import boot_services as bs  # noqa: E402

TTL = "X-Origincloud-Metadata-Token-TTL-Seconds"
TOKEN = "X-Origincloud-Metadata-Token"


class MetadataTest(unittest.TestCase):
    def setUp(self) -> None:
        self.stub = bs.Metadata({"image": "registry.example/test:1"})
        self.stub.start()
        self.addCleanup(self.stub.server_close)
        self.addCleanup(self.stub.shutdown)

    def ask(self, method: str, path: str, headers: dict[str, str]) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.stub.port, timeout=10)
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()

    def test_the_config_needs_a_token(self) -> None:
        self.assertEqual(self.ask("GET", "/origin/v1/image-config", {})[0], 401)
        self.assertEqual(self.ask("GET", "/origin/v1/image-config", {TOKEN: "made-up"})[0], 401)
        self.assertEqual(self.stub.configs_served, 0)
        status, token = self.ask("PUT", "/latest/api/token", {TTL: "21600"})
        self.assertEqual(status, 200)
        status, body = self.ask("GET", "/origin/v1/image-config", {TOKEN: token.decode()})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {
            "imageFamily": "//compute.origincloudapis.eu/imageFamilies/origin-linux-13-container",
            "schemaVersion": 2, "config": {"image": "registry.example/test:1"}})
        self.assertEqual(self.stub.configs_served, 1)

    def test_the_network_document(self) -> None:
        token = self.ask("PUT", "/latest/api/token", {TTL: "60"})[1].decode()
        self.assertEqual(self.ask("GET", "/origin/v1/network", {TOKEN: token})[0], 404)
        self.stub.network = {"interfaces": []}
        self.assertEqual(self.ask("GET", "/origin/v1/network", {})[0], 401)
        self.assertEqual(self.ask("GET", "/origin/v1/network", {TOKEN: token}), (200, b'{"interfaces": []}'))

    def test_a_token_needs_a_ttl(self) -> None:
        self.assertEqual(self.ask("PUT", "/latest/api/token", {})[0], 400)

    def test_through_the_relay_as_qemu_runs_it(self) -> None:
        ours, theirs = socket.socketpair()
        with ours, subprocess.Popen(
            [sys.executable, str(HERE / "boot_services.py"), "relay", str(self.stub.port)],
            stdin=theirs, stdout=theirs,
        ):
            theirs.close()
            ours.settimeout(10)
            ours.sendall(b"GET /origin/v1/image-config HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            answer = b""
            while data := ours.recv(4096):
                answer += data
        self.assertRegex(answer, rb"^HTTP/1\.\d 401 ")


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class RegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            self.registry = bs.Registry(bs.TestImage(b"not really busybox"), "127.0.0.1", Path(work))
        self.registry.start()
        self.addCleanup(self.registry.server_close)
        self.addCleanup(self.registry.shutdown)
        self.url = f"https://127.0.0.1:{self.registry.port}/v2/{bs.REPOSITORY}"

    def get(self, path: str) -> tuple[bytes, http.client.HTTPMessage]:
        context = ssl.create_default_context(cadata=self.registry.ca.decode())
        with urllib.request.urlopen(self.url + path, context=context, timeout=10) as response:
            return response.read(), response.headers

    def test_the_image_can_be_pulled(self) -> None:
        manifest, headers = self.get("/manifests/1")
        self.assertEqual(headers["Docker-Content-Digest"], bs.digest(manifest))
        self.assertEqual(self.get("/manifests/" + bs.digest(manifest))[0], manifest)
        parsed = json.loads(manifest)
        for blob in [parsed["config"], *parsed["layers"]]:
            data = self.get("/blobs/" + blob["digest"])[0]
            self.assertEqual((bs.digest(data), len(data)), (blob["digest"], blob["size"]))

    def test_the_image_has_its_layers(self) -> None:
        manifest = json.loads(self.get("/manifests/1")[0])
        diff_ids = json.loads(self.get("/blobs/" + manifest["config"]["digest"])[0])["rootfs"]["diff_ids"]
        self.assertGreater(bs.LAYERS, 4)
        self.assertEqual(len(diff_ids), bs.LAYERS)
        files: list[str] = []
        for layer, diff_id in zip(manifest["layers"], diff_ids, strict=True):
            tar = gzip.decompress(self.get("/blobs/" + layer["digest"])[0])
            self.assertEqual(bs.digest(tar), diff_id)
            with tarfile.open(fileobj=io.BytesIO(tar)) as t:
                files += [member.name for member in t if member.isfile()]
        self.assertEqual(sorted(files), sorted(
            ["bin/busybox", *(f"layers/{number}" for number in range(1, bs.LAYERS + 1))]))

    def test_it_is_not_trusted_without_its_certificate(self) -> None:
        with self.assertRaises(urllib.error.URLError) as raised:
            urllib.request.urlopen(self.url + "/manifests/1", timeout=10)
        self.assertIsInstance(raised.exception.reason, ssl.SSLCertVerificationError)


if __name__ == "__main__":
    unittest.main()
