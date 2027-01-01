// Package search finds document fragments that the employee's groups may read.
package search

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/release"
)

const (
	defaultLimit = 5
	maxLimit     = 20
	candidates   = 40
	maxQuery     = 4000
	modelTimeout = 3 * time.Second

	modeHybrid   = "hybrid"
	modeKeywords = "keywords"
)

var (
	errUnavailable = errors.New("unavailable")
	errQuery       = errors.New("invalid_query")
)

// Config points at the index and the models; an empty QdrantURL makes search unavailable.
type Config struct {
	QdrantURL, QdrantKey, Collection                                 string
	EmbeddingsURL, EmbeddingsKey, EmbeddingsModel, EmbeddingsVersion string
	RerankURL, RerankKey, RerankModel                                string
	// Uploads is the temporary collection of chat uploads; empty leaves it out.
	Uploads string
	// Summaries is the collection of nightly summaries; empty leaves it out.
	Summaries string
	// CandidateCollection is the index in canary; CanaryShare is its percent of conversations: empty, 0, 10 or 100.
	CandidateCollection, CanaryShare string
	// Links is a JSON object: source name to the base URL of its documents.
	Links string
}

// Searcher queries the chunks written by the indexer.
type Searcher struct {
	qdrantURL, qdrantKey, collection             string
	uploads, summaries                           string
	embeddingsURL, embeddingsKey, model, version string
	rerankURL, rerankKey, rerankModel            string
	candidate                                    string
	share                                        int
	links                                        map[string]*url.URL
	client                                       *http.Client
}

// New checks the configuration.
func New(c Config) (*Searcher, error) {
	if c.EmbeddingsURL != "" && (c.EmbeddingsModel == "" || c.EmbeddingsVersion == "") {
		return nil, errors.New("an embeddings URL needs the model name and version")
	}
	if c.RerankURL != "" && c.RerankModel == "" {
		return nil, errors.New("a rerank URL needs the model name")
	}
	if c.Collection == "" {
		c.Collection = "documents"
	}
	if c.Uploads == c.Collection {
		return nil, errors.New("uploads need a collection of their own")
	}
	if c.Summaries != "" && (c.Summaries == c.Collection || c.Summaries == c.Uploads) {
		return nil, errors.New("summaries need a collection of their own")
	}
	share := 0
	if c.CanaryShare != "" {
		var err error
		if share, err = strconv.Atoi(c.CanaryShare); err != nil || share != 0 && share != 10 && share != 100 {
			return nil, fmt.Errorf("canary share %q is not one of 0, 10, 100", c.CanaryShare)
		}
	}
	if share != 0 && c.CandidateCollection == "" {
		return nil, errors.New("a canary share needs the candidate collection")
	}
	s := &Searcher{
		candidate: c.CandidateCollection, share: share,
		uploads: c.Uploads, summaries: c.Summaries, qdrantURL: c.QdrantURL, qdrantKey: c.QdrantKey, collection: c.Collection,
		embeddingsURL: c.EmbeddingsURL, embeddingsKey: c.EmbeddingsKey, model: c.EmbeddingsModel, version: c.EmbeddingsVersion,
		rerankURL: c.RerankURL, rerankKey: c.RerankKey, rerankModel: c.RerankModel,
		links: map[string]*url.URL{}, client: &http.Client{Timeout: 10 * time.Second},
	}
	if c.Links == "" {
		return s, nil
	}
	var links map[string]string
	if err := json.Unmarshal([]byte(c.Links), &links); err != nil {
		return nil, fmt.Errorf("parse links: %w", err)
	}
	for source, base := range links {
		parsed, err := url.Parse(base)
		if err != nil || parsed.Host == "" || parsed.Scheme != "https" && parsed.Scheme != "http" {
			return nil, fmt.Errorf("link of source %q is not an http address", source)
		}
		s.links[source] = parsed
	}
	return s, nil
}

// forConversation returns the searcher of the index that serves this conversation.
func (s *Searcher) forConversation(id string) *Searcher {
	chosen := *s
	chosen.collection = release.Pick(id, s.share, s.collection, s.candidate)
	return &chosen
}

// payload is the part of the indexer's chunk payload that search reads.
type payload struct {
	Source       string    `json:"source"`
	Path         string    `json:"path"`
	Heading      string    `json:"heading"`
	Text         string    `json:"text"`
	Groups       []string  `json:"groups"`
	ModifiedAt   time.Time `json:"modified_at"`
	Stale        bool      `json:"stale"`
	Model        string    `json:"model"`
	ModelVersion string    `json:"model_version"`
	Uploader     string    `json:"uploader,omitempty"`
	ExpiresAt    int64     `json:"expires_at,omitempty"`
}

// Fragment is one found piece of a document with its source.
type Fragment struct {
	Text    string `json:"text"`
	Heading string `json:"heading,omitempty"`
	Source  string `json:"source"`
	Path    string `json:"path"`
	Date    string `json:"date"`
	Link    string `json:"link,omitempty"`
	Stale   bool   `json:"stale,omitempty"`
}

// Response lists fragments, best first; Mode says whether meaning or only words were searched.
type Response struct {
	Mode      string     `json:"mode"`
	Fragments []Fragment `json:"fragments"`
}

func match(key string, value any) map[string]any {
	return map[string]any{"key": key, "match": value}
}

func filter(conditions ...map[string]any) map[string]any {
	return map[string]any{"must": conditions}
}

