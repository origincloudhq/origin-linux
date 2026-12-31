#!/usr/bin/env python3
"""Boot test of origin-linux-13-container, run by scripts/boot-test.sh.

    boot-test.py IMAGE.qcow2 IMAGE

Boots the image in QEMU/KVM with UEFI firmware (the image has no BIOS path)
on an 8 GiB copy-on-write disk, reboots it once through the guest agent, and
shuts it down through the guest agent.

The image has no shell and no login, so nothing can be run in the instance
from outside. The checks run as two units the test passes to the instance as
system credentials by SMBIOS (systemd.extra-unit.*, boot-test/): the image
itself is not changed, and doesn't carry them. Once the boot has finished,
they run fixed commands of the image (findmnt, systemctl, networkctl, ...)
and write their output to a virtio serial port, which this script reads and
judges. The kernel's output is read from the serial console, ttyS0. The
guest agent is checked from the host: it answers ping, info, fsfreeze and
shutdown, and refuses guest-exec, guest-file-open and the like.

A container runs end to end: boot_services.py serves a small image of several
layers from a registry of the test's own and stubs the metadata service, whose
image config names that image. origin-container-supervisor pulls and runs it,
and the test waits for the container's output on the serial console, which also
says that the container has every layer's file. A sidecar of the same image
serves a page on the loopback: the container has to reach it at its start, and
once more when it is told to stop, at the reboot and at the shutdown, because a
sidecar outlives the main container. The supervisor pulls
over HTTPS only, so the instance has to trust the registry's certificate: the
test passes it as one more system credential, with a drop-in that has
containerd, which does the pull, read it (SSL_CERT_FILE). The image has no
setting for this and is not changed.

systemd-repart, which creates the state partition for /var, takes minutes on a
slow disk and a moment on the test's. One more drop-in holds it for
REPART_DELAY seconds, longer than the 90 s systemd waits for a device by
default: the boot has to wait for /var, not fail. (The credentials are the
virtual machine's, so the second boot is held too.)

The instance has two network interfaces (boot_network.py), the primary second
on the bus, and the metadata stub describes them. The first boot has to apply
the document; at the second it can't be applied, and the instance has to come
up with the primary alone. Then the image boots once more with one interface,
on a platform without the document.

Needs /dev/kvm, qemu-system-x86_64, qemu-img, OVMF, openssl and a static
busybox (busybox-static).
"""

import base64
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "scripts"))
import boot_network  # noqa: E402
from boot_services import LAYERS, Metadata, Registry, TestImage, static_busybox  # noqa: E402
from qga import Agent, AgentError  # noqa: E402

BOOT_TIMEOUT = int(os.environ.get("BOOT_TIMEOUT", "300"))
OVMF_CODE = os.environ.get("OVMF_CODE", "/usr/share/OVMF/OVMF_CODE_4M.fd")
OVMF_VARS = os.environ.get("OVMF_VARS", "/usr/share/OVMF/OVMF_VARS_4M.fd")
# Seconds systemd-repart is held at boot: more than DefaultDeviceTimeoutSec (90 s).
REPART_DELAY = 120
REPART_DROPIN = f"[Service]\nExecStartPre=/usr/bin/sleep {REPART_DELAY}\n"
STATE_CONF = HERE / "mkosi.extra/usr/lib/repart.d/50-state.conf"
DISK_BYTES = 8 * 1024**3
UNITS = ("origin-boot-wait.service", "origin-boot-check.service")
REFUSED = ("guest-exec", "guest-exec-status", "guest-file-open", "guest-file-read",
           "guest-get-osinfo", "guest-network-get-interfaces", "guest-set-user-password")

