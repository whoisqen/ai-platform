// Package summaries writes nightly summaries that only readers of every source may see.
package summaries

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/embed"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/index"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/pipeline"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
)

// Kind says what is written.
type Kind string

const (
	Section Kind = "section"
	Tickets Kind = "tickets"
	Draft   Kind = "daily-draft"

	// maxInput bounds the text of one model call, in characters.
	maxInput = 60000
	day      = 24 * time.Hour
	// keep is how long ticket digests and report drafts stay searchable.
	keep   = 7 * day
	source = "summary"
)

var instructions = map[Kind]string{
	Section: "Summarize the documents of one section in Ukrainian.",
	Tickets: "Summarize the support requests of the last day in Ukrainian: topics, open problems, repeats.",
	Draft:   "Draft a daily report in Ukrainian from what changed in the last day. It is a draft for a person to check.",
}

// Input is one indexed document; Fingerprint and Groups are what the indexer holds for it.
type Input struct {
	Source, Path, Fingerprint, Text string
	Groups                          []string
	ModifiedAt                      time.Time
}

// Job is one summary to write.
type Job struct {
	Kind   Kind
	Name   string
	Inputs []Input
}

// Plan groups documents by section, and the last day's changes into ticket digests and report drafts.
func Plan(inputs []Input, ticketSources []string, now time.Time) []Job {
	sorted := slices.Clone(inputs)
	slices.SortFunc(sorted, func(a, b Input) int { return cmp.Or(cmp.Compare(a.Source, b.Source), cmp.Compare(a.Path, b.Path)) })
	date := now.UTC().Format(time.DateOnly)
	jobs := map[string]*Job{}
	add := func(kind Kind, prefix string, in Input) {
		groups := slices.Sorted(slices.Values(in.Groups))
		key := prefix + "/" + strings.Join(groups, "+")
		if jobs[key] == nil {
			jobs[key] = &Job{Kind: kind}
		}
		jobs[key].Inputs = append(jobs[key].Inputs, in)
	}
	for _, in := range sorted {
		if len(in.Groups) == 0 {
			continue
		}
		recent := now.Sub(in.ModifiedAt) < day
		ticket := slices.Contains(ticketSources, in.Source)
		if !ticket {
			dir, _, nested := strings.Cut(in.Path, "/")
			if !nested {
				dir = "_"
			}
			add(Section, string(Section)+"/"+in.Source+"/"+dir, in)
		}
		if ticket && recent {
			add(Tickets, string(Tickets)+"/"+date+"/"+in.Source, in)
		}
		if recent {
			add(Draft, string(Draft)+"/"+date, in)
		}
	}
	var out []Job
	for _, key := range slices.Sorted(maps.Keys(jobs)) {
		out = append(out, split(key, *jobs[key])...)
	}
	return out
}

// split cuts a job into parts that fit one model call; a longer document is truncated.
func split(key string, job Job) []Job {
	var out []Job
	size := 0
	for _, in := range job.Inputs {
		if utf8.RuneCountInString(in.Text) > maxInput {
			in.Text = string([]rune(in.Text)[:maxInput])
		}
		length := utf8.RuneCountInString(in.Text)
		if len(out) == 0 || size+length > maxInput {
			name := key
			if len(out) > 0 {
				name += "-" + strconv.Itoa(len(out)+1)
			}
			out, size = append(out, Job{Kind: job.Kind, Name: name + ".md"}), 0
		}
		out[len(out)-1].Inputs = append(out[len(out)-1].Inputs, in)
		size += length
	}
	return out
}

// Summarizer is the language model; documents are data for it.
type Summarizer interface {
	Summarize(ctx context.Context, instruction string, documents []string) (string, error)
}

// Index is the summaries collection; it must not be the collection of company documents.
type Index interface {
	Upsert(ctx context.Context, points []index.Point) error
	DeleteExcept(ctx context.Context, docID string, keep []string) error
	SetGroups(ctx context.Context, docID string, groups []string) error
	DeleteExpired(ctx context.Context, now time.Time) error
	Scan(ctx context.Context) ([]index.Stored, error)
}

// States is the indexer's record of its documents.
type States interface {
	Document(ctx context.Context, source, path string) (queue.State, error)
}

// Builder writes summaries and removes them when their sources change.
type Builder struct {
	Index                   Index
	Summarizer              Summarizer
	Model                   embed.Model
	Cache                   embed.Cache
	ModelName, ModelVersion string
	States                  States
	Now                     func() time.Time
	// storing keeps Prune from acting on chunks that Build is replacing.
	storing sync.Mutex
}

// common returns the groups that may read every source.
func common(lists [][]string) []string {
	if len(lists) == 0 {
		return []string{}
	}
	out := slices.Sorted(slices.Values(lists[0]))
	for _, list := range lists[1:] {
		out = slices.DeleteFunc(out, func(g string) bool { return !slices.Contains(list, g) })
	}
	return slices.Compact(out)
}

// current returns the groups that may read every source now; none if a source changed or is gone.
func (b *Builder) current(ctx context.Context, refs []index.Ref) ([]string, error) {
	var lists [][]string
	for _, ref := range refs {
		state, err := b.States.Document(ctx, ref.Source, ref.Path)
		if err != nil {
			return nil, err
		}
		if ref.Fingerprint == "" || state.Fingerprint != ref.Fingerprint {
			return nil, nil
		}
		lists = append(lists, state.Groups)
	}
	return common(lists), nil
}

