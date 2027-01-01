// Package uploads keeps oversized chat documents in a temporary index that only their owner can search.
package uploads

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/embed"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/pipeline"
)

const (
	// DefaultTTL is how long an upload stays searchable.
	DefaultTTL = 24 * time.Hour
	// DefaultMaxBytes is the per file chat limit from contracts/file-limits.md.
	DefaultMaxBytes = 100 << 20
	source          = "upload"
)

var (
	ErrOwner       = errors.New("an upload needs an owner")
	ErrUnsupported = errors.New("only non-empty Markdown and plain text files are indexed")
	ErrTooLarge    = errors.New("the file is over the upload limit")
)

// Index is the temporary collection; it must not be the collection of company documents.
type Index interface {
	Upsert(ctx context.Context, points []index.Point) error
	DeleteExcept(ctx context.Context, docID string, keep []string) error
	DeleteExpired(ctx context.Context, now time.Time) error
}

// Store adds and removes uploads; the owner is the subject of a verified token.
type Store struct {
	Index                   Index
	Model                   embed.Model
	ModelName, ModelVersion string
	TTL                     time.Duration
	MaxBytes                int
	Now                     func() time.Time
}

// memory keeps vectors for one call only, so nothing derived from a private file is cached.
type memory map[string][]float32

func (m memory) Vectors(context.Context, string, string, []string) (map[string][]float32, error) {
	return map[string][]float32{}, nil
}

func (m memory) SaveVectors(context.Context, string, string, map[string][]float32) error { return nil }

// documentID separates equal file names of different owners without storing the owner in it.
func documentID(owner, name string) string {
	return "uploads/" + embed.Hash(owner) + "/" + name
}

func valid(name string) bool {
	_, supported := connectors.Supported(name)
	return supported && len(name) <= 255 && utf8.ValidString(name) && !strings.HasPrefix(name, ".") && !strings.ContainsAny(name, "/\\")
}

// Add indexes a file for its owner and replaces an earlier upload with the same name.
func (s *Store) Add(ctx context.Context, owner, name string, content []byte) error {
	limit := s.MaxBytes
	if limit <= 0 {
		limit = DefaultMaxBytes
	}
	switch {
	case owner == "":
		return ErrOwner
	case !valid(name):
		return ErrUnsupported
	case len(content) > limit:
		return ErrTooLarge
	case !utf8.Valid(content) || bytes.IndexByte(content, 0) >= 0:
		return ErrUnsupported
	}
	docID := documentID(owner, name)
	ids, chunks := pipeline.Split(docID, name, content)
	if len(chunks) == 0 {
		return ErrUnsupported
	}
	texts := make([]string, len(chunks))
	for i, c := range chunks {
		texts[i] = c.Input()
	}
	cached := embed.Cached{Model: s.Model, Cache: memory{}, Name: s.ModelName, Version: s.ModelVersion}
	vectors, err := cached.Embed(ctx, texts)
	if err != nil {
		return err
	}
	ttl := s.TTL
	if ttl <= 0 {
		ttl = DefaultTTL
	}
	now := s.Now()
	points := make([]index.Point, len(chunks))
	for i, c := range chunks {
		points[i] = index.Point{ID: ids[i], Vector: vectors[i], Payload: index.Payload{
			DocID: docID, Source: source, Path: name, Heading: c.Heading, Text: c.Body,
			// Empty groups keep the chunk hidden from every query by group.
			Groups: []string{}, ModifiedAt: now, Uploader: owner, ExpiresAt: now.Add(ttl).Unix(),
			Model: s.ModelName, ModelVersion: s.ModelVersion,
		}}
	}
	if err := s.Index.Upsert(ctx, points); err != nil {
		return fmt.Errorf("index upload: %w", err)
	}
	return s.Index.DeleteExcept(ctx, docID, ids)
}

// Remove deletes one upload of the owner.
func (s *Store) Remove(ctx context.Context, owner, name string) error {
	if owner == "" {
		return ErrOwner
	}
	return s.Index.DeleteExcept(ctx, documentID(owner, name), nil)
}

// Purge deletes uploads past their expiry.
func (s *Store) Purge(ctx context.Context) error {
	return s.Index.DeleteExpired(ctx, s.Now())
}
