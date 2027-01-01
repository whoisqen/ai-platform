// Package queuetest holds the in-memory store and the behaviour every store must have.
package queuetest

import (
	"context"
	"slices"
	"testing"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
)

// Contract runs the shared store tests; open must return an empty store.
func Contract(t *testing.T, open func(t *testing.T) queue.Store) {
	ctx := context.Background()
	must := func(t *testing.T, err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	claim := func(t *testing.T, s queue.Store, lease time.Duration) *queue.Event {
		t.Helper()
		ev, err := s.Claim(ctx, lease, queue.Normal)
		must(t, err)
		return ev
	}
	change := func(path, target string, priority int) queue.Change {
		return queue.Change{Source: "s", Path: path, Target: target, Priority: priority}
	}
	state := &queue.State{Fingerprint: "f1", Groups: []string{"hr", "sales"}}

	t.Run("claim done and state", func(t *testing.T) {
		s := open(t)
		if claim(t, s, time.Minute) != nil {
			t.Fatal("empty queue returned an event")
		}
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v1", queue.Normal), change("a", "v1", queue.Normal)}))
		ev := claim(t, s, time.Minute)
		if ev == nil || ev.Source != "s" || ev.Path != "a" || ev.Attempts != 1 {
			t.Fatalf("event %+v", ev)
		}
		if claim(t, s, time.Minute) != nil {
			t.Fatal("leased or duplicate event claimed")
		}
		must(t, s.Done(ctx, *ev, state))
		docs, err := s.Documents(ctx, "s")
		must(t, err)
		if got := docs["a"]; got.Fingerprint != "f1" || !slices.Equal(got.Groups, state.Groups) {
			t.Fatalf("state %+v", got)
		}
		one, err := s.Document(ctx, "s", "a")
		must(t, err)
		missing, err := s.Document(ctx, "s", "b")
		must(t, err)
		if one.Fingerprint != "f1" || !slices.Equal(one.Groups, state.Groups) || missing.Fingerprint != "" || len(missing.Groups) != 0 {
			t.Fatalf("documents %+v %+v", one, missing)
		}
		sources, err := s.Sources(ctx)
		must(t, err)
		if !slices.Equal(sources, []string{"s"}) {
			t.Fatalf("sources %v", sources)
		}
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "gone", queue.Urgent)}))
		must(t, s.Done(ctx, *claim(t, s, time.Minute), nil))
		docs, err = s.Documents(ctx, "s")
		must(t, err)
		if len(docs) != 0 {
			t.Fatalf("state not removed: %v", docs)
		}
	})

	t.Run("change during processing survives", func(t *testing.T) {
		s := open(t)
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v1", queue.Normal)}))
		ev := claim(t, s, time.Minute)
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v2", queue.Normal)}))
		if claim(t, s, time.Minute) != nil {
			t.Fatal("same document claimed twice")
		}
		must(t, s.Done(ctx, *ev, state))
		if claim(t, s, time.Minute) == nil {
			t.Fatal("newer change lost")
		}
	})

	t.Run("urgent first", func(t *testing.T) {
		s := open(t)
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v1", queue.Normal), change("b", "gone", queue.Urgent)}))
		if ev := claim(t, s, time.Minute); ev.Path != "b" {
			t.Fatalf("claimed %s", ev.Path)
		}
		ev, err := s.Claim(ctx, time.Minute, queue.Urgent)
		must(t, err)
		if ev != nil {
			t.Fatalf("urgent worker took a normal event: %s", ev.Path)
		}
	})

	t.Run("failure backs off until the document changes", func(t *testing.T) {
		s := open(t)
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v1", queue.Normal), change("b", "v1", queue.Normal)}))
		must(t, s.Fail(ctx, *claim(t, s, time.Minute), time.Hour, "boom"))
		next := claim(t, s, time.Minute)
		if next == nil || next.Path != "b" {
			t.Fatalf("a failing document blocked the queue: %+v", next)
		}
		must(t, s.Done(ctx, *next, state))
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v1", queue.Normal)}))
		if claim(t, s, time.Minute) != nil {
			t.Fatal("unchanged target reset the backoff")
		}
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v2", queue.Normal)}))
		if claim(t, s, time.Minute) == nil {
			t.Fatal("new target still delayed")
		}
	})

	t.Run("expired lease is reclaimed", func(t *testing.T) {
		s := open(t)
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v1", queue.Normal)}))
		claim(t, s, 0)
		time.Sleep(10 * time.Millisecond)
		if ev := claim(t, s, time.Minute); ev == nil || ev.Attempts != 2 {
			t.Fatalf("event %+v", ev)
		}
	})

	t.Run("demote superseded and state", func(t *testing.T) {
		s := open(t)
		superseded := func(ev queue.Event) bool {
			got, err := s.Superseded(ctx, ev)
			must(t, err)
			return got
		}
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v1", queue.Urgent)}))
		ev := claim(t, s, time.Minute)
		if ev.Priority != queue.Urgent || superseded(*ev) {
			t.Fatalf("event %+v", ev)
		}
		must(t, s.Demote(ctx, *ev))
		urgent, err := s.Claim(ctx, time.Minute, queue.Urgent)
		must(t, err)
		if urgent != nil {
			t.Fatal("demoted event is still urgent")
		}
		ev = claim(t, s, time.Minute)
		must(t, s.Enqueue(ctx, []queue.Change{change("a", "v2", queue.Urgent)}))
		if !superseded(*ev) {
			t.Fatal("newer change not noticed")
		}
		must(t, s.Demote(ctx, *ev))
		if ev = claim(t, s, time.Minute); ev == nil || ev.Priority != queue.Urgent {
			t.Fatalf("newer change demoted: %+v", ev)
		}
		must(t, s.SaveState(ctx, "s", "a", queue.State{Groups: []string{"hr"}}))
		must(t, s.SaveState(ctx, "s", "a", *state))
		docs, err := s.Documents(ctx, "s")
		must(t, err)
		if docs["a"].Fingerprint != "f1" {
			t.Fatalf("state %+v", docs["a"])
		}
	})

	t.Run("oldest pending event", func(t *testing.T) {
		s := open(t)
		age := func() time.Duration {
			t.Helper()
			got, err := s.Lag(ctx)
			must(t, err)
			return got
		}
		if got := age(); got != 0 {
			t.Fatalf("empty queue lags %v", got)
		}
		must(t, s.Enqueue(ctx, []queue.Change{{Source: "docs", Path: "a.md", Target: "1", Priority: queue.Normal}}))
		time.Sleep(50 * time.Millisecond)
		// A newer change of the same document does not make the wait shorter.
		must(t, s.Enqueue(ctx, []queue.Change{{Source: "docs", Path: "a.md", Target: "2", Priority: queue.Urgent}}))
		if got := age(); got < 50*time.Millisecond || got > time.Minute {
			t.Fatalf("lag %v", got)
		}
		event, err := s.Claim(ctx, time.Minute, queue.Normal)
		must(t, err)
		must(t, s.Done(ctx, *event, nil))
		if got := age(); got != 0 {
			t.Fatalf("finished queue lags %v", got)
		}
	})

	t.Run("vector cache is keyed by model and version", func(t *testing.T) {
		s := open(t)
		must(t, s.SaveVectors(ctx, "m", "1", map[string][]float32{"h": {1.5, -2}}))
		must(t, s.SaveVectors(ctx, "m", "1", map[string][]float32{"h": {1.5, -2}}))
		got, err := s.Vectors(ctx, "m", "1", []string{"h", "other"})
		must(t, err)
		if len(got) != 1 || !slices.Equal(got["h"], []float32{1.5, -2}) {
			t.Fatalf("vectors %v", got)
		}
		for _, key := range [][2]string{{"m", "2"}, {"n", "1"}} {
			got, err := s.Vectors(ctx, key[0], key[1], []string{"h"})
			must(t, err)
			if len(got) != 0 {
				t.Fatalf("%v returned %v", key, got)
			}
		}
	})
}
