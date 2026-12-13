#!/bin/bash
# Build one image: the base (no arguments), or a flavor and one of its
# versions.
#
#   sudo scripts/build.sh [FLAVOR [VERSION]]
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

flavor=${1:-}
version=${2:-}
image=$(scripts/images.py name "$flavor" "$version")
out=${ORIGIN_OUT:-out}/$image

args=(--force --image-id="$image" --output-directory="$out")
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

echo "::group::Install the bootloader"
scripts/finalize-disk.sh "$raw"
echo "::endgroup::"

scripts/check-image.sh "$raw" "$flavor" "$version"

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
