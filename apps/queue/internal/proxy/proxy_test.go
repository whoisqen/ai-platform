package proxy

import (
	"bufio"
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"

	"github.com/whoisqen/ai-platform/apps/queue/internal/fair"
	"github.com/whoisqen/ai-platform/apps/queue/internal/identity"
	"github.com/whoisqen/ai-platform/apps/queue/internal/identity/identitytest"
)

type env struct {
	t      *testing.T
	issuer *identitytest.TestIssuer
	queue  *fair.Scheduler
	reg    *prometheus.Registry
	url    string
	config Config
}

type options struct {
	limits fair.Limits
	config func(*Config)
}

func pools(concurrency int) fair.Limits {
	return fair.Limits{
		Pools:      []fair.Pool{{Name: "deepseek", Concurrency: concurrency}, {Name: "qwen", Concurrency: concurrency}},
		MaxWaiting: 1000, MaxWaitingPerDepartment: 1000,
	}
}

func newEnv(t *testing.T, o options, upstream http.HandlerFunc) *env {
	t.Helper()
	backend := httptest.NewServer(upstream)
	t.Cleanup(backend.Close)
	target, err := url.Parse(backend.URL)
	if err != nil {
		t.Fatal(err)
	}
	e := &env{t: t, issuer: identitytest.New(t), queue: fair.New(o.limits), reg: prometheus.NewRegistry()}
	verifier, err := identity.New(identity.Config{
		Issuer: identitytest.Issuer, JWKSURL: e.issuer.JWKSURL,
		Audiences: []string{"chat", "agent-api"}, Departments: identity.DefaultDepartments,
	})
	if err != nil {
		t.Fatal(err)
	}
	e.config = Config{
		Upstream:       target,
		Pools:          map[string]string{"code": "deepseek", "reasoning": "deepseek", "general": "qwen"},
		PriorityModels: []string{"code"},
		MaxBodyBytes:   1 << 20, MaxBufferedBytes: 4 << 20,
		BodyTimeout: 5 * time.Second, MaxWait: 30 * time.Second,
	}
	if o.config != nil {
		o.config(&e.config)
	}
	front := httptest.NewServer(New(e.config, verifier, e.queue, e.reg))
	t.Cleanup(front.Close)
	e.url = front.URL + "/v1/chat/completions"
	return e
}

type answer struct {
	status int
	body   string
	header http.Header
}

func (e *env) send(ctx context.Context, token, body string) (answer, error) {
	r, err := http.NewRequestWithContext(ctx, http.MethodPost, e.url, strings.NewReader(body))
	if err != nil {
		return answer{}, err
	}
	if token != "" {
		r.Header.Set("Authorization", "Bearer "+token)
	}
	response, err := http.DefaultClient.Do(r)
	if err != nil {
		return answer{}, err
	}
	defer response.Body.Close()
	data, err := io.ReadAll(response.Body)
	return answer{response.StatusCode, string(data), response.Header}, err
}

// async sends in the background and delivers the status, 0 for a transport error.
func (e *env) async(token, body string) chan answer {
	done := make(chan answer, 1)
	go func() {
		a, _ := e.send(context.Background(), token, body)
		done <- a
	}()
	return done
}

func (e *env) post(token, body string) answer {
	e.t.Helper()
	select {
	case a := <-e.async(token, body):
		return a
	case <-time.After(10 * time.Second):
		e.t.Fatal("no answer")
		return answer{}
	}
}

func (e *env) counts() (waiting, inFlight int) {
	for _, stat := range e.queue.Stats() {
		waiting += stat.Waiting
		inFlight += stat.InFlight
	}
	return waiting, inFlight
}

func (e *env) until(waiting, inFlight int) {
	e.t.Helper()
	for deadline := time.Now().Add(5 * time.Second); ; time.Sleep(time.Millisecond) {
		w, f := e.counts()
		if w == waiting && f == inFlight {
			return
		}
		if time.Now().After(deadline) {
			e.t.Fatalf("waiting %d, in flight %d; want %d, %d", w, f, waiting, inFlight)
		}
	}
}

func (e *env) metrics() string {
	w := httptest.NewRecorder()
	promhttp.HandlerFor(e.reg, promhttp.HandlerOpts{}).ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	return w.Body.String()
}

