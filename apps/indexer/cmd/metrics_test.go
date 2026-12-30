package main

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func scrape(m *metrics) (int, string) {
	response := httptest.NewRecorder()
	m.ServeHTTP(response, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	return response.Code, response.Body.String()
}

func TestMetrics(t *testing.T) {
	now := time.Date(2026, 12, 30, 12, 0, 0, 0, time.UTC)
	var queued time.Duration
	var failing error
	m := newMetrics(func(context.Context) (time.Duration, error) { return queued, failing }, func() time.Time { return now }, []string{"docs", "api"})
	now = now.Add(time.Minute)
	m.polled("docs")
	// The source that was never listed counts from the start.
	code, body := scrape(m)
	if code != http.StatusOK || !strings.Contains(body, "\nindexer_lag_seconds 60\n") {
		t.Fatalf("%d %q", code, body)
	}
	if strings.Contains(body, "mismatch") {
		t.Errorf("a ratio is reported before any reconciliation: %q", body)
	}
	m.polled("api")
	queued = 20 * time.Minute
	m.reconciled(0.25)
	_, body = scrape(m)
	for _, want := range []string{"\nindexer_lag_seconds 1200\n", "\nindexer_reconcile_mismatch_ratio 0.25\n"} {
		if !strings.Contains(body, want) {
			t.Errorf("missing %q in %q", want, body)
		}
	}
	failing = errors.New("down")
	if code, _ := scrape(m); code != http.StatusServiceUnavailable {
		t.Errorf("unknown queue answered %d", code)
	}
}