# The registry's certificate in the instance, and what makes containerd trust it.
REGISTRY_CA = "origin-boot-test.registry-ca"
CONTAINERD_DROPIN = f"[Service]\nEnvironment=SSL_CERT_FILE=/run/credentials/@system/{REGISTRY_CA}\n"
# The sidecar's port on the loopback, which all containers share.
SIDECAR_PORT = 8081
# What the test container runs: it writes to both streams, counts the image's
# layers by the file each one has, waits until the sidecar answers, and on
# SIGTERM asks the sidecar once more before it ends.
CONTAINER_SCRIPT = f"""
ask() {{ /bin/busybox wget -q -T 5 -O - http://127.0.0.1:{SIDECAR_PORT}/answer; }}
trap 'echo "$ORIGIN_BOOT_TEST at stop: $(ask)"; exit 0' TERM
echo "$ORIGIN_BOOT_TEST to stdout"
echo "$ORIGIN_BOOT_TEST to stderr" >&2
set -- /layers/*
echo "$ORIGIN_BOOT_TEST has $# layers"
until answer=$(ask); do /bin/busybox sleep 1; done
echo "$ORIGIN_BOOT_TEST at start: $answer"
{boot_network.REPORT_SCRIPT}
/bin/busybox sleep 86400 &
wait
"""
# What the sidecar runs. As PID 1 it would ignore a SIGTERM it doesn't handle.
SIDECAR_SCRIPT = f"""
trap 'exit 0' TERM
/bin/busybox mkdir -p /www
echo "the sidecar" > /www/answer
echo "$ORIGIN_BOOT_TEST to stdout"
/bin/busybox httpd -f -p 127.0.0.1:{SIDECAR_PORT} -h /www &
wait
"""

failed = False


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    print(f"{'ok  ' if ok else 'FAIL'}  {desc}{f' ({detail})' if detail and not ok else ''}")
    if not ok:
        failed = True


def credential(name: str, data: bytes) -> list[str]:
    value = base64.b64encode(data).decode()
    return ["-smbios", f"type=11,value=io.systemd.credential.binary:{name}={value}"]


def sections(report: str) -> dict[str, list[str]]:
    """The lines of one boot's report, by section ("== name")."""
    result: dict[str, list[str]] = {}
    name = ""
    for line in report.splitlines():
        if line.startswith("== "):
            name = line[3:].strip()
            result[name] = []
        elif name:
            result[name].append(line.rstrip())
    return result


def check_system(s: dict[str, list[str]], failed_unit: str | None = None) -> None:
    """The boot finished, and no unit failed but the one that has to."""
    system = s.get("system", [])
    if failed_unit is None:
        check("systemctl is-system-running = running", system[:1] == ["running"], " ".join(system))
    else:
        # origin-boot-wait.service is the test's own: "degraded" fails it.
        failed_units = {line.split()[0] for line in system[1:] if line} - {"origin-boot-wait.service"}
        check(f"{failed_unit} failed, and nothing else",
              system[:1] == ["degraded"] and failed_units == {failed_unit}, " ".join(system))


