#!/bin/bash
# Checks of the kubernetes flavor in a booted instance, run as root by
# scripts/boot-test.sh after the base's guest-checks.sh: the node as it boots
# (containerd running, the kubelet enabled but waiting for a join), then
# `kubeadm init` for the image's own Kubernetes version with no ignored
# preflight checks, the API server's /readyz, `kubeadm join`'s discovery with
# the join unit's files, and `kubeadm reset`. Needs egress to registry.k8s.io
# for the control plane images.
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

kubernetes=$(kubeadm version -o short)
echo "      Kubernetes $kubernetes, containerd $(containerd --version | awk '{print $3}')"

# The node before a join.
check "containerd running" systemctl is-active --quiet containerd
check "crictl reaches containerd" bash -c 'crictl info >/dev/null'
check "kubelet enabled" systemctl is-enabled --quiet kubelet
check "kubelet not running before a join" bash -c '! systemctl is-active --quiet kubelet'
# The boot test's user data names no cluster: the join unit ran and did nothing.
check "origin-kubernetes-join enabled" systemctl is-enabled --quiet origin-kubernetes-join
check "origin-kubernetes-join didn't fail without a cluster in the user data" \
    wait_for 60 bash -c '
        eval "$(systemctl show -p ConditionTimestampMonotonic -p ConditionResult \
            -p ActiveState -p Result origin-kubernetes-join)"
        [ "${ConditionTimestampMonotonic:-0}" != 0 ] &&
            { [ "$ConditionResult" = no ] || { [ "$ActiveState" = active ] && [ "$Result" = success ]; }; }'
check "overlay and br_netfilter loaded" bash -c 'lsmod | grep -qw ^overlay && lsmod | grep -qw ^br_netfilter'
check "net.ipv4.ip_forward = 1" test "$(sysctl -n net.ipv4.ip_forward)" = 1
check "net.bridge.bridge-nf-call-iptables = 1" test "$(sysctl -n net.bridge.bridge-nf-call-iptables)" = 1
check "no swap" test -z "$(swapon --noheadings --show)"
# The kubelet package's empty .kubelet-keep markers are the only files allowed
# there before a join (see check-image.sh); anything else is printed.
check "no kubeconfig, certificates or kubelet configuration" bash -c '
    files=$(find /etc/kubernetes /var/lib/kubelet ! -type d ! \( -name .kubelet-keep -empty \) 2>/dev/null)
    [ -z "$files" ] || { sed "s/^/      found: /" <<<"$files"; exit 1; }'

# A control plane on this node: the image's kubeadm, every preflight check.
log=$(mktemp)
if kubeadm init --kubernetes-version "$kubernetes" >"$log" 2>&1; then
    echo "ok    kubeadm init $kubernetes (no ignored preflight checks)"
    grep -E '^\s*\[WARNING' "$log" | sed 's/^/      /'
    readyz() {
        [ "$(kubectl --kubeconfig /etc/kubernetes/admin.conf get --raw /readyz 2>/dev/null)" = ok ]
    }
    check "API server answers /readyz with ok" wait_for 120 readyz
    check "kubelet running with --cloud-provider=external" \
        bash -c 'tr "\0" " " </proc/"$(pidof kubelet)"/cmdline | grep -q -- "--cloud-provider=external"'
    check "containerd's sandbox image is the one kubeadm pulled" bash -c '
        want=$(kubeadm config images list --kubernetes-version "$0" 2>/dev/null | grep /pause:)
        [ -n "$want" ] && grep -q "sandbox = '\''$want'\''" /etc/containerd/config.toml' "$kubernetes"
    # The files origin-kubernetes-join hands kubeadm, against this API server:
    # kubeadm join's preflight discovers the cluster through them and reads its
    # configuration with the token. This node is a control plane already, hence
    # the ignored checks.
    joins() {
        kubeadm token create --ttl 5m | timeout 60 python3 -B -c '
import importlib.machinery, importlib.util, subprocess, sys, tempfile
loader = importlib.machinery.SourceFileLoader("kj", "/usr/libexec/origin/kubernetes-join")
kj = importlib.util.module_from_spec(importlib.util.spec_from_loader("kj", loader))
loader.exec_module(kj)
server = subprocess.check_output(
    ["kubectl", "--kubeconfig", "/etc/kubernetes/admin.conf", "config", "view",
     "-o", "jsonpath={.clusters[0].cluster.server}"], text=True)
answer = kj.Answer(kj.json.dumps({
    "endpoint": server, "clusterCaCertificate": open("/etc/kubernetes/pki/ca.crt").read(),
    "token": sys.stdin.read().strip(), "expireTime": "2100-01-01T00:00:00Z"}))
with tempfile.TemporaryDirectory(dir="/run") as run_dir:
    config = kj.write_join_files(run_dir, answer)
    sys.exit(subprocess.call(["kubeadm", "join", "phase", "preflight",
                              "--ignore-preflight-errors=all", "--config", config]))
' >"$log" 2>&1 || { grep -v WARNING "$log" | sed 's/^/      /'; return 1; }
    }
    check "kubeadm join accepts origin-kubernetes-join's files" joins
else
    echo "FAIL  kubeadm init $kubernetes"
    sed 's/^/      /' "$log"
    journalctl -b --no-pager -u kubelet -u containerd | tail -n 80
    failed=1
fi

if kubeadm reset --force >"$log" 2>&1; then
    echo "ok    kubeadm reset"
else
    echo "FAIL  kubeadm reset"
    sed 's/^/      /' "$log"
    failed=1
fi
check "no kubeconfig after kubeadm reset" test ! -e /etc/kubernetes/admin.conf
check "kubelet not running after kubeadm reset" \
    wait_for 30 bash -c '! systemctl is-active --quiet kubelet'
rm -f "$log"

exit "$failed"
