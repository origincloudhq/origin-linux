#!/bin/bash
# Build checks: fail the build when the finished disk image ships one of the
# bugs earlier Debian image builds shipped, or drifts from what the image
# promises (README.md).
#
#   sudo scripts/check-image.sh IMAGE.raw [FLAVOR [VERSION]]
#
# A flavor adds its own checks in mkosi.profiles/<flavor>/check-image.sh,
# sourced at the end with the root file system at $r, the version in $version
# and this directory (scripts/) in $here.
set -uo pipefail

img=$(realpath "$1")
flavor=${2:-}
version=${3:-}
here=$(cd "$(dirname "$0")" && pwd)
profile=$here/../mkosi.profiles/$flavor
failed=0

check() {
    local desc=$1
    shift
    if "$@"; then
        echo "ok    $desc"
    else
        echo "FAIL  $desc"
        failed=1
    fi
}

# --- Partition table -------------------------------------------------------

table=$(sfdisk --json "$img")
part() { python3 -c "import json,sys; print(json.load(sys.stdin)['partitiontable']$1)" <<<"$table"; }

check "GPT partition table" test "$(part "['label']")" = gpt
check "three partitions" test "$(part "['partitions'].__len__()")" = 3
check "partition 1 is the BIOS boot partition" \
    test "$(part "['partitions'][0]['type']")" = 21686148-6449-6E6F-744E-656564454649
check "partition 2 is the ESP" \
    test "$(part "['partitions'][1]['type']")" = C12A7328-F81F-11D2-BA4B-00A0C93EC93B
check "partition 3 (root) is the last one on the disk" python3 -c '
import json, sys
parts = json.load(sys.stdin)["partitiontable"]["partitions"]
root = parts[2]
sys.exit(0 if all(p["start"] < root["start"] for p in parts[:2]) else 1)
' <<<"$table"
check "16 MiB unpartitioned tail after the root partition" python3 -c '
import json, sys
t = json.load(sys.stdin)["partitiontable"]
root = t["partitions"][2]
sector = t.get("sectorsize", 512)
tail = (t["lastlba"] + 1 - (root["start"] + root["size"])) * sector
sys.exit(0 if tail >= 16 * 1024 * 1024 else 1)
' <<<"$table"

# UEFI firmware reads the ESP only as a valid FAT32: at least 65525 clusters.
check "the ESP is FAT32 with at least 65525 clusters" python3 -c '
import struct, sys
with open(sys.argv[1], "rb") as f:
    f.seek(int(sys.argv[2]))
    bs = f.read(512)
bps, spc, reserved, nfats = struct.unpack_from("<HBHB", bs, 11)
total = struct.unpack_from("<H", bs, 19)[0] or struct.unpack_from("<I", bs, 32)[0]
fatsz = struct.unpack_from("<I", bs, 36)[0]
clusters = (total - reserved - nfats * fatsz) // spc
print(f"      {clusters} clusters of {bps * spc} bytes")
sys.exit(0 if bs[82:90] == b"FAT32   " and clusters >= 65525 else 1)
' "$img" "$(( $(part "['partitions'][1]['start']") * $(part ".get('sectorsize', 512)") ))"

# --- Root file system --------------------------------------------------------

loop=$(losetup --find --show --partscan --read-only "$img")
mnt=$(mktemp -d)
cleanup() {
    umount -R "$mnt" 2>/dev/null
    losetup -d "$loop"
    rmdir "$mnt"
}
trap cleanup EXIT
udevadm settle || true
for _ in $(seq 50); do
    [ -b "${loop}p3" ] && break
    sleep 0.1
done
mount -o ro "${loop}p3" "$mnt"
mount -o ro "${loop}p2" "$mnt/boot/efi"
r=$mnt

# The lessons from the previous image build (issue #1).
check "/etc/resolv.conf is the systemd-resolved stub symlink" \
    test "$(readlink "$r/etc/resolv.conf")" = ../run/systemd/resolve/stub-resolv.conf
check "/etc/machine-id exists and is empty" \
    test -f "$r/etc/machine-id" -a ! -s "$r/etc/machine-id"
check "no /var/lib/dbus/machine-id" \
    test ! -e "$r/var/lib/dbus/machine-id" -a ! -L "$r/var/lib/dbus/machine-id"
check "no SSH host keys" \
    test -z "$(find "$r/etc/ssh" -maxdepth 1 -name 'ssh_host_*' -print -quit)"
check "/etc/hostname is localhost" \
    test "$(cat "$r/etc/hostname")" = localhost
check "the hostname resolves through nss-myhostname, after files" \
    grep -qs -E '^hosts:\s+files\s+myhostname(\s|$)' "$r/etc/nsswitch.conf"
