// Package actions prepares drafts and writes them only after the employee confirms, against imitations.
package actions

import (
	"crypto/rand"
	"crypto/subtle"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

const (
	draftLife = 15 * time.Minute
	maxDrafts = 20
	shortText = 200
	longText  = 4000
)

// Errors the model sees; their text starts with a stable code.
var (
	ErrUnavailable = errors.New("unavailable: no connector to the system is configured")
	ErrForbidden   = errors.New("forbidden: no right to this action in the system")
	ErrNotFound    = errors.New("not_found: no such draft")
	ErrTooMany     = errors.New("too_many_drafts: confirm or wait for the earlier drafts to expire")
	ErrUnconfirmed = errors.New("confirmation_required: only the employee can confirm, nothing was written")
	ErrInvalid     = errors.New("invalid_action")
)

type field struct {
	name     string
	max      int
	optional bool
}

type action struct {
	groups []string
	fields []field
}

// Imitated systems; the groups follow the documents column of specs/003-identity-security/contracts/groups.md.
var actions = map[string]action{
	"jira.create_issue": {
		groups: []string{"product", "support", "management"},
		fields: []field{{name: "project", max: shortText}, {name: "summary", max: shortText}, {name: "description", max: longText, optional: true}},
	},
	"crm.add_note": {
		groups: []string{"sales", "management"},
		fields: []field{{name: "customer", max: shortText}, {name: "note", max: longText}},
	},
	"helpdesk.reply": {
		groups: []string{"product", "support"},
		fields: []field{{name: "ticket", max: shortText}, {name: "text", max: longText}},
	},
}

// Draft is a prepared action that has changed nothing yet.
type Draft struct {
	Code    string            `json:"code"`
	System  string            `json:"system"`
	Action  string            `json:"action"`
	Fields  map[string]string `json:"fields"`
	Expires time.Time         `json:"expires"`
}

// Written is the result of a confirmed action.
type Written struct {
	System string `json:"system"`
	ID     string `json:"id"`
	Author string `json:"author"`
}

type pending struct {
	Draft
	owner string
	state string
}

type record struct {
	id, author, action string
	fields             map[string]string
}

// Store holds drafts and the imitations in memory, so it serves a single replica.
type Store struct {
	imitations bool
	now        func() time.Time

	mu      sync.Mutex
	drafts  map[string]*pending
	written []record
	counts  map[string]int
}

// NewStore returns a store; without imitations every draft is refused.
func NewStore(imitations bool) *Store {
	return &Store{imitations: imitations, now: time.Now, drafts: map[string]*pending{}, counts: map[string]int{}}
}

func allowed(who auth.Identity, a action) bool {
	return slices.ContainsFunc(who.Groups, func(g string) bool { return slices.Contains(a.groups, g) })
}

func check(a action, fields map[string]string) error {
	known := 0
	for _, f := range a.fields {
		value, ok := fields[f.name]
		if ok {
			known++
		}
		switch {
		case !ok && f.optional:
		case strings.TrimSpace(value) == "":
			return fmt.Errorf("%w: field %s is required", ErrInvalid, f.name)
		case len(value) > f.max:
			return fmt.Errorf("%w: field %s is longer than %d bytes", ErrInvalid, f.name, f.max)
		}
	}
	if known != len(fields) {
		return fmt.Errorf("%w: unknown field", ErrInvalid)
	}
	return nil
}

// Draft validates the request and keeps it until the employee confirms it.
func (s *Store) Draft(who auth.Identity, system, name string, fields map[string]string) (Draft, error) {
	if !s.imitations {
		return Draft{}, ErrUnavailable
	}
	a, ok := actions[system+"."+name]
	if !ok {
		return Draft{}, fmt.Errorf("%w: unknown system or action", ErrInvalid)
	}
	if !allowed(who, a) {
		return Draft{}, ErrForbidden
	}
	if err := check(a, fields); err != nil {
		return Draft{}, err
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	s.prune()
	own := 0
	for _, d := range s.drafts {
		if d.owner == who.Subject {
			own++
		}
	}
	if own >= maxDrafts {
		return Draft{}, ErrTooMany
	}
	d := Draft{Code: rand.Text(), System: system, Action: name, Fields: maps.Clone(fields), Expires: s.now().Add(draftLife)}
	s.drafts[d.Code] = &pending{Draft: d, owner: who.Subject}
	d.Fields = maps.Clone(fields)
	return d, nil
}

func (s *Store) prune() {
	now := s.now()
	maps.DeleteFunc(s.drafts, func(_ string, d *pending) bool { return !now.Before(d.Expires) })
}

// find returns the owner's live draft and checks the current rights again; the caller holds the lock.
func (s *Store) find(who auth.Identity, code string) (*pending, error) {
	s.prune()
	d, ok := s.drafts[code]
	// Another owner's draft looks like a missing one.
	if !ok || d.owner != who.Subject {
		return nil, ErrNotFound
	}
	if !allowed(who, actions[d.System+"."+d.Action]) {
		return nil, ErrForbidden
	}
	return d, nil
}

// Ask returns the draft and a fresh state that the answer to the confirmation dialog must carry.
func (s *Store) Ask(who auth.Identity, code string) (Draft, string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	d, err := s.find(who, code)
	if err != nil {
		return Draft{}, "", err
	}
	d.state = rand.Text()
	shown := d.Draft
	shown.Fields = maps.Clone(d.Fields)
	return shown, d.state, nil
}

// Confirm writes the draft if the state is the one issued by Ask and the employee accepted.
func (s *Store) Confirm(who auth.Identity, code, state string, accepted bool) (Written, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	d, err := s.find(who, code)
	if err != nil {
		return Written{}, err
	}
	if d.state == "" || subtle.ConstantTimeCompare([]byte(state), []byte(d.state)) != 1 {
		return Written{}, ErrUnconfirmed
	}
	// The state is good for one answer.
	d.state = ""
	if !accepted {
		return Written{}, ErrUnconfirmed
	}
	delete(s.drafts, code)
	s.counts[d.System]++
	id := strings.ToUpper(d.System) + "-" + strconv.Itoa(s.counts[d.System])
	s.written = append(s.written, record{id: id, author: who.Subject, action: d.Action, fields: d.Fields})
	// Field values are the employee's text and stay out of the log.
	slog.Info("action written", "system", d.System, "action", d.Action, "id", id, "author", who.Subject)
	return Written{System: d.System, ID: id, Author: who.Subject}, nil
}

// Decline drops a draft that the employee refused.
func (s *Store) Decline(who auth.Identity, code, state string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	d, err := s.find(who, code)
	if err != nil {
		return err
	}
	if d.state != "" && subtle.ConstantTimeCompare([]byte(state), []byte(d.state)) == 1 {
		delete(s.drafts, code)
	}
	return ErrUnconfirmed
}

// message is the dialog text; quoting keeps a value from imitating another line.
func message(d Draft) string {
	var b strings.Builder
	fmt.Fprintf(&b, "Confirm %s in %s:", d.Action, d.System)
	for _, name := range slices.Sorted(maps.Keys(d.Fields)) {
		fmt.Fprintf(&b, "\n%s: %s", name, strconv.Quote(d.Fields[name]))
	}
	return b.String()
}
