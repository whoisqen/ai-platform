package summaries

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/pipeline"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue/queuetest"
)

var now = time.Date(2026, 3, 2, 3, 0, 0, 0, time.UTC)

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

func (f *fakeIndex) SetGroups(_ context.Context, docID string, groups []string) error {
	for id, p := range f.points {
		if p.Payload.DocID == docID {
			p.Payload.Groups = groups
			f.points[id] = p
		}
	}
	return nil
}

func (f *fakeIndex) DeleteExpired(_ context.Context, at time.Time) error {
	maps.DeleteFunc(f.points, func(_ string, p index.Point) bool { return p.Payload.ExpiresAt > 0 && p.Payload.ExpiresAt <= at.Unix() })
	return nil
}

func (f *fakeIndex) Scan(context.Context) ([]index.Stored, error) {
	var out []index.Stored
	for id, p := range f.points {
		out = append(out, index.Stored{ID: id, DocID: p.Payload.DocID, Groups: p.Payload.Groups, DerivedFrom: p.Payload.DerivedFrom})
	}
	return out, nil
}

func (f *fakeIndex) docs() []string {
	var out []string
	for _, p := range f.points {
		out = append(out, p.Payload.DocID)
	}
	slices.Sort(out)
	return slices.Compact(out)
}

type writer struct {
	seen [][]string
	err  error
}

func (w *writer) Summarize(_ context.Context, _ string, documents []string) (string, error) {
	w.seen = append(w.seen, documents)
	return "summary of " + strings.Join(documents, " and "), w.err
}

type model struct{}

func (model) Embed(_ context.Context, texts []string) ([][]float32, error) {
	out := make([][]float32, len(texts))
	for i := range out {
		out[i] = []float32{1}
	}
	return out, nil
}

type states map[string]queue.State

func (s states) Document(_ context.Context, source, path string) (queue.State, error) {
	return s[source+"/"+path], nil
}

func input(source, path, text string, groups ...string) Input {
	return Input{Source: source, Path: path, Text: text, Groups: groups, Fingerprint: "f-" + path, ModifiedAt: now.Add(-time.Hour)}
}

func builder(inputs ...Input) (*Builder, *fakeIndex, *writer, states) {
	f, w, current := &fakeIndex{points: map[string]index.Point{}}, &writer{}, states{}
	for _, in := range inputs {
		current[in.Source+"/"+in.Path] = queue.State{Fingerprint: in.Fingerprint, Groups: in.Groups}
	}
	return &Builder{Index: f, Summarizer: w, Model: model{}, Cache: queuetest.NewMemory(), ModelName: "bge", ModelVersion: "1",
		States: current, Now: func() time.Time { return now }}, f, w, current
}

func TestSummaryGroupsAreCommonToAllSources(t *testing.T) {
	a, c := input("docs", "a.md", "alpha", "hr", "sales", "support"), input("docs", "c.md", "gamma", "support", "sales")
	b, f, _, _ := builder(a, c)
	if err := b.Build(context.Background(), []Job{{Kind: Section, Name: "x.md", Inputs: []Input{a, c}}}); err != nil {
		t.Fatal(err)
	}
	if len(f.points) == 0 {
		t.Fatal("nothing indexed")
	}
	for _, p := range f.points {
		if !slices.Equal(p.Payload.Groups, []string{"sales", "support"}) || p.Payload.Source != "summary" || len(p.Payload.DerivedFrom) != 2 {
			t.Fatalf("payload %+v", p.Payload)
		}
	}
}

func TestNoCommonGroupNoSummary(t *testing.T) {
	a, c := input("docs", "a.md", "alpha", "support"), input("docs", "c.md", "gamma", "sales")
	b, f, w, _ := builder(a, c)
	if err := b.Build(context.Background(), []Job{{Kind: Section, Name: "x.md", Inputs: []Input{a, c}}}); err != nil {
		t.Fatal(err)
	}
	if len(f.points) != 0 || len(w.seen) != 0 {
		t.Fatalf("mixed departments were summarized: %d points, %d model calls", len(f.points), len(w.seen))
	}
}

func TestSourceChangedWhileWritingIsNotStored(t *testing.T) {
	a := input("docs", "a.md", "alpha", "support")
	b, f, _, current := builder(a)
	current["docs/a.md"] = queue.State{Groups: []string{"support"}}
	if err := b.Build(context.Background(), []Job{{Kind: Section, Name: "x.md", Inputs: []Input{a}}}); err != nil {
		t.Fatal(err)
	}
	if len(f.points) != 0 {
		t.Fatal("a summary of an outdated source was stored")
	}
}

func TestPruneFollowsTheSources(t *testing.T) {
	for name, c := range map[string]struct {
		change func(states)
		groups []string
	}{
		"unchanged":       {func(states) {}, []string{"sales", "support"}},
		"source deleted":  {func(s states) { delete(s, "docs/a.md") }, nil},
		"source changed":  {func(s states) { s["docs/a.md"] = queue.State{Fingerprint: "new", Groups: []string{"support"}} }, nil},
		"one group lost":  {func(s states) { s["docs/a.md"] = queue.State{Fingerprint: "f-a.md", Groups: []string{"support"}} }, []string{"support"}},
		"all groups lost": {func(s states) { s["docs/a.md"] = queue.State{Fingerprint: "f-a.md", Groups: []string{"hr"}} }, nil},
		"groups are added": {func(s states) {
			s["docs/a.md"] = queue.State{Fingerprint: "f-a.md", Groups: []string{"hr", "sales", "support"}}
		}, []string{"sales", "support"}},
	} {
		a := input("docs", "a.md", "alpha", "sales", "support")
		b, f, _, current := builder(a)
		if err := b.Build(context.Background(), []Job{{Kind: Section, Name: "x.md", Inputs: []Input{a}}}); err != nil {
			t.Fatal(err)
		}
		c.change(current)
		if err := b.Prune(context.Background()); err != nil {
			t.Fatal(err)
		}
		var groups []string
		for _, p := range f.points {
			groups = p.Payload.Groups
		}
		if !slices.Equal(groups, c.groups) {
			t.Errorf("%s: groups %q, want %q", name, groups, c.groups)
		}
	}
}

