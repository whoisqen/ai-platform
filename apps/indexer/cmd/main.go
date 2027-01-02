// Command indexer keeps the search index in step with document sources.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/connectors"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/embed"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/graph"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/pipeline"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/reconcile"
)

const (
	pollEvery = 2 * time.Minute
	idle      = 2 * time.Second
	// Reconciliation starts at this hour, UTC.
	nightHour = 2
	// Long enough for a first clone.
	graphTimeout = 10 * time.Minute
)

// Groups from specs/003-identity-security/contracts/groups.md.
var knownGroups = []string{"developers", "product", "support", "sales", "marketing", "hr", "accounting", "management", "gpu-operators", "platform-admins"}

var sourceName = regexp.MustCompile(`^[a-z0-9][a-z0-9-]*$`)

type sourceConfig struct {
	Name       string              `json:"name"`
	Type       string              `json:"type"`
	Root       string              `json:"root"`
	URL        string              `json:"url"`
	Branch     string              `json:"branch"`
	Groups     []string            `json:"groups"`
	PathGroups map[string][]string `json:"path_groups"`
	Owner      string              `json:"owner"`
	Space      string              `json:"space"`
	Project    string              `json:"project"`
	// TokenEnv and UserEnv name environment variables, so no secret is in the file.
	TokenEnv string `json:"token_env"`
	UserEnv  string `json:"user_env"`
	// Service marks the code of one service, Records marks CRM, helpdesk or Jira exports; both build the graph.
	Service string `json:"service"`
	Records bool   `json:"records"`
}

var (
	spaceID    = regexp.MustCompile(`^[0-9]+$`)
	projectKey = regexp.MustCompile(`^[A-Z][A-Z0-9_]*$`)
)

// remote builds a connector of a system reached over HTTP.
func remote(c sourceConfig) (connectors.Connector, error) {
	// Their paths are record ids, so access is set for the whole source.
	if len(c.Groups) == 0 {
		return nil, errors.New("needs groups; path_groups do not apply")
	}
	if err := connectors.CheckBaseURL(c.URL); err != nil {
		return nil, err
	}
	api := connectors.API{BaseURL: c.URL, Token: os.Getenv(c.TokenEnv)}
	if api.Token == "" {
		return nil, errors.New("needs token_env naming a set variable")
	}
	if c.UserEnv != "" {
		if api.User = os.Getenv(c.UserEnv); api.User == "" {
			return nil, errors.New("user_env names an unset variable")
		}
	}
	switch {
	case c.Type == "confluence" && spaceID.MatchString(c.Space):
		return &connectors.Confluence{API: api, Space: c.Space}, nil
	case c.Type == "jira" && projectKey.MatchString(c.Project):
		return &connectors.Jira{API: api, Project: c.Project}, nil
	case c.Type == "crm" || c.Type == "helpdesk":
		return &connectors.Records{API: api}, nil
	}
	return nil, errors.New("confluence needs a numeric space and jira a project key")
}

func loadSources(file, cacheDir string) ([]pipeline.Source, error) {
	sources, _, err := loadConfig(file, cacheDir)
	return sources, err
}

