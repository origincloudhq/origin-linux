#!/bin/bash
# Build checks: fail the build when the finished disk image ships one of the
# bugs earlier Debian image builds shipped, or drifts from what the image
# promises (README.md).
#
#   sudo scripts/check-image.sh IMAGE-FILE IMAGE
#
# IMAGE is the image's name (scripts/images.py). The checks of its base come
# first, from bases/<base>/check-image.sh: sourced with the image file in
# $img, they mount its root file system at $r and define base_cleanup to
# unmount it. Then the checks of every image, and then the flavor's own, from
# mkosi.profiles/<flavor>/check-image.sh, sourced with the root file system at
# $r, the version in $version and this directory (scripts/) in $here.
set -uo pipefail

# shellcheck disable=SC2034 # used by the base's checks
img=$(realpath "$1")
image=$2
here=$(cd "$(dirname "$0")" && pwd)
resolved=$("$here/images.py" resolve "$image") || exit 1
base=$(sed -n 's/^base=//p' <<<"$resolved")
flavor=$(sed -n 's/^flavor=//p' <<<"$resolved")
version=$(sed -n 's/^version=//p' <<<"$resolved")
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

r=
trap 'if declare -F base_cleanup >/dev/null; then base_cleanup; fi' EXIT

base_checks=$here/../bases/$base/check-image.sh
if ! [ -f "$base_checks" ]; then
    echo "FAIL  the base $base has no check-image.sh" >&2
    exit 1
fi
echo "Checks of the base $base:"
# shellcheck source=/dev/null
. "$base_checks"
if [ -z "$r" ] || ! [ -d "$r/etc" ]; then
    echo "FAIL  the base's checks mounted no root file system at \$r" >&2
    exit 1
fi

echo "Checks of every image:"
# The lessons from the previous image build (issue #1), for every image: the
# shared mkosi.finalize.d/ removes the build's identity.
check "/etc/resolv.conf is the systemd-resolved stub symlink" \
    test "$(readlink "$r/etc/resolv.conf")" = ../run/systemd/resolve/stub-resolv.conf
check "/etc/machine-id exists and is empty" \
    test -f "$r/etc/machine-id" -a ! -s "$r/etc/machine-id"
check "no /var/lib/dbus/machine-id" \
    test ! -e "$r/var/lib/dbus/machine-id" -a ! -L "$r/var/lib/dbus/machine-id"
check "no SSH host keys" \
    test -z "$(find "$r/etc/ssh" -maxdepth 1 -name 'ssh_host_*' -print -quit 2>/dev/null)"
check "/etc/hostname is localhost" \
    test "$(cat "$r/etc/hostname")" = localhost
check "root is locked" \
    awk -F: '$1 == "root" { exit ($2 ~ /^!/) ? 0 : 1 }' "$r/etc/shadow"
check "no account has an empty password" \
    awk -F: '$2 == "" { print "  empty password: " $1; bad = 1 } END { exit bad }' "$r/etc/shadow"

# Nothing more than the package set: the declared packages (the base's, and
# the flavor's), what they depend on, and the essential packages.
check "the package set of $base${flavor:+ and $flavor} installed, nothing beyond it and its dependencies" \
    "$here/package-set.py" check "$r" "$base" ${flavor:+"$flavor"}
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
