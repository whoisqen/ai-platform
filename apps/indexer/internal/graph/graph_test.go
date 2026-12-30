package graph

import (
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
)

func directory(t *testing.T, files map[string]string) *connectors.Files {
	t.Helper()
	root := t.TempDir()
	for name, content := range files {
		path := filepath.Join(root, name)
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return &connectors.Files{Root: root, Match: Match}
}

func service(t *testing.T, name string, groups []string, files map[string]string) Source {
	return Source{Name: name, Service: name, Owner: "team-" + name, Groups: groups, Connector: directory(t, files)}
}

func records(t *testing.T, name string, groups []string, content string) Source {
	return Source{Name: name, Records: true, Groups: groups, Connector: directory(t, map[string]string{"export.json": content})}
}

func build(t *testing.T, sources ...Source) Graph {
	t.Helper()
	builder := &Builder{Sources: sources, Log: slog.New(slog.DiscardHandler)}
	built, err := builder.Build(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	return built
}

func links(g Graph) []string {
	out := []string{}
	for _, l := range g.Links {
		out = append(out, l.From+" "+l.Kind+" "+l.To+" "+strings.Join(l.Groups, ","))
	}
	slices.Sort(out)
	return out
}

func nodes(g Graph) []string {
	out := []string{}
	for _, n := range g.Nodes {
		out = append(out, n.ID+" "+n.Owner+" "+strings.Join(n.Groups, ","))
	}
	slices.Sort(out)
	return out
}

func equal(t *testing.T, got, want []string) {
	t.Helper()
	if !slices.Equal(got, want) {
		t.Fatalf("got %q, want %q", got, want)
	}
}

func TestCallsComeFromURLsInCode(t *testing.T) {
	g := build(t,
		service(t, "billing", []string{"developers"}, map[string]string{"main.go": `"http://billing/self"`}),
		service(t, "checkout", []string{"sales"}, map[string]string{
			"a/client.go": `const u = "HTTP://Billing:8080/v1"`,
			"b.yaml":      "url: grpc://billing.shop.svc.cluster.local:9000\nother: http://unknown/\n",
		}),
		service(t, "web", []string{"developers"}, map[string]string{
			"public.ts":          `"https://billing.example.com/" "http://billing:secret@db/" "http://billing@db/"`,
			"client_test.go":     `"http://billing/"`,
			"testdata/x.json":    `"http://billing/"`,
			"README.md":          "http://billing/",
			".env":               "URL=http://billing/",
			"tests/fixture.yaml": "http://billing/",
		}),
	)
	equal(t, links(g), []string{"service:checkout calls service:billing sales"})
	equal(t, nodes(g), []string{"service:billing team-billing developers", "service:checkout team-checkout sales",
		"service:web team-web developers"})
}

func TestRecordsGiveBusinessLinks(t *testing.T) {
	g := build(t,
		service(t, "billing", []string{"developers"}, nil),
		records(t, "crm", []string{"sales"}, `{"records":[{"kind":"customer","id":"c1","name":"Ромашка","owner":"sales","extra":1}]}`),
		records(t, "helpdesk", []string{"support"}, `{"records":[
			{"kind":"ticket","id":"T-1","name":"one","service":"billing","customer":"c1"},
			{"kind":"ticket","id":"T-2","service":"no-such","customer":"no-such"},
			{"kind":"wiki","id":"x"},{"kind":"ticket","id":""}]}`),
		records(t, "jira", []string{"developers"}, `not json`),
	)
	equal(t, links(g), []string{"ticket:T-1 about service:billing support", "ticket:T-1 for customer:c1 support"})
	equal(t, nodes(g), []string{"customer:c1 sales sales", "service:billing team-billing developers",
		"ticket:T-1  support", "ticket:T-2  support"})
}

func TestConflictingDeclarationsKeepOnlySharedGroups(t *testing.T) {
	a := service(t, "billing", []string{"developers", "hr"}, nil)
	b := service(t, "billing", []string{"developers", "sales"}, nil)
	b.Name = "copy"
	equal(t, nodes(build(t, a, b)), []string{"service:billing team-billing developers"})

	b.Groups = []string{"sales"}
	caller := service(t, "web", []string{"developers"}, map[string]string{"a.go": `"http://billing"`})
	g := build(t, a, b, caller)
	equal(t, nodes(g), []string{"service:web team-web developers"})
	equal(t, links(g), []string{})
}

func TestFailedSourceIsLeftOut(t *testing.T) {
	gone := service(t, "billing", []string{"developers"}, nil)
	gone.Connector = &connectors.Files{Root: filepath.Join(t.TempDir(), "missing"), Match: Match}
	builder := &Builder{Log: slog.New(slog.DiscardHandler), Sources: []Source{gone,
		service(t, "web", []string{"developers"}, map[string]string{"a.go": `"http://billing"`})}}
	g, err := builder.Build(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	equal(t, nodes(g), []string{"service:web team-web developers"})
	equal(t, links(g), []string{})

	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := builder.Build(ctx); err == nil {
		t.Fatal("a cancelled build must not replace the graph")
	}
}

func TestChangedFilesAreReadAgain(t *testing.T) {
	a := service(t, "billing", []string{"developers"}, nil)
	b := service(t, "web", []string{"developers"}, map[string]string{"a.go": `"http://billing"`})
	builder := &Builder{Sources: []Source{a, b}, Log: slog.New(slog.DiscardHandler)}
	for range 2 {
		if g, err := builder.Build(context.Background()); err != nil || len(g.Links) != 1 {
			t.Fatal(g.Links, err)
		}
	}
	root := b.Connector.(*connectors.Files).Root
	if err := os.WriteFile(filepath.Join(root, "a.go"), []byte("package a // removed"), 0o600); err != nil {
		t.Fatal(err)
	}
	if g, err := builder.Build(context.Background()); err != nil || len(g.Links) != 0 {
		t.Fatal(g.Links, err)
	}
}

func TestReplaceSendsOneStatementAndReportsFailures(t *testing.T) {
	var statements []string
	var last map[string]any
	status, reply := http.StatusAccepted, `{"data":{}}`
	web := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		user, password, _ := r.BasicAuth()
		if r.URL.Path != "/db/neo4j/query/v2" || user != "neo4j" || password != "pw" {
			t.Error(r.URL.Path, user)
		}
		var body struct {
			Statement  string         `json:"statement"`
			Parameters map[string]any `json:"parameters"`
		}
		_ = json.NewDecoder(r.Body).Decode(&body)
		statements, last = append(statements, body.Statement), body.Parameters
		w.WriteHeader(status)
		_, _ = w.Write([]byte(reply))
	}))
	defer web.Close()
	store := &Neo4j{URL: web.URL, User: "neo4j", Password: "pw"}
	g := Graph{Nodes: []Node{{ID: "service:a", Kind: "service", Name: "a", Groups: []string{"hr"}}}}
	if err := store.Replace(context.Background(), g); err != nil {
		t.Fatal(err)
	}
	if len(statements) != 2 || !strings.Contains(statements[1], "DETACH DELETE") || strings.Contains(statements[1], "service:a") {
		t.Fatal(statements)
	}
	// Empty lists must be arrays, or the statement would fail and keep the old graph.
	if raw, _ := json.Marshal(last); !strings.Contains(string(raw), `"links":[]`) || !strings.Contains(string(raw), `"service:a"`) {
		t.Fatal(string(raw))
	}
	for _, bad := range []struct {
		status int
		body   string
	}{{500, `{}`}, {202, `{"errors":[{"code":"Neo.X","message":"secret detail"}]}`}, {202, `not json`}} {
		status, reply = bad.status, bad.body
		if err := store.Replace(context.Background(), g); err == nil || strings.Contains(err.Error(), "secret detail") {
			t.Fatal(bad, err)
		}
	}
}
