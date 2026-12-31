package main

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"
)

// link is an Ethernet interface of the instance.
type link struct {
	name, mac string
	ifindex   int
}

func linkByMAC(links []link, mac string) *link {
	for i := range links {
		if links[i].mac == mac {
			return &links[i]
		}
	}
	return nil
}

// system is the instance: its interfaces and systemd-networkd.
type system struct {
	sysClassNet, networkDir string
	networkctl              func(ctx context.Context, args ...string) ([]byte, error)
}

func realSystem() *system {
	return &system{
		sysClassNet: "/sys/class/net",
		networkDir:  "/run/systemd/network",
		networkctl: func(ctx context.Context, args ...string) ([]byte, error) {
			out, err := exec.CommandContext(ctx, "/usr/bin/networkctl", args...).Output()
			if err != nil {
				var exit *exec.ExitError
				if errors.As(err, &exit) {
					err = fmt.Errorf("%w: %s", err, strings.TrimSpace(string(exit.Stderr)))
				}
				return nil, fmt.Errorf("networkctl %s: %w", strings.Join(args, " "), err)
			}
			return out, nil
		},
	}
}

// links lists the interfaces dhcpFile matches and that are devices, not
// something a program made, in the order the kernel found them.
func (s *system) links() ([]link, error) {
	entries, err := os.ReadDir(s.sysClassNet)
	if err != nil {
		return nil, err
	}
	var links []link
	for _, e := range entries {
		name := e.Name()
		dir := filepath.Join(s.sysClassNet, name)
		if !strings.HasPrefix(name, "en") && !strings.HasPrefix(name, "eth") {
			continue
		}
		if _, err := os.Stat(filepath.Join(dir, "device")); err != nil {
			continue
		}
		mac, err := os.ReadFile(filepath.Join(dir, "address"))
		if err != nil {
			return nil, err
		}
		number, err := os.ReadFile(filepath.Join(dir, "ifindex"))
		if err != nil {
			return nil, err
		}
		ifindex, err := strconv.Atoi(strings.TrimSpace(string(number)))
		if err != nil {
			return nil, err
		}
		links = append(links, link{name, strings.TrimSpace(string(mac)), ifindex})
	}
	slices.SortFunc(links, func(a, b link) int { return cmp.Compare(a.ifindex, b.ifindex) })
	return links, nil
}

// write makes files the only ones of this program in networkDir. networkd
// reads them when it starts or reloads, not before.
func (s *system) write(files map[string]string) error {
	if err := os.MkdirAll(s.networkDir, 0o755); err != nil {
		return err
	}
	// All of them are on the disk before the first gets its name.
	for name, content := range files {
		if err := os.WriteFile(filepath.Join(s.networkDir, name+".new"), []byte(content), 0o644); err != nil {
			return err
		}
	}
	for name := range files {
		path := filepath.Join(s.networkDir, name)
		if err := os.Rename(path+".new", path); err != nil {
			return err
		}
	}
	old, err := filepath.Glob(filepath.Join(s.networkDir, appliedPrefix+"*.network"))
	if err != nil {
		return err
	}
	for _, path := range append(old, filepath.Join(s.networkDir, primaryFile)) {
		if _, ours := files[filepath.Base(path)]; ours {
			continue
		}
		if err := os.Remove(path); err != nil && !os.IsNotExist(err) {
			return err
		}
	}
	return nil
}

// reload has networkd take up the files. Early in the boot networkd may not be
// on the bus yet, so one failure is not the end.
func (s *system) reload(ctx context.Context) error {
	for attempt := 1; ; attempt++ {
		_, err := s.networkctl(ctx, "reload")
		if err == nil || attempt == 5 || ctx.Err() != nil {
			return err
		}
		time.Sleep(time.Second)
	}
}

// waitApplied waits until networkd has configured every interface of the
// document with the file written for it.
func (s *system) waitApplied(ctx context.Context, d *document, links []link, poll time.Duration) error {
	for {
		pending, err := s.pending(ctx, d, links)
		if err != nil || pending == "" {
			return err
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("systemd-networkd did not finish: %s", pending)
		case <-time.After(poll):
		}
	}
}

// pending says what is not configured yet, and fails if something can't be.
func (s *system) pending(ctx context.Context, d *document, links []link) (string, error) {
	out, err := s.networkctl(ctx, "list", "--json=short")
	if err != nil {
		return "", err
	}
	var status struct {
		Interfaces []struct{ Name, NetworkFile, AdministrativeState string }
	}
	if err := json.Unmarshal(out, &status); err != nil {
		return "", fmt.Errorf("networkctl list: %w", err)
	}
	for _, n := range d.Interfaces {
		name, file, state := linkByMAC(links, n.MACAddress).name, "", "unknown"
		for _, i := range status.Interfaces {
			if i.Name == name {
				file, state = i.NetworkFile, i.AdministrativeState
			}
		}
		// Until networkd has taken up the new file, the state is the old one's.
		if filepath.Base(file) != appliedFile(n.Index) {
			return name + " does not have its new configuration yet", nil
		}
		if state == "failed" {
			return "", fmt.Errorf("systemd-networkd failed to configure %s", name)
		}
		if state != "configured" {
			return name + " is " + state, nil
		}
	}
	return "", nil
}
