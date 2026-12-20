#!/bin/bash
# Build one image, a base or a flavor (version) on its base, by its name
# (scripts/images.py list shows them all).
#
#   sudo scripts/build.sh IMAGE
#
# mkosi reads the base's bases/<base>/ first, then the shared mkosi.conf and
# mkosi.conf.d/, then the flavor's mkosi.profiles/<flavor>/. The base's
# finalize-disk.sh, if it has one, then runs on the disk mkosi wrote.
#
# Writes out/<image>/: <image>.qcow2, <image>.spdx.json (SBOM), and the raw
# disk and mkosi's manifest it was made from. Needs root (mkosi, loop devices),
# mkosi 26 or newer, qemu-img, sfdisk and python3.
set -euo pipefail

cd "$(dirname "$0")/.."

if [ "$(id -u)" != 0 ]; then
    echo "build.sh needs root (mkosi and loop devices); run it with sudo" >&2
    exit 1
fi

if [ $# != 1 ]; then
    echo "usage: build.sh IMAGE (scripts/images.py list shows the images)" >&2
    exit 1
fi
image=$1
resolved=$(scripts/images.py resolve "$image")
base=$(sed -n 's/^base=//p' <<<"$resolved")
flavor=$(sed -n 's/^flavor=//p' <<<"$resolved")
version=$(sed -n 's/^version=//p' <<<"$resolved")
out=${ORIGIN_OUT:-out}/$image

args=(--force --include="bases/$base" --image-id="$image" --output-directory="$out")
if [ -n "$flavor" ]; then
    args+=(--profile="$flavor")
fi
if [ -n "$version" ]; then
    args+=(--environment="ORIGIN_FLAVOR_VERSION=$version")
fi

mkdir -p "$out"
echo "::group::mkosi build $image"
mkosi "${args[@]}" build
echo "::endgroup::"

raw=$out/$image.raw

if [ -f "bases/$base/finalize-disk.sh" ]; then
    echo "::group::Finalize the disk of $base"
    "bases/$base/finalize-disk.sh" "$raw"
    echo "::endgroup::"
fi

scripts/check-image.sh "$raw" "$image"

epoch=$(sed -n 's/^SourceDateEpoch=//p' mkosi.conf.d/10-snapshot.conf)
snapshot=$(sed -n 's/^Snapshot=//p' mkosi.conf.d/10-snapshot.conf)
sbom_args=(--name "$image" --snapshot "$snapshot" --epoch "$epoch")
if [ -n "$flavor" ] && [ -f "mkosi.profiles/$flavor/sbom-origins" ]; then
    sbom_args+=(--origins "mkosi.profiles/$flavor/sbom-origins")
fi
scripts/sbom.py generate "${sbom_args[@]}" "$out/$image.manifest" >"$out/$image.spdx.json"

qemu-img convert -f raw -O qcow2 -c "$raw" "$out/$image.qcow2"

# The build ran as root; hand the outputs to whoever called sudo.
if [ -n "${SUDO_UID:-}" ]; then
    chown -R "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$out"
fi

echo "Built $out/$image.qcow2"
