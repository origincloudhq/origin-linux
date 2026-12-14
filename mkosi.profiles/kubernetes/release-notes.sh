#!/bin/bash
# Lines for the release notes of a kubernetes image (scripts/release.sh):
# the Kubernetes patch version it carries, and its containerd.
#
#   release-notes.sh PACKAGES
#
# PACKAGES is "name version architecture" per line (scripts/sbom.py packages).
set -euo pipefail

version() { awk -v p="$1" '$1 == p { print $2 }' "$2"; }

kubelet=$(version kubelet "$1")
containerd=$(version containerd.io "$1")
echo "**Kubernetes v${kubelet%%-*}**: \`kubelet\`, \`kubeadm\` and \`kubectl\` \`$kubelet\` from pkgs.k8s.io (held), \`cri-tools\` \`$(version cri-tools "$1")\`, \`kubernetes-cni\` \`$(version kubernetes-cni "$1")\`."
echo
echo "- containerd: \`containerd.io\` \`$containerd\` (Docker's repository), \`SystemdCgroup = true\`."
