package index

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"sync/atomic"
	"time"
)

// Qdrant talks to one collection over the REST API.
type Qdrant struct {
	URL, APIKey, Collection string
	Client                  *http.Client
	ready                   atomic.Bool
}

var errMissing = errors.New("not found")

const batchSize = 128

// Upsert creates the collection on first use.
func (q *Qdrant) Upsert(ctx context.Context, points []Point) error {
	if len(points) == 0 {
		return nil
	}
	if err := q.ensure(ctx, len(points[0].Vector)); err != nil {
		return err
	}
	for start := 0; start < len(points); start += batchSize {
		batch := points[start:min(start+batchSize, len(points))]
		if err := q.call(ctx, http.MethodPut, "/points?wait=true", map[string]any{"points": batch}); err != nil {
			return fmt.Errorf("upsert points: %w", err)
		}
	}
	return nil
}

func documentFilter(docID string) map[string]any {
	return map[string]any{"must": []any{map[string]any{"key": "doc_id", "match": map[string]any{"value": docID}}}}
}

// DeleteExcept removes outdated chunks.
func (q *Qdrant) DeleteExcept(ctx context.Context, docID string, keep []string) error {
	filter := documentFilter(docID)
	if len(keep) > 0 {
		filter["must_not"] = []any{map[string]any{"has_id": keep}}
	}
	err := q.call(ctx, http.MethodPost, "/points/delete?wait=true", map[string]any{"filter": filter})
	if err != nil && !errors.Is(err, errMissing) {
		return fmt.Errorf("delete points: %w", err)
	}
	return nil
}

// SetGroups replaces the access groups of every chunk of the document.
func (q *Qdrant) SetGroups(ctx context.Context, docID string, groups []string) error {
	body := map[string]any{"payload": map[string]any{"groups": groups}, "filter": documentFilter(docID)}
	err := q.call(ctx, http.MethodPost, "/points/payload?wait=true", body)
	if err != nil && !errors.Is(err, errMissing) {
		return fmt.Errorf("set groups: %w", err)
	}
	return nil
}

func (q *Qdrant) ensure(ctx context.Context, size int) error {
	if q.ready.Load() {
		return nil
	}
	err := q.call(ctx, http.MethodGet, "", nil)
	if errors.Is(err, errMissing) {
		err = q.call(ctx, http.MethodPut, "", map[string]any{
			"vectors":        map[string]any{denseVector: map[string]any{"size": size, "distance": "Cosine"}},
			"sparse_vectors": map[string]any{sparseVector: map[string]any{"modifier": "idf"}},
		})
	}
	if err != nil {
		return fmt.Errorf("prepare collection: %w", err)
	}
	// Creating an existing payload index is harmless, so a half-created collection heals.
	for _, field := range []string{"doc_id", "groups"} {
		if err := q.call(ctx, http.MethodPut, "/index?wait=true", map[string]any{"field_name": field, "field_schema": "keyword"}); err != nil {
			return fmt.Errorf("index field %s: %w", field, err)
		}
	}
	q.ready.Store(true)
	return nil
}

func (q *Qdrant) call(ctx context.Context, method, path string, body any) error {
	var reader io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return fmt.Errorf("encode request: %w", err)
		}
		reader = bytes.NewReader(data)
	}
	url := strings.TrimRight(q.URL, "/") + "/collections/" + q.Collection + path
	request, err := http.NewRequestWithContext(ctx, method, url, reader)
	if err != nil {
		return fmt.Errorf("build request: %w", err)
	}
	request.Header.Set("Content-Type", "application/json")
	if q.APIKey != "" {
		request.Header.Set("api-key", q.APIKey)
	}
	client := q.Client
	if client == nil {
		client = &http.Client{Timeout: time.Minute}
	}
	response, err := client.Do(request)
	if err != nil {
		return fmt.Errorf("call qdrant: %w", err)
	}
	defer response.Body.Close()
	_, _ = io.Copy(io.Discard, response.Body)
	switch {
	case response.StatusCode == http.StatusNotFound:
		return errMissing
	case response.StatusCode >= 300:
		return fmt.Errorf("qdrant returned status %d", response.StatusCode)
	}
	return nil
}
