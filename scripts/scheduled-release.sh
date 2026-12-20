#!/bin/bash
# Release images the scheduled workflow built against the newest pins, when
# they changed: an image is released when its package list differs from its
# last release (a Debian update, or a new patch release of a flavor's
# packages), when its repository keyrings (mkosi.extra/usr/share/keyrings/ of
# its flavor, or of its base) differ from its last release's (a key re-signed
# with a new expiry date: nodes get it only from a new image), or when its
# last release is 30 days old (or there is none). When a base image is
# released, every image built on that base is released with it.
#
#   scripts/scheduled-release.sh DIR
#
# DIR has one directory per built image (DIR/<image>/<image>.qcow2 and
# .spdx.json). The working tree holds the pins the images were built from
# (scripts/update-pins.sh: the snapshot, the flavors' versions.lock and
# keyrings). If any image is released, those pins are committed to main
# first, and each release tag points at that commit, so a tag always rebuilds
# the image it released. Needs gh and git with contents: write, run from a
# checkout of main at $GITHUB_SHA.
#
# If RELEASED_TAGS names a file, each tag released is appended to it, one per
# line, as soon as its release exists, for the workflow to publish.
set -euo pipefail

dir=$(realpath "$1")
cd "$(dirname "$0")/.."

max_age_days=30
today=$(date -u +%Y%m%d)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

images=$(scripts/images.py list)

release=()
for image_dir in "$dir"/*/; do
    image=$(basename "$image_dir")
    flavor=$(jq -r --arg image "$image" '.[] | select(.image == $image) | .flavor' <<<"$images")
    base=$(jq -r --arg image "$image" '.[] | select(.image == $image) | .base' <<<"$images")
    if [ -n "$flavor" ]; then
        keyrings=mkosi.profiles/$flavor/mkosi.extra/usr/share/keyrings
    else
        keyrings=bases/$base/mkosi.extra/usr/share/keyrings
    fi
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
    # The checkout is shallow: fetch the tag's commit to compare against it.
    git fetch --quiet --depth 1 origin "refs/tags/$last_tag:refs/tags/$last_tag"
    keyrings_changed=$(git diff --name-only "refs/tags/$last_tag" -- "$keyrings")

    if ! diff -u "$work/$image.last" "$work/$image.new" >"$work/$image.diff"; then
        echo "$image: packages changed since $last_tag:"
        grep '^[-+][^-+]' "$work/$image.diff" || true
        release+=("$image")
    elif [ -n "$keyrings_changed" ]; then
        echo "$image: keyrings changed since $last_tag:"
        sed 's/^/  /' <<<"$keyrings_changed"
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

# A released base releases every image built on it that was built here.
for base in $(jq -r '.[] | select(.flavor == "") | .image' <<<"$images"); do
    if [[ " ${release[*]} " != *" $base "* ]]; then
        continue
    fi
    on_base=()
    for image_dir in "$dir"/*/; do
        image=$(basename "$image_dir")
        if [ "$(jq -r --arg image "$image" '.[] | select(.image == $image) | .base' <<<"$images")" = "$base" ]; then
            on_base+=("$image")
            if [[ " ${release[*]} " != *" $image "* ]]; then
                release+=("$image")
            fi
        fi
    done
    echo "$base is released, and with it every image built on it: ${on_base[*]}"
done

# Commit the pins to main, unless main moved while the images were built:
# then the commit would not be what was built, and tomorrow's run retries.
git fetch --quiet origin main
if [ "$(git rev-parse origin/main)" != "$(git rev-parse HEAD)" ]; then
    echo "main moved during the build; not releasing" >&2
    exit 0
fi
snapshot=$(sed -n 's/^Snapshot=//p' mkosi.conf.d/10-snapshot.conf)
git add --update -- mkosi.conf.d mkosi.profiles
if ! git diff --cached --quiet; then
    git commit --quiet -m "Build from the Debian snapshot $snapshot and the newest pinned packages" \
        -m "$(git diff --cached --stat)"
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
    if [ -n "${RELEASED_TAGS:-}" ]; then
        echo "$tag" >>"$RELEASED_TAGS"
    fi
    echo "Released $tag"
done
