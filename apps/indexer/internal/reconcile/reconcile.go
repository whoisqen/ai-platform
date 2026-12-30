// Package reconcile compares documents and access rights with the index and queues repairs.
package reconcile

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/pipeline"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
)

const (
	// Polling and indexing need this long, so a younger change is not a mismatch yet.
	settle = 15 * time.Minute
	// A target no fingerprint equals, so the pipeline reads the document again.
	repair = "reconcile"
)

// Index lists what is stored.
type Index interface {
	Scan(ctx context.Context) ([]index.Stored, error)
}

// Reconciler only detects; every repair goes through the queue, so it cannot race the workers.
type Reconciler struct {
	Indexer *pipeline.Indexer
	Index   Index
	Now     func() time.Time
}

// Result counts the documents compared and those that differed.
type Result struct{ Documents, Mismatched int }

// Ratio is the share of documents that differed.
func (r Result) Ratio() float64 {
	if r.Documents == 0 {
		return 0
	}
	return float64(r.Mismatched) / float64(r.Documents)
}

type stored struct {
	source, path string
	ids          []string
	groups       [][]string
}

// wider reports a chunk that some group may read without the right to.
func (s *stored) wider(groups []string) bool {
	return slices.ContainsFunc(s.groups, func(have []string) bool {
		return slices.ContainsFunc(have, func(g string) bool { return !slices.Contains(groups, g) })
	})
}

func (s *stored) equals(ids, groups []string) bool {
	if len(s.ids) != len(ids) || slices.ContainsFunc(ids, func(id string) bool { return !slices.Contains(s.ids, id) }) {
		return false
	}
	return !s.wider(groups) && !slices.ContainsFunc(s.groups, func(have []string) bool { return len(have) != len(groups) })
}

// Run compares everything once. A source or document that cannot be read is left as it is and reported as an error.
func (r *Reconciler) Run(ctx context.Context) (Result, error) {
	// The index is read first: a document that appears later cannot look like an orphan.
	points, err := r.Index.Scan(ctx)
	if err != nil {
		return Result{}, fmt.Errorf("read index: %w", err)
	}
	documents := map[string]*stored{}
	for _, p := range points {
		d := documents[p.DocID]
		if d == nil {
			d = &stored{source: p.Source, path: p.Path}
			documents[p.DocID] = d
		}
		d.ids, d.groups = append(d.ids, p.ID), append(d.groups, p.Groups)
	}

	var result Result
	var changes []queue.Change
	var failures []error
	differ := func(source, path, target string) {
		result.Mismatched++
		changes = append(changes, queue.Change{Source: source, Path: path, Target: target, Priority: queue.Urgent})
	}
	configured := map[string]bool{}
	for _, source := range r.Indexer.Sources {
		configured[source.Name] = true
		found, err := source.Connector.List(ctx)
		if err != nil {
			failures = append(failures, fmt.Errorf("source %s: %w", source.Name, err))
			for id, d := range documents {
				if d.source == source.Name {
					delete(documents, id)
				}
			}
			continue
		}
		for _, meta := range found.Documents {
			groups := source.GroupsFor(meta.Path)
			if len(groups) == 0 {
				continue
			}
			docID := source.Name + "/" + meta.Path
			have := documents[docID]
			delete(documents, docID)
			if have == nil {
				have = &stored{}
			}
			content, err := source.Connector.Read(ctx, meta.Path)
			var ids []string
			switch {
			case errors.Is(err, connectors.ErrNotFound), errors.Is(err, connectors.ErrRejected):
			case err != nil:
				failures = append(failures, fmt.Errorf("read %s: %w", docID, err))
				continue
			default:
				ids = pipeline.PointIDs(docID, meta.Path, content.Content)
			}
			result.Documents++
			if !have.equals(ids, groups) && (have.wider(groups) || r.Now().Sub(meta.ModifiedAt) >= settle) {
				differ(source.Name, meta.Path, repair)
			}
		}
		// Documents under an unreadable path are kept, as polling keeps them.
		for id, d := range documents {
			if d.source == source.Name && slices.ContainsFunc(found.Unreadable, func(u string) bool {
				return d.path == u || strings.HasSuffix(u, "/") && strings.HasPrefix(d.path, u)
			}) && len(source.GroupsFor(d.path)) > 0 {
				delete(documents, id)
			}
		}
	}
	// What is left has no document or no configured source.
	for _, d := range documents {
		result.Documents++
		differ(d.source, d.path, "gone")
	}
	if err := r.Indexer.Store.Enqueue(ctx, changes); err != nil {
		failures = append(failures, err)
	}
	return result, errors.Join(failures...)
}