// gate is an upstream that holds every request until it is allowed to finish.
type gate struct {
	arrived chan string
	finish  chan struct{}
}

func newGate() *gate { return &gate{make(chan string, 1000), make(chan struct{}, 1000)} }

func (g *gate) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	body, _ := io.ReadAll(r.Body)
	g.arrived <- string(body)
	select {
	case <-g.finish:
		_, _ = io.WriteString(w, "ok")
	case <-r.Context().Done():
	}
}

func (g *gate) next(t *testing.T) string {
	t.Helper()
	select {
	case body := <-g.arrived:
		return body
	case <-time.After(5 * time.Second):
		t.Fatal("nothing reached the upstream")
		return ""
	}
}

const chat = `{"model":"general","messages":[]}`

func TestPassesTheRequestUnchanged(t *testing.T) {
	body := "{ \"messages\": [{\"content\":\"привіт \\u0041\"}],\n  \"model\" : \"code\", \"stream\":false }\n"
	var seen, authorization, path string
	e := newEnv(t, options{limits: pools(1)}, func(w http.ResponseWriter, r *http.Request) {
		data, _ := io.ReadAll(r.Body)
		seen, authorization, path = string(data), r.Header.Get("Authorization"), r.URL.Path
		w.Header().Set("X-Model", "qwen")
		w.WriteHeader(http.StatusForbidden)
		_, _ = io.WriteString(w, "gateway answer")
	})
	token := e.issuer.Token(t, "developers")
	a := e.post(token, body)
	if a.status != http.StatusForbidden || a.body != "gateway answer" || a.header.Get("X-Model") != "qwen" {
		t.Fatalf("answer %+v", a)
	}
	if seen != body || authorization != "Bearer "+token || path != "/v1/chat/completions" {
		t.Fatalf("upstream got %q %q %q", seen, authorization, path)
	}
}

func TestBurstOf115RequestsHasNoErrors(t *testing.T) {
	var running, peak, served atomic.Int32
	e := newEnv(t, options{limits: pools(8)}, func(w http.ResponseWriter, r *http.Request) {
		n := running.Add(1)
		for old := peak.Load(); n > old && !peak.CompareAndSwap(old, n); old = peak.Load() {
		}
		_, _ = io.Copy(io.Discard, r.Body)
		time.Sleep(20 * time.Millisecond)
		running.Add(-1)
		served.Add(1)
		_, _ = io.WriteString(w, "ok")
	})
	var tokens []string
	for _, group := range []string{"hr", "accounting", "management", "developers", "product", "support", "sales", "marketing"} {
		tokens = append(tokens, e.issuer.Token(t, group))
	}
	var wg sync.WaitGroup
	for i := range 115 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			a, err := e.send(context.Background(), tokens[i%len(tokens)], chat)
			if err != nil || a.status != http.StatusOK || a.body != "ok" {
				t.Errorf("request %d: %d %q %v", i, a.status, a.body, err)
			}
		}()
	}
	wg.Wait()
	if served.Load() != 115 || peak.Load() > 8 {
		t.Fatalf("served %d, peak %d", served.Load(), peak.Load())
	}
	e.until(0, 0)
}

func TestAnotherDepartmentAndCodeDoNotWaitForTheBacklog(t *testing.T) {
	g := newGate()
	e := newEnv(t, options{limits: pools(1)}, g.ServeHTTP)
	developers, support := e.issuer.Token(t, "developers"), e.issuer.Token(t, "support")
	var done []chan answer
	add := func(token, model, mark string) {
		waiting, inFlight := e.counts()
		done = append(done, e.async(token, `{"model":"`+model+`","mark":"`+mark+`"}`))
		if inFlight == 0 {
			e.until(waiting, 1)
		} else {
			e.until(waiting+1, inFlight)
		}
	}
	for range 11 {
		add(developers, "reasoning", "backlog")
	}
	add(support, "reasoning", "support")
	add(developers, "code", "code")
	var order []string
	for range done {
		body := g.next(t)
		order = append(order, body[strings.Index(body, `"mark":"`)+8:len(body)-2])
		g.finish <- struct{}{}
	}
	if order[1] != "code" || (order[2] != "support" && order[3] != "support") {
		t.Fatalf("order %v", order)
	}
	for _, d := range done {
		if a := <-d; a.status != http.StatusOK {
			t.Fatalf("answer %+v", a)
		}
	}
}

