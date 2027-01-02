// Package identity takes the department from a verified Keycloak token.
package identity

import (
	"context"
	"errors"
	"net/http"
)

var (
	ErrToken        = errors.New("invalid token")
	ErrNoDepartment = errors.New("the token has no department")
)

// DefaultDepartments is the precedence of apps/gateway/metrics.yaml.
var DefaultDepartments []string

type Config struct {
	Issuer, JWKSURL        string
	Audiences, Departments []string
}

type Verifier struct{}

func New(Config) (*Verifier, error) { return &Verifier{}, nil }

func (v *Verifier) Department(*http.Request) (string, error) {
	return "", errors.New("not implemented")
}

func (v *Verifier) Ready(context.Context) error { return errors.New("not implemented") }
