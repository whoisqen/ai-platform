//go:build qdrant

package index

import (
	"context"
	"os"
	"testing"
	"time"
)

// Writes the fixtures that apps/mcp-servers/internal/search reads back with the same Qdrant.
func TestLiveQdrantWrites(t *testing.T) {
	q := &Qdrant{URL: os.Getenv("QDRANT_TEST_URL"), APIKey: os.Getenv("QDRANT_TEST_WRITE_KEY"), Collection: "contract"}
	ctx := context.Background()
	point := func(id, doc, group, text string) Point {
		return Point{ID: id, Vector: []float32{1, 0}, Payload: Payload{DocID: "docs/" + doc, Source: "docs", Path: doc, Text: text,
			Groups: []string{group}, Model: "bge", ModelVersion: "1", ModifiedAt: time.Now()}}
	}
	points := []Point{
		point("00000000-0000-4000-8000-000000000001", "support/export.md", "support", "Помилка експорту EXP-101"),
		point("00000000-0000-4000-8000-000000000002", "hr/salaries.md", "hr", "Помилка в зарплатах EXP-101"),
		point("00000000-0000-4000-8000-000000000003", "support/revoked.md", "support", "EXP-101 revoked"),
	}
	if err := q.Upsert(ctx, points); err != nil {
		t.Fatal(err)
	}
	if err := q.SetGroups(ctx, "docs/support/revoked.md", []string{"management"}); err != nil {
		t.Fatal(err)
	}
	stored, err := q.Scan(ctx)
	if err != nil || len(stored) != 3 {
		t.Fatalf("scan: %d chunks, %v", len(stored), err)
	}
	for _, s := range stored {
		if s.DocID != "docs/"+s.Path || s.Source != "docs" || len(s.Groups) != 1 {
			t.Errorf("scanned chunk %+v", s)
		}
	}
}
