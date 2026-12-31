#!/bin/bash
# Checks of the base origin-linux-13-minimal, run inside a booted instance of
# every image on it by scripts/boot-test.sh, as root, before the flavor's.
# Prints one line per check, and "machine-id=..." and "kernel=..." for the
# caller; exits non-zero if a check failed.
set -uo pipefail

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

wait_for() {
    local seconds=$1
    shift
    for _ in $(seq "$seconds"); do
        "$@" && return 0
        sleep 1
    done
    "$@"
}

# Boot finished.
cloud-init status --wait >/dev/null
check "cloud-init finished without errors" test "$(cloud-init status --format=json | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')" = "done"
state=$(systemctl is-system-running --wait)
check "systemctl is-system-running = running (was: $state)" test "$state" = running
if [ "$state" != running ]; then
    systemctl --no-pager --failed
fi

# Root file system grown to the disk.
root_part=$(findmnt -no SOURCE /)
part_name=$(basename "$(readlink -f "$root_part")")
disk_name=$(lsblk -no PKNAME "$root_part")
disk_bytes=$(blockdev --getsize64 "/dev/$disk_name")
part_start=$(($(cat "/sys/class/block/$part_name/start") * 512))
part_bytes=$(($(cat "/sys/class/block/$part_name/size") * 512))
part_end=$((part_start + part_bytes))
fs_bytes=$(df -B1 --output=size / | tail -n1)
echo "      disk $disk_bytes bytes, root partition ends at $part_end, file system $fs_bytes bytes"
check "root partition grown to the end of the disk" test $((disk_bytes - part_end)) -le $((1024 * 1024))
check "root file system grown to its partition" test $((fs_bytes * 100)) -ge $((part_bytes * 90))

# Identity.
machine_id=$(cat /etc/machine-id)
check "machine-id set at first boot" grep -qxE '[0-9a-f]{32}' /etc/machine-id
check "SSH host keys generated at first boot" test -s /etc/ssh/ssh_host_ed25519_key.pub
check "hostname set by cloud-init" test "$(hostname)" != localhost
check "the instance resolves its own hostname" getent hosts "$(hostname)"
sudo_err=$(runuser -u debian -- sudo -n true 2>&1 >/dev/null)
check "sudo prints nothing on stderr${sudo_err:+ (was: $sudo_err)}" test -z "$sudo_err"

# Network.
check "IPv4 default route" wait_for 30 bash -c '[ -n "$(ip -4 route show default)" ]'
if [ -n "$(ip -6 route show default)" ] && [ -n "$(ip -6 addr show scope global)" ]; then
    echo "ok    IPv6 address and default route"
elif [ "${ORIGIN_REQUIRE_IPV6:-0}" = 1 ]; then
    check "IPv6 address and default route" false
else
    echo "skip  IPv6: no global address or default route offered"
fi
check "/etc/resolv.conf points at systemd-resolved" \
    test "$(readlink /etc/resolv.conf)" = ../run/systemd/resolve/stub-resolv.conf
check "DNS lookup of deb.debian.org" wait_for 30 getent ahosts deb.debian.org
check "network managed by systemd-networkd" bash -c 'networkctl list --no-legend | grep -q "routable"'

# Time.
check "systemd-timesyncd running" systemctl is-active --quiet systemd-timesyncd
check "clock synchronized by NTP" \
    wait_for 180 bash -c '[ "$(timedatectl show -p NTPSynchronized --value)" = yes ]'

# Hardening and services.
check "SSH: no password authentication" bash -c 'sshd -T | grep -qx "passwordauthentication no"'
check "SSH: no root login" bash -c 'sshd -T | grep -qx "permitrootlogin no"'
check "root password locked" test "$(passwd -S root | awk '{print $2}')" = L
check "default user debian, with sudo" bash -c 'id -nG debian | grep -qw sudo'
# agetty on the consoles runs it. Debian's util-linux doesn't bring it.
check "/bin/login for the serial console" test -x /bin/login
check "qemu-guest-agent running" systemctl is-active --quiet qemu-guest-agent
check "security updates on" bash -c 'apt-config dump | grep -qx "APT::Periodic::Unattended-Upgrade \"1\";"'

echo "machine-id=$machine_id"
echo "kernel=$(uname -r)"
exit "$failed"
