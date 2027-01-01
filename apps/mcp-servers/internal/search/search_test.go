package search

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

type filterJSON struct {
	Must []struct {
		Key   string `json:"key"`
		Match struct {
			Any   []string `json:"any"`
			Value string   `json:"value"`
		} `json:"match"`
	} `json:"must"`
}

func (f *filterJSON) allows(p payload) bool {
	if f == nil {
		return true
	}
	for _, c := range f.Must {
		switch c.Key {
		case "groups":
			if !slices.ContainsFunc(p.Groups, func(g string) bool { return slices.Contains(c.Match.Any, g) }) {
				return false
			}
		case "model":
			if p.Model != c.Match.Value {
				return false
			}
		case "model_version":
			if p.ModelVersion != c.Match.Value {
				return false
			}
		}
	}
	return true
}

type branch struct {
	Using  string      `json:"using"`
	Filter *filterJSON `json:"filter"`
}

type queryJSON struct {
	Prefetch []branch    `json:"prefetch"`
	Using    string      `json:"using"`
	Filter   *filterJSON `json:"filter"`
	Limit    int         `json:"limit"`
}

// backend fakes Qdrant, the embedding model and the reranker.
type backend struct {
	mu                           sync.Mutex
	points                       []payload
	queries                      []queryJSON
	reranked                     []string
	leaky, embedDown, rerankDown bool
	qdrantStatus                 int
}

func (b *backend) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	b.mu.Lock()
	defer b.mu.Unlock()
	switch r.URL.Path {
	case "/v1/embeddings":
		if b.embedDown {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		_, _ = w.Write([]byte(`{"data":[{"index":0,"embedding":[1,0]}]}`))
	case "/v1/rerank":
		if b.rerankDown {
			w.WriteHeader(http.StatusInternalServerError)
			return
		}
		var in struct {
			Documents []string `json:"documents"`
		}
		_ = json.NewDecoder(r.Body).Decode(&in)
		b.reranked = append(b.reranked, in.Documents...)
		var results []map[string]any
		// The last document wins.
		for i := range in.Documents {
			results = append(results, map[string]any{"index": i, "relevance_score": float64(i)})
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"results": results})
	case "/collections/docs/points/query", "/collections/docs-next/points/query":
		if b.qdrantStatus != 0 {
			w.WriteHeader(b.qdrantStatus)
			return
		}
		var q queryJSON
		_ = json.NewDecoder(r.Body).Decode(&q)
		b.queries = append(b.queries, q)
		var points []map[string]any
		stored := b.points
		if strings.Contains(r.URL.Path, "docs-next") {
			stored = []payload{fragment("docs", "support/next.md", "support", "next index")}
		}
		for _, p := range stored {
			allowed := q.Filter.allows(p)
			if len(q.Prefetch) > 0 {
				allowed = allowed && slices.ContainsFunc(q.Prefetch, func(x branch) bool { return x.Filter.allows(p) })
			}
			if (allowed || b.leaky) && len(points) < q.Limit {
				points = append(points, map[string]any{"payload": p})
			}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"result": map[string]any{"points": points}})
	default:
		w.WriteHeader(http.StatusNotFound)
	}
}

func fragment(source, path, group, text string) payload {
	return payload{Source: source, Path: path, Text: text, Groups: []string{group}, Model: "bge", ModelVersion: "1",
		ModifiedAt: time.Date(2026, 3, 4, 5, 6, 7, 0, time.UTC)}
}

func newBackend(t *testing.T) (*backend, *Searcher) {
	t.Helper()
	b := &backend{points: []payload{
		fragment("docs", "support/export errors.md", "support", "support secret"),
		fragment("docs", "hr/salaries.md", "hr", "hr secret"),
		fragment("wiki", "support/passwords.md", "support", "support reset"),
	}}
	web := httptest.NewServer(b)
	t.Cleanup(web.Close)
	searcher, err := New(Config{
		QdrantURL: web.URL, Collection: "docs",
		EmbeddingsURL: web.URL, EmbeddingsModel: "bge", EmbeddingsVersion: "1",
		RerankURL: web.URL, RerankModel: "rr",
		Links: `{"docs":"https://git.example/docs/"}`,
	})
	if err != nil {
		t.Fatal(err)
	}
	return b, searcher
}

