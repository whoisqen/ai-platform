package versions

import (
	"context"
	"errors"
	"fmt"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Postgres keeps the switch records.
type Postgres struct{ pool *pgxpool.Pool }

// NewPostgres creates the table if it is missing.
func NewPostgres(ctx context.Context, pool *pgxpool.Pool) (*Postgres, error) {
	_, err := pool.Exec(ctx, `CREATE TABLE IF NOT EXISTS indexer_versions (
		alias text PRIMARY KEY,
		current text NOT NULL,
		previous text NOT NULL,
		switched_at timestamptz NOT NULL,
		score double precision NOT NULL)`)
	if err != nil {
		return nil, fmt.Errorf("create version table: %w", err)
	}
	return &Postgres{pool: pool}, nil
}

// Load returns the zero Record for an alias that was never switched.
func (p *Postgres) Load(ctx context.Context, alias string) (Record, error) {
	var r Record
	err := p.pool.QueryRow(ctx, "SELECT current, previous, switched_at, score FROM indexer_versions WHERE alias = $1", alias).
		Scan(&r.Current, &r.Previous, &r.SwitchedAt, &r.Score)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return Record{}, fmt.Errorf("read version record: %w", err)
	}
	return r, nil
}

// Save replaces the record of the alias.
func (p *Postgres) Save(ctx context.Context, alias string, r Record) error {
	_, err := p.pool.Exec(ctx, `INSERT INTO indexer_versions VALUES ($1, $2, $3, $4, $5)
		ON CONFLICT (alias) DO UPDATE SET current = excluded.current, previous = excluded.previous,
		switched_at = excluded.switched_at, score = excluded.score`, alias, r.Current, r.Previous, r.SwitchedAt, r.Score)
	if err != nil {
		return fmt.Errorf("save version record: %w", err)
	}
	return nil
}
