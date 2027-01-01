package versions

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
)

func TestQdrantFindFiltersEveryBranch(t *testing.T) {
	var query struct {
		Prefetch []struct {
			Filter json.RawMessage `json:"filter"`
		} `json:"prefetch"`
		Filter json.RawMessage `json:"filter"`
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case strings.HasSuffix(r.URL.Path, "/points/scroll"):
			_, _ = w.Write([]byte(`{"result":{"points":[{"payload":{"model":"m1"}}]}}`))
		case r.URL.Path == "/v1/embeddings":
			_, _ = w.Write([]byte(`{"data":[{"index":0,"embedding":[1,0]}]}`))
		default:
			_ = json.NewDecoder(r.Body).Decode(&query)
			_, _ = w.Write([]byte(`{"result":{"points":[{"payload":{"source":"docs","path":"a.md"}}]}}`))
		}
	}))
	defer server.Close()
	q := &Qdrant{URL: server.URL, EmbeddingsURL: server.URL}
	found, err := q.Find(context.Background(), "v1", "question", []string{"support"}, 5)
	if err != nil || !slices.Equal(found, []Document{{Source: "docs", Path: "a.md"}}) {
		t.Fatalf("%v, %v", found, err)
	}
	want := `{"must":[{"key":"groups","match":{"any":["support"]}}]}`
	filters := []json.RawMessage{query.Filter}
	for _, branch := range query.Prefetch {
		filters = append(filters, branch.Filter)
	}
	if len(filters) != 3 {
		t.Fatalf("branches: %d", len(filters))
	}
	for _, filter := range filters {
		if string(filter) != want {
			t.Errorf("filter %s", filter)
		}
	}
}

func TestQdrantFindNeedsGroups(t *testing.T) {
	if _, err := (&Qdrant{URL: "http://127.0.0.1:1"}).Find(context.Background(), "v1", "question", nil, 5); err == nil {
		t.Fatal("a question without groups was searched")
	}
}
