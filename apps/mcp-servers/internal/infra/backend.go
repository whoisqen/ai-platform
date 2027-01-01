package infra

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"strings"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/redact"
)

// Error codes of specs/007-assistants-knowledge/contracts/mcp-tools.md.
var (
	errNotFound    = errors.New("not_found")
	errInvalid     = errors.New("invalid_query")
	errUnavailable = errors.New("unavailable")
)

const (
	maxReply = 8 << 20
	maxText  = 300
)

type environment struct {
	kube, argo, prometheus, datadog *endpoint
	cluster                         string
	stateFiles                      []string
}

// Backend holds the checked environments.
type Backend struct{ environments map[string]environment }

// New checks every backend address of the configuration.
func New(cfg Config) (*Backend, error) {
	backend := &Backend{environments: map[string]environment{}}
	for name, c := range cfg.Environments {
		if c.Prometheus != nil && c.Datadog != nil {
			return nil, fmt.Errorf("environment %q: set prometheus or datadog, not both", name)
		}
		env := environment{stateFiles: c.TofuStateFiles}
		var err error
		bearer := func(s *Service) (*endpoint, error) {
			if s == nil {
				return nil, nil
			}
			headers := map[string]secretHeader{}
			if s.TokenFile != "" {
				headers["Authorization"] = secretHeader{s.TokenFile, "Bearer "}
			}
			return newEndpoint(s.URL, s.CAFile, headers)
		}
		if env.kube, err = bearer(c.Kubernetes); err != nil {
			return nil, fmt.Errorf("environment %q kubernetes: %w", name, err)
		}
		if env.argo, err = bearer(c.ArgoCD); err != nil {
			return nil, fmt.Errorf("environment %q argocd: %w", name, err)
		}
		if env.prometheus, err = bearer(c.Prometheus); err != nil {
			return nil, fmt.Errorf("environment %q prometheus: %w", name, err)
		}
		if d := c.Datadog; d != nil {
			if d.Cluster != "" && !clusterName.MatchString(d.Cluster) {
				return nil, fmt.Errorf("environment %q datadog: bad cluster name", name)
			}
			env.cluster = d.Cluster
			env.datadog, err = newEndpoint(d.URL, "", map[string]secretHeader{
				"DD-API-KEY": {file: d.APIKeyFile}, "DD-APPLICATION-KEY": {file: d.AppKeyFile},
			})
			if err != nil {
				return nil, fmt.Errorf("environment %q datadog: %w", name, err)
			}
		}
		backend.environments[name] = env
	}
	return backend, nil
}

// fetch sends one GET; failures are logged without the reply and reported as a bare code.
func (e *endpoint) fetch(ctx context.Context, path string, query url.Values) ([]byte, error) {
	if e == nil {
		return nil, errNotFound
	}
	address := e.base + path
	if len(query) > 0 {
		address += "?" + query.Encode()
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
	if err != nil {
		return nil, errUnavailable
	}
	for header, secret := range e.headers {
		value, err := os.ReadFile(secret.file)
		if err != nil {
			slog.Error("credential file unreadable", "header", header, "error", err)
			return nil, errUnavailable
		}
		request.Header.Set(header, secret.prefix+strings.TrimSpace(string(value)))
	}
	response, err := e.client.Do(request)
	if err != nil {
		slog.Warn("backend request failed", "host", request.URL.Host)
		return nil, errUnavailable
	}
	defer response.Body.Close()
	switch {
	case response.StatusCode == http.StatusNotFound:
		return nil, errNotFound
	case response.StatusCode != http.StatusOK:
		slog.Warn("backend refused a request", "host", request.URL.Host, "status", response.StatusCode)
		return nil, errUnavailable
	}
	body, err := io.ReadAll(io.LimitReader(response.Body, maxReply+1))
	if err != nil || len(body) > maxReply {
		return nil, errUnavailable
	}
	return body, nil
}

func (e *endpoint) decode(ctx context.Context, path string, query url.Values, into any) error {
	body, err := e.fetch(ctx, path, query)
	if err != nil {
		return err
	}
	if err := json.Unmarshal(body, into); err != nil {
		return errUnavailable
	}
	return nil
}

// clean masks secrets in free text and bounds its length.
func clean(s string) string {
	s = redact.Text(s)
	if len(s) > maxText {
		s = strings.ToValidUTF8(s[:maxText], "") + "..."
	}
	return s
}
