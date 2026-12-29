// Package embed turns chunk text into vectors and caches them.
package embed

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
)

// Model computes one vector per text.
type Model interface {
	Embed(ctx context.Context, texts []string) ([][]float32, error)
}

// Cache stores only vectors, keyed by model name, model version and text hash.
type Cache interface {
	Vectors(ctx context.Context, model, version string, hashes []string) (map[string][]float32, error)
	SaveVectors(ctx context.Context, model, version string, vectors map[string][]float32) error
}

// Cached asks the model only for text the cache does not have.
type Cached struct {
	Model         Model
	Cache         Cache
	Name, Version string
	Batch         int
}

// Hash identifies a chunk text.
func Hash(text string) string {
	sum := sha256.Sum256([]byte(text))
	return hex.EncodeToString(sum[:])
}

// Embed returns vectors in the order of texts and saves every finished batch.
func (c Cached) Embed(ctx context.Context, texts []string) ([][]float32, error) {
	hashes := make([]string, len(texts))
	for i, text := range texts {
		hashes[i] = Hash(text)
	}
	known, err := c.Cache.Vectors(ctx, c.Name, c.Version, hashes)
	if err != nil {
		return nil, fmt.Errorf("read embedding cache: %w", err)
	}
	var missing []int
	queued := map[string]bool{}
	for i, h := range hashes {
		if _, ok := known[h]; !ok && !queued[h] {
			queued[h] = true
			missing = append(missing, i)
		}
	}
	size := c.Batch
	if size <= 0 {
		size = 16
	}
	for start := 0; start < len(missing); start += size {
		batch := missing[start:min(start+size, len(missing))]
		input := make([]string, len(batch))
		for i, n := range batch {
			input[i] = texts[n]
		}
		vectors, err := c.Model.Embed(ctx, input)
		if err != nil {
			return nil, fmt.Errorf("embed: %w", err)
		}
		if len(vectors) != len(input) {
			return nil, fmt.Errorf("embed: model returned %d vectors for %d texts", len(vectors), len(input))
		}
		fresh := map[string][]float32{}
		for i, n := range batch {
			fresh[hashes[n]], known[hashes[n]] = vectors[i], vectors[i]
		}
		if err := c.Cache.SaveVectors(ctx, c.Name, c.Version, fresh); err != nil {
			return nil, fmt.Errorf("save embedding cache: %w", err)
		}
	}
	out := make([][]float32, len(texts))
	for i, h := range hashes {
		out[i] = known[h]
	}
	return out, nil
}
