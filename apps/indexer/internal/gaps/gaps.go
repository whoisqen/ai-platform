// Package gaps builds the weekly list of unanswered questions for the owners of knowledge sections.
package gaps

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"
	"time"
	"unicode"
)

const maxRunes = 300

// Question is an unanswered question; it carries the asker's group, never who asked.
type Question struct {
	Group, Text string
	AskedAt     time.Time
}

// Section is a part of the knowledge base with its owner and readers.
type Section struct {
	Owner  string
	Groups []string
}

// Item is one question with the number of times it was asked.
type Item struct {
	Text  string
	Count int
}

// Digest is the list for one owner; an empty owner holds questions no section owner can receive.
type Digest struct {
	Owner string
	Items []Item
}

// Week is the last full week before now, Monday to Monday in UTC.
func Week(now time.Time) (from, to time.Time) {
	now = now.UTC()
	day := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, time.UTC)
	to = day.AddDate(0, 0, -((int(day.Weekday()) + 6) % 7))
	return to.AddDate(0, 0, -7), to
}

// normalized joins questions that differ only in case, spacing and punctuation.
func normalized(text string) string {
	return strings.Join(strings.FieldsFunc(strings.ToLower(text), func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsDigit(r)
	}), " ")
}

// Digests groups the questions asked in [from, to) by the owners whose sections the asker reads.
func Digests(questions []Question, sections []Section, from, to time.Time) []Digest {
	ordered := slices.Clone(questions)
	slices.SortStableFunc(ordered, func(a, b Question) int { return a.AskedAt.Compare(b.AskedAt) })
	owners := map[string]map[string]*Item{}
	for _, q := range ordered {
		key := normalized(q.Text)
		if key == "" || q.AskedAt.Before(from) || !q.AskedAt.Before(to) {
			continue
		}
		readers := map[string]bool{}
		for _, s := range sections {
			if s.Owner != "" && slices.Contains(s.Groups, q.Group) {
				readers[s.Owner] = true
			}
		}
		if len(readers) == 0 {
			readers[""] = true
		}
		for owner := range readers {
			if owners[owner] == nil {
				owners[owner] = map[string]*Item{}
			}
			item := owners[owner][key]
			if item == nil {
				text := []rune(strings.TrimSpace(q.Text))
				item = &Item{Text: string(text[:min(len(text), maxRunes)])}
				owners[owner][key] = item
			}
			item.Count++
		}
	}
	var out []Digest
	for _, owner := range slices.Sorted(maps.Keys(owners)) {
		digest := Digest{Owner: owner}
		for _, item := range owners[owner] {
			digest.Items = append(digest.Items, *item)
		}
		slices.SortFunc(digest.Items, func(a, b Item) int {
			return cmp.Or(cmp.Compare(b.Count, a.Count), cmp.Compare(a.Text, b.Text))
		})
		out = append(out, digest)
	}
	return out
}

// Sender delivers one digest to its owner.
type Sender interface {
	Send(ctx context.Context, digest Digest) error
}

// Send delivers every digest and reports all that could not be delivered.
func Send(ctx context.Context, sender Sender, digests []Digest) error {
	var failures []error
	for _, d := range digests {
		if d.Owner == "" {
			failures = append(failures, fmt.Errorf("%d questions have no section owner", len(d.Items)))
			continue
		}
		if err := sender.Send(ctx, d); err != nil {
			failures = append(failures, fmt.Errorf("send to %s: %w", d.Owner, err))
		}
	}
	return errors.Join(failures...)
}
