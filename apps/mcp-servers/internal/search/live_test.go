//go:build qdrant

package search

import (
	"context"
	"net/http/httptest"
	"os"
	"testing"
)

// Reads what apps/indexer/internal/index wrote: the schema and the group filter on a real Qdrant.
func TestLiveQdrantSearch(t *testing.T) {
	models := &backend{}
	web := httptest.NewServer(models)
	defer web.Close()
	searcher, err := New(Config{
		QdrantURL: os.Getenv("QDRANT_TEST_URL"), QdrantKey: os.Getenv("QDRANT_TEST_READ_KEY"), Collection: "contract",
		EmbeddingsURL: web.URL, EmbeddingsModel: "bge", EmbeddingsVersion: "1", RerankURL: web.URL, RerankModel: "rr",
	})
	if err != nil {
		t.Fatal(err)
	}
	for _, embedDown := range []bool{false, true} {
		models.embedDown = embedDown
		for group, want := range map[string]string{"support": "support/export.md", "hr": "hr/salaries.md", "sales": ""} {
			response, err := searcher.Search(context.Background(), "tester", []string{group}, "помилки експорту exp-101", 10)
			if err != nil {
				t.Fatal(err)
			}
			got := ""
			for _, f := range response.Fragments {
				got += f.Path
			}
			if got != want || embedDown != (response.Mode == modeKeywords) {
				t.Errorf("embedDown=%v %s: %+v", embedDown, group, response)
			}
		}
	}
}
