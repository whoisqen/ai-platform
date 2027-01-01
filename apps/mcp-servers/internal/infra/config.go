// Package infra reads the state, logs and metrics of the environments; it only sends GET requests.
package infra

import (
	"bytes"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"
)

// Config lists the environments a caller can name; nothing else is reachable.
type Config struct {
	Environments map[string]Environment `json:"environments"`
}

// Environment holds the read-only backends of one environment; a missing one answers not_found.
type Environment struct {
	Kubernetes *Service `json:"kubernetes,omitempty"`
	ArgoCD     *Service `json:"argocd,omitempty"`
	Prometheus *Service `json:"prometheus,omitempty"`
	Datadog    *Datadog `json:"datadog,omitempty"`
	// TofuStateFiles are exports of `tofu show -json`.
	TofuStateFiles []string `json:"tofuStateFiles,omitempty"`
}

// Service is an HTTP backend; the token is read from its file on every request.
type Service struct {
	URL       string `json:"url"`
	TokenFile string `json:"tokenFile,omitempty"`
	CAFile    string `json:"caFile,omitempty"`
}

// Datadog is the Datadog API with a read-only application key.
type Datadog struct {
	URL        string `json:"url"`
	APIKeyFile string `json:"apiKeyFile"`
	AppKeyFile string `json:"appKeyFile"`
	// Cluster narrows metrics to one kube_cluster_name tag.
	Cluster string `json:"cluster,omitempty"`
}

// Load reads the configuration file and refuses unknown fields.
func Load(path string) (Config, error) {
	content, err := os.ReadFile(path)
	if err != nil {
		return Config{}, fmt.Errorf("read configuration: %w", err)
	}
	decoder := json.NewDecoder(bytes.NewReader(content))
	decoder.DisallowUnknownFields()
	var cfg Config
	if err := decoder.Decode(&cfg); err != nil {
		return Config{}, fmt.Errorf("parse configuration: %w", err)
	}
	if len(cfg.Environments) == 0 {
		return Config{}, errors.New("configuration has no environments")
	}
	return cfg, nil
}

var clusterName = regexp.MustCompile(`^[a-z0-9][a-z0-9_.-]*$`)

// endpoint is a checked backend with its own HTTP client.
type endpoint struct {
	base   string
	client *http.Client
	// headers maps a header to the file with its value and a prefix.
	headers map[string]secretHeader
}

type secretHeader struct{ file, prefix string }

func newEndpoint(address, caFile string, headers map[string]secretHeader) (*endpoint, error) {
	u, err := url.Parse(address)
	if err != nil || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return nil, errors.New("a backend URL needs a scheme and host, without user, query or fragment")
	}
	ip := net.ParseIP(u.Hostname())
	loopback := ip != nil && ip.IsLoopback()
	if u.Scheme != "https" && (u.Scheme != "http" || len(headers) > 0 && !loopback) {
		return nil, fmt.Errorf("backend %q: credentials are sent over https only", u.Host)
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	if caFile != "" {
		pem, err := os.ReadFile(caFile)
		if err != nil {
			return nil, fmt.Errorf("read CA file: %w", err)
		}
		roots := x509.NewCertPool()
		if !roots.AppendCertsFromPEM(pem) {
			return nil, errors.New("CA file has no certificate")
		}
		transport.TLSClientConfig = &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12}
	}
	return &endpoint{base: strings.TrimRight(address, "/"), headers: headers, client: &http.Client{
		Transport: transport, Timeout: 20 * time.Second,
		// A redirect could carry the credential to another host.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}, nil
}
