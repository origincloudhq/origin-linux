#!/usr/bin/env python3
"""Pin the newest packages for the kubernetes flavor in versions.lock.

    update-lock.py

For every minor in `versions`: the newest kubelet, kubeadm, kubectl,
cri-tools and kubernetes-cni in that minor's pkgs.k8s.io repository; for all
of them: the newest containerd.io 2.x in Docker's repository. Also refreshes
the two repository keyrings in mkosi.extra/ when the publisher re-signed the
same key (a new expiry date): each keyring holds only the pinned key, and the
script fails if the publisher's key file holds any other key: a new key is a
decision for a person, not for the scheduled workflow.

Run by scripts/update-pins.sh. Needs python3, dpkg and gpg.
"""

import functools
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCK = HERE / "versions.lock"
KEYRINGS = HERE / "mkosi.extra/usr/share/keyrings"

KUBERNETES = "https://pkgs.k8s.io/core:/stable:/v{minor}/deb"
KUBERNETES_PACKAGES = ["kubelet", "kubeadm", "kubectl", "cri-tools", "kubernetes-cni"]
DOCKER = "https://download.docker.com/linux/debian"
CONTAINERD_MAJOR = "2."

KEYS = {
    "kubernetes-archive-keyring.gpg": (
        KUBERNETES + "/Release.key",
        "DE15B14486CD377B9E876E1A234654DA9A296436",
    ),
    "docker-archive-keyring.gpg": (DOCKER + "/gpg", "9DC858229FC7DD38854AE2D88D81803C0EBFCD88"),
}


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


def stanzas(index: str) -> list[dict[str, str]]:
    result = []
    for block in index.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if line and not line[0].isspace() and ":" in line:
                key, value = line.split(":", 1)
                fields[key] = value.strip()
        if fields:
            result.append(fields)
    return result


def compare(a: str, b: str) -> int:
    if a == b:
        return 0
    # 0: a < b, 1: not; anything else is dpkg's error, such as an invalid
    # version, which must not win.
    code = subprocess.run(["dpkg", "--compare-versions", a, "lt", b], check=False).returncode
    if code not in (0, 1):
        sys.exit(f"dpkg cannot compare the versions {a!r} and {b!r}")
    return -1 if code == 0 else 1


def newest(index: list[dict[str, str]], package: str, prefix: str = "") -> str:
    versions = [
        s["Version"]
        for s in index
        if s.get("Package") == package
        and s.get("Architecture") in ("amd64", "all")
        and s["Version"].startswith(prefix)
    ]
    if not versions:
        sys.exit(f"no {package} {prefix}* found")
    return max(versions, key=functools.cmp_to_key(compare))


def minors() -> list[str]:
    result = []
    for line in (HERE / "versions").read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            result.append(line)
    return result


def gpg(args: list[str], home: str, data: bytes = b"") -> bytes:
    return subprocess.run(
        ["gpg", "--batch", "--quiet", "--no-autostart", *args],
        input=data,
        capture_output=True,
        check=True,
        env={**os.environ, "GNUPGHOME": home},
    ).stdout


def verified_keyring(published: bytes, fingerprint: str, source: str) -> bytes:
    """The keyring of the one key `fingerprint` from `published` (armored or
    binary OpenPGP data), or exit if `published` holds any other primary key:
    the result is the image's Signed-By keyring, so it trusts what it holds."""
    with tempfile.TemporaryDirectory() as home:
        try:
            gpg(["--import"], home, published)
        except subprocess.CalledProcessError as e:
            sys.exit(f"{source}: gpg cannot import the key: {e.stderr.decode().strip()}")
        listing = gpg(["--with-colons", "--fingerprint", "--list-keys"], home).decode().splitlines()
        primaries = []
        for i, line in enumerate(listing):
            if line.startswith("pub:"):
                fpr = next((f for f in listing[i + 1 :] if f.startswith("fpr:")), "")
                primaries.append(fpr.split(":")[9] if fpr else "?")
        if primaries != [fingerprint]:
            sys.exit(
                f"{source}: holds the keys {primaries or 'none'}, not only {fingerprint};"
                " check it and update KEYS"
            )
        return gpg(["--export", fingerprint], home)


def refresh_keys(minor: str) -> None:
    """Write each repository keyring anew from its publisher, once every one
    of them is verified."""
    keyrings = {}
    for name, (url, fingerprint) in KEYS.items():
        source = url.format(minor=minor)
        keyrings[name] = (source, verified_keyring(fetch(source), fingerprint, source))
    for name, (source, keyring) in keyrings.items():
        path = KEYRINGS / name
        if path.read_bytes() != keyring:
            path.write_bytes(keyring)
            print(f"{name}: refreshed from {source}", file=sys.stderr)


def main() -> None:
    lines = [f"* containerd.io {containerd()}"]
    for minor in minors():
        index = stanzas(fetch(KUBERNETES.format(minor=minor) + "/Packages").decode())
        for package in KUBERNETES_PACKAGES:
            prefix = f"{minor}." if package in ("kubelet", "kubeadm", "kubectl") else ""
            lines.append(f"{minor} {package} {newest(index, package, prefix)}")
    refresh_keys(minors()[-1])

    header = [line for line in LOCK.read_text().splitlines() if line.startswith("#") or not line.strip()]
    old = LOCK.read_text()
    new = "\n".join(header + lines) + "\n"
    if new != old:
        LOCK.write_text(new)
        print("versions.lock updated:", file=sys.stderr)
        for line in sorted(set(new.splitlines()) - set(old.splitlines())):
            print(f"  {line}", file=sys.stderr)


def containerd() -> str:
    index = stanzas(fetch(f"{DOCKER}/dists/trixie/stable/binary-amd64/Packages").decode())
    return newest(index, "containerd.io", CONTAINERD_MAJOR)


if __name__ == "__main__":
    main()
