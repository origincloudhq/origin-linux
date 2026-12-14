#!/bin/bash
# Apply a patch of new pins (from scripts/update-pins.sh, made by the
# scheduled workflow's "pins" job) to the working tree, after checking that it
# changes only pins:
#
#   mkosi.conf.d/10-snapshot.conf
#   mkosi.profiles/<flavor>/versions.lock
#   mkosi.profiles/<flavor>/mkosi.extra/usr/share/keyrings/<name>.gpg
#
# and only changes the content of files that exist (no new, deleted or renamed
# files, no mode changes). Anything else fails, and nothing is applied: the
# patch is applied before a build as root and before the release job, which
# can push to main.
#
#   scripts/apply-pins.sh PATCH
#
# An empty PATCH (no pin moved) applies nothing.
set -euo pipefail

patch=$(realpath "$1")
cd "$(dirname "$0")/.."

if ! [ -s "$patch" ]; then
    echo "no new pins"
    exit 0
fi

name='[a-z0-9][a-z0-9._-]*'
allowed="^(mkosi\.conf\.d/10-snapshot\.conf|mkosi\.profiles/$name/versions\.lock|mkosi\.profiles/$name/mkosi\.extra/usr/share/keyrings/$name\.gpg)\$"

numstat=$(mktemp)
trap 'rm -f "$numstat"' EXIT
git apply --numstat -z "$patch" >"$numstat"

rejected=()
# --numstat -z: "<added>\t<deleted>\t<path>\0", or for a rename or copy
# "<added>\t<deleted>\t\0<from>\0<to>\0", which is never a pin.
while IFS= read -r -d '' record; do
    path=${record#*$'\t'}
    path=${path#*$'\t'}
    if [ -z "$path" ]; then
        rejected+=("a rename or copy")
        break
    fi
    if ! [[ $path =~ $allowed ]]; then
        rejected+=("$path")
    fi
done <"$numstat"

# Creations, deletions, renames and mode changes, which a pin never is.
summary=$(git apply --summary "$patch")
if [ -n "$summary" ]; then
    rejected+=("$summary")
fi

if [ ${#rejected[@]} != 0 ]; then
    echo "$patch changes more than pins; not applying it:" >&2
    printf '  %s\n' "${rejected[@]}" >&2
    exit 1
fi

git apply --binary "$patch"
git diff --stat
