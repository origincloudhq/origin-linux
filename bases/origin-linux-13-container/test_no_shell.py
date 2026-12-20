"""Tests of mkosi.postinst.d/90-no-shell.py on a made-up root file system."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "mkosi.postinst.d" / "90-no-shell.py"

PACKAGES = {
    # name: (essential, depends, files)
    "base-files": (True, "", ["/bin", "/usr", "/usr/bin", "/etc"]),
    "coreutils": (True, "", ["/usr/bin/cat", "/usr/bin/false"]),
    "util-linux": (True, "", ["/usr/sbin/nologin", "/usr/bin/mount"]),
    "bash": (True, "base-files", ["/bin/bash", "/usr/share/doc/bash/copyright"]),
    "dash": (True, "", ["/usr/bin/dash", "/usr/bin/sh"]),
    "dpkg": (True, "tar", ["/usr/bin/dpkg", "/etc/dpkg/dpkg.cfg", "/etc/dpkg"]),
    "tar": (True, "", ["/usr/bin/tar"]),
    "perl-base": (True, "", ["/usr/bin/perl"]),
    "systemd": (False, "libsystemd0, mount", ["/usr/lib/systemd/systemd"]),
    "libsystemd0": (False, "", ["/usr/lib/libsystemd.so.0"]),
    "mount": (False, "util-linux", ["/usr/bin/umount"]),
    "linux-image-cloud": (False, "kmod, initramfs-tools | linux-initramfs-tool", ["/boot/vmlinuz"]),
    "kmod": (False, "", ["/usr/bin/kmod"]),
    "initramfs-tools": (False, "initramfs-tools-core", ["/usr/sbin/update-initramfs"]),
    "initramfs-tools-core": (False, "klibc-utils, kmod, cpio", ["/usr/share/initramfs-tools/init"]),
    "klibc-utils": (False, "", ["/usr/lib/klibc/bin/sh.shared"]),
    "cpio": (False, "", ["/usr/bin/cpio"]),
    "debconf": (False, "perl-base", ["/usr/bin/debconf", "/usr/sbin/dpkg-reconfigure"]),
    "containerd": (False, "debconf | debconf-2.0", ["/usr/bin/containerd"]),
    "xfsprogs": (False, "python3-dbus, python3:any, libinih1", ["/usr/sbin/xfs_scrub", "/usr/sbin/xfs_scrub_all"]),
    "libinih1": (False, "", ["/usr/lib/libinih.so.1"]),
    "python3": (False, "python3.13", ["/usr/bin/python3"]),
    "python3.13": (False, "", ["/usr/bin/python3.13"]),
    "python3-dbus": (False, "python3", ["/usr/lib/python3", "/usr/lib/python3/dist-packages",
                                       "/usr/lib/python3/dist-packages/dbus",
                                       "/usr/lib/python3/dist-packages/dbus/__init__.py"]),
}


class NoShell(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "root"
        root = self.root
        for d in ("usr/bin", "usr/sbin", "usr/lib/systemd", "usr/lib/klibc/bin", "usr/lib/python3/dist-packages/dbus", "etc/dpkg",
                  "etc/alternatives", "boot", "usr/share/doc/bash", "usr/share/initramfs-tools",
                  "var/lib/dpkg/info"):
            (root / d).mkdir(parents=True, exist_ok=True)
        (root / "bin").symlink_to("usr/bin")
        stanzas = []
        for name, (essential, depends, files) in PACKAGES.items():
            stanza = f"Package: {name}\nStatus: install ok installed\nArchitecture: amd64\nVersion: 1\n"
            if essential:
                stanza += "Essential: yes\n"
            if depends:
                stanza += f"Depends: {depends}\n"
            stanzas.append(stanza)
            (root / f"var/lib/dpkg/info/{name}.list").write_text("".join(f"{f}\n" for f in files))
            (root / f"var/lib/dpkg/info/{name}.postinst").write_text("#!/bin/sh\n")
            for f in files:
                path = root / f.lstrip("/")
                if not path.exists() and not path.is_symlink():
                    path.write_text(name)
        (root / "var/lib/dpkg/status").write_text("\n".join(stanzas))
        (root / "etc/alternatives/pager").symlink_to("/usr/bin/sh")
        (root / "usr/bin/pager").symlink_to("/etc/alternatives/pager")
        (root / "etc/passwd").write_text("root:x:0:0:root:/root:/bin/bash\nsync:x:4:65534:sync:/bin:/bin/sync\n")
        (root / "etc/shells").write_text("/bin/sh\n/bin/bash\n")
        self.config = Path(self.tmp.name) / "config.json"
        self.config.write_text(json.dumps({"Packages": ["systemd", "linux-image-cloud", "containerd", "xfsprogs"]}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self):
        env = dict(os.environ, BUILDROOT=str(self.root), MKOSI_CONFIG=str(self.config), SOURCE_DATE_EPOCH="86400")
        return subprocess.run([sys.executable, SCRIPT], env=env, capture_output=True, text=True)

    def installed(self):
        status = (self.root / "var/lib/dpkg/status").read_text()
        return {line.split(": ", 1)[1] for line in status.splitlines() if line.startswith("Package: ")}

    def test_removes_shells_and_what_only_they_need(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.installed(),
            {"base-files", "coreutils", "util-linux", "tar", "systemd", "libsystemd0", "mount",
             "linux-image-cloud", "kmod", "containerd", "xfsprogs", "libinih1"},
        )
        root = self.root
        for gone in ("usr/bin/bash", "usr/bin/dash", "usr/bin/sh", "usr/bin/dpkg", "usr/bin/perl",
                     "etc/dpkg/dpkg.cfg", "usr/lib/klibc/bin/sh.shared", "usr/bin/cpio",
                     "usr/share/doc/bash/copyright", "var/lib/dpkg/info/bash.list",
                     "usr/bin/python3", "usr/bin/python3.13", "usr/lib/python3",
                     "usr/bin/debconf", "usr/sbin/dpkg-reconfigure",
                     "var/lib/dpkg/info/dash.postinst", "etc/alternatives/pager", "usr/bin/pager"):
            self.assertFalse(os.path.lexists(root / gone), gone)
        # Empty directories of removed packages go; directories and links of
        # kept packages stay.
        self.assertFalse((root / "etc/dpkg").exists())
        self.assertTrue((root / "bin").is_symlink())
        self.assertTrue((root / "usr/bin/kmod").exists())
        self.assertTrue((root / "var/lib/dpkg/info/kmod.list").exists())
        self.assertEqual(
            (root / "etc/passwd").read_text(),
            "root:x:0:0:root:/root:/usr/sbin/nologin\nsync:x:4:65534:sync:/bin:/usr/sbin/nologin\n",
        )
        self.assertEqual((root / "etc/shadow").read_text(), "root:!*:1:0:99999:7:::\n")
        self.assertNotIn("/bin/sh", (root / "etc/shells").read_text())

    def test_diversions_of_removed_packages_go(self):
        root = self.root
        # dash diverts a file (its own copy stays where it is); kmod, which
        # stays, diverts another.
        (root / "usr/bin/cpio.kept-aside").write_text("another package's cpio")
        (root / "var/lib/dpkg/diversions").write_text(
            "/usr/bin/cpio\n/usr/bin/cpio.kept-aside\ndash\n"
            "/lib/libgone.so\n/lib/libgone.so.usr-is-merged\ndash\n"
            "/usr/bin/kmod.old\n/usr/bin/kmod.old.diverted\nkmod\n"
        )
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (root / "var/lib/dpkg/diversions").read_text(),
            "/usr/bin/kmod.old\n/usr/bin/kmod.old.diverted\nkmod\n",
        )
        # The file moved aside goes back to its name; cpio itself was taken out.
        self.assertFalse((root / "usr/bin/cpio.kept-aside").exists())
        self.assertEqual((root / "usr/bin/cpio").read_text(), "another package's cpio")

    def test_locks_an_existing_root_entry(self):
        (self.root / "etc/shadow").write_text("root:*:20000:0:99999:7:::\nsync:*:20000:0:99999:7:::\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.root / "etc/shadow").read_text(),
            "root:!*:20000:0:99999:7:::\nsync:*:20000:0:99999:7:::\n",
        )

    def test_fails_when_a_declared_package_would_be_removed(self):
        self.config.write_text(json.dumps({"Packages": ["systemd", "bash"]}))
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bash", result.stderr)

    def test_fails_when_a_shell_is_left(self):
        (self.root / "usr/bin/zsh").write_text("unpackaged")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("usr/bin/zsh", result.stderr)


if __name__ == "__main__":
    unittest.main()
