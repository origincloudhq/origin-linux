# shellcheck shell=bash
# Build checks of the base origin-linux-13-container: the disk (partition
# table, ESP), the verity root and the UKI that carries its root hash, the
# initrd in the UKI, no shell and no package manager, and the configuration
# this base's mkosi.extra/ brings. scripts/check-image.sh sources this first,
# with the image file in $img, the image's name in $image and its check
# function; this mounts the root file system read-only at $r (the ESP at
# $esp), for the checks of every image and the flavor's that follow, and
# defines base_cleanup to unmount it. Needs veritysetup (cryptsetup-bin) and
# zstd.
# shellcheck disable=SC2154

# Shells and command interpreters: none in the root file system nor in the
# initrd. (The same list as mkosi.postinst.d/90-no-shell.py.)
shells='sh|bash|rbash|dash|ash|ksh|ksh93|mksh|pdksh|zsh|csh|tcsh|fish|yash|posh|busybox|sh\.shared|perl(5[0-9.]*)?|python[0-9.]*'
# Packages the image must not have.
forbidden='bash dash dpkg apt perl-base busybox klibc-utils initramfs-tools openssh-server openssh-client sudo cloud-init'

# --- Partition table -------------------------------------------------------

table=$(sfdisk --json "$img")
part() { python3 -c "import json,sys; print(json.load(sys.stdin)['partitiontable']$1)" <<<"$table"; }

check "GPT partition table" test "$(part "['label']")" = gpt
check "three partitions (the state partition is created at first boot)" \
    test "$(part "['partitions'].__len__()")" = 3
check "partition 1 is the ESP" \
    test "$(part "['partitions'][0]['type']")" = C12A7328-F81F-11D2-BA4B-00A0C93EC93B
check "partition 2 is the root partition (x86-64)" \
    test "$(part "['partitions'][1]['type']")" = 4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709
check "partition 3 is the root's verity partition (x86-64)" \
    test "$(part "['partitions'][2]['type']")" = 2C7357ED-EBD2-46D9-AEC1-23D437EC2BF5
root_bytes=$(( $(part "['partitions'][1]['size']") * $(part ".get('sectorsize', 512)") ))
check "the root file system is well under 1 GiB ($((root_bytes / 1024 / 1024)) MiB)" \
    test "$root_bytes" -lt $((768 * 1024 * 1024))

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
' "$img" "$(( $(part "['partitions'][0]['start']") * $(part ".get('sectorsize', 512)") ))"

# systemd-repart derives the UUIDs of a verity data partition and its hash
# partition from the root hash: its first and its last 128 bits.
roothash=$(part "['partitions'][1]['uuid']")$(part "['partitions'][2]['uuid']")
roothash=$(tr -d '-' <<<"${roothash,,}")
echo "      root hash $roothash"
check "the root hash is the one mkosi wrote ($image.roothash)" \
    test "$(cat "$(dirname "$img")/$image.roothash" 2>/dev/null)" = "$roothash"

# --- Root file system and ESP ------------------------------------------------

loop=$(losetup --find --show --partscan --read-only "$img")
mnt=$(mktemp -d)
esp=$(mktemp -d)
base_cleanup() {
    umount "$mnt" "$esp" 2>/dev/null
    losetup -d "$loop"
    rmdir "$mnt" "$esp"
}
udevadm settle || true
for _ in $(seq 50); do
    [ -b "${loop}p3" ] && break
    sleep 0.1
done

check "the root file system is erofs" test "$(blkid -o value -s TYPE "${loop}p2")" = erofs
check "the root partition matches its verity hash tree and the root hash" \
    veritysetup verify "${loop}p2" "${loop}p3" "$roothash"
mount -t erofs -o ro "${loop}p2" "$mnt"
mount -t vfat -o ro "${loop}p1" "$esp"
r=$mnt

# --- Boot: systemd-boot and the UKI ------------------------------------------

