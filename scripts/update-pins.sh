#!/bin/bash
# Move every pin forward: the Debian snapshot (scripts/update-snapshot.sh) and
# each flavor's package versions (mkosi.profiles/<flavor>/update-lock.py, for
# a flavor that installs from outside Debian). The scheduled workflow builds
# from the result, and commits it to main when it releases.
#
#   scripts/update-pins.sh [SNAPSHOT]
#
# Prints the snapshot pinned.
set -euo pipefail

cd "$(dirname "$0")/.."

snapshot=$(scripts/update-snapshot.sh "${1:-}")
for update in mkosi.profiles/*/update-lock.py; do
    if [ -x "$update" ]; then
        "$update" >&2
    fi
done
echo "$snapshot"
