package infra

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

const canary = "canary-9f3b"

type bearer string

func (b bearer) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Authorization", "Bearer "+string(b))
	return http.DefaultTransport.RoundTrip(r)
}

// fake is a backend that records requests and answers by path.
type fake struct {
	mu       sync.Mutex
	requests []*http.Request
	replies  map[string]string
	status   int
}

func (f *fake) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	f.requests = append(f.requests, r.Clone(context.Background()))
	reply, ok := f.replies[r.URL.Path]
	status := f.status
	f.mu.Unlock()
	switch {
	case status != 0:
		w.Header().Set("Location", "/elsewhere")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(canary))
	case !ok:
		w.WriteHeader(http.StatusNotFound)
	default:
		_, _ = w.Write([]byte(reply))
	}
}

func (f *fake) seen() []*http.Request {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]*http.Request(nil), f.requests...)
}

func start(t *testing.T, replies map[string]string) (*fake, string) {
	t.Helper()
	f := &fake{replies: replies}
	web := httptest.NewServer(f)
	t.Cleanup(web.Close)
	return f, web.URL
}

func file(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "f")
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

// session serves the infra tools behind real token verification for one employee of the group.
func session(t *testing.T, env Environment, group string) (*mcp.ClientSession, error) {
	t.Helper()
	backend, err := New(Config{Environments: map[string]Environment{"local": env}})
	if err != nil {
		t.Fatal(err)
	}
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	set := jose.JSONWebKeySet{Keys: []jose.JSONWebKey{{Key: &key.PublicKey, KeyID: "k", Algorithm: "RS256", Use: "sig"}}}
	issuer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(set)
	}))
	t.Cleanup(issuer.Close)
	server := auth.NewServer("infra")
	Register(server, backend)
	handler, err := auth.Handler("infra", auth.Config{Issuer: issuer.URL, JWKSURL: issuer.URL, Audience: "mcp"}, server)
	if err != nil {
		t.Fatal(err)
	}
	web := httptest.NewServer(handler)
	t.Cleanup(web.Close)
	signer, err := jose.NewSigner(jose.SigningKey{Algorithm: jose.RS256, Key: key}, (&jose.SignerOptions{}).WithHeader("kid", "k"))
	if err != nil {
		t.Fatal(err)
	}
	payload, _ := json.Marshal(map[string]any{
		"iss": issuer.URL, "aud": "mcp", "sub": "dev-1", "exp": time.Now().Add(time.Minute).Unix(), "groups": []string{group},
	})
	signed, err := signer.Sign(payload)
	if err != nil {
		t.Fatal(err)
	}
	token, err := signed.CompactSerialize()
	if err != nil {
		t.Fatal(err)
	}
	client := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "0"}, nil)
	s, err := client.Connect(context.Background(), &mcp.StreamableClientTransport{
		Endpoint: web.URL, HTTPClient: &http.Client{Transport: bearer(token)}, DisableStandaloneSSE: true,
	}, nil)
	if err == nil {
		t.Cleanup(func() { _ = s.Close() })
	}
	return s, err
}

func connect(t *testing.T, env Environment) *mcp.ClientSession {
	t.Helper()
	s, err := session(t, env, "developers")
	if err != nil {
		t.Fatal(err)
	}
	return s
}

// use returns the whole result as text and whether it is an error.
func use(t *testing.T, s *mcp.ClientSession, tool string, arguments map[string]any) (string, bool) {
	t.Helper()
	result, err := s.CallTool(context.Background(), &mcp.CallToolParams{Name: tool, Arguments: arguments})
	if err != nil {
		t.Fatal(err)
	}
	body, err := json.Marshal(result)
	if err != nil {
		t.Fatal(err)
	}
	return string(body), result.IsError
}

func want(t *testing.T, text string, parts ...string) {
	t.Helper()
	for _, part := range parts {
		if !strings.Contains(text, part) {
			t.Errorf("missing %q in %s", part, text)
		}
	}
}

func never(t *testing.T, text string, parts ...string) {
	t.Helper()
	for _, part := range parts {
		if strings.Contains(text, part) {
			t.Errorf("leaked %q in %s", part, text)
		}
	}
}

func kube(t *testing.T, replies map[string]string) (*fake, Environment) {
	f, url := start(t, replies)
	return f, Environment{Kubernetes: &Service{URL: url, TokenFile: file(t, "kube-token\n")}}
}

