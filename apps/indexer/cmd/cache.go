package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/versions"
)

const (
	flushPath = "/api/v1/storage/response-cache/flush"
	// The router refuses a flush without this exact confirmation (v0.5.0).
	flushBody     = `{"confirm":"flush response cache"}`
	flushTimeout  = 10 * time.Second
	flushRetry    = 5 * time.Second
	flushRetryMax = 5 * time.Minute
)

// flusher starts a new cache epoch on every semantic cache router; nil means there are none.
type flusher struct {
	routers []string
	client  *http.Client
}

// newFlusher reads the comma-separated base URLs of SEMANTIC_CACHE_URLS.
func newFlusher(value string) (*flusher, error) {
	if value == "" {
		return nil, nil
	}
	f := &flusher{client: &http.Client{
		Timeout: flushTimeout,
		// A redirect is not a flush.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
	for raw := range strings.SplitSeq(value, ",") {
		base, err := url.Parse(strings.TrimSpace(raw))
		// The value is not repeated in the error: it may hold a password.
		if err != nil || (base.Scheme != "http" && base.Scheme != "https") || base.Host == "" || base.User != nil || base.RawQuery != "" {
			return nil, errors.New("SEMANTIC_CACHE_URLS needs comma-separated http or https base URLs")
		}
		f.routers = append(f.routers, strings.TrimSuffix(base.String(), "/"))
	}
	return f, nil
}

func (f *flusher) post(ctx context.Context, router string) error {
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, router+flushPath, strings.NewReader(flushBody))
	if err != nil {
		return err
	}
	request.Header.Set("Content-Type", "application/json")
	response, err := f.client.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(response.Body, 1<<16))
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("flush %s: status %d", router, response.StatusCode)
	}
	return nil
}

// attempt tries every router and returns those that failed.
func (f *flusher) attempt(ctx context.Context, routers []string) (failed []string, err error) {
	var errs []error
	for _, router := range routers {
		if err := f.post(ctx, router); err != nil {
			failed, errs = append(failed, router), append(errs, err)
		}
	}
	return failed, errors.Join(errs...)
}

func (f *flusher) flush(ctx context.Context) error {
	if f == nil {
		return nil
	}
	_, err := f.attempt(ctx, f.routers)
	return err
}

// untilDone retries the failed routers with a growing delay until all are flushed or ctx ends.
func (f *flusher) untilDone(ctx context.Context, wait time.Duration, log *slog.Logger) {
	routers := f.routers
	for {
		failed, err := f.attempt(ctx, routers)
		if err == nil {
			log.Info("semantic cache flushed")
			return
		}
		if ctx.Err() != nil {
			return
		}
		log.Error("semantic cache not flushed", "error", err)
		routers = failed
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
		wait = min(2*wait, flushRetryMax)
	}
}

// moveAlias runs a switch or rollback and flushes the caches of old answers, also when the alias only may have moved.
func moveAlias(ctx context.Context, f *flusher, move func() error) error {
	moved := move()
	if moved != nil && !errors.Is(moved, versions.ErrMaybeMoved) {
		return moved
	}
	if err := f.flush(ctx); err != nil {
		return errors.Join(moved, fmt.Errorf("the semantic cache was not flushed after the alias moved, repeat with `indexer cache-flush`: %w", err))
	}
	return moved
}

// cacheFlush is the manual repeat of a failed flush.
func cacheFlush(ctx context.Context) error {
	f, err := newFlusher(os.Getenv("SEMANTIC_CACHE_URLS"))
	if err != nil {
		return err
	}
	if f == nil {
		return errors.New("SEMANTIC_CACHE_URLS is required")
	}
	return f.flush(ctx)
}
