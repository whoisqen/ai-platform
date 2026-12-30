package connectors

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"
)

const (
	maxResponse = 16 << 20
	maxPages    = 10000
)

var documentID = regexp.MustCompile(`^[A-Za-z0-9_-]{1,100}$`)

// API is the HTTP access of one remote source; with a User it sends basic authentication, otherwise a bearer token.
type API struct {
	BaseURL, User, Token string
	Client               *http.Client
}

// CheckBaseURL accepts https, and plain http only on the local machine.
func CheckBaseURL(raw string) error {
	u, err := url.Parse(raw)
	if err != nil || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return errors.New("url must be an address without credentials or a query")
	}
	ip := net.ParseIP(u.Hostname())
	local := u.Hostname() == "localhost" || ip != nil && ip.IsLoopback()
	if u.Scheme != "https" && !(u.Scheme == "http" && local) {
		return errors.New("url must use https")
	}
	return nil
}

// get decodes one reply; ErrNotFound means status 404. Errors never include the query, the body or the token.
func (a *API) get(ctx context.Context, path string, query url.Values, reply any) error {
	target := strings.TrimRight(a.BaseURL, "/") + path
	if len(query) > 0 {
		target += "?" + query.Encode()
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
	if err != nil {
		return errors.New("build request: invalid address")
	}
	request.Header.Set("Accept", "application/json")
	switch {
	case a.User != "":
		request.SetBasicAuth(a.User, a.Token)
	case a.Token != "":
		request.Header.Set("Authorization", "Bearer "+a.Token)
	}
	client := http.Client{Timeout: time.Minute}
	if a.Client != nil {
		client = *a.Client
	}
	// A redirect could carry the token to another address.
	client.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	response, err := client.Do(request)
	if err != nil {
		var wrapped *url.Error
		if errors.As(err, &wrapped) {
			err = wrapped.Err
		}
		return fmt.Errorf("get %s: %w", path, err)
	}
	defer response.Body.Close()
	switch {
	case response.StatusCode == http.StatusNotFound:
		return ErrNotFound
	case response.StatusCode != http.StatusOK:
		return fmt.Errorf("get %s: status %d", path, response.StatusCode)
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, maxResponse)).Decode(reply); err != nil {
		return fmt.Errorf("get %s: response is not valid JSON", path)
	}
	return nil
}

// required is get for a request whose 404 must not read as a deleted document.
func (a *API) required(ctx context.Context, path string, query url.Values, reply any) error {
	err := a.get(ctx, path, query, reply)
	if errors.Is(err, ErrNotFound) {
		return fmt.Errorf("get %s: status 404", path)
	}
	return err
}

// idOf takes the record ID from a document path; anything else does not exist.
func idOf(path string, pattern *regexp.Regexp) (string, error) {
	id, ok := strings.CutSuffix(path, ".md")
	if !ok || !pattern.MatchString(id) {
		return "", ErrNotFound
	}
	return id, nil
}

// render joins a title and text blocks into Markdown.
func render(meta Meta, title string, blocks ...string) (Document, error) {
	out := "# " + strings.Join(strings.Fields(title), " ")
	for _, block := range blocks {
		if block = strings.TrimSpace(block); block != "" {
			out += "\n\n" + block
		}
	}
	return checked(meta, []byte(out+"\n"))
}