// loadConfig returns the sources of the search index and, among them, those that build the graph.
func loadConfig(file, cacheDir string) ([]pipeline.Source, []graph.Source, error) {
	handle, err := os.Open(file)
	if err != nil {
		return nil, nil, fmt.Errorf("open source configuration: %w", err)
	}
	defer handle.Close()
	var config struct {
		Sources []sourceConfig `json:"sources"`
	}
	decoder := json.NewDecoder(handle)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&config); err != nil {
		return nil, nil, fmt.Errorf("parse source configuration: %w", err)
	}
	// An empty list would purge the whole index.
	if len(config.Sources) == 0 {
		return nil, nil, errors.New("no sources configured")
	}
	var sources []pipeline.Source
	var graphs []graph.Source
	seen := map[string]bool{}
	for _, c := range config.Sources {
		if !sourceName.MatchString(c.Name) || seen[c.Name] {
			return nil, nil, fmt.Errorf("source name %q is invalid or repeated", c.Name)
		}
		seen[c.Name] = true
		// With both, a mistyped prefix would silently fall back to the default groups.
		if len(c.Groups) > 0 && len(c.PathGroups) > 0 {
			return nil, nil, fmt.Errorf("source %s: set groups or path_groups, not both", c.Name)
		}
		all := slices.Clone(c.Groups)
		for prefix, groups := range c.PathGroups {
			// Without the slash "support" would also match "support-private/".
			if dir, ok := strings.CutSuffix(prefix, "/"); !ok || dir == "." || !fs.ValidPath(dir) {
				return nil, nil, fmt.Errorf("source %s: path_groups key %q must be a relative directory ending with /", c.Name, prefix)
			}
			all = append(all, groups...)
		}
		for _, group := range all {
			if !slices.Contains(knownGroups, group) {
				return nil, nil, fmt.Errorf("source %s: unknown group %q", c.Name, group)
			}
		}
		source := pipeline.Source{Name: c.Name, Groups: c.Groups, PathGroups: c.PathGroups, Owner: c.Owner}
		switch {
		case c.Type == "confluence" || c.Type == "jira" || c.Type == "crm" || c.Type == "helpdesk":
			connector, err := remote(c)
			if err != nil {
				return nil, nil, fmt.Errorf("source %s: %w", c.Name, err)
			}
			source.Connector, source.Tickets = connector, c.Type == "helpdesk"
		case c.Type == "files" && c.Root != "":
			source.Connector = &connectors.Files{Root: c.Root}
		case c.Type == "git" && c.URL != "" && c.Branch != "":
			source.Connector = &connectors.Git{URL: c.URL, Branch: c.Branch, Dir: filepath.Join(cacheDir, c.Name+".git")}
		default:
			return nil, nil, fmt.Errorf("source %s: needs type files with root, git with url and branch, or confluence, jira, crm or helpdesk", c.Name)
		}
		sources = append(sources, source)
		built, ok, err := graphSource(c, cacheDir)
		if err != nil {
			return nil, nil, err
		}
		if ok {
			graphs = append(graphs, built)
		}
	}
	return sources, graphs, nil
}

// graphSource validates the graph fields; its own connector also reads code and exports.
func graphSource(c sourceConfig, cacheDir string) (graph.Source, bool, error) {
	if c.Service == "" && !c.Records {
		return graph.Source{}, false, nil
	}
	switch {
	case c.Type != "files" && c.Type != "git":
		return graph.Source{}, false, fmt.Errorf("source %s: only files and git sources build the graph", c.Name)
	case c.Service != "" && c.Records:
		return graph.Source{}, false, fmt.Errorf("source %s: set service or records, not both", c.Name)
	// The graph has no per-path access, so one list covers the whole source.
	case len(c.Groups) == 0:
		return graph.Source{}, false, fmt.Errorf("source %s: a graph source needs groups", c.Name)
	case c.Service != "" && (!sourceName.MatchString(c.Service) || c.Owner == ""):
		return graph.Source{}, false, fmt.Errorf("source %s: a service needs a lower-case name and an owner", c.Name)
	}
	source := graph.Source{Name: c.Name, Groups: c.Groups, Owner: c.Owner, Service: c.Service, Records: c.Records}
	if c.Type == "files" {
		source.Connector = &connectors.Files{Root: c.Root, MaxBytes: graph.MaxBytes, Match: graph.Match}
	} else {
		// A separate mirror, so the two loops never fetch into one directory.
		source.Connector = &connectors.Git{URL: c.URL, Branch: c.Branch, MaxBytes: graph.MaxBytes,
			Dir: filepath.Join(cacheDir, c.Name+".graph.git"), Match: graph.Match}
	}
	return source, true, nil
}

// graphRebuild returns one full rebuild of the graph in Neo4j.
func graphRebuild(sources []graph.Source, log *slog.Logger) (func(context.Context) error, error) {
	store := &graph.Neo4j{URL: os.Getenv("NEO4J_URL"), User: os.Getenv("NEO4J_USER"), Password: os.Getenv("NEO4J_PASSWORD")}
	if store.URL == "" || store.User == "" || store.Password == "" {
		return nil, errors.New("NEO4J_URL, NEO4J_USER and NEO4J_PASSWORD are required")
	}
	builder := &graph.Builder{Sources: sources, Log: log}
	return func(ctx context.Context) error {
		ctx, cancel := context.WithTimeout(ctx, graphTimeout)
		defer cancel()
		built, err := builder.Build(ctx)
		if err != nil {
			return err
		}
		return store.Replace(ctx, built)
	}, nil
}

