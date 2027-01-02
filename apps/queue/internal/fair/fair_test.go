package fair

import (
	"context"
	"errors"
	"slices"
	"sync"
	"testing"
	"time"
)

func limits(concurrency int) Limits {
	return Limits{Pools: []Pool{{Name: "p", Concurrency: concurrency}}, MaxWaiting: 1000, MaxWaitingPerDepartment: 1000}
}

func req(department string) Request {
	return Request{Pool: "p", Department: department, Model: "general"}
}

func waiting(s *Scheduler) int {
	n := 0
	for _, stat := range s.Stats() {
		n += stat.Waiting
	}
	return n
}

func eventually(t *testing.T, ok func() bool) {
	t.Helper()
	for deadline := time.Now().Add(3 * time.Second); !ok(); time.Sleep(time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("condition not reached")
		}
	}
}

type grant struct {
	name    string
	release func()
}

// enqueue starts one waiter and returns only after the scheduler holds it, so the order is known.
func enqueue(t *testing.T, s *Scheduler, name string, r Request, grants chan grant) {
	t.Helper()
	before := waiting(s)
	go func() {
		release, err := s.Acquire(context.Background(), r)
		if err != nil {
			t.Error(err)
			return
		}
		grants <- grant{name, release}
	}()
	eventually(t, func() bool { return waiting(s) == before+1 })
}

func must(t *testing.T, s *Scheduler, r Request) func() {
	t.Helper()
	release, err := s.Acquire(context.Background(), r)
	if err != nil {
		t.Fatal(err)
	}
	return release
}

func next(t *testing.T, grants chan grant) grant {
	t.Helper()
	select {
	case g := <-grants:
		return g
	case <-time.After(3 * time.Second):
		t.Fatal("no request was admitted")
		return grant{}
	}
}

// drain releases the held slot and then every admitted request, returning the admission order.
func drain(t *testing.T, held func(), grants chan grant, n int) []string {
	t.Helper()
	var order []string
	for range n {
		held()
		g := next(t, grants)
		order = append(order, g.name)
		held = g.release
	}
	held()
	return order
}

func TestSingleRequestDoesNotWaitForAHundred(t *testing.T) {
	s := New(limits(1))
	held := must(t, s, req("developers"))
	grants := make(chan grant, 101)
	for range 100 {
		enqueue(t, s, "developers", req("developers"), grants)
	}
	enqueue(t, s, "support", req("support"), grants)
	order := drain(t, held, grants, 101)
	if i := slices.Index(order, "support"); i > 1 {
		t.Fatalf("support was admitted at position %d", i)
	}
}

func TestDepartmentsTakeTurns(t *testing.T) {
	s := New(limits(1))
	held := must(t, s, req("hr"))
	grants := make(chan grant, 9)
	for _, d := range []string{"a", "a", "a", "b", "b", "b", "c", "c", "c"} {
		enqueue(t, s, d, req(d), grants)
	}
	want := []string{"a", "b", "c", "a", "b", "c", "a", "b", "c"}
	if got := drain(t, held, grants, 9); !slices.Equal(got, want) {
		t.Fatalf("order %v, want %v", got, want)
	}
}

func TestPriorityRequestsAreServedFirstAndTakeTurns(t *testing.T) {
	s := New(limits(1))
	held := must(t, s, req("hr"))
	grants := make(chan grant, 6)
	for _, name := range []string{"a-other", "b-other"} {
		enqueue(t, s, name, req(name[:1]), grants)
	}
	for _, name := range []string{"a-code1", "a-code2", "b-code1", "c-code1"} {
		r := req(name[:1])
		r.Priority = true
		enqueue(t, s, name, r, grants)
	}
	want := []string{"a-code1", "b-code1", "c-code1", "a-code2", "a-other", "b-other"}
	if got := drain(t, held, grants, 6); !slices.Equal(got, want) {
		t.Fatalf("order %v, want %v", got, want)
	}
}

func TestPoolsAreIndependent(t *testing.T) {
	l := limits(1)
	l.Pools = append(l.Pools, Pool{Name: "q", Concurrency: 1})
	s := New(l)
	defer must(t, s, req("a"))()
	must(t, s, Request{Pool: "q", Department: "a"})()
}

