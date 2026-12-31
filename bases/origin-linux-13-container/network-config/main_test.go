package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

const (
	macA = "52:54:00:12:34:56" // the primary of testdata/two-interfaces.json
	macB = "52:54:00:65:43:21"
)

// instance is a fake one: interfaces in a directory like /sys/class/net, a
// systemd-networkd that takes up the files of networkDir on "reload", and a
// metadata service that answers only through the interface with primaryMAC.
type instance struct {
	t          *testing.T
	program    *program
	primaryMAC string
	document   string
	status     int    // of the document, 200 if 0
	fails      string // the interface networkd can't configure statically
	everywhere bool   // the metadata service answers through any interface
	stuck      bool   // networkd never finishes a document
	config     map[string]string
	reloads    int
	fetched    int
}

func newInstance(t *testing.T, macs ...string) *instance {
	data, err := os.ReadFile("testdata/two-interfaces.json")
	if err != nil {
		t.Fatal(err)
	}
	i := &instance{t: t, primaryMAC: macA, document: string(data), config: map[string]string{}}
	server := httptest.NewServer(http.HandlerFunc(i.serve))
	t.Cleanup(server.Close)
	i.program = &program{
		system:   &system{t.TempDir(), t.TempDir(), i.networkctl},
		metadata: newMetadata(server.URL),
		timing: timing{poll: time.Millisecond, one: 50 * time.Millisecond, all: 300 * time.Millisecond,
			each: 50 * time.Millisecond, link: 50 * time.Millisecond, set: 50 * time.Millisecond},
	}
	for n, mac := range macs {
		i.plug(fmt.Sprintf("ens%d", n+3), mac, n+2)
	}
	return i
}

func (i *instance) plug(name, mac string, ifindex int) {
	dir := filepath.Join(i.program.system.sysClassNet, name)
	if err := os.MkdirAll(filepath.Join(dir, "device"), 0o755); err != nil {
		i.t.Fatal(err)
	}
	i.write(filepath.Join(dir, "address"), mac+"\n")
	i.write(filepath.Join(dir, "ifindex"), fmt.Sprintln(ifindex))
}

func (i *instance) write(path, content string) {
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		i.t.Fatal(err)
	}
}

// files is what the program left for networkd, the image's file if nothing.
func (i *instance) files() map[string]string {
	files := map[string]string{dhcpFile: "[Match]\nName=en* eth*\n\n[Network]\nDHCP=yes\n"}
	paths, _ := filepath.Glob(filepath.Join(i.program.system.networkDir, "*"))
	for _, path := range paths {
		data, err := os.ReadFile(path)
		if err != nil {
			i.t.Fatal(err)
		}
		files[filepath.Base(path)] = string(data)
	}
	return files
}

// load does what networkd does when it starts or reloads.
func (i *instance) load() {
	links, err := i.program.system.links()
	if err != nil {
		i.t.Fatal(err)
	}
	files := i.files()
	names := make([]string, 0, len(files))
	for name := range files {
		if strings.HasSuffix(name, ".network") {
			names = append(names, name)
		}
	}
	slices.Sort(names)
	for _, l := range links {
		for _, name := range names {
			if strings.Contains(files[name], "MACAddress="+l.mac+"\n") || strings.Contains(files[name], "Name=en*") {
				i.config[l.mac] = name
				break
			}
		}
	}
}

func (i *instance) networkctl(_ context.Context, args ...string) ([]byte, error) {
	if args[0] == "reload" {
		i.reloads++
		i.load()
		return nil, nil
	}
	links, err := i.program.system.links()
	if err != nil {
		return nil, err
	}
	var interfaces []map[string]any
	for _, l := range links {
		state := "configured"
		if strings.HasPrefix(i.config[l.mac], appliedPrefix) {
			if i.stuck {
				state = "configuring"
			}
			if l.name == i.fails {
				state = "failed"
			}
		}
		interfaces = append(interfaces, map[string]any{
			"Name": l.name, "AdministrativeState": state, "NetworkFile": "/run/systemd/network/" + i.config[l.mac]})
	}
	return json.Marshal(map[string]any{"Interfaces": interfaces})
}

