package graph

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
)

type fakeNode struct {
	id     string
	groups []string
}

type fakeLink struct {
	from, to, kind string
	groups         []string
}

// store fakes the Query API; leaky ignores the group filter of the statements.
type store struct {
	t         *testing.T
	nodes     []fakeNode
	links     []fakeLink
	leaky     bool
	status    int
	reply     string
	statement []string
}

func shared(a []string, b []any) bool {
	return slices.ContainsFunc(b, func(g any) bool { return slices.Contains(a, g.(string)) })
}

func row(n fakeNode) []any {
	kind, name, _ := strings.Cut(n.id, ":")
	return []any{n.id, kind, name, "team-" + name, "src", n.groups}
}

func (s *store) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Statement  string         `json:"statement"`
		AccessMode string         `json:"accessMode"`
		Parameters map[string]any `json:"parameters"`
	}
	_ = json.NewDecoder(r.Body).Decode(&body)
	s.statement = append(s.statement, body.Statement)
	if body.AccessMode != "Read" || !strings.Contains(body.Statement, "$groups") {
		s.t.Errorf("not a filtered read: %s %s", body.AccessMode, body.Statement)
	}
	if s.status != 0 {
		w.WriteHeader(s.status)
		_, _ = w.Write([]byte(s.reply))
		return
	}
	groups := body.Parameters["groups"].([]any)
	find := func(id string) (fakeNode, bool) {
		i := slices.IndexFunc(s.nodes, func(n fakeNode) bool { return n.id == id })
		if i < 0 {
			return fakeNode{}, false
		}
		return s.nodes[i], true
	}
	values := [][]any{}
	if entity, ok := body.Parameters["entity"].(string); ok {
		for _, n := range s.nodes {
			_, name, _ := strings.Cut(n.id, ":")
			if (n.id == entity || strings.EqualFold(name, entity)) && (s.leaky || shared(n.groups, groups)) {
				values = append(values, row(n))
			}
		}
	} else {
		relation := body.Parameters["relation"].(string)
		for _, l := range s.links {
			from, _ := find(l.from)
			if !slices.ContainsFunc(body.Parameters["ids"].([]any), func(id any) bool { return id == l.to }) ||
				relation != "" && l.kind != relation || !s.leaky && !(shared(l.groups, groups) && shared(from.groups, groups)) {
				continue
			}
			values = append(values, append(row(from), l.kind, l.to, l.groups))
		}
	}
	w.WriteHeader(http.StatusAccepted)
	_ = json.NewEncoder(w).Encode(map[string]any{"data": map[string]any{"values": values}})
}

var both = []string{"developers", "hr"}

func setup(t *testing.T) (*store, *Querier) {
	developers := []string{"developers"}
	s := &store{t: t,
		nodes: []fakeNode{{"service:a", both}, {"service:b", developers}, {"service:c", developers},
			{"service:secret", []string{"hr"}}, {"service:behind", developers}, {"service:d", developers}},
		links: []fakeLink{
			{"service:b", "service:a", "calls", developers},
			{"service:c", "service:b", "calls", developers},
			{"service:secret", "service:a", "calls", []string{"hr"}},
			{"service:behind", "service:secret", "calls", developers},
			// Both ends are open, the link itself is not.
			{"service:d", "service:a", "calls", []string{"hr"}},
			{"service:a", "service:c", "about", developers},
		}}
	web := httptest.NewServer(s)
	t.Cleanup(web.Close)
	q, err := New(Config{URL: web.URL, User: "neo4j", Password: "pw"})
	if err != nil {
		t.Fatal(err)
	}
	return s, q
}

func ids(r Response) []string {
	out := []string{}
	for _, n := range r.Nodes {
		out = append(out, fmt.Sprintf("%s %d", n.ID, n.Distance))
	}
	return out
}

func TestTraversalShowsOnlyWhatTheGroupsMayRead(t *testing.T) {
	for _, leaky := range []bool{false, true} {
		s, q := setup(t)
		s.leaky = leaky
		got, err := q.Query(context.Background(), []string{"developers"}, "a", "calls", 3)
		if err != nil {
			t.Fatal(err)
		}
		want := []string{"service:a 0", "service:b 1", "service:c 2"}
		raw, _ := json.Marshal(got)
		if !slices.Equal(ids(got), want) || len(got.Relations) != 2 || strings.Contains(string(raw), "secret") ||
			!slices.Equal(got.Owners, []string{"team-a", "team-b", "team-c"}) {
			t.Fatalf("leaky=%v: %s", leaky, raw)
		}
	}
}

func TestDepthRelationAndCycles(t *testing.T) {
	_, q := setup(t)
	for _, c := range []struct {
		relation string
		depth    int
		want     int
		links    int
	}{{"", 0, 2, 1}, {"", 1, 2, 1}, {"", 9, 3, 3}, {"about", 3, 1, 0}} {
		got, err := q.Query(context.Background(), []string{"developers"}, "a", c.relation, c.depth)
		if err != nil || len(got.Nodes) != c.want || len(got.Relations) != c.links {
			t.Errorf("%+v: %v %v %v", c, ids(got), got.Relations, err)
		}
	}
}

func TestErrors(t *testing.T) {
	s, q := setup(t)
	for _, c := range []struct{ entity, relation, want string }{
		{"secret", "", "not_found"}, {"nothing", "", "not_found"}, {" ", "", "invalid_query"},
		{"a", "drop", "invalid_query"}, {strings.Repeat("a", 201), "", "invalid_query"},
	} {
		if _, err := q.Query(context.Background(), []string{"developers"}, c.entity, c.relation, 1); err == nil || err.Error() != c.want {
			t.Errorf("%q: %v", c.entity, err)
		}
	}
	for _, bad := range []struct {
		status int
		body   string
	}{{500, "{}"}, {202, `{"errors":[{"code":"Neo.X"}]}`}, {202, "nope"}} {
		s.status, s.reply = bad.status, bad.body
		if _, err := q.Query(context.Background(), []string{"developers"}, "a", "", 1); err == nil || err.Error() != "unavailable" {
			t.Errorf("%+v: %v", bad, err)
		}
	}
	if _, err := q.Query(context.Background(), nil, "a", "", 1); err == nil || err.Error() != "unavailable" {
		t.Error(err)
	}
	unset, err := New(Config{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := unset.Query(context.Background(), []string{"hr"}, "a", "", 1); err == nil || err.Error() != "unavailable" {
		t.Error(err)
	}
	if _, err := New(Config{URL: "http://neo4j:7474"}); err == nil {
		t.Error("a URL without credentials was accepted")
	}
}

func TestLargeAnswersAreCutAndSaySo(t *testing.T) {
	s, q := setup(t)
	s.nodes, s.links = []fakeNode{{"service:hub", both}}, nil
	for i := range 250 {
		id := fmt.Sprintf("service:n%03d", i)
		s.nodes = append(s.nodes, fakeNode{id, []string{"developers"}})
		s.links = append(s.links, fakeLink{id, "service:hub", "calls", []string{"developers"}})
	}
	got, err := q.Query(context.Background(), []string{"developers"}, "hub", "", 2)
	if err != nil || len(got.Nodes) != maxNodes || !got.Truncated || len(got.Relations) != maxNodes-1 {
		t.Fatal(len(got.Nodes), len(got.Relations), got.Truncated, err)
	}
}
