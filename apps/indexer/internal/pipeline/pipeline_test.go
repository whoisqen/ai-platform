package pipeline

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"maps"
	"slices"
	"strconv"
	"sync"
	"testing"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue/queuetest"
)

var now = time.Date(2026, 12, 29, 12, 0, 0, 0, time.UTC)

type fakeSource struct {
	mu       sync.Mutex
	readErr  error
	docs     map[string]string
	modified map[string]time.Time
	revision map[string]int
	listErr  error
}

func newSource() *fakeSource {
	return &fakeSource{docs: map[string]string{}, modified: map[string]time.Time{}, revision: map[string]int{}}
}

func (f *fakeSource) put(path, text string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.docs[path], f.modified[path] = text, now
	f.revision[path]++
}

func (f *fakeSource) remove(path string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	delete(f.docs, path)
}

func (f *fakeSource) meta(path string) connectors.Meta {
	return connectors.Meta{Path: path, Version: strconv.Itoa(f.revision[path]), ModifiedAt: f.modified[path]}
}

func (f *fakeSource) List(context.Context) (connectors.Listing, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.listErr != nil {
		return connectors.Listing{}, f.listErr
	}
	var out connectors.Listing
	for path := range f.docs {
		out.Documents = append(out.Documents, f.meta(path))
	}
	return out, nil
}

func (f *fakeSource) Read(_ context.Context, path string) (connectors.Document, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.readErr != nil {
		return connectors.Document{}, f.readErr
	}
	text, ok := f.docs[path]
	switch {
	case !ok:
		return connectors.Document{}, connectors.ErrNotFound
	case text == "REJECT":
		return connectors.Document{Meta: f.meta(path)}, connectors.ErrRejected
	}
	return connectors.Document{Meta: f.meta(path), Content: []byte(text)}, nil
}

type fakeModel struct {
	mu    sync.Mutex
	calls []string
	err   error
	// hook runs before the model answers and may block.
	hook func(ctx context.Context, texts []string) error
}

func (f *fakeModel) Embed(ctx context.Context, texts []string) ([][]float32, error) {
	if f.hook != nil {
		if err := f.hook(ctx, texts); err != nil {
			return nil, err
		}
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.err != nil {
		return nil, f.err
	}
	f.calls = append(f.calls, texts...)
	out := make([][]float32, len(texts))
	for i := range texts {
		out[i] = []float32{1}
	}
	return out, nil
}

type fakeIndex struct {
	mu     sync.Mutex
	points map[string]index.Point
	// failUpsert stores the points and still reports an error.
	failUpsert error
}

func (f *fakeIndex) Upsert(_ context.Context, points []index.Point) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	for _, p := range points {
		f.points[p.ID] = p
	}
	return f.failUpsert
}

func (f *fakeIndex) DeleteExcept(_ context.Context, docID string, keep []string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	maps.DeleteFunc(f.points, func(id string, p index.Point) bool { return p.Payload.DocID == docID && !slices.Contains(keep, id) })
	return nil
}

func (f *fakeIndex) SetGroups(_ context.Context, docID string, groups []string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	for id, p := range f.points {
		if p.Payload.DocID == docID {
			p.Payload.Groups = groups
			f.points[id] = p
		}
	}
	return nil
}

func (f *fakeIndex) texts() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := []string{}
	for _, p := range f.points {
		out = append(out, p.Payload.Text)
	}
	slices.Sort(out)
	return out
}

type fixture struct {
	t      *testing.T
	source *fakeSource
	model  *fakeModel
	index  *fakeIndex
	store  *queuetest.Memory
	ix     *Indexer
	clock  time.Time
}

