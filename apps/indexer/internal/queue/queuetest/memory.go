package queuetest

import (
	"context"
	"maps"
	"slices"
	"sync"
	"time"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
)

// Memory is the fake store for unit tests.
type Memory struct {
	mu      sync.Mutex
	next    int64
	events  map[[2]string]*pending
	docs    map[[2]string]queue.State
	vectors map[[3]string][]float32
}

type pending struct {
	queue.Event
	target              string
	priority            int
	available, lockedTo time.Time
	queued              time.Time
}

// NewMemory returns an empty store.
func NewMemory() *Memory {
	return &Memory{events: map[[2]string]*pending{}, docs: map[[2]string]queue.State{}, vectors: map[[3]string][]float32{}}
}

// Pending counts events that are not finished.
func (m *Memory) Pending() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return len(m.events)
}

// MakeDue removes backoff delays.
func (m *Memory) MakeDue() {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, e := range m.events {
		e.available = time.Time{}
	}
}

func (m *Memory) Documents(_ context.Context, source string) (map[string]queue.State, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := map[string]queue.State{}
	for key, state := range m.docs {
		if key[0] == source {
			out[key[1]] = state
		}
	}
	return out, nil
}

func (m *Memory) Document(_ context.Context, source, path string) (queue.State, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.docs[[2]string{source, path}], nil
}

func (m *Memory) Sources(context.Context) ([]string, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	seen := map[string]bool{}
	for key := range m.docs {
		seen[key[0]] = true
	}
	return slices.Sorted(maps.Keys(seen)), nil
}

func (m *Memory) Enqueue(_ context.Context, changes []queue.Change) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, c := range changes {
		key := [2]string{c.Source, c.Path}
		e, ok := m.events[key]
		switch {
		case !ok:
			m.next++
			m.events[key] = &pending{Event: queue.Event{ID: m.next, Source: c.Source, Path: c.Path, Generation: 1}, target: c.Target, priority: c.Priority, queued: time.Now()}
		case e.target != c.Target:
			e.target, e.priority, e.available, e.Attempts = c.Target, min(e.priority, c.Priority), time.Time{}, 0
			e.Generation++
		}
	}
	return nil
}

func (m *Memory) Lag(context.Context) (time.Duration, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	var oldest time.Duration
	for _, e := range m.events {
		oldest = max(oldest, time.Since(e.queued))
	}
	return oldest, nil
}

func (m *Memory) Claim(_ context.Context, lease time.Duration, maxPriority int) (*queue.Event, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	now := time.Now()
	var best *pending
	for _, e := range m.events {
		if e.available.After(now) || e.lockedTo.After(now) || e.priority > maxPriority {
			continue
		}
		if best == nil || e.priority < best.priority || e.priority == best.priority && e.ID < best.ID {
			best = e
		}
	}
	if best == nil {
		return nil, nil
	}
	best.lockedTo = now.Add(lease)
	best.Attempts++
	claimed := best.Event
	claimed.Priority = best.priority
	return &claimed, nil
}

func (m *Memory) Done(_ context.Context, ev queue.Event, state *queue.State) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	key := [2]string{ev.Source, ev.Path}
	if state == nil {
		delete(m.docs, key)
	} else {
		m.docs[key] = *state
	}
	if e, ok := m.events[key]; ok {
		e.lockedTo = time.Time{}
		if e.Generation == ev.Generation {
			delete(m.events, key)
		}
	}
	return nil
}

func (m *Memory) Fail(_ context.Context, ev queue.Event, retry time.Duration, _ string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if e, ok := m.events[[2]string{ev.Source, ev.Path}]; ok {
		e.lockedTo = time.Time{}
		if e.Generation == ev.Generation {
			e.available = time.Now().Add(retry)
		}
	}
	return nil
}

func (m *Memory) SaveState(_ context.Context, source, path string, state queue.State) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.docs[[2]string{source, path}] = state
	return nil
}

func (m *Memory) Demote(_ context.Context, ev queue.Event) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if e, ok := m.events[[2]string{ev.Source, ev.Path}]; ok {
		e.lockedTo = time.Time{}
		if e.Generation == ev.Generation {
			e.priority, e.Attempts = queue.Normal, 0
		}
	}
	return nil
}

func (m *Memory) Superseded(_ context.Context, ev queue.Event) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	e, ok := m.events[[2]string{ev.Source, ev.Path}]
	return !ok || e.Generation != ev.Generation, nil
}

func (m *Memory) Vectors(_ context.Context, model, version string, hashes []string) (map[string][]float32, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := map[string][]float32{}
	for _, h := range hashes {
		if v, ok := m.vectors[[3]string{model, version, h}]; ok {
			out[h] = v
		}
	}
	return out, nil
}

func (m *Memory) SaveVectors(_ context.Context, model, version string, vectors map[string][]float32) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	for h, v := range vectors {
		m.vectors[[3]string{model, version, h}] = v
	}
	return nil
}
