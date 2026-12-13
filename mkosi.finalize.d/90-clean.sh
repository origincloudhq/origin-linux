#!/bin/bash
# Last step of the mkosi build: remove what mkosi or the package installs left
# behind, and every trace of the build's identity. scripts/check-image.sh
# fails the build if any of it comes back.
set -euo pipefail

root="${BUILDROOT:?}"

# Translations: no locale besides C.UTF-8, which is built into libc.
find "$root/usr/share/locale" -mindepth 1 -maxdepth 1 ! -name locale.alias -exec rm -rf {} +

# mkosi's boot layout, which this image doesn't use (it boots like Debian:
# GRUB, ESP mounted at /boot/efi).
rm -rf "$root/efi" "$root/boot/loader"
if [ -L "$root/init" ]; then rm -f "$root/init"; fi
mkdir -p "$root/boot/efi"

# APT: only the sources in mkosi.extra/, no lists or caches from the build.
rm -f "$root/etc/apt/sources.list" "$root/etc/apt/sources.list.d/trixie.sources"
rm -rf "$root"/var/lib/apt/lists/* "$root"/var/cache/apt/*
rm -f "$root"/var/cache/debconf/*-old "$root"/var/lib/dpkg/*-old
find "$root/var/log" -type f -delete

# Build identity.
rm -f "$root"/etc/ssh/ssh_host_*
echo localhost >"$root/etc/hostname"
: >"$root/etc/machine-id"
rm -f "$root/var/lib/dbus/machine-id" \
      "$root/var/lib/systemd/random-seed" \
      "$root/var/lib/systemd/credential.secret"

# The resolver: systemd-resolved's stub, never the build host's resolv.conf.
rm -f "$root/etc/resolv.conf"
ln -s ../run/systemd/resolve/stub-resolv.conf "$root/etc/resolv.conf"
