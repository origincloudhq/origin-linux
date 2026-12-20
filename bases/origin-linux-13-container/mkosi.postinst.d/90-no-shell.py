#!/usr/bin/python3
"""Take every shell out of the image, and dpkg with them.

mkosi runs this after the packages are installed, outside the image (with
the tools tree, in $BUILDROOT), for the root file system and for the initrd
(initrd/mkosi.conf). Debian's essential packages include the shells (bash,
dash) and the package manager (dpkg), and their maintainer scripts need
/bin/sh, so neither apt nor dpkg can remove them. This does what a purge
would do to the files: for each package it removes, it deletes the files its
dpkg file list names and its maintainer scripts, and drops its entry from
dpkg's status database. The status database stays, and says what is in the
image: mkosi's manifest, and with it the SBOM, are read from it afterwards,
as are the build checks.

Removed are the packages in REMOVE, and every installed package that only
they needed: whatever the declared packages ($MKOSI_CONFIG's Packages=) and
the remaining essential packages don't reach through Depends or Pre-Depends,
without passing through a package in REMOVE. initramfs-tools comes with the
kernel package (its dependency "initramfs-tools | linux-initramfs-tool"),
but builds nothing here, as mkosi builds the initrd itself; it brings klibc's
sh and maybe busybox along. xfsprogs depends on python3 and python3-dbus for
xfs_scrub_all, a script its timer runs; the image doesn't enable that timer,
and keeps xfs_scrub and the rest of xfsprogs. debconf (dpkg-reconfigure,
dpkg-preconfigure: Perl scripts) only serves maintainer scripts, and nothing
is installed into the image after the build.

Then no account has a login shell (each gets nologin, or false), root is
locked in /etc/shadow, and /etc/shells lists nothing.
"""

import json
import os
import re
import sys
from pathlib import Path

REMOVE = {"bash", "dash", "dpkg", "perl-base", "initramfs-tools", "python3", "python3-dbus",
          "debconf"}

# What check-image.sh also fails on: shells and command interpreters.
SHELLS = re.compile(
    r"^(sh|bash|rbash|dash|ash|ksh|ksh93|mksh|pdksh|zsh|csh|tcsh|fish|yash|posh|busybox"
    r"|sh\.shared|perl(5[0-9.]*)?|python[0-9.]*)$"
)

root = Path(os.environ["BUILDROOT"])
dpkg = root / "var/lib/dpkg"


def stanzas(text: str) -> list[str]:
    return [s for s in text.split("\n\n") if s.strip()]


def fields(stanza: str) -> dict[str, str]:
    result: dict[str, str] = {}
    key = ""
    for line in stanza.splitlines():
        if line[:1] in (" ", "\t"):
            if key:
                result[key] += "\n" + line
            continue
        key, _, value = line.partition(":")
        result[key] = value.strip()
    return result


def relation_names(value: str) -> list[str]:
    names = []
    for alternative in re.split(r"[,|]", value):
        alternative = re.sub(r"[(\[<].*", "", alternative).strip().split(":", 1)[0]
        if alternative:
            names.append(alternative)
    return names


def reached(seeds: set[str], installed: dict[str, dict[str, str]], blocked: set[str]) -> set[str]:
    providers: dict[str, set[str]] = {}
    for package, f in installed.items():
        providers.setdefault(package, set()).add(package)
        for virtual in relation_names(f.get("Provides", "")):
            providers.setdefault(virtual, set()).add(package)
    seen: set[str] = set()
    todo = [p for p in seeds if p in installed]
    while todo:
        package = todo.pop()
        if package in seen or package in blocked:
            continue
        seen.add(package)
        for key in ("Pre-Depends", "Depends"):
            for name in relation_names(installed[package].get(key, "")):
                todo += providers.get(name, ())
    return seen


def resolve(path: Path) -> Path | None:
    """A path in the image, its links followed inside the image."""
    for _ in range(40):
        if not path.is_symlink():
            return path
        target = os.readlink(path)
        path = root / target.lstrip("/") if target.startswith("/") else path.parent / target
    return None


def resolves(path: Path) -> bool:
    return (p := resolve(path)) is not None and p.exists()


def is_dir(path: Path) -> bool:
    return (p := resolve(path)) is not None and p.is_dir()


def file_list(package: str, arch: str) -> list[str]:
    for name in (f"{package}.list", f"{package}:{arch}.list"):
        path = dpkg / "info" / name
        if path.exists():
            return [line for line in path.read_text().splitlines() if line]
    return []