const pods = `{"items":[{"metadata":{"name":"api-1","namespace":"shop","annotations":{"a":"canary-9f3b"}},
 "spec":{"nodeName":"n1","containers":[{"name":"api","image":"registry.test/api:1.2","env":[{"name":"X","value":"canary-9f3b"}],"args":["canary-9f3b"],"command":["canary-9f3b"]}]},
 "status":{"phase":"Running","containerStatuses":[{"name":"api","image":"registry.test/api:1.2","ready":false,"restartCount":4,
 "state":{"waiting":{"reason":"CrashLoopBackOff","message":"canary-9f3b"}}}]}}]}`

func TestStateReturnsAllowedFieldsOnly(t *testing.T) {
	f, env := kube(t, map[string]string{"/api/v1/pods": pods})
	text, isError := use(t, connect(t, env), "infra_state", map[string]any{"environment": "local", "kind": "pods"})
	if isError {
		t.Fatal(text)
	}
	want(t, text, "api-1", "shop", "Running", "registry.test/api:1.2", "CrashLoopBackOff")
	never(t, text, canary)
	for _, r := range f.seen() {
		if r.Method != http.MethodGet || r.Header.Get("Authorization") != "Bearer kube-token" {
			t.Errorf("request %s with %q", r.Method, r.Header.Get("Authorization"))
		}
	}
}

func TestStateFiltersByNameAndMasksEventMessages(t *testing.T) {
	_, env := kube(t, map[string]string{"/api/v1/events": `{"items":[
	 {"type":"Warning","reason":"BackOff","message":"failed with password=canary-9f3b","count":3,"involvedObject":{"kind":"Pod","name":"api-1"}},
	 {"type":"Normal","reason":"Pulled","message":"other-object","involvedObject":{"kind":"Pod","name":"web-1"}}]}`})
	text, _ := use(t, connect(t, env), "infra_state", map[string]any{"environment": "local", "kind": "events", "name": "api-1"})
	want(t, text, "BackOff", "[REDACTED]")
	never(t, text, canary, "other-object")
}

func TestSecretsAndUnknownThingsAreRefusedWithoutARequest(t *testing.T) {
	f, env := kube(t, map[string]string{"/api/v1/secrets": `{"items":[{"metadata":{"name":"canary-9f3b"}}]}`})
	s := connect(t, env)
	for _, arguments := range []map[string]any{
		{"environment": "local", "kind": "secrets"},
		{"environment": "local", "kind": "configmaps"},
		{"environment": "local", "kind": "pods/api-1/exec"},
		{"environment": "prod", "kind": "pods"},
		{"environment": "../local", "kind": "pods"},
		{"environment": "local", "kind": "pods", "name": "a/../../secrets"},
		{"environment": "local", "kind": "pods", "name": "a?watch=true"},
	} {
		text, isError := use(t, s, "infra_state", arguments)
		if !isError {
			t.Errorf("%v accepted: %s", arguments, text)
		}
		never(t, text, canary)
	}
	for _, service := range []string{"a/b", "a,b=c", `a"}`, "..", "A B", ""} {
		for _, tool := range []string{"infra_logs", "infra_metrics"} {
			if text, isError := use(t, s, tool, map[string]any{"environment": "local", "service": service}); !isError {
				t.Errorf("%s %q accepted: %s", tool, service, text)
			}
		}
	}
	if len(f.seen()) != 0 {
		t.Errorf("backend was called %d times", len(f.seen()))
	}
}

func TestOnlyDevelopersAndAdminsGetIn(t *testing.T) {
	_, env := kube(t, nil)
	if _, err := session(t, env, "sales"); err == nil {
		t.Fatal("sales connected")
	}
}

func TestEveryKindIsGrantedByTheAgentRole(t *testing.T) {
	role, err := os.ReadFile("../../../../platform/security/agent-access/role.yaml")
	if err != nil {
		t.Fatal(err)
	}
	granted := map[string]bool{}
	lines := regexp.MustCompile(`apiGroups: \[("?)([\w.]*)("?)\]\s*\n\s*resources: \[([^\]]*)\]`)
	for _, m := range lines.FindAllStringSubmatch(string(role), -1) {
		for _, resource := range strings.Split(m[4], ",") {
			granted[m[2]+"/"+strings.TrimSpace(resource)] = true
		}
	}
	if len(kubeKinds) == 0 || !granted["/pods/log"] {
		t.Fatalf("role not read: %v", granted)
	}
	for kind, path := range kubeKinds {
		parts := strings.Split(strings.Trim(path, "/"), "/")
		group := ""
		if parts[0] == "apis" {
			group = parts[1]
		}
		if !granted[group+"/"+parts[len(parts)-1]] || parts[len(parts)-1] != kind {
			t.Errorf("%s reads %s, which the role does not grant", kind, path)
		}
	}
}

