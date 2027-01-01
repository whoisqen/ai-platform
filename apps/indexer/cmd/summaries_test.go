package main

import (
	"context"
	"testing"
	"time"
)

func TestSummaryConfig(t *testing.T) {
	for name, c := range map[string]struct {
		env           map[string]string
		enabled, fail bool
	}{
		"unset":         {map[string]string{}, false, false},
		"prune only":    {map[string]string{"QDRANT_SUMMARIES_COLLECTION": "summaries"}, true, false},
		"write":         {map[string]string{"QDRANT_SUMMARIES_COLLECTION": "summaries", "SUMMARY_URL": "http://127.0.0.1", "SUMMARY_MODEL": "chat"}, true, false},
		"no collection": {map[string]string{"SUMMARY_URL": "http://127.0.0.1", "SUMMARY_MODEL": "chat"}, false, true},
		"documents":     {map[string]string{"QDRANT_SUMMARIES_COLLECTION": "documents"}, false, true},
		"no model":      {map[string]string{"QDRANT_SUMMARIES_COLLECTION": "summaries", "SUMMARY_URL": "http://127.0.0.1"}, false, true},
	} {
		got, err := loadSummaryConfig(func(key string) string { return c.env[key] }, "documents")
		if (got != nil) != c.enabled || (err != nil) != c.fail {
			t.Errorf("%s: %v %v", name, got, err)
		}
	}
}

// US2.3: revoked access must leave the summaries within five minutes, even while a write of hours is running.
func TestSummariesArePrunedWhileTheyAreWritten(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	tick, night := make(chan time.Time), make(chan time.Time, 1)
	pruned, writing, release := make(chan struct{}, 10), make(chan struct{}), make(chan struct{})
	done := make(chan struct{})
	go func() {
		defer close(done)
		summaryLoop(ctx, func() { pruned <- struct{}{} }, func() { close(writing); <-release }, tick,
			func() <-chan time.Time { return night })
	}()
	wait := func(c <-chan struct{}, what string) {
		t.Helper()
		select {
		case <-c:
		case <-time.After(5 * time.Second):
			t.Fatal(what)
		}
	}
	wait(pruned, "not pruned at the start")
	night <- time.Now()
	wait(writing, "not written at night")
	select {
	case tick <- time.Now():
	case <-time.After(5 * time.Second):
		t.Error("the loop does not take a tick while writing")
	}
	if !t.Failed() {
		wait(pruned, "not pruned while writing")
	}
	cancel()
	close(release)
	wait(done, "the loop does not stop")
}
