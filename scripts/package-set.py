#!/usr/bin/env python3
"""The package set of an image, against what is installed in it.

    package-set.py check ROOT BASE [FLAVOR]
        Fail when a declared package isn't installed in the root file system
        ROOT, or when a package is installed there that is neither declared,
        nor essential, nor a dependency of an installed package that is
        reached that way. Prints what it finds.
    package-set.py added ROOT BASE FLAVOR
        The installed packages the flavor brings: reached from the flavor's
        declared packages, not from the base's. One per line, sorted.

The declared packages are the `Packages=` of mkosi.conf and mkosi.conf.d/
(shared by every image), of the base's bases/<base>/mkosi.conf and
mkosi.conf.d/, plus, for a flavor, those of mkosi.profiles/<flavor>/mkosi.conf
and mkosi.conf.d/ and the packages its sbom-origins names (those it installs
from outside Debian).
ROOT's dpkg database (var/lib/dpkg/status) says what is installed and what
depends on what: Depends and Pre-Depends, with every installed alternative of
"a | b" and every installed package that Provides a virtual name. Recommends
are off in the images, so they don't count.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def conf_packages(path: Path) -> list[str]:
    """The packages an mkosi configuration file lists in Packages=."""
    packages: list[str] = []
    section = ""
    in_packages = False
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if raw[0].isspace():
            if in_packages:
                packages += line.split()
            continue
        in_packages = False
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        key, _, value = line.partition("=")
        if section == "Content" and key.strip() == "Packages":
            in_packages = True
            packages += value.split()
    return packages


def sbom_origin_packages(path: Path) -> list[str]:
    packages = []
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                packages.append(line.split()[0])
    return packages


def conf_paths(directory: Path) -> list[Path]:
    """An mkosi configuration directory's mkosi.conf and mkosi.conf.d/*.conf."""
    return [directory / "mkosi.conf", *sorted((directory / "mkosi.conf.d").glob("*.conf"))]


def declared(base: str, flavor: str = "", repo: Path = ROOT) -> set[str]:
    """The packages a base, or a base and a flavor, declare."""
    base_dir = repo / "bases" / base
    if not base or not base_dir.is_dir():
        sys.exit(f"no base {base!r}")
    paths = conf_paths(base_dir) + conf_paths(repo)
    if flavor:
        profile = repo / "mkosi.profiles" / flavor
        if not profile.is_dir():
            sys.exit(f"no flavor {flavor!r}")
        paths += conf_paths(profile)
    packages = set()
    for path in paths:
        if path.exists():
            packages.update(conf_packages(path))
    if flavor:
        packages.update(sbom_origin_packages(repo / "mkosi.profiles" / flavor / "sbom-origins"))
    return packages


def read_status(root: Path) -> dict[str, dict[str, str]]:
    """The installed packages of ROOT's dpkg database, by name."""
    installed = {}
    text = (root / "var/lib/dpkg/status").read_text(errors="replace")
    for stanza in text.split("\n\n"):
        fields: dict[str, str] = {}
        key = ""
        for line in stanza.splitlines():
            if line[:1] in (" ", "\t"):
                if key:
                    fields[key] += "\n" + line
                continue
            key, _, value = line.partition(":")
            fields[key] = value.strip()
        if fields.get("Status", "").endswith(" installed") and "Package" in fields:
            installed[fields["Package"]] = fields
    return installed


def relation_names(value: str) -> list[list[str]]:
    """'a (>= 1) | b:any, c' -> [["a", "b"], ["c"]]."""
    groups = []
    for group in value.split(","):
        alternatives = []
        for alternative in group.split("|"):
            alternative = re.sub(r"[(\[<].*", "", alternative).strip()
            alternative = alternative.split(":", 1)[0]
            if alternative:
                alternatives.append(alternative)
        if alternatives:
            groups.append(alternatives)
    return groups


def reached(seeds: set[str], installed: dict[str, dict[str, str]]) -> set[str]:
    """The installed packages SEEDS reach through Depends and Pre-Depends."""
    providers: dict[str, set[str]] = {}
    for package, fields in installed.items():
        providers.setdefault(package, set()).add(package)
        for group in relation_names(fields.get("Provides", "")):
            for virtual in group:
                providers.setdefault(virtual, set()).add(package)
    seen: set[str] = set()
    todo = [p for p in seeds if p in installed]
    while todo:
        package = todo.pop()
        if package in seen:
            continue
        seen.add(package)
        fields = installed[package]
        for key in ("Pre-Depends", "Depends"):
            for group in relation_names(fields.get(key, "")):
                for alternative in group:
                    todo += providers.get(alternative, ())
    return seen


def essential(installed: dict[str, dict[str, str]]) -> set[str]:
    return {p for p, fields in installed.items() if fields.get("Essential") == "yes"}


def check(root: Path, base: str, flavor: str = "", repo: Path = ROOT) -> bool:
    installed = read_status(root)
    wanted = declared(base, flavor, repo)
    missing = sorted(wanted - installed.keys())
    extra = sorted(installed.keys() - reached(wanted | essential(installed), installed))
    for package in missing:
        print(f"      declared, not installed: {package}")
    for package in extra:
        print(f"      installed, not declared nor needed: {package}")
    print(f"      {len(installed)} packages installed, {len(wanted)} declared")
    return not missing and not extra


def added(root: Path, base: str, flavor: str, repo: Path = ROOT) -> list[str]:
    installed = read_status(root)
    roots = essential(installed)
    without = reached(declared(base, "", repo) | roots, installed)
    with_flavor = reached(declared(base, flavor, repo) | roots, installed)
    return sorted(with_flavor - without)


def main(argv: list[str]) -> None:
    if len(argv) in (3, 4) and argv[0] == "check":
        sys.exit(0 if check(Path(argv[1]), *argv[2:]) else 1)
    elif len(argv) == 4 and argv[0] == "added":
        for package in added(Path(argv[1]), argv[2], argv[3]):
            print(package)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
