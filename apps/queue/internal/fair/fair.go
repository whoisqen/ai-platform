// Package fair shares model capacity between departments.
package fair

import (
	"context"
	"errors"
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
	MaxInFlightPerDepartment int // 0 means no limit
}

type Request struct {
	Pool, Department, Model string
	Priority                bool
}

type Stat struct {
	Pool, Department  string
	Waiting, InFlight int
}

type Scheduler struct{}

func New(Limits) *Scheduler { return &Scheduler{} }

func (s *Scheduler) Acquire(context.Context, Request) (func(), error) {
	return nil, errors.New("not implemented")
}

func (s *Scheduler) Close() {}

func (s *Scheduler) Stats() []Stat { return nil }
