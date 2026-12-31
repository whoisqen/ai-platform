package versions

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/embed"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/lexical"
)

// Qdrant moves aliases and searches collections the way search does.
type Qdrant struct {
	URL, APIKey                  string
	EmbeddingsURL, EmbeddingsKey string
	Client                       *http.Client
}

func (q *Qdrant) call(ctx context.Context, method, path string, body, reply any) error {
	data, err := json.Marshal(body)
	if err != nil {
		return fmt.Errorf("encode request: %w", err)
	}
	request, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(q.URL, "/")+path, bytes.NewReader(data))
	if err != nil {
		return errors.New("build request: invalid address")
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
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("qdrant returned status %d", response.StatusCode)
	}
	if reply == nil {
		return nil
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 16<<20)).Decode(reply); err != nil {
		return errors.New("qdrant response is not valid JSON")
	}
	return nil
}

// Target returns the collection behind the alias, or nothing.
func (q *Qdrant) Target(ctx context.Context, alias string) (string, error) {
	var reply struct {
		Result struct {
			Aliases []struct {
				Alias      string `json:"alias_name"`
				Collection string `json:"collection_name"`
			} `json:"aliases"`
		} `json:"result"`
	}
	if err := q.call(ctx, http.MethodGet, "/aliases", nil, &reply); err != nil {
		return "", fmt.Errorf("list aliases: %w", err)
	}
	for _, a := range reply.Result.Aliases {
		if a.Alias == alias {
			return a.Collection, nil
		}
	}
	return "", nil
}

// Switch replaces the alias in one atomic request, so search always finds a collection.
func (q *Qdrant) Switch(ctx context.Context, alias, collection string) error {
	current, err := q.Target(ctx, alias)
	if err != nil {
		return err
	}
	var actions []any
	if current != "" {
		actions = append(actions, map[string]any{"delete_alias": map[string]any{"alias_name": alias}})
	}
	actions = append(actions, map[string]any{"create_alias": map[string]any{"alias_name": alias, "collection_name": collection}})
	if err := q.call(ctx, http.MethodPost, "/collections/aliases", map[string]any{"actions": actions}, nil); err != nil {
		return fmt.Errorf("switch alias: %w", err)
	}
	return nil
}

// Rights joins the groups of every chunk of each document.
func (q *Qdrant) Rights(ctx context.Context, collection string) (map[string][]string, error) {
	store := &index.Qdrant{URL: q.URL, APIKey: q.APIKey, Collection: url.PathEscape(collection), Client: q.Client}
	points, err := store.Scan(ctx)
	if err != nil {
		return nil, fmt.Errorf("read rights of %s: %w", collection, err)
	}
	rights := map[string][]string{}
	for _, p := range points {
		rights[p.DocID] = append(rights[p.DocID], p.Groups...)
	}
	return rights, nil
}

type pointsReply struct {
	Result struct {
		Points []struct {
			Payload struct {
				Source string `json:"source"`
				Path   string `json:"path"`
				Model  string `json:"model"`
			} `json:"payload"`
		} `json:"points"`
	} `json:"result"`
}

// Find runs the hybrid query with the model the collection was built with; a missing model is an error.
func (q *Qdrant) Find(ctx context.Context, collection, text string, groups []string, limit int) ([]Document, error) {
	if len(groups) == 0 {
		return nil, errors.New("a control question needs groups")
	}
	base := "/collections/" + url.PathEscape(collection) + "/points/"
	var sample pointsReply
	if err := q.call(ctx, http.MethodPost, base+"scroll", map[string]any{"limit": 1, "with_payload": true}, &sample); err != nil {
		return nil, err
	}
	if len(sample.Result.Points) == 0 {
		return nil, nil
	}
	model := &embed.HTTP{BaseURL: q.EmbeddingsURL, APIKey: q.EmbeddingsKey, ModelName: sample.Result.Points[0].Payload.Model}
	vectors, err := model.Embed(ctx, []string{text})
	if err != nil {
		return nil, fmt.Errorf("embed question: %w", err)
	}
	if len(vectors) != 1 {
		return nil, errors.New("the model returned no vector")
	}
	filter := map[string]any{"must": []any{map[string]any{"key": "groups", "match": map[string]any{"any": groups}}}}
	words := lexical.Vector(text)
	const candidates = 40
	body := map[string]any{
		"prefetch": []any{
			map[string]any{"query": vectors[0], "using": "dense", "limit": candidates, "filter": filter},
			map[string]any{"query": words, "using": "text", "limit": candidates, "filter": filter},
		},
		"query": map[string]any{"fusion": "rrf"}, "filter": filter, "limit": limit, "with_payload": true,
	}
	var reply pointsReply
	if err := q.call(ctx, http.MethodPost, base+"query", body, &reply); err != nil {
		return nil, err
	}
	var found []Document
	for _, p := range reply.Result.Points {
		found = append(found, Document{Source: p.Payload.Source, Path: p.Payload.Path})
	}
	return found, nil
}
