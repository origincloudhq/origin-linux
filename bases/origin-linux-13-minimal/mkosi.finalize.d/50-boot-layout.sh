#!/bin/bash
# Remove mkosi's boot layout, which this image doesn't use: it boots like
# Debian, with GRUB, and the ESP mounted at /boot/efi (finalize-disk.sh).
set -euo pipefail

root="${BUILDROOT:?}"

rm -rf "$root/efi" "$root/boot/loader"
if [ -L "$root/init" ]; then rm -f "$root/init"; fi
mkdir -p "$root/boot/efi"