def judge(boot: int, s: dict[str, list[str]], failed_unit: str | None = None) -> dict[str, str]:
    """Check one boot's report; returns what the next boot is compared with."""
    print(f"Checks in the instance, boot {boot}:")
    check_system(s, failed_unit)
    kernel = s.get("kernel", [])
    check("the kernel command line has the root hash", any("roothash=" in line for line in kernel))
    root = (s.get("root") or [""])[0].split()
    check("/ is /dev/mapper/root, erofs, read-only",
          len(root) == 3 and root[0] == "/dev/mapper/root" and root[1] == "erofs"
          and root[2].split(",")[0] == "ro", " ".join(root))
    verity = s.get("verity", [])
    check("/dev/mapper/root is a dm-verity device",
          len(verity) == 2 and verity[0] == "root" and verity[1].startswith("CRYPT-VERITY-"),
          " ".join(verity))
    shells = s.get("shells", [])
    check("no shell: /bin/sh, bash, dash and busybox don't exist",
          len(shells) == 6 and all("No such file or directory" in line for line in shells),
          "; ".join(shells))
    var = (s.get("var") or [""])[0].split()
    check("/var is ext4", var[:1] == ["ext4"], " ".join(var))
    state_uuid = re.search(r"^UUID=(\S+)$", STATE_CONF.read_text(), re.M)[1]
    check("/var is the state partition", var[2:] == [state_uuid], " ".join(var))
    disk = {line.split()[0]: line.split() for line in s.get("disk", []) if line.split()}
    state = next((v for v in disk.values() if v[3:4] == ["state"]), None)
    end = int(state[1]) * 512 + int(state[2]) if state else 0
    check("the state partition reaches the end of the 8 GiB disk",
          state is not None and DISK_BYTES - end <= 1024 * 1024, f"ends at {end}")
    volatile = {line.split()[0]: line.split()[1] for line in s.get("volatile", []) if len(line.split()) == 2}
    for target in ("/tmp", "/run", "/etc/machine-id"):
        check(f"{target} is in RAM (tmpfs)", volatile.get(target) == "tmpfs", volatile.get(target, "-"))
    journal = s.get("journal", [])
    check("the journal is in /run/log/journal, not on /var",
          "/run/log/journal" in journal and any("/var/log/journal" in line and "No such file" in line
                                                for line in journal), "; ".join(journal))
    units = s.get("units", [])
    check("containerd, the supervisor, the guest agent, networkd, resolved and timesyncd are active",
          units[:6] == ["active"] * 6, " ".join(units[:6]))
    check("systemd-repart succeeded", "Result=success" in units, " ".join(units[6:]))
    repart = dict(line.split("=", 1) for line in units[6:] if "=" in line)
    held = (int(repart.get("ActiveEnterTimestampMonotonic") or 0)
            - int(repart.get("InactiveExitTimestampMonotonic") or 0)) / 1e6
    check(f"systemd-repart was held for {REPART_DELAY}s", held >= REPART_DELAY, f"{held:.1f}s")
    containerd = s.get("containerd", [])
    check("containerd answers (ctr version)",
          "Server:" in containerd and any(line.strip().startswith("Version:") for line in containerd))
    network = "\n".join(s.get("network", []))
    check("the network came up by DHCP", "DHCPv4" in network and "routable" in network)
    servers = [line for line in s.get("dns-servers", []) if re.match(r"Link \d+ \(e\S+\): \S", line)]
    check("one interface has DNS servers, the primary's", len(servers) == 1 and "169.254.169.3" in servers[0],
          "; ".join(s.get("dns-servers", [])))
    dns = s.get("dns", [])
    check("DNS lookup of deb.debian.org", any(line.startswith("deb.debian.org:") for line in dns),
          "; ".join(dns))
    machine_id = (s.get("machine-id") or [""])[0]
    check("a machine-id", re.fullmatch(r"[0-9a-f]{32}", machine_id) is not None, machine_id)
    return {"var": var[1] if len(var) > 1 else "", "kernel": kernel[0] if kernel else ""}


def wait_for(path: Path, pattern: str, count: int, qemu: subprocess.Popen, timeout: int = BOOT_TIMEOUT) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and qemu.poll() is None:
        if path.exists() and len(re.findall(pattern, path.read_text(errors="replace"))) >= count:
            return True
        time.sleep(1)
    return False


def container_config(image: str, marker: str) -> dict:
    """The image config of the test: schema version 2, with a sidecar."""
    return {"image": image, "command": ["/bin/busybox", "sh", "-c"], "args": [CONTAINER_SCRIPT],
            "env": {"ORIGIN_BOOT_TEST": marker},
            "sidecars": [{"name": "helper", "image": image, "command": ["/bin/busybox", "sh", "-c"],
                          "args": [SIDECAR_SCRIPT], "env": {"ORIGIN_BOOT_TEST": marker}}]}


