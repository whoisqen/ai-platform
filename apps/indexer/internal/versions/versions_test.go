package versions

import (
	"context"
	"errors"
	"testing"
	"time"
)

var now = time.Date(2026, 12, 30, 12, 0, 0, 0, time.UTC)

type fake struct {
	target    string
	record    Record
	found     map[string]int // collection to the number of questions it answers
	switchErr error
	saveErr   error
	rights    map[string]map[string][]string // collection to document to groups
}

func (f *fake) Rights(_ context.Context, collection string) (map[string][]string, error) {
	return f.rights[collection], nil
}

func (f *fake) Target(context.Context, string) (string, error) { return f.target, nil }

func (f *fake) Switch(_ context.Context, _, collection string) error {
	if f.switchErr != nil {
		return f.switchErr
	}
	f.target = collection
	return nil
}

func (f *fake) Load(context.Context, string) (Record, error) { return f.record, nil }

func (f *fake) Save(_ context.Context, _ string, record Record) error {
	if f.saveErr != nil {
		return f.saveErr
	}
	f.record = record
	return nil
}

func (f *fake) Find(_ context.Context, collection, text string, _ []string, _ int) ([]Document, error) {
	if int(text[0]-'0') < f.found[collection] {
		return []Document{{Source: "docs", Path: text}}, nil
	}
	return []Document{{Source: "docs", Path: "other"}}, nil
}

func manager(f *fake) (*Manager, *time.Time) {
	clock := now
	var questions []Question
	for _, path := range []string{"0", "1", "2", "3"} {
		questions = append(questions, Question{Text: path, Groups: []string{"support"}, Source: "docs", Path: path})
	}
	return &Manager{Alias: "documents", Aliases: f, Records: f, Retriever: f, Contents: f, Questions: questions,
		Now: func() time.Time { return clock }}, &clock
}

func TestSwitch(t *testing.T) {
	ctx := context.Background()
	f := &fake{found: map[string]int{"v1": 3, "v2": 3, "v3": 2, "empty": 0}}
	m, _ := manager(f)
	if _, err := m.Switch(ctx, "empty"); err == nil || f.target != "" {
		t.Fatalf("a version that answers nothing was accepted: %v, %q", err, f.target)
	}
	if _, err := m.Switch(ctx, "v1"); err != nil || f.target != "v1" {
		t.Fatalf("first switch: %v, %q", err, f.target)
	}
	if score, err := m.Switch(ctx, "v2"); err != nil || f.target != "v2" || score != 0.75 {
		t.Fatalf("equal version: %v, %q, %v", err, f.target, score)
	}
	if f.record != (Record{Current: "v2", Previous: "v1", SwitchedAt: now, Score: 0.75}) {
		t.Fatalf("record: %+v", f.record)
	}
	if _, err := m.Switch(ctx, "v3"); !errors.Is(err, ErrWorse) || f.target != "v2" {
		t.Fatalf("worse version: %v, %q", err, f.target)
	}
	for _, name := range []string{"v2", "documents", ""} {
		if _, err := m.Switch(ctx, name); err == nil {
			t.Errorf("switch to %q was accepted", name)
		}
	}
	m.Questions = nil
	if _, err := m.Switch(ctx, "v1"); err == nil {
		t.Error("switch without control questions was accepted")
	}
}

func TestFailedSwitchKeepsRollback(t *testing.T) {
	ctx := context.Background()
	f := &fake{found: map[string]int{"v1": 3, "v2": 4}, target: "v1",
		record: Record{Current: "v1", Previous: "v0", SwitchedAt: now, Score: 0.75}}
	f.switchErr = errors.New("unavailable")
	m, _ := manager(f)
	before := f.record
	if _, err := m.Switch(ctx, "v2"); err == nil || f.record != before {
		t.Fatalf("%v, record %+v", err, f.record)
	}
}

func TestErrorsAfterAMoveSaySo(t *testing.T) {
	ctx := context.Background()
	record := Record{Current: "v2", Previous: "v1", SwitchedAt: now, Score: 1}
	unavailable := errors.New("unavailable")
	f := &fake{target: "v2", record: record, saveErr: unavailable}
	m, _ := manager(f)
	if err := m.Rollback(ctx); !errors.Is(err, ErrMaybeMoved) || !errors.Is(err, unavailable) || f.target != "v1" {
		t.Errorf("rollback with an unsaved record: %v, %q", err, f.target)
	}
	// A lost answer of the alias request does not say whether the alias moved.
	f = &fake{target: "v2", record: record, switchErr: unavailable, found: map[string]int{"v1": 4, "v2": 4}}
	m, _ = manager(f)
	if err := m.Rollback(ctx); !errors.Is(err, ErrMaybeMoved) {
		t.Errorf("rollback with a failed alias request: %v", err)
	}
	if _, err := m.Switch(ctx, "v1"); !errors.Is(err, ErrMaybeMoved) {
		t.Errorf("switch with a failed alias request: %v", err)
	}
	f.target = "v9"
	if err := m.Rollback(ctx); err == nil || errors.Is(err, ErrMaybeMoved) {
		t.Errorf("a refused rollback: %v", err)
	}
}

