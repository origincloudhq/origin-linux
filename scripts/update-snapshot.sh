#!/bin/bash
# Pin the snapshot.debian.org timestamp the image is built from, and the
# SOURCE_DATE_EPOCH derived from it, in mkosi.conf.d/10-snapshot.conf.
#
#   scripts/update-snapshot.sh [SNAPSHOT]
#
# Without an argument, pins the newest snapshot. Prints the snapshot pinned.
set -euo pipefail

cd "$(dirname "$0")/.."

snapshot=${1:-}
if [ -z "$snapshot" ]; then
    snapshot=$(curl -fsSL --retry 5 https://snapshot.debian.org/mr/timestamp/ |
        python3 -c 'import json, sys; print(json.load(sys.stdin)["result"]["debian"][-1])')
fi

if ! [[ $snapshot =~ ^([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})Z$ ]]; then
    echo "not a snapshot.debian.org timestamp: $snapshot" >&2
    exit 1
fi
m=("${BASH_REMATCH[@]}")
epoch=$(date -u -d "${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6]}" +%s)

conf=mkosi.conf.d/10-snapshot.conf
sed -i -e "s/^Snapshot=.*/Snapshot=$snapshot/" -e "s/^SourceDateEpoch=.*/SourceDateEpoch=$epoch/" "$conf"
grep -qx "Snapshot=$snapshot" "$conf"
grep -qx "SourceDateEpoch=$epoch" "$conf"
echo "$snapshot"
