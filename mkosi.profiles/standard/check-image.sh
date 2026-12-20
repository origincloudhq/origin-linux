# shellcheck shell=bash
# Build checks of the standard flavor. scripts/check-image.sh sources this
# after the base's checks and its own, with the image's root file system
# mounted at $r, the base in $base, the scripts directory in $here and its
# check function. Its checks already fail the build when a package of the
# flavor (mkosi.conf) is missing, or anything beyond the package set is
# installed.
# shellcheck disable=SC2154

path=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
commands=(ping traceroute dig host nslookup curl wget nc tcpdump
    nano vim vi less ps top free killall pstree lsof htop
    rsync gpg file unzip xz)
# In a chroot of the read-only image, whose /dev is empty: no redirection to
# /dev/null, the output is captured instead.
check "the flavor's commands on PATH (${commands[*]})" chroot "$r" /usr/bin/env PATH="$path" /bin/sh -c '
    missing=0
    for c in "$@"; do
        found=$(command -v "$c") || { echo "      missing: $c"; missing=1; }
    done
    exit "$missing"' sh "${commands[@]}"
check "vim is vim-tiny, the editor alternative is nano" bash -c '
    [ "$(readlink "$0/etc/alternatives/vim")" = /usr/bin/vim.tiny ] &&
    [ "$(readlink "$0/etc/alternatives/editor")" = /bin/nano ]' "$r"

# Debian 13's ping has neither a file capability nor setuid: it sends ICMP
# echo over the unprivileged socket that net.ipv4.ping_group_range opens to
# every group (usr/lib/sysctl.d/60-origin-ping.conf).
check "ping without root: cap_net_raw, setuid, or ping_group_range for every group" bash -c '
    ping=$0/usr/bin/ping
    getcap "$ping" 2>/dev/null | grep -q cap_net_raw && exit 0
    [ -u "$ping" ] && exit 0
    grep -qsE "^-?net\.ipv4\.ping_group_range\s*=\s*0\s+2147483647\s*$" "$0"/usr/lib/sysctl.d/*.conf "$0"/etc/sysctl.d/*.conf' "$r"

# No unit enabled that the base doesn't enable: every unit shipped by a
# package only the flavor brings (scripts/package-set.py added) is checked,
# system units and per-user units alike. Templates need an instance to be
# enabled and are skipped.
flavor_units_enabled() {
    local found=0 package path unit state scope
    while IFS= read -r package; do
        while IFS= read -r path; do
            unit=${path##*/}
            [[ $unit == *@.* ]] && continue
            scope=()
            [[ $path == */systemd/user/* ]] && scope=(--global)
            state=$(systemctl --root="$r" "${scope[@]}" is-enabled "$unit" 2>/dev/null)
            if [[ $state == enabled* ]]; then
                echo "      enabled: $unit ($package${scope:+, per user})"
                found=1
            fi
        done < <(dpkg-query --admindir="$r/var/lib/dpkg" -L "$package" |
            grep -E '^(/usr)?/lib/systemd/(system|user)/[^/]+\.(service|socket|timer|path|mount|automount|swap|target)$')
    done < <("$here/package-set.py" added "$r" "$base" standard)
    return "$found"
}
check "no unit of the flavor's packages enabled" flavor_units_enabled
