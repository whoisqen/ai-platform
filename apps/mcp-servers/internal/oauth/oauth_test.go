package oauth

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/oauth2"
)

const canary = "canary-7a2e"

// provider is a fake authorization server and API of one system.
type provider struct {
	mu        sync.Mutex
	challenge string
	grants    []url.Values
	auth      []string
	issued    int
	expiresIn int
	fail      bool
}

func (p *provider) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	p.mu.Lock()
	defer p.mu.Unlock()
	switch r.URL.Path {
	case "/token":
		_ = r.ParseForm()
		p.grants = append(p.grants, r.PostForm)
		verified := true
		if r.PostForm.Get("grant_type") == "authorization_code" {
			sum := sha256.Sum256([]byte(r.PostForm.Get("code_verifier")))
			verified = base64.RawURLEncoding.EncodeToString(sum[:]) == p.challenge
		}
		if p.fail || !verified {
			// RFC 6749 errors are JSON.
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusBadRequest)
			_, _ = io.WriteString(w, `{"error":"invalid_grant","error_description":"`+canary+`"}`)
			return
		}
		p.issued++
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"access_token": canary + "-access-" + strconv.Itoa(p.issued), "token_type": "Bearer",
			"refresh_token": canary + "-refresh", "expires_in": p.expiresIn,
		})
	case "/api/redirect":
		http.Redirect(w, r, "/api/item", http.StatusFound)
	default:
		p.auth = append(p.auth, r.Header.Get("Authorization"))
	}
}

type memory struct {
	mu     sync.Mutex
	tokens map[string]*oauth2.Token
	err    error
}

func (m *memory) Load(_ context.Context, subject, system string) (*oauth2.Token, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	token, ok := m.tokens[subject+"/"+system]
	if !ok {
		return nil, ErrNoConsent
	}
	return token, m.err
}

func (m *memory) Save(_ context.Context, subject, system string, token *oauth2.Token) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.tokens[subject+"/"+system] = token
	return m.err
}

func (m *memory) Delete(_ context.Context, subject, system string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	delete(m.tokens, subject+"/"+system)
	return m.err
}

type setup struct {
	fake    *provider
	store   *memory
	service *Service
	url     string
	logs    *bytes.Buffer
}

func prepare(t *testing.T) *setup {
	t.Helper()
	fake := &provider{expiresIn: 3600}
	web := httptest.NewServer(fake)
	t.Cleanup(web.Close)
	logs := &bytes.Buffer{}
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(logs, &slog.HandlerOptions{Level: slog.LevelDebug})))
	t.Cleanup(func() { slog.SetDefault(previous) })
	store := &memory{tokens: map[string]*oauth2.Token{}}
	var providers []Provider
	for _, system := range []string{"jira", "crm", "helpdesk"} {
		providers = append(providers, Provider{System: system, ClientID: "platform", AuthURL: web.URL + "/authorize",
			TokenURL: web.URL + "/token", APIURL: web.URL + "/api", Scopes: []string{"write"}})
	}
	service, err := New("https://chat.test/oauth/callback", providers, store)
	if err != nil {
		t.Fatal(err)
	}
	return &setup{fake: fake, store: store, service: service, url: web.URL, logs: logs}
}

// start begins a consent and returns the state the provider would send back.
func (s *setup) start(t *testing.T, subject, system string) string {
	t.Helper()
	address, err := s.service.Start(subject, system)
	if err != nil {
		t.Fatal(err)
	}
	u, err := url.Parse(address)
	if err != nil {
		t.Fatal(err)
	}
	q := u.Query()
	for key, value := range map[string]string{"response_type": "code", "client_id": "platform", "scope": "write",
		"redirect_uri": "https://chat.test/oauth/callback", "code_challenge_method": "S256"} {
		if q.Get(key) != value {
			t.Errorf("%s = %q", key, q.Get(key))
		}
	}
	s.fake.mu.Lock()
	s.fake.challenge = q.Get("code_challenge")
	s.fake.mu.Unlock()
	if len(q.Get("state")) < 32 || q.Get("code_challenge") == "" || strings.Contains(address, subject) {
		t.Errorf("authorization URL %s", address)
	}
	return q.Get("state")
}

func (s *setup) quiet(t *testing.T, text string) {
	t.Helper()
	if strings.Contains(text+s.logs.String(), canary) {
		t.Errorf("token or provider reply exposed: %s %s", text, s.logs)
	}
}

