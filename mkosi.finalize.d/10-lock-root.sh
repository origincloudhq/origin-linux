#!/bin/bash
# Lock root's password. No password is set for any account: login is by SSH
# key, for the user cloud-init creates, or not at all.
#
# This runs outside the image, on $BUILDROOT, because not every image has a
# shell to run a script in (origin-linux-13-container). It does what
# `passwd --lock root` did in the image: back up /etc/shadow to
# /etc/shadow-, and put a "!" in front of root's password field.
set -euo pipefail

shadow="${BUILDROOT:?}/etc/shadow"
if ! grep -q '^root:' "$shadow"; then
    echo "10-lock-root.sh: no entry for root in /etc/shadow" >&2
    exit 1
fi
cp -p "$shadow" "$shadow-"
sed -i -E 's/^root:([^!:][^:]*)?:/root:!\1:/' "$shadow"