check "systemd-boot at the removable path" test -f "$esp/EFI/BOOT/BOOTX64.EFI"
check "systemd-boot at EFI/systemd" test -f "$esp/EFI/systemd/systemd-bootx64.efi"
check "the boot menu doesn't edit the command line" grep -qsx 'editor no' "$esp/loader/loader.conf"
mapfile -t ukis < <(find "$esp/EFI/Linux" -maxdepth 1 -name '*.efi' 2>/dev/null)
check "one UKI in EFI/Linux (${#ukis[@]})" test "${#ukis[@]}" = 1
uki=${ukis[0]:-/nonexistent}
cmdline=$("$here/uki.py" cmdline "$uki" 2>/dev/null)
echo "      kernel command line: $cmdline"
check "the UKI's command line has the root hash" grep -qw -- "roothash=$roothash" <<<"$cmdline"
check "the UKI's command line has the serial console last" \
    grep -qE -- 'console=tty0 console=ttyS0,115200( |$)' <<<"$cmdline"
check "the UKI's command line mounts nothing read-write" bash -c '! grep -qw -- rw <<<"$0"' "$cmdline"
initrd_files=$("$here/uki.py" initrd "$uki" 2>/dev/null)
echo "      $(wc -l <<<"$initrd_files") paths in the UKI's initrd"
check "the initrd has systemd and systemd-veritysetup" bash -c '
    grep -qE "^(\./)?usr/lib/systemd/systemd$" <<<"$0" &&
    grep -qE "^(\./)?usr/lib/systemd/systemd-veritysetup$" <<<"$0"' \
    "$initrd_files"
check "no shell or interpreter in the initrd" bash -c '
    found=$(grep -E "^(\./)?(usr/)?(s?bin|libexec|lib/klibc/bin)/($1)$" <<<"$0")
    [ -z "$found" ] || { sed "s/^/      found: /" <<<"$found"; false; }' "$initrd_files" "$shells"

# --- No shell, no package manager, no login ----------------------------------

check "no shell or interpreter in the root file system" bash -c '
    found=$(find "$0/usr/bin" "$0/usr/sbin" "$0/usr/libexec" "$0/usr/lib/klibc" -regextype egrep \
        -regex ".*/($1)" 2>/dev/null)
    [ -z "$found" ] || { sed "s/^/      found: /" <<<"$found"; false; }' "$r" "$shells"
check "/etc/shells lists no shell" bash -c '! grep -qv "^#" "$0/etc/shells"' "$r"
check "no apt, dpkg, sshd, sudo or cloud-init" bash -c '
    found=$(find "$0/usr/bin" "$0/usr/sbin" -regextype egrep \
        -regex ".*/(apt|apt-get|apt-cache|dpkg|dpkg-[a-z-]+|update-alternatives|sshd|ssh|sudo|cloud-init)" 2>/dev/null)
    [ -z "$found" ] || { sed "s/^/      found: /" <<<"$found"; false; }' "$r"
for package in $forbidden; do
    check "the package $package is not installed" \
        bash -c '! grep -qx "Package: $1" "$0/var/lib/dpkg/status"' "$r" "$package"
done
check "no account has a login shell" awk -F: -v r="$r" '
    $7 != "/usr/sbin/nologin" && $7 != "/usr/bin/false" { print "      " $1 ": " $7; bad = 1 }
    END { exit bad }' "$r/etc/passwd"
check "no login prompt: the gettys are masked" bash -c '
    for unit in getty@.service serial-getty@.service console-getty.service autovt@.service; do
        [ "$(readlink "$0/etc/systemd/system/$unit")" = /dev/null ] || exit 1
    done' "$r"

# --- The guest agent ---------------------------------------------------------

check "the guest agent allows only shutdown and freezing the file systems" python3 -c '
import configparser, sys
safe = {"guest-sync-delimited", "guest-sync", "guest-ping", "guest-info", "guest-shutdown",
        "guest-fsfreeze-status", "guest-fsfreeze-freeze", "guest-fsfreeze-freeze-list",
        "guest-fsfreeze-thaw"}
