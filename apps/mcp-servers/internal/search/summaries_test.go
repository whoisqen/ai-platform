package search

import (
	"context"
	"slices"
	"testing"
)

func TestSummariesFollowTheGroups(t *testing.T) {
	for name, leaky := range map[string]bool{"filtered store": false, "faulty store": true} {
		b, _ := newBackend(t)
		var asked []extraFilter
		url := withExtra(t, b, map[string][]payload{"summaries": {
			fragment("summary", "section/support.md", "support", "support summary"),
			fragment("summary", "section/sales.md", "sales", "sales summary"),
			{Source: "summary", Path: "section/mixed.md", Text: "mixed summary", Groups: []string{}},
		}}, &leaky, &asked)
		s, err := New(Config{QdrantURL: url, Collection: "docs", Summaries: "summaries"})
		if err != nil {
			t.Fatal(err)
		}
		got, err := s.Search(context.Background(), "alice", []string{"support"}, "summary", 20)
		if err != nil {
			t.Fatal(err)
		}
		found := texts(got)
		if !slices.Contains(found, "support summary") || slices.Contains(found, "sales summary") || slices.Contains(found, "mixed summary") {
			t.Fatalf("%s: %q", name, found)
		}
	}
	if _, err := New(Config{Collection: "docs", Summaries: "docs"}); err == nil {
		t.Fatal("summaries in the documents collection are accepted")
	}
}
