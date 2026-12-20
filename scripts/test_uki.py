"""Tests of uki.py and of sbom.py's merge of several manifests."""

import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import uki  # noqa: E402


def cpio(names: list[str]) -> bytes:
    out = b""
    for i, name in enumerate(names + ["TRAILER!!!"]):
        data = b"" if name == "TRAILER!!!" else name.encode()
        fields = [i, 0o100644, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0]
        entry = b"070701" + b"".join(b"%08X" % f for f in fields) + name.encode() + b"\0"
        entry += b"\0" * (-len(entry) % 4) + data
        out += entry + b"\0" * (-len(entry) % 4)
    return out + b"\0" * (-len(out) % 512)


def pe(sections: dict[str, bytes]) -> bytes:
    header = bytearray(b"MZ" + b"\0" * 0x3A + struct.pack("<I", 0x40))
    header += b"PE\0\0" + struct.pack("<HHIIIHH", 0x8664, len(sections), 0, 0, 0, 0, 0)
    offset = 0x400
    table, body = b"", b""
    for name, data in sections.items():
        table += name.encode().ljust(8, b"\0") + struct.pack("<IIII", len(data), 0, len(data), offset + len(body))
        table += b"\0" * 16
        body += data
    header += table
    return bytes(header.ljust(offset, b"\0")) + body


class Uki(unittest.TestCase):
    def test_cmdline_and_plain_initrd(self):
        image = pe({".cmdline": b"roothash=ab console=ttyS0\n\0", ".initrd": cpio(["usr", "usr/lib/systemd/systemd"])})
        found = uki.sections(image)
        self.assertEqual(found[".cmdline"].rstrip(b"\0").decode().strip(), "roothash=ab console=ttyS0")
        self.assertEqual(uki.cpio_paths(found[".initrd"]), ["usr", "usr/lib/systemd/systemd"])

    @unittest.skipUnless(shutil.which("zstd"), "needs zstd")
    def test_initrds_one_plain_one_compressed(self):
        packed = subprocess.run(["zstd", "-q", "-c"], input=cpio(["usr/bin/kmod"]), stdout=subprocess.PIPE,
                                check=True).stdout
        paths = uki.cpio_paths(cpio(["init"]) + packed + b"\0" * 7)
        self.assertEqual(paths, ["init", "usr/bin/kmod"])


class SbomMerge(unittest.TestCase):
    def test_packages_of_several_manifests_each_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            def manifest(name, packages):
                path = Path(tmp) / name
                path.write_text(json.dumps({"packages": [
                    {"type": "deb", "name": n, "version": "1", "architecture": "amd64"} for n in packages]}))
                return str(path)
            out = subprocess.run(
                [sys.executable, HERE / "sbom.py", "generate", "--name", "x", "--snapshot", "s", "--epoch", "0",
                 manifest("a", ["systemd", "udev"]), manifest("b", ["systemd", "kmod"])],
                stdout=subprocess.PIPE, check=True, text=True).stdout
            names = sorted(p["name"] for p in json.loads(out)["packages"] if p["name"] != "x")
            self.assertEqual(names, ["kmod", "systemd", "udev"])


if __name__ == "__main__":
    unittest.main()
