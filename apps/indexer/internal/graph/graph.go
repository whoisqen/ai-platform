// Package graph builds technical links from code and business links from system exports, without a model.
package graph

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"path"
	"regexp"
	"slices"
	"strings"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
)

// MaxBytes is the largest code or export file that is read.
const MaxBytes = 1 << 20

const (
	kindService  = "service"
	kindCustomer = "customer"

	linkCalls = "calls"
	linkAbout = "about"
	linkFor   = "for"
)

// Node is a service, customer, ticket, issue or deal.
type Node struct {
	ID     string   `json:"id"`
	Kind   string   `json:"kind"`
	Name   string   `json:"name"`
	Owner  string   `json:"owner"`
	Source string   `json:"source"`
	Groups []string `json:"groups"`
}

// Link points from a node to what it depends on or refers to.
type Link struct {
	From   string   `json:"from"`
	To     string   `json:"to"`
	Kind   string   `json:"kind"`
	Groups []string `json:"groups"`
}

// Graph is one complete build.
type Graph struct {
	Nodes []Node
	Links []Link
}

// Source is either the code of one service or a directory of record exports.
type Source struct {
	Name      string
	Connector connectors.Connector
	Groups    []string
	Owner     string
	Service   string
	Records   bool
}

var codeExtensions = []string{".go", ".ts", ".js", ".py", ".java", ".kt", ".cs", ".rb", ".rs", ".php",
	".yaml", ".yml", ".json", ".toml", ".properties", ".conf"}

var testPath = regexp.MustCompile(`(^|/)(test|tests|testdata)/|(^|/)test_[^/]*$|[._](test|spec)\.[^/]*$`)

// Match selects the code and export files; tests would add links the service does not have.
func Match(name string) bool {
	return slices.Contains(codeExtensions, strings.ToLower(path.Ext(name))) && !testPath.MatchString(name)
}

// A URL whose host ends the address or is followed by a port, so user names are not taken for hosts.
var address = regexp.MustCompile(`(?i)\b(?:https?|grpc)://([a-z0-9][a-z0-9-]*)((?:\.[a-z0-9-]+)*)(?::[0-9]+)?(?:[/"'` + "`" + `?#),;\\\s]|$)`)

var clusterSuffix = regexp.MustCompile(`^(\.[a-z0-9-]+\.svc(\.cluster\.local)?)?$`)

// hosts returns the in-cluster service names a file addresses; public domains are not services.
func hosts(content []byte) []string {
	var out []string
	// The match ends with the separator, so the next search starts before it.
	for rest := string(content); ; {
		at := address.FindStringSubmatchIndex(rest)
		if at == nil {
			slices.Sort(out)
			return slices.Compact(out)
		}
		if clusterSuffix.MatchString(strings.ToLower(rest[at[4]:at[5]])) {
			out = append(out, strings.ToLower(rest[at[2]:at[3]]))
		}
		rest = rest[at[5]:]
	}
}

type record struct {
	Kind     string `json:"kind"`
	ID       string `json:"id"`
	Name     string `json:"name"`
	Owner    string `json:"owner"`
	Service  string `json:"service"`
	Customer string `json:"customer"`
}

type cached struct {
	version string
	hosts   []string
}

// Builder reads the sources; it keeps the addresses of unchanged files between builds.
type Builder struct {
	Sources []Source
	Log     *slog.Logger

	cache map[string]cached
}

// files lists a source and calls read for every file; what cannot be read is left out.
func (b *Builder) files(ctx context.Context, source Source, read func(connectors.Meta) error) bool {
	listing, err := source.Connector.List(ctx)
	if err != nil {
		b.Log.Error("graph source is left out", "source", source.Name, "error", err)
		return false
	}
	if len(listing.Unreadable) > 0 || len(listing.Skipped) > 0 {
		b.Log.Warn("graph files are left out", "source", source.Name, "count", len(listing.Unreadable)+len(listing.Skipped))
	}
	for _, meta := range listing.Documents {
		if err := read(meta); err != nil && !errors.Is(err, connectors.ErrNotFound) {
			b.Log.Warn("graph file is left out", "source", source.Name, "path", meta.Path, "error", err)
		}
	}
	return true
}

