package pipeline

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
)

func (f *fixture) groups() []string {
	f.index.mu.Lock()
	defer f.index.mu.Unlock()
	var out []string
	for _, p := range f.index.points {
		out = append(out, p.Payload.Groups...)
	}
	slices.Sort(out)
	return slices.Compact(out)
}

func TestRevocationWhenListingFails(t *testing.T) {
	for name, rules := range map[string]map[string][]string{"some groups": {"support/": {"hr"}}, "all groups": nil} {
		f := setup(t)
		f.ix.Sources[0].PathGroups = map[string][]string{"support/": {"hr", "support"}}
		f.source.put("support/a.md", "Alpha.")
		f.sync()
		f.source.listErr = errors.New("source is down")
		f.source.readErr = f.source.listErr
		f.ix.Sources[0].PathGroups = rules
		_ = f.ix.Poll(context.Background())
		f.drain()
		want := rules["support/"]
		if got := f.groups(); !slices.Equal(got, want) {
			t.Fatalf("%s: groups %v, want %v", name, got, want)
		}
		if rules != nil {
			f.want("Alpha.")
		}
	}
}

func TestRevocationWhenReadFails(t *testing.T) {
	for name, c := range map[string]struct{ during, after []string }{
		"replaced": {nil, []string{"hr"}},
		"added":    {[]string{"support"}, []string{"hr", "support"}},
		"narrowed": {[]string{"support"}, []string{"support"}},
	} {
		f := setup(t)
		f.ix.Sources[0].PathGroups = map[string][]string{"support/": {"support"}}
		if name == "narrowed" {
			f.ix.Sources[0].PathGroups["support/"] = []string{"sales", "support"}
		}
		f.source.put("support/a.md", "Alpha.")
		f.sync()
		f.source.put("support/a.md", "Bravo.")
		f.source.readErr = errors.New("read fails")
		f.ix.Sources[0].PathGroups = map[string][]string{"support/": c.after}
		f.sync()
		// The outdated text must not reach a newly granted group.
		if got := f.groups(); !slices.Equal(got, c.during) {
			t.Fatalf("%s: groups while unreadable %v, want %v", name, got, c.during)
		}
		f.source.readErr = nil
		f.source.put("support/a.md", "Charlie.")
		f.sync()
		f.want("Charlie.")
		if got := f.groups(); !slices.Equal(got, c.after) {
			t.Fatalf("%s: groups %v, want %v", name, got, c.after)
		}
	}
}

// A rule change that is undone before the source recovers must give the old groups back.
func TestRevertedRevocationRestoresGroups(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Alpha.")
	f.sync()
	rules := f.ix.Sources[0].PathGroups
	f.source.readErr = errors.New("read fails")
	f.ix.Sources[0].PathGroups = map[string][]string{"support/": {"hr"}}
	f.sync()
	f.source.readErr = nil
	f.ix.Sources[0].PathGroups = rules
	f.sync()
	if got := f.groups(); !slices.Equal(got, []string{"support"}) {
		t.Fatalf("groups %v", got)
	}
}

// A poll holds a snapshot that a worker can overtake.
func TestStaleSnapshotDoesNotUndoANewGrant(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Alpha.")
	f.sync()
	known, err := f.store.Documents(context.Background(), "kb")
	if err != nil {
		t.Fatal(err)
	}
	f.ix.Sources[0].PathGroups = map[string][]string{"support/": {"hr"}}
	f.sync()
	if err := f.ix.revoke(context.Background(), f.ix.Sources[0], known); err != nil {
		t.Fatal(err)
	}
	if got := f.groups(); !slices.Equal(got, []string{"hr"}) {
		t.Fatalf("groups %v", got)
	}
}

// busyModel makes the embedding of one text hang until released or cancelled.
func (f *fixture) busyModel(marker string) (started chan struct{}, finished chan struct{}) {
	started, finished = make(chan struct{}), make(chan struct{})
	release := make(chan struct{})
	f.t.Cleanup(func() { close(release) })
	f.model.hook = func(ctx context.Context, texts []string) error {
		if !strings.Contains(strings.Join(texts, " "), marker) {
			return errors.New("model is busy")
		}
		close(started)
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-release:
			return errors.New("released")
		}
	}
	go func() {
		defer close(finished)
		_, _ = f.ix.ProcessNext(context.Background(), queue.Normal)
	}()
	return started, finished
}