check "root is locked" \
    awk -F: '$1 == "root" { exit ($2 ~ /^!/) ? 0 : 1 }' "$r/etc/shadow"
check "no account has an empty password" \
    awk -F: '$2 == "" { print "  empty password: " $1; bad = 1 } END { exit bad }' "$r/etc/shadow"
check "trixie-security is in the APT sources" \
    grep -qs -E '^Suites:.*\btrixie-security\b' "$r"/etc/apt/sources.list.d/*.sources
check "cloud-init renders the network for systemd-networkd" \
    grep -qs -E "^\s+renderers:\s*\[\s*'networkd'\s*\]" "$r"/etc/cloud/cloud.cfg.d/*.cfg
check "kernel command line has the serial console" \
    grep -qs -E '^\s*linux\s.*console=tty0 console=ttyS0,115200' "$r/boot/grub/grub.cfg"
check "GRUB uses the serial console" \
    grep -qs -E '^\s*terminal_output\s.*\bserial\b' "$r/boot/grub/grub.cfg"

# Bootloader: BIOS and UEFI.
check "GRUB for BIOS installed" test -f "$r/boot/grub/i386-pc/core.img"
check "GRUB core.img written to the BIOS boot partition" \
    test -n "$(dd if="${loop}p1" bs=512 count=1 status=none | tr -d '\0')"
check "GRUB for UEFI at the removable path" test -f "$r/boot/efi/EFI/BOOT/BOOTX64.EFI"
check "GRUB for UEFI at EFI/debian" test -f "$r/boot/efi/EFI/debian/grubx64.efi"
check "a kernel and its initramfs in /boot" \
    bash -c 'compgen -G "$0/boot/vmlinuz-*-cloud-amd64" && compgen -G "$0/boot/initrd.img-*-cloud-amd64"' "$r"

# Hardened defaults.
sshd_conf=$(cat "$r"/etc/ssh/sshd_config.d/*.conf)
check "SSH: no password authentication" grep -qx 'PasswordAuthentication no' <<<"$sshd_conf"
check "SSH: no root login" grep -qx 'PermitRootLogin no' <<<"$sshd_conf"
check "journald size limits" grep -qs '^SystemMaxUse=' "$r"/etc/systemd/journald.conf.d/*.conf
check "security updates on by default" \
    grep -qs 'APT::Periodic::Unattended-Upgrade "1";' "$r/etc/apt/apt.conf.d/20auto-upgrades"
check "Origin Cloud APT source with its keyring" bash -c '
    grep -qs "^URIs: https://packages.origincloud.eu/apt$" "$0/etc/apt/sources.list.d/origincloud.sources" &&
    test -s "$0/usr/share/keyrings/origincloud-archive-keyring.gpg"' "$r"

for unit in ssh.service origin-ssh-keygen.service \
    cloud-init-main.service cloud-init-local.service cloud-init-network.service \
    cloud-config.service cloud-final.service \
    systemd-networkd.service systemd-resolved.service systemd-timesyncd.service \
    unattended-upgrades.service apt-daily.timer apt-daily-upgrade.timer; do
    check "$unit enabled" bash -c 'systemctl --root="$0" is-enabled --quiet "$1"' "$r" "$unit"
done
check "ssh.socket not enabled" bash -c '! systemctl --root="$0" is-enabled --quiet ssh.socket' "$r"

# Nothing more than the package set: the declared packages (the base's, and
# the flavor's), what they depend on, and the essential packages.
check "the package set${flavor:+ of $flavor} installed, nothing beyond it and its dependencies" \
    "$here/package-set.py" check "$r" "$flavor"
check "no compiler" \
    test -z "$(find "$r/usr/bin" -regextype egrep -regex '.*/(cc|c\+\+|gcc|g\+\+|clang|rustc)(-[0-9.]+)?' -print -quit)"
check "no man pages" test -z "$(find "$r/usr/share/man" -type f -print -quit 2>/dev/null)"
check "no documentation besides copyright files" \
    test -z "$(find "$r/usr/share/doc" -type f ! -name copyright -print -quit 2>/dev/null)"
check "no translations" \
    test -z "$(find "$r/usr/share/locale" -mindepth 1 -maxdepth 1 ! -name locale.alias -print -quit 2>/dev/null)"
check "no generated locales (C.UTF-8 is built in)" test ! -e "$r/usr/lib/locale/locale-archive"

if [ -n "$flavor" ] && [ -f "$profile/check-image.sh" ]; then
    echo "Checks of the flavor $flavor${version:+ $version}:"
    # shellcheck source=/dev/null
    . "$profile/check-image.sh"
fi

if [ "$failed" != 0 ]; then
    echo "Build checks failed" >&2
    exit 1
fi
echo "Build checks passed"
