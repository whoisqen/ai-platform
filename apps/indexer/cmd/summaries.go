package main

import (
	"context"
	"errors"
	"log/slog"
	"os"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/pipeline"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/summaries"
)

// Summaries are written after the nightly reconciliation.
const summaryHour = nightHour + 1

type summaryConfig struct{ collection, url, key, model string }

// loadSummaryConfig returns nil when no summaries collection is set; without a model they are only pruned.
func loadSummaryConfig(getenv func(string) string, documents string) (*summaryConfig, error) {
	c := summaryConfig{getenv("QDRANT_SUMMARIES_COLLECTION"), getenv("SUMMARY_URL"), getenv("SUMMARY_API_KEY"), getenv("SUMMARY_MODEL")}
	switch {
	case c.collection == "" && c.url == "":
		return nil, nil
	case c.collection == "" || c.collection == documents:
		return nil, errors.New("summaries need QDRANT_SUMMARIES_COLLECTION, different from the documents collection")
	case c.url != "" && c.model == "":
		return nil, errors.New("SUMMARY_URL needs SUMMARY_MODEL")
	}
	return &c, nil
}

// runSummaries prunes with every poll and writes once a night, in one loop so the two never overlap.
func runSummaries(ctx context.Context, c *summaryConfig, ix *pipeline.Indexer, qdrantURL string, tickets []string, log *slog.Logger) {
	builder := &summaries.Builder{
		Index: &index.Qdrant{URL: qdrantURL, APIKey: os.Getenv("QDRANT_API_KEY"), Collection: c.collection},
		Model: ix.Model, Cache: ix.Store, ModelName: ix.ModelName, ModelVersion: ix.ModelVersion,
		Summarizer: &summaries.HTTP{BaseURL: c.url, APIKey: c.key, ModelName: c.model},
		States:     ix.Store, Now: time.Now,
	}
	report := func(what string, err error) {
		if err != nil && ctx.Err() == nil {
			log.Error(what, "error", err)
		}
	}
	write := func() {
		inputs, err := summaries.Collect(ctx, ix.Sources, ix.Store, log)
		if err != nil {
			report("summaries not written", err)
			return
		}
		report("summaries incomplete", builder.Build(ctx, summaries.Plan(inputs, tickets, time.Now())))
	}
	prune := time.NewTicker(pollEvery)
	defer prune.Stop()
	night := time.NewTimer(untilHour(time.Now(), summaryHour))
	defer night.Stop()
	for ctx.Err() == nil {
		report("summaries not pruned", builder.Prune(ctx))
		select {
		case <-ctx.Done():
		case <-prune.C:
		case <-night.C:
			if c.url != "" {
				write()
			}
			night.Reset(untilHour(time.Now(), summaryHour))
		}
	}
}
