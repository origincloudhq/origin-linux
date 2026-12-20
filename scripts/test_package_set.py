#!/usr/bin/env python3
"""Tests of package-set.py: what is declared, and what is installed.

    python3 -m unittest discover -s scripts -p 'test_*.py'
"""

import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("package_set", HERE / "package-set.py")
package_set = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package_set)

SHARED_CONF = """\
[Content]
WithDocs=no
"""

OTHER_BASE_CONF = """\
[Content]
Packages=
        other
"""

BASE_CONF = """\
[Output]
Format=disk

[Content]
Packages=
        # A comment.
        app
        lib-shared
"""

FLAVOR_CONF = """\
[Build]
WithNetwork=yes

[Content]
Packages=
        tool
"""


def stanza(package: str, **fields: str) -> str:
    lines = [f"Package: {package}", "Status: install ok installed"]
    lines += [f"{key.replace('_', '-')}: {value}" for key, value in fields.items()]
    return "\n".join(lines) + "\n"


class PackageSetTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.root = Path(tmp.name) / "root"
        (self.repo / "mkosi.conf.d").mkdir(parents=True)
        (self.repo / "mkosi.conf").write_text(SHARED_CONF)
        (self.repo / "mkosi.conf.d/10-snapshot.conf").write_text("[Distribution]\nSnapshot=1\n")
        (self.repo / "bases/base/mkosi.conf.d").mkdir(parents=True)
        (self.repo / "bases/base/mkosi.conf").write_text(BASE_CONF)
        (self.repo / "bases/other").mkdir()
        (self.repo / "bases/other/mkosi.conf").write_text(OTHER_BASE_CONF)
        profile = self.repo / "mkosi.profiles/flavor"
        profile.mkdir(parents=True)
        (profile / "mkosi.conf").write_text(FLAVOR_CONF)
        (profile / "sbom-origins").write_text("# outside Debian\noutside vendor Vendor\n")
        (self.root / "var/lib/dpkg").mkdir(parents=True)
        self.base = [
            stanza("base-files", Essential="yes"),
            stanza("app", Depends="lib-a (>= 1) | lib-b, mail-transport-agent"),
            stanza("lib-a"),
            stanza("exim", Provides="mail-transport-agent"),
            stanza("lib-shared", Pre_Depends="libc6:any"),
            stanza("libc6", Multi_Arch="same"),
            "Package: removed\nStatus: deinstall ok config-files\n",
        ]
        self.flavor = [
            stanza("tool", Depends="lib-tool"),
            stanza("lib-tool"),
            stanza("outside", Depends="lib-a"),
        ]

    def install(self, *stanzas: str) -> None:
        (self.root / "var/lib/dpkg/status").write_text("\n".join(stanzas))

    def check(self, flavor: str = "") -> tuple[bool, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = package_set.check(self.root, "base", flavor, self.repo)
        return ok, out.getvalue()

    def test_declared(self) -> None:
        self.assertEqual(package_set.declared("base", "", self.repo), {"app", "lib-shared"})
        self.assertEqual(
            package_set.declared("base", "flavor", self.repo), {"app", "lib-shared", "tool", "outside"}
        )
        self.assertEqual(package_set.declared("other", "", self.repo), {"other"})
        (self.repo / "bases/base/mkosi.conf.d/20-more.conf").write_text("[Content]\nPackages=more\n")
        self.assertEqual(package_set.declared("base", "", self.repo), {"app", "lib-shared", "more"})
        with self.assertRaises(SystemExit):
            package_set.declared("", "", self.repo)
        with self.assertRaises(SystemExit):
            package_set.declared("missing", "", self.repo)

    def test_base_passes(self) -> None:
        self.install(*self.base)
        self.assertEqual(self.check(), (True, "      6 packages installed, 2 declared\n"))

    def test_flavor_passes(self) -> None:
        self.install(*self.base, *self.flavor)
        self.assertTrue(self.check("flavor")[0])

    def test_missing_declared_package_fails(self) -> None:
        self.install(*self.base, stanza("outside", Depends="lib-a"))
        ok, out = self.check("flavor")
        self.assertFalse(ok)
        self.assertIn("declared, not installed: tool", out)

    def test_package_beyond_the_set_fails(self) -> None:
        self.install(*self.base, stanza("htop", Depends="libc6"))
        ok, out = self.check()
        self.assertFalse(ok)
        self.assertIn("installed, not declared nor needed: htop", out)

    def test_flavor_packages_fail_the_base(self) -> None:
        self.install(*self.base, *self.flavor)
        ok, out = self.check()
        self.assertFalse(ok)
        self.assertIn("not declared nor needed: tool", out)
        self.assertIn("not declared nor needed: lib-tool", out)

    def test_added(self) -> None:
        self.install(*self.base, *self.flavor)
        self.assertEqual(
            package_set.added(self.root, "base", "flavor", self.repo), ["lib-tool", "outside", "tool"]
        )

    def test_relation_names(self) -> None:
        self.assertEqual(
            package_set.relation_names("a (>= 1:2) | b:any, c [amd64], d <!nocheck>"),
            [["a", "b"], ["c"], ["d"]],
        )


if __name__ == "__main__":
    unittest.main()
