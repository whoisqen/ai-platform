package main

import (
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/whoisqen/ai-platform/apps/queue/internal/identity/identitytest"
)

func write(t *testing.T, text string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "config.json")
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func text(upstream, jwks string) string {
	return `{"upstream":"` + upstream + `","issuer":"` + identitytest.Issuer + `","jwksUrl":"` + jwks + `",
	"audiences":["chat","agent-api"],
	"pools":[{"name":"deepseek","models":["code","reasoning"],"concurrency":2,"modelConcurrency":{"reasoning":1}},
	         {"name":"qwen","models":["general"],"concurrency":1}]}`
}

func TestConfig(t *testing.T) {
	good := text("http://gateway:8080", "http://keycloak/certs")
	cfg, err := loadConfig(write(t, good))
	if err != nil {
		t.Fatal(err)
	}
	if cfg.MaxWaiting <= 0 || cfg.MaxWaitingPerDepartment <= 0 || time.Duration(cfg.MaxWait) <= 0 ||
		cfg.MaxBodyBytes != 200<<20 || cfg.MaxBufferedBytes < 2*cfg.MaxBodyBytes || len(cfg.Departments) != 8 {
		t.Fatalf("defaults: %+v", cfg)
	}
	replace := func(old, new string) string { return strings.Replace(good, old, new, 1) }
	for name, c := range map[string]struct{ text, want string }{
		"unknown field":   {replace(`"upstream"`, `"upstreams"`), "upstreams"},
		"upstream":        {replace("http://gateway:8080", "gateway"), "upstream"},
		"issuer":          {replace(identitytest.Issuer, ""), "issuer"},
		"no audience":     {replace(`"chat","agent-api"`, ""), "audiences"},
		"concurrency":     {replace(`"concurrency":1}`, `"concurrency":0}`), "concurrency"},
		"shared model":    {replace(`["general"]`, `["code"]`), "code"},
		"model limit":     {replace(`{"reasoning":1}`, `{"general":1}`), "modelConcurrency"},
		"duplicate pool":  {replace(`"name":"qwen"`, `"name":"deepseek"`), "pool"},
		"priority model":  {replace(`"audiences"`, `"priorityModels":["x"],"audiences"`), "priorityModels"},
		"body budget":     {replace(`"audiences"`, `"maxBufferedBytes":10,"audiences"`), "maxBufferedBytes"},
		"duration":        {replace(`"audiences"`, `"maxWait":"soon","audiences"`), "soon"},
		"negative":        {replace(`"audiences"`, `"maxWaiting":-1,"audiences"`), "maxWaiting"},
		"trailing object": {good + "{}", "after"},
	} {
		if _, err := loadConfig(write(t, c.text)); err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%s: got %v, want an error about %q", name, err, c.want)
		}
	}
	if _, err := loadConfig(""); err == nil || !strings.Contains(err.Error(), "QUEUE_CONFIG") {
		t.Errorf("no path: %v", err)
	}
}

func listen(t *testing.T) net.Listener {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	return l
}

func TestShutdownLetsInFlightRequestsFinish(t *testing.T) {
	arrived, finish := make(chan struct{}, 2), make(chan struct{})
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		arrived <- struct{}{}
		<-finish
		_, _ = io.WriteString(w, "done")
	}))
	defer upstream.Close()
	issuer := identitytest.New(t)
	cfg, err := loadConfig(write(t, text(upstream.URL, issuer.JWKSURL)))
	if err != nil {
		t.Fatal(err)
	}
	public, admin := listen(t), listen(t)
	ctx, stop := context.WithCancel(context.Background())
	defer stop()
	stopped := make(chan error, 1)
	go func() { stopped <- run(ctx, cfg, public, admin) }()

	status := func(path string) int {
		response, err := http.Get("http://" + admin.Addr().String() + path)
		if err != nil {
			return 0
		}
		defer response.Body.Close()
		return response.StatusCode
	}
	for path, want := range map[string]int{"/healthz": 200, "/readyz": 200, "/metrics": 200} {
		if got := status(path); got != want {
			t.Fatalf("%s: %d", path, got)
		}
	}
	token := issuer.Token(t, "support")
	send := func() chan string {
		done := make(chan string, 1)
		go func() {
			r, _ := http.NewRequest(http.MethodPost, "http://"+public.Addr().String()+"/v1/chat/completions",
				strings.NewReader(`{"model":"general"}`))
			r.Header.Set("Authorization", "Bearer "+token)
			response, err := http.DefaultClient.Do(r)
			if err != nil {
				done <- err.Error()
				return
			}
			defer response.Body.Close()
			body, _ := io.ReadAll(response.Body)
			done <- response.Status + " " + string(body)
		}()
		return done
	}
	running := send()
	<-arrived
	queued := send()
	time.Sleep(200 * time.Millisecond)
	stop()
	// the waiting request is sent away at once, the running one is still served
	if got := <-queued; !strings.HasPrefix(got, "503 ") {
		t.Fatalf("waiting request: %s", got)
	}
	if got := status("/readyz"); got != 503 {
		t.Fatalf("readyz while draining: %d", got)
	}
	close(finish)
	if got := <-running; got != "200 OK done" {
		t.Fatalf("running request: %s", got)
	}
	select {
	case err := <-stopped:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("run did not return")
	}
}
