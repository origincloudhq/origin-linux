"""Tests of how the boot test judges the instance's network (boot_network.py)."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boot_network as bn  # noqa: E402

MARKER = "origin-boot-test-0"

# As busybox's `ip` prints it; ens3 is the further interface.
APPLIED = f"""
link: 1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue qlen 1000\\    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00
link: 2: ens3: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1400 qdisc fq_codel qlen 1000\\    link/ether {bn.FURTHER_MAC} brd ff:ff:ff:ff:ff:ff
link: 3: ens4: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq_codel qlen 1000\\    link/ether {bn.PRIMARY_MAC} brd ff:ff:ff:ff:ff:ff
addr: 1: lo    inet 127.0.0.1/8 scope host lo
addr: 2: ens3    inet 10.1.2.9/24 brd 10.1.2.255 scope global ens3
addr: 2: ens3    inet6 2001:db8:0:2::9/64 scope global
addr: 2: ens3    inet6 fe80::5054:ff:fe65:4321/64 scope link
addr: 3: ens4    inet 169.254.169.15/24 brd 169.254.169.255 scope global dynamic ens4
addr: 3: ens4    inet6 fec0::5054:ff:fe12:3456/64 scope site dynamic
route: default via 169.254.169.2 dev ens4 table 10000 onlink
route: 169.254.169.0/24 dev ens4 table 10000 scope link
route: 169.254.169.3 dev ens4 table 10000 scope link
route: 169.254.169.254 dev ens4 table 10000 scope link
route: default via 10.1.2.2 dev ens3 table 10001 onlink
route: 10.1.2.0/24 dev ens3 table 10001 scope link
route: default via 169.254.169.2 dev ens4  src 169.254.169.15  metric 1024
route: 10.1.2.0/24 dev ens3 scope link  src 10.1.2.9
route: 169.254.169.0/24 dev ens4 scope link  src 169.254.169.15  metric 1024
route: 169.254.169.3 dev ens4 scope link
route: 169.254.169.254 dev ens4 scope link
route: local 10.1.2.9 dev ens3 table local scope host  src 10.1.2.9
route: fec0::/64 dev ens4 table 10000  metric 1024
route: default via fec0::2 dev ens4 table 10000  metric 1024 onlink
route: 2001:db8:0:2::/64 dev ens3 table 10001  metric 1024
route: default via 2001:db8:0:2::2 dev ens3 table 10001  metric 1024 onlink
route: default via fe80::2 dev ens4  metric 1024  expires 1790sec
rule4: 0: from all lookup local
rule4: 1: from all iif ens4 lookup main blackhole
rule4: 1: from all iif ens3 lookup main blackhole
rule4: 10000: from 169.254.169.15 lookup 10000
rule4: 10001: from 10.1.2.9 lookup 10001
rule4: 32766: from all lookup main
rule4: 32767: from all lookup default
rule6: 0: from all lookup local
rule6: 1: from all iif ens4 blackhole
rule6: 1: from all iif ens3 blackhole
rule6: 10000: from fec0::5054:ff:fe12:3456 lookup 10000
rule6: 10001: from 2001:db8:0:2::9 lookup 10001
rule6: 32766: from all lookup main
forwarding: 1
from-primary4: 192.0.2.1 from 169.254.169.15 via 169.254.169.2 dev ens4
from-further4: 192.0.2.1 from 10.1.2.9 via 10.1.2.2 dev ens3
from-further6: 2001:db8:ffff::1 from 2001:db8:0:2::9 via 2001:db8:0:2::2 dev ens3
forward4: ip: RTNETLINK answers: Invalid argument
forward6: ip: RTNETLINK answers: Invalid argument
"""

HELD = f"""
link: 2: ens3: <BROADCAST,MULTICAST> mtu 1500 qdisc fq_codel qlen 1000\\    link/ether {bn.FURTHER_MAC} brd ff:ff:ff:ff:ff:ff
link: 3: ens4: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq_codel qlen 1000\\    link/ether {bn.PRIMARY_MAC} brd ff:ff:ff:ff:ff:ff
addr: 3: ens4    inet 169.254.169.15/24 brd 169.254.169.255 scope global dynamic ens4
route: default via 169.254.169.2 dev ens4  src 169.254.169.15  metric 1024
route: default via fe80::2 dev ens4  metric 1024  expires 1790sec
rule4: 0: from all lookup local
rule4: 32766: from all lookup main
rule4: 32767: from all lookup default
rule6: 0: from all lookup local
rule6: 32766: from all lookup main
"""


def failures(judge, output: str, **how) -> list[str]:
    console = "".join(f"2026-12-31T12:00:00Z stdout: {MARKER} net {line}\r\n" for line in output.strip().splitlines())
    failed: list[str] = []
    judge(lambda desc, ok, detail="": ok or failed.append(desc), bn.State(console, MARKER), **how)
    return failed


class JudgeTest(unittest.TestCase):
    def test_the_document_applied(self) -> None:
        self.assertEqual(failures(bn.judge, APPLIED, applied=True), [])

    def test_the_further_interface_held(self) -> None:
        self.assertEqual(failures(bn.judge, HELD, applied=False), [])
        self.assertEqual(failures(bn.judge_single, HELD.replace(bn.FURTHER_MAC, "02:00:00:00:00:01")), [])

    def test_every_line_that_matters_is_missed(self) -> None:
        lines = APPLIED.strip().splitlines()
        # What the checks don't ask for: the loopback, link-local addresses,
        # and what the kernel and DHCP add for an address.
        extra = ("lo", "fe80::5054", "fec0::5054:ff:fe12:3456/64", "src 10.1.2.9", "src 169.254.169.15  metric 1024",
                 "local", "lookup main", "lookup default")
        for number, line in enumerate(lines):
            if any(text in line for text in extra) and "default via" not in line and "blackhole" not in line:
                continue
            with self.subTest(line):
                self.assertNotEqual(failures(bn.judge, "\n".join(lines[:number] + lines[number + 1:]), applied=True), [])

    def test_what_must_not_be_there(self) -> None:
        for line in ("addr: 2: ens3    inet 10.1.2.15/24 brd 10.1.2.255 scope global dynamic ens3",
                     "addr: 2: ens3    inet6 2001:db8:0:2:5054:ff:fe65:4321/64 scope global dynamic",
                     "route: default via 10.1.2.2 dev ens3  src 10.1.2.15  metric 1024",
                     "route: default via fe80::2 dev ens3  metric 1024  expires 1790sec",
                     "route: 192.0.2.0/24 dev ens3 table 10001 scope link"):
            with self.subTest(line):
                self.assertEqual(len(failures(bn.judge, APPLIED + line, applied=True)), 1)
        self.assertNotEqual(failures(bn.judge, APPLIED, applied=False), [])
        forwards = APPLIED.replace("forward4: ip: RTNETLINK answers: Invalid argument",
                                   "forward4: 192.0.2.1 from 10.1.2.77 via 169.254.169.2 dev ens4")
        self.assertEqual(len(failures(bn.judge, forwards, applied=True)), 1)

    @unittest.skipUnless(shutil.which("busybox"), "needs busybox")
    def test_the_report_script_is_shell(self) -> None:
        subprocess.run(["busybox", "sh", "-n", "-c", bn.REPORT_SCRIPT], check=True)


if __name__ == "__main__":
    unittest.main()