c = configparser.ConfigParser()
c.read(sys.argv[1])
allowed = {s.strip() for s in c.get("general", "allow-rpcs", fallback="").split(",") if s.strip()}
print("      allowed: " + " ".join(sorted(allowed)))
sys.exit(0 if allowed and allowed <= safe and {"guest-shutdown", "guest-fsfreeze-freeze"} <= allowed else 1)
' "$r/etc/qemu/qemu-ga.conf"

# --- Writable places ---------------------------------------------------------

check "the journal is volatile" grep -qs '^Storage=volatile$' "$r"/etc/systemd/journald.conf.d/*.conf
state_uuid=$(sed -n 's/^UUID=//p' "$r/usr/lib/repart.d/50-state.conf" 2>/dev/null)
check "systemd-repart creates the state partition, ext4 ($state_uuid)" bash -c '
    grep -qx "Format=ext4" "$0/usr/lib/repart.d/50-state.conf" && [ -n "$1" ]' "$r" "$state_uuid"
check "systemd-repart runs at boot" bash -c '
    [ -e "$0/etc/systemd/system/sysinit.target.wants/systemd-repart.service" ] ||
    [ -e "$0/usr/lib/systemd/system/sysinit.target.wants/systemd-repart.service" ]' "$r"
check "/var is the state partition" \
    grep -qsE "^PARTUUID=$state_uuid\s+/var\s+ext4\s" "$r/etc/fstab"
check "/var waits for systemd-repart without a timeout" \
    grep -qsE "^PARTUUID=$state_uuid\s+/var\s+ext4\s+(\S+,)?x-systemd\.device-timeout=infinity(,|\s)" "$r/etc/fstab"
check "systemd-repart runs as packaged, but with --discard=no" bash -c '
    units=$0/usr/lib/systemd/system
    packaged=$(grep "^ExecStart=" "$units/systemd-repart.service") &&
    ours=$(grep "^ExecStart=." "$units/systemd-repart.service.d/50-origin.conf") &&
    [ "$ours" = "$packaged --discard=no" ]' "$r"
check "/etc is up to date with /usr (/etc/.updated)" grep -qs '^TIMESTAMP_NSEC=' "$r/etc/.updated"

# --- The network -------------------------------------------------------------

# Files of the same name in /etc would win over those origin-network-config
# writes to /run/systemd/network.
check "no network configuration in /etc/systemd/network" \
    test -z "$(find "$r/etc/systemd/network" -type f -print -quit 2>/dev/null)"
check "DHCP is the default on Ethernet interfaces" \
    grep -qsx 'DHCP=yes' "$r/usr/lib/systemd/network/99-origin-dhcp.network"
check "origin-network-config is there, executable" test -x "$r/usr/libexec/origin/network-config"
check "origin-network-config is a static binary" \
    bash -c '! grep -qa /ld-linux "$0"' "$r/usr/libexec/origin/network-config"

# The package from outside Debian, in the version its pin names.
pin=$(sed -n 's/^Pin: version //p' "$here/../bases/$base/mkosi.sandbox/etc/apt/preferences.d/origincloud.pref")
installed=$(awk '/^Package: / { p = $2 } /^Version: / && p == "origin-container-supervisor" { print $2 }' \
    "$r/var/lib/dpkg/status")
check "origin-container-supervisor is the pinned version ($pin)" \
    test -n "$pin" -a "$installed" = "$pin"

for unit in containerd.service origin-container-supervisor.service qemu-guest-agent.service systemd-networkd.service \
    origin-network-prepare.service origin-network-config.service \
    systemd-resolved.service systemd-timesyncd.service; do
    check "$unit enabled" bash -c 'systemctl --root="$0" is-enabled --quiet "$1"' "$r" "$unit"
done
for unit in e2scrub_all.timer e2scrub_reap.service xfs_scrub_all.timer; do
    check "$unit not enabled (a script)" bash -c '! systemctl --root="$0" is-enabled --quiet "$1"' "$r" "$unit"
done
