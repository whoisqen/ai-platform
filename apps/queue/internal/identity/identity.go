// Package identity takes the department from a verified Keycloak token.
package identity

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"slices"
	"strings"
	"sync/atomic"
	"time"

	"github.com/coreos/go-oidc/v3/oidc"
)

var (
	ErrToken        = errors.New("invalid token")
	ErrNoDepartment = errors.New("the token has no department")
)

// DefaultDepartments is the precedence of apps/gateway/metrics.yaml.
var DefaultDepartments = []string{"hr", "accounting", "management", "developers", "product", "support", "sales", "marketing"}

type Config struct {
	Issuer, JWKSURL        string
	Audiences, Departments []string
}

type Verifier struct {
	config   Config
	client   *http.Client
	verifier *oidc.IDTokenVerifier
	ready    atomic.Bool
}

func New(config Config) (*Verifier, error) {
	if config.Issuer == "" || config.JWKSURL == "" || len(config.Audiences) == 0 || len(config.Departments) == 0 {
		return nil, errors.New("issuer, JWKS URL, audiences and departments are required")
	}
	client := &http.Client{Timeout: 10 * time.Second}
	// The key set context lives as long as the process; the timeout is set by the HTTP client.
	keys := oidc.NewRemoteKeySet(oidc.ClientContext(context.Background(), client), config.JWKSURL)
	return &Verifier{config: config, client: client, verifier: oidc.NewVerifier(config.Issuer, keys, &oidc.Config{
		// Several audiences are accepted, so the audience is checked here.
		SkipClientIDCheck:    true,
		SupportedSigningAlgs: []string{oidc.RS256},
	})}, nil
}

// Department returns the first configured department among the groups of the token.
func (v *Verifier) Department(r *http.Request) (string, error) {
	headers := r.Header.Values("Authorization")
	if len(headers) != 1 {
		return "", fmt.Errorf("%w: want exactly one Authorization header", ErrToken)
	}
	scheme, raw, _ := strings.Cut(headers[0], " ")
	if !strings.EqualFold(scheme, "bearer") || raw == "" {
		return "", fmt.Errorf("%w: want a bearer token", ErrToken)
	}
	token, err := v.verifier.Verify(r.Context(), raw)
	if err != nil {
		return "", fmt.Errorf("%w: %w", ErrToken, err)
	}
	if !slices.ContainsFunc(token.Audience, func(a string) bool { return slices.Contains(v.config.Audiences, a) }) {
		return "", fmt.Errorf("%w: wrong audience", ErrToken)
	}
	// A map, not a struct: encoding/json matches struct fields case-insensitively.
	var claims map[string]json.RawMessage
	if err := token.Claims(&claims); err != nil {
		return "", fmt.Errorf("%w: read claims: %w", ErrToken, err)
	}
	var groups []string
	if err := json.Unmarshal(claims["groups"], &groups); err != nil {
		return "", ErrNoDepartment
	}
	for _, department := range v.config.Departments {
		if slices.Contains(groups, department) {
			return department, nil
		}
	}
	return "", ErrNoDepartment
}

// Ready fails until the signing keys have been fetched once.
func (v *Verifier) Ready(ctx context.Context) error {
	if v.ready.Load() {
		return nil
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, v.config.JWKSURL, nil)
	if err != nil {
		return fmt.Errorf("signing keys: %w", err)
	}
	response, err := v.client.Do(request)
	if err != nil {
		return fmt.Errorf("signing keys: %w", err)
	}
	defer func() { _ = response.Body.Close() }()
	var set struct {
		Keys []json.RawMessage `json:"keys"`
	}
	if err := json.NewDecoder(response.Body).Decode(&set); err != nil || response.StatusCode != http.StatusOK || len(set.Keys) == 0 {
		return fmt.Errorf("signing keys: status %d, no usable key set", response.StatusCode)
	}
	v.ready.Store(true)
	return nil
}
