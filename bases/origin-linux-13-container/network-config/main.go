// origin-network-config applies the network of an instance with several
// interfaces, as the metadata service describes it, through systemd-networkd.
//
//	origin-network-config prepare   before systemd-networkd starts
//	origin-network-config apply     once it runs, before the container starts
//
// DHCP can't tell which interface answers for what, so on an instance with
// several interfaces only one may use it: the primary. Which one that is only
// the document says, and only the primary reaches it. So prepare lets the
// first interface use DHCP and holds the others down, and apply asks through
// it, and through the others in turn if it has no answer. Then apply writes
// the configuration the document describes. If it can't, the first interface
// keeps DHCP, and the others stay down.
//
// An instance with one interface keeps the image's own configuration.
package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"os"
	"slices"
	"time"
)

// timing is how long apply tries. The container waits for it.
type timing struct {
	poll time.Duration // between two attempts
	one  time.Duration // for the document, on an instance with one interface
	all  time.Duration // for the document, on an instance with several
	each time.Duration // through one interface, before the next one's turn
	link time.Duration // for an interface the document has to appear
	set  time.Duration // for systemd-networkd to configure the interfaces
}

var defaultTiming = timing{
	poll: time.Second,
	one:  60 * time.Second,
	all:  2 * time.Minute,
	each: 20 * time.Second,
	link: 10 * time.Second,
	set:  45 * time.Second,
}

type program struct {
	system   *system
	metadata *metadata
	timing   timing
}

func main() {
	log.SetFlags(0)
	log.SetPrefix("origin-network-config: ")
	p := &program{realSystem(), newMetadata(metadataURL), defaultTiming}
	var err error
	switch {
	case len(os.Args) == 2 && os.Args[1] == "prepare":
		err = p.prepare()
	case len(os.Args) == 2 && os.Args[1] == "apply":
		err = p.apply(context.Background())
	default:
		err = errors.New("usage: origin-network-config prepare|apply")
	}
	if err != nil {
		log.Fatal(err)
	}
}

func (p *program) prepare() error {
	links, err := p.system.links()
	if err != nil || len(links) < 2 {
		return err
	}
	return p.system.write(primaryOnly(links[0]))
}

func (p *program) apply(ctx context.Context) error {
	links, err := p.system.links()
	if err != nil {
		return err
	}
	if len(links) < 2 {
		return p.applyOne(ctx, links)
	}
	d, primary, err := p.findDocument(ctx, links)
	if err == nil {
		err = p.applyDocument(ctx, d, links)
	}
	if err != nil {
		return p.giveUp(ctx, primary, err)
	}
	return nil
}

// applyOne is for an instance with one interface, which has nothing to apply.
// It asks all the same: the document may name an interface that is not there
// yet.
func (p *program) applyOne(ctx context.Context, links []link) error {
	asking, cancel := context.WithTimeout(ctx, p.timing.one)
	defer cancel()
	data, err := p.ask(asking)
	var d *document
	if err == nil {
		d, err = parseDocument(data)
	}
	if err != nil {
		log.Printf("the one interface keeps DHCP, there is no network document to apply: %v", err)
		return nil
	}
	if len(d.Interfaces) == 1 {
		log.Print("the instance has one interface, it keeps DHCP")
		return nil
	}
	if err := p.applyDocument(ctx, d, links); err != nil {
		if len(links) == 0 {
			return err
		}
		return p.giveUp(ctx, links[0], err)
	}
	return nil
}

// ask reads the document, until it is there, ctx ends, or the service says
// that there is none.
func (p *program) ask(ctx context.Context) ([]byte, error) {
	var last error
	for {
		data, err := p.metadata.fetch(ctx)
		if err == nil {
			return data, nil
		}
		if errors.Is(err, errNoDocument) {
			return nil, err
		}
		// An attempt the deadline cut short says less than the one before.
		if last == nil || ctx.Err() == nil {
			last = err
		}
		select {
		case <-ctx.Done():
			return nil, last
		case <-time.After(p.timing.poll):
		}
	}
}

// findDocument asks through one interface after the other, and answers the
// interface that keeps DHCP if the document can't be applied: the one that had
// the document, or else the first. The first is configured already (prepare).
func (p *program) findDocument(ctx context.Context, links []link) (*document, link, error) {
	ctx, cancel := context.WithTimeout(ctx, p.timing.all)
	defer cancel()
	reasons := make([]error, len(links)) // the last one of each interface
	for turn := 0; ; turn = (turn + 1) % len(links) {
		if err := p.useOnly(ctx, links[turn]); err != nil {
			return nil, links[0], errors.Join(append(reasons, err)...)
		}
		asking, stop := context.WithTimeout(ctx, p.timing.each)
		data, err := p.ask(asking)
		stop()
		if err == nil {
			d, err := parseDocument(data)
			return d, links[turn], err
		}
		reasons[turn] = fmt.Errorf("through %s: %w", links[turn].name, err)
		log.Printf("no network document %v", reasons[turn])
		// If every interface has been told that there is none, the platform
		// doesn't know the path.
		none := !slices.ContainsFunc(reasons, func(err error) bool { return !errors.Is(err, errNoDocument) })
		if none || ctx.Err() != nil {
			return nil, links[0], errors.Join(reasons...)
		}
	}
}

// useOnly has one interface use DHCP, and holds the others.
func (p *program) useOnly(ctx context.Context, primary link) error {
	if err := p.system.write(primaryOnly(primary)); err != nil {
		return err
	}
	return p.system.reload(ctx)
}

func (p *program) applyDocument(ctx context.Context, d *document, links []link) error {
	for deadline := time.Now().Add(p.timing.link); d.missing(links) != nil; {
		if time.Now().After(deadline) {
			return d.missing(links)
		}
		time.Sleep(p.timing.poll)
		var err error
		if links, err = p.system.links(); err != nil {
			return err
		}
	}
	ctx, cancel := context.WithTimeout(ctx, p.timing.set)
	defer cancel()
	if err := p.system.write(render(d, links)); err != nil {
		return err
	}
	if err := p.system.reload(ctx); err != nil {
		return err
	}
	if err := p.system.waitApplied(ctx, d, links, p.timing.poll); err != nil {
		return err
	}
	for _, n := range d.Interfaces {
		how := "from the network document"
		if n.Primary {
			how = "the primary, by DHCP"
		}
		log.Printf("interface %d is %s (%s): %s", n.Index, linkByMAC(links, n.MACAddress).name, n.MACAddress, how)
	}
	return nil
}

// giveUp takes back whatever is configured but the primary's DHCP.
func (p *program) giveUp(ctx context.Context, primary link, reason error) error {
	reason = fmt.Errorf("only %s is configured, by DHCP: %w", primary.name, reason)
	return errors.Join(reason, p.useOnly(ctx, primary))
}