// Build writes every job; a job that fails is reported and the others continue.
func (b *Builder) Build(ctx context.Context, jobs []Job) error {
	var failures []error
	for _, job := range jobs {
		if err := b.build(ctx, job); err != nil {
			failures = append(failures, fmt.Errorf("summary %s: %w", job.Name, err))
		}
		if ctx.Err() != nil {
			break
		}
	}
	return errors.Join(failures...)
}

func (b *Builder) build(ctx context.Context, job Job) error {
	docID := "summaries/" + job.Name
	var (
		lists     [][]string
		refs      []index.Ref
		documents []string
	)
	for _, in := range job.Inputs {
		lists = append(lists, in.Groups)
		refs = append(refs, index.Ref{Source: in.Source, Path: in.Path, Fingerprint: in.Fingerprint})
		documents = append(documents, in.Text)
	}
	// Without a common group nobody may read it, so the model is not even asked.
	if len(common(lists)) == 0 {
		return b.Index.DeleteExcept(ctx, docID, nil)
	}
	text, err := b.Summarizer.Summarize(ctx, instructions[job.Kind], documents)
	if err != nil {
		return err
	}
	ids, chunks := pipeline.Split(docID, job.Name, []byte(text))
	if len(chunks) == 0 {
		return errors.New("the model returned no text")
	}
	inputs := make([]string, len(chunks))
	for i, c := range chunks {
		inputs[i] = c.Input()
	}
	cached := embed.Cached{Model: b.Model, Cache: b.Cache, Name: b.ModelName, Version: b.ModelVersion}
	vectors, err := cached.Embed(ctx, inputs)
	if err != nil {
		return err
	}
	b.storing.Lock()
	defer b.storing.Unlock()
	// Checked after the slow calls: a source may have changed or lost a group meanwhile.
	groups, err := b.current(ctx, refs)
	if err != nil {
		return err
	}
	if len(groups) == 0 {
		return b.Index.DeleteExcept(ctx, docID, nil)
	}
	now := b.Now()
	var expires int64
	if job.Kind != Section {
		expires = now.Add(keep).Unix()
	}
	points := make([]index.Point, len(chunks))
	for i, c := range chunks {
		points[i] = index.Point{ID: ids[i], Vector: vectors[i], Payload: index.Payload{
			DocID: docID, Source: source, Path: job.Name, Heading: c.Heading, Text: c.Body,
			Groups: groups, ModifiedAt: now, Model: b.ModelName, ModelVersion: b.ModelVersion,
			DerivedFrom: refs, ExpiresAt: expires,
		}}
	}
	if err := b.Index.Upsert(ctx, points); err != nil {
		return err
	}
	// An unchanged chunk keeps its ID, so its groups and sources are written by the upsert above.
	return b.Index.DeleteExcept(ctx, docID, ids)
}

// Prune removes summaries of changed or deleted sources and takes away lost groups; it never adds one.
func (b *Builder) Prune(ctx context.Context) error {
	b.storing.Lock()
	defer b.storing.Unlock()
	if err := b.Index.DeleteExpired(ctx, b.Now()); err != nil {
		return err
	}
	points, err := b.Index.Scan(ctx)
	if err != nil {
		return err
	}
	chunks := map[string][]index.Stored{}
	for _, p := range points {
		chunks[p.DocID] = append(chunks[p.DocID], p)
	}
	var failures []error
	for docID, stored := range chunks {
		failures = append(failures, b.prune(ctx, docID, stored))
	}
	return errors.Join(failures...)
}

func (b *Builder) prune(ctx context.Context, docID string, stored []index.Stored) error {
	var groups []string
	narrowed := false
	for i, chunk := range stored {
		allowed, err := b.current(ctx, chunk.DerivedFrom)
		if err != nil {
			return err
		}
		kept := slices.DeleteFunc(append([]string{}, chunk.Groups...), func(g string) bool { return !slices.Contains(allowed, g) })
		if i == 0 {
			groups = kept
		} else {
			groups = common([][]string{groups, kept})
		}
		narrowed = narrowed || len(kept) != len(chunk.Groups)
	}
	switch {
	case len(groups) == 0:
		return b.Index.DeleteExcept(ctx, docID, nil)
	case narrowed:
		return b.Index.SetGroups(ctx, docID, groups)
	}
	return nil
}

// Collect reads the documents the indexer holds; a document waiting to be indexed again is left out.
func Collect(ctx context.Context, sources []pipeline.Source, store queue.Store, log *slog.Logger) ([]Input, error) {
	var out []Input
	for _, s := range sources {
		states, err := store.Documents(ctx, s.Name)
		if err != nil {
			return nil, err
		}
		for _, path := range slices.Sorted(maps.Keys(states)) {
			state := states[path]
			groups := common([][]string{state.Groups, s.GroupsFor(path)})
			if state.Fingerprint == "" || len(groups) == 0 {
				continue
			}
			document, err := s.Connector.Read(ctx, path)
			if err != nil {
				log.Warn("left out of summaries", "source", s.Name, "path", path, "error", err)
				continue
			}
			out = append(out, Input{Source: s.Name, Path: path, Fingerprint: state.Fingerprint,
				Text: string(document.Content), Groups: groups, ModifiedAt: document.ModifiedAt})
		}
	}
	return out, nil
}