func TestConsentPerEmployeeAndSystem(t *testing.T) {
	s := prepare(t)
	ctx := context.Background()
	for _, system := range []string{"jira", "crm", "helpdesk"} {
		if err := s.service.Finish(ctx, "alice", s.start(t, "alice", system), "code-1"); err != nil {
			t.Fatal(err)
		}
		client, err := s.service.Client("alice", system)
		if err != nil {
			t.Fatal(err)
		}
		response, err := client.Get(s.url + "/api/item")
		if err != nil {
			t.Fatal(err)
		}
		_ = response.Body.Close()
		if response.Request.Header.Get("Authorization") != "" {
			t.Errorf("%s: the response carries the token to the caller", system)
		}
	}
	if len(s.fake.auth) != 3 || s.fake.auth[0] != "Bearer "+canary+"-access-1" {
		t.Errorf("authorization %v", s.fake.auth)
	}
	client, err := s.service.Client("bob", "jira")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := client.Get(s.url + "/api/item"); !errors.Is(err, ErrNoConsent) {
		t.Errorf("bob: %v", err)
	}
	s.quiet(t, "")
}

func TestStateIsSingleUseAndBoundToTheSubject(t *testing.T) {
	s := prepare(t)
	ctx := context.Background()
	state := s.start(t, "alice", "jira")
	if err := s.service.Finish(ctx, "mallory", state, "code"); !errors.Is(err, ErrState) {
		t.Fatalf("another subject: %v", err)
	}
	// A state seen once is spent, also after a wrong subject.
	if err := s.service.Finish(ctx, "alice", state, "code"); !errors.Is(err, ErrState) {
		t.Fatalf("reuse after mismatch: %v", err)
	}
	state = s.start(t, "alice", "jira")
	if err := s.service.Finish(ctx, "alice", state, "code"); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{state, "guess", ""} {
		if err := s.service.Finish(ctx, "alice", bad, "code"); !errors.Is(err, ErrState) {
			t.Errorf("%q: %v", bad, err)
		}
	}
	if len(s.fake.grants) != 1 || s.fake.grants[0].Get("code_verifier") == "" {
		t.Errorf("grants %v", s.fake.grants)
	}
}

func TestStateExpiresAndPendingOnesAreLimited(t *testing.T) {
	s := prepare(t)
	now := time.Now()
	s.service.now = func() time.Time { return now }
	state := s.start(t, "alice", "jira")
	now = now.Add(stateLife + time.Second)
	if err := s.service.Finish(context.Background(), "alice", state, "code"); !errors.Is(err, ErrState) {
		t.Errorf("expired: %v", err)
	}
	for range maxPending {
		s.start(t, "alice", "jira")
	}
	if _, err := s.service.Start("alice", "jira"); err == nil {
		t.Error("too many pending consents accepted")
	}
	s.start(t, "bob", "jira")
	now = now.Add(stateLife + time.Second)
	s.start(t, "alice", "jira")
}

func TestRefusedExchangeAndFailingStoreSayNothing(t *testing.T) {
	s := prepare(t)
	s.fake.fail = true
	err := s.service.Finish(context.Background(), "alice", s.start(t, "alice", "crm"), "code")
	if !errors.Is(err, ErrUnavailable) {
		t.Fatal(err)
	}
	s.quiet(t, err.Error())
	s.fake.fail, s.store.err = false, errors.New(canary+" from the store")
	err = s.service.Finish(context.Background(), "alice", s.start(t, "alice", "crm"), "code")
	if !errors.Is(err, ErrUnavailable) {
		t.Fatal(err)
	}
	s.quiet(t, err.Error())
}

func TestExpiredTokenIsRefreshedAndKept(t *testing.T) {
	s := prepare(t)
	s.store.tokens["alice/jira"] = &oauth2.Token{AccessToken: "old", RefreshToken: canary + "-refresh", Expiry: time.Now().Add(-time.Hour)}
	client, err := s.service.Client("alice", "jira")
	if err != nil {
		t.Fatal(err)
	}
	response, err := client.Get(s.url + "/api/item")
	if err != nil {
		t.Fatal(err)
	}
	_ = response.Body.Close()
	if got := s.store.tokens["alice/jira"].AccessToken; got != canary+"-access-1" || s.fake.auth[0] != "Bearer "+got {
		t.Errorf("stored %q, sent %v", got, s.fake.auth)
	}
	s.store.tokens["alice/jira"].Expiry = time.Now().Add(-time.Hour)
	s.fake.fail = true
	_, err = client.Get(s.url + "/api/item")
	if !errors.Is(err, ErrNoConsent) {
		t.Errorf("revoked refresh token: %v", err)
	}
	s.quiet(t, err.Error())
}

