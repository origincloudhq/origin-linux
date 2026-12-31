package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strings"
)

// document is what the metadata service answers for documentPath: the
// instance's network. Fields it may grow are ignored.
type document struct {
	Interfaces    []documentInterface `json:"interfaces"`
	DefaultRoute  *interfaceRef       `json:"defaultRoute"`
	DNS           *interfaceRef       `json:"dns"`
	RoutingTables []routingTable      `json:"routingTables"`
	PinnedRoutes  []pinnedRoute       `json:"pinnedRoutes"`
}

type documentInterface struct {
	Index      int       `json:"index"`
	MACAddress string    `json:"macAddress"`
	Primary    bool      `json:"primary"`
	MTU        int       `json:"mtu"`
	Addresses  []address `json:"addresses"`
}

type address struct {
	Address      netip.Addr `json:"address"`
	PrefixLength int        `json:"prefixLength"`
}

func (a address) prefix() netip.Prefix { return netip.PrefixFrom(a.Address, a.PrefixLength) }

// interfaceRef is the part of defaultRoute and dns that matters here: whose
// they are. The primary gets both by DHCP.
type interfaceRef struct {
	InterfaceIndex *int `json:"interfaceIndex"`
}

type routingTable struct {
	InterfaceIndex *int           `json:"interfaceIndex"`
	Table          uint32         `json:"table"`
	RulePriority   uint32         `json:"rulePriority"`
	Sources        []netip.Prefix `json:"sources"`
	Routes         []route        `json:"routes"`
}

// route is on the interface's own link if it has no gateway.
type route struct {
	Destination netip.Prefix `json:"destination"`
	Gateway     netip.Addr   `json:"gateway"`
}

type pinnedRoute struct {
	InterfaceIndex *int `json:"interfaceIndex"`
	route
}

const (
	// The kernel's own tables, which a document must not name.
	tableDefault, tableLocal = 253, 255
	// The kernel's rule for the main table: a rule after it never decides.
	priorityMain = 32766
	// IPv6 needs links of at least this MTU.
	minMTU4, minMTU6, maxMTU = 576, 1280, 65535
)

// parseDocument reads a document and checks all of it, so that nothing is
// applied of one that can't be applied as a whole. networkd ignores a section
// it can't use and carries on, so it would not notice.
func parseDocument(data []byte) (*document, error) {
	var d document
	if err := json.Unmarshal(data, &d); err != nil {
		return nil, fmt.Errorf("not a network document: %w", err)
	}
	if err := d.check(); err != nil {
		return nil, fmt.Errorf("the network document can't be applied: %w", err)
	}
	return &d, nil
}

func (d *document) check() error {
	if len(d.Interfaces) == 0 {
		return errors.New("it has no interfaces")
	}
	indexes, macs, primaries := map[int]bool{}, map[string]bool{}, 0
	for i := range d.Interfaces {
		n := &d.Interfaces[i]
		mac, err := net.ParseMAC(n.MACAddress)
		if err != nil || len(mac) != 6 {
			return fmt.Errorf("interface %d: bad MAC address %q", n.Index, n.MACAddress)
		}
		n.MACAddress = mac.String()
		if n.Index < 0 || indexes[n.Index] {
			return fmt.Errorf("interface index %d is negative or there twice", n.Index)
		}
		if macs[n.MACAddress] {
			return fmt.Errorf("MAC address %s is there twice", n.MACAddress)
		}
		indexes[n.Index], macs[n.MACAddress] = true, true
		if n.Primary {
			primaries++
		}
		if err := n.check(); err != nil {
			return fmt.Errorf("interface %d: %w", n.Index, err)
		}
	}
	if primaries != 1 {
		return fmt.Errorf("it has %d primary interfaces, not one", primaries)
	}

	primary := d.primary().Index
	for name, ref := range map[string]*interfaceRef{"defaultRoute": d.DefaultRoute, "dns": d.DNS} {
		if ref != nil && (ref.InterfaceIndex == nil || *ref.InterfaceIndex != primary) {
			return fmt.Errorf("%s is not the primary interface's", name)
		}
	}
	for i, t := range d.RoutingTables {
		if t.InterfaceIndex == nil || !indexes[*t.InterfaceIndex] {
			return fmt.Errorf("routingTables[%d] names no interface of the document", i)
		}
		if err := t.check(); err != nil {
			return fmt.Errorf("routingTables[%d]: %w", i, err)
		}
	}
	for i, p := range d.PinnedRoutes {
		if p.InterfaceIndex == nil || !indexes[*p.InterfaceIndex] {
			return fmt.Errorf("pinnedRoutes[%d] names no interface of the document", i)
		}
		if err := p.route.check(); err != nil {
			return fmt.Errorf("pinnedRoutes[%d]: %w", i, err)
		}
	}
	return nil
}

func (n *documentInterface) check() error {
	if !n.Primary && len(n.Addresses) == 0 {
		return errors.New("it has no addresses")
	}
	minMTU := minMTU4
	for _, a := range n.Addresses {
		if !a.prefix().IsValid() || a.Address.Zone() != "" || a.Address.Is4In6() {
			return fmt.Errorf("bad address %s/%d", a.Address, a.PrefixLength)
		}
		if a.Address.Is6() {
			minMTU = minMTU6
		}
	}
	if n.MTU < minMTU || n.MTU > maxMTU {
		return fmt.Errorf("bad MTU %d", n.MTU)
	}
	return nil
}

func (t *routingTable) check() error {
	if t.Table == 0 || t.Table >= tableDefault && t.Table <= tableLocal {
		return fmt.Errorf("bad table %d", t.Table)
	}
	if t.RulePriority <= forwardPriority || t.RulePriority >= priorityMain {
		return fmt.Errorf("bad rule priority %d", t.RulePriority)
	}
	if len(t.Sources) == 0 || len(t.Routes) == 0 {
		return errors.New("it has no sources or no routes")
	}
	for _, s := range t.Sources {
		if err := checkPrefix(s); err != nil {
			return err
		}
	}
	for _, r := range t.Routes {
		if err := r.check(); err != nil {
			return err
		}
	}
	return nil
}

func (r route) check() error {
	if err := checkPrefix(r.Destination); err != nil {
		return err
	}
	if g := r.Gateway; g.IsValid() &&
		(g.Zone() != "" || g.IsUnspecified() || g.Is4() != r.Destination.Addr().Is4()) {
		return fmt.Errorf("bad gateway %s to %s", g, r.Destination)
	}
	return nil
}

func checkPrefix(p netip.Prefix) error {
	if !p.IsValid() || p != p.Masked() || p.Addr().Is4In6() {
		return fmt.Errorf("bad network %s", p)
	}
	return nil
}

func (d *document) primary() *documentInterface {
	for i := range d.Interfaces {
		if d.Interfaces[i].Primary {
			return &d.Interfaces[i]
		}
	}
	return nil
}

// missing says which of the document's interfaces are not among links.
func (d *document) missing(links []link) error {
	var macs []string
	for _, n := range d.Interfaces {
		if linkByMAC(links, n.MACAddress) == nil {
			macs = append(macs, n.MACAddress)
		}
	}
	if macs != nil {
		return fmt.Errorf("the instance has no interface %s", strings.Join(macs, ", "))
	}
	return nil
}
