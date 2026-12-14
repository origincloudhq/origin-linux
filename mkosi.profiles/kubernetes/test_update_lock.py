#!/usr/bin/env python3
"""Tests of update-lock.py's key and version checks.

    python3 -m unittest discover -s mkosi.profiles/kubernetes -p 'test_*.py'

Needs gpg and dpkg; makes throwaway keys, fetches nothing.
"""

import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("update_lock", HERE / "update-lock.py")
update_lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_lock)


class Keys:
    """Two throwaway signing keys, exported armored."""

    def __init__(self) -> None:
        self.home = tempfile.mkdtemp(prefix="gpg-")
        self.env = {**os.environ, "GNUPGHOME": self.home}
        self.fingerprints = [self._generate(f"test{i}@example.invalid") for i in (1, 2)]
        self.armored = [self._export(f) for f in self.fingerprints]

    def _gpg(self, *args: str) -> bytes:
        return subprocess.run(
            ["gpg", "--batch", "--quiet", *args], capture_output=True, check=True, env=self.env
        ).stdout

    def _generate(self, uid: str) -> str:
        self._gpg("--pinentry-mode", "loopback", "--passphrase", "", "--quick-gen-key", uid, "ed25519", "sign", "never")
        listing = self._gpg("--with-colons", "--fingerprint", "--list-keys", uid).decode()
        return next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))

    def _export(self, fingerprint: str) -> bytes:
        return self._gpg("--armor", "--export", fingerprint)

    def close(self) -> None:
        subprocess.run(["gpgconf", "--kill", "all"], env=self.env, check=False)
        shutil.rmtree(self.home, ignore_errors=True)


def primaries(keyring: bytes) -> list[str]:
    with tempfile.TemporaryDirectory() as home:
        shown = subprocess.run(
            ["gpg", "--batch", "--show-keys", "--with-colons"],
            input=keyring,
            capture_output=True,
            check=True,
            env={**os.environ, "GNUPGHOME": home},
        ).stdout.decode().splitlines()
    return [shown[i + 1].split(":")[9] for i, line in enumerate(shown) if line.startswith("pub:")]


class VerifiedKeyring(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.keys = Keys()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.keys.close()

    def test_the_pinned_key_alone(self) -> None:
        pinned = self.keys.fingerprints[0]
        keyring = update_lock.verified_keyring(self.keys.armored[0], pinned, "test")
        self.assertEqual(primaries(keyring), [pinned])

    def test_pinned_key_followed_by_another_fails(self) -> None:
        published = self.keys.armored[0] + self.keys.armored[1]
        with self.assertRaises(SystemExit):
            update_lock.verified_keyring(published, self.keys.fingerprints[0], "test")

    def test_another_key_followed_by_the_pinned_one_fails(self) -> None:
        published = self.keys.armored[1] + self.keys.armored[0]
        with self.assertRaises(SystemExit):
            update_lock.verified_keyring(published, self.keys.fingerprints[0], "test")

    def test_another_key_alone_fails(self) -> None:
        with self.assertRaises(SystemExit):
            update_lock.verified_keyring(self.keys.armored[1], self.keys.fingerprints[0], "test")

    def test_no_key_fails(self) -> None:
        with self.assertRaises(SystemExit):
            update_lock.verified_keyring(b"not a key\n", self.keys.fingerprints[0], "test")

    def test_refresh_writes_nothing_unless_every_key_verifies(self) -> None:
        good, other = self.keys.fingerprints
        published = {"https://good/key": self.keys.armored[0], "https://bad/key": self.keys.armored[1]}
        with tempfile.TemporaryDirectory() as keyrings:
            for name in ("a.gpg", "b.gpg"):
                Path(keyrings, name).write_bytes(b"old")
            keys = {"a.gpg": ("https://good/key", good), "b.gpg": ("https://bad/key", good)}
            with (
                mock.patch.object(update_lock, "KEYS", keys),
                mock.patch.object(update_lock, "KEYRINGS", Path(keyrings)),
                mock.patch.object(update_lock, "fetch", published.__getitem__),
                self.assertRaises(SystemExit),
            ):
                update_lock.refresh_keys("1.36")
            self.assertEqual(Path(keyrings, "a.gpg").read_bytes(), b"old")
            self.assertEqual(Path(keyrings, "b.gpg").read_bytes(), b"old")


class Compare(unittest.TestCase):
    def test_order(self) -> None:
        self.assertEqual(update_lock.compare("1.36.8-1.1", "1.36.10-1.1"), -1)
        self.assertEqual(update_lock.compare("1.36.10-1.1", "1.36.8-1.1"), 1)
        self.assertEqual(update_lock.compare("1.36.8-1.1", "1.36.8-1.1"), 0)

    def test_invalid_version_fails(self) -> None:
        with self.assertRaises(SystemExit):
            update_lock.compare("1.36.8-1.1", "not a version!")
        with self.assertRaises(SystemExit):
            update_lock.compare("not a version!", "1.36.8-1.1")


if __name__ == "__main__":
    unittest.main()
