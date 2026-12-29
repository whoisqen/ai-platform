package calc

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

type bearer string

func (b bearer) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Authorization", "Bearer "+string(b))
	return http.DefaultTransport.RoundTrip(r)
}

// serve runs the calc server behind real token verification and returns a token per subject.
func serve(t *testing.T, tables *Tables) (*httptest.Server, func(subject string) string) {
	t.Helper()
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	set := jose.JSONWebKeySet{Keys: []jose.JSONWebKey{{Key: &key.PublicKey, KeyID: "k", Algorithm: "RS256", Use: "sig"}}}
	issuer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(set)
	}))
	t.Cleanup(issuer.Close)

	server := auth.NewServer("calc")
	register(server, tables)
	handler, err := auth.Handler("calc", auth.Config{Issuer: issuer.URL, JWKSURL: issuer.URL, Audience: "mcp"}, server)
	if err != nil {
		t.Fatal(err)
	}
	web := httptest.NewServer(handler)
	t.Cleanup(web.Close)

	signer, err := jose.NewSigner(jose.SigningKey{Algorithm: jose.RS256, Key: key}, (&jose.SignerOptions{}).WithHeader("kid", "k"))
	if err != nil {
		t.Fatal(err)
	}
	return web, func(subject string) string {
		payload, _ := json.Marshal(map[string]any{
			"iss": issuer.URL, "aud": "mcp", "sub": subject,
			"exp": time.Now().Add(time.Minute).Unix(), "groups": []string{"sales"},
		})
		signed, err := signer.Sign(payload)
		if err != nil {
			t.Fatal(err)
		}
		token, err := signed.CompactSerialize()
		if err != nil {
			t.Fatal(err)
		}
		return token
	}
}

// start returns a connector per subject.
func start(t *testing.T, filesDir string) func(subject string) *mcp.ClientSession {
	t.Helper()
	web, token := serve(t, NewTables(filesDir))
	return func(subject string) *mcp.ClientSession {
		client := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "0"}, nil)
		session, err := client.Connect(context.Background(), &mcp.StreamableClientTransport{
			Endpoint: web.URL, HTTPClient: &http.Client{Transport: bearer(token(subject))}, DisableStandaloneSSE: true,
		}, nil)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = session.Close() })
		return session
	}
}

func use(t *testing.T, session *mcp.ClientSession, tool string, arguments map[string]any) (string, bool) {
	t.Helper()
	result, err := session.CallTool(context.Background(), &mcp.CallToolParams{Name: tool, Arguments: arguments})
	if err != nil {
		t.Fatal(err)
	}
	text, ok := result.Content[0].(*mcp.TextContent)
	if !ok {
		t.Fatalf("unexpected content %T", result.Content[0])
	}
	return text.Text, result.IsError
}

func TestTools(t *testing.T) {
	root := t.TempDir()
	write(t, root, "alice", "a.csv", []byte(sales))
	connect := start(t, root)
	alice, bob := connect("alice"), connect("bob")

	text, failed := use(t, bob, "calculate", map[string]any{"expression": "2*21"})
	if failed || !strings.Contains(text, `"result":"42"`) || !strings.Contains(text, `"inputs":["2","21"]`) {
		t.Errorf("calculate: %v %s", failed, text)
	}
	text, failed = use(t, bob, "calculate", map[string]any{"expression": "1/0"})
	if !failed || !strings.HasPrefix(text, "invalid_expression") {
		t.Errorf("calculate 1/0: %v %s", failed, text)
	}

	arguments := map[string]any{"file": "a.csv"}
	text, failed = use(t, alice, "read_table", arguments)
	if failed || !strings.Contains(text, `"sum":"10.3"`) {
		t.Errorf("owner: %v %s", failed, text)
	}
	foreign, foreignFailed := use(t, bob, "read_table", arguments)
	missing, missingFailed := use(t, bob, "read_table", map[string]any{"file": "none.csv"})
	if !foreignFailed || !missingFailed || foreign != "not_found" || missing != foreign {
		t.Errorf("foreign %q, missing %q, both must be not_found", foreign, missing)
	}
}

func TestToolsWithoutFilesDirectory(t *testing.T) {
	session := start(t, "")("alice")
	if _, failed := use(t, session, "calculate", map[string]any{"expression": "1+1"}); failed {
		t.Error("calculate must work without a files directory")
	}
	text, failed := use(t, session, "read_table", map[string]any{"file": "a.csv"})
	if !failed || text != "not_found" {
		t.Errorf("got %v %q, want not_found", failed, text)
	}
}
