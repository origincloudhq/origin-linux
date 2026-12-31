"""The network of boot-test.py's instance: its interfaces, the document the
metadata stub describes them with, and the checks of what the instance made of
it.

What the kernel has (addresses, routes, rules) is read with busybox's `ip` in
the test's container, which is on the instance's network: the image has no
`ip`. The container writes it to the serial console, a line at a time.
"""

import ipaddress
import re

# The primary is on the metadata service's network, because QEMU can only
# serve an address of a network card's own network. Its gateway is the host.
PRIMARY_MAC, FURTHER_MAC = "52:54:00:12:34:56", "52:54:00:65:43:21"
HOST = "169.254.169.2"
PRIMARY_NET = f"net=169.254.169.0/24,host={HOST},dhcpstart=169.254.169.15,dns=169.254.169.3"
# restrict=on: nothing is reachable through it. It still has a DHCP server, and
# sends router advertisements for its IPv6 network.
FURTHER_NET = "net=10.1.2.0/24,host=10.1.2.2,ipv6-net=2001:db8:0:2::/64,ipv6-host=2001:db8:0:2::2,restrict=on"

PRIMARY4, PRIMARY6 = "169.254.169.15", "fec0::5054:ff:fe12:3456"
FURTHER4, FURTHER6 = "10.1.2.9", "2001:db8:0:2::9"
FURTHER_MTU = 1400

DOCUMENT = {
    "interfaces": [
        {"index": 0, "macAddress": PRIMARY_MAC, "primary": True, "mtu": 1500, "addresses": [
            {"address": PRIMARY4, "prefixLength": 24, "gateway": HOST},
            {"address": PRIMARY6, "prefixLength": 64, "gateway": "fec0::2"}]},
        {"index": 1, "macAddress": FURTHER_MAC, "primary": False, "mtu": FURTHER_MTU, "addresses": [
            {"address": FURTHER4, "prefixLength": 24, "gateway": "10.1.2.2"},
            {"address": FURTHER6, "prefixLength": 64, "gateway": "2001:db8:0:2::2"}]},
    ],
    "defaultRoute": {"interfaceIndex": 0, "gateways": [HOST, "fec0::2"]},
    "dns": {"interfaceIndex": 0, "servers": ["169.254.169.3"], "searchDomains": []},
    "routingTables": [
        {"interfaceIndex": 0, "table": 10000, "rulePriority": 10000,
         "sources": [f"{PRIMARY4}/32", f"{PRIMARY6}/128"],
         "routes": [
             {"destination": "169.254.169.254/32"},
             {"destination": "169.254.169.3/32"},
             {"destination": "169.254.169.0/24"},
             {"destination": "0.0.0.0/0", "gateway": HOST},
             {"destination": "fec0::/64"},
             {"destination": "::/0", "gateway": "fec0::2"}]},
        {"interfaceIndex": 1, "table": 10001, "rulePriority": 10001,
         "sources": [f"{FURTHER4}/32", f"{FURTHER6}/128"],
         "routes": [
             {"destination": "10.1.2.0/24"},
             {"destination": "0.0.0.0/0", "gateway": "10.1.2.2"},
             {"destination": "2001:db8:0:2::/64"},
             {"destination": "::/0", "gateway": "2001:db8:0:2::2"}]},
    ],
    "pinnedRoutes": [
        {"interfaceIndex": 0, "destination": "169.254.169.254/32"},
        {"interfaceIndex": 0, "destination": "169.254.169.3/32"},
    ],
}
# One value of it can't be applied: a table of the kernel's own.
BAD_DOCUMENT = {**DOCUMENT, "routingTables": [DOCUMENT["routingTables"][0],
                                              {**DOCUMENT["routingTables"][1], "table": 254}]}

# Forwarding on, as a container runtime might set it at any time.
FORWARDING_SYSCTLS = "net.ipv4.ip_forward=1\nnet.ipv6.conf.all.forwarding=1\n"

# Somewhere neither interface's network is.
FAR4, FAR6 = "192.0.2.1", "2001:db8:ffff::1"

