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
	"unicode/utf8"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/chunk"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/embed"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/lexical"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
)

const (
	gone         = "gone"
	maxRunes     = 2000
	lease        = 15 * time.Minute
	eventTimeout = 14 * time.Minute
	staleMonths  = 12
	listTimeout  = 10 * time.Minute // long enough for a first clone
	checkEvery   = 5 * time.Second
	urgentRetry  = time.Minute // keeps removals inside the five minute target after an outage
)

// Source is a connector with the access rules of its documents.
type Source struct {
	Name      string
	Connector connectors.Connector
	// Groups apply to paths that no PathGroups prefix matches.
	Groups     []string
	PathGroups map[string][]string
	Owner      string
	// Tickets marks a helpdesk, whose last day is summarized.
	Tickets bool
}

// GroupsFor returns the groups of the longest matching prefix; none means the document is not indexed.
// A longer prefix that differs only in case is a typo, so it grants nothing instead of falling back.
func (s Source) GroupsFor(path string) []string {
	groups, longest, exact := s.Groups, -1, true
	for prefix, mapped := range s.PathGroups {
		if len(path) < len(prefix) || !strings.EqualFold(path[:len(prefix)], prefix) {
			continue
		}
		matches := strings.HasPrefix(path, prefix)
		if len(prefix) > longest || len(prefix) == longest && matches {
			groups, longest, exact = mapped, len(prefix), matches
		}
	}
	if !exact {
		return nil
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
	// CheckEvery is how often running work looks for a newer change.
	CheckEvery time.Duration
	Now        func() time.Time
	Log        *slog.Logger
}

var errSuperseded = errors.New("a newer revision arrived")

// revokes reports whether some old group is not among the new ones.
func revokes(old, groups []string) bool {
	return slices.ContainsFunc(old, func(g string) bool { return !slices.Contains(groups, g) })
}

func (ix *Indexer) stale(modified time.Time) bool {
	return modified.Before(ix.Now().AddDate(0, -staleMonths, 0))
}

// fingerprint covers everything that changes what the index must hold for a document.
func (ix *Indexer) fingerprint(source Source, meta connectors.Meta, groups []string) string {
	data, _ := json.Marshal([]any{meta.Version, groups, ix.stale(meta.ModifiedAt), source.Owner, ix.ModelName, ix.ModelVersion, chunk.Version, lexical.Version, ix.Collection})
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
	known, err := ix.Store.Documents(ctx, source.Name)
	if err != nil {
		return err
	}
	// Revocation comes first: it needs only stored state and configuration, not the source.
	revoked := ix.revoke(ctx, source, known)

	timeout := ix.ListTimeout
	if timeout <= 0 {
		timeout = listTimeout
	}
	listing, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	// A failed listing returns here, so it is never read as deletion.
	found, err := source.Connector.List(listing)
	if err != nil {
		return errors.Join(revoked, err)
	}
	for _, name := range found.Skipped {
		ix.Log.Warn("skipped: name is not valid UTF-8", "source", source.Name, "path", strconv.QuoteToASCII(name))
	}
	for _, name := range found.Unreadable {
		ix.Log.Warn("unreadable, its documents are kept", "source", source.Name, "path", strconv.QuoteToASCII(name))
	}
	// Read again: a listing can take minutes, and a document indexed meanwhile must count as indexed.
	if known, err = ix.Store.Documents(ctx, source.Name); err != nil {
		return errors.Join(revoked, err)
	}
	var changes []queue.Change
	present := map[string]bool{}
	for _, meta := range found.Documents {
		groups := source.GroupsFor(meta.Path)
		if len(groups) == 0 {
			continue
		}
		if !utf8.ValidString(meta.Path) {
			ix.Log.Warn("skipped: name is not valid UTF-8", "source", source.Name, "path", strconv.QuoteToASCII(meta.Path))
			continue
		}
		present[meta.Path] = true
		target := ix.fingerprint(source, meta, groups)
		state, indexed := known[meta.Path]
		if indexed && state.Fingerprint == target {
			continue
		}
		// A change to something already indexed may have to remove text, so it goes first.
		priority := queue.Normal
		if indexed {
			priority = queue.Urgent
		}
		changes = append(changes, queue.Change{Source: source.Name, Path: meta.Path, Target: target, Priority: priority})
	}
	for path := range known {
		kept := len(source.GroupsFor(path)) > 0 && slices.ContainsFunc(found.Unreadable, func(u string) bool {
			return path == u || strings.HasSuffix(u, "/") && strings.HasPrefix(path, u)
		})
		if !present[path] && !kept {
			changes = append(changes, queue.Change{Source: source.Name, Path: path, Target: gone, Priority: queue.Urgent})
		}
	}
	if len(found.Unreadable) == 0 {
		ix.warnUnused(source, found.Documents)
	}
	return errors.Join(revoked, ix.Store.Enqueue(ctx, changes))
}

// warnUnused reports path rules that match nothing, which usually means a typo.
func (ix *Indexer) warnUnused(source Source, documents []connectors.Meta) {
	for prefix := range source.PathGroups {
		if !slices.ContainsFunc(documents, func(m connectors.Meta) bool { return strings.HasPrefix(m.Path, prefix) }) {
			ix.Log.Warn("path_groups prefix matches no document", "source", source.Name, "prefix", prefix)
		}
	}
}

// narrow removes from the chunks every group of state that is not among groups, and adds none.
// The fingerprint is cleared, so the document is indexed again even if the rule change is undone.
func (ix *Indexer) narrow(ctx context.Context, source, path string, groups []string) (queue.State, error) {
	// Read here: a snapshot taken earlier could undo a grant that a worker has made since.
	state, err := ix.Store.Document(ctx, source, path)
	if err != nil {
		return state, err
	}
	kept := slices.DeleteFunc(append([]string{}, state.Groups...), func(g string) bool { return !slices.Contains(groups, g) })
	if err := ix.Index.SetGroups(ctx, source+"/"+path, kept); err != nil {
		return state, err
	}
	if !revokes(state.Groups, groups) {
		return state, nil
	}
	state = queue.State{Groups: kept}
	return state, ix.Store.SaveState(ctx, source, path, state)
}

// revoke takes lost groups off indexed chunks and queues documents that no group may read.
func (ix *Indexer) revoke(ctx context.Context, source Source, known map[string]queue.State) error {
	var changes []queue.Change
	var failures []error
	for path, state := range known {
		groups := source.GroupsFor(path)
		switch {
		case len(groups) == 0:
			changes = append(changes, queue.Change{Source: source.Name, Path: path, Target: gone, Priority: queue.Urgent})
		case revokes(state.Groups, groups):
			state, err := ix.narrow(ctx, source.Name, path, groups)
			if err != nil {
				failures = append(failures, err)
				continue
			}
			known[path] = state
		}
	}
	return errors.Join(append(failures, ix.Store.Enqueue(ctx, changes))...)
}

// ProcessNext handles one event; a failed one is delayed and reported in the log, not returned.
func (ix *Indexer) ProcessNext(ctx context.Context, maxPriority int) (bool, error) {
	event, err := ix.Store.Claim(ctx, lease, maxPriority)
	if err != nil || event == nil {
		return false, err
	}
	limited, cancel := context.WithTimeout(ctx, eventTimeout)
	defer cancel()
	work, abort := context.WithCancelCause(limited)
	watched := make(chan struct{})
	go func() {
		defer close(watched)
		ix.watch(work, *event, abort)
	}()
	state, cleaned, err := ix.apply(work, *event)
	superseded := errors.Is(err, errSuperseded) || err != nil && errors.Is(context.Cause(work), errSuperseded)
	abort(nil)
	<-watched
	// The result is recorded even during shutdown, so the lease does not stay until it expires.
	ctx, stop := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
	defer stop()
	switch {
	case superseded:
		return true, ix.Store.Fail(ctx, *event, 0, errSuperseded.Error())
	case err != nil:
		retry := min(10*time.Second<<min(event.Attempts, 10), 10*time.Minute)
		if event.Priority == queue.Urgent {
			retry = min(retry, urgentRetry)
		}
		ix.Log.Error("indexing failed", "source", event.Source, "path", event.Path, "attempt", event.Attempts, "error", err)
		return true, ix.Store.Fail(ctx, *event, retry, err.Error())
	case cleaned:
		return true, ix.Store.Demote(ctx, *event)
	}
	return true, ix.Store.Done(ctx, *event, state)
}

// watch cancels the work when a newer change of the same document is queued.
func (ix *Indexer) watch(ctx context.Context, event queue.Event, abort context.CancelCauseFunc) {
	every := ix.CheckEvery
	if every <= 0 {
		every = checkEvery
	}
	ticker := time.NewTicker(every)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if newer, err := ix.Store.Superseded(ctx, event); err == nil && newer {
				abort(errSuperseded)
				return
			}
		}
	}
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
// An urgent event only removes and regroups chunks, without the model, and reports cleaned.
func (ix *Indexer) apply(ctx context.Context, event queue.Event) (_ *queue.State, cleaned bool, _ error) {
	docID := event.Source + "/" + event.Path
	remove := func() (*queue.State, bool, error) { return nil, false, ix.Index.DeleteExcept(ctx, docID, nil) }
	source, ok := ix.source(event.Source)
	if !ok {
		return remove()
	}
	groups := source.GroupsFor(event.Path)
	if len(groups) == 0 {
		return remove()
	}
	// Access only narrows before the source is read: the old text must not reach a new group.
	if _, err := ix.narrow(ctx, event.Source, event.Path, groups); err != nil {
		return nil, false, err
	}
	document, err := source.Connector.Read(ctx, event.Path)
	rejected := errors.Is(err, connectors.ErrRejected)
	switch {
	case errors.Is(err, connectors.ErrNotFound):
		return remove()
	case err != nil && !rejected:
		return nil, false, fmt.Errorf("read document: %w", err)
	}
	state := &queue.State{Fingerprint: ix.fingerprint(source, document.Meta, groups), Groups: groups}
	if rejected {
		ix.Log.Warn("document rejected: too large or not text", "source", event.Source, "path", event.Path)
		return state, false, ix.Index.DeleteExcept(ctx, docID, nil)
	}

	ids, chunks := Split(docID, event.Path, document.Content)
	var (
		points []index.Point
		texts  []string
	)
	for i, c := range chunks {
		texts = append(texts, c.Input())
		points = append(points, index.Point{ID: ids[i], Payload: index.Payload{
			DocID: docID, Source: event.Source, Path: event.Path, Heading: c.Heading, Text: c.Body,
			Groups: groups, Owner: source.Owner, ModifiedAt: document.ModifiedAt, Stale: ix.stale(document.ModifiedAt),
			Model: ix.ModelName, ModelVersion: ix.ModelVersion,
		}})
	}
	// Removed text takes effect before the model is needed.
	if err := ix.Index.DeleteExcept(ctx, docID, ids); err != nil {
		return nil, false, err
	}
	// Only current chunks remain. The record comes first, so they can always be deleted or revoked.
	if err := ix.Store.SaveState(ctx, event.Source, event.Path, queue.State{Groups: groups}); err != nil {
		return nil, false, err
	}
	if err := ix.Index.SetGroups(ctx, docID, groups); err != nil {
		return nil, false, err
	}
	switch {
	case len(points) == 0:
		return state, false, nil
	case event.Priority == queue.Urgent:
		return nil, true, nil
	}
	cached := embed.Cached{Model: ix.Model, Cache: ix.Store, Name: ix.ModelName, Version: ix.ModelVersion}
	vectors, err := cached.Embed(ctx, texts)
	if err != nil {
		return nil, false, err
	}
	for i := range points {
		points[i].Vector = vectors[i]
	}
	// Embedding can take minutes: the document may be gone or different by now.
	current, err := source.Connector.Read(ctx, event.Path)
	switch {
	case errors.Is(err, connectors.ErrNotFound):
		return remove()
	case err != nil && !errors.Is(err, connectors.ErrRejected):
		return nil, false, fmt.Errorf("read document again: %w", err)
	case current.Version != document.Version:
		return nil, false, errSuperseded
	}
	if newer, err := ix.Store.Superseded(ctx, event); err != nil || newer {
		return nil, false, errors.Join(err, errSuperseded)
	}
	if err := ix.Index.Upsert(ctx, points); err != nil {
		return nil, false, err
	}
	return state, false, nil
}

// Split returns the chunks of a document and their point IDs.
func Split(docID, path string, content []byte) (ids []string, chunks []chunk.Chunk) {
	markdown, _ := connectors.Supported(path)
	chunks = chunk.Split(string(content), markdown, maxRunes)
	seen := map[string]int{}
	for _, c := range chunks {
		hash := embed.Hash(c.Input())
		ids = append(ids, pointID(docID, hash, seen[hash]))
		seen[hash]++
	}
	return ids, chunks
}

// PointIDs are the chunk IDs the index must hold for a document.
func PointIDs(docID, path string, content []byte) []string {
	ids, _ := Split(docID, path, content)
	return ids
}

// pointID is a stable UUID for the n-th occurrence of a text in one document.
func pointID(docID, hash string, n int) string {
	sum := embed.Hash(docID + "\x00" + hash + "\x00" + strconv.Itoa(n))
	return sum[:8] + "-" + sum[8:12] + "-8" + sum[13:16] + "-8" + sum[17:20] + "-" + sum[20:32]
}
