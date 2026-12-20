# shellcheck shell=bash
# Build checks of the kubernetes flavor. scripts/check-image.sh sources this
# after the base's checks and its own, with the image's root file system
# mounted at $r, the minor version in $version and its check function.
# shellcheck disable=SC2154

kubelet_version=$(dpkg-query --admindir="$r/var/lib/dpkg" -W -f '${Version}' kubelet 2>/dev/null)
check "kubelet, kubeadm and kubectl of Kubernetes $version (kubelet $kubelet_version)" bash -c '
    for p in kubelet kubeadm kubectl; do
        v=$(dpkg-query --admindir="$0/var/lib/dpkg" -W -f "\${Version}" "$p") || exit 1
        [[ $v == "$1".* ]] || exit 1
    done' "$r" "$version"
check "kubelet, kubeadm and kubectl held" bash -c '
    held=$(dpkg-query --admindir="$0/var/lib/dpkg" -W -f "\${db:Status-Want} \${Package}\n" kubelet kubeadm kubectl | grep -c "^hold ")
    [ "$held" = 3 ]' "$r"
check "crictl and the CNI plugins installed" \
    test -x "$r/usr/bin/crictl" -a -x "$r/opt/cni/bin/loopback"
check "containerd 2.x (containerd.io)" bash -c '
    [[ $(dpkg-query --admindir="$0/var/lib/dpkg" -W -f "\${Version}" containerd.io) == 2.* ]]' "$r"

check "pkgs.k8s.io source for Kubernetes $version, with its keyring" bash -c '
    grep -qx "URIs: https://pkgs.k8s.io/core:/stable:/v$1/deb/" "$0/etc/apt/sources.list.d/kubernetes.sources" &&
    test -s "$0/usr/share/keyrings/kubernetes-archive-keyring.gpg"' "$r" "$version"
check "Docker source for containerd.io, with its keyring" bash -c '
    grep -qx "URIs: https://download.docker.com/linux/debian" "$0/etc/apt/sources.list.d/docker.sources" &&
    test -s "$0/usr/share/keyrings/docker-archive-keyring.gpg"' "$r"

containerd_conf=$r/etc/containerd/config.toml
check "containerd: SystemdCgroup = true" grep -qE '^\s*SystemdCgroup = true$' "$containerd_conf"
kubeadm_pause=$(chroot "$r" kubeadm config images list \
    --kubernetes-version "$(chroot "$r" kubeadm version -o short)" 2>/dev/null |
    sed -n 's|^registry\.k8s\.io/pause:||p')
check "containerd: pause image is kubeadm's (pause:${kubeadm_pause:-?})" \
    grep -qE "^\s*sandbox = 'registry\.k8s\.io/pause:${kubeadm_pause:-none}'$" "$containerd_conf"
check "crictl talks to containerd" grep -qx 'runtime-endpoint: unix:///run/containerd/containerd.sock' "$r/etc/crictl.yaml"

check "overlay and br_netfilter loaded at boot" bash -c '
    grep -qx overlay "$0"/etc/modules-load.d/*.conf && grep -qx br_netfilter "$0"/etc/modules-load.d/*.conf' "$r"
check "forwarding and bridge netfilter sysctls" bash -c '
    grep -qx "net.ipv4.ip_forward = 1" "$0"/etc/sysctl.d/*.conf &&
    grep -qx "net.bridge.bridge-nf-call-iptables = 1" "$0"/etc/sysctl.d/*.conf' "$r"
check "no swap" bash -c '! grep -qE "^\s*[^#]\S*\s+\S+\s+swap\s" "$0/etc/fstab" && ! compgen -G "$0/swap*" >/dev/null' "$r"
check "/etc/default/kubelet: KUBELET_EXTRA_ARGS=--cloud-provider=external" \
    grep -qx 'KUBELET_EXTRA_ARGS=--cloud-provider=external' "$r/etc/default/kubelet"

for unit in containerd.service kubelet.service; do
    check "$unit enabled" bash -c 'systemctl --root="$0" is-enabled --quiet "$1"' "$r" "$unit"
done
check "kubelet waits for kubeadm's configuration" \
    grep -qsx 'ConditionPathExists=/var/lib/kubelet/config.yaml' "$r"/usr/lib/systemd/system/kubelet.service.d/*.conf

join_unit=$r/usr/lib/systemd/system/origin-kubernetes-join.service
check "origin-kubernetes-join.service enabled" \
    systemctl --root="$r" is-enabled --quiet origin-kubernetes-join.service
check "the join script is installed, with python3 to run it" \
    test -x "$r/usr/libexec/origin/kubernetes-join" -a -x "$r/usr/bin/python3"
check "the join runs only on a node that hasn't joined" \
    grep -qx 'ConditionPathExists=!/etc/kubernetes/kubelet.conf' "$join_unit"
check "the join isn't ordered before the kubelet (kubeadm join restarts it)" \
    bash -c '! grep -qE "^Before=.*kubelet" "$0"' "$join_unit"

# Nothing cluster-specific. The kubelet package ships two empty marker files,
# /etc/kubernetes/manifests/.kubelet-keep and /var/lib/kubelet/.kubelet-keep,
# so that dpkg keeps those directories; they are allowed while they are empty
# and owned by kubelet. Any other file there (a kubeconfig, a certificate, a
# static pod manifest, kubelet, etcd or containerd state) fails the build, and
# the check prints it.
package_markers=(
    /etc/kubernetes/manifests/.kubelet-keep:kubelet
    /var/lib/kubelet/.kubelet-keep:kubelet
)
no_cluster_state() {
    local found=0 path rel marker allowed
    while IFS= read -r -d '' path; do
        rel=${path#"$r"}
        allowed=0
        for marker in "${package_markers[@]}"; do
            if [ "$rel" = "${marker%%:*}" ] && [ ! -s "$path" ] &&
                dpkg-query --admindir="$r/var/lib/dpkg" -S "$rel" 2>/dev/null | grep -q "^${marker#*:}: "; then
                allowed=1
            fi
        done
        if [ "$allowed" = 0 ]; then
            echo "      found: $rel"
            found=1
        fi
    done < <(find "${@/#/$r}" ! -type d -print0 2>/dev/null)
    return "$found"
}
check "no kubeconfig, certificates, manifests or kubelet state (only kubelet's empty markers)" \
    no_cluster_state /etc/kubernetes /var/lib/kubelet
check "no etcd data" no_cluster_state /var/lib/etcd
check "no container images or state" no_cluster_state /var/lib/containerd
check "no kubeconfig for any user" \
    test -z "$(find "$r/root" "$r/home" "$r/etc/skel" -path '*/.kube/*' -print -quit 2>/dev/null)"
