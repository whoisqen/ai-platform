// Package fair shares model capacity between departments.
package fair

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"sync"
)

var (
	ErrQueueFull      = errors.New("the queue is full")
	ErrDepartmentFull = errors.New("the queue of the department is full")
	ErrClosed         = errors.New("the queue is shutting down")
)

type Pool struct {
	Name        string
	Concurrency int
	// ModelConcurrency optionally caps single models inside the pool.
	ModelConcurrency map[string]int
}

type Limits struct {
	Pools                    []Pool
	MaxWaiting               int
	MaxWaitingPerDepartment  int
	MaxInFlightPerDepartment int // per pool, 0 means no limit
}

type Request struct {
	Pool, Department, Model string
	Priority                bool
}

type Stat struct {
	Pool, Department  string
	Waiting, InFlight int
}

type waiter struct {
	Request
	granted bool
	done    chan error
}

// class holds the waiting requests of one priority; order is the turn of the departments.
type class struct {
	order  []string
	queues map[string][]*waiter
}

type pool struct {
	Pool
	running  int
	models   map[string]int
	waiting  map[string]int
	inFlight map[string]int
	classes  [2]class
}

// Scheduler admits requests in round-robin turns of the departments, priority requests first.
type Scheduler struct {
	mu          sync.Mutex
	limits      Limits
	pools       map[string]*pool
	waiting     int
	departments map[string]int
	closed      bool
}

func New(limits Limits) *Scheduler {
	s := &Scheduler{limits: limits, pools: map[string]*pool{}, departments: map[string]int{}}
	for _, p := range limits.Pools {
		state := &pool{Pool: p, models: map[string]int{}, waiting: map[string]int{}, inFlight: map[string]int{}}
		for i := range state.classes {
			state.classes[i].queues = map[string][]*waiter{}
		}
		s.pools[p.Name] = state
	}
	return s
}

// Acquire waits for a slot and returns the function that frees it.
func (s *Scheduler) Acquire(ctx context.Context, r Request) (func(), error) {
	w := &waiter{Request: r, done: make(chan error, 1)}
	p, err := s.enqueue(w)
	if err != nil {
		return nil, err
	}
	release := sync.OnceFunc(func() { s.release(p, w) })
	select {
	case err := <-w.done:
		if err != nil {
			return nil, err
		}
		return release, nil
	case <-ctx.Done():
		s.mu.Lock()
		granted := w.granted
		if !granted {
			s.remove(p, w)
		}
		s.mu.Unlock()
		if granted {
			release()
		}
		return nil, ctx.Err()
	}
}

func (s *Scheduler) enqueue(w *waiter) (*pool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed {
		return nil, ErrClosed
	}
	p, ok := s.pools[w.Pool]
	if !ok {
		return nil, fmt.Errorf("unknown pool %q", w.Pool)
	}
	c := &p.classes[w.class()]
	if len(c.queues[w.Department]) == 0 {
		c.order = append(c.order, w.Department)
	}
	c.queues[w.Department] = append(c.queues[w.Department], w)
	s.count(p, w.Department, 1)
	s.dispatch(p)
	if w.granted {
		return p, nil
	}
	// The limits apply only to requests that have to wait.
	switch {
	case s.departments[w.Department] > s.limits.MaxWaitingPerDepartment:
		s.remove(p, w)
		return nil, ErrDepartmentFull
	case s.waiting > s.limits.MaxWaiting:
		s.remove(p, w)
		return nil, ErrQueueFull
	}
	return p, nil
}

func (w *waiter) class() int {
	if w.Priority {
		return 0
	}
	return 1
}

func (s *Scheduler) count(p *pool, department string, n int) {
	p.waiting[department] += n
	s.departments[department] += n
	s.waiting += n
}

// remove takes a waiting request out of its queue; a request that is not there is ignored.
func (s *Scheduler) remove(p *pool, w *waiter) {
	c := &p.classes[w.class()]
	queue := c.queues[w.Department]
	i := slices.Index(queue, w)
	if i < 0 {
		return
	}
	c.queues[w.Department] = slices.Delete(queue, i, i+1)
	if len(c.queues[w.Department]) == 0 {
		c.order = slices.DeleteFunc(c.order, func(d string) bool { return d == w.Department })
	}
	s.count(p, w.Department, -1)
}

func (s *Scheduler) dispatch(p *pool) {
	for p.running < p.Concurrency {
		w := s.next(p)
		if w == nil {
			return
		}
		p.running++
		p.models[w.Model]++
		p.inFlight[w.Department]++
		w.granted = true
		w.done <- nil
	}
}

// next takes the first request that may run and moves its department to the end of the turn.
func (s *Scheduler) next(p *pool) *waiter {
	limit := s.limits.MaxInFlightPerDepartment
	for i := range p.classes {
		c := &p.classes[i]
		for _, department := range c.order {
			if limit > 0 && p.inFlight[department] >= limit {
				continue
			}
			for _, w := range c.queues[department] {
				if most, capped := p.ModelConcurrency[w.Model]; capped && p.models[w.Model] >= most {
					continue
				}
				s.remove(p, w)
				if len(c.queues[department]) > 0 {
					c.order = append(slices.DeleteFunc(c.order, func(d string) bool { return d == department }), department)
				}
				return w
			}
		}
	}
	return nil
}

func (s *Scheduler) release(p *pool, w *waiter) {
	s.mu.Lock()
	defer s.mu.Unlock()
	p.running--
	p.models[w.Model]--
	p.inFlight[w.Department]--
	s.dispatch(p)
}

// Close rejects every waiting and new request; admitted requests are not touched.
func (s *Scheduler) Close() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.closed = true
	for _, p := range s.pools {
		for _, c := range p.classes {
			for _, queue := range c.queues {
				for _, w := range slices.Clone(queue) {
					s.remove(p, w)
					w.done <- ErrClosed
				}
			}
		}
	}
}

// Stats reports every pool and department seen so far.
func (s *Scheduler) Stats() []Stat {
	s.mu.Lock()
	defer s.mu.Unlock()
	var stats []Stat
	for name, p := range s.pools {
		// Every seen department has an entry in waiting: a request is counted there before it runs.
		for department, waiting := range p.waiting {
			stats = append(stats, Stat{name, department, waiting, p.inFlight[department]})
		}
	}
	return stats
}