func TestTheTokenGoesOnlyToTheSystemAPI(t *testing.T) {
	s := prepare(t)
	if err := s.service.Finish(context.Background(), "alice", s.start(t, "alice", "jira"), "code"); err != nil {
		t.Fatal(err)
	}
	client, _ := s.service.Client("alice", "jira")
	other := httptest.NewServer(s.fake)
	t.Cleanup(other.Close)
	for _, address := range []string{other.URL + "/api/item", s.url + "/token-elsewhere", s.url + "/apix"} {
		if _, err := client.Get(address); err == nil {
			t.Errorf("%s: sent", address)
		}
	}
	response, err := client.Get(s.url + "/api/redirect")
	if err != nil {
		t.Fatal(err)
	}
	_ = response.Body.Close()
	if response.StatusCode != http.StatusFound || len(s.fake.auth) != 0 {
		t.Errorf("redirect followed: %d %v", response.StatusCode, s.fake.auth)
	}
}

func TestForgetRemovesTheConsent(t *testing.T) {
	s := prepare(t)
	s.store.tokens["alice/jira"] = &oauth2.Token{AccessToken: "a"}
	if err := s.service.Forget(context.Background(), "alice", "jira"); err != nil || len(s.store.tokens) != 0 {
		t.Errorf("%v %v", err, s.store.tokens)
	}
}

func TestCallbackNeedsTheSignedInEmployee(t *testing.T) {
	s := prepare(t)
	handler := s.service.Callback(func(r *http.Request) (string, bool) {
		subject := r.Header.Get("X-Test-Subject")
		return subject, subject != ""
	})
	call := func(method, subject string, query url.Values) *httptest.ResponseRecorder {
		r := httptest.NewRequest(method, "/oauth/callback?"+query.Encode(), nil)
		r.Header.Set("X-Test-Subject", subject)
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, r)
		return w
	}
	query := url.Values{"state": {s.start(t, "alice", "jira")}, "code": {"code"}}
	if w := call(http.MethodGet, "", query); w.Code != http.StatusUnauthorized {
		t.Errorf("anonymous: %d", w.Code)
	}
	if w := call(http.MethodPost, "alice", query); w.Code != http.StatusMethodNotAllowed {
		t.Errorf("post: %d", w.Code)
	}
	w := call(http.MethodGet, "alice", query)
	if w.Code != http.StatusOK || w.Header().Get("Cache-Control") != "no-store" || w.Header().Get("Referrer-Policy") != "no-referrer" {
		t.Errorf("%d %v", w.Code, w.Header())
	}
	s.quiet(t, w.Body.String())
	denied := url.Values{"state": {s.start(t, "alice", "jira")}, "error": {"<script>" + canary}}
	if w := call(http.MethodGet, "alice", denied); w.Code != http.StatusBadRequest || strings.Contains(w.Body.String(), "script") {
		t.Errorf("denied: %d %s", w.Code, w.Body)
	}
}

func TestBadProvidersAreRefused(t *testing.T) {
	good := Provider{System: "jira", ClientID: "c", AuthURL: "https://a.test/a", TokenURL: "https://a.test/t", APIURL: "https://a.test/api"}
	if _, err := New("https://chat.test/cb", []Provider{good}, &memory{}); err != nil {
		t.Fatal(err)
	}
	for name, change := range map[string]func(*Provider){
		"system": func(p *Provider) { p.System = "wiki" },
		"client": func(p *Provider) { p.ClientID = "" },
		"http":   func(p *Provider) { p.TokenURL = "http://a.test/t" },
		"user":   func(p *Provider) { p.APIURL = "https://u@a.test/api" },
	} {
		bad := good
		change(&bad)
		if _, err := New("https://chat.test/cb", []Provider{bad}, &memory{}); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
	if _, err := New("https://chat.test/cb", []Provider{good, good}, &memory{}); err == nil {
		t.Error("twice the same system accepted")
	}
	if _, err := New("http://chat.test/cb", []Provider{good}, &memory{}); err == nil {
		t.Error("plain redirect accepted")
	}
}

// contextStore refuses to save once the context is cancelled, as a database client does.
type contextStore struct{ *memory }

func (c contextStore) Save(ctx context.Context, subject, system string, token *oauth2.Token) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	return c.memory.Save(ctx, subject, system, token)
}

func TestACancelledRequestDoesNotLoseARotatedToken(t *testing.T) {
	s := prepare(t)
	s.service.store = contextStore{s.store}
	s.store.tokens["alice/jira"] = &oauth2.Token{AccessToken: "old", RefreshToken: "r", Expiry: time.Now().Add(-time.Hour)}
	client, err := s.service.Client("alice", "jira")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, s.url+"/api/item", nil)
	if err != nil {
		t.Fatal(err)
	}
	if response, err := client.Do(request); err == nil {
		_ = response.Body.Close()
		t.Error("a cancelled request was answered")
	}
	if got := s.store.tokens["alice/jira"].AccessToken; got != canary+"-access-1" {
		t.Errorf("stored %q", got)
	}
}