func setup(t *testing.T) *fixture {
	f := &fixture{t: t, source: newSource(), model: &fakeModel{}, index: &fakeIndex{points: map[string]index.Point{}}, store: queuetest.NewMemory(), clock: now}
	f.ix = &Indexer{
		Sources: []Source{{Name: "kb", Connector: f.source, PathGroups: map[string][]string{"support/": {"support"}, "sales/": {"sales"}}}},
		Store:   f.store, Index: f.index, Model: f.model, ModelName: "m", ModelVersion: "1",
		Now: func() time.Time { return f.clock }, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
	return f
}

// sync polls once and processes everything that is ready.
func (f *fixture) sync() {
	f.t.Helper()
	ctx := context.Background()
	if err := f.ix.Poll(ctx); err != nil {
		f.t.Fatal(err)
	}
	f.drain()
}

func (f *fixture) drain() {
	f.t.Helper()
	for range 100 {
		worked, err := f.ix.ProcessNext(context.Background(), queue.Normal)
		if err != nil {
			f.t.Fatal(err)
		}
		if !worked {
			return
		}
	}
	f.t.Fatal("queue does not drain")
}

func (f *fixture) want(texts ...string) {
	f.t.Helper()
	slices.Sort(texts)
	if got := f.index.texts(); !slices.Equal(got, texts) {
		f.t.Fatalf("index holds %q, want %q", got, texts)
	}
}

const doc = "# Guide\n\nAlpha.\n\nBravo.\n\nCharlie.\n"

func TestIndexStoresGroupsOnChunks(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", doc)
	f.source.put("other/b.md", "nobody may read this")
	f.sync()
	f.want("Alpha.", "Bravo.", "Charlie.")
	for _, p := range f.index.points {
		got := p.Payload
		if !slices.Equal(got.Groups, []string{"support"}) || got.Path != "support/a.md" || got.Source != "kb" || got.Heading != "Guide" ||
			got.Stale || got.Model != "m" || got.ModelVersion != "1" || !got.ModifiedAt.Equal(now) {
			t.Fatalf("payload %+v", got)
		}
	}
	f.model.calls = nil
	f.sync()
	if len(f.model.calls) != 0 || f.store.Pending() != 0 {
		t.Fatalf("unchanged document processed again: %q", f.model.calls)
	}
}

func TestChangedParagraphIsTheOnlyModelCallAndOldChunkIsRemoved(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", doc)
	f.sync()
	f.model.calls = nil
	f.source.put("support/a.md", "# Guide\n\nAlpha.\n\nBravo two.\n\nCharlie.\n")
	f.sync()
	if !slices.Equal(f.model.calls, []string{"Guide\n\nBravo two."}) {
		t.Fatalf("model calls %q", f.model.calls)
	}
	f.want("Alpha.", "Bravo two.", "Charlie.")
	f.source.put("support/a.md", "# Guide\n\nCharlie.\n")
	f.sync()
	f.want("Charlie.")
}

func TestDeletedDocumentLeavesNoChunks(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", doc)
	f.source.put("support/b.md", "Delta.")
	f.sync()
	delete(f.source.docs, "support/a.md")
	f.model.err = errors.New("model is down")
	f.sync()
	f.want("Delta.")
	f.source.put("support/b.md", " \n")
	f.sync()
	f.want()
}

func TestRejectedDocumentLosesOldChunks(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", doc)
	f.sync()
	f.source.put("support/a.md", "REJECT")
	f.sync()
	f.want()
	if err := f.ix.Poll(context.Background()); err != nil || f.store.Pending() != 0 {
		t.Fatalf("rejected document queued forever: %v", err)
	}
}

func TestModelDownStillRemovesOldTextAndAppliesGroups(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", doc)
	f.sync()
	f.model.err = errors.New("model is down")
	f.ix.Sources[0].PathGroups = map[string][]string{"support/": {"hr"}}
	f.source.put("support/a.md", "# Guide\n\nAlpha.\n\nNew.\n")
	f.sync()
	f.want("Alpha.")
	for _, p := range f.index.points {
		if !slices.Equal(p.Payload.Groups, []string{"hr"}) {
			t.Fatalf("revoked group kept: %v", p.Payload.Groups)
		}
	}
	if f.store.Pending() != 1 {
		t.Fatal("failed event lost")
	}
	f.model.err = nil
	f.store.MakeDue()
	f.drain()
	f.want("Alpha.", "New.")
	if f.store.Pending() != 0 {
		t.Fatal("event not finished")
	}
}

func TestGroupChangeAndRevocationNeedNoModel(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", doc)
	f.sync()
	f.model.err = errors.New("model is down")
	f.ix.Sources[0].PathGroups = map[string][]string{"support/": {"sales"}}
	f.sync()
	for _, p := range f.index.points {
		if !slices.Equal(p.Payload.Groups, []string{"sales"}) {
			t.Fatalf("groups %v", p.Payload.Groups)
		}
	}
	f.ix.Sources[0].PathGroups = nil
	f.sync()
	f.want()
}

func TestRemovedSourceIsPurged(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", doc)
	f.sync()
	f.ix.Sources = nil
	f.sync()
	f.want()
}

func TestFailedListingDeletesNothing(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", doc)
	f.sync()
	f.source.listErr = errors.New("mount is gone")
	if err := f.ix.Poll(context.Background()); err == nil {
		t.Fatal("listing error swallowed")
	}
	f.drain()
	f.want("Alpha.", "Bravo.", "Charlie.")
}

func TestStaleAfterTwelveMonthsWithoutNewEmbeddings(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Alpha.")
	f.sync()
	stale := func() bool {
		for _, p := range f.index.points {
			return p.Payload.Stale
		}
		t.Fatal("no points")
		return false
	}
	f.clock = now.AddDate(1, 0, 0)
	f.sync()
	if stale() {
		t.Fatal("stale at exactly 12 months")
	}
	f.model.calls, f.model.err = nil, errors.New("must not be called")
	f.clock = now.AddDate(1, 0, 1)
	f.sync()
	if !stale() {
		t.Fatal("not marked stale")
	}
}

func TestSamePointTextInTwoPlacesStaysSeparate(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Same.\n\nSame.")
	f.source.put("sales/b.md", "Same.")
	f.sync()
	f.want("Same.", "Same.", "Same.")
	if len(f.model.calls) != 1 {
		t.Fatalf("model calls %q", f.model.calls)
	}
}

func TestNewModelVersionIndexesAgain(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Alpha.")
	f.sync()
	f.model.calls = nil
	f.ix.ModelVersion = "2"
	f.sync()
	if len(f.model.calls) != 1 {
		t.Fatalf("model calls %q", f.model.calls)
	}
}

func TestNewCollectionIndexesAgain(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Alpha.")
	f.sync()
	f.index.points = map[string]index.Point{}
	f.ix.Collection = "other"
	f.sync()
	f.want("Alpha.")
}

type hungSource struct{ *fakeSource }

func (h hungSource) List(ctx context.Context) (connectors.Listing, error) {
	<-ctx.Done()
	return connectors.Listing{}, ctx.Err()
}

func TestHungSourceDoesNotStopTheOthers(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Alpha.")
	f.ix.ListTimeout = 20 * time.Millisecond
	f.ix.Sources = append([]Source{{Name: "hung", Connector: hungSource{newSource()}, Groups: []string{"hr"}}}, f.ix.Sources...)
	if err := f.ix.Poll(context.Background()); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("poll: %v", err)
	}
	f.drain()
	f.want("Alpha.")
}
