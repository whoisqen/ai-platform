// Package index stores chunk vectors with their access groups.
package index

import (
	"context"
	"time"
)

// Payload is what search reads about a chunk.
type Payload struct {
	DocID        string    `json:"doc_id"`
	Source       string    `json:"source"`
	Path         string    `json:"path"`
	Heading      string    `json:"heading"`
	Text         string    `json:"text"`
	Groups       []string  `json:"groups"`
	Owner        string    `json:"owner,omitempty"`
	ModifiedAt   time.Time `json:"modified_at"`
	Stale        bool      `json:"stale"`
	Model        string    `json:"model"`
	ModelVersion string    `json:"model_version"`
}

// Point is one indexed chunk.
type Point struct {
	ID      string    `json:"id"`
	Vector  []float32 `json:"vector"`
	Payload Payload   `json:"payload"`
}

// Index is the vector store. Every call is durable when it returns.
type Index interface {
	Upsert(ctx context.Context, points []Point) error
	// DeleteExcept removes the document's chunks other than keep; an empty keep removes all.
	DeleteExcept(ctx context.Context, docID string, keep []string) error
	SetGroups(ctx context.Context, docID string, groups []string) error
}
