// Package pipeline turns source changes into index changes.
package pipeline

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/chunk"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/embed"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
)

const (
	gone         = "gone"
	maxRunes     = 2000
	lease        = 15 * time.Minute
	eventTimeout = 14 * time.Minute
	staleMonths  = 12
	listTimeout  = 10 * time.Minute // long enough for a first clone
)

// Source is a connector with the access rules of its documents.
type Source struct {
	Name      string
	Connector connectors.Connector
	// Groups apply to paths that no PathGroups prefix matches.
	Groups     []string
	PathGroups map[string][]string
	Owner      string
}

// groupsFor returns the groups of the longest matching prefix; none means the document is not indexed.
func (s Source) groupsFor(path string) []string {
	groups, best := s.Groups, -1
	for prefix, mapped := range s.PathGroups {
		if strings.HasPrefix(path, prefix) && len(prefix) > best {
			groups, best = mapped, len(prefix)
		}
	}
	groups = slices.Clone(groups)
	slices.Sort(groups)
	return slices.Compact(groups)
}

// Indexer connects sources, the queue, the model and the index.
type Indexer struct {
	Sources                 []Source
	Store                   queue.Store
	Index                   index.Index
	Model                   embed.Model
	ModelName, ModelVersion string
	// Collection names the index the state describes.
	Collection  string
	ListTimeout time.Duration
	Now         func() time.Time
	Log         *slog.Logger
}

func (ix *Indexer) stale(modified time.Time) bool {
	return modified.Before(ix.Now().AddDate(0, -staleMonths, 0))
}

// fingerprint covers everything that changes what the index must hold for a document.
func (ix *Indexer) fingerprint(source Source, meta connectors.Meta, groups []string) string {
	data, _ := json.Marshal([]any{meta.Version, groups, ix.stale(meta.ModifiedAt), source.Owner, ix.ModelName, ix.ModelVersion, chunk.Version, ix.Collection})
	return embed.Hash(string(data))
}

// Poll compares every source with the indexed state and queues the differences.
func (ix *Indexer) Poll(ctx context.Context) error {
	var failures []error
	for _, source := range ix.Sources {
		failures = append(failures, ix.PollSource(ctx, source))
	}
	return errors.Join(append(failures, ix.PurgeRemoved(ctx))...)
}

// PurgeRemoved queues the deletion of documents whose source is no longer configured.
func (ix *Indexer) PurgeRemoved(ctx context.Context) error {
	names, err := ix.Store.Sources(ctx)
	if err != nil {
		return err
	}
	for _, name := range names {
		if _, ok := ix.source(name); ok {
			continue
		}
		known, err := ix.Store.Documents(ctx, name)
		if err != nil {
			return err
		}
		var changes []queue.Change
		for path := range known {
			changes = append(changes, queue.Change{Source: name, Path: path, Target: gone, Priority: queue.Urgent})
		}
		if err := ix.Store.Enqueue(ctx, changes); err != nil {
			return err
		}
	}
	return nil
}

// PollSource queues the differences of one source.
func (ix *Indexer) PollSource(ctx context.Context, source Source) error {
	if err := ix.pollSource(ctx, source); err != nil {
		return fmt.Errorf("source %s: %w", source.Name, err)
	}
	return nil
}

func (ix *Indexer) pollSource(ctx context.Context, source Source) error {
	// A failed listing returns here, so it is never read as deletion.
	timeout := ix.ListTimeout
	if timeout <= 0 {
		timeout = listTimeout
	}
	listing, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	metas, err := source.Connector.List(listing)
	if err != nil {
		return err
	}
	known, err := ix.Store.Documents(ctx, source.Name)
	if err != nil {
		return err
	}
	var changes []queue.Change
	present := map[string]bool{}
	for _, meta := range metas {
		groups := source.groupsFor(meta.Path)
		if len(groups) == 0 {
			continue
		}
		present[meta.Path] = true
		target := ix.fingerprint(source, meta, groups)
		state, indexed := known[meta.Path]
		if indexed && state.Fingerprint == target {
			continue
		}
		priority := queue.Normal
		for _, group := range state.Groups {
			if !slices.Contains(groups, group) {
				priority = queue.Urgent
			}
		}
		changes = append(changes, queue.Change{Source: source.Name, Path: meta.Path, Target: target, Priority: priority})
	}
	for path := range known {
		if !present[path] {
			changes = append(changes, queue.Change{Source: source.Name, Path: path, Target: gone, Priority: queue.Urgent})
		}
	}
	return ix.Store.Enqueue(ctx, changes)
}

