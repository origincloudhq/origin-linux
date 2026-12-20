#!/bin/bash
# Boot test: boot an image twice in QEMU/KVM with a NoCloud seed, once with
# BIOS and once with UEFI firmware, each on its own 8 GiB copy-on-write disk,
# and run its base's bases/<base>/guest-checks.sh in each instance over SSH as
# the default user, then the flavor's mkosi.profiles/<flavor>/guest-checks.sh
# if it has one. The two instances must get different machine-ids. Time from
# power-on to SSH is measured and reported (and added to $GITHUB_STEP_SUMMARY).
#
#   scripts/boot-test.sh IMAGE.qcow2 [IMAGE]
#
# IMAGE is the image's name (scripts/images.py), by default the file's name
# without .qcow2, as scripts/build.sh writes it. Its base's guest-checks.sh
# prints "machine-id=..." and "kernel=..." for this script.
#
# A base that has no login to run checks in brings its own boot test instead,
# bases/<base>/boot-test.py: this script runs that, with the image file and
# name, and nothing else.
#
# Needs /dev/kvm, qemu-system-x86_64, qemu-img, OVMF, cloud-localds
# (cloud-image-utils) and an SSH client.
set -euo pipefail

img=$(realpath "$1")
image=${2:-$(basename "$img" .qcow2)}
here=$(cd "$(dirname "$0")" && pwd)
resolved=$("$here/images.py" resolve "$image")
base=$(sed -n 's/^base=//p' <<<"$resolved")
flavor=$(sed -n 's/^flavor=//p' <<<"$resolved")
if [ -x "$here/../bases/$base/boot-test.py" ]; then
    exec "$here/../bases/$base/boot-test.py" "$img" "$image"
fi
base_checks=$here/../bases/$base/guest-checks.sh
if ! [ -f "$base_checks" ]; then
    echo "the base $base has no guest-checks.sh" >&2
    exit 1
fi
flavor_checks=
if [ -n "$flavor" ] && [ -f "$here/../mkosi.profiles/$flavor/guest-checks.sh" ]; then
    flavor_checks=$here/../mkosi.profiles/$flavor/guest-checks.sh
fi
work=$(mktemp -d)
ovmf_code=${OVMF_CODE:-/usr/share/OVMF/OVMF_CODE_4M.fd}
ovmf_vars=${OVMF_VARS:-/usr/share/OVMF/OVMF_VARS_4M.fd}
boot_timeout=${BOOT_TIMEOUT:-300}

pids=()
cleanup() {
    for pid in "${pids[@]}"; do
        kill "$pid" 2>/dev/null || true
    done
    rm -rf "$work"
}
trap cleanup EXIT

ssh-keygen -q -t ed25519 -N '' -C boot-test -f "$work/id"
ssh_opts=(-i "$work/id" -o BatchMode=yes -o ConnectTimeout=5 -o LogLevel=ERROR
          -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)

cat >"$work/user-data" <<EOF
#cloud-config
ssh_authorized_keys:
  - $(cat "$work/id.pub")
EOF

