package search

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"slices"
	"strings"
)

var errMissing = errors.New("not found")

const maxReply = 16 << 20

// post sends one JSON request; errors never include the query, the documents or the response body.
func (s *Searcher) post(ctx context.Context, base, path string, headers map[string]string, body, reply any) error {
	data, err := json.Marshal(body)
	if err != nil {
		return fmt.Errorf("encode request: %w", err)
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, strings.TrimRight(base, "/")+path, bytes.NewReader(data))
	if err != nil {
		return errors.New("build request: invalid address")
	}
	request.Header.Set("Content-Type", "application/json")
	for name, value := range headers {
		request.Header.Set(name, value)
	}
	response, err := s.client.Do(request)
	if err != nil {
		return fmt.Errorf("call %s: %w", path, err)
	}
	defer response.Body.Close()
	switch {
	case response.StatusCode == http.StatusNotFound:
		return errMissing
	case response.StatusCode != http.StatusOK:
		return fmt.Errorf("call %s: status %d", path, response.StatusCode)
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, maxReply)).Decode(reply); err != nil {
		return fmt.Errorf("call %s: response is not valid JSON", path)
	}
	return nil
}

func bearerHeader(key string) map[string]string {
	if key == "" {
		return nil
	}
	return map[string]string{"Authorization": "Bearer " + key}
}

func (s *Searcher) embed(ctx context.Context, query string) ([]float32, error) {
	ctx, cancel := context.WithTimeout(ctx, modelTimeout)
	defer cancel()
	var reply struct {
		Data []struct {
			Embedding []float32 `json:"embedding"`
		} `json:"data"`
	}
	body := map[string]any{"model": s.model, "input": []string{query}}
	if err := s.post(ctx, s.embeddingsURL, "/v1/embeddings", bearerHeader(s.embeddingsKey), body, &reply); err != nil {
		return nil, err
	}
	if len(reply.Data) != 1 || len(reply.Data[0].Embedding) == 0 {
		return nil, errors.New("embeddings response has no vector")
	}
	return reply.Data[0].Embedding, nil
}

// rerank orders permitted fragments by the reranker score.
func (s *Searcher) rerank(ctx context.Context, query string, found []payload) ([]payload, error) {
	ctx, cancel := context.WithTimeout(ctx, modelTimeout)
	defer cancel()
	documents := make([]string, len(found))
	for i, p := range found {
		documents[i] = strings.TrimSpace(p.Heading + "\n" + p.Text)
	}
	var reply struct {
		Results []struct {
			Index int     `json:"index"`
			Score float64 `json:"relevance_score"`
		} `json:"results"`
	}
	body := map[string]any{"model": s.rerankModel, "query": query, "documents": documents}
	if err := s.post(ctx, s.rerankURL, "/v1/rerank", bearerHeader(s.rerankKey), body, &reply); err != nil {
		return nil, err
	}
	scores := map[int]float64{}
	for _, r := range reply.Results {
		if r.Index < 0 || r.Index >= len(found) {
			return nil, errors.New("rerank response has a bad index")
		}
		scores[r.Index] = r.Score
	}
	if len(scores) != len(found) {
		return nil, errors.New("rerank response is incomplete")
	}
	order := make([]int, len(found))
	for i := range order {
		order[i] = i
	}
	slices.SortStableFunc(order, func(a, b int) int { return cmp.Compare(scores[b], scores[a]) })
	ranked := make([]payload, len(found))
	for i, n := range order {
		ranked[i] = found[n]
	}
	return ranked, nil
}
