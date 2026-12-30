// Package auth verifies the employee token on MCP servers.
package auth

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/coreos/go-oidc/v3/oidc"
	sdkauth "github.com/modelcontextprotocol/go-sdk/auth"
)

// Groups from specs/003-identity-security/contracts/groups.md.
var allGroups = []string{"developers", "product", "support", "sales", "marketing", "hr", "accounting", "management", "gpu-operators", "platform-admins"}

// Who may access each server, per specs/007-assistants-knowledge/contracts/mcp-tools.md.
var serverGroups = map[string][]string{
	"search":  allGroups,
	"graph":   allGroups,
	"actions": allGroups,
	"calc":    allGroups,
	"infra":   {"developers", "platform-admins"},
	// The action log relay accepts reports of coding agent users only.
	"audit": {"developers", "platform-admins"},
}

const (
	codeUnauthenticated = "unauthenticated"
	codeForbidden       = "forbidden"
	groupsKey           = "groups"
)

// Config describes the token issuer and the audience.
type Config struct {
	Issuer, JWKSURL, Audience string
}

// Identity holds data from a verified token.
type Identity struct {
	Subject string
	Groups  []string
}

// IdentityFrom returns the identity from the call's TokenInfo (request.Extra.TokenInfo).
func IdentityFrom(info *sdkauth.TokenInfo) (Identity, bool) {
	if info == nil {
		return Identity{}, false
	}
	groups, ok := info.Extra[groupsKey].([]string)
	if !ok || info.UserID == "" || len(groups) == 0 {
		return Identity{}, false
	}
	return Identity{Subject: info.UserID, Groups: slices.Clone(groups)}, true
}

type infoKey struct{}

// Protect returns middleware that admits only a valid token with a group allowed on the server.
func Protect(server string, cfg Config) (func(http.Handler) http.Handler, error) {
	allowed, ok := serverGroups[server]
	if !ok {
		return nil, fmt.Errorf("unknown server %q", server)
	}
	verifier, err := newVerifier(cfg)
	if err != nil {
		return nil, err
	}

	// The SDK puts TokenInfo into the context itself, and tools read it from there.
	attach := sdkauth.RequireBearerToken(func(ctx context.Context, _ string, _ *http.Request) (*sdkauth.TokenInfo, error) {
		info, ok := ctx.Value(infoKey{}).(*sdkauth.TokenInfo)
		if !ok {
			return nil, sdkauth.ErrInvalidToken
		}
		return info, nil
	}, nil)

	return func(next http.Handler) http.Handler {
		verified := attach(next)
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			info, err := verify(r, verifier)
			if err != nil {
				slog.Warn("token rejected", "server", server, "error", err)
				deny(w, http.StatusUnauthorized, codeUnauthenticated)
				return
			}
			groups := info.Extra[groupsKey].([]string)
			if !slices.ContainsFunc(groups, func(g string) bool { return slices.Contains(allowed, g) }) {
				slog.Warn("access forbidden", "server", server, "subject", info.UserID)
				deny(w, http.StatusForbidden, codeForbidden)
				return
			}
			verified.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), infoKey{}, info)))
		})
	}, nil
}

// OnlySubject returns middleware that admits only a valid token of one service account.
func OnlySubject(cfg Config, subject string) (func(http.Handler) http.Handler, error) {
	verifier, err := newVerifier(cfg)
	if err != nil {
		return nil, err
	}
	if subject == "" {
		return nil, errors.New("the allowed subject is required")
	}
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			info, err := verify(r, verifier)
			switch {
			case err != nil:
				slog.Warn("token rejected", "error", err)
				deny(w, http.StatusUnauthorized, codeUnauthenticated)
			case info.UserID != subject:
				slog.Warn("access forbidden", "subject", info.UserID)
				deny(w, http.StatusForbidden, codeForbidden)
			default:
				next.ServeHTTP(w, r)
			}
		})
	}, nil
}

func newVerifier(cfg Config) (*oidc.IDTokenVerifier, error) {
	if cfg.Issuer == "" || cfg.JWKSURL == "" || cfg.Audience == "" {
		return nil, errors.New("issuer, JWKS URL and audience are required")
	}
	// The key set context lives as long as the process; the timeout is set by the HTTP client.
	keys := oidc.NewRemoteKeySet(oidc.ClientContext(context.Background(), &http.Client{Timeout: 10 * time.Second}), cfg.JWKSURL)
	return oidc.NewVerifier(cfg.Issuer, keys, &oidc.Config{
		ClientID:             cfg.Audience,
		SupportedSigningAlgs: []string{oidc.RS256},
	}), nil
}

func verify(r *http.Request, verifier *oidc.IDTokenVerifier) (*sdkauth.TokenInfo, error) {
	headers := r.Header.Values("Authorization")
	if len(headers) != 1 {
		return nil, errors.New("want exactly one Authorization header")
	}
	fields := strings.Fields(headers[0])
	if len(fields) != 2 || !strings.EqualFold(fields[0], "bearer") {
		return nil, errors.New("want a bearer token")
	}
	token, err := verifier.Verify(r.Context(), fields[1])
	if err != nil {
		return nil, fmt.Errorf("verify token: %w", err)
	}
	if token.Subject == "" {
		return nil, errors.New("token has no subject")
	}
	// A map, not a struct: encoding/json matches struct fields case-insensitively.
	var claims map[string]json.RawMessage
	if err := token.Claims(&claims); err != nil {
		return nil, fmt.Errorf("read claims: %w", err)
	}
	return &sdkauth.TokenInfo{
		UserID:     token.Subject,
		Expiration: token.Expiry,
		Extra:      map[string]any{groupsKey: knownGroups(claims[groupsKey])},
	}, nil
}

// knownGroups keeps only groups from the contract; a missing or mistyped field yields an empty list.
func knownGroups(raw json.RawMessage) []string {
	var values []string
	if err := json.Unmarshal(raw, &values); err != nil {
		return []string{}
	}
	return slices.DeleteFunc(values, func(g string) bool { return !slices.Contains(allGroups, g) })
}

func deny(w http.ResponseWriter, status int, code string) {
	if status == http.StatusUnauthorized {
		w.Header().Set("WWW-Authenticate", "Bearer")
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]string{"error": code})
}
