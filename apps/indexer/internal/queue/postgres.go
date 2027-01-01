package queue

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

const schema = `
SELECT pg_advisory_xact_lock(hashtext('indexer_schema'));
CREATE TABLE IF NOT EXISTS indexer_events (
	id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
	source text NOT NULL,
	path text NOT NULL,
	target text NOT NULL,
	priority smallint NOT NULL,
	generation bigint NOT NULL DEFAULT 1,
	attempts integer NOT NULL DEFAULT 0,
	available_at timestamptz NOT NULL DEFAULT now(),
	locked_until timestamptz,
	last_error text,
	UNIQUE (source, path)
);
ALTER TABLE indexer_events ADD COLUMN IF NOT EXISTS queued_at timestamptz NOT NULL DEFAULT now();
CREATE TABLE IF NOT EXISTS indexer_documents (
	source text NOT NULL,
	path text NOT NULL,
	fingerprint text NOT NULL,
	groups text[] NOT NULL,
	PRIMARY KEY (source, path)
);
CREATE TABLE IF NOT EXISTS indexer_embeddings (
	model text NOT NULL,
	version text NOT NULL,
	hash text NOT NULL,
	vector real[] NOT NULL,
	PRIMARY KEY (model, version, hash)
);`

// Postgres is the production store.
type Postgres struct{ pool *pgxpool.Pool }

// NewPostgres creates missing tables.
func NewPostgres(ctx context.Context, pool *pgxpool.Pool) (*Postgres, error) {
	// Without arguments the statements run in one implicit transaction, which holds the lock.
	if _, err := pool.Exec(ctx, schema); err != nil {
		return nil, fmt.Errorf("create indexer tables: %w", err)
	}
	return &Postgres{pool: pool}, nil
}

// Documents returns the indexed documents of a source.
func (p *Postgres) Documents(ctx context.Context, source string) (map[string]State, error) {
	rows, err := p.pool.Query(ctx, "SELECT path, fingerprint, groups FROM indexer_documents WHERE source = $1", source)
	if err != nil {
		return nil, fmt.Errorf("read documents: %w", err)
	}
	out := map[string]State{}
	var path string
	var state State
	_, err = pgx.ForEachRow(rows, []any{&path, &state.Fingerprint, &state.Groups}, func() error {
		out[path] = state
		state = State{}
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("read documents: %w", err)
	}
	return out, nil
}

// Document returns the record of one document.
func (p *Postgres) Document(ctx context.Context, source, path string) (State, error) {
	var state State
	err := p.pool.QueryRow(ctx, "SELECT fingerprint, groups FROM indexer_documents WHERE source = $1 AND path = $2", source, path).
		Scan(&state.Fingerprint, &state.Groups)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return State{}, fmt.Errorf("read document state: %w", err)
	}
	return state, nil
}

// Sources lists sources that have indexed documents.
func (p *Postgres) Sources(ctx context.Context) ([]string, error) {
	rows, err := p.pool.Query(ctx, "SELECT DISTINCT source FROM indexer_documents ORDER BY source")
	if err != nil {
		return nil, fmt.Errorf("read sources: %w", err)
	}
	out, err := pgx.CollectRows(rows, pgx.RowTo[string])
	if err != nil {
		return nil, fmt.Errorf("read sources: %w", err)
	}
	return out, nil
}

const enqueue = `
INSERT INTO indexer_events AS e (source, path, target, priority) VALUES ($1, $2, $3, $4)
ON CONFLICT (source, path) DO UPDATE SET target = excluded.target, priority = LEAST(e.priority, excluded.priority),
	generation = e.generation + 1, attempts = 0, available_at = now()
WHERE e.target IS DISTINCT FROM excluded.target`

// Enqueue adds all changes in one transaction.
func (p *Postgres) Enqueue(ctx context.Context, changes []Change) error {
	if len(changes) == 0 {
		return nil
	}
	err := pgx.BeginFunc(ctx, p.pool, func(tx pgx.Tx) error {
		batch := &pgx.Batch{}
		for _, c := range changes {
			batch.Queue(enqueue, c.Source, c.Path, c.Target, c.Priority)
		}
		return tx.SendBatch(ctx, batch).Close()
	})
	if err != nil {
		return fmt.Errorf("enqueue events: %w", err)
	}
	return nil
}

// Lag reads the age of the oldest event.
func (p *Postgres) Lag(ctx context.Context) (time.Duration, error) {
	var seconds float64
	err := p.pool.QueryRow(ctx, "SELECT COALESCE(EXTRACT(EPOCH FROM now() - min(queued_at)), 0)::double precision FROM indexer_events").Scan(&seconds)
	if err != nil {
		return 0, fmt.Errorf("read queue age: %w", err)
	}
	return time.Duration(seconds * float64(time.Second)), nil
}