func TestLogsAreMaskedAndBounded(t *testing.T) {
	logs := "ready\ndb password=canary-9f3b\n-----BEGIN PRIVATE " + "KEY-----\ncanary-9f3bMIIBVgIBADANBg\n-----END PRIVATE KEY-----\n"
	f, env := kube(t, map[string]string{"/api/v1/pods": pods, "/api/v1/namespaces/shop/pods/api-1/log": logs})
	text, isError := use(t, connect(t, env), "infra_logs", map[string]any{"environment": "local", "service": "api", "since": "30m"})
	if isError {
		t.Fatal(text)
	}
	want(t, text, "ready", "[REDACTED]")
	never(t, text, canary)
	seen := f.seen()
	if len(seen) != 2 || seen[0].URL.Query().Get("labelSelector") != "app.kubernetes.io/name=api" {
		t.Fatalf("requests %v", seen)
	}
	q := seen[1].URL.Query()
	if q.Get("sinceSeconds") != "1800" || q.Get("container") != "api" || q.Get("limitBytes") == "" || q.Get("tailLines") == "" || q.Has("follow") {
		t.Errorf("log query %v", q)
	}
}

func TestSinceIsChecked(t *testing.T) {
	_, env := kube(t, nil)
	s := connect(t, env)
	for _, since := range []string{"yesterday", "-1h", "0s", "25h"} {
		text, isError := use(t, s, "infra_logs", map[string]any{"environment": "local", "service": "api", "since": since})
		if !isError || !strings.Contains(text, "invalid_query") {
			t.Errorf("since %q: %s", since, text)
		}
	}
}

func TestArgoApplicationsWithoutValues(t *testing.T) {
	f, url := start(t, map[string]string{"/api/v1/applications": `{"items":[{"metadata":{"name":"shop"},
	 "spec":{"destination":{"namespace":"shop"},"source":{"repoURL":"https://u:canary-9f3b@git.test/r","path":"apps/shop","targetRevision":"main","helm":{"values":"password: canary-9f3b"}}},
	 "status":{"sync":{"status":"Synced","revision":"abc123"},"health":{"status":"Healthy"}}}]}`})
	env := Environment{ArgoCD: &Service{URL: url, TokenFile: file(t, "argo-token")}}
	text, isError := use(t, connect(t, env), "infra_state", map[string]any{"environment": "local", "kind": "applications"})
	if isError {
		t.Fatal(text)
	}
	want(t, text, "Synced", "Healthy", "abc123", "apps/shop")
	never(t, text, canary)
	if got := f.seen()[0].Header.Get("Authorization"); got != "Bearer argo-token" {
		t.Errorf("authorization %q", got)
	}
}

func TestTofuStateKeepsAllowedAttributesOnly(t *testing.T) {
	state := `{"format_version":"1.0","values":{"outputs":{"o":{"value":"canary-9f3b"}},"root_module":{
	 "resources":[{"address":"nebius_disk.a","mode":"managed","type":"nebius_disk","name":"a",
	   "values":{"name":"disk-a","zone":"z1","secret_key":"canary-9f3b","user_data":"canary-9f3b","version":"canary-9f3b"},
	   "sensitive_values":{"version":true}}],
	 "child_modules":[{"resources":[{"address":"module.k.random_password.p","mode":"managed","type":"random_password","name":"p",
	   "values":{"result":"canary-9f3b","name":{"nested":"canary-9f3b"}}}]}]}}}`
	env := Environment{TofuStateFiles: []string{file(t, state)}}
	text, isError := use(t, connect(t, env), "infra_state", map[string]any{"environment": "local", "kind": "resources"})
	if isError {
		t.Fatal(text)
	}
	want(t, text, "nebius_disk.a", "disk-a", "z1", "module.k.random_password.p")
	never(t, text, canary, "user_data", "secret_key")
}

