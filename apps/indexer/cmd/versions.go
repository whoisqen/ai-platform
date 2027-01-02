package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/versions"
)

// The morning check starts at this hour, UTC, after the night jobs and before the working day.
const checkHour = summaryHour + 2

// A hung search or database must not stop the checks of later days.
const checkTimeout = 10 * time.Minute

const (
	versionsUsage = "usage: indexer versions switch <collection> | check | rollback [--accept-wider-access]"
	acceptWider   = "--accept-wider-access"
)

func loadQuestions(file string) ([]versions.Question, error) {
	data, err := os.ReadFile(file)
	if err != nil {
		return nil, fmt.Errorf("read control questions: %w", err)
	}
	var questions []versions.Question
	if err := json.Unmarshal(data, &questions); err != nil {
		return nil, fmt.Errorf("parse control questions: %w", err)
	}
	for _, q := range questions {
		if q.Text == "" || len(q.Groups) == 0 || q.Source == "" || q.Path == "" {
			return nil, errors.New("a control question needs question, groups, source and path")
		}
	}
	return questions, nil
}

// versionsDatabase holds the switch records; every version has its own queue database, so it can be set apart.
func versionsDatabase(getenv func(string) string) string {
	if shared := getenv("VERSIONS_DATABASE_URL"); shared != "" {
		return shared
	}
	return getenv("DATABASE_URL")
}

// morningCheck returns the daily check of the current version, or nil when no control questions are set.
func morningCheck(getenv func(string) string, log *slog.Logger) (func(context.Context) error, error) {
	file := getenv("VERSIONS_QUESTIONS")
	if file == "" {
		return nil, nil
	}
	questions, err := loadQuestions(file)
	if err != nil {
		return nil, err
	}
	if len(questions) == 0 {
		return nil, errors.New("VERSIONS_QUESTIONS holds no control questions")
	}
	return func(ctx context.Context) error {
		ctx, cancel := context.WithTimeout(ctx, checkTimeout)
		defer cancel()
		return runVersions(ctx, log, []string{"check"})
	}, nil
}

// dailyLoop runs the check every morning; it only reports, a person decides about a rollback.
func dailyLoop(ctx context.Context, morning func() <-chan time.Time, check func(context.Context) error, log *slog.Logger) {
	for {
		select {
		case <-ctx.Done():
			return
		case <-morning():
		}
		if err := check(ctx); err != nil {
			log.Error("morning check failed", "error", err)
		} else {
			log.Info("morning check passed")
		}
	}
}

// runVersions switches, checks or rolls back the alias that search reads.
func runVersions(ctx context.Context, log *slog.Logger, args []string) error {
	accepted := len(args) > 1 && args[len(args)-1] == acceptWider && args[0] != "check"
	if accepted {
		args = args[:len(args)-1]
	}
	switching := len(args) == 2 && args[0] == "switch"
	if !switching && !(len(args) == 1 && (args[0] == "check" || args[0] == "rollback")) {
		return errors.New(versionsUsage)
	}
	var missing []error
	need := func(name, fallback string) string {
		value, err := env(name, fallback)
		missing = append(missing, err)
		return value
	}
	database := versionsDatabase(os.Getenv)
	if database == "" {
		missing = append(missing, errors.New("DATABASE_URL is required"))
	}
	qdrant := &versions.Qdrant{
		URL: need("QDRANT_URL", ""), APIKey: os.Getenv("QDRANT_API_KEY"),
		EmbeddingsURL: need("EMBEDDINGS_URL", ""), EmbeddingsKey: os.Getenv("EMBEDDINGS_API_KEY"),
	}
	alias := need("QDRANT_ALIAS", "documents")
	file := need("VERSIONS_QUESTIONS", "")
	if err := errors.Join(missing...); err != nil {
		return err
	}
	// Read before the alias moves, so a bad value changes nothing.
	cache, err := newFlusher(os.Getenv("SEMANTIC_CACHE_URLS"))
	if err != nil {
		return err
	}
	questions, err := loadQuestions(file)
	if err != nil {
		return err
	}
	pool, err := pgxpool.New(ctx, database)
	if err != nil {
		return errors.New("invalid DATABASE_URL")
	}
	defer pool.Close()
	records, err := versions.NewPostgres(ctx, pool)
	if err != nil {
		return err
	}
	manager := &versions.Manager{Alias: alias, Aliases: qdrant, Records: records, Retriever: qdrant, Contents: qdrant, AcceptWider: accepted, Questions: questions, Now: time.Now}
	switch args[0] {
	case "switch":
		return moveAlias(ctx, cache, func() error {
			score, err := manager.Switch(ctx, args[1])
			if err == nil {
				log.Info("switched", "alias", alias, "collection", args[1], "score", score)
			}
			return err
		})
	case "rollback":
		return moveAlias(ctx, cache, func() error { return manager.Rollback(ctx) })
	}
	return manager.Check(ctx)
}
