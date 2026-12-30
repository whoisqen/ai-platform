// Package versions switches search between index collections through a Qdrant alias.
package versions

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"time"
)

const (
	rollbackWindow = 7 * 24 * time.Hour
	// A control question is answered when its document is among this many results.
	topResults = 5
)

// ErrWorse means the candidate answers fewer control questions than the current version.
var ErrWorse = errors.New("the new version answers worse")

// Question is a control question with the document that must be found for it.
type Question struct {
	Text   string   `json:"question"`
	Groups []string `json:"groups"`
	Source string   `json:"source"`
	Path   string   `json:"path"`
}

// Document identifies one found document.
type Document struct{ Source, Path string }

// Record is what a rollback and the morning check need to know about the last switch.
type Record struct {
	Current, Previous string
	SwitchedAt        time.Time
	Score             float64
}

// Retriever searches one collection with the groups of the asker.
type Retriever interface {
	Find(ctx context.Context, collection, text string, groups []string, limit int) ([]Document, error)
}

// Aliases moves the name that search reads; Target is empty for a missing alias.
type Aliases interface {
	Target(ctx context.Context, alias string) (string, error)
	Switch(ctx context.Context, alias, collection string) error
}

// Records keeps the last switch; Load returns the zero Record when there was none.
type Records interface {
	Load(ctx context.Context, alias string) (Record, error)
	Save(ctx context.Context, alias string, record Record) error
}

// Manager switches one alias. Every version it may return to must still be kept up to date by its indexer.
type Manager struct {
	Alias     string
	Aliases   Aliases
	Records   Records
	Retriever Retriever
	Questions []Question
	Now       func() time.Time
}

// Score is the share of control questions whose document the collection returns.
func (m *Manager) Score(ctx context.Context, collection string) (float64, error) {
	if len(m.Questions) == 0 {
		return 0, errors.New("no control questions")
	}
	found := 0
	for _, q := range m.Questions {
		documents, err := m.Retriever.Find(ctx, collection, q.Text, q.Groups, topResults)
		if err != nil {
			return 0, fmt.Errorf("search %s: %w", collection, err)
		}
		if slices.Contains(documents, Document{Source: q.Source, Path: q.Path}) {
			found++
		}
	}
	return float64(found) / float64(len(m.Questions)), nil
}

// Switch points the alias at candidate unless it answers worse, and returns its score.
func (m *Manager) Switch(ctx context.Context, candidate string) (float64, error) {
	if candidate == "" || candidate == m.Alias {
		return 0, errors.New("the candidate must be a collection, not the alias")
	}
	current, err := m.Aliases.Target(ctx, m.Alias)
	if err != nil {
		return 0, err
	}
	if candidate == current {
		return 0, fmt.Errorf("%s is already the current version", candidate)
	}
	score, err := m.Score(ctx, candidate)
	if err != nil {
		return 0, err
	}
	if score == 0 {
		return 0, fmt.Errorf("%w: it answers no control question", ErrWorse)
	}
	if current != "" {
		before, err := m.Score(ctx, current)
		if err != nil {
			return score, err
		}
		if score < before {
			return score, fmt.Errorf("%w: %.2f against %.2f", ErrWorse, score, before)
		}
	}
	old, err := m.Records.Load(ctx, m.Alias)
	if err != nil {
		return score, err
	}
	// The record comes first, so a switched alias can always be rolled back.
	if err := m.Records.Save(ctx, m.Alias, Record{Current: candidate, Previous: current, SwitchedAt: m.Now(), Score: score}); err != nil {
		return score, err
	}
	if err := m.Aliases.Switch(ctx, m.Alias, candidate); err != nil {
		return score, errors.Join(err, m.Records.Save(ctx, m.Alias, old))
	}
	return score, nil
}

// last returns the record of the switch that made the current alias target.
func (m *Manager) last(ctx context.Context) (Record, error) {
	record, err := m.Records.Load(ctx, m.Alias)
	if err != nil {
		return Record{}, err
	}
	current, err := m.Aliases.Target(ctx, m.Alias)
	if err != nil {
		return Record{}, err
	}
	if current == "" || current != record.Current {
		return Record{}, fmt.Errorf("alias points at %q, the last switch was to %q", current, record.Current)
	}
	return record, nil
}

func (m *Manager) canReturn(record Record) bool {
	return record.Previous != "" && m.Now().Sub(record.SwitchedAt) <= rollbackWindow
}

// Rollback returns to the previous version within seven days of the switch.
func (m *Manager) Rollback(ctx context.Context) error {
	record, err := m.last(ctx)
	if err != nil {
		return err
	}
	if !m.canReturn(record) {
		return errors.New("no previous version within seven days")
	}
	score, err := m.Score(ctx, record.Previous)
	if err != nil {
		// A rollback is a decision already taken, so an unavailable model does not stop it.
		score = 0
	}
	return m.restore(ctx, record, score)
}

func (m *Manager) restore(ctx context.Context, record Record, score float64) error {
	if err := m.Aliases.Switch(ctx, m.Alias, record.Previous); err != nil {
		return err
	}
	// No previous version: a second rollback must not return to the rejected one.
	return m.Records.Save(ctx, m.Alias, Record{Current: record.Previous, SwitchedAt: m.Now(), Score: score})
}

// Check is the morning run: a version that got worse fails, and is rolled back if the previous one is better.
func (m *Manager) Check(ctx context.Context) error {
	record, err := m.last(ctx)
	if err != nil {
		return err
	}
	score, err := m.Score(ctx, record.Current)
	if err != nil {
		return err
	}
	if score >= record.Score {
		return nil
	}
	worse := fmt.Errorf("%s answers %.2f, at the switch %.2f", record.Current, score, record.Score)
	if !m.canReturn(record) {
		return worse
	}
	previous, err := m.Score(ctx, record.Previous)
	if err != nil || previous <= score {
		return errors.Join(worse, err)
	}
	if err := m.restore(ctx, record, previous); err != nil {
		return errors.Join(worse, err)
	}
	return fmt.Errorf("%w: rolled back to %s", worse, record.Previous)
}
