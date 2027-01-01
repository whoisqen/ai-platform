// Package oauth obtains and uses each employee's own consent to the work systems (authorization code with PKCE).
package oauth

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"path"
	"slices"
	"strings"
	"sync"
	"time"

	"golang.org/x/oauth2"
)

// Errors carry no provider reply, code or token.
var (
	ErrNoConsent   = errors.New("consent_required")
	ErrState       = errors.New("invalid_state")
	ErrUnavailable = errors.New("unavailable")
	ErrTooMany     = errors.New("too_many_pending_consents")
)

var systems = []string{"jira", "crm", "helpdesk"}

const (
	stateLife  = 10 * time.Minute
	maxPending = 5
	maxStates  = 10_000
	keepLife   = 30 * time.Second
)

// Provider is the OAuth client of one system; every address comes from configuration.
type Provider struct {
	System, ClientID          string
	ClientSecretFile          string
	AuthURL, TokenURL, APIURL string
	Scopes                    []string
}

// Store keeps the tokens of employees; Load returns ErrNoConsent when there is none.
type Store interface {
	Load(ctx context.Context, subject, system string) (*oauth2.Token, error)
	Save(ctx context.Context, subject, system string, token *oauth2.Token) error
	Delete(ctx context.Context, subject, system string) error
}

type pending struct {
	subject, system, verifier string
	expires                   time.Time
}

// Service runs consents; pending ones live in memory, so one replica and a restart drops them.
type Service struct {
	redirect  string
	providers map[string]Provider
	store     Store
	now       func() time.Time
	http      *http.Client

	mu     sync.Mutex
	states map[string]pending
	// locks serialise the token of one employee and system, as refresh tokens may rotate.
	locks sync.Map
}

func noRedirect(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }

// secure accepts https, or http on loopback for tests and local runs.
func secure(address string) (*url.URL, bool) {
	u, err := url.Parse(address)
	if err != nil || u.Host == "" || u.User != nil || u.Fragment != "" {
		return nil, false
	}
	ip := net.ParseIP(u.Hostname())
	return u, u.Scheme == "https" || u.Scheme == "http" && ip != nil && ip.IsLoopback()
}

// New checks the providers; redirect is the callback address registered with each of them.
func New(redirect string, providers []Provider, store Store) (*Service, error) {
	if _, ok := secure(redirect); !ok || store == nil {
		return nil, errors.New("an https redirect address and a token store are required")
	}
	s := &Service{redirect: redirect, providers: map[string]Provider{}, store: store, now: time.Now,
		http: &http.Client{Timeout: 20 * time.Second, CheckRedirect: noRedirect}, states: map[string]pending{}}
	for _, p := range providers {
		if _, twice := s.providers[p.System]; twice || !slices.Contains(systems, p.System) || p.ClientID == "" {
			return nil, fmt.Errorf("provider %q: unknown or repeated system, or no client id", p.System)
		}
		for _, address := range []string{p.AuthURL, p.TokenURL, p.APIURL} {
			if _, ok := secure(address); !ok {
				return nil, fmt.Errorf("provider %q: addresses must use https", p.System)
			}
		}
		s.providers[p.System] = p
	}
	return s, nil
}

func (s *Service) config(system string) (*oauth2.Config, error) {
	p, ok := s.providers[system]
	if !ok {
		return nil, ErrUnavailable
	}
	// Without a secret the client is public and PKCE alone protects the code.
	style, secret := oauth2.AuthStyleInParams, ""
	if p.ClientSecretFile != "" {
		content, err := os.ReadFile(p.ClientSecretFile)
		if err != nil {
			slog.Error("client secret unreadable", "system", system, "error", err)
			return nil, ErrUnavailable
		}
		style, secret = oauth2.AuthStyleInHeader, strings.TrimSpace(string(content))
	}
	return &oauth2.Config{ClientID: p.ClientID, ClientSecret: secret, RedirectURL: s.redirect, Scopes: p.Scopes,
		Endpoint: oauth2.Endpoint{AuthURL: p.AuthURL, TokenURL: p.TokenURL, AuthStyle: style}}, nil
}

// Start returns the address where the employee, taken from the verified token, gives consent.
func (s *Service) Start(subject, system string) (string, error) {
	config, err := s.config(system)
	if err != nil || subject == "" {
		return "", ErrUnavailable
	}
	random := make([]byte, 32)
	if _, err := rand.Read(random); err != nil {
		return "", ErrUnavailable
	}
	state, verifier := base64.RawURLEncoding.EncodeToString(random), oauth2.GenerateVerifier()
	now := s.now()
	s.mu.Lock()
	defer s.mu.Unlock()
	own := 0
	for key, p := range s.states {
		if !now.Before(p.expires) {
			delete(s.states, key)
		} else if p.subject == subject {
			own++
		}
	}
	if own >= maxPending || len(s.states) >= maxStates {
		return "", ErrTooMany
	}
	s.states[state] = pending{subject: subject, system: system, verifier: verifier, expires: now.Add(stateLife)}
	return config.AuthCodeURL(state, oauth2.AccessTypeOffline, oauth2.S256ChallengeOption(verifier)), nil
}

// take spends a state: any presentation removes it.
func (s *Service) take(subject, state string) (pending, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	p, ok := s.states[state]
	delete(s.states, state)
	if !ok || p.subject != subject || !s.now().Before(p.expires) {
		return pending{}, ErrState
	}
	return p, nil
}