def check_container(boot: int, console: Path, marker: str, metadata: Metadata, qemu: subprocess.Popen) -> None:
    print(f"The container, boot {boot}:")
    for stream in ("stdout", "stderr"):
        # The supervisor's own line, "<time>Z stdout: ...": the journal, which
        # this test forwards to the console too, has the text in another form.
        line = rf"\dZ {stream}: {marker} to {stream}\b"
        check(f"the container's {stream} is on the serial console", wait_for(console, line, boot, qemu, 120))
    check(f"the container has all {LAYERS} layers of its image",
          wait_for(console, rf"\dZ stdout: {marker} has {LAYERS} layers\b", boot, qemu, 30))
    check("the sidecar's output is on the serial console, under its name",
          wait_for(console, rf"\dZ helper/stdout: {marker} to stdout\b", boot, qemu, 30))
    check("the container reaches the sidecar on the loopback",
          wait_for(console, rf"\dZ stdout: {marker} at start: the sidecar\b", boot, qemu, 60))
    check("the metadata stub served the image config for a session token", metadata.configs_served >= boot,
          "; ".join(metadata.requests))


def check_network(console: Path, marker: str, qemu: subprocess.Popen, start: int = 0) -> boot_network.State:
    """What the container reports of the instance's network, from the console's
    position `start` on."""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and qemu.poll() is None:
        log = console.read_text(errors="replace")[start:]
        if re.search(rf"\dZ stdout: {marker} net end\b", log):
            break
        time.sleep(1)
    else:
        check("the container reports the instance's network", False)
    return boot_network.State(console.read_text(errors="replace")[start:], marker)


def primary_netdev(port: int) -> str:
    """The primary's network, with 169.254.169.254 in it, where QEMU relays each
    connection to port 80 to the metadata stub."""
    relay = shlex.join([sys.executable, str(HERE / "boot_services.py"), "relay", str(port)])
    return (f"user,id=primary,ipv4=on,ipv6=on,{boot_network.PRIMARY_NET},"
            f"guestfwd=tcp:169.254.169.254:80-cmd:{relay.replace(',', ',,')}")


def agent(sock: Path) -> Agent:
    deadline = time.monotonic() + 60
    while True:
        try:
            return Agent(str(sock), 10)
        except (OSError, ConnectionError):
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def check_agent(sock: Path) -> None:
    print("The guest agent, from the host:")
    try:
        a = agent(sock)
    except (OSError, ConnectionError) as e:
        check("the guest agent answers", False, str(e))
        return
    try:
        a.call("guest-ping")
        check("guest-ping", True)
        enabled = {c["name"] for c in a.call("guest-info")["supported_commands"] if c["enabled"]}
        print(f"      enabled: {' '.join(sorted(enabled))}")
        check("guest-shutdown and guest-fsfreeze-* are enabled",
              {"guest-shutdown", "guest-fsfreeze-freeze", "guest-fsfreeze-thaw"} <= enabled)
        check("nothing that runs or reads something is enabled",
              not any(c.startswith(("guest-exec", "guest-file-", "guest-get-", "guest-network-"))
                      for c in enabled))
        check("guest-fsfreeze-status = thawed", a.call("guest-fsfreeze-status") == "thawed")
        for command in REFUSED:
            try:
                a.call(command, {"path": "/etc/shadow"} if command == "guest-file-open" else None)
                check(f"{command} is refused", False, "it answered")
            except AgentError as e:
                check(f"{command} is refused", "disabled" in str(e) or "CommandNotFound" in str(e), str(e))
    finally:
        a.close()


def shutdown(sock: Path, mode: str) -> None:
    a = agent(sock)
    a.send("guest-shutdown", {"mode": mode})
    a.close()


