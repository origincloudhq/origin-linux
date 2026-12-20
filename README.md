# Origin Linux

Origin Linux is Origin Cloud's own operating system image: Debian, minimal,
current, and built reproducibly. It comes in two flavors:

- `origin-linux-13`, **standard**: the image for an ordinary instance. The
  minimal image plus the everyday tools people expect on a server (`ping`,
  `dig`, `curl`, an editor, `htop`, ...; see [Flavors](#standard-origin-linux-13)).
- `origin-linux-13-minimal`: the slim base. It boots and works, and carries
  nothing beyond that. It is the base for the images Origin builds on top of
  it: the standard flavor, and Kubernetes nodes.

**Origin Linux boots exactly like stock Debian.** It uses the same datasource
(cloud-init with the metadata service), DHCP, systemd-networkd, and the
bootloader and disk layout of Debian's `genericcloud` image. Nothing in it
depends on hooks in the platform. Everything Origin-specific comes as an
additional package.

Both are Debian 13 (trixie) for amd64, released as qcow2 disk images. A new
Debian release becomes new image families (`origin-linux-14`,
`origin-linux-14-minimal`), never an in-place upgrade.

## What's in the image

This section describes the base, `origin-linux-13-minimal`. Every flavor,
standard included, has all of it, plus what [its section](#flavors) lists.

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

[mkosi](https://github.com/systemd/mkosi) builds each image from three layers
of configuration:

| Layer | Where | What goes there |
|---|---|---|
| Shared | `mkosi.conf`, `mkosi.conf.d/`, `mkosi.finalize.d/` | What every image has in common: distribution and release, the snapshot pin (`mkosi.conf.d/10-snapshot.conf`, so a snapshot update moves every image together), the tools tree, no docs and no recommends, the reproducibility settings, and the finalize steps that remove the build's identity. |
| Base | `bases/<image>/` | One directory per base image, named as the image it builds: `bases/origin-linux-13-minimal/`. Its `mkosi.conf` (the output format, the boot setup, `Packages=`), `mkosi.extra/` (files copied into the image), `mkosi.repart/` (the partitions), `mkosi.finalize.d/` and `mkosi.postinst.d/`, and the steps of its build and tests (below). |
| Flavor | `mkosi.profiles/<flavor>/` | What a flavor adds to the base its file `base` names ([Flavors](#flavors)). |

`scripts/build.sh IMAGE` builds one image by its name: it runs mkosi with the
image's base included (`--include=bases/<base>`) and its flavor as the
profile. mkosi reads the base first, then the shared configuration, then the
flavor; so the shared configuration sets nothing a base sets, and lists such
as `Packages=` add up. Settings and files that every image needs go in the
shared layer; anything only one base needs goes in that base's directory.

`scripts/build.sh` then does what mkosi can't do inside its build:

1. The base's `finalize-disk.sh`, if it has one: for
   `origin-linux-13-minimal`, it runs `grub-cloud-amd64`'s installation on the
   finished disk (GRUB for BIOS and UEFI, `update-grub`) and adds the
   unpartitioned tail.
2. `scripts/check-image.sh` fails the build when the image ships one of the
   bugs earlier Debian image builds shipped. It runs the base's checks first
   (`bases/<base>/check-image.sh`, which also mounts the image): for
   `origin-linux-13-minimal`, the partition layout, the bootloader, the
   enabled units, no security updates, a network renderer left to chance.
   Then the checks of every image: the build host's resolver, a machine-id,
   SSH host keys, a hostname, a password, and the package set
   (`scripts/package-set.py`): every declared package (`Packages=` of the
   base and the flavor) is installed, and nothing else is, besides their
   dependencies and Debian's essential packages. Then the flavor's.
3. `scripts/sbom.py` writes the SPDX SBOM (every installed package with its
   version) from mkosi's manifest.
4. `qemu-img` converts the disk to qcow2.

The same snapshot gives the same packages in the same versions, and
`SourceDateEpoch=` (derived from the snapshot) and a fixed `Seed=` make file
times and the partition table repeatable.

`scripts/boot-test.sh` boots the image in QEMU/KVM twice, with BIOS and with
UEFI firmware, each from a NoCloud seed with a fresh SSH key, and runs its
base's checks in each instance
(`bases/origin-linux-13-minimal/guest-checks.sh`): SSH login as `debian`, cloud-init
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

scripts/images.py list   # every image: its name, base, flavor and version

# origin-linux-13-minimal, the base:
sudo env PATH=/opt/mkosi/bin:$PATH scripts/build.sh origin-linux-13-minimal   # out/origin-linux-13-minimal/origin-linux-13-minimal.qcow2
scripts/boot-test.sh out/origin-linux-13-minimal/origin-linux-13-minimal.qcow2

# origin-linux-13, the standard flavor:
sudo env PATH=/opt/mkosi/bin:$PATH scripts/build.sh origin-linux-13   # out/origin-linux-13/origin-linux-13.qcow2
scripts/boot-test.sh out/origin-linux-13/origin-linux-13.qcow2
```

`scripts/boot-test.sh` takes the image's name from the file's name, or as a
second argument.

The build fetches packages from snapshot.debian.org and builds mkosi's tools
tree (Debian trixie) on the first run. `scripts/update-snapshot.sh` moves the
pin to the newest snapshot, or to the one given.

## Bases

A base image has its own package set, files, disk layout and boot path; a
flavor can only add to a base. Today there is one base,
`origin-linux-13-minimal`. To add a base `origin-linux-13-example`, create
`bases/origin-linux-13-example/`:

| Path | What it holds |
|---|---|
| `mkosi.conf` | The base's settings: `Format=`, `Bootable=`, `[Content]` `Packages=`, ... Not the shared ones. |
| `mkosi.extra/`, `mkosi.repart/`, `mkosi.postinst.d/`, `mkosi.finalize.d/` | Its files, partitions and scripts, as mkosi reads them. Its finalize scripts run before the shared ones. |
| `finalize-disk.sh` | Optional. Run by `scripts/build.sh` on the disk mkosi wrote (`origin-linux-13-minimal` installs GRUB there). |
| `check-image.sh` | Its build checks, sourced first by `scripts/check-image.sh` with the image file in `$img`. It mounts the image's root file system read-only at `$r`, and defines `base_cleanup` to unmount it. |
| `guest-checks.sh` | Checks in a booted instance, run as root by `scripts/boot-test.sh`. Prints `machine-id=...` and `kernel=...`. |

The directory's name is the image's name, and `scripts/images.py list`,
CI and the scheduled workflow pick it up from there.

## Flavors

A flavor adds to a base and produces its own image family: `standard`
(`origin-linux-13`) and `kubernetes`, both on `origin-linux-13-minimal`. A flavor stays thin: an
image holds only what is identical on every machine of that flavor. Anything
specific to one cluster or service instance arrives at boot (cloud-init or an
agent). Nothing internal (hostnames, addresses, credentials) is ever in an
image.

To add a flavor `example`, create the mkosi profile directory
`mkosi.profiles/example/`:

| Path | What it adds to the base |
|---|---|
| `base` | The base it is built on: one line, the name of a directory in `bases/`, such as `origin-linux-13-minimal`. |
| `mkosi.conf` | Settings, e.g. `[Content]` `Packages=`. Lists add to the base's. |
| `mkosi.extra/` | Files: configuration, systemd units, `/etc/sysctl.d/`, `/etc/modules-load.d/`, keyrings and APT sources for the image. |
| `mkosi.sandbox/` | APT sources and keyrings used while building (e.g. `etc/apt/sources.list.d/`), when the flavor installs packages from outside Debian. |
| `mkosi.postinst.d/`, `mkosi.finalize.d/` | Scripts, e.g. enabling units. They get `$ORIGIN_FLAVOR_VERSION`. |
| `versions` | Optional. One version per line; each builds its own image. |
| `image` | Optional, not with `versions`. The image name, when it isn't the flavor's name (see below). |
| `check-image.sh` | Optional. Build checks of the flavor, sourced by `scripts/check-image.sh` after the base's and the shared ones (root file system at `$r`, base in `$base`, version in `$version`, `scripts/` in `$here`). |
| `guest-checks.sh` | Optional. Checks in the booted instance, run as root by `scripts/boot-test.sh` after the base's. |
| `update-lock.py` | Optional. Pins the versions of packages from outside Debian (e.g. in `versions.lock`); `scripts/update-pins.sh` runs it with the snapshot update. |
| `test_*.py` | Optional. Unit tests of the flavor's scripts; CI runs them with `python3 -m unittest`. |
| `sbom-origins` | Optional. The packages that don't come from Debian, with their supplier, for the SBOM. |
| `release-notes.sh` | Optional. Lines for the release notes, from the image's package list. |

Units to enable go in a preset in `mkosi.extra/usr/lib/systemd/system-preset/`
(e.g. `20-example.preset`): the image disables every unit no preset enables.
Per-user units are left as their packages set them; a flavor that installs a
package enabling one disables it in `mkosi.extra/usr/lib/systemd/user-preset/`
unless the flavor means to enable it.

Image names (`scripts/images.py`): a base is named by its directory in
`bases/` (`origin-linux-13-minimal`). A
flavor without `versions` builds the image `example`; with versions `1.35`
and `1.36` it builds `example-1-35` and `example-1-36`; with a file `image`,
the name in it (`standard` builds `origin-linux-13`). Names are unique. Build
one with `sudo scripts/build.sh example-1-35`, and boot-test it with
`scripts/boot-test.sh out/example-1-35/example-1-35.qcow2`.
`scripts/images.py list` shows all images with their base, flavor and version,
and `scripts/images.py resolve example-1-35` one of them; CI and the scheduled
workflow build every one of them. The build checks of its base apply to a
flavor too.

### `standard`: `origin-linux-13`

The image for an ordinary instance, and the one the plain name
`origin-linux-13` stands for. It is `origin-linux-13-minimal` (same snapshot,
same configuration, same boot path) plus these packages and their
dependencies, without recommends, documentation or man pages:

| Package | Why |
|---|---|
| `iputils-ping`, `traceroute`, `bind9-dnsutils` | `ping`, `traceroute`, `dig`/`host`/`nslookup`. |
| `curl`, `wget`, `netcat-openbsd`, `tcpdump` | HTTP and socket debugging. |
| `nano`, `vim-tiny`, `less` | Editing and paging. `vim` runs `vim-tiny` (an alternative of low priority, so the `vim` package takes it over); the `editor` default stays Debian's (`nano`). |
| `bash-completion` | Completion for interactive shells. |
| `procps`, `psmisc`, `lsof`, `htop` | `ps`/`top`/`free`, `killall`/`pstree`, open files, a process view. |
| `rsync`, `gnupg`, `file`, `unzip`, `xz-utils` | Everyday file handling; `gpg` for third-party APT keys. |

Debian 13's `ping` has neither a capability nor setuid: without root, it
sends its echo requests over the unprivileged ICMP socket that
`net.ipv4.ping_group_range` opens. Debian sets that in
`linux-sysctl-defaults`, which `iputils-ping` recommends, along with its
other default sysctls; the flavor sets only this one
(`/usr/lib/sysctl.d/60-origin-ping.conf`, every group), so its other sysctls
stay those of the minimal image.

It enables no unit the minimal image doesn't. gnupg enables its per-user
sockets (`gpg-agent*.socket`, `dirmngr.socket`) when installed; the flavor's
user preset disables them, and `gpg` starts its agent itself when it needs it.
The build checks fail on any enabled unit of the flavor's packages.

The boot test also checks that the tools are on the default user's `PATH`,
that `dig` resolves a public name through the instance's resolver, that
`curl` fetches over HTTPS, and that `ping` works without root (on loopback:
QEMU's user networking passes no ICMP).

### `kubernetes`: Kubernetes nodes

One image per Kubernetes minor version, for workers (and control planes) that
join a cluster with kubeadm: `kubernetes-1-35`, `kubernetes-1-36` and
`kubernetes-1-37`. Each is `origin-linux-13-minimal` (same snapshot, same
packages and configuration) plus:

- containerd 2.x: `containerd.io` from Docker's repository, because Debian 13
  ships containerd 1.7 and Kubernetes 1.36 dropped support for containerd 1.x.
  `SystemdCgroup = true`; its sandbox (pause) image is the one the image's
  kubeadm uses, written at build time.
- `kubelet`, `kubeadm`, `kubectl`, `cri-tools` and `kubernetes-cni` of that
  minor from pkgs.k8s.io; kubelet, kubeadm and kubectl are held. The image keeps
  the minor's repository (`/etc/apt/sources.list.d/kubernetes.sources`) and
  Docker's, each with its keyring. The keys are pinned in this repository:
  pkgs.k8s.io `DE15B14486CD377B9E876E1A234654DA9A296436`, Docker
  `9DC858229FC7DD38854AE2D88D81803C0EBFCD88`.
- `overlay` and `br_netfilter` loaded at boot, `net.ipv4.ip_forward=1` and
  `net.bridge.bridge-nf-call-iptables=1`, no swap.
- `/etc/default/kubelet` with `KUBELET_EXTRA_ARGS=--cloud-provider=external`:
  the cloud controller manager in the cluster initializes the node.
- `containerd` and `kubelet` enabled. The kubelet starts only once kubeadm has
  written `/var/lib/kubelet/config.yaml` (`kubeadm init` or `join` then starts
  it); before that it isn't running, instead of restarting every few seconds.
- `origin-kubernetes-join.service`, which joins a node of an Origin Cloud
  managed cluster on its first boot (`/usr/libexec/origin/kubernetes-join`).
  The node's user data, a `#cloud-config` of comments headed
  `# Origin Cloud Kubernetes node`, names its cluster in a line
  `# ORIGINCLOUD_KUBERNETES_CLUSTER=//kubernetes.origincloudapis.eu/projects/…/clusters/…`.
  The script takes the instance's credential from the metadata service, asks
  the cluster's `generateNodeJoinToken` method of
  `https://kubernetes.origincloudapis.eu` for the endpoint, the cluster's CA
  and a single-use bootstrap token, and runs `kubeadm join` with them (file
  discovery). The credential goes only to that host, whatever the user data
  says. The token stays in memory and under `/run`:
  `/etc/kubernetes/bootstrap-kubelet.conf` is a link there during the join,
  and both are removed after it. Origin answers once per instance, so a node
  whose join failed is replaced, not retried; `journalctl -u
  origin-kubernetes-join` says why it failed. An instance whose user data
  names no cluster, and a node that has joined, skip the unit; on any other
  cluster, run `kubeadm join` yourself as before.
- Nothing cluster-specific: no token, endpoint, certificate, kubeconfig or
  container image. CNI plugins, the cloud controller manager and CSI drivers
  are installed into the cluster, not the image.

The exact versions are pinned in `mkosi.profiles/kubernetes/versions.lock`
(the newest patch release of each minor, and the newest containerd.io 2.x).
`mkosi.profiles/kubernetes/update-lock.py` moves them forward, and refreshes the
keyrings when the publisher re-signs the same key (a new expiry date). Each
keyring holds only its pinned key: if the publisher's key file holds another
key, or the key itself changed, the script fails until a person updates it. A
package the lock doesn't pin fails the build; nothing is installed unpinned.

A refreshed keyring reaches nodes only by reimaging: a node keeps the keyring
its image was built with, and once that key expires, `apt update` on the node
fails for that repository. A changed keyring therefore releases the flavor's
images (see [Releases](#releases)).

The boot test checks that the join unit ran and did nothing (its user data
names no cluster); `mkosi.profiles/kubernetes/test_kubernetes_join.py` tests
the script itself. The live join is checked on Origin Cloud.

The boot test also runs `kubeadm init` for the image's own Kubernetes version,
with every preflight check (none ignored), waits for the API server's
`/readyz`, and runs `kubeadm reset`.

**Adding or dropping a minor** is one line in `mkosi.profiles/kubernetes/versions`:
add the new minor, drop the oldest. Keep the three newest. Then run
`mkosi.profiles/kubernetes/update-lock.py` (it needs python3, dpkg and gpg) and
commit `versions.lock` with it, so that the new minor is pinned; CI builds and
tests it, and the next scheduled run releases it. Check that the pinned
containerd supports the new minor
([containerd's Kubernetes support](https://github.com/containerd/containerd/blob/main/RELEASES.md#kubernetes-support)).

## Releases

A tag `<image>-<YYYYMMDD>[.<n>]` releases that image: `origin-linux-13-20261217`
(standard), then `origin-linux-13-20261217.1` for a second release the same
day; `origin-linux-13-minimal-20261217` releases the minimal image. The
release workflow builds the image from the tagged commit, checks and
boot-tests it, and creates the GitHub release with:

- `<image>-amd64.qcow2`, the image, such as `origin-linux-13-amd64.qcow2` or
  `origin-linux-13-minimal-amd64.qcow2`;
- `<image>-amd64.spdx.json`, its SBOM;
- `SHA256SUMS` for both.

The asset names carry no date; the tag does. They are the names the
packages.origincloud.eu publisher reads.

The scheduled workflow runs daily: it moves every pin forward
(`scripts/update-pins.sh`: the newest snapshot, and each flavor's
`update-lock.py`), builds every image from them, and releases an image when its
package list differs from its last release (a Debian update, or a new patch
release of Kubernetes or containerd), when its repository keyrings differ
from its last release's, when its base (such as `origin-linux-13-minimal`) is
released, which releases every image built on that base, or when its last release is
30 days old. It first commits the new pins to `main` and tags that
commit, so a tag always rebuilds what it released. The new pins travel between
its jobs as a patch, which `scripts/apply-pins.sh` applies only if it changes
nothing but the snapshot, the flavors' `versions.lock` and their keyrings.

Flavor images are tagged and released the same way: `kubernetes-1-36-20261215`
releases `kubernetes-1-36-amd64.qcow2`, its SBOM and `SHA256SUMS`, and the
release notes name the Kubernetes patch version (`v1.36.8`) and containerd.

Only a commit on `main` is released: the release workflow fails for a tag on
any other commit, before it builds anything.

Every release, tagged by hand or by the scheduled workflow, then ends up at
`https://packages.origincloud.eu/images/<image>/release-<YYYYMMDD>[.<n>]/`:
the job `publish-packages` (`.github/workflows/publish-packages.yml`) starts
the publisher and waits for it, and fails the workflow when the publish
fails. Rerunning that job publishes again; what was already published with the
same bytes is skipped. Origin imports the image from there.

To publish a release by hand, for example one whose scheduled run was
cancelled after it tagged the release but before it published it, run the
`publish-packages` workflow from `main` with the release's tag
(`gh workflow run publish-packages.yml --ref main -f tag=<tag>`). The release
must exist and be published.

The job runs in the environment `packages-dispatch` and authenticates as the
packages dispatch GitHub App, with the environment's variable
`PACKAGES_DISPATCH_APP_ID` and its secret `PACKAGES_DISPATCH_APP_PRIVATE_KEY`.
The environment's deployment policy allows only `main` and protected tags, so
a workflow on another branch can't read the key. A maintainer creates the
environment and sets both; without them the release is created but not
published.
