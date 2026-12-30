package reconcile

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/pipeline"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue/queuetest"
)

type memoryIndex map[string]index.Point

func (m memoryIndex) Upsert(_ context.Context, points []index.Point) error {
	for _, p := range points {
		m[p.ID] = p
	}
	return nil
}

func (m memoryIndex) DeleteExcept(_ context.Context, docID string, keep []string) error {
	maps.DeleteFunc(m, func(id string, p index.Point) bool { return p.Payload.DocID == docID && !slices.Contains(keep, id) })
	return nil
}

func (m memoryIndex) SetGroups(_ context.Context, docID string, groups []string) error {
	for id, p := range m {
		if p.Payload.DocID == docID {
			p.Payload.Groups = groups
			m[id] = p
		}
	}
	return nil
}

func (m memoryIndex) Scan(context.Context) ([]index.Stored, error) {
	var out []index.Stored
	for id, p := range m {
		out = append(out, index.Stored{ID: id, DocID: p.Payload.DocID, Source: p.Payload.Source, Path: p.Payload.Path, Groups: p.Payload.Groups})
	}
	return out, nil
}

type model struct{}

func (model) Embed(_ context.Context, texts []string) ([][]float32, error) {
	out := make([][]float32, len(texts))
	for i := range out {
		out[i] = []float32{1}
	}
	return out, nil
}

type broken struct{ connectors.Connector }

func (broken) List(context.Context) (connectors.Listing, error) {
	return connectors.Listing{}, errors.New("unreachable")
}

type unreadable struct{ connectors.Connector }

func (unreadable) Read(context.Context, string) (connectors.Document, error) {
	return connectors.Document{}, errors.New("unavailable")
}

type hidden struct{ connectors.Connector }

func (hidden) List(context.Context) (connectors.Listing, error) {
	return connectors.Listing{Unreadable: []string{"a.md", "b.md"}}, nil
}

type hanging struct{ connectors.Connector }

func (hanging) List(ctx context.Context) (connectors.Listing, error) {
	<-ctx.Done()
	return connectors.Listing{}, ctx.Err()
}

type setup struct {
	root    string
	index   memoryIndex
	store   *queuetest.Memory
	indexer *pipeline.Indexer
}