// graphOnce builds the graph a single time, without the search index.
func graphOnce(ctx context.Context, log *slog.Logger) error {
	config, err := env("INDEXER_CONFIG", "")
	if err != nil {
		return err
	}
	cacheDir, err := env("INDEXER_CACHE_DIR", filepath.Join(os.TempDir(), "indexer"))
	if err != nil {
		return err
	}
	if err := os.MkdirAll(cacheDir, 0o700); err != nil {
		return fmt.Errorf("create cache directory: %w", err)
	}
	_, sources, err := loadConfig(config, cacheDir)
	if err != nil {
		return err
	}
	rebuild, err := graphRebuild(sources, log)
	if err != nil {
		return err
	}
	return rebuild(ctx)
}

func env(name, fallback string) (string, error) {
	if value := os.Getenv(name); value != "" {
		return value, nil
	}
	if fallback != "" {
		return fallback, nil
	}
	return "", fmt.Errorf("%s is required", name)
}

func untilNight(now time.Time) time.Duration { return untilHour(now, nightHour) }

func untilHour(now time.Time, hour int) time.Duration {
	now = now.UTC()
	next := time.Date(now.Year(), now.Month(), now.Day(), hour, 0, 0, 0, time.UTC)
	if !next.After(now) {
		next = next.AddDate(0, 0, 1)
	}
	return next.Sub(now)
}

func reconcileNightly(ctx context.Context, r *reconcile.Reconciler, m *metrics, log *slog.Logger) {
	for {
		select {
		case <-ctx.Done():
			return
		case <-time.After(untilNight(r.Now())):
		}
		result, err := r.Run(ctx)
		if err != nil && ctx.Err() == nil {
			log.Error("reconciliation incomplete", "error", err)
		}
		// A partial run says nothing about the documents it could not read.
		if err == nil {
			m.reconciled(result.Ratio())
		}
		log.Info("reconciled", "documents", result.Documents, "mismatched", result.Mismatched)
	}
}