# What the boot test prints from an instance it can't reach over SSH, through
# the QEMU guest agent: which .network files systemd-networkd sees and
# applied, the addresses and routes, and networkd's and cloud-init's logs.
net_diag='set +e
for f in /run/systemd/network/* /etc/systemd/network/*; do
    [ -e "$f" ] && { echo "--- $f"; cat "$f"; }
done
echo "--- networkctl"; networkctl list --no-pager; networkctl status --all --no-pager
echo "--- addresses and routes"; ip addr; ip -4 route; ip -6 route
echo "--- kernel"; uname -r; ls /lib/modules; grep -s -E "^CONFIG_(PACKET|INET)=" /boot/config-"$(uname -r)"
echo "--- packet sockets"; cat /proc/net/packet; lsmod | head -n 40
echo "--- systemd-networkd journal"; journalctl -b --no-pager -u systemd-networkd | tail -n 80
echo "--- systemd-networkd debug log, reconfiguring the links"
systemctl service-log-level systemd-networkd debug
networkctl reconfigure enp0s2 2>&1 || networkctl reload
sleep 15
journalctl -b --no-pager -u systemd-networkd --since "-20s" | grep -v -i "netlink" | tail -n 120
ip -4 addr
echo "--- cloud-init network"; grep -i -E "render|dhcp|net config" /var/log/cloud-init.log | tail -n 30'

declare -A machine_ids boot_seconds kernels
failed=0

boot() {
    local name=$1 firmware=$2 port=$3
    local disk=$work/$name.qcow2 seed=$work/$name-seed.img log=$work/$name-console.log

    printf 'instance-id: boot-test-%s\nlocal-hostname: boot-test-%s\n' "$name" "$name" >"$work/$name-meta-data"
    cloud-localds "$seed" "$work/user-data" "$work/$name-meta-data"
    qemu-img create -q -f qcow2 -F qcow2 -b "$img" "$disk" 8G

    local fw=()
    if [ "$firmware" = uefi ]; then
        cp "$ovmf_vars" "$work/$name-vars.fd"
        fw=(-drive "if=pflash,format=raw,unit=0,readonly=on,file=$ovmf_code"
            -drive "if=pflash,format=raw,unit=1,file=$work/$name-vars.fd")
    fi

    echo "::group::Boot $name ($firmware)"
    local start
    start=$(date +%s.%N)
    qemu-system-x86_64 \
        -machine q35,accel=kvm -cpu host -smp 2 -m 4096 \
        "${fw[@]}" \
        -display none -monitor none -serial "file:$log" \
        -drive "if=virtio,format=qcow2,file=$disk" \
        -drive "if=virtio,format=raw,readonly=on,file=$seed" \
        -netdev "user,id=net0,ipv4=on,ipv6=on,hostfwd=tcp:127.0.0.1:$port-:22" \
        -device virtio-net-pci,netdev=net0 \
        -device virtio-serial \
        -chardev "socket,id=qga0,path=$work/$name-qga.sock,server=on,wait=off" \
        -device virtserialport,chardev=qga0,name=org.qemu.guest_agent.0 \
        -device virtio-rng-pci &
    pids+=($!)

    local ssh=(ssh "${ssh_opts[@]}" -p "$port" debian@127.0.0.1)
    local deadline=$((SECONDS + boot_timeout))
    until "${ssh[@]}" true 2>/dev/null; do
        if [ "$SECONDS" -ge "$deadline" ]; then
            echo "FAIL  $name: no SSH login within ${boot_timeout}s; console log:"
            cat "$log"
            echo "Network state in the instance, through the guest agent:"
            "$here/qga-exec.py" "$work/$name-qga.sock" "$net_diag" 60 2>&1 ||
                echo "(the guest agent did not answer)"
            echo "::endgroup::"
            failed=1
            return
        fi
        sleep 1
    done
    boot_seconds[$name]=$(awk -v s="$start" -v e="$(date +%s.%N)" 'BEGIN { printf "%.1f", e - s }')
    echo "ok    $name: SSH login as debian after ${boot_seconds[$name]}s"

    if ssh "${ssh_opts[@]}" -p "$port" root@127.0.0.1 true 2>/dev/null; then
        echo "FAIL  $name: root can log in over SSH"
        failed=1
    else
        echo "ok    $name: root can't log in over SSH"
    fi

    local out
    if out=$("${ssh[@]}" sudo bash -s <"$base_checks"); then
        echo "$out"
    else
        echo "$out"
        echo "FAIL  $name: checks in the instance failed; console log:"
        cat "$log"
        failed=1
    fi
    machine_ids[$name]=$(sed -n 's/^machine-id=//p' <<<"$out")
    kernels[$name]=$(sed -n 's/^kernel=//p' <<<"$out")

    if [ -n "$flavor_checks" ]; then
        echo "Checks of the flavor $flavor:"
        if ! "${ssh[@]}" sudo bash -s <"$flavor_checks"; then
            echo "FAIL  $name: checks of the flavor $flavor failed"
            failed=1
        fi
    fi

    "${ssh[@]}" sudo systemctl poweroff 2>/dev/null || true
    echo "::endgroup::"
}

boot bios bios 10022
boot uefi uefi 10023

if [ -n "${machine_ids[bios]:-}" ] && [ "${machine_ids[bios]:-}" = "${machine_ids[uefi]:-}" ]; then
    echo "FAIL  both instances have the machine-id ${machine_ids[bios]}"
    failed=1
elif [ -n "${machine_ids[bios]:-}" ] && [ -n "${machine_ids[uefi]:-}" ]; then
    echo "ok    the two instances have different machine-ids"
fi

summary="### Boot test: $image ($(basename "$img"))

| Firmware | Power-on to SSH | Kernel |
|---|---|---|
| BIOS | ${boot_seconds[bios]:-failed} s | ${kernels[bios]:-} |
| UEFI | ${boot_seconds[uefi]:-failed} s | ${kernels[uefi]:-} |
"
echo "$summary"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    echo "$summary" >>"$GITHUB_STEP_SUMMARY"
fi

if [ "$failed" != 0 ]; then
    echo "Boot test failed" >&2
    exit 1
fi
echo "Boot test passed"
