#!/bin/bash
# Make mkosi's disk image bootable the way Debian's genericcloud image is, then
# add the unpartitioned tail.
#
#   sudo bases/origin-linux-13-minimal/finalize-disk.sh IMAGE.raw
#
# scripts/build.sh runs it after mkosi, for every image on this base.
#
# grub-cloud-amd64's own postinst installs GRUB for BIOS (core.img in the BIOS
# boot partition) and for UEFI (shim and signed GRUB in the ESP, also at the
# removable path EFI/BOOT/BOOTX64.EFI), then runs update-grub. It needs the
# real disk, which only exists once mkosi has written the image, so it runs
# here and not inside mkosi. The image keeps /etc/grub.d/enable_cloud, so
# GRUB updates on an instance reinstall the bootloader as on stock Debian.
set -euo pipefail

img=$(realpath "$1")
tail_bytes=$((16 * 1024 * 1024))

loop=$(losetup --find --show --partscan "$img")
mnt=$(mktemp -d)

cleanup() {
    if mountpoint -q "$mnt"; then
        umount -R "$mnt"
    fi
    losetup -d "$loop"
    rmdir "$mnt"
}
trap cleanup EXIT

udevadm settle || true
for _ in $(seq 50); do
    [ -b "${loop}p3" ] && break
    sleep 0.1
done

# Partitions, as this base's mkosi.repart/ defines them: 1 BIOS boot, 2 ESP, 3 root.
mount "${loop}p3" "$mnt"
mkdir -p "$mnt/boot/efi"
mount "${loop}p2" "$mnt/boot/efi"
for d in dev proc sys; do
    mount --rbind "/$d" "$mnt/$d"
    mount --make-rslave "$mnt/$d"
done
mount -t tmpfs tmpfs "$mnt/run"
mount -t tmpfs tmpfs "$mnt/tmp"

chroot "$mnt" /usr/bin/env -i \
    PATH=/usr/sbin:/usr/bin:/sbin:/bin \
    DEBIAN_FRONTEND=noninteractive \
    /var/lib/dpkg/info/grub-cloud-amd64.postinst configure

umount -R "$mnt"
sync
losetup -d "$loop"
rmdir "$mnt"
trap - EXIT

# A 16 MiB unpartitioned tail at the end of the disk: grow the file and move
# the backup GPT to the new end; the partitions stay where they are.
truncate --size=+"$tail_bytes" "$img"
sfdisk --quiet --relocate gpt-bak-std "$img"
