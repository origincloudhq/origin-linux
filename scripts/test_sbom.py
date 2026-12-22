"""Tests of scripts/sbom.py: python3 -m unittest discover -s scripts -p 'test_*.py'."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ORIGINS = SCRIPTS.parent / "bases/origin-linux-13-container/sbom-origins"


class OriginsTest(unittest.TestCase):
    def generate(self, *origins: Path) -> dict[str, tuple[str, str]]:
        """Supplier and purl of each package of a small image."""
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "manifest"
            manifest.write_text(json.dumps({"packages": [
                {"type": "deb", "name": name, "version": version, "architecture": "amd64"}
                for name, version in (("containerd", "1.7"), ("origin-container-supervisor", "0.1.0"),
                                      ("kubelet", "1.37"))]}))
            args = [arg for path in origins for arg in ("--origins", str(path))]
            doc = json.loads(subprocess.run(
                [sys.executable, str(SCRIPTS / "sbom.py"), "generate", "--name", "x", "--snapshot", "s",
                 "--epoch", "0", *args, str(manifest)], check=True, capture_output=True).stdout)
        return {p["name"]: (p["supplier"], p["externalRefs"][0]["referenceLocator"])
                for p in doc["packages"] if "supplier" in p}

    def test_the_supervisor_is_origins(self) -> None:
        packages = self.generate(ORIGINS)
        self.assertEqual(packages["origin-container-supervisor"], (
            "Organization: Origin Cloud", "pkg:deb/origincloud/origin-container-supervisor@0.1.0?arch=amd64"))
        self.assertEqual(packages["containerd"][0], "Organization: Debian")

    def test_origins_files_add_up(self) -> None:
        packages = self.generate(ORIGINS, SCRIPTS.parent / "mkosi.profiles/kubernetes/sbom-origins")
        self.assertEqual(packages["origin-container-supervisor"][0], "Organization: Origin Cloud")
        self.assertEqual(packages["kubelet"][0], "Organization: Kubernetes")

    def test_without_origins_every_package_is_debians(self) -> None:
        self.assertEqual({s for s, _ in self.generate().values()}, {"Organization: Debian"})


if __name__ == "__main__":
    unittest.main()
