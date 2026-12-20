#!/usr/bin/env python3
"""The images this repository builds: its bases, and one per flavor version.

    images.py list              JSON list of {"image", "base", "flavor",
                                "version"}, the bases first
    images.py name FLAVOR [VERSION]
                                the image name for a flavor and version
    images.py resolve IMAGE     base, flavor and version of an image, as
                                KEY=VALUE lines
    images.py resolve-tag TAG   image, base, flavor, version and date of a
                                release tag, as KEY=VALUE lines (for
                                $GITHUB_OUTPUT)

A base is a directory in bases/, named as the image it builds:
bases/origin-linux-13-minimal builds origin-linux-13-minimal. Its flavor and
version are empty.

A flavor is a directory in mkosi.profiles/. Its file `base` names the base it
is built on (one line, # starts a comment). Its image name is derived from
the flavor's name:

- with a file `versions` (one version per line, # starts a comment), one
  image per version, <flavor>-<version> with dots as dashes: kubernetes 1.35
  builds kubernetes-1-35;
- with a file `image` (its one line is the name, # starts a comment), that
  name: the flavor standard builds origin-linux-13. A flavor has one or the
  other, not both;
- with neither, the flavor's name.

Image names are unique: a name can't be one another image, a base or a
flavor's, has.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASES = ROOT / "bases"
PROFILES = ROOT / "mkosi.profiles"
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


def read_one(path: Path, what: str) -> str:
    """The one line of a file, without comments and blank lines."""
    lines = read_lines(path)
    if len(lines) != 1:
        sys.exit(f"{path} must hold one {what}")
    return lines[0]


def valid(image: str) -> str:
    if not NAME_RE.match(image):
        sys.exit(f"invalid image name {image!r}")
    return image


def base_names(bases: Path = BASES) -> list[str]:
    """The bases, sorted: the directories in bases/."""
    names = sorted(p.name for p in bases.iterdir() if p.is_dir()) if bases.is_dir() else []
    if not names:
        sys.exit(f"no base in {bases}")
    return [valid(n) for n in names]


def flavor_dir(flavor: str, profiles: Path = PROFILES) -> Path:
    path = profiles / flavor
    if not flavor or not path.is_dir():
        sys.exit(f"no flavor {flavor!r}")
    return path


def flavor_base(flavor: str, profiles: Path = PROFILES, bases: Path = BASES) -> str:
    """The base a flavor names in its file `base`."""
    path = flavor_dir(flavor, profiles) / "base"
    if not path.exists():
        sys.exit(f"the flavor {flavor} names no base: {path} is missing")
    base = read_one(path, "base")
    if base not in base_names(bases):
        sys.exit(f"{path} names {base!r}, which is not a base in {bases}")
    return base


def set_name(path: Path) -> str:
    """The image name a flavor sets in its file `image`, or ""."""
    if not (path / "image").exists():
        return ""
    if (path / "versions").exists():
        sys.exit(f"{path} has both `image` and `versions`")
    return read_one(path / "image", "image name")


def name(flavor: str, version: str = "", profiles: Path = PROFILES) -> str:
    image = set_name(flavor_dir(flavor, profiles))
    if image:
        if version:
            sys.exit(f"the flavor {flavor} has no versions")
    else:
        image = f"{flavor}-{version.replace('.', '-')}" if version else flavor
    return valid(image)


def flavor_versions(path: Path) -> list[str]:
    if not (path / "versions").exists():
        return [""]
    versions = read_lines(path / "versions")
    if not versions:
        sys.exit(f"{path / 'versions'} lists no versions")
    return versions


def images(profiles: Path = PROFILES, bases: Path = BASES) -> list[dict[str, str]]:
    result = [{"image": b, "base": b, "flavor": "", "version": ""} for b in base_names(bases)]
    if profiles.is_dir():
        for path in sorted(p for p in profiles.iterdir() if p.is_dir()):
            base = flavor_base(path.name, profiles, bases)
            for version in flavor_versions(path):
                result.append(
                    {
                        "image": name(path.name, version, profiles),
                        "base": base,
                        "flavor": path.name,
                        "version": version,
                    }
                )
    seen = set()
    for entry in result:
        if entry["image"] in seen:
            sys.exit(f"two images are named {entry['image']}")
        seen.add(entry["image"])
    return result


def resolve(image: str, profiles: Path = PROFILES, bases: Path = BASES) -> dict[str, str]:
    for entry in images(profiles, bases):
        if entry["image"] == image:
            return entry
    sys.exit(f"{image!r} is no image this repository builds")


def resolve_tag(tag: str, profiles: Path = PROFILES, bases: Path = BASES) -> dict[str, str]:
    m = TAG_RE.match(tag)
    if not m:
        sys.exit(f"tag {tag!r} is not <image>-<YYYYMMDD>[.<n>]")
    for entry in images(profiles, bases):
        if entry["image"] == m["image"]:
            return {**entry, "date": m["date"]}
    sys.exit(f"tag {tag!r} names no image this repository builds")


def main(argv: list[str]) -> None:
    if not argv:
        sys.exit(__doc__)
    cmd, args = argv[0], argv[1:]
    if cmd == "list" and not args:
        print(json.dumps(images()))
    elif cmd == "name" and len(args) in (1, 2):
        print(name(*args))
    elif cmd in ("resolve", "resolve-tag") and len(args) == 1:
        found = resolve(args[0]) if cmd == "resolve" else resolve_tag(args[0])
        for key, value in found.items():
            print(f"{key}={value}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
