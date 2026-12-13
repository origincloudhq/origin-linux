#!/bin/bash
# Release images the scheduled workflow built against the newest snapshot,
# when they changed: an image is released when its package list differs from
# its last release, or its last release is 30 days old (or there is none).
#
#   scripts/scheduled-release.sh DIR
#
# DIR has one directory per built image (DIR/<image>/<image>.qcow2 and
# .spdx.json). The working tree holds the snapshot the images were built from
# (scripts/update-snapshot.sh). If any image is released, that snapshot is
# committed to main first, and each release tag points at that commit, so a
# tag always rebuilds the image it released. Needs gh and git with
# contents: write, run from a checkout of main at $GITHUB_SHA.
set -euo pipefail

dir=$(realpath "$1")
cd "$(dirname "$0")/.."

max_age_days=30
today=$(date -u +%Y%m%d)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

release=()
for image_dir in "$dir"/*/; do
    image=$(basename "$image_dir")
    last=$(gh release list --limit 1000 --json tagName,createdAt \
        --jq "map(select(.tagName | test(\"^${image}-[0-9]{8}(\\\\.[0-9]+)?\$\"))) | sort_by(.createdAt) | last | select(. != null) | \"\(.tagName) \(.createdAt)\"")
    if [ -z "$last" ]; then
        echo "$image: no release yet"
        release+=("$image")
        continue
    fi
    read -r last_tag last_date <<<"$last"
    age_days=$((($(date -u +%s) - $(date -u -d "$last_date" +%s)) / 86400))

    gh release download "$last_tag" --pattern "$image-amd64.spdx.json" --dir "$work/$last_tag"
    scripts/sbom.py packages "$work/$last_tag/$image-amd64.spdx.json" >"$work/$image.last"
    scripts/sbom.py packages "$image_dir/$image.spdx.json" >"$work/$image.new"

    if ! diff -u "$work/$image.last" "$work/$image.new" >"$work/$image.diff"; then
        echo "$image: packages changed since $last_tag:"
        grep '^[-+][^-+]' "$work/$image.diff" || true
        release+=("$image")
    elif [ "$age_days" -ge "$max_age_days" ]; then
        echo "$image: unchanged, but $last_tag is $age_days days old"
        release+=("$image")
    else
        echo "$image: unchanged since $last_tag ($age_days days old), no release"
    fi
done

if [ ${#release[@]} = 0 ]; then
    exit 0
fi

# Commit the snapshot to main, unless main moved while the images were built:
# then the commit would not be what was built, and tomorrow's run retries.
git fetch --quiet origin main
if [ "$(git rev-parse origin/main)" != "$(git rev-parse HEAD)" ]; then
    echo "main moved during the build; not releasing" >&2
    exit 0
fi
snapshot=$(sed -n 's/^Snapshot=//p' mkosi.conf.d/10-snapshot.conf)
if ! git diff --quiet -- mkosi.conf.d/10-snapshot.conf; then
    git add mkosi.conf.d/10-snapshot.conf
    git commit --quiet -m "Build from the Debian snapshot $snapshot"
    git push --quiet origin HEAD:main
fi

for image in "${release[@]}"; do
    tag=$image-$today
    n=0
    while git ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null; do
        n=$((n + 1))
        tag=$image-$today.$n
    done
    git tag "$tag"
    git push --quiet origin "refs/tags/$tag"
    scripts/release.sh "$tag" "$image" "$dir/$image"
    echo "Released $tag"
done