func (i *instance) serve(w http.ResponseWriter, r *http.Request) {
	switch {
	case !i.everywhere && !strings.Contains(i.files()[i.config[i.primaryMAC]], "DHCP=yes"):
		w.WriteHeader(http.StatusNotFound) // asked through another interface
	case r.Method == http.MethodPut && r.URL.Path == tokenPath && r.Header.Get(tokenTTLHeader) != "":
		fmt.Fprint(w, "token\n")
	case r.Method != http.MethodGet || r.URL.Path != documentPath:
		w.WriteHeader(http.StatusBadRequest)
	case r.Header.Get(tokenHeader) != "token":
		w.WriteHeader(http.StatusUnauthorized)
	default:
		i.fetched++
		if i.status != 0 {
			w.WriteHeader(i.status)
		}
		fmt.Fprint(w, i.document)
	}
}

func (i *instance) boot() error {
	if err := i.program.prepare(); err != nil {
		i.t.Fatal(err)
	}
	i.load()
	return i.program.apply(context.Background())
}

// wantOnly checks that one interface has DHCP and every other is held.
func (i *instance) wantOnly(mac string) {
	i.t.Helper()
	files := i.files()
	if len(files) != 2 || files[dhcpFile] != holdFile || !strings.Contains(files[primaryFile], "MACAddress="+mac+"\n") {
		i.t.Errorf("not only %s is configured: %v", mac, files)
	}
	for other, name := range i.config {
		if want := map[bool]string{true: primaryFile, false: dhcpFile}[other == mac]; name != want {
			i.t.Errorf("%s has %s, not %s", other, name, want)
		}
	}
}

func TestTwoInterfaces(t *testing.T) {
	i := newInstance(t, macA, macB)
	if err := i.boot(); err != nil {
		t.Fatal(err)
	}
	files := i.files()
	for name, golden := range map[string]string{
		"05-origin-interface-0.network": "testdata/interface-0.network",
		"05-origin-interface-1.network": "testdata/interface-1.network",
	} {
		want, err := os.ReadFile(golden)
		if err != nil {
			t.Fatal(err)
		}
		if files[name] != string(want) {
			t.Errorf("%s is not %s:\n%s", name, golden, files[name])
		}
	}
	if len(files) != 3 || files[dhcpFile] != holdFile {
		t.Errorf("other files: %v", files)
	}
}

func TestThePrimaryIsNotTheFirstInterface(t *testing.T) {
	i := newInstance(t, macB, macA)
	if err := i.boot(); err != nil {
		t.Fatal(err)
	}
	if i.config[macA] != appliedFile(0) || i.config[macB] != appliedFile(1) {
		t.Errorf("configured: %v", i.config)
	}
	if !strings.Contains(i.files()[appliedFile(0)], "IncomingInterface=ens4\n") {
		t.Error("the primary is not matched by its MAC address")
	}
}

func TestOneInterfaceKeepsTheImagesConfiguration(t *testing.T) {
	one := `{"interfaces": [{"index": 0, "macAddress": "` + macA + `", "primary": true, "mtu": 1500}]}`
	for name, change := range map[string]func(*instance){
		"document":     func(i *instance) { i.document = one },
		"no document":  func(i *instance) { i.status = http.StatusNotFound },
		"server error": func(i *instance) { i.status = http.StatusInternalServerError },
		"garbage":      func(i *instance) { i.document = "<html>" },
	} {
		t.Run(name, func(t *testing.T) {
			i := newInstance(t, macA)
			change(i)
			if err := i.boot(); err != nil {
				t.Error(err)
			}
			if len(i.files()) != 1 || i.reloads != 0 || i.fetched == 0 {
				t.Errorf("%d reloads, %d fetched, files %v", i.reloads, i.fetched, i.files())
			}
		})
	}
}

func TestAnInterfaceThatAppearsLate(t *testing.T) {
	i := newInstance(t, macA)
	i.program.timing.link = 5 * time.Second
	time.AfterFunc(20*time.Millisecond, func() { i.plug("ens4", macB, 3) })
	if err := i.boot(); err != nil {
		t.Fatal(err)
	}
	if i.config[macB] != appliedFile(1) {
		t.Errorf("configured: %v", i.config)
	}
}

