# Origin Linux

Origin Linux is Origin Cloud's own operating system image: Debian, minimal,
current, and built reproducibly. It is the base for the images Origin builds
on top of it (Kubernetes nodes first).

**Origin Linux boots exactly like stock Debian.** It uses the same datasource
(cloud-init with the metadata service), DHCP, systemd-networkd, and the
bootloader and disk layout of Debian's `genericcloud` image. Nothing in it
depends on hooks in the platform. Everything Origin-specific comes as an
additional package.

`origin-linux-13` is Debian 13 (trixie) for amd64, released as a qcow2 disk
image. A new Debian release becomes a new image family (`origin-linux-14`),
never an in-place upgrade.

## What's in the image

### Packages

Packages come from a pinned [snapshot.debian.org](https://snapshot.debian.org)
timestamp (`mkosi.conf.d/10-snapshot.conf`), without recommends, documentation,
man pages or translations.

| Package | Why |
|---|---|
| `linux-image-cloud-amd64` | Debian's kernel for virtual machines. |
| `systemd`, `systemd-sysv`, `udev`, `dbus` | Init, device management, and the system bus (used by `hostnamectl`, `timedatectl`, resolved). |
| `systemd-networkd` (in `systemd`), `systemd-resolved` | Network and DNS. DHCP nameservers reach `/etc/resolv.conf` through resolved's stub. |
| `systemd-timesyncd` | Time sync, enabled in the image: an instance without public egress can't install it later. |
| `cloud-init`, `cloud-guest-utils` | Instance configuration from the metadata service; `growpart` grows the root partition at first boot. |
| `openssh-server`, `openssh-sftp-server` | SSH. `scp` uses the SFTP protocol, so the SFTP server is part of it. |
| `unattended-upgrades` | Security updates, on by default. |
| `apt`, `ca-certificates`, `debian-archive-keyring` | Package management over HTTPS. |
| `sudo` | For the default user. |
| `libnss-myhostname` | The instance resolves its own hostname, as on Debian's `genericcloud` image: `/etc/hosts` has only `localhost`, and cloud-init doesn't manage it. Without it, `sudo` warns that it can't resolve the host. |
| `qemu-guest-agent` | Lets the platform talk to the instance (freeze file systems for snapshots, shut down cleanly). |
| `grub-cloud-amd64` | GRUB for BIOS and UEFI (with shim), installed the way Debian's cloud images install it. |
| `initramfs-tools`, `zstd` | The initramfs. |
| `e2fsprogs`, `dosfstools` | `fsck` and `resize2fs` for the root file system, `fsck` for the ESP. |
| `iproute2`, `netbase` | `ip`, and the basic network files. |

Their dependencies come with them. No compiler, no documentation, no man
pages, and no locale besides `C.UTF-8` (built into the C library).

### Configuration

- Disk: GPT, a BIOS boot partition, the ESP (mounted at `/boot/efi`), and the
  ext4 root file system as the last partition, so cloud-init grows it to the
  end of the disk. A 16 MiB unpartitioned tail at the end of the disk. GRUB
  boots with BIOS and with UEFI. The kernel and GRUB use the serial console
  (`console=tty0 console=ttyS0,115200`) as well as the screen.
- Network: cloud-init renders its network configuration for
  systemd-networkd, set explicitly (`/etc/cloud/cloud.cfg.d/50-origin-network.cfg`).
  Without cloud-init, the Ethernet interfaces get DHCP.
- Default user `debian`, created by cloud-init as on stock Debian.
- SSH by key only, no root login. Host keys are generated at first boot, by
  cloud-init or, without cloud-init, by `origin-ssh-keygen.service`.
- No password for any account; root is locked.
- An empty `/etc/machine-id`, so each instance gets its own at first boot;
  `/etc/hostname` is `localhost` until cloud-init sets it. The hostname
  resolves to the instance's own addresses through `nss-myhostname`
  (`hosts: files myhostname ...` in `/etc/nsswitch.conf`).
- journald keeps at most 256 MiB on disk.
- APT sources: Debian `trixie`, `trixie-updates` and `trixie-security`, and
  Origin Cloud's repository `https://packages.origincloud.eu/apt` with its
  keyring (key `FEE6FD74A88C5DB8959F5A1B0BE6AF842E0B034A`). The base image
  installs nothing from it.

## How it is built and tested

[mkosi](https://github.com/systemd/mkosi) builds the disk image from
`mkosi.conf`, `mkosi.conf.d/`, `mkosi.repart/` (the partitions),
`mkosi.extra/` (files copied into the image) and `mkosi.finalize.d/`.
`scripts/build.sh` then does what mkosi can't do inside its build:

1. `scripts/finalize-disk.sh` runs `grub-cloud-amd64`'s installation on the
   finished disk (GRUB for BIOS and UEFI, `update-grub`) and adds the
   unpartitioned tail.
2. `scripts/check-image.sh` fails the build when the image ships one of the
   bugs earlier Debian image builds shipped: the build host's resolver, a
   machine-id, SSH host keys, a hostname, a password, no security updates, a
   network renderer left to chance. It also checks the bootloader, the
   partition layout, the enabled units and that nothing beyond the package
   set is installed.
3. `scripts/sbom.py` writes the SPDX SBOM (every installed package with its
   version) from mkosi's manifest.
4. `qemu-img` converts the disk to qcow2.

The same snapshot gives the same packages in the same versions, and
`SourceDateEpoch=` (derived from the snapshot) and a fixed `Seed=` make file
times and the partition table repeatable.

`scripts/boot-test.sh` boots the image in QEMU/KVM twice, with BIOS and with
UEFI firmware, each from a NoCloud seed with a fresh SSH key, and checks in
each instance (`scripts/guest-checks.sh`): SSH login as `debian`, cloud-init
done, `systemctl is-system-running` = `running`, the root file system grown to
the disk, a fresh machine-id (different in the two instances), the hostname resolving
and `sudo` without warnings, a default
route, a DNS lookup, IPv6 if the network offers it, NTP synchronized, the SSH
hardening, and the guest agent. It reports the time from power-on to SSH.

CI (`.github/workflows/ci.yml`) builds, checks and boot-tests every image on
every pull request and push to `main`.

### Building locally

On a Debian 13 or Ubuntu 24.04 machine with KVM:

```sh
sudo apt-get install debian-archive-keyring qemu-utils qemu-system-x86 ovmf cloud-image-utils
git clone https://github.com/systemd/mkosi /opt/mkosi  # mkosi 26 or newer
git -C /opt/mkosi checkout v26

sudo env PATH=/opt/mkosi/bin:$PATH scripts/build.sh   # out/origin-linux-13/origin-linux-13.qcow2
scripts/boot-test.sh out/origin-linux-13/origin-linux-13.qcow2
```

The build fetches packages from snapshot.debian.org and builds mkosi's tools
tree (Debian trixie) on the first run. `scripts/update-snapshot.sh` moves the
pin to the newest snapshot, or to the one given.

## Flavors

The base is one mkosi configuration. A flavor adds to it and produces its own
image family; Kubernetes nodes will be the first. A flavor stays thin: an
image holds only what is identical on every machine of that flavor. Anything
specific to one cluster or service instance arrives at boot (cloud-init or an
agent). Nothing internal (hostnames, addresses, credentials) is ever in an
image.

To add a flavor `example`, create the mkosi profile directory
`mkosi.profiles/example/`:

| Path | What it adds to the base |
|---|---|
| `mkosi.conf` | Settings, e.g. `[Content]` `Packages=`. Lists add to the base's. |
| `mkosi.extra/` | Files: configuration, systemd units, `/etc/sysctl.d/`, `/etc/modules-load.d/`, keyrings and APT sources for the image. |
| `mkosi.sandbox/` | APT sources and keyrings used while building (e.g. `etc/apt/sources.list.d/`), when the flavor installs packages from outside Debian. |
| `mkosi.postinst.d/`, `mkosi.finalize.d/` | Scripts, e.g. enabling units. They get `$ORIGIN_FLAVOR_VERSION`. |
| `versions` | Optional. One version per line; each builds its own image. |

Units to enable go in a preset in `mkosi.extra/usr/lib/systemd/system-preset/`
(e.g. `20-example.preset`): the image disables every unit no preset enables.

Image names: a flavor without `versions` builds the image `example`; with
versions `1.35` and `1.36` it builds `example-1-35` and `example-1-36`. Build
one with `sudo scripts/build.sh example 1.35`. `scripts/images.py list` shows
all images; CI and the scheduled workflow build every one of them. The build
checks apply to flavors too.

There are no flavors yet.

## Releases

A tag `<image>-<YYYYMMDD>[.<n>]` releases that image: `origin-linux-13-20261213`,
then `origin-linux-13-20261213.1` for a second release the same day. The
release workflow builds the image from the tagged commit, checks and
boot-tests it, and creates the GitHub release with:

- `<image>-amd64.qcow2`, the image, such as `origin-linux-13-amd64.qcow2`;
- `<image>-amd64.spdx.json`, its SBOM;
- `SHA256SUMS` for both.

The asset names carry no date; the tag does. They are the names the publisher
in origincloudhq/packages reads (its `docs/producers.md`).

The scheduled workflow runs daily: it builds every image against the newest
snapshot and releases an image when its package list differs from its last
release, or its last release is 30 days old. It first commits the new snapshot
to `main` and tags that commit, so a tag always rebuilds what it released.
