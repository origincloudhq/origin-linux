#!/bin/bash
# The root file system of origin-linux-13-container is read-only, /etc
# included, and replaced as a whole, never updated in place.
set -euo pipefail

root="${BUILDROOT:?}"

# Caches that hold inode numbers or an order that differs from build to build
# (ldconfig's aux-cache, debconf's databases): the root hash would differ.
# Nothing reads them in this image. The journal's message catalog is built
# at boot on /var (systemd-journal-catalog-update.service).
rm -f "$root/var/cache/ldconfig/aux-cache" "$root/var/lib/systemd/catalog/database"
rm -rf "$root"/var/cache/debconf/*

# /etc is up to date with /usr. Without this, the units that update /etc
# after an update of /usr (ldconfig.service, systemd-hwdb-update.service,
# systemd-sysusers.service: ConditionNeedsUpdate=/etc) would run at every
# boot, and fail on the read-only /etc. mkosi sets the time of every file,
# /usr's and this one's, to SOURCE_DATE_EPOCH.
cat >"$root/etc/.updated" <<UPDATED
# This file was created by the image build. The timestamp below is the
# modification time of /usr for which the most recent updates of /etc have
# been applied.

TIMESTAMP_NSEC=${SOURCE_DATE_EPOCH:?}000000000
UPDATED