type bearer struct{ token, conversation string }

func (b bearer) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Authorization", "Bearer "+b.token)
	if b.conversation != "" {
		r.Header.Set("x-conversation-id", b.conversation)
	}
	return http.DefaultTransport.RoundTrip(r)
}

// connect runs the search server behind real token verification and returns a session per group.
func connect(t *testing.T, searcher *Searcher) func(group string, conversation ...string) *mcp.ClientSession {
	t.Helper()
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	set := jose.JSONWebKeySet{Keys: []jose.JSONWebKey{{Key: &key.PublicKey, KeyID: "k", Algorithm: "RS256", Use: "sig"}}}
	issuer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(set)
	}))
	t.Cleanup(issuer.Close)
	server := auth.NewServer("search")
	Register(server, searcher)
	handler, err := auth.Handler("search", auth.Config{Issuer: issuer.URL, JWKSURL: issuer.URL, Audience: "mcp"}, server)
	if err != nil {
		t.Fatal(err)
	}
	web := httptest.NewServer(handler)
	t.Cleanup(web.Close)
	signer, err := jose.NewSigner(jose.SigningKey{Algorithm: jose.RS256, Key: key}, (&jose.SignerOptions{}).WithHeader("kid", "k"))
	if err != nil {
		t.Fatal(err)
	}
	return func(group string, conversation ...string) *mcp.ClientSession {
		claims, _ := json.Marshal(map[string]any{"iss": issuer.URL, "aud": "mcp", "sub": "u-" + group,
			"exp": time.Now().Add(time.Minute).Unix(), "groups": []string{group}})
		signed, err := signer.Sign(claims)
		if err != nil {
			t.Fatal(err)
		}
		token, err := signed.CompactSerialize()
		if err != nil {
			t.Fatal(err)
		}
		client := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "0"}, nil)
		session, err := client.Connect(context.Background(), &mcp.StreamableClientTransport{
			Endpoint: web.URL, HTTPClient: &http.Client{Transport: bearer{token, strings.Join(conversation, "")}}, DisableStandaloneSSE: true,
		}, nil)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = session.Close() })
		return session
	}
}

func call(t *testing.T, session *mcp.ClientSession, arguments map[string]any) (Response, string, bool) {
	t.Helper()
	result, err := session.CallTool(context.Background(), &mcp.CallToolParams{Name: "search_docs", Arguments: arguments})
	if err != nil {
		t.Fatal(err)
	}
	text := result.Content[0].(*mcp.TextContent).Text
	var response Response
	if !result.IsError {
		if err := json.Unmarshal([]byte(text), &response); err != nil {
			t.Fatal(err)
		}
	}
	return response, text, result.IsError
}

func texts(r Response) []string {
	out := []string{}
	for _, f := range r.Fragments {
		out = append(out, f.Text)
	}
	slices.Sort(out)
	return out
}

func TestDepartmentsSeeOnlyTheirDocuments(t *testing.T) {
	for _, down := range []bool{false, true} {
		b, searcher := newBackend(t)
		b.embedDown = down
		session := connect(t, searcher)
		for group, want := range map[string][]string{
			"support": {"support reset", "support secret"},
			"hr":      {"hr secret"},
			"sales":   {},
		} {
			response, raw, failed := call(t, session(group), map[string]any{"query": "secret"})
			if failed || !slices.Equal(texts(response), want) {
				t.Fatalf("embedDown=%v %s: %s", down, group, raw)
			}
		}
		// The filter is inside every branch of every query, not only around the fused result.
		for _, q := range b.queries {
			filters := []*filterJSON{q.Filter}
			for _, p := range q.Prefetch {
				filters = append(filters, p.Filter)
			}
			for _, f := range filters {
				if f == nil || !slices.ContainsFunc(f.Must, func(c struct {
					Key   string `json:"key"`
					Match struct {
						Any   []string `json:"any"`
						Value string   `json:"value"`
					} `json:"match"`
				}) bool {
					return c.Key == "groups" && len(c.Match.Any) == 1
				}) {
					t.Fatalf("query without a group filter: %+v", q)
				}
			}
		}
	}
}

