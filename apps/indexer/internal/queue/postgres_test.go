//go:build postgres

package queue_test

import (
	"context"
	"os"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue/queuetest"
)

func TestPostgresStore(t *testing.T) {
	url := os.Getenv("INDEXER_TEST_DATABASE_URL")
	if url == "" {
		t.Fatal("INDEXER_TEST_DATABASE_URL is not set")
	}
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)
	queuetest.Contract(t, func(t *testing.T) queue.Store {
		store, err := queue.NewPostgres(ctx, pool)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := pool.Exec(ctx, "TRUNCATE indexer_events, indexer_documents, indexer_embeddings"); err != nil {
			t.Fatal(err)
		}
		return store
	})
}