// Build reads every source. A source that fails is left out, so revoked access never stays behind.
func (b *Builder) Build(ctx context.Context) (Graph, error) {
	nodes := map[string]Node{}
	declare := func(node Node) {
		node.Groups = slices.Clone(node.Groups)
		slices.Sort(node.Groups)
		known, ok := nodes[node.ID]
		if !ok {
			nodes[node.ID] = node
			return
		}
		// Declared twice: only groups of both may see it, so one source cannot widen another.
		known.Groups = slices.DeleteFunc(known.Groups, func(g string) bool { return !slices.Contains(node.Groups, g) })
		nodes[node.ID] = known
	}
	var links []Link
	link := func(from, to, kind string, groups []string) {
		links = append(links, Link{From: from, To: to, Kind: kind, Groups: groups})
	}
	cache := map[string]cached{}

	for _, source := range b.Sources {
		if source.Records {
			b.files(ctx, source, func(meta connectors.Meta) error {
				if strings.ToLower(path.Ext(meta.Path)) != ".json" {
					return nil
				}
				document, err := source.Connector.Read(ctx, meta.Path)
				if err != nil {
					return err
				}
				var export struct {
					Records []record `json:"records"`
				}
				if err := json.Unmarshal(document.Content, &export); err != nil {
					return errors.New("not a record export")
				}
				for _, r := range export.Records {
					if r.ID == "" || !slices.Contains([]string{kindCustomer, "ticket", "issue", "deal"}, r.Kind) {
						b.Log.Warn("record is left out", "source", source.Name, "path", meta.Path)
						continue
					}
					id := r.Kind + ":" + r.ID
					name := r.Name
					if name == "" {
						name = r.ID
					}
					declare(Node{ID: id, Kind: r.Kind, Name: name, Owner: r.Owner, Source: source.Name, Groups: source.Groups})
					if r.Service != "" {
						link(id, kindService+":"+r.Service, linkAbout, source.Groups)
					}
					if r.Customer != "" && r.Kind != kindCustomer {
						link(id, kindCustomer+":"+r.Customer, linkFor, source.Groups)
					}
				}
				return nil
			})
			continue
		}
		id := kindService + ":" + source.Service
		listed := b.files(ctx, source, func(meta connectors.Meta) error {
			key := source.Name + "/" + meta.Path
			entry, ok := b.cache[key]
			if !ok || entry.version != meta.Version {
				document, err := source.Connector.Read(ctx, meta.Path)
				if err != nil {
					return err
				}
				entry = cached{version: document.Version, hosts: hosts(document.Content)}
			}
			cache[key] = entry
			for _, host := range entry.hosts {
				if host != source.Service {
					link(id, kindService+":"+host, linkCalls, source.Groups)
				}
			}
			return nil
		})
		if listed {
			declare(Node{ID: id, Kind: kindService, Name: source.Service, Owner: source.Owner, Source: source.Name, Groups: source.Groups})
		}
	}
	// A cancelled build is incomplete and must not replace the graph.
	if err := ctx.Err(); err != nil {
		return Graph{}, err
	}
	b.cache = cache
	return assemble(nodes, links), nil
}

// assemble drops nodes without groups and links to anything that is not declared.
func assemble(nodes map[string]Node, links []Link) Graph {
	out := Graph{Nodes: []Node{}, Links: []Link{}}
	for id, node := range nodes {
		if len(node.Groups) == 0 {
			delete(nodes, id)
			continue
		}
		out.Nodes = append(out.Nodes, node)
	}
	seen := map[[3]string]int{}
	for _, l := range links {
		_, from := nodes[l.From]
		_, to := nodes[l.To]
		if !from || !to {
			continue
		}
		key := [3]string{l.From, l.Kind, l.To}
		i, ok := seen[key]
		if !ok {
			i = len(out.Links)
			seen[key] = i
			out.Links = append(out.Links, Link{From: l.From, To: l.To, Kind: l.Kind})
		}
		// Whoever may read one of the declaring sources may know the link.
		groups := append(out.Links[i].Groups, l.Groups...)
		slices.Sort(groups)
		out.Links[i].Groups = slices.Compact(groups)
	}
	return out
}