func (s *Service) lock(subject, system string) func() {
	value, _ := s.locks.LoadOrStore([2]string{subject, system}, &sync.Mutex{})
	mu := value.(*sync.Mutex)
	mu.Lock()
	return mu.Unlock
}

// keep outlives a cancelled request, so a token the provider has issued or rotated is not lost.
func keep(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.WithoutCancel(ctx), keepLife)
}

// Finish exchanges the code; subject is the verified identity of the one who returned from the provider.
func (s *Service) Finish(ctx context.Context, subject, state, code string) error {
	p, err := s.take(subject, state)
	if err != nil {
		return err
	}
	config, err := s.config(p.system)
	if err != nil {
		return err
	}
	ctx, cancel := keep(ctx)
	defer cancel()
	token, err := config.Exchange(context.WithValue(ctx, oauth2.HTTPClient, s.http), code, oauth2.VerifierOption(p.verifier))
	if err != nil {
		slog.Warn("code exchange refused", "system", p.system, "subject", subject)
		return ErrUnavailable
	}
	defer s.lock(subject, p.system)()
	if err := s.store.Save(ctx, subject, p.system, token); err != nil {
		// The error of the store is not logged: it may quote what it was given.
		slog.Error("consent not saved", "system", p.system, "subject", subject)
		return ErrUnavailable
	}
	slog.Info("consent given", "system", p.system, "subject", subject)
	return nil
}

// Forget deletes the employee's token; it is not revoked at the provider.
func (s *Service) Forget(ctx context.Context, subject, system string) error {
	defer s.lock(subject, system)()
	if err := s.store.Delete(ctx, subject, system); err != nil {
		slog.Error("consent not deleted", "system", system, "subject", subject)
		return ErrUnavailable
	}
	return nil
}

// Client calls the system's API as the employee; the token never leaves this package.
func (s *Service) Client(subject, system string) (*http.Client, error) {
	p, ok := s.providers[system]
	if !ok || subject == "" {
		return nil, ErrUnavailable
	}
	base, _ := secure(p.APIURL)
	return &http.Client{Timeout: 30 * time.Second, CheckRedirect: noRedirect,
		Transport: &transport{service: s, subject: subject, system: system, base: base}}, nil
}

// access returns a usable access token, refreshing and saving it when it has expired.
func (s *Service) access(ctx context.Context, subject, system string) (string, error) {
	defer s.lock(subject, system)()
	ctx, cancel := keep(ctx)
	defer cancel()
	stored, err := s.store.Load(ctx, subject, system)
	if errors.Is(err, ErrNoConsent) {
		return "", ErrNoConsent
	}
	if err != nil || stored == nil {
		return "", ErrUnavailable
	}
	config, err := s.config(system)
	if err != nil {
		return "", err
	}
	fresh, err := config.TokenSource(context.WithValue(ctx, oauth2.HTTPClient, s.http), stored).Token()
	if err != nil {
		var refused *oauth2.RetrieveError
		expired := errors.As(err, &refused) && refused.ErrorCode == "invalid_grant"
		if expired || stored.RefreshToken == "" {
			return "", ErrNoConsent
		}
		return "", ErrUnavailable
	}
	if fresh.AccessToken != stored.AccessToken {
		if err := s.store.Save(ctx, subject, system, fresh); err != nil {
			slog.Error("refreshed token not saved", "system", system, "subject", subject)
			return "", ErrUnavailable
		}
	}
	return fresh.AccessToken, nil
}

type transport struct {
	service         *Service
	subject, system string
	base            *url.URL
}

func (t *transport) RoundTrip(r *http.Request) (*http.Response, error) {
	prefix := strings.TrimRight(t.base.Path, "/")
	clean := path.Clean("/" + r.URL.Path)
	inside := clean == prefix || strings.HasPrefix(clean, prefix+"/")
	var access string
	err := errors.New("the address is outside the API of the system")
	if r.URL.Scheme == t.base.Scheme && r.URL.Host == t.base.Host && inside && clean == strings.TrimRight(r.URL.Path, "/") {
		access, err = t.service.access(r.Context(), t.subject, t.system)
	}
	if err != nil {
		// A RoundTripper closes the body also when it sends nothing.
		if r.Body != nil {
			_ = r.Body.Close()
		}
		return nil, err
	}
	authorized := r.Clone(r.Context())
	authorized.Header.Set("Authorization", "Bearer "+access)
	response, err := http.DefaultTransport.RoundTrip(authorized)
	if response != nil {
		// The response would otherwise hand the token back to the caller.
		response.Request = r
	}
	return response, err
}

// Callback handles the return from a provider; identify must yield the verified subject of the browser.
func (s *Service) Callback(identify func(*http.Request) (string, bool)) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Referrer-Policy", "no-referrer")
		if r.Method != http.MethodGet {
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		subject, ok := identify(r)
		if !ok || subject == "" {
			http.Error(w, "sign in first", http.StatusUnauthorized)
			return
		}
		// A refusal comes without a code and still spends the state.
		query := r.URL.Query()
		if query.Get("code") == "" || query.Has("error") {
			_, _ = s.take(subject, query.Get("state"))
			http.Error(w, "access was not granted", http.StatusBadRequest)
			return
		}
		switch err := s.Finish(r.Context(), subject, query.Get("state"), query.Get("code")); {
		case errors.Is(err, ErrState):
			http.Error(w, "this link is no longer valid, start again", http.StatusBadRequest)
		case err != nil:
			http.Error(w, "the system did not answer, start again", http.StatusBadGateway)
		default:
			_, _ = w.Write([]byte("Access granted. You can close this page.\n"))
		}
	})
}
