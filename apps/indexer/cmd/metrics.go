package main

import (
	"context"
	"fmt"
	"maps"
	"net/http"
	"slices"
	"sync"
	"time"
)

// metrics serves the two values the index alerts read, in the Prometheus text format.
type metrics struct {
	queued func(context.Context) (time.Duration, error)
	now    func() time.Time

	mu     sync.Mutex
	listed map[string]time.Time
	ratio  *float64
}

func newMetrics(queued func(context.Context) (time.Duration, error), now func() time.Time, sources []string) *metrics {
	m := &metrics{queued: queued, now: now, listed: map[string]time.Time{}}
	for _, name := range sources {
		m.listed[name] = now()
	}
	return m
}

func (m *metrics) polled(source string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.listed[source] = m.now()
}

func (m *metrics) reconciled(ratio float64) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.ratio = &ratio
}

func (m *metrics) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	lag, err := m.queued(r.Context())
	if err != nil {
		// A failed scrape shows as down, which is better than a lag of zero.
		http.Error(w, "queue unavailable", http.StatusServiceUnavailable)
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	// An unreachable source queues nothing, so its age counts too.
	if len(m.listed) > 0 {
		oldest := slices.MinFunc(slices.Collect(maps.Values(m.listed)), time.Time.Compare)
		lag = max(lag, m.now().Sub(oldest))
	}
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	_, _ = fmt.Fprintf(w, "# TYPE indexer_lag_seconds gauge\nindexer_lag_seconds %d\n", int(lag.Seconds()))
	if m.ratio != nil {
		_, _ = fmt.Fprintf(w, "# TYPE indexer_reconcile_mismatch_ratio gauge\nindexer_reconcile_mismatch_ratio %g\n", *m.ratio)
	}
}