func TestStreamIsFlushedAtOnceAndCancellationReachesUpstream(t *testing.T) {
	cancelled := make(chan struct{})
	e := newEnv(t, options{limits: pools(1)}, func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = io.WriteString(w, "data: first\n")
		w.(http.Flusher).Flush()
		<-r.Context().Done()
		close(cancelled)
	})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	r, _ := http.NewRequestWithContext(ctx, http.MethodPost, e.url, strings.NewReader(chat))
	r.Header.Set("Authorization", "Bearer "+e.issuer.Token(t, "support"))
	timer := time.AfterFunc(5*time.Second, cancel)
	defer timer.Stop()
	response, err := http.DefaultClient.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	line, err := bufio.NewReader(response.Body).ReadString('\n')
	if err != nil || line != "data: first\n" {
		t.Fatalf("%q %v", line, err)
	}
	e.until(0, 1)
	cancel()
	select {
	case <-cancelled:
	case <-time.After(5 * time.Second):
		t.Fatal("the upstream request was not cancelled")
	}
	e.until(0, 0)
}

func TestCancelledWaiterNeverReachesUpstream(t *testing.T) {
	g := newGate()
	e := newEnv(t, options{limits: pools(1)}, g.ServeHTTP)
	token := e.issuer.Token(t, "support")
	first := e.async(token, chat)
	g.next(t)
	ctx, cancel := context.WithCancel(context.Background())
	gone := make(chan error)
	go func() {
		_, err := e.send(ctx, token, chat)
		gone <- err
	}()
	e.until(1, 1)
	cancel()
	<-gone
	e.until(0, 1)
	g.finish <- struct{}{}
	<-first
	e.until(0, 0)
	if len(g.arrived) != 0 {
		t.Fatal("a cancelled request reached the upstream")
	}
}

func TestOverflowAndMaxWait(t *testing.T) {
	g := newGate()
	limits := pools(1)
	limits.MaxWaiting, limits.MaxWaitingPerDepartment = 2, 1
	e := newEnv(t, options{limits: limits, config: func(c *Config) { c.MaxWait = 500 * time.Millisecond }}, g.ServeHTTP)
	support, sales, hr := e.issuer.Token(t, "support"), e.issuer.Token(t, "sales"), e.issuer.Token(t, "hr")
	first := e.async(support, chat)
	g.next(t)
	second := e.async(support, chat)
	e.until(1, 1)
	check := func(a answer, status int) {
		t.Helper()
		if a.status != status || a.header.Get("Retry-After") == "" {
			t.Fatalf("got %+v, want %d with Retry-After", a, status)
		}
	}
	check(e.post(support, chat), http.StatusTooManyRequests)
	third := e.async(sales, chat)
	e.until(2, 1)
	check(e.post(hr, chat), http.StatusServiceUnavailable)
	check(<-second, http.StatusServiceUnavailable)
	check(<-third, http.StatusServiceUnavailable)
	g.finish <- struct{}{}
	<-first
	e.until(0, 0)
	metrics := e.metrics()
	for _, want := range []string{
		`queue_rejected_total{department="support",pool="qwen",reason="department_full"} 1`,
		`queue_rejected_total{department="hr",pool="qwen",reason="queue_full"} 1`,
		`queue_rejected_total{department="sales",pool="qwen",reason="timeout"} 1`,
		`queue_wait_seconds_count{department="support",pool="qwen"} 1`,
		`queue_waiting{department="support",pool="qwen"} 0`,
		`queue_in_flight{department="support",pool="qwen"} 0`,
	} {
		if !strings.Contains(metrics, want) {
			t.Errorf("no %s in\n%s", want, metrics)
		}
	}
	if strings.Contains(metrics, "user-1") {
		t.Error("a user is in the metrics")
	}
}

