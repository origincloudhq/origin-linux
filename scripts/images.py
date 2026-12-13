#!/usr/bin/env python3
"""The images this repository builds: the base, and one per flavor version.

    images.py list              JSON list of {"image", "flavor", "version"}
    images.py name [FLAVOR [VERSION]]
                                the image name for a flavor and version
    images.py resolve-tag TAG   image, flavor, version and date of a release
                                tag, as KEY=VALUE lines (for $GITHUB_OUTPUT)

A flavor is a directory in mkosi.profiles/. If it has a file `versions` (one
version per line, # starts a comment), it builds one image per version.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "origin-linux-13"
TAG_RE = re.compile(r"^(?P<image>.+)-(?P<date>[0-9]{8}(\.[0-9]+)?)$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def name(flavor: str = "", version: str = "") -> str:
    if not flavor:
        if version:
            sys.exit("a version needs a flavor")
        return BASE
    image = f"{flavor}-{version.replace('.', '-')}" if version else flavor
    if not NAME_RE.match(image):
        sys.exit(f"invalid image name {image!r}")
    return image


def flavor_versions(flavor_dir: Path) -> list[str]:
    path = flavor_dir / "versions"
    if not path.exists():
        return [""]
    versions = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            versions.append(line)
    if not versions:
        sys.exit(f"{path} lists no versions")
    return versions


def images() -> list[dict[str, str]]:
    result = [{"image": BASE, "flavor": "", "version": ""}]
    profiles = ROOT / "mkosi.profiles"
    if profiles.is_dir():
        for flavor_dir in sorted(p for p in profiles.iterdir() if p.is_dir()):
            for version in flavor_versions(flavor_dir):
                result.append(
                    {
                        "image": name(flavor_dir.name, version),
                        "flavor": flavor_dir.name,
                        "version": version,
                    }
                )
    return result


def resolve_tag(tag: str) -> dict[str, str]:
    m = TAG_RE.match(tag)
    if not m:
        sys.exit(f"tag {tag!r} is not <image>-<YYYYMMDD>[.<n>]")
    for entry in images():
        if entry["image"] == m["image"]:
            return {**entry, "date": m["date"]}
    sys.exit(f"tag {tag!r} names no image this repository builds")


def main(argv: list[str]) -> None:
    if not argv:
        sys.exit(__doc__)
    cmd, args = argv[0], argv[1:]
    if cmd == "list" and not args:
        print(json.dumps(images()))
    elif cmd == "name" and len(args) <= 2:
        print(name(*args))
    elif cmd == "resolve-tag" and len(args) == 1:
        for key, value in resolve_tag(args[0]).items():
            print(f"{key}={value}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
