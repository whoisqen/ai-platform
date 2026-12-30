package audit

import (
	"context"
	_ "embed"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

//go:embed schema.sql
var schema string

// Postgres is the log in PostgreSQL; the database role decides what each program may do.
type Postgres struct{ Pool *pgxpool.Pool }

// Migrate creates the schema and partitions; it runs as the owner of the tables.
func (p Postgres) Migrate(ctx context.Context, now time.Time) error {
	if _, err := p.Pool.Exec(ctx, schema); err != nil {
		return fmt.Errorf("schema: %w", err)
	}
	return p.EnsurePartitions(ctx, dayOf(now).Add(-maxLate-24*time.Hour), dayOf(now).AddDate(0, 0, ahead))
}

// Append inserts a record; a repeated delivery is ignored.
func (p Postgres) Append(ctx context.Context, r Record) error {
	// No conflict target: naming one would need the SELECT privilege.
	_, err := p.Pool.Exec(ctx, `INSERT INTO audit.actions (id, call_id, at, starter, session_id, repository, tool, target, outcome, commit, tokens)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) ON CONFLICT DO NOTHING`,
		r.ID, r.CallID, r.At, r.Starter, r.SessionID, r.Repository, r.Tool, r.Target, r.Outcome, r.Commit, r.Tokens)
	if err != nil {
		return fmt.Errorf("insert: %w", err)
	}
	return nil
}

// EnsurePartitions creates the daily partitions from one day to another.
func (p Postgres) EnsurePartitions(ctx context.Context, from, to time.Time) error {
	if _, err := p.Pool.Exec(ctx, `SELECT audit.ensure_partitions($1::date, $2::date)`, from, to); err != nil {
		return fmt.Errorf("partitions: %w", err)
	}
	return nil
}

// Days lists the days that have a partition.
func (p Postgres) Days(ctx context.Context) ([]time.Time, error) {
	rows, err := p.Pool.Query(ctx, `SELECT audit.partition_days()`)
	if err != nil {
		return nil, fmt.Errorf("list partitions: %w", err)
	}
	return pgx.CollectRows(rows, pgx.RowTo[time.Time])
}

// Records returns the records of one day.
func (p Postgres) Records(ctx context.Context, day time.Time) ([]Record, error) {
	rows, err := p.Pool.Query(ctx, `SELECT id, call_id, at, starter, session_id, repository, tool, target, outcome, commit, tokens
		FROM audit.actions WHERE at >= $1 AND at < $2 ORDER BY at, id`, day, day.AddDate(0, 0, 1))
	if err != nil {
		return nil, fmt.Errorf("read day: %w", err)
	}
	return pgx.CollectRows(rows, func(row pgx.CollectableRow) (Record, error) {
		var r Record
		err := row.Scan(&r.ID, &r.CallID, &r.At, &r.Starter, &r.SessionID, &r.Repository, &r.Tool, &r.Target, &r.Outcome, &r.Commit, &r.Tokens)
		r.At = r.At.UTC()
		return r, err
	})
}

// Drop removes an archived day if it still holds the archived number of records.
func (p Postgres) Drop(ctx context.Context, day time.Time, count int) error {
	if _, err := p.Pool.Exec(ctx, `SELECT audit.drop_partition($1::date, $2)`, day, count); err != nil {
		return fmt.Errorf("drop day: %w", err)
	}
	return nil
}