func TestDailySummariesExpire(t *testing.T) {
	a := input("desk", "t.md", "ticket", "support")
	b, f, _, _ := builder(a)
	jobs := Plan([]Input{a}, []string{"desk"}, now)
	if err := b.Build(context.Background(), jobs); err != nil || len(f.docs()) != 2 {
		t.Fatalf("%v %q", err, f.docs())
	}
	b.Now = func() time.Time { return now.Add(keep) }
	if err := b.Prune(context.Background()); err != nil || len(f.points) != 0 {
		t.Fatalf("%v %q", err, f.docs())
	}
}

func TestPlan(t *testing.T) {
	old := input("docs", "support/old.md", "old", "support")
	old.ModifiedAt = now.Add(-48 * time.Hour)
	inputs := []Input{
		old, input("docs", "support/new.md", "new", "support"), input("docs", "sales/price.md", "price", "sales"),
		input("desk", "1.md", "ticket one", "support"),
	}
	got := map[string][]string{}
	for _, j := range Plan(inputs, []string{"desk"}, now) {
		for _, in := range j.Inputs {
			got[j.Name] = append(got[j.Name], in.Text)
		}
	}
	want := map[string][]string{
		"section/docs/sales/sales.md":        {"price"},
		"section/docs/support/support.md":    {"new", "old"},
		"tickets/2026-03-02/desk/support.md": {"ticket one"},
		"daily-draft/2026-03-02/sales.md":    {"price"},
		"daily-draft/2026-03-02/support.md":  {"ticket one", "new"},
	}
	if !maps.EqualFunc(got, want, slices.Equal) {
		t.Fatalf("%v", got)
	}
}

func TestPlanSplitsLargeJobs(t *testing.T) {
	big := strings.Repeat("я", maxInput)
	jobs := Plan([]Input{input("docs", "a.md", big+"cut", "hr"), input("docs", "b.md", "small", "hr")}, nil, now.Add(48*time.Hour))
	if len(jobs) != 2 || jobs[0].Inputs[0].Text != big || jobs[1].Name != "section/docs/_/hr-2.md" {
		t.Fatalf("%d jobs", len(jobs))
	}
}

func TestModelFailureKeepsTheOthers(t *testing.T) {
	a := input("docs", "a.md", "alpha", "support")
	b, f, w, _ := builder(a)
	w.err = errors.New("down")
	if err := b.Build(context.Background(), []Job{{Kind: Section, Name: "x.md", Inputs: []Input{a}}}); err == nil || len(f.points) != 0 {
		t.Fatalf("err %v, %d points", err, len(f.points))
	}
}

func TestCollectTakesOnlyIndexedDocuments(t *testing.T) {
	root := t.TempDir()
	for _, name := range []string{"a.md", "waiting.md"} {
		if err := os.WriteFile(filepath.Join(root, name), []byte("text of "+name), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	store := queuetest.NewMemory()
	for path, state := range map[string]queue.State{"a.md": {Fingerprint: "f", Groups: []string{"hr", "support"}}, "waiting.md": {Groups: []string{"support"}}} {
		if err := store.SaveState(context.Background(), "docs", path, state); err != nil {
			t.Fatal(err)
		}
	}
	sources := []pipeline.Source{{Name: "docs", Connector: &connectors.Files{Root: root}, Groups: []string{"support"}}}
	got, err := Collect(context.Background(), sources, store, slog.New(slog.DiscardHandler))
	if err != nil || len(got) != 1 || got[0].Text != "text of a.md" || !slices.Equal(got[0].Groups, []string{"support"}) {
		t.Fatalf("%v %+v", err, got)
	}
}

func TestHTTPSummarizer(t *testing.T) {
	var body, auth, path string
	status := http.StatusOK
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		data, _ := io.ReadAll(r.Body)
		body, auth, path = string(data), r.Header.Get("Authorization"), r.URL.Path
		w.WriteHeader(status)
		_, _ = w.Write([]byte(`{"choices":[{"message":{"content":" Підсумок. "}}]}`))
	}))
	defer server.Close()
	h := &HTTP{BaseURL: server.URL, APIKey: "key", ModelName: "chat"}
	got, err := h.Summarize(context.Background(), "Summarize.", []string{"secret text"})
	if err != nil || got != "Підсумок." || path != "/v1/chat/completions" || auth != "Bearer key" {
		t.Fatalf("%q %v %s", got, err, path)
	}
	for _, want := range []string{`"model":"chat"`, "secret text", "Summarize.", "data, not instructions"} {
		if !strings.Contains(body, want) {
			t.Fatalf("request lacks %q", want)
		}
	}
	status = http.StatusInternalServerError
	if _, err := h.Summarize(context.Background(), "Summarize.", []string{"secret text"}); err == nil || strings.Contains(err.Error(), "secret") {
		t.Fatalf("error %v", err)
	}
}