func TestNothingIsAppliedInPart(t *testing.T) {
	replace := func(old, new string) func(*instance) {
		return func(i *instance) {
			if !strings.Contains(i.document, old) {
				i.t.Fatalf("the document has no %s", old)
			}
			i.document = strings.Replace(i.document, old, new, 1)
		}
	}
	for name, test := range map[string]struct {
		change func(*instance)
		reason string
	}{
		"no such path":         {func(i *instance) { i.status = 404 }, "404"},
		"server error":         {func(i *instance) { i.status = 503 }, "503"},
		"not JSON":             {func(i *instance) { i.document = "{" }, "not a network document"},
		"no interfaces":        {func(i *instance) { i.document = "{}" }, "no interfaces"},
		"two primaries":        {replace(`"primary": false`, `"primary": true`), "2 primary"},
		"bad address":          {replace(`"10.1.2.9"`, `"10.1.2.900"`), "not a network document"},
		"bad prefix length":    {replace(`"prefixLength": 24, "gateway": "10.1.2.1"`, `"prefixLength": 33`), "bad address"},
		"no prefix length":     {replace(`"10.1.2.9/32"`, `"10.1.2.9"`), "not a network document"},
		"host bits":            {replace(`"10.1.2.0/24"`, `"10.1.2.9/24"`), "bad network"},
		"no destination":       {replace(`{"destination": "10.1.2.0/24"}`, `{}`), "bad network"},
		"gateway's family":     {replace(`"0.0.0.0/0", "gateway": "10.1.2.1"`, `"0.0.0.0/0", "gateway": "2001:db8::1"`), "bad gateway"},
		"MTU too small for v6": {replace(`"mtu": 1400`, `"mtu": 1000`), "bad MTU"},
		"the main table":       {replace(`"table": 10001`, `"table": 254`), "bad table"},
		"rule after main":      {replace(`"rulePriority": 10001`, `"rulePriority": 32766`), "bad rule priority"},
		"unknown interface":    {replace(`"interfaceIndex": 1, "table"`, `"interfaceIndex": 7, "table"`), "names no interface"},
		"no interface":         {replace(`"interfaceIndex": 1, "table"`, `"table"`), "names no interface"},
		"DNS not the primary's": {replace(`"dns": {"interfaceIndex": 0`, `"dns": {"interfaceIndex": 1`),
			"dns is not the primary"},
		"default route not the primary's": {replace(`"defaultRoute": {"interfaceIndex": 0`, `"defaultRoute": {"interfaceIndex": 1`),
			"defaultRoute is not the primary"},
		"a missing interface": {replace(macB, "52:54:00:00:00:99"), "no interface 52:54:00:00:00:99"},
		"networkd fails":      {func(i *instance) { i.fails = "ens4" }, "failed to configure ens4"},
		"networkd is stuck":   {func(i *instance) { i.stuck = true }, "did not finish"},
	} {
		t.Run(name, func(t *testing.T) {
			i := newInstance(t, macA, macB)
			test.change(i)
			err := i.boot()
			if err == nil || !strings.Contains(err.Error(), test.reason) {
				t.Errorf("the reason is %v, not %q", err, test.reason)
			}
			i.wantOnly(macA)
		})
	}
}

func TestAPlatformWithoutThePathIsNotAskedTwice(t *testing.T) {
	i := newInstance(t, macA, macB)
	i.program.timing.each, i.program.timing.all = time.Minute, time.Minute
	i.everywhere, i.status = true, http.StatusNotFound
	if err := i.boot(); err == nil {
		t.Error("no error")
	}
	i.wantOnly(macA)
	if i.fetched != 2 {
		t.Errorf("asked %d times", i.fetched)
	}
}

func TestTheInterfaceWithTheDocumentKeepsDHCP(t *testing.T) {
	i := newInstance(t, macB, macA)
	i.fails = "ens3"
	if err := i.boot(); err == nil {
		t.Error("no error")
	}
	i.wantOnly(macA)
}

func TestOnlyDevicesAreLinks(t *testing.T) {
	i := newInstance(t, macA)
	for _, name := range []string{"lo", "docker0", "eth0"} { // eth0: no device
		dir := filepath.Join(i.program.system.sysClassNet, name)
		if err := os.Mkdir(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		i.write(filepath.Join(dir, "address"), macB+"\n")
	}
	links, err := i.program.system.links()
	if err != nil || len(links) != 1 || links[0] != (link{"ens3", macA, 2}) {
		t.Errorf("links: %v, %v", links, err)
	}
}