# Run by the test's container (busybox sh). Twice, because other writers share
# the console and may cut into a line. "get" asks the kernel where a packet
# goes: one the instance sends, by its source, and one that comes in.
REPORT_SCRIPT = f"""
report() {{
    name=$1; shift
    "$@" 2>&1 | /bin/busybox sed "s/\\t/ /g; s/^/$ORIGIN_BOOT_TEST net $name: /"
}}
ip() {{ /bin/busybox ip "$@"; }}
further=$(ip -o link | /bin/busybox sed -n 's/^[0-9]*: \\([^:@]*\\)[:@].*{FURTHER_MAC}.*/\\1/p')
for round in 1 2; do
    report link ip -o link
    report addr ip -o addr
    report route ip route show table all
    report route ip -6 route show table all
    report rule4 ip rule
    report rule6 ip -6 rule
    report forwarding /bin/busybox cat /proc/sys/net/ipv4/ip_forward /proc/sys/net/ipv6/conf/all/forwarding
    report from-primary4 ip route get {FAR4} from {PRIMARY4}
    report from-further4 ip route get {FAR4} from {FURTHER4}
    report from-further6 ip -6 route get {FAR6} from {FURTHER6}
    report forward4 ip route get {FAR4} from 10.1.2.77 iif "$further"
    report forward6 ip -6 route get {FAR6} from 2001:db8:0:2::77 iif "$further"
    /bin/busybox sleep 2
done
echo "$ORIGIN_BOOT_TEST net end"
"""


class State:
    """What one run of REPORT_SCRIPT wrote."""

    def __init__(self, console: str, marker: str) -> None:
        self.lines: dict[str, list[str]] = {}
        # The supervisor's own lines, not the journal's copy of them.
        for name, text in re.findall(rf"\dZ stdout: {marker} net ([\w-]+): (.*)", console):
            lines = self.lines.setdefault(name, [])
            if (text := " ".join(text.split())) not in lines:
                lines.append(text)
        self.names: dict[str, str] = {}
        self.links: dict[str, tuple[set[str], int]] = {}
        for line in self.lines.get("link", []):
            if m := re.match(r"\d+: ([^:@ ]+)\S* <([^>]*)> mtu (\d+) .*link/ether ([0-9a-f:]{17})", line):
                self.names[m[4]] = m[1]
                self.links[m[1]] = (set(m[2].split(",")), int(m[3]))
        # (interface, address/length), without link-local IPv6 ones.
        self.addresses: set[tuple[str, str]] = set()
        for line in self.lines.get("addr", []):
            if (m := re.match(r"\d+: (\S+) inet6? (\S+/\d+)", line)) and not m[2].startswith("fe80:"):
                self.addresses.add((m[1], m[2]))
        # (table, destination, gateway or "", interface)
        self.routes: set[tuple[str, str, str, str]] = set()
        for line in self.lines.get("route", []):
            if route := parse_route(line):
                self.routes.add(route)

    def rules(self, family: int) -> list[str]:
        return self.lines.get(f"rule{family}", [])

    def table(self, table: str) -> set[tuple[str, str, str]]:
        return {route[1:] for route in self.routes if route[0] == table}


def parse_route(line: str) -> tuple[str, str, str, str] | None:
    words = line.split()
    options = dict(zip(words[1:], words[2:]))
    if len(words) < 3 or "dev" not in options:
        return None
    gateway = options.get("via", "")
    if words[0] == "default":
        # Only a gateway tells the family of a default route.
        destination = "::/0" if ":" in gateway else "0.0.0.0/0"
    else:
        try:
            destination = str(ipaddress.ip_network(words[0]))
        except ValueError:  # local, broadcast, multicast, unreachable, ...
            return None
    return options.get("table", "main"), destination, gateway, options["dev"]


def host_rule(priority: int, source: str, table: int) -> str:
    return f"{priority}: from {source.split('/')[0]} lookup {table}"


