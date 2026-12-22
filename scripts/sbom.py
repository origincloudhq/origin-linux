#!/usr/bin/env python3
"""SPDX SBOM of an image: its installed packages and their versions.

    sbom.py generate --name IMAGE --snapshot SNAPSHOT --epoch EPOCH
                     [--origins FILE]... MANIFEST...
        Write an SPDX 2.3 JSON document to stdout, made from mkosi's JSON
        manifests: the image's, and its initrd's if the base builds its own
        (the packages of both, each once). The output depends only on its
        inputs: the same package set gives the same document. Packages are
        Debian's, except those named in the origins files (the base's
        and the flavor's sbom-origins: "<package> <purl namespace> <supplier>"
        per line).
    sbom.py packages SBOM
        Print "name version architecture" per package of an SBOM, sorted;
        the scheduled workflow compares releases by this list.
"""

import argparse
import datetime
import hashlib
import json
import re
import sys
import urllib.parse

NAMESPACE = "https://github.com/origincloudhq/origin-linux/spdx"


def spdx_id(index: int, name: str) -> str:
    return f"SPDXRef-Package-{index}-" + re.sub(r"[^A-Za-z0-9.-]", "-", name)


DEBIAN = ("debian", "Debian")


def purl(pkg: dict[str, str], namespace: str) -> str:
    version = urllib.parse.quote(pkg["version"], safe="")
    name = urllib.parse.quote(pkg["name"], safe="")
    distro = "&distro=debian-13" if namespace == DEBIAN[0] else ""
    return f"pkg:deb/{namespace}/{name}@{version}?arch={pkg['architecture']}{distro}"


def read_origins(paths: list[str]) -> dict[str, tuple[str, str]]:
    origins = {}
    for path in paths:
        with open(path) as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if line:
                    package, namespace, supplier = line.split(None, 2)
                    origins[package] = (namespace, supplier)
    return origins


def generate(args: argparse.Namespace) -> None:
    found = {}
    for path in args.manifest:
        with open(path) as f:
            for p in json.load(f)["packages"]:
                if p["type"] == "deb":
                    found[(p["name"], p["version"], p["architecture"])] = p
    origins = read_origins(args.origins)
    packages = sorted(found.values(), key=lambda p: (p["name"], p["architecture"], p["version"]))
    package_list = "".join(f"{p['name']} {p['version']} {p['architecture']}\n" for p in packages)
    digest = hashlib.sha256(package_list.encode()).hexdigest()
    created = datetime.datetime.fromtimestamp(args.epoch, datetime.timezone.utc)

    image_id = "SPDXRef-Image"
    doc = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": args.name,
        "documentNamespace": f"{NAMESPACE}/{args.name}/{args.snapshot}/{digest}",
        "creationInfo": {
            "created": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "creators": ["Tool: origin-linux scripts/sbom.py", "Tool: mkosi"],
            "comment": f"Debian packages from snapshot.debian.org at {args.snapshot}.",
        },
        "documentDescribes": [image_id],
        "packages": [
            {
                "SPDXID": image_id,
                "name": args.name,
                "versionInfo": args.snapshot,
                "primaryPackagePurpose": "OPERATING-SYSTEM",
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "NOASSERTION",
                "licenseDeclared": "NOASSERTION",
                "copyrightText": "NOASSERTION",
            }
        ],
        "relationships": [],
    }
    for index, pkg in enumerate(packages):
        pkg_id = spdx_id(index, pkg["name"])
        namespace, supplier = origins.get(pkg["name"], DEBIAN)
        doc["packages"].append(
            {
                "SPDXID": pkg_id,
                "name": pkg["name"],
                "versionInfo": pkg["version"],
                "supplier": f"Organization: {supplier}",
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "NOASSERTION",
                "licenseDeclared": "NOASSERTION",
                "copyrightText": "NOASSERTION",
                "externalRefs": [
                    {
                        "referenceCategory": "PACKAGE-MANAGER",
                        "referenceType": "purl",
                        "referenceLocator": purl(pkg, namespace),
                    }
                ],
            }
        )
        doc["relationships"].append(
            {"spdxElementId": image_id, "relationshipType": "CONTAINS", "relatedSpdxElement": pkg_id}
        )
    json.dump(doc, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def packages(args: argparse.Namespace) -> None:
    with open(args.sbom) as f:
        doc = json.load(f)
    lines = set()
    for pkg in doc["packages"]:
        for ref in pkg.get("externalRefs", []):
            if ref["referenceType"] == "purl" and ref["referenceLocator"].startswith("pkg:deb/"):
                arch = urllib.parse.parse_qs(ref["referenceLocator"].split("?", 1)[1])["arch"][0]
                lines.add(f"{pkg['name']} {pkg['versionInfo']} {arch}")
    for line in sorted(lines):
        print(line)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--name", required=True)
    gen.add_argument("--snapshot", required=True)
    gen.add_argument("--epoch", type=int, required=True)
    gen.add_argument("--origins", action="append", default=[])
    gen.add_argument("manifest", nargs="+")
    gen.set_defaults(func=generate)
    pkgs = sub.add_parser("packages")
    pkgs.add_argument("sbom")
    pkgs.set_defaults(func=packages)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
