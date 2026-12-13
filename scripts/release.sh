#!/bin/bash
# Create the GitHub release for a tag from a built image: the qcow2, its SBOM
# and SHA256SUMS listing both, named after the tag.
#
#   scripts/release.sh TAG IMAGE DIR
#
# DIR holds IMAGE.qcow2 and IMAGE.spdx.json (the build's artifact). The tag
# must exist on GitHub already. Needs gh with contents: write.
set -euo pipefail

tag=$1
image=$2
dir=$3
here=$(cd "$(dirname "$0")" && pwd)

assets=$(mktemp -d)
trap 'rm -rf "$assets"' EXIT

cp "$dir/$image.qcow2" "$assets/$tag.qcow2"
cp "$dir/$image.spdx.json" "$assets/$tag.spdx.json"
(cd "$assets" && sha256sum "$tag.qcow2" "$tag.spdx.json" >SHA256SUMS)

snapshot=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["packages"][0]["versionInfo"])' \
    "$assets/$tag.spdx.json")
"$here/sbom.py" packages "$assets/$tag.spdx.json" >"$assets/packages"
kernel=$(awk '$1 ~ /^linux-image-[0-9].*-cloud-amd64$/ { print $1 " " $2 }' "$assets/packages")

cat >"$assets/notes.md" <<EOF
\`$image\`, built from the Debian snapshot \`$snapshot\` (snapshot.debian.org).

- Kernel: \`$kernel\`
- Packages: $(wc -l <"$assets/packages") (listed with versions in \`$tag.spdx.json\`)

Verify the download with \`sha256sum --check --ignore-missing SHA256SUMS\`.
EOF

gh release create "$tag" --verify-tag --title "$tag" --notes-file "$assets/notes.md" \
    "$assets/$tag.qcow2" "$assets/$tag.spdx.json" "$assets/SHA256SUMS"
