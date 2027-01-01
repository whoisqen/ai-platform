package uploads

import (
	"context"
	"errors"
	"maps"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
)

type fakeIndex struct{ points map[string]index.Point }

func (f *fakeIndex) Upsert(_ context.Context, points []index.Point) error {
	for _, p := range points {
		f.points[p.ID] = p
	}
	return nil
}

func (f *fakeIndex) DeleteExcept(_ context.Context, docID string, keep []string) error {
	maps.DeleteFunc(f.points, func(id string, p index.Point) bool { return p.Payload.DocID == docID && !slices.Contains(keep, id) })
	return nil
}

func (f *fakeIndex) DeleteExpired(_ context.Context, now time.Time) error {
	maps.DeleteFunc(f.points, func(_ string, p index.Point) bool { return p.Payload.ExpiresAt <= now.Unix() })
	return nil
}

type model struct{ err error }

func (m model) Embed(_ context.Context, texts []string) ([][]float32, error) {
	out := make([][]float32, len(texts))
	for i := range out {
		out[i] = []float32{1}
	}
	return out, m.err
}

var now = time.Date(2026, 3, 1, 12, 0, 0, 0, time.UTC)

func newStore() (*fakeIndex, *Store) {
	f := &fakeIndex{points: map[string]index.Point{}}
	return f, &Store{Index: f, Model: model{}, ModelName: "bge", ModelVersion: "1", Now: func() time.Time { return now }}
}

func (f *fakeIndex) texts(owner string) []string {
	var out []string
	for _, p := range f.points {
		if p.Payload.Uploader == owner {
			out = append(out, p.Payload.Text)
		}
	}
	slices.Sort(out)
	return out
}

func TestAddBelongsOnlyToTheOwner(t *testing.T) {
	f, s := newStore()
	if err := s.Add(context.Background(), "alice", "plan.md", []byte("# Plan\n\nfirst\n\nsecond")); err != nil {
		t.Fatal(err)
	}
	if got := f.texts("alice"); !slices.Equal(got, []string{"first", "second"}) {
		t.Fatalf("texts %q", got)
	}
	for _, p := range f.points {
		// No group may read it, whatever query reaches the collection.
		if p.Payload.Groups == nil || len(p.Payload.Groups) != 0 || p.Payload.ExpiresAt != now.Add(DefaultTTL).Unix() {
			t.Fatalf("payload %+v", p.Payload)
		}
		if p.Payload.Source != "upload" || p.Payload.Path != "plan.md" || p.Payload.Model != "bge" || len(p.Vector) == 0 {
			t.Fatalf("point %+v", p)
		}
		if strings.Contains(p.Payload.DocID, "alice") {
			t.Fatalf("doc_id %q shows the owner", p.Payload.DocID)
		}
	}
}

func TestSameNameOfAnotherOwnerIsSeparate(t *testing.T) {
	f, s := newStore()
	for _, owner := range []string{"alice", "bob"} {
		if err := s.Add(context.Background(), owner, "a.txt", []byte("text of "+owner)); err != nil {
			t.Fatal(err)
		}
	}
	if err := s.Add(context.Background(), "alice", "a.txt", []byte("replaced")); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(f.texts("alice"), []string{"replaced"}) || !slices.Equal(f.texts("bob"), []string{"text of bob"}) {
		t.Fatalf("alice %q bob %q", f.texts("alice"), f.texts("bob"))
	}
	if err := s.Remove(context.Background(), "bob", "a.txt"); err != nil {
		t.Fatal(err)
	}
	if len(f.texts("bob")) != 0 || len(f.texts("alice")) != 1 {
		t.Fatal("remove touched the wrong owner")
	}
}

func TestPurgeRemovesExpired(t *testing.T) {
	f, s := newStore()
	s.TTL = time.Hour
	if err := s.Add(context.Background(), "alice", "a.txt", []byte("text")); err != nil {
		t.Fatal(err)
	}
	if err := s.Purge(context.Background()); err != nil || len(f.points) != 1 {
		t.Fatalf("purged early: %v", err)
	}
	s.Now = func() time.Time { return now.Add(time.Hour) }
	if err := s.Purge(context.Background()); err != nil || len(f.points) != 0 {
		t.Fatalf("kept after expiry: %v", err)
	}
}

func TestRefused(t *testing.T) {
	f, s := newStore()
	s.MaxBytes = 10
	for name, c := range map[string]struct {
		owner, file, content string
		want                 error
	}{
		"no owner":   {"", "a.txt", "x", ErrOwner},
		"directory":  {"alice", "../a.txt", "x", ErrUnsupported},
		"hidden":     {"alice", ".a.txt", "x", ErrUnsupported},
		"other type": {"alice", "a.pdf", "x", ErrUnsupported},
		"binary":     {"alice", "a.txt", "a\x00b", ErrUnsupported},
		"too large":  {"alice", "a.txt", "01234567890", ErrTooLarge},
		"empty":      {"alice", "a.txt", " \n", ErrUnsupported},
	} {
		if err := s.Add(context.Background(), c.owner, c.file, []byte(c.content)); !errors.Is(err, c.want) {
			t.Errorf("%s: %v", name, err)
		}
	}
	if len(f.points) != 0 {
		t.Fatal("a refused file was indexed")
	}
}

func TestModelFailureKeepsThePreviousCopy(t *testing.T) {
	f, s := newStore()
	if err := s.Add(context.Background(), "alice", "a.txt", []byte("old")); err != nil {
		t.Fatal(err)
	}
	s.Model = model{err: errors.New("down")}
	if err := s.Add(context.Background(), "alice", "a.txt", []byte("new")); err == nil {
		t.Fatal("no error")
	}
	if !slices.Equal(f.texts("alice"), []string{"old"}) {
		t.Fatalf("texts %q", f.texts("alice"))
	}
}
