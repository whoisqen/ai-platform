package main

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/versions"
)

// router answers a flush with 500 for the first failures calls and counts every call.
func router(t *testing.T, failures int32) (string, *atomic.Int32) {
	t.Helper()
	calls := &atomic.Int32{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		if r.Method != http.MethodPost || r.URL.Path != "/api/v1/storage/response-cache/flush" ||
			r.Header.Get("Content-Type") != "application/json" || string(body) != `{"confirm":"flush response cache"}` {
			t.Errorf("unexpected request %s %s %q", r.Method, r.URL.Path, body)
		}
		if calls.Add(1) <= failures {
			http.Error(w, "secret body", http.StatusInternalServerError)
		}
	}))
	t.Cleanup(server.Close)
	return server.URL, calls
}

func flusherFor(t *testing.T, urls ...string) *flusher {
	t.Helper()
	f, err := newFlusher(strings.Join(urls, ","))
	if err != nil {
		t.Fatal(err)
	}
	return f
}

func TestFlushReachesEveryRouter(t *testing.T) {
	broken, brokenCalls := router(t, 100)
	working, workingCalls := router(t, 0)
	err := flusherFor(t, broken, " "+working+"/").flush(context.Background())
	if err == nil || !strings.Contains(err.Error(), broken) || strings.Contains(err.Error(), working) {
		t.Fatalf("the error must name only the failed router: %v", err)
	}
	if strings.Contains(err.Error(), "secret body") {
		t.Errorf("the response body is in the error: %v", err)
	}
	if brokenCalls.Load() != 1 || workingCalls.Load() != 1 {
		t.Errorf("calls %d and %d, want one each", brokenCalls.Load(), workingCalls.Load())
	}
}

func TestFlusherSettings(t *testing.T) {
	f, err := newFlusher("")
	if err != nil || f != nil {
		t.Fatalf("unset means no event: %v %v", f, err)
	}
	if err := f.flush(context.Background()); err != nil {
		t.Errorf("an unset flusher failed: %v", err)
	}
	for _, value := range []string{"router:8080", "ftp://router", "http://", "http://user:pw@router:8080", "http://router:8080,", "http://router/?a=1"} {
		if _, err := newFlusher(value); err == nil {
			t.Errorf("%q was accepted", value)
		}
	}
}

func TestAliasMoveEmitsTheEvent(t *testing.T) {
	url, calls := router(t, 0)
	if err := moveAlias(context.Background(), flusherFor(t, url), func() error { return nil }); err != nil || calls.Load() != 1 {
		t.Fatalf("after a move: %v, %d calls", err, calls.Load())
	}
	refused := errors.New("refused")
	if err := moveAlias(context.Background(), flusherFor(t, url), func() error { return refused }); !errors.Is(err, refused) || calls.Load() != 1 {
		t.Errorf("a refused move must not flush: %v, %d calls", err, calls.Load())
	}
	uncertain := errors.Join(versions.ErrMaybeMoved, refused)
	if err := moveAlias(context.Background(), flusherFor(t, url), func() error { return uncertain }); !errors.Is(err, refused) || calls.Load() != 2 {
		t.Errorf("a move that may have happened must flush and keep its error: %v, %d calls", err, calls.Load())
	}
	broken, _ := router(t, 100)
	err := moveAlias(context.Background(), flusherFor(t, broken), func() error { return nil })
	if err == nil || !strings.Contains(err.Error(), "alias moved") || !strings.Contains(err.Error(), "indexer cache-flush") {
		t.Errorf("a failed flush must say how to repeat it: %v", err)
	}
}

func TestStartFlushRetriesOnlyFailedRouters(t *testing.T) {
	flaky, flakyCalls := router(t, 2)
	working, workingCalls := router(t, 0)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	flusherFor(t, flaky, working).untilDone(ctx, time.Millisecond, slog.New(slog.DiscardHandler))
	if ctx.Err() != nil || flakyCalls.Load() != 3 || workingCalls.Load() != 1 {
		t.Errorf("calls %d and %d, want 3 and 1: %v", flakyCalls.Load(), workingCalls.Load(), ctx.Err())
	}
}

func TestStartFlushStopsWithTheIndexer(t *testing.T) {
	broken, _ := router(t, 1<<30)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	f := flusherFor(t, broken)
	go func() {
		defer close(done)
		f.untilDone(ctx, time.Hour, slog.New(slog.DiscardHandler))
	}()
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the retry loop did not stop")
	}
}

func TestCacheFlushNeedsRouters(t *testing.T) {
	t.Setenv("SEMANTIC_CACHE_URLS", "")
	if err := cacheFlush(context.Background()); err == nil {
		t.Error("the command succeeded without routers")
	}
	url, calls := router(t, 0)
	t.Setenv("SEMANTIC_CACHE_URLS", url)
	if err := cacheFlush(context.Background()); err != nil || calls.Load() != 1 {
		t.Errorf("%v, %d calls", err, calls.Load())
	}
}