// scope is one collection with the condition that limits it to the caller.
type scope struct {
	collection string
	must       []map[string]any
	permits    func(payload) bool
}

// scopes are built from the verified token only; the first one holds the company documents.
func (s *Searcher) scopes(subject string, groups []string) []scope {
	inGroups := func(p payload) bool {
		return slices.ContainsFunc(p.Groups, func(g string) bool { return slices.Contains(groups, g) })
	}
	out := []scope{{s.collection, []map[string]any{match("groups", map[string]any{"any": groups})}, inGroups}}
	if s.summaries != "" {
		out = append(out, scope{s.summaries, out[0].must, inGroups})
	}
	if s.uploads != "" && subject != "" {
		now := time.Now().Unix()
		out = append(out, scope{s.uploads, []map[string]any{
			match("uploader", map[string]any{"value": subject}),
			{"key": "expires_at", "range": map[string]any{"gt": now}},
		}, func(p payload) bool { return p.Uploader == subject && p.ExpiresAt > now }})
	}
	return out
}

// query returns the candidates of one scope; its condition filters every branch.
func (s *Searcher) query(ctx context.Context, in scope, text string, dense []float32) ([]payload, error) {
	allowed := filter(in.must...)
	words := vector(text)
	body := map[string]any{"query": words, "using": "text", "filter": allowed, "limit": candidates, "with_payload": true}
	if dense != nil {
		// Vectors of another model or version are not comparable; their words still are.
		sameModel := append(slices.Clone(in.must),
			match("model", map[string]any{"value": s.model}), match("model_version", map[string]any{"value": s.version}))
		body = map[string]any{
			"prefetch": []map[string]any{
				{"query": dense, "using": "dense", "limit": candidates, "filter": filter(sameModel...)},
				{"query": words, "using": "text", "limit": candidates, "filter": allowed},
			},
			"query": map[string]any{"fusion": "rrf"}, "filter": allowed, "limit": candidates, "with_payload": true,
		}
	}
	var headers map[string]string
	if s.qdrantKey != "" {
		headers = map[string]string{"api-key": s.qdrantKey}
	}
	var reply struct {
		Result struct {
			Points []struct {
				Payload payload `json:"payload"`
			} `json:"points"`
		} `json:"result"`
	}
	err := s.post(ctx, s.qdrantURL, "/collections/"+url.PathEscape(in.collection)+"/points/query", headers, body, &reply)
	// Nothing is indexed until the indexer creates the collection.
	if errors.Is(err, errMissing) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var found []payload
	for _, point := range reply.Result.Points {
		// Checked again so that a fault in the store cannot reach the answer or the reranker.
		if in.permits(point.Payload) {
			found = append(found, point.Payload)
		}
	}
	return found, nil
}

// collect asks every scope and takes their results in turn; only the company documents are required.
func (s *Searcher) collect(ctx context.Context, scopes []scope, text string, dense []float32) ([]payload, error) {
	var lists [][]payload
	for i, in := range scopes {
		found, err := s.query(ctx, in, text, dense)
		if err != nil {
			if i == 0 {
				return nil, err
			}
			slog.Warn("collection left out", "collection", in.collection, "error", err)
		}
		lists = append(lists, found)
	}
	var out []payload
	for n, more := 0, true; more; n++ {
		more = false
		for _, list := range lists {
			if n < len(list) {
				out, more = append(out, list[n]), true
			}
		}
	}
	return out, nil
}

// Search returns up to limit fragments; without the embedding model or the reranker it searches by words.
func (s *Searcher) Search(ctx context.Context, subject string, groups []string, text string, limit int) (Response, error) {
	text = strings.TrimSpace(text)
	if text == "" || len(text) > maxQuery {
		return Response{}, errQuery
	}
	if s.qdrantURL == "" || len(groups) == 0 {
		return Response{}, errUnavailable
	}
	if limit <= 0 {
		limit = defaultLimit
	}
	limit = min(limit, maxLimit)

	scopes := s.scopes(subject, groups)
	mode, found, err := s.hybrid(ctx, scopes, text)
	if err != nil {
		slog.Warn("searching by words", "reason", err)
		mode = modeKeywords
		found, err = s.collect(ctx, scopes, text, nil)
		if err != nil {
			slog.Error("index unavailable", "error", err)
			return Response{}, errUnavailable
		}
	}
	response := Response{Mode: mode, Fragments: []Fragment{}}
	for _, p := range found[:min(limit, len(found))] {
		response.Fragments = append(response.Fragments, Fragment{
			Text: p.Text, Heading: p.Heading, Source: p.Source, Path: p.Path,
			Date: p.ModifiedAt.UTC().Format(time.DateOnly), Link: s.link(p), Stale: p.Stale,
		})
	}
	return response, nil
}

func (s *Searcher) hybrid(ctx context.Context, scopes []scope, text string) (string, []payload, error) {
	if s.embeddingsURL == "" || s.rerankURL == "" {
		return "", nil, errors.New("embedding model or reranker is not configured")
	}
	dense, err := s.embed(ctx, text)
	if err != nil {
		return "", nil, err
	}
	found, err := s.collect(ctx, scopes, text, dense)
	if err != nil || len(found) == 0 {
		return modeHybrid, nil, err
	}
	ranked, err := s.rerank(ctx, text, found)
	return modeHybrid, ranked, err
}

func (s *Searcher) link(p payload) string {
	base, ok := s.links[p.Source]
	if !ok {
		return ""
	}
	return base.JoinPath(strings.Split(p.Path, "/")...).String()
}