const claim = `
UPDATE indexer_events SET locked_until = now() + make_interval(secs => $1), attempts = attempts + 1
WHERE id = (
	SELECT id FROM indexer_events
	WHERE available_at <= now() AND (locked_until IS NULL OR locked_until <= now()) AND priority <= $2
	ORDER BY priority, available_at, id
	FOR UPDATE SKIP LOCKED LIMIT 1
)
RETURNING id, source, path, generation, attempts, priority`

// Claim leases the next ready event.
func (p *Postgres) Claim(ctx context.Context, lease time.Duration, maxPriority int) (*Event, error) {
	var e Event
	err := p.pool.QueryRow(ctx, claim, lease.Seconds(), maxPriority).Scan(&e.ID, &e.Source, &e.Path, &e.Generation, &e.Attempts, &e.Priority)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("claim event: %w", err)
	}
	return &e, nil
}

const saveState = `INSERT INTO indexer_documents (source, path, fingerprint, groups) VALUES ($1, $2, $3, $4)
	ON CONFLICT (source, path) DO UPDATE SET fingerprint = excluded.fingerprint, groups = excluded.groups`

// SaveState writes one document record.
func (p *Postgres) SaveState(ctx context.Context, source, path string, state State) error {
	if _, err := p.pool.Exec(ctx, saveState, source, path, state.Fingerprint, append([]string{}, state.Groups...)); err != nil {
		return fmt.Errorf("save document: %w", err)
	}
	return nil
}

// Demote releases the event at normal priority.
func (p *Postgres) Demote(ctx context.Context, e Event) error {
	_, err := p.pool.Exec(ctx, `UPDATE indexer_events SET locked_until = NULL,
		priority = CASE WHEN generation = $2 THEN $3 ELSE priority END,
		attempts = CASE WHEN generation = $2 THEN 0 ELSE attempts END WHERE id = $1`, e.ID, e.Generation, Normal)
	if err != nil {
		return fmt.Errorf("demote event: %w", err)
	}
	return nil
}

// Superseded compares the generation.
func (p *Postgres) Superseded(ctx context.Context, e Event) (bool, error) {
	var current bool
	err := p.pool.QueryRow(ctx, "SELECT EXISTS (SELECT 1 FROM indexer_events WHERE id = $1 AND generation = $2)", e.ID, e.Generation).Scan(&current)
	if err != nil {
		return false, fmt.Errorf("check event: %w", err)
	}
	return !current, nil
}

// Done saves the state and removes the event in one transaction.
func (p *Postgres) Done(ctx context.Context, e Event, state *State) error {
	err := pgx.BeginFunc(ctx, p.pool, func(tx pgx.Tx) error {
		var err error
		if state == nil {
			_, err = tx.Exec(ctx, "DELETE FROM indexer_documents WHERE source = $1 AND path = $2", e.Source, e.Path)
		} else {
			_, err = tx.Exec(ctx, saveState, e.Source, e.Path, state.Fingerprint, append([]string{}, state.Groups...))
		}
		if err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, "DELETE FROM indexer_events WHERE id = $1 AND generation = $2", e.ID, e.Generation); err != nil {
			return err
		}
		_, err = tx.Exec(ctx, "UPDATE indexer_events SET locked_until = NULL WHERE id = $1", e.ID)
		return err
	})
	if err != nil {
		return fmt.Errorf("finish event: %w", err)
	}
	return nil
}

// Fail releases the event and delays it unless a newer change arrived.
func (p *Postgres) Fail(ctx context.Context, e Event, retry time.Duration, reason string) error {
	_, err := p.pool.Exec(ctx, `UPDATE indexer_events SET locked_until = NULL, last_error = $3,
		available_at = CASE WHEN generation = $2 THEN now() + make_interval(secs => $4) ELSE available_at END WHERE id = $1`,
		e.ID, e.Generation, reason, retry.Seconds())
	if err != nil {
		return fmt.Errorf("release event: %w", err)
	}
	return nil
}

// Vectors returns the cached vectors that exist.
func (p *Postgres) Vectors(ctx context.Context, model, version string, hashes []string) (map[string][]float32, error) {
	rows, err := p.pool.Query(ctx, "SELECT hash, vector FROM indexer_embeddings WHERE model = $1 AND version = $2 AND hash = ANY($3)",
		model, version, hashes)
	if err != nil {
		return nil, fmt.Errorf("read vectors: %w", err)
	}
	out := map[string][]float32{}
	var hash string
	var vector []float32
	_, err = pgx.ForEachRow(rows, []any{&hash, &vector}, func() error {
		out[hash] = vector
		vector = nil
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("read vectors: %w", err)
	}
	return out, nil
}

// SaveVectors keeps existing entries.
func (p *Postgres) SaveVectors(ctx context.Context, model, version string, vectors map[string][]float32) error {
	batch := &pgx.Batch{}
	for hash, vector := range vectors {
		batch.Queue("INSERT INTO indexer_embeddings VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING", model, version, hash, vector)
	}
	if err := p.pool.SendBatch(ctx, batch).Close(); err != nil {
		return fmt.Errorf("save vectors: %w", err)
	}
	return nil
}
