package search

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"
)

type extraFilter struct {
	Must []struct {
		Key   string `json:"key"`
		Match struct {
			Any   []string `json:"any"`
			Value string   `json:"value"`
		} `json:"match"`
		Range struct {
			Gt float64 `json:"gt"`
		} `json:"range"`
	} `json:"must"`
}

// withExtra adds further collections in front of the fake backend and records their filters.
func withExtra(t *testing.T, b *backend, collections map[string][]payload, leaky *bool, asked *[]extraFilter) string {
	t.Helper()
	web := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		name, ok := strings.CutSuffix(strings.TrimPrefix(r.URL.Path, "/collections/"), "/points/query")
		points, extra := collections[name]
		if !ok || !extra {
			b.ServeHTTP(w, r)
			return
		}
		var q struct {
			Filter extraFilter `json:"filter"`
		}
		_ = json.NewDecoder(r.Body).Decode(&q)
		*asked = append(*asked, q.Filter)
		var out []map[string]any
		for _, p := range points {
			allowed := true
			for _, c := range q.Filter.Must {
				switch c.Key {
				case "uploader":
					allowed = allowed && p.Uploader == c.Match.Value
				case "expires_at":
					allowed = allowed && float64(p.ExpiresAt) > c.Range.Gt
				case "groups":
					allowed = allowed && slices.ContainsFunc(p.Groups, func(g string) bool { return slices.Contains(c.Match.Any, g) })
				}
			}
			if allowed || *leaky {
				out = append(out, map[string]any{"payload": p})
			}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"result": map[string]any{"points": out}})
	}))
	t.Cleanup(web.Close)
	return web.URL
}

func upload(owner, text string, expires time.Time) payload {
	return payload{Source: "upload", Path: owner + ".txt", Text: text, Groups: []string{}, Uploader: owner,
		ExpiresAt: expires.Unix(), Model: "bge", ModelVersion: "1"}
}

func uploadSearcher(t *testing.T, leaky *bool, asked *[]extraFilter) (*backend, *Searcher) {
	t.Helper()
	b, _ := newBackend(t)
	later := time.Now().Add(time.Hour)
	url := withExtra(t, b, map[string][]payload{"uploads": {
		upload("alice", "alice upload", later),
		upload("bob", "bob upload", later),
		upload("alice", "expired upload", time.Now().Add(-time.Minute)),
	}}, leaky, asked)
	s, err := New(Config{QdrantURL: url, Collection: "docs", Uploads: "uploads",
		EmbeddingsURL: url, EmbeddingsModel: "bge", EmbeddingsVersion: "1", RerankURL: url, RerankModel: "r"})
	if err != nil {
		t.Fatal(err)
	}
	return b, s
}

func TestUploadsAreSeenOnlyByTheirOwner(t *testing.T) {
	for name, leaky := range map[string]bool{"filtered store": false, "faulty store": true} {
		for _, down := range []bool{false, true} {
			var asked []extraFilter
			b, s := uploadSearcher(t, &leaky, &asked)
			b.embedDown = down
			got, err := s.Search(context.Background(), "alice", []string{"support"}, "upload secret", 20)
			if err != nil {
				t.Fatal(err)
			}
			found := texts(got)
			if !slices.Contains(found, "alice upload") || slices.Contains(found, "bob upload") || slices.Contains(found, "expired upload") {
				t.Fatalf("%s, model down %v: %q", name, down, found)
			}
			if !slices.Contains(found, "support secret") {
				t.Fatalf("%s: company documents are missing: %q", name, found)
			}
			if len(asked) == 0 {
				t.Fatal("the uploads collection was not asked")
			}
			if slices.Contains(b.reranked, "bob upload") || slices.Contains(b.reranked, "expired upload") {
				t.Fatalf("%s: a foreign upload reached the reranker", name)
			}
		}
	}
}

func TestUploadsNeedASubjectAndAnotherCollection(t *testing.T) {
	var asked []extraFilter
	leaky := true
	_, s := uploadSearcher(t, &leaky, &asked)
	got, err := s.Search(context.Background(), "", []string{"support"}, "upload", 20)
	if err != nil || len(asked) != 0 || slices.Contains(texts(got), "alice upload") {
		t.Fatalf("uploads without a subject: %v %q", err, texts(got))
	}
	if _, err := New(Config{Collection: "docs", Uploads: "docs"}); err == nil {
		t.Fatal("uploads in the documents collection are accepted")
	}
}
