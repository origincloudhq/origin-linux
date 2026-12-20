#!/bin/bash
# Checks of the standard flavor in a booted instance, run as root by
# scripts/boot-test.sh after the base's guest-checks.sh: the flavor's tools are
# on the default user's PATH, dig resolves through the instance's resolver,
# curl fetches over HTTPS, and ping works without root (on loopback: QEMU's
# user networking doesn't pass ICMP, so no reply from outside is expected).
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

# As the default user, in a login shell: the PATH people get over SSH.
as_debian() { runuser -l debian -c "$1"; }

for c in ping traceroute dig curl nano vim less htop; do
    check "$c on the default user's PATH" as_debian "command -v $c >/dev/null"
done

check "dig resolves deb.debian.org through systemd-resolved (127.0.0.53)" bash -c '
    out=$(dig +time=5 +tries=3 deb.debian.org)
    grep -q "status: NOERROR" <<<"$out" &&
    grep -q "SERVER: 127.0.0.53#53" <<<"$out" &&
    [ -n "$(dig +short deb.debian.org)" ]'
check "curl -fsS fetches https://deb.debian.org/" \
    as_debian "curl -fsS --max-time 30 -o /dev/null https://deb.debian.org/"

check "ping usable without root: cap_net_raw, setuid, or ping_group_range for every group" bash -c '
    getcap /usr/bin/ping 2>/dev/null | grep -q cap_net_raw && exit 0
    [ -u /usr/bin/ping ] && exit 0
    read -r low high < <(sysctl -n net.ipv4.ping_group_range)
    [ "$low" = 0 ] && [ "$high" = 2147483647 ]'
check "ping 127.0.0.1 as the default user" as_debian "ping -c 1 -W 5 127.0.0.1 >/dev/null"

exit "$failed"