class Instance:
    """The image in QEMU, on a disk of its own in `work`."""

    def __init__(self, img: Path, work: Path, networks: list[tuple[str, str]], smbios: list[str]) -> None:
        """`networks` has a netdev (its id first) and a MAC address for each
        network card, in their order on the bus."""
        work.mkdir()
        self.sock, self.console, self.report = work / "qga.sock", work / "console.log", work / "check.log"
        disk, vars_fd = work / "disk.qcow2", work / "vars.fd"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(img), str(disk), "8G"],
                       check=True)
        vars_fd.write_bytes(Path(OVMF_VARS).read_bytes())
        cards: list[str] = []
        for netdev, mac in networks:
            name = re.search(r"\bid=(\w+)", netdev)[1]
            cards += ["-netdev", netdev, "-device", f"virtio-net-pci,netdev={name},mac={mac}"]
        self.qemu = subprocess.Popen([
            "qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-smp", "2", "-m", "2048",
            "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={OVMF_CODE}",
            "-drive", f"if=pflash,format=raw,unit=1,file={vars_fd}",
            "-display", "none", "-monitor", "none", "-serial", f"file:{self.console}",
            "-drive", f"if=virtio,format=qcow2,file={disk}",
            *cards,
            "-device", "virtio-serial",
            "-chardev", f"socket,id=qga0,path={self.sock},server=on,wait=off",
            "-device", "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
            "-chardev", f"file,id=check,path={self.report}",
            "-device", "virtserialport,chardev=check,name=org.origincloud.boot-check",
            "-device", "virtio-rng-pci",
            *smbios,
        ])

    def sections(self) -> dict[str, list[str]]:
        """The report of the last boot."""
        text = self.report.read_text(errors="replace")
        return sections(text.split("ORIGIN-BOOT-CHECK-BEGIN")[-1].split("ORIGIN-BOOT-CHECK-END")[0])

    def power_down(self) -> None:
        if self.qemu.poll() is None:
            shutdown(self.sock, "powerdown")
            try:
                self.qemu.wait(120)
                check("the instance shuts down through the guest agent", True)
            except subprocess.TimeoutExpired:
                check("the instance shuts down through the guest agent", False, "still running after 120s")

    def print_logs(self) -> None:
        for title, path in (("Serial console", self.console), ("Checks' output", self.report)):
            print(f"{title}:")
            print(path.read_text(errors="replace") if path.exists() else "(none)")

    def kill(self) -> None:
        if self.qemu.poll() is None:
            self.qemu.kill()
            self.qemu.wait()


def boot_single(img: Path, work: Path, metadata: Metadata, marker: str, smbios: list[str]) -> None:
    """Boot the image with one interface, on a platform that has no network
    document: it has to start as it did before there was one."""
    metadata.network = None
    asked = metadata.requests.count("GET /origin/v1/network -> 404")
    instance = Instance(img, work, [(primary_netdev(metadata.port), boot_network.PRIMARY_MAC)], smbios)
    try:
        if not wait_for(instance.report, "ORIGIN-BOOT-CHECK-END", 1, instance.qemu):
            check(f"the checks in the instance reported within {BOOT_TIMEOUT}s", False)
        else:
            check_system(instance.sections())
            check("the image asked for the network document, once",
                  metadata.requests.count("GET /origin/v1/network -> 404") == asked + 1)
            check("the container runs",
                  wait_for(instance.console, rf"\dZ stdout: {marker} to stdout\b", 1, instance.qemu, 120))
            boot_network.judge_single(check, check_network(instance.console, marker, instance.qemu))
            instance.power_down()
        if failed:
            instance.print_logs()
    finally:
        instance.kill()


