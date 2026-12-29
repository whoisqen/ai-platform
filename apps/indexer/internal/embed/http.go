package embed

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"
)

// ErrBusy means the model is serving other requests; indexing waits.
var ErrBusy = errors.New("embedding model is busy")

// HTTP calls an OpenAI-compatible embeddings endpoint.
type HTTP struct {
	BaseURL, APIKey, ModelName string
	Client                     *http.Client
	Backoff                    time.Duration
}

const attempts = 4

// Embed retries 429 and 503 with a growing pause; errors never include the text or the response body.
func (h *HTTP) Embed(ctx context.Context, texts []string) ([][]float32, error) {
	body, err := json.Marshal(map[string]any{"model": h.ModelName, "input": texts})
	if err != nil {
		return nil, fmt.Errorf("encode embeddings request: %w", err)
	}
	pause := h.Backoff
	if pause <= 0 {
		pause = 2 * time.Second
	}
	for attempt := 1; ; attempt++ {
		vectors, wait, err := h.once(ctx, body, len(texts))
		if !errors.Is(err, ErrBusy) || attempt == attempts {
			return vectors, err
		}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(max(pause, wait)):
		}
		pause *= 2
	}
}

func (h *HTTP) once(ctx context.Context, body []byte, want int) ([][]float32, time.Duration, error) {
	url := strings.TrimRight(h.BaseURL, "/") + "/v1/embeddings"
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(body))
	if err != nil {
		return nil, 0, fmt.Errorf("build embeddings request: %w", err)
	}
	request.Header.Set("Content-Type", "application/json")
	if h.APIKey != "" {
		request.Header.Set("Authorization", "Bearer "+h.APIKey)
	}
	client := h.Client
	if client == nil {
		client = &http.Client{Timeout: 2 * time.Minute}
	}
	response, err := client.Do(request)
	if err != nil {
		return nil, 0, fmt.Errorf("call embeddings: %w", err)
	}
	defer response.Body.Close()
	switch response.StatusCode {
	case http.StatusOK:
	case http.StatusTooManyRequests, http.StatusServiceUnavailable:
		seconds, _ := strconv.Atoi(response.Header.Get("Retry-After"))
		return nil, min(time.Duration(seconds)*time.Second, time.Minute), ErrBusy
	default:
		return nil, 0, fmt.Errorf("embeddings returned status %d", response.StatusCode)
	}
	var reply struct {
		Data []struct {
			Index     int       `json:"index"`
			Embedding []float32 `json:"embedding"`
		} `json:"data"`
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 64<<20)).Decode(&reply); err != nil {
		return nil, 0, errors.New("embeddings response is not valid JSON")
	}
	vectors := make([][]float32, want)
	for _, item := range reply.Data {
		if item.Index < 0 || item.Index >= want || len(item.Embedding) == 0 {
			return nil, 0, errors.New("embeddings response has a bad item")
		}
		vectors[item.Index] = item.Embedding
	}
	for _, v := range vectors {
		if v == nil {
			return nil, 0, errors.New("embeddings response has missing vectors")
		}
	}
	return vectors, 0, nil
}