func (f *fixture) urgentWorker() {
	f.t.Helper()
	if err := f.ix.Poll(context.Background()); err != nil {
		f.t.Fatal(err)
	}
	for range 100 {
		worked, err := f.ix.ProcessNext(context.Background(), queue.Urgent)
		if err != nil {
			f.t.Fatal(err)
		}
		if !worked {
			return
		}
	}
}

func TestOldChunksLeaveWhileTheModelIsBusy(t *testing.T) {
	f := setup(t)
	f.source.put("support/changed.md", "Old secret.")
	f.source.put("support/deleted.md", "Deleted.")
	f.sync()
	f.source.put("support/big.md", "Huge.")
	if err := f.ix.Poll(context.Background()); err != nil {
		t.Fatal(err)
	}
	started, _ := f.busyModel("Huge.")
	<-started
	f.source.put("support/changed.md", "New text.")
	f.source.remove("support/deleted.md")
	f.urgentWorker()
	f.want()
}

func TestDocumentDeletedDuringEmbeddingWritesNothing(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Alpha.")
	f.model.hook = func(context.Context, []string) error {
		f.source.remove("support/a.md")
		return nil
	}
	f.sync()
	f.want()
}

func TestNewerRevisionCancelsEmbedding(t *testing.T) {
	f := setup(t)
	f.source.put("support/a.md", "Huge.")
	if err := f.ix.Poll(context.Background()); err != nil {
		t.Fatal(err)
	}
	f.ix.CheckEvery = 10 * time.Millisecond
	started, finished := f.busyModel("Huge.")
	<-started
	f.source.put("support/a.md", "Small.")
	if err := f.ix.Poll(context.Background()); err != nil {
		t.Fatal(err)
	}
	select {
	case <-finished:
	case <-time.After(8 * time.Second):
		t.Fatal("the outdated revision is still being embedded")
	}
	f.want()
}

func TestHalfWrittenNewDocumentCanBeDeleted(t *testing.T) {
	f := setup(t)
	f.index.failUpsert = errors.New("connection lost")
	f.source.put("support/a.md", "Alpha.")
	f.sync()
	f.source.remove("support/a.md")
	f.sync()
	f.want()
}

func TestUnreadableDirectoryKeepsItsDocumentsOnly(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root reads everything")
	}
	f := setup(t)
	root := t.TempDir()
	write := func(path string) {
		full := filepath.Join(root, path)
		if err := errors.Join(os.MkdirAll(filepath.Dir(full), 0o755), os.WriteFile(full, []byte(path), 0o644)); err != nil {
			t.Fatal(err)
		}
	}
	write("support/locked/a.md")
	write("support/b.md")
	f.ix.Sources[0].Connector = &connectors.Files{Root: root}
	f.sync()
	locked := filepath.Join(root, "support/locked")
	if err := errors.Join(os.Chmod(locked, 0), os.Remove(filepath.Join(root, "support/b.md"))); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(locked, 0o755) })
	_ = f.ix.Poll(context.Background())
	f.drain()
	f.want("support/locked/a.md")
}

func TestMistypedCaseInNestedRuleGrantsNothing(t *testing.T) {
	f := setup(t)
	f.ix.Sources[0].PathGroups = map[string][]string{"docs/": {"support"}, "docs/HR/": {"hr"}}
	f.source.put("docs/hr/a.md", "Salaries.")
	f.source.put("docs/b.md", "Public.")
	f.sync()
	f.want("Public.")
	// An exact rule wins, so both spellings can be configured.
	f.ix.Sources[0].PathGroups["docs/hr/"] = []string{"management"}
	f.sync()
	f.want("Public.", "Salaries.")
	if got := f.groups(); !slices.Equal(got, []string{"management", "support"}) {
		t.Fatalf("groups %v", got)
	}
}
