//go:build postgres

package pipeline

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
)

func TestBadFileNameDoesNotBlockPostgres(t *testing.T) {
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
	var encoding string
	if err := pool.QueryRow(ctx, "SHOW server_encoding").Scan(&encoding); err != nil || encoding != "UTF8" {
		t.Fatalf("the test database must be UTF8, got %q %v", encoding, err)
	}
	store, err := queue.NewPostgres(ctx, pool)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := pool.Exec(ctx, "TRUNCATE indexer_events, indexer_documents, indexer_embeddings"); err != nil {
		t.Fatal(err)
	}
	root := t.TempDir()
	for _, path := range []string{"support/good.md", "support/bad\xff.md", "support/dir\xfe/in.md"} {
		full := filepath.Join(root, path)
		if err := errors.Join(os.MkdirAll(filepath.Dir(full), 0o755), os.WriteFile(full, []byte("Good."), 0o644)); err != nil {
			t.Fatal(err)
		}
	}
	f := setup(t)
	f.ix.Store = store
	f.ix.Sources[0].Connector = &connectors.Files{Root: root}
	f.sync()
	f.want("Good.")
}
