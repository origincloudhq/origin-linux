package main

import (
	"fmt"
	"strings"
)

// The files written for systemd-networkd, in networkDir. networkd takes the
// first file by name that matches an interface.
const (
	appliedPrefix = "05-origin-interface-"
	// The primary while there is no document: DHCP, as in dhcpFile.
	primaryFile = "10-origin-primary.network"
	// The image's own file (in /usr/lib/systemd/network): DHCP on every
	// Ethernet interface. One of the same name in networkDir replaces it.
	dhcpFile = "99-origin-dhcp.network"
)

// forwardPriority is the priority of the rule that keeps the guest from
// forwarding: after the kernel's rule for the local table (0), before any
// other.
const forwardPriority = 1

// holdFile keeps every Ethernet interface no other file matches down, so it
// has no address, no route, and answers nothing.
const holdFile = `# Written by origin-network-config: this instance has several interfaces, and
# this one is not configured.
[Match]
Name=en* eth*

[Link]
ActivationPolicy=always-down
RequiredForOnline=no

[Network]
DHCP=no
IPv6AcceptRA=no
LinkLocalAddressing=no
`

func match(mac string) string {
	return fmt.Sprintf("[Match]\nMACAddress=%s\nType=ether\nKind=!*\n", mac)
}

// primaryOnly is the files that configure one interface, by DHCP, and hold
// the others.
func primaryOnly(primary link) map[string]string {
	return map[string]string{
		primaryFile: match(primary.mac) + "\n[Network]\nDHCP=yes\n",
		dhcpFile:    holdFile,
	}
}

func appliedFile(index int) string { return fmt.Sprintf("%s%d.network", appliedPrefix, index) }

// render is the files that apply a document with several interfaces. links has
// all of them.
func render(d *document, links []link) map[string]string {
	files := map[string]string{dhcpFile: holdFile}
	for _, n := range d.Interfaces {
		var b strings.Builder
		b.WriteString(match(n.MACAddress))
		if n.Primary {
			b.WriteString("\n[Network]\nDHCP=yes\n")
		} else {
			fmt.Fprintf(&b, "\n[Link]\nMTUBytes=%d\n", n.MTU)
			b.WriteString("\n[Network]\nDHCP=no\nIPv6AcceptRA=no\nDNSDefaultRoute=no\n")
			for _, a := range n.Addresses {
				fmt.Fprintf(&b, "Address=%s\n", a.prefix())
			}
		}
		// What comes in on this interface and is not for the guest itself is
		// dropped, before any table is looked at. The sysctls that turn
		// forwarding on (ip_forward, conf.all.forwarding), which a container
		// runtime may set at any time, make no difference to it.
		fmt.Fprintf(&b, "\n[RoutingPolicyRule]\nFamily=both\nIncomingInterface=%s\nPriority=%d\nType=blackhole\n",
			linkByMAC(links, n.MACAddress).name, forwardPriority)
		for _, p := range d.PinnedRoutes {
			if *p.InterfaceIndex == n.Index {
				writeRoute(&b, p.route, 0)
			}
		}
		for _, t := range d.RoutingTables {
			if *t.InterfaceIndex != n.Index {
				continue
			}
			for _, s := range t.Sources {
				fmt.Fprintf(&b, "\n[RoutingPolicyRule]\nFrom=%s\nTable=%d\nPriority=%d\n", s, t.Table, t.RulePriority)
			}
			for _, r := range t.Routes {
				writeRoute(&b, r, t.Table)
			}
		}
		files[appliedFile(n.Index)] = b.String()
	}
	return files
}

// writeRoute writes a route of a table, 0 for the main table.
func writeRoute(b *strings.Builder, r route, table uint32) {
	fmt.Fprintf(b, "\n[Route]\nDestination=%s\n", r.Destination)
	if r.Gateway.IsValid() {
		// On-link: the primary's address, which would make its gateway
		// reachable, comes by DHCP, maybe after the route.
		fmt.Fprintf(b, "Gateway=%s\nGatewayOnLink=yes\n", r.Gateway)
	}
	if table != 0 {
		fmt.Fprintf(b, "Table=%d\n", table)
	}
}
