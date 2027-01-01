package main

import (
	"bytes"
	"context"
	"crypto"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strings"
	"time"
)

var repositoryName = regexp.MustCompile(`^([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})$`)

// permissions is all the agent needs to push its task branch; GitHub adds metadata:read itself.
var permissions = map[string]string{"contents": "write"}

// lifetime is GitHub's validity of an installation token plus clock skew.
const lifetime = time.Hour + 2*time.Minute

type app struct {
	id     string
	key    *rsa.PrivateKey
	api    string
	client *http.Client
}

type token struct {
	Value   string    `json:"token"`
	Expires time.Time `json:"expires_at"`

	Permissions  map[string]string `json:"permissions"`
	Repositories []struct {
		FullName string `json:"full_name"`
	} `json:"repositories"`
}

// parseKey reads a PEM RSA key; errors never quote the input.
func parseKey(content []byte) (*rsa.PrivateKey, error) {
	block, _ := pem.Decode(content)
	if block == nil {
		return nil, errors.New("private key is not PEM")
	}
	if key, err := x509.ParsePKCS1PrivateKey(block.Bytes); err == nil {
		return key, nil
	}
	parsed, err := x509.ParsePKCS8PrivateKey(block.Bytes)
	if key, ok := parsed.(*rsa.PrivateKey); err == nil && ok {
		return key, nil
	}
	return nil, errors.New("private key is not an RSA key")
}

func newApp(id string, key *rsa.PrivateKey, api string) (*app, error) {
	u, err := url.Parse(api)
	if err != nil || u.Host == "" || u.User != nil {
		return nil, errors.New("bad GitHub API address")
	}
	ip := net.ParseIP(u.Hostname())
	if u.Scheme != "https" && !(u.Scheme == "http" && ip != nil && ip.IsLoopback()) {
		return nil, errors.New("the GitHub API address must use https")
	}
	return &app{id: id, key: key, api: strings.TrimRight(api, "/"), client: &http.Client{
		Timeout: 30 * time.Second,
		// A redirect could carry the credential to another host.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}, nil
}

// jwt signs the App's own credential, valid for nine minutes.
func (a *app) jwt(now time.Time) (string, error) {
	encode := base64.RawURLEncoding.EncodeToString
	claims, err := json.Marshal(map[string]any{
		"iss": a.id, "iat": now.Add(-time.Minute).Unix(), "exp": now.Add(9 * time.Minute).Unix(),
	})
	if err != nil {
		return "", fmt.Errorf("encode claims: %w", err)
	}
	head := encode([]byte(`{"alg":"RS256","typ":"JWT"}`)) + "." + encode(claims)
	digest := sha256.Sum256([]byte(head))
	signature, err := rsa.SignPKCS1v15(rand.Reader, a.key, crypto.SHA256, digest[:])
	if err != nil {
		return "", fmt.Errorf("sign: %w", err)
	}
	return head + "." + encode(signature), nil
}

// call sends one request; an error names the status only, never the reply or the credential.
func (a *app) call(ctx context.Context, method, path, credential string, body any, want int, into any) error {
	var reader io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			return fmt.Errorf("encode request: %w", err)
		}
		reader = bytes.NewReader(encoded)
	}
	request, err := http.NewRequestWithContext(ctx, method, a.api+path, reader)
	if err != nil {
		return fmt.Errorf("build request: %w", err)
	}
	request.Header.Set("Authorization", "Bearer "+credential)
	request.Header.Set("Accept", "application/vnd.github+json")
	request.Header.Set("X-GitHub-Api-Version", "2022-11-28")
	request.Header.Set("User-Agent", "agent-token")
	response, err := a.client.Do(request)
	if err != nil {
		return fmt.Errorf("%s %s: %w", method, path, err)
	}
	defer response.Body.Close()
	if response.StatusCode != want {
		return fmt.Errorf("%s %s: GitHub answered %d", method, path, response.StatusCode)
	}
	if into != nil && json.NewDecoder(io.LimitReader(response.Body, 1<<20)).Decode(into) != nil {
		return fmt.Errorf("%s %s: unreadable reply", method, path)
	}
	return nil
}

// check refuses a token that reaches further than what was asked for.
func check(t token, repository string, now time.Time) error {
	switch {
	case t.Value == "":
		return errors.New("GitHub returned no token")
	case len(t.Repositories) != 1 || !strings.EqualFold(t.Repositories[0].FullName, repository):
		return errors.New("the token is not limited to the repository")
	case t.Expires.IsZero() || t.Expires.After(now.Add(lifetime)):
		return errors.New("the token lives longer than an hour")
	case t.Permissions["contents"] != permissions["contents"]:
		return errors.New("the reply does not confirm the permissions of the token")
	}
	for name, level := range t.Permissions {
		if permissions[name] != level && !(name == "metadata" && level == "read") {
			return fmt.Errorf("the token has an unexpected permission %q", name)
		}
	}
	return nil
}

// issue returns a token for one repository, given as owner/name.
func (a *app) issue(ctx context.Context, repository string) (token, error) {
	parts := repositoryName.FindStringSubmatch(repository)
	if parts == nil || slices.Contains([]string{".", ".."}, parts[2]) {
		return token{}, errors.New("repository must be owner/name")
	}
	now := time.Now()
	credential, err := a.jwt(now)
	if err != nil {
		return token{}, err
	}
	var installation struct {
		ID int64 `json:"id"`
	}
	path := "/repos/" + parts[1] + "/" + parts[2] + "/installation"
	if err := a.call(ctx, http.MethodGet, path, credential, nil, http.StatusOK, &installation); err != nil {
		return token{}, err
	}
	var issued token
	path = fmt.Sprintf("/app/installations/%d/access_tokens", installation.ID)
	request := map[string]any{"repositories": []string{parts[2]}, "permissions": permissions}
	if err := a.call(ctx, http.MethodPost, path, credential, request, http.StatusCreated, &issued); err != nil {
		// A reply that fails to parse may still have delivered a token.
		if issued.Value != "" {
			err = errors.Join(err, a.revoke(ctx, issued.Value))
		}
		return token{}, err
	}
	if err := check(issued, repository, now); err != nil {
		if issued.Value != "" {
			err = errors.Join(err, a.revoke(ctx, issued.Value))
		}
		return token{}, err
	}
	return issued, nil
}

func (a *app) revoke(ctx context.Context, value string) error {
	return a.call(ctx, http.MethodDelete, "/installation/token", value, nil, http.StatusNoContent, nil)
}