func TestModelLimitDoesNotBlockOtherModelsOfThePool(t *testing.T) {
	l := limits(3)
	l.Pools[0].ModelConcurrency = map[string]int{"reasoning": 1}
	s := New(l)
	reasoning := Request{Pool: "p", Department: "a", Model: "reasoning"}
	held := must(t, s, reasoning)
	grants := make(chan grant, 1)
	enqueue(t, s, "second", reasoning, grants)
	must(t, s, Request{Pool: "p", Department: "a", Model: "code", Priority: true})()
	must(t, s, Request{Pool: "p", Department: "b", Model: "general"})()
	held()
	next(t, grants).release()
}

func TestDepartmentInFlightLimit(t *testing.T) {
	l := limits(3)
	l.MaxInFlightPerDepartment = 1
	s := New(l)
	held := must(t, s, req("a"))
	grants := make(chan grant, 1)
	enqueue(t, s, "a", req("a"), grants)
	must(t, s, req("b"))()
	held()
	next(t, grants).release()
}

func TestOverflow(t *testing.T) {
	l := limits(1)
	l.MaxWaiting, l.MaxWaitingPerDepartment = 2, 1
	s := New(l)
	defer must(t, s, req("a"))()
	grants := make(chan grant, 2)
	enqueue(t, s, "a", req("a"), grants)
	if _, err := s.Acquire(context.Background(), req("a")); !errors.Is(err, ErrDepartmentFull) {
		t.Fatalf("got %v, want ErrDepartmentFull", err)
	}
	enqueue(t, s, "b", req("b"), grants)
	if _, err := s.Acquire(context.Background(), req("c")); !errors.Is(err, ErrQueueFull) {
		t.Fatalf("got %v, want ErrQueueFull", err)
	}
	if got := waiting(s); got != 2 {
		t.Fatalf("waiting %d, want 2", got)
	}
}

func TestAFreeSlotIsNotRefusedByAFullQueue(t *testing.T) {
	l := limits(1)
	l.MaxWaiting, l.MaxWaitingPerDepartment = 0, 0
	s := New(l)
	must(t, s, req("a"))()
}

func TestCancelledWaiterLeavesTheQueue(t *testing.T) {
	s := New(limits(1))
	held := must(t, s, req("a"))
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error)
	go func() {
		_, err := s.Acquire(ctx, req("a"))
		done <- err
	}()
	eventually(t, func() bool { return waiting(s) == 1 })
	cancel()
	if err := <-done; !errors.Is(err, context.Canceled) {
		t.Fatalf("got %v", err)
	}
	if waiting(s) != 0 {
		t.Fatal("the cancelled request still waits")
	}
	held()
	must(t, s, req("b"))()
}

func TestCloseRejectsWaitingAndNewRequests(t *testing.T) {
	s := New(limits(1))
	held := must(t, s, req("a"))
	done := make(chan error)
	go func() {
		_, err := s.Acquire(context.Background(), req("a"))
		done <- err
	}()
	eventually(t, func() bool { return waiting(s) == 1 })
	s.Close()
	if err := <-done; !errors.Is(err, ErrClosed) {
		t.Fatalf("got %v", err)
	}
	if _, err := s.Acquire(context.Background(), req("b")); !errors.Is(err, ErrClosed) {
		t.Fatalf("got %v", err)
	}
	held()
}

func TestNoSlotIsLostUnderCancellation(t *testing.T) {
	s := New(limits(4))
	var wg sync.WaitGroup
	for i := range 500 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ctx, cancel := context.WithTimeout(context.Background(), time.Duration(i%5)*time.Millisecond)
			defer cancel()
			if release, err := s.Acquire(ctx, req([]string{"a", "b"}[i%2])); err == nil {
				time.Sleep(time.Millisecond)
				release()
				release() // a second release is ignored
			}
		}()
	}
	wg.Wait()
	for _, stat := range s.Stats() {
		if stat.Waiting != 0 || stat.InFlight != 0 {
			t.Fatalf("left over: %+v", stat)
		}
	}
	for range 4 {
		must(t, s, req("a"))
	}
}