func run(ctx context.Context, log *slog.Logger) error {
	var missing []error
	need := func(name, fallback string) string {
		value, err := env(name, fallback)
		missing = append(missing, err)
		return value
	}
	config := need("INDEXER_CONFIG", "")
	database := need("DATABASE_URL", "")
	qdrant := need("QDRANT_URL", "")
	collection := need("QDRANT_COLLECTION", "documents")
	embeddings := need("EMBEDDINGS_URL", "")
	model := need("EMBEDDINGS_MODEL", "")
	version := need("EMBEDDINGS_MODEL_VERSION", "")
	cacheDir := need("INDEXER_CACHE_DIR", filepath.Join(os.TempDir(), "indexer"))
	if err := errors.Join(missing...); err != nil {
		return err
	}
	if err := os.MkdirAll(cacheDir, 0o700); err != nil {
		return fmt.Errorf("create cache directory: %w", err)
	}
	sources, graphs, err := loadConfig(config, cacheDir)
	if err != nil {
		return err
	}
	summary, err := loadSummaryConfig(os.Getenv, collection)
	if err != nil {
		return err
	}
	cache, err := newFlusher(os.Getenv("SEMANTIC_CACHE_URLS"))
	if err != nil {
		return err
	}
	check, err := morningCheck(os.Getenv, log)
	if err != nil {
		return err
	}
	var rebuild func(context.Context) error
	if os.Getenv("NEO4J_URL") != "" {
		if rebuild, err = graphRebuild(graphs, log); err != nil {
			return err
		}
	}
	pool, err := pgxpool.New(ctx, database)
	if err != nil {
		return errors.New("invalid DATABASE_URL")
	}
	defer pool.Close()
	store, err := queue.NewPostgres(ctx, pool)
	if err != nil {
		return err
	}
	vectors := &index.Qdrant{URL: qdrant, APIKey: os.Getenv("QDRANT_API_KEY"), Collection: collection}
	indexer := &pipeline.Indexer{
		Sources:   sources,
		Store:     store,
		Index:     vectors,
		Model:     &embed.HTTP{BaseURL: embeddings, APIKey: os.Getenv("EMBEDDINGS_API_KEY"), ModelName: model},
		ModelName: model, ModelVersion: version,
		Now: time.Now, Log: log,
		Collection: collection,
	}

	var names []string
	for _, source := range sources {
		names = append(names, source.Name)
	}
	measured := newMetrics(store.Lag, time.Now, names)
	var workers sync.WaitGroup
	// Metrics are served only when an address is set.
	if address := os.Getenv("INDEXER_METRICS_ADDR"); address != "" {
		listener, err := net.Listen("tcp", address)
		if err != nil {
			return fmt.Errorf("listen for metrics: %w", err)
		}
		mux := http.NewServeMux()
		mux.Handle("GET /metrics", measured)
		server := &http.Server{Handler: mux, ReadHeaderTimeout: 10 * time.Second}
		context.AfterFunc(ctx, func() { _ = server.Close() })
		workers.Go(func() {
			if err := server.Serve(listener); !errors.Is(err, http.ErrServerClosed) {
				log.Error("metrics stopped", "error", err)
			}
		})
	}
	// A start may bring another model or source list, so cached answers are dropped; indexing does not wait.
	if cache != nil {
		workers.Go(func() { cache.untilDone(ctx, flushRetry, log) })
	}
	// The second worker takes only urgent events, which never call the model, so removals do not wait.
	for _, maxPriority := range []int{queue.Normal, queue.Urgent} {
		workers.Go(func() {
			for ctx.Err() == nil {
				worked, err := indexer.ProcessNext(ctx, maxPriority)
				if err != nil && ctx.Err() == nil {
					log.Error("queue unavailable", "error", err)
				}
				if !worked || err != nil {
					select {
					case <-ctx.Done():
					case <-time.After(idle):
					}
				}
			}
		})
	}
	every := func(name string, poll func(context.Context) error) {
		workers.Go(func() {
			ticker := time.NewTicker(pollEvery)
			defer ticker.Stop()
			for ctx.Err() == nil {
				if err := poll(ctx); err != nil && ctx.Err() == nil {
					log.Error("poll failed", "source", name, "error", err)
				}
				select {
				case <-ctx.Done():
				case <-ticker.C:
				}
			}
		})
	}
	// Each source has its own loop, so a slow one delays only itself.
	for _, source := range sources {
		every(source.Name, func(ctx context.Context) error {
			err := indexer.PollSource(ctx, source)
			if err == nil {
				measured.polled(source.Name)
			}
			return err
		})
	}
	every("removed sources", indexer.PurgeRemoved)
	if summary != nil {
		var tickets []string
		for _, source := range sources {
			if source.Tickets {
				tickets = append(tickets, source.Name)
			}
		}
		workers.Go(func() { runSummaries(ctx, summary, indexer, qdrant, tickets, log) })
	}
	workers.Go(func() {
		reconcileNightly(ctx, &reconcile.Reconciler{Indexer: indexer, Index: vectors, Now: time.Now}, measured, log)
	})
	if rebuild != nil {
		every("graph", rebuild)
	}
	if check != nil {
		morning := func() <-chan time.Time { return time.After(untilHour(time.Now(), checkHour)) }
		workers.Go(func() { dailyLoop(ctx, morning, check, log) })
	}
	workers.Wait()
	return nil
}

func main() {
	log := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	var err error
	switch {
	case len(os.Args) == 1:
		err = run(ctx, log)
	case os.Args[1] == "versions":
		err = runVersions(ctx, log, os.Args[2:])
	case len(os.Args) == 2 && os.Args[1] == "graph-once":
		err = graphOnce(ctx, log)
	case len(os.Args) == 2 && os.Args[1] == "cache-flush":
		err = cacheFlush(ctx)
	default:
		log.Error("unknown arguments", "usage", "indexer [graph-once | cache-flush] | "+versionsUsage)
		os.Exit(2)
	}
	if err != nil {
		log.Error("indexer stopped", "error", err)
		os.Exit(1)
	}
}