def judge(check, state: State, *, applied: bool) -> None:
    """Check an instance with both interfaces: with DOCUMENT applied, or with
    nothing of it."""
    primary, further = state.names.get(PRIMARY_MAC), state.names.get(FURTHER_MAC)
    check("the instance has both interfaces", bool(primary and further), "; ".join(state.lines.get("link", [])))
    if not primary or not further:
        return
    has = {address for name, address in state.addresses if name == primary}
    check("the primary has its address by DHCP", f"{PRIMARY4}/24" in has, " ".join(sorted(has)))
    defaults = {route for route in state.table("main") if route[0] in ("0.0.0.0/0", "::/0")}
    check("the default routes in the main table are the primary's",
          {"0.0.0.0/0", "::/0"} == {route[0] for route in defaults}
          and {route[2] for route in defaults} == {primary}, str(sorted(defaults)))
    flags, mtu = state.links[further]
    has = {address for name, address in state.addresses if name == further}

    if not applied:
        check("the further interface is down, without an address", "UP" not in flags and not has,
              f"{flags} {has}")
        check("no route goes through the further interface", all(route[3] != further for route in state.routes),
              str(sorted(state.routes)))
        others = [rule for family in (4, 6) for rule in state.rules(family)
                  if not re.fullmatch(r"\d+: from all lookup (local|main|default)", rule)]
        check("no rule but the kernel's own", state.rules(4) != [] and others == [], "; ".join(others))
        check("no routing table of the document",
              not state.table("10000") and not state.table("10001"), str(sorted(state.routes)))
        return

    check("the further interface has the document's addresses and no other (none by DHCP, none advertised)",
          has == {f"{FURTHER4}/24", f"{FURTHER6}/64"}, " ".join(sorted(has)))
    check(f"the further interface has the document's MTU, {FURTHER_MTU}", mtu == FURTHER_MTU, str(mtu))
    names = {0: primary, 1: further}
    for table in DOCUMENT["routingTables"]:
        want = {(r["destination"], r.get("gateway", ""), names[table["interfaceIndex"]]) for r in table["routes"]}
        got = state.table(str(table["table"]))
        check(f"table {table['table']} has the document's routes and no other", got == want, str(sorted(got)))
        for source in table["sources"]:
            rules = state.rules(6 if ":" in source else 4)
            check(f"a rule sends {source} to table {table['table']}",
                  host_rule(table["rulePriority"], source, table["table"]) in rules, "; ".join(rules))
    for pinned in DOCUMENT["pinnedRoutes"]:
        route = (pinned["destination"], "", names[pinned["interfaceIndex"]])
        check(f"{pinned['destination']} is pinned to the primary in the main table", route in state.table("main"),
              str(sorted(state.table("main"))))

    def answer(name: str) -> str:
        return "; ".join(state.lines.get(name, []))

    for name, device in (("from-primary4", primary), ("from-further4", further), ("from-further6", further)):
        check(f"the kernel sends a packet {name[:-1].replace('-', ' the ')} interface's IPv{name[-1]} address "
              "through that interface", re.search(rf"\bdev {device}\b", answer(name)) is not None, answer(name))
    check("forwarding is on in the kernel, for both families", state.lines.get("forwarding") == ["1"],
          answer("forwarding"))
    for family in (4, 6):
        rules = state.rules(family)
        check(f"a rule drops what an interface would forward, IPv{family}",
              all(any(re.fullmatch(rf"1: from all iif {name} .*blackhole", rule) for rule in rules)
                  for name in names.values()), "; ".join(rules))
        said = answer(f"forward{family}")
        check(f"the kernel doesn't forward a packet from the further interface, IPv{family}",
              said != "" and f"dev {primary}" not in said
              and re.search(r"RTNETLINK answers|unreachable|blackhole|prohibit", said) is not None, said)


def judge_single(check, state: State) -> None:
    """Check an instance with only the primary, on a platform without the
    document: the image's own configuration, and nothing else."""
    primary = state.names.get(PRIMARY_MAC, "")
    has = {address for name, address in state.addresses if name == primary}
    check("the one interface has its address by DHCP", f"{PRIMARY4}/24" in has, " ".join(sorted(has)))
    check("it has the default route", ("0.0.0.0/0", HOST, primary) in state.table("main"),
          str(sorted(state.table("main"))))
    others = [rule for family in (4, 6) for rule in state.rules(family)
              if not re.fullmatch(r"\d+: from all lookup (local|main|default)", rule)]
    check("no rule but the kernel's own", state.rules(4) != [] and others == [], "; ".join(others))