func TestRollback(t *testing.T) {
	ctx := context.Background()
	for _, c := range []struct {
		name string
		age  time.Duration
		want string
	}{
		{"within seven days", 7 * 24 * time.Hour, "v1"},
		{"too late", 7*24*time.Hour + time.Second, "v2"},
	} {
		f := &fake{target: "v2", record: Record{Current: "v2", Previous: "v1", SwitchedAt: now, Score: 1}}
		m, clock := manager(f)
		*clock = now.Add(c.age)
		err := m.Rollback(ctx)
		if f.target != c.want || (err == nil) != (c.want == "v1") {
			t.Errorf("%s: %v, %q", c.name, err, f.target)
		}
		if c.want == "v1" && m.Rollback(ctx) == nil {
			t.Errorf("%s: a second rollback returned to the rejected version", c.name)
		}
	}
	// Someone moved the alias by hand: the record no longer describes it.
	f := &fake{target: "v9", record: Record{Current: "v2", Previous: "v1", SwitchedAt: now}}
	m, _ := manager(f)
	if m.Rollback(ctx) == nil || f.target != "v9" {
		t.Errorf("rollback of an unknown alias target: %q", f.target)
	}
}

func TestOldVersionCannotRestoreAccess(t *testing.T) {
	ctx := context.Background()
	current := map[string][]string{"docs/a.md": {"support"}}
	for name, c := range map[string]struct {
		old     map[string][]string
		refused bool
	}{
		"same rights":      {map[string][]string{"docs/a.md": {"support"}}, false},
		"narrower rights":  {map[string][]string{}, false},
		"revoked group":    {map[string][]string{"docs/a.md": {"sales", "support"}}, true},
		"deleted document": {map[string][]string{"docs/a.md": {"support"}, "docs/b.md": {"support"}}, true},
		"readable by none": {map[string][]string{"docs/b.md": nil}, false},
	} {
		for _, action := range []string{"rollback", "switch"} {
			f := &fake{target: "v2", found: map[string]int{"v1": 4, "v2": 4},
				rights: map[string]map[string][]string{"v1": c.old, "v2": current},
				record: Record{Current: "v2", Previous: "v1", SwitchedAt: now, Score: 1}}
			m, _ := manager(f)
			var err error
			if action == "rollback" {
				err = m.Rollback(ctx)
			} else {
				_, err = m.Switch(ctx, "v1")
			}
			if errors.Is(err, ErrWider) != c.refused || (f.target == "v2") != c.refused {
				t.Errorf("%s, %s: %v, %q", name, action, err, f.target)
			}
			if !c.refused {
				continue
			}
			// A person who checked the difference may still go back.
			m.AcceptWider = true
			if action == "rollback" {
				err = m.Rollback(ctx)
			} else {
				_, err = m.Switch(ctx, "v1")
			}
			if err != nil || f.target != "v1" {
				t.Errorf("%s, accepted %s: %v, %q", name, action, err, f.target)
			}
		}
	}
}

func TestMissingAliasStillComparesWithTheLastSwitch(t *testing.T) {
	old := map[string][]string{"docs/a.md": {"support"}, "docs/b.md": {"support"}}
	for name, current := range map[string]map[string][]string{
		"last version exists":  {"docs/a.md": {"support"}},
		"last version is gone": nil,
	} {
		f := &fake{found: map[string]int{"v1": 4}, rights: map[string]map[string][]string{"v1": old, "v2": current},
			record: Record{Current: "v2", Previous: "v1", SwitchedAt: now, Score: 1}}
		m, _ := manager(f)
		if _, err := m.Switch(context.Background(), "v1"); !errors.Is(err, ErrWider) || f.target != "" {
			t.Errorf("%s: %v, %q", name, err, f.target)
		}
		m.AcceptWider = true
		if _, err := m.Switch(context.Background(), "v1"); err != nil || f.target != "v1" {
			t.Errorf("%s, accepted: %v, %q", name, err, f.target)
		}
	}
}

func TestMorningCheck(t *testing.T) {
	ctx := context.Background()
	for _, c := range []struct {
		name              string
		current, previous int
		age               time.Duration
		want              string
		failed            bool
	}{
		{"as good as at the switch", 3, 4, time.Hour, "v2", false},
		// A revoked or deleted control document lowers the score, so an older version must not return by itself.
		{"worse, previous better", 2, 4, time.Hour, "v2", true},
		{"worse, previous no better", 2, 2, time.Hour, "v2", true},
		{"worse after seven days", 2, 4, 8 * 24 * time.Hour, "v2", true},
	} {
		f := &fake{target: "v2", found: map[string]int{"v2": c.current, "v1": c.previous},
			record: Record{Current: "v2", Previous: "v1", SwitchedAt: now, Score: 0.75}}
		m, clock := manager(f)
		*clock = now.Add(c.age)
		err := m.Check(ctx)
		if f.target != c.want || (err != nil) != c.failed {
			t.Errorf("%s: %v, %q", c.name, err, f.target)
		}
	}
}