def main() -> None:
    config = json.loads(Path(os.environ["MKOSI_CONFIG"]).read_text())
    declared = set(config.get("Packages") or [])
    if declared & REMOVE:
        sys.exit(f"declared, but taken out of the image: {sorted(declared & REMOVE)}")

    status = stanzas((dpkg / "status").read_text())
    installed = {}
    for stanza in status:
        f = fields(stanza)
        if f.get("Status", "").endswith(" installed"):
            installed[f["Package"]] = f
    essential = {p for p, f in installed.items() if f.get("Essential") == "yes"}
    keep = reached((declared | essential) - REMOVE, installed, REMOVE)
    remove = sorted(installed.keys() - keep)
    missing = declared - installed.keys()
    if missing:
        sys.exit(f"declared, not installed: {sorted(missing)}")

    # dpkg's diversions: path, where another package's file at path goes
    # instead, and the package that diverts it. A diversion of a package
    # that is taken out goes with it, as `dpkg-divert --remove --rename`
    # would: the file at the diverted name, if any, moves back to path once
    # the package's own files are gone (below). Debian's 64-bit time_t
    # transition left such diversions in libraries (libreadline8t64).
    lines = (dpkg / "diversions").read_text().splitlines() if (dpkg / "diversions").exists() else []
    kept_diversions: list[str] = []
    undivert: list[tuple[str, str]] = []
    for i in range(0, len(lines) - 2, 3):
        path, diverted_to, owner = lines[i : i + 3]
        if owner in remove:
            undivert.append((path, diverted_to))
        else:
            kept_diversions += [path, diverted_to, owner]
    diversions = set(kept_diversions[0::3]) | set(kept_diversions[1::3])

    kept_paths: set[str] = set()
    for package in keep:
        kept_paths.update(file_list(package, installed[package].get("Architecture", "")))

    directories: set[str] = set()
    for package in remove:
        for path in file_list(package, installed[package].get("Architecture", "")):
            if path in kept_paths or path in diversions:
                continue
            full = root / path.lstrip("/")
            # A directory, or a link to one (/bin -> usr/bin), stays: other
            # packages' files may be in it. Empty ones go below.
            if is_dir(full):
                directories.add(path)
            elif full.is_symlink() or full.exists():
                full.unlink()
        # <package>[:<arch>].<kind>, and not python3.13.list for python3.
        own = re.compile(rf"{re.escape(package)}(:[^.]+)?\.[^.]+")
        for info in (dpkg / "info").iterdir():
            if own.fullmatch(info.name):
                info.unlink()

    for path, diverted_to in undivert:
        moved = root / diverted_to.lstrip("/")
        if moved.is_symlink() or moved.exists():
            target = root / path.lstrip("/")
            if target.is_symlink() or target.exists():
                sys.exit(f"{diverted_to} would go back to {path}, which is still there")
            moved.rename(target)
    if undivert:
        (dpkg / "diversions").write_text("".join(f"{line}\n" for line in kept_diversions))

    for path in sorted(directories, key=lambda p: p.count("/"), reverse=True):
        full = root / path.lstrip("/")
        if path not in kept_paths and not full.is_symlink():
            try:
                full.rmdir()
            except OSError:
                pass

    # Alternatives whose target went with a removed package.
    alternatives = root / "etc/alternatives"
    if alternatives.is_dir():
        for link in alternatives.iterdir():
            if link.is_symlink() and not resolves(link):
                link.unlink()
        for directory in ("usr/bin", "usr/sbin"):
            for link in (root / directory).iterdir():
                if link.is_symlink() and os.readlink(link).startswith("/etc/alternatives/") and not resolves(link):
                    link.unlink()

    (dpkg / "status").write_text(
        "".join(s.strip("\n") + "\n\n" for s in status if fields(s).get("Package") not in remove)
    )

    # No login shells: every account gets nologin (or false), root is locked.
    nologin = "/usr/sbin/nologin" if (root / "usr/sbin/nologin").exists() else "/usr/bin/false"
    passwd = root / "etc/passwd"
    lines = []
    for line in passwd.read_text().splitlines():
        entry = line.split(":")
        if len(entry) == 7:
            entry[6] = nologin
        lines.append(":".join(entry))
    passwd.write_text("\n".join(lines) + "\n")

    shadow = root / "etc/shadow"
    days = int(os.environ.get("SOURCE_DATE_EPOCH", "0")) // 86400
    entries = shadow.read_text().splitlines() if shadow.exists() else []
    if not any(e.startswith("root:") for e in entries):
        entries.insert(0, f"root:!*:{days}:0:99999:7:::")
    entries = [
        re.sub(r"^root:(?!!)", "root:!", e) if e.startswith("root:") else e for e in entries
    ]
    if not shadow.exists():
        shadow.touch(mode=0o600)
    shadow.write_text("\n".join(entries) + "\n")

    (root / "etc/shells").write_text("# /etc/shells: valid login shells. There are none in this image.\n")

    left = [
        str(path.relative_to(root))
        for directory in ("usr/bin", "usr/sbin", "usr/libexec", "usr/lib/klibc/bin")
        if (root / directory).is_dir()
        for path in (root / directory).iterdir()
        if SHELLS.match(path.name)
    ]
    if left:
        sys.exit(f"shells left in the image: {left}")

    print(f"Taken out of the image: {' '.join(remove)}")
    print(f"Login shell of every account: {nologin}")


if __name__ == "__main__":
    main()
