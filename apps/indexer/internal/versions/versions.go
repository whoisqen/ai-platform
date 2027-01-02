// Package versions switches search between index collections through a Qdrant alias.
package versions

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"
	"time"
)

const (
	rollbackWindow = 7 * 24 * time.Hour
	// A control question is answered when its document is among this many results.
	topResults = 5
)

// ErrWorse means the candidate answers fewer control questions than the current version.
var ErrWorse = errors.New("the new version answers worse")

// ErrWider means the collection lets someone read what the current version does not.
var ErrWider = errors.New("documents would be readable more widely")

// ErrMaybeMoved marks a failure after which the alias may point at another collection.
var ErrMaybeMoved = errors.New("the alias may have moved")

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

// Contents reports which groups may read each document of a collection.
type Contents interface {
	Rights(ctx context.Context, collection string) (map[string][]string, error)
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
	Contents  Contents
	// AcceptWider is the decision of a person who has checked the difference.
	AcceptWider bool
	Questions   []Question
	Now         func() time.Time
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

// narrower refuses a target that was not kept up to date: it would restore deleted documents or revoked groups.
func (m *Manager) narrower(ctx context.Context, current, target string) error {
	if m.AcceptWider {
		return nil
	}
	now, err := m.Contents.Rights(ctx, current)
	if err != nil {
		return err
	}
	then, err := m.Contents.Rights(ctx, target)
	if err != nil {
		return err
	}
	var wider []string
	for _, document := range slices.Sorted(maps.Keys(then)) {
		if slices.ContainsFunc(then[document], func(g string) bool { return !slices.Contains(now[document], g) }) {
			wider = append(wider, document)
		}
	}
	if len(wider) == 0 {
		return nil
	}
	return fmt.Errorf("%w: %d in %s, for example %s", ErrWider, len(wider), target, strings.Join(wider[:min(len(wider), 3)], ", "))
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
	// A dropped collection takes the alias with it, so the last switch still says what to compare with.
	if baseline := cmp.Or(current, old.Current); baseline != "" {
		if err := m.narrower(ctx, baseline, candidate); err != nil {
			return score, err
		}
	}
	// The record comes first, so a switched alias can always be rolled back.
	if err := m.Records.Save(ctx, m.Alias, Record{Current: candidate, Previous: current, SwitchedAt: m.Now(), Score: score}); err != nil {
		return score, err
	}
	if err := m.Aliases.Switch(ctx, m.Alias, candidate); err != nil {
		return score, errors.Join(ErrMaybeMoved, err, m.Records.Save(ctx, m.Alias, old))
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
	if err := m.narrower(ctx, record.Current, record.Previous); err != nil {
		return err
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
		return errors.Join(ErrMaybeMoved, err)
	}
	// No previous version: a second rollback must not return to the rejected one.
	if err := m.Records.Save(ctx, m.Alias, Record{Current: record.Previous, SwitchedAt: m.Now(), Score: score}); err != nil {
		return errors.Join(ErrMaybeMoved, err)
	}
	return nil
}

// Check is the morning run: it only reports, since a revoked control document also lowers the score.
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
	return fmt.Errorf("%s answers %.2f, at the switch %.2f", record.Current, score, record.Score)
}