func (s *setup) write(t *testing.T, name, text string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(s.root, name), []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

func (s *setup) drain(t *testing.T) {
	t.Helper()
	for range 100 {
		worked, err := s.indexer.ProcessNext(context.Background(), queue.Normal)
		if err != nil {
			t.Fatal(err)
		}
		if !worked {
			return
		}
	}
	t.Fatal("the queue does not drain")
}

func (s *setup) content() map[string]string {
	out := map[string]string{}
	for id, p := range s.index {
		groups := slices.Clone(p.Payload.Groups)
		out[id] = p.Payload.DocID + " " + p.Payload.Text + " " + slices.Concat(groups, []string{"."})[0]
	}
	return out
}

func indexed(t *testing.T) *setup {
	t.Helper()
	s := &setup{root: t.TempDir(), index: memoryIndex{}, store: queuetest.NewMemory()}
	s.write(t, "a.md", "# A\n\nfirst paragraph\n\nsecond paragraph\n")
	s.write(t, "b.md", "# B\n\nonly paragraph\n")
	s.indexer = &pipeline.Indexer{
		Sources: []pipeline.Source{{Name: "docs", Connector: &connectors.Files{Root: s.root}, Groups: []string{"support"}}},
		Store:   s.store, Index: s.index, Model: model{}, ModelName: "m", ModelVersion: "1",
		Now: time.Now, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
	if err := s.indexer.Poll(context.Background()); err != nil {
		t.Fatal(err)
	}
	s.drain(t)
	return s
}

// later makes the test documents old enough to count.
func (s *setup) reconciler() *Reconciler {
	return &Reconciler{Indexer: s.indexer, Index: s.index, Now: func() time.Time { return time.Now().Add(time.Hour) }}
}

func TestInStepIndexHasNoMismatch(t *testing.T) {
	s := indexed(t)
	result, err := s.reconciler().Run(context.Background())
	if err != nil || result != (Result{Documents: 2}) || s.store.Pending() != 0 {
		t.Fatalf("%+v, %v, %d pending", result, err, s.store.Pending())
	}
}

func TestRepairs(t *testing.T) {
	for name, damage := range map[string]func(t *testing.T, s *setup){
		"lost chunk": func(_ *testing.T, s *setup) {
			for id, p := range s.index {
				if p.Payload.Text == "second paragraph" {
					delete(s.index, id)
				}
			}
		},
		"widened rights": func(_ *testing.T, s *setup) {
			_ = s.index.SetGroups(context.Background(), "docs/b.md", []string{"sales", "support"})
		},
		"lost rights": func(_ *testing.T, s *setup) {
			_ = s.index.SetGroups(context.Background(), "docs/b.md", []string{})
		},
		"orphan of a deleted document": func(_ *testing.T, s *setup) {
			s.index["x"] = index.Point{ID: "x", Payload: index.Payload{DocID: "docs/gone.md", Source: "docs", Path: "gone.md", Groups: []string{"support"}}}
		},
		"orphan of a removed source": func(_ *testing.T, s *setup) {
			s.index["x"] = index.Point{ID: "x", Payload: index.Payload{DocID: "old/a.md", Source: "old", Path: "a.md", Groups: []string{"support"}}}
		},
	} {
		t.Run(name, func(t *testing.T) {
			s := indexed(t)
			want := s.content()
			damage(t, s)
			result, err := s.reconciler().Run(context.Background())
			if err != nil || result.Mismatched != 1 {
				t.Fatalf("%+v, %v", result, err)
			}
			s.drain(t)
			if got := s.content(); !maps.Equal(got, want) {
				t.Errorf("index %v, want %v", got, want)
			}
			if again, err := s.reconciler().Run(context.Background()); err != nil || again.Mismatched != 0 {
				t.Errorf("still out of step: %+v, %v", again, err)
			}
		})
	}
}

func TestUnreachableSourceDeletesNothing(t *testing.T) {
	s := indexed(t)
	s.indexer.Sources[0].Connector = broken{}
	result, err := s.reconciler().Run(context.Background())
	if err == nil || result != (Result{}) || s.store.Pending() != 0 {
		t.Fatalf("%+v, %v, %d pending", result, err, s.store.Pending())
	}
}

// Rights come from the configuration, so they are repaired even when the source does not answer.
func TestWideRightsAreRepairedWithoutTheSource(t *testing.T) {
	for name, c := range map[string]struct {
		wrap  func(connectors.Connector) connectors.Connector
		fails bool
	}{
		"listing fails":  {func(c connectors.Connector) connectors.Connector { return broken{c} }, true},
		"reading fails":  {func(c connectors.Connector) connectors.Connector { return unreadable{c} }, true},
		"path is hidden": {func(c connectors.Connector) connectors.Connector { return hidden{c} }, false},
	} {
		t.Run(name, func(t *testing.T) {
			s := indexed(t)
			want := s.content()
			s.indexer.Sources[0].Connector = c.wrap(s.indexer.Sources[0].Connector)
			_ = s.index.SetGroups(context.Background(), "docs/b.md", []string{"sales", "support"})
			result, err := s.reconciler().Run(context.Background())
			if (err != nil) != c.fails || result.Mismatched != 1 || s.store.Pending() != 1 {
				t.Fatalf("%+v, %v, %d pending", result, err, s.store.Pending())
			}
			if _, err := s.indexer.ProcessNext(context.Background(), queue.Normal); err != nil {
				t.Fatal(err)
			}
			if got := s.content(); !maps.Equal(got, want) {
				t.Errorf("index %v, want %v", got, want)
			}
			for _, p := range s.index {
				if !slices.Equal(p.Payload.Groups, []string{"support"}) {
					t.Errorf("%s is read by %v", p.Payload.DocID, p.Payload.Groups)
				}
			}
		})
	}
}

func TestHangingSourceDoesNotStopTheRun(t *testing.T) {
	s := indexed(t)
	s.indexer.Sources[0].Connector = hanging{}
	s.indexer.ListTimeout = 50 * time.Millisecond
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_, err := s.reconciler().Run(ctx)
	if err == nil || ctx.Err() != nil {
		t.Fatalf("%v, %v", err, ctx.Err())
	}
}

func TestFreshChangeIsNotAMismatch(t *testing.T) {
	s := indexed(t)
	s.write(t, "new.md", "# N\n\nnot indexed yet\n")
	r := s.reconciler()
	r.Now = time.Now
	result, err := r.Run(context.Background())
	if err != nil || result.Mismatched != 0 || s.store.Pending() != 0 {
		t.Fatalf("%+v, %v, %d pending", result, err, s.store.Pending())
	}
}

func TestMismatchRatio(t *testing.T) {
	for _, c := range []struct {
		result Result
		want   float64
	}{{Result{}, 0}, {Result{Documents: 200, Mismatched: 1}, 0.005}} {
		if got := c.result.Ratio(); got != c.want {
			t.Errorf("%+v: %v", c.result, got)
		}
	}
}
