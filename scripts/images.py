#!/usr/bin/env python3
"""The images this repository builds: the base, and one per flavor version.

    images.py list              JSON list of {"image", "flavor", "version"}
    images.py name [FLAVOR [VERSION]]
                                the image name for a flavor and version
    images.py resolve-tag TAG   image, flavor, version and date of a release
                                tag, as KEY=VALUE lines (for $GITHUB_OUTPUT)

The base (no flavor) is the image BASE. A flavor is a directory in
mkosi.profiles/; its image name is derived from the flavor's name:

- with a file `versions` (one version per line, # starts a comment), one
  image per version, <flavor>-<version> with dots as dashes: kubernetes 1.35
  builds kubernetes-1-35;
- with a file `image` (its one line is the name, # starts a comment), that
  name: the flavor standard builds origin-linux-13. A flavor has one or the
  other, not both;
- with neither, the flavor's name.

Image names are unique: a name set in `image` can't be one another image has.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ROOT / "mkosi.profiles"
BASE = "origin-linux-13-minimal"
TAG_RE = re.compile(r"^(?P<image>.+)-(?P<date>[0-9]{8}(\.[0-9]+)?)$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def read_lines(path: Path) -> list[str]:
    """The lines of a file, without comments and blank lines."""
    lines = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            lines.append(line)
    return lines


def set_name(flavor_dir: Path) -> str:
    """The image name a flavor sets in its file `image`, or ""."""
    path = flavor_dir / "image"
    if not path.exists():
        return ""
    lines = read_lines(path)
    if len(lines) != 1:
        sys.exit(f"{path} must hold one image name")
    if (flavor_dir / "versions").exists():
        sys.exit(f"{flavor_dir} has both `image` and `versions`")
    return lines[0]


def name(flavor: str = "", version: str = "", profiles: Path = PROFILES) -> str:
    if not flavor:
        if version:
            sys.exit("a version needs a flavor")
        return BASE
    image = set_name(profiles / flavor)
    if image:
        if version:
            sys.exit(f"the flavor {flavor} has no versions")
    else:
        image = f"{flavor}-{version.replace('.', '-')}" if version else flavor
    if not NAME_RE.match(image):
        sys.exit(f"invalid image name {image!r}")
    return image


def flavor_versions(flavor_dir: Path) -> list[str]:
    path = flavor_dir / "versions"
    if not path.exists():
        return [""]
    versions = read_lines(path)
    if not versions:
        sys.exit(f"{path} lists no versions")
    return versions


def images(profiles: Path = PROFILES) -> list[dict[str, str]]:
    result = [{"image": BASE, "flavor": "", "version": ""}]
    if profiles.is_dir():
        for flavor_dir in sorted(p for p in profiles.iterdir() if p.is_dir()):
            for version in flavor_versions(flavor_dir):
                result.append(
                    {
                        "image": name(flavor_dir.name, version, profiles),
                        "flavor": flavor_dir.name,
                        "version": version,
                    }
                )
    seen = set()
    for entry in result:
        if entry["image"] in seen:
            sys.exit(f"two images are named {entry['image']}")
        seen.add(entry["image"])
    return result


def resolve_tag(tag: str, profiles: Path = PROFILES) -> dict[str, str]:
    m = TAG_RE.match(tag)
    if not m:
        sys.exit(f"tag {tag!r} is not <image>-<YYYYMMDD>[.<n>]")
    for entry in images(profiles):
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
