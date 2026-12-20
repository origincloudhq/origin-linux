#!/bin/bash
# Create the GitHub release for a tag from a built image: the qcow2, its SBOM
# and SHA256SUMS listing both. The assets are named <image>-amd64.qcow2 and
# <image>-amd64.spdx.json, the names the packages.origincloud.eu publisher
# reads; the tag carries the date.
#
#   scripts/release.sh TAG IMAGE DIR
#
# DIR holds IMAGE.qcow2 and IMAGE.spdx.json (the build's artifact), and
# IMAGE.roothash for an image with a verity root, which the notes name. The tag
# must exist on GitHub already. Needs gh with contents: write.
set -euo pipefail

tag=$1
image=$2
dir=$3
here=$(cd "$(dirname "$0")" && pwd)

assets=$(mktemp -d)
trap 'rm -rf "$assets"' EXIT

asset=$image-amd64
cp "$dir/$image.qcow2" "$assets/$asset.qcow2"
cp "$dir/$image.spdx.json" "$assets/$asset.spdx.json"
(cd "$assets" && sha256sum "$asset.qcow2" "$asset.spdx.json" >SHA256SUMS)

snapshot=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["packages"][0]["versionInfo"])' \
    "$assets/$asset.spdx.json")
"$here/sbom.py" packages "$assets/$asset.spdx.json" >"$assets/packages"
kernel=$(awk '$1 ~ /^linux-image-[0-9].*-cloud-amd64$/ { print $1 " " $2 }' "$assets/packages")
roothash=
if [ -f "$dir/$image.roothash" ]; then
    roothash=$'\n'"- Root hash (dm-verity): \`$(cat "$dir/$image.roothash")\`"
fi

# A flavor can add lines of its own (mkosi.profiles/<flavor>/release-notes.sh).
flavor=$("$here/images.py" resolve-tag "$tag" | sed -n 's/^flavor=//p')
flavor_notes=
if [ -n "$flavor" ] && [ -x "$here/../mkosi.profiles/$flavor/release-notes.sh" ]; then
    flavor_notes=$("$here/../mkosi.profiles/$flavor/release-notes.sh" "$assets/packages")
fi

cat >"$assets/notes.md" <<EOF
\`$image\`, built from the Debian snapshot \`$snapshot\` (snapshot.debian.org).
${flavor_notes:+
$flavor_notes
}
- Kernel: \`$kernel\`
- Packages: $(wc -l <"$assets/packages") (listed with versions in \`$asset.spdx.json\`)$roothash

Verify the download with \`sha256sum --check --ignore-missing SHA256SUMS\`.
EOF

gh release create "$tag" --verify-tag --title "$tag" --notes-file "$assets/notes.md" \
    "$assets/$asset.qcow2" "$assets/$asset.spdx.json" "$assets/SHA256SUMS"
