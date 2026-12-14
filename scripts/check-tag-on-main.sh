#!/bin/bash
# Fail unless the commit the release tag TAG points at is on main: only a
# commit on main is released or published. Anyone with write access can push a
# tag on any commit, and a release from such a tag would take the family's
# path for that date on packages.origincloud.eu.
#
#   scripts/check-tag-on-main.sh TAG
#
# Run from a checkout of this repository; a shallow one is deepened.
set -euo pipefail

tag=$1
cd "$(dirname "$0")/.."

unshallow=()
if [ "$(git rev-parse --is-shallow-repository)" = true ]; then
    unshallow=(--unshallow)
fi
git fetch --quiet --force "${unshallow[@]}" origin \
    "+refs/heads/main:refs/remotes/origin/main" \
    "+refs/tags/$tag:refs/tags/$tag"

commit=$(git rev-parse --verify "refs/tags/$tag^{commit}")
if ! git merge-base --is-ancestor "$commit" refs/remotes/origin/main; then
    echo "$tag points at $commit, which is not on main; only a commit on main is released" >&2
    exit 1
fi
echo "$tag points at $commit, on main"