func TestForgedGroupsAreIgnored(t *testing.T) {
	_, searcher := newBackend(t)
	response, raw, failed := call(t, connect(t, searcher)("support"),
		map[string]any{"query": "secret", "groups": []string{"hr"}, "filter": map[string]any{}})
	if failed || !slices.Equal(texts(response), []string{"support reset", "support secret"}) {
		t.Fatal(raw)
	}
}

func TestForeignPointsFromTheStoreAreDropped(t *testing.T) {
	b, searcher := newBackend(t)
	b.leaky = true
	response, raw, _ := call(t, connect(t, searcher)("support"), map[string]any{"query": "secret"})
	if strings.Contains(raw, "hr secret") || slices.ContainsFunc(b.reranked, func(d string) bool { return strings.Contains(d, "hr secret") }) {
		t.Fatalf("leak: %s %q %+v", raw, b.reranked, response)
	}
}

func TestModesAndFallbacks(t *testing.T) {
	for name, c := range map[string]struct {
		embedDown, rerankDown, noReranker bool
		mode, first                       string
	}{
		"hybrid":      {mode: "hybrid", first: "support reset"},
		"no model":    {embedDown: true, mode: "keywords", first: "support secret"},
		"no reranker": {rerankDown: true, mode: "keywords", first: "support secret"},
		"neither":     {embedDown: true, rerankDown: true, mode: "keywords", first: "support secret"},
		"unset":       {noReranker: true, mode: "keywords", first: "support secret"},
	} {
		b, searcher := newBackend(t)
		b.embedDown, b.rerankDown = c.embedDown, c.rerankDown
		if c.noReranker {
			searcher.rerankURL = ""
		}
		response, raw, failed := call(t, connect(t, searcher)("support"), map[string]any{"query": "secret"})
		if failed || response.Mode != c.mode || response.Fragments[0].Text != c.first {
			t.Fatalf("%s: %s", name, raw)
		}
		last := b.queries[len(b.queries)-1]
		if c.mode == "keywords" && (len(last.Prefetch) != 0 || last.Using != "text") {
			t.Fatalf("%s: %+v", name, last)
		}
		if c.mode == "hybrid" && len(last.Prefetch) != 2 {
			t.Fatalf("%s: %+v", name, last)
		}
	}
}

func TestOtherModelVectorsAreNotCompared(t *testing.T) {
	b, searcher := newBackend(t)
	searcher.version = "2"
	call(t, connect(t, searcher)("support"), map[string]any{"query": "secret"})
	dense := b.queries[0].Prefetch[0]
	if dense.Using != "dense" || dense.Filter.allows(b.points[0]) {
		t.Fatalf("%+v", dense)
	}
}

func TestSourceDateLinkAndLimit(t *testing.T) {
	_, searcher := newBackend(t)
	searcher.rerankURL = ""
	session := connect(t, searcher)("support")
	response, raw, _ := call(t, session, map[string]any{"query": "secret"})
	first, second := response.Fragments[0], response.Fragments[1]
	if first.Source != "docs" || first.Path != "support/export errors.md" || first.Date != "2026-03-04" ||
		first.Link != "https://git.example/docs/support/export%20errors.md" || second.Link != "" {
		t.Fatal(raw)
	}
	if one, raw, _ := call(t, session, map[string]any{"query": "secret", "limit": 1}); len(one.Fragments) != 1 {
		t.Fatal(raw)
	}
	b, searcher := newBackend(t)
	for range 30 {
		b.points = append(b.points, fragment("docs", "support/x.md", "support", "x"))
	}
	if many, raw, _ := call(t, connect(t, searcher)("support"), map[string]any{"query": "x", "limit": 500}); len(many.Fragments) != 20 {
		t.Fatal(len(many.Fragments), raw)
	}
}