func TestRefusedRequestsDoNotReachUpstream(t *testing.T) {
	var calls atomic.Int32
	e := newEnv(t, options{limits: pools(1), config: func(c *Config) { c.MaxBodyBytes = 1000 }},
		func(http.ResponseWriter, *http.Request) { calls.Add(1) })
	token := e.issuer.Token(t, "developers")
	long := `{"model":"general","x":"` + strings.Repeat("a", 1000) + `"}`
	for name, c := range map[string]struct {
		token, body string
		status      int
	}{
		"no token":       {"", chat, 401},
		"bad token":      {"abc", chat, 401},
		"no department":  {e.issuer.Token(t, "platform-admins"), chat, 403},
		"repeated model": {token, `{"model":"general","model":"code"}`, 400},
		"escaped repeat": {token, `{"model":"general","mod\u0065l":"code"}`, 400},
		"case repeat":    {token, `{"model":"general","Model":"code"}`, 400},
		"other case":     {token, `{"MODEL":"general"}`, 400},
		"no model":       {token, `{"messages":[{"model":"general"}]}`, 400},
		"not a string":   {token, `{"model":["general"]}`, 400},
		"not an object":  {token, `["model"]`, 400},
		"trailing data":  {token, chat + `{"model":"code"}`, 400},
		"empty":          {token, "", 400},
		"unknown model":  {token, `{"model":"other"}`, 404},
		"too large":      {token, long, 413},
	} {
		if a := e.post(c.token, c.body); a.status != c.status {
			t.Errorf("%s: status %d, want %d", name, a.status, c.status)
		}
	}
	r, _ := http.NewRequest(http.MethodPost, e.url, strings.NewReader(chat))
	r.Header.Set("Authorization", "Bearer "+token)
	r.Header.Set("Content-Encoding", "gzip")
	response, err := http.DefaultClient.Do(r)
	if err != nil || response.StatusCode != http.StatusUnsupportedMediaType {
		t.Fatalf("encoded body: %v %v", response, err)
	}
	// a chunked body has no declared length, so the limit must hold while reading
	r, _ = http.NewRequest(http.MethodPost, e.url, io.MultiReader(strings.NewReader(long)))
	r.Header.Set("Authorization", "Bearer "+token)
	if response, err = http.DefaultClient.Do(r); err != nil || response.StatusCode != http.StatusRequestEntityTooLarge {
		t.Fatalf("chunked body: %v %v", response, err)
	}
	if calls.Load() != 0 {
		t.Fatalf("%d refused requests reached the upstream", calls.Load())
	}
}

func TestBufferedBytesAreBoundedAndReturned(t *testing.T) {
	g := newGate()
	e := newEnv(t, options{limits: pools(1), config: func(c *Config) {
		c.MaxBodyBytes, c.MaxBufferedBytes = 200_000, 500_000
	}}, func(w http.ResponseWriter, r *http.Request) { g.ServeHTTP(w, r) })
	token := e.issuer.Token(t, "support")
	body := `{"model":"general","x":"` + strings.Repeat("a", 150_000) + `"}`
	first := e.async(token, body)
	if g.next(t) != body {
		t.Fatal("the large body changed")
	}
	// the sent body is released while its request is still in flight
	second := e.async(token, body)
	e.until(1, 1)
	third := e.async(token, body)
	e.until(2, 1)
	if a := e.post(token, body); a.status != http.StatusServiceUnavailable || a.header.Get("Retry-After") == "" {
		t.Fatalf("over the byte budget: %+v", a)
	}
	for _, done := range []chan answer{first, second, third} {
		g.finish <- struct{}{}
		if a := <-done; a.status != http.StatusOK {
			t.Fatalf("answer %+v", a)
		}
	}
	g.finish <- struct{}{}
	if a := e.post(token, body); a.status != http.StatusOK {
		t.Fatalf("the budget was not returned: %+v", a)
	}
}

func TestUnreachableUpstreamFreesTheSlot(t *testing.T) {
	e := newEnv(t, options{limits: pools(1), config: func(c *Config) {
		c.Upstream = &url.URL{Scheme: "http", Host: "127.0.0.1:1"}
	}}, func(http.ResponseWriter, *http.Request) {})
	for range 2 {
		if a := e.post(e.issuer.Token(t, "support"), chat); a.status != http.StatusBadGateway {
			t.Fatalf("answer %+v", a)
		}
	}
	e.until(0, 0)
}