def main() -> None:
    img = Path(sys.argv[1]).resolve()
    image = sys.argv[2]
    work = Path(tempfile.mkdtemp())

    marker = f"origin-boot-test-{secrets.token_hex(8)}"
    registry = Registry(TestImage(static_busybox()), boot_network.HOST, work)
    metadata = Metadata(container_config(registry.name, marker), boot_network.DOCUMENT)
    registry.start()
    metadata.start()

    smbios: list[str] = []
    for unit in UNITS:
        smbios += credential(f"systemd.extra-unit.{unit}", (HERE / "boot-test" / unit).read_bytes())
    smbios += credential("systemd.unit-dropin.multi-user.target~50-origin-boot-test",
                         b"[Unit]\nWants=origin-boot-wait.service\n")
    smbios += credential(REGISTRY_CA, registry.ca)
    smbios += credential("systemd.unit-dropin.containerd.service~50-origin-boot-test", CONTAINERD_DROPIN.encode())
    # The journal on the serial console too, for the log of a failed test.
    smbios += ["-smbios", "type=11,value=io.systemd.stub.kernel-cmdline-extra="
               "systemd.journald.forward_to_console=1"]

    start = time.monotonic()
    instance = Instance(img, work / "two-interfaces", [
        # The primary is second: the image has to find it by the document.
        (f"user,id=further,ipv4=on,ipv6=on,{boot_network.FURTHER_NET}", boot_network.FURTHER_MAC),
        (primary_netdev(metadata.port), boot_network.PRIMARY_MAC),
    ], [
        *smbios,
        *credential("systemd.unit-dropin.systemd-repart.service~50-origin-boot-test", REPART_DROPIN.encode()),
        *credential("sysctl.extra", boot_network.FORWARDING_SYSCTLS.encode()),
    ])
    qemu, sock, console, report = instance.qemu, instance.sock, instance.console, instance.report
    seconds = ""
    results: list[dict[str, str]] = []
    try:
        print(f"::group::Boot {image} (UEFI)")
        booted_at = 0  # where this boot begins on the console
        for boot in (1, 2):
            if not wait_for(report, "ORIGIN-BOOT-CHECK-END", boot, qemu, BOOT_TIMEOUT + REPART_DELAY):
                check(f"boot {boot}: the checks in the instance reported within {BOOT_TIMEOUT + REPART_DELAY}s", False)
                break
            if boot == 1:
                seconds = f"{time.monotonic() - start:.1f}"
                print(f"ok    boot finished, checks reported after {seconds}s "
                      f"(systemd-repart held for {REPART_DELAY}s)")
            results.append(judge(boot, instance.sections(), None if boot == 1 else "origin-network-config.service"))
            check_container(boot, console, marker, metadata, qemu)
            print(f"The network, boot {boot}, " + ("from the document:" if boot == 1 else "with a bad document:"))
            boot_network.judge(check, check_network(console, marker, qemu, booted_at), applied=boot == 1)
            if boot == 2:
                check("the log says why nothing was applied",
                      "routingTables[1]: bad table 254" in console.read_text(errors="replace"))
            if boot == 1:
                check_agent(sock)
                metadata.network = boot_network.BAD_DOCUMENT
                booted_at = len(console.read_text(errors="replace"))
                print("Reboot, through the guest agent:")
                shutdown(sock, "reboot")
        if len(results) == 2:
            check("/var is the same file system after the reboot",
                  results[0]["var"] != "" and results[0]["var"] == results[1]["var"],
                  f"{results[0]['var']} then {results[1]['var']}")
        instance.power_down()
        log = console.read_text(errors="replace")
        stops = len(re.findall(rf"\dZ stdout: {marker} at stop: the sidecar\b", log))
        check("the container still reaches the sidecar while it stops, at the reboot and at the shutdown",
              stops == 2, f"{stops} times")
        check("kernel output on the serial console (ttyS0)", "Linux version" in log)
        check("no login prompt on the serial console", not re.search(r"login:\s*$", log, re.M))
        if failed:
            instance.print_logs()
            for name, server in (("registry", registry), ("metadata stub", metadata)):
                print(f"Requests to the {name}:")
                print("\n".join(server.requests) or "(none)")
        print("::endgroup::")
        print(f"::group::Boot {image} with one interface, without a network document")
        boot_single(img, work / "one-interface", metadata, marker, smbios)
        print("::endgroup::")
    finally:
        instance.kill()
        subprocess.run(["rm", "-rf", str(work)])

    summary = (f"### Boot test: {image} ({img.name})\n\n| Firmware | Power-on to checks | Kernel |\n"
               f"|---|---|---|\n| UEFI | {seconds or 'failed'} s (systemd-repart held for {REPART_DELAY} s) | "
               f"{results[0]['kernel'] if results else ''} |\n")
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(summary + "\n")
    if failed:
        sys.exit("Boot test failed")
    print("Boot test passed")


if __name__ == "__main__":
    main()