func TestStoreFailures(t *testing.T) {
	b, searcher := newBackend(t)
	session := connect(t, searcher)("support")
	b.qdrantStatus = http.StatusInternalServerError
	if _, raw, failed := call(t, session, map[string]any{"query": "secret"}); !failed || raw != "unavailable" {
		t.Fatal(raw)
	}
	b.qdrantStatus = http.StatusNotFound
	if response, raw, failed := call(t, session, map[string]any{"query": "secret"}); failed || len(response.Fragments) != 0 {
		t.Fatal(raw)
	}
	for _, query := range []string{" ", strings.Repeat("a", 5000)} {
		if _, raw, failed := call(t, session, map[string]any{"query": query}); !failed || raw != "invalid_query" {
			t.Fatal(raw)
		}
	}
	empty, err := New(Config{})
	if err != nil {
		t.Fatal(err)
	}
	if _, raw, failed := call(t, connect(t, empty)("support"), map[string]any{"query": "secret"}); !failed || raw != "unavailable" {
		t.Fatal(raw)
	}
}

func TestConfig(t *testing.T) {
	for _, c := range []Config{
		{Links: `not json`},
		{Links: `{"docs":"javascript:alert(1)"}`},
		{QdrantURL: "http://q", EmbeddingsURL: "http://e"},
		{QdrantURL: "http://q", RerankURL: "http://r"},
	} {
		if _, err := New(c); err == nil {
			t.Errorf("accepted %+v", c)
		}
	}
}

// 008 T010: the same rule as the gateway route chooses the index of a conversation.
func TestCanaryPicksTheIndexByConversation(t *testing.T) {
	const inside, outside = "6f1c2a8e-0b7d-4f43-9a51-2d9c4e7b1a00", "6f1c2a8e-0b7d-4f43-9a51-2d9c4e7b1aff"
	for _, c := range []struct {
		share        int
		conversation string
		next         bool
	}{
		{0, inside, false}, {10, inside, true}, {10, outside, false}, {10, "", false}, {100, outside, true}, {100, "", true},
	} {
		_, searcher := newBackend(t)
		searcher.candidate, searcher.share = "docs-next", c.share
		response, _, isError := call(t, connect(t, searcher)("support", c.conversation), map[string]any{"query": "reset"})
		if got := slices.Equal(texts(response), []string{"next index"}); isError || got != c.next {
			t.Errorf("share %d, conversation %q: fragments %v", c.share, c.conversation, texts(response))
		}
	}
}

func TestCanaryConfig(t *testing.T) {
	for _, c := range []Config{{CanaryShare: "10"}, {CanaryShare: "50", CandidateCollection: "docs-next"}, {CanaryShare: "ten", CandidateCollection: "docs-next"}} {
		if _, err := New(c); err == nil {
			t.Errorf("accepted %+v", c)
		}
	}
	for _, share := range []string{"", "0", "10", "100"} {
		if _, err := New(Config{CanaryShare: share, CandidateCollection: "docs-next"}); err != nil {
			t.Errorf("share %q: %v", share, err)
		}
	}
}

// The golden file belongs to the indexer: both sides must cut words the same way.
func TestTermsMatchTheIndexer(t *testing.T) {
	data, err := os.ReadFile("../../../indexer/internal/lexical/testdata/terms.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Text  string   `json:"text"`
		Terms []string `json:"terms"`
	}
	if err := json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	for _, c := range cases {
		if got := terms(c.Text); !slices.Equal(got, c.Terms) {
			t.Errorf("terms(%q) = %q, want %q", c.Text, got, c.Terms)
		}
	}
}