// ProcessNext handles one event; a failed one is delayed and reported in the log, not returned.
func (ix *Indexer) ProcessNext(ctx context.Context, maxPriority int) (bool, error) {
	event, err := ix.Store.Claim(ctx, lease, maxPriority)
	if err != nil || event == nil {
		return false, err
	}
	work, cancel := context.WithTimeout(ctx, eventTimeout)
	defer cancel()
	state, err := ix.apply(work, *event)
	// The result is recorded even during shutdown, so the lease does not stay until it expires.
	ctx, stop := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
	defer stop()
	if err != nil {
		retry := min(10*time.Second<<min(event.Attempts, 10), 10*time.Minute)
		ix.Log.Error("indexing failed", "source", event.Source, "path", event.Path, "attempt", event.Attempts, "error", err)
		return true, ix.Store.Fail(ctx, *event, retry, err.Error())
	}
	return true, ix.Store.Done(ctx, *event, state)
}

func (ix *Indexer) source(name string) (Source, bool) {
	for _, s := range ix.Sources {
		if s.Name == name {
			return s, true
		}
	}
	return Source{}, false
}

// apply makes the index match the current document and returns the state to remember.
func (ix *Indexer) apply(ctx context.Context, event queue.Event) (*queue.State, error) {
	docID := event.Source + "/" + event.Path
	remove := func() (*queue.State, error) { return nil, ix.Index.DeleteExcept(ctx, docID, nil) }
	source, ok := ix.source(event.Source)
	if !ok {
		return remove()
	}
	groups := source.groupsFor(event.Path)
	if len(groups) == 0 {
		return remove()
	}
	document, err := source.Connector.Read(ctx, event.Path)
	rejected := errors.Is(err, connectors.ErrRejected)
	switch {
	case errors.Is(err, connectors.ErrNotFound):
		return remove()
	case err != nil && !rejected:
		return nil, fmt.Errorf("read document: %w", err)
	}
	state := &queue.State{Fingerprint: ix.fingerprint(source, document.Meta, groups), Groups: groups}
	if rejected {
		ix.Log.Warn("document rejected: too large or not text", "source", event.Source, "path", event.Path)
		return state, ix.Index.DeleteExcept(ctx, docID, nil)
	}

	markdown, _ := connectors.Supported(event.Path)
	var (
		points []index.Point
		ids    []string
		texts  []string
	)
	seen := map[string]int{}
	for _, c := range chunk.Split(string(document.Content), markdown, maxRunes) {
		input := c.Input()
		hash := embed.Hash(input)
		id := pointID(docID, hash, seen[hash])
		seen[hash]++
		ids, texts = append(ids, id), append(texts, input)
		points = append(points, index.Point{ID: id, Payload: index.Payload{
			DocID: docID, Source: event.Source, Path: event.Path, Heading: c.Heading, Text: c.Body,
			Groups: groups, Owner: source.Owner, ModifiedAt: document.ModifiedAt, Stale: ix.stale(document.ModifiedAt),
			Model: ix.ModelName, ModelVersion: ix.ModelVersion,
		}})
	}
	// Removed text and revoked groups take effect before the model is needed.
	if err := ix.Index.DeleteExcept(ctx, docID, ids); err != nil {
		return nil, err
	}
	if err := ix.Index.SetGroups(ctx, docID, groups); err != nil {
		return nil, err
	}
	cached := embed.Cached{Model: ix.Model, Cache: ix.Store, Name: ix.ModelName, Version: ix.ModelVersion}
	vectors, err := cached.Embed(ctx, texts)
	if err != nil {
		return nil, err
	}
	for i := range points {
		points[i].Vector = vectors[i]
	}
	if err := ix.Index.Upsert(ctx, points); err != nil {
		return nil, err
	}
	return state, nil
}

// pointID is a stable UUID for the n-th occurrence of a text in one document.
func pointID(docID, hash string, n int) string {
	sum := embed.Hash(docID + "\x00" + hash + "\x00" + strconv.Itoa(n))
	return sum[:8] + "-" + sum[8:12] + "-8" + sum[13:16] + "-8" + sum[17:20] + "-" + sum[20:32]
}