func TestLocalMetricsComeFromPrometheus(t *testing.T) {
	f, url := start(t, map[string]string{
		"/api/v1/query_range": `{"status":"success","data":{"result":[{"metric":{"pod":"api-1"},"values":[[1,"2"],[2,"3"]]}]}}`,
		"/api/v1/query": `{"status":"success","data":{"result":[
		 {"metric":{"alertname":"service.up","job":"api","severity":"page"},"value":[1,"1"]},
		 {"metric":{"alertname":"other-alert","job":"web"},"value":[1,"1"]}]}}`,
	})
	env := Environment{Prometheus: &Service{URL: url}}
	text, isError := use(t, connect(t, env), "infra_metrics", map[string]any{"environment": "local", "service": "api"})
	if isError {
		t.Fatal(text)
	}
	want(t, text, "restarts", "service.up", "api-1")
	never(t, text, "other-alert")
	for _, r := range f.seen() {
		if q := r.URL.Query().Get("query"); !strings.HasPrefix(q, "ALERTS") && !strings.Contains(q, `"api`) {
			t.Errorf("query %q does not name the service", q)
		}
	}
}

func TestProdMetricsComeFromDatadog(t *testing.T) {
	f, url := start(t, map[string]string{
		"/api/v1/query":   `{"status":"ok","series":[{"metric":"kubernetes.memory.usage","scope":"kube_app_name:api","pointlist":[[1,5],[2,7]]}]}`,
		"/api/v1/monitor": `[{"name":"API memory","overall_state":"Alert","message":"canary-9f3b"}]`,
	})
	env := Environment{Datadog: &Datadog{URL: url, APIKeyFile: file(t, "api-key"), AppKeyFile: file(t, "app-key")}}
	text, isError := use(t, connect(t, env), "infra_metrics", map[string]any{"environment": "local", "service": "api"})
	if isError {
		t.Fatal(text)
	}
	want(t, text, "memory", "API memory", "Alert")
	never(t, text, canary, "api-key", "app-key")
	for _, r := range f.seen() {
		if r.Method != http.MethodGet || r.Header.Get("DD-API-KEY") != "api-key" || r.Header.Get("DD-APPLICATION-KEY") != "app-key" {
			t.Errorf("request %s %s", r.Method, r.URL.Path)
		}
	}
}

func TestBackendErrorsSayNothingAndRedirectsAreNotFollowed(t *testing.T) {
	f, env := kube(t, nil)
	f.status = http.StatusFound
	text, isError := use(t, connect(t, env), "infra_state", map[string]any{"environment": "local", "kind": "pods"})
	if !isError || !strings.Contains(text, "unavailable") {
		t.Fatal(text)
	}
	never(t, text, canary)
	if len(f.seen()) != 1 {
		t.Errorf("redirect followed: %d requests", len(f.seen()))
	}
}

func TestLoadRefusesBadConfiguration(t *testing.T) {
	good := `{"environments":{"local":{"prometheus":{"url":"http://prometheus.monitoring.svc:9090"}}}}`
	if _, err := Load(file(t, good)); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{
		`{"environments":{"local":{"promethus":{}}}}`,
		`{"environments":{}}`,
		`{"environments":{"local":{"kubernetes":{"url":"http://api.test","tokenFile":"/t"}}}}`,
		`{"environments":{"local":{"kubernetes":{"url":"https://u:p@api.test","tokenFile":"/t"}}}}`,
		`{"environments":{"local":{"prometheus":{"url":"http://p"},"datadog":{"url":"https://d","apiKeyFile":"/a","appKeyFile":"/b"}}}}`,
	} {
		cfg, err := Load(file(t, bad))
		if err == nil {
			_, err = New(cfg)
		}
		if err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

func TestStateShowsWhyAPodWasEvicted(t *testing.T) {
	_, env := kube(t, map[string]string{"/api/v1/pods": `{"items":[{"metadata":{"name":"api-1","namespace":"shop"},
	 "status":{"phase":"Failed","reason":"Evicted","message":"canary-9f3b"}}]}`})
	text, isError := use(t, connect(t, env), "infra_state", map[string]any{"environment": "local", "kind": "pods"})
	if isError {
		t.Fatal(text)
	}
	want(t, text, "Failed", "Evicted")
	never(t, text, canary)
}
