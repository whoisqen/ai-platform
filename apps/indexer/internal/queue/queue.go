// Package queue keeps document events, indexed state and cached vectors.
package queue

import (
	"context"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/embed"
)

// Lower priority values are processed first.
const (
	Urgent = iota // deletions and revoked access
	Normal
)

// State is what the index holds for one document; access groups live here and on its chunks.
type State struct {
	Fingerprint string
	Groups      []string
}

// Change asks to bring one document to the target fingerprint.
type Change struct {
	Source, Path, Target string
	Priority             int
}

// Event is a claimed change.
type Event struct {
	ID           int64
	Source, Path string
	Generation   int64
	Attempts     int
	Priority     int
}

// Store holds one pending event per document; a newer change bumps its generation.
type Store interface {
	embed.Cache
	Documents(ctx context.Context, source string) (map[string]State, error)
	// Document returns the zero State for a document that is not indexed.
	Document(ctx context.Context, source, path string) (State, error)
	Sources(ctx context.Context) ([]string, error)
	Enqueue(ctx context.Context, changes []Change) error
	// Lag is how long the oldest pending change has waited; zero for an empty queue.
	Lag(ctx context.Context) (time.Duration, error)
	// Claim returns nil when nothing with priority up to maxPriority is ready.
	Claim(ctx context.Context, lease time.Duration, maxPriority int) (*Event, error)
	// Done saves the state (nil removes it) and drops the event unless a newer change arrived.
	Done(ctx context.Context, event Event, state *State) error
	Fail(ctx context.Context, event Event, retry time.Duration, reason string) error
	// Demote releases a cleaned up event to wait for the model; a newer change keeps its priority.
	Demote(ctx context.Context, event Event) error
	// Superseded reports that a newer change arrived after the event was claimed.
	Superseded(ctx context.Context, event Event) (bool, error)
	// SaveState records a document outside the completion of an event.
	SaveState(ctx context.Context, source, path string, state State) error
}
