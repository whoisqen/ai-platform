// Package index stores chunk vectors with their access groups.
package index

import (
	"context"
	"encoding/json"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/lexical"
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
	// Uploader and ExpiresAt are set only on chunks of the temporary upload index.
	Uploader  string `json:"uploader,omitempty"`
	ExpiresAt int64  `json:"expires_at,omitempty"`
	// DerivedFrom names the source documents of a summary.
	DerivedFrom []Ref `json:"derived_from,omitempty"`
}

// Ref is one revision of a source document.
type Ref struct {
	Source      string `json:"source"`
	Path        string `json:"path"`
	Fingerprint string `json:"fingerprint"`
}

// Point is one indexed chunk.
type Point struct {
	ID      string
	Vector  []float32
	Payload Payload
}

// MarshalJSON writes both named vectors: the embedding and the keyword terms of the heading and text.
func (p Point) MarshalJSON() ([]byte, error) {
	return json.Marshal(map[string]any{
		"id":      p.ID,
		"vector":  map[string]any{denseVector: p.Vector, sparseVector: lexical.Vector(p.Payload.Heading + " " + p.Payload.Text)},
		"payload": p.Payload,
	})
}

// Vector names that search queries.
const (
	denseVector  = "dense"
	sparseVector = "text"
)

// Stored is what the index holds about one chunk.
type Stored struct {
	ID     string
	DocID  string
	Source string
	Path   string
	Groups []string
	// DerivedFrom is set only on summaries.
	DerivedFrom []Ref
}

// Index is the vector store. Every call is durable when it returns.
type Index interface {
	Upsert(ctx context.Context, points []Point) error
	// DeleteExcept removes the document's chunks other than keep; an empty keep removes all.
	DeleteExcept(ctx context.Context, docID string, keep []string) error
	SetGroups(ctx context.Context, docID string, groups []string) error
}
