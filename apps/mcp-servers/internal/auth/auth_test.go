package auth

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const (
	testAudience = "test-audience"
	testKeyID    = "test-key"
)

var allServers = []string{"search", "graph", "actions", "calc", "infra"}

type issuer struct {
	key    *rsa.PrivateKey
	server *httptest.Server
}

func newKey(t *testing.T) *rsa.PrivateKey {
	t.Helper()
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	return key
}

func newIssuer(t *testing.T) *issuer {
	t.Helper()
	i := &issuer{key: newKey(t)}
	set := jose.JSONWebKeySet{Keys: []jose.JSONWebKey{{Key: &i.key.PublicKey, KeyID: testKeyID, Algorithm: "RS256", Use: "sig"}}}
	i.server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(set)
	}))
	t.Cleanup(i.server.Close)
	return i
}

func (i *issuer) config() Config {
	return Config{Issuer: i.server.URL, JWKSURL: i.server.URL + "/certs", Audience: testAudience}
}

func (i *issuer) claims(groups ...string) map[string]any {
	return map[string]any{
		"iss":    i.server.URL,
		"aud":    testAudience,
		"sub":    "user-1",
		"iat":    time.Now().Unix(),
		"exp":    time.Now().Add(15 * time.Minute).Unix(),
		"groups": groups,
	}
}

func sign(t *testing.T, alg jose.SignatureAlgorithm, key any, claims map[string]any) string {
	t.Helper()
	signer, err := jose.NewSigner(jose.SigningKey{Algorithm: alg, Key: key}, (&jose.SignerOptions{}).WithHeader("kid", testKeyID))
	if err != nil {
		t.Fatal(err)
	}
	payload, err := json.Marshal(claims)
	if err != nil {
		t.Fatal(err)
	}
	object, err := signer.Sign(payload)
	if err != nil {
		t.Fatal(err)
	}
	token, err := object.CompactSerialize()
	if err != nil {
		t.Fatal(err)
	}
	return token
}

func (i *issuer) token(t *testing.T, claims map[string]any) string {
	return sign(t, jose.RS256, i.key, claims)
}

func encode(t *testing.T, value any) string {
	t.Helper()
	raw, err := json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	return base64.RawURLEncoding.EncodeToString(raw)
}

// call sends a request through Protect and returns the status, the body and whether the next handler ran.
func call(t *testing.T, server string, cfg Config, headers ...string) (int, string, bool) {
	t.Helper()
	protect, err := Protect(server, cfg)
	if err != nil {
		t.Fatal(err)
	}
	called := false
	handler := protect(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		called = true
		w.WriteHeader(http.StatusOK)
	}))
	request := httptest.NewRequest(http.MethodPost, "/", nil)
	for _, h := range headers {
		request.Header.Add("Authorization", h)
	}
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	return recorder.Code, strings.TrimSpace(recorder.Body.String()), called
}

func expectDenied(t *testing.T, status int, code string, gotStatus int, body string, called bool) {
	t.Helper()
	if called {
		t.Error("next handler was called")
	}
	if want := `{"error":"` + code + `"}`; gotStatus != status || body != want {
		t.Errorf("got %d %q, want %d %q", gotStatus, body, status, want)
	}
}

func TestValidTokenPasses(t *testing.T) {
	i := newIssuer(t)
	for _, server := range allServers {
		status, _, called := call(t, server, i.config(), "Bearer "+i.token(t, i.claims("developers")))
		if status != http.StatusOK || !called {
			t.Errorf("%s: got %d, called %v", server, status, called)
		}
	}
}

func TestUnauthenticated(t *testing.T) {
	i := newIssuer(t)
	with := func(name string, value any) string {
		claims := i.claims("developers")
		if value == nil {
			delete(claims, name)
		} else {
			claims[name] = value
		}
		return "Bearer " + i.token(t, claims)
	}
	valid := i.token(t, i.claims("developers"))
	parts := strings.Split(valid, ".")
	signature, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil {
		t.Fatal(err)
	}
	signature[0] ^= 0xff
	publicKey, err := json.Marshal(jose.JSONWebKey{Key: &i.key.PublicKey})
	if err != nil {
		t.Fatal(err)
	}
	cases := map[string][]string{
		"no header":       nil,
		"empty bearer":    {"Bearer "},
		"basic scheme":    {"Basic " + valid},
		"bare token":      {valid},
		"two headers":     {"Bearer " + valid, "Bearer " + valid},
		"not a jwt":       {"Bearer not-a-token"},
		"expired":         {with("exp", time.Now().Add(-time.Minute).Unix())},
		"missing exp":     {with("exp", nil)},
		"future nbf":      {with("nbf", time.Now().Add(time.Hour).Unix())},
		"wrong issuer":    {with("iss", "https://other.example.test")},
		"missing issuer":  {with("iss", nil)},
		"wrong audience":  {with("aud", "other-audience")},
		"missing aud":     {with("aud", nil)},
		"missing subject": {with("sub", nil)},
		"alg none":        {"Bearer " + encode(t, map[string]string{"alg": "none", "kid": testKeyID}) + "." + parts[1] + "."},
		"alg hs256":       {"Bearer " + sign(t, jose.HS256, publicKey, i.claims("developers"))},
		"alg rs384":       {"Bearer " + sign(t, jose.RS384, i.key, i.claims("developers"))},
		"bad signature":   {"Bearer " + parts[0] + "." + parts[1] + "." + base64.RawURLEncoding.EncodeToString(signature)},
		"changed payload": {"Bearer " + parts[0] + "." + encode(t, i.claims("platform-admins")) + "." + parts[2]},
		"other key":       {"Bearer " + sign(t, jose.RS256, newKey(t), i.claims("developers"))},
	}
	for name, headers := range cases {
		t.Run(name, func(t *testing.T) {
			status, body, called := call(t, "search", i.config(), headers...)
			expectDenied(t, http.StatusUnauthorized, "unauthenticated", status, body, called)
		})
	}
}

func TestForbidden(t *testing.T) {
	i := newIssuer(t)
	noClaim := i.claims()
	delete(noClaim, "groups")
	wrongType := i.claims()
	wrongType["groups"] = "developers"
	otherCase := i.claims()
	delete(otherCase, "groups")
	otherCase["Groups"] = []string{"developers"}
	cases := map[string]map[string]any{
		"no groups claim":  noClaim,
		"empty groups":     i.claims(),
		"unknown group":    i.claims("interns"),
		"leading slash":    i.claims("/developers"),
		"groups is string": wrongType,
		"other claim case": otherCase,
	}
	for name, claims := range cases {
		for _, server := range allServers {
			t.Run(server+"/"+name, func(t *testing.T) {
				status, body, called := call(t, server, i.config(), "Bearer "+i.token(t, claims))
				expectDenied(t, http.StatusForbidden, "forbidden", status, body, called)
			})
		}
	}
}

// Groups per specs/003-identity-security/contracts/groups.md and access per mcp-tools.md.
func TestServerGroups(t *testing.T) {
	i := newIssuer(t)
	all := []string{"developers", "product", "support", "sales", "marketing", "hr", "accounting", "management", "gpu-operators", "platform-admins"}
	for _, server := range allServers {
		for _, group := range all {
			status, body, called := call(t, server, i.config(), "Bearer "+i.token(t, i.claims(group)))
			if server == "infra" && group != "developers" && group != "platform-admins" {
				t.Run(server+"/"+group, func(t *testing.T) {
					expectDenied(t, http.StatusForbidden, "forbidden", status, body, called)
				})
			} else if status != http.StatusOK || !called {
				t.Errorf("%s/%s: got %d, called %v", server, group, status, called)
			}
		}
	}
}

func TestUnreachableJWKSDenies(t *testing.T) {
	i := newIssuer(t)
	token := i.token(t, i.claims("developers"))
	cfg := i.config()
	i.server.Close()
	status, body, called := call(t, "search", cfg, "Bearer "+token)
	expectDenied(t, http.StatusUnauthorized, "unauthenticated", status, body, called)
}

func TestIncompleteConfigRejected(t *testing.T) {
	full := Config{Issuer: "https://issuer.example.test", JWKSURL: "https://issuer.example.test/certs", Audience: testAudience}
	noIssuer, noJWKS, noAudience := full, full, full
	noIssuer.Issuer, noJWKS.JWKSURL, noAudience.Audience = "", "", ""
	for _, cfg := range []Config{noIssuer, noJWKS, noAudience} {
		if _, err := Protect("search", cfg); err == nil {
			t.Errorf("config %+v accepted", cfg)
		}
	}
	if _, err := Protect("unknown", full); err == nil {
		t.Error("unknown server accepted")
	}
}

type bearer struct{ token, session string }

func (b bearer) RoundTrip(request *http.Request) (*http.Response, error) {
	request = request.Clone(request.Context())
	request.Header.Set("Authorization", "Bearer "+b.token)
	if b.session != "" {
		request.Header.Set("Mcp-Session-Id", b.session)
	}
	return http.DefaultTransport.RoundTrip(request)
}

// A tool sees the identity from the token of each call, and groups in the arguments are ignored.
func TestToolSeesIdentityFromToken(t *testing.T) {
	i := newIssuer(t)
	server := mcp.NewServer(&mcp.Implementation{Name: "test", Version: "0"}, nil)
	mcp.AddTool(server, &mcp.Tool{Name: "whoami"}, func(_ context.Context, request *mcp.CallToolRequest, _ map[string]any) (*mcp.CallToolResult, any, error) {
		identity, ok := IdentityFrom(request.Extra.TokenInfo)
		if !ok {
			return nil, nil, io.EOF
		}
		text := identity.Subject + ":" + strings.Join(identity.Groups, ",")
		return &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: text}}}, nil, nil
	})
	handler, err := Handler("search", i.config(), server)
	if err != nil {
		t.Fatal(err)
	}
	endpoint := httptest.NewServer(handler)
	defer endpoint.Close()

	for _, user := range []struct {
		subject string
		groups  []string
	}{{"user-a", []string{"support"}}, {"user-b", []string{"hr", "interns"}}} {
		claims := i.claims(user.groups...)
		claims["sub"] = user.subject
		client := mcp.NewClient(&mcp.Implementation{Name: "client", Version: "0"}, nil)
		session, err := client.Connect(context.Background(), &mcp.StreamableClientTransport{
			Endpoint:             endpoint.URL,
			HTTPClient:           &http.Client{Transport: bearer{token: i.token(t, claims), session: "shared-session"}},
			DisableStandaloneSSE: true,
		}, nil)
		if err != nil {
			t.Fatal(err)
		}
		result, err := session.CallTool(context.Background(), &mcp.CallToolParams{Name: "whoami", Arguments: map[string]any{"groups": []string{"platform-admins"}}})
		if err != nil {
			t.Fatal(err)
		}
		_ = session.Close()
		want := user.subject + ":" + slices.DeleteFunc(slices.Clone(user.groups), func(g string) bool { return g == "interns" })[0]
		if got := result.Content[0].(*mcp.TextContent).Text; got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
}

func TestMCPRequiresToken(t *testing.T) {
	i := newIssuer(t)
	handler, err := Handler("search", i.config(), mcp.NewServer(&mcp.Implementation{Name: "test", Version: "0"}, nil))
	if err != nil {
		t.Fatal(err)
	}
	endpoint := httptest.NewServer(handler)
	defer endpoint.Close()
	client := mcp.NewClient(&mcp.Implementation{Name: "client", Version: "0"}, nil)
	if _, err := client.Connect(context.Background(), &mcp.StreamableClientTransport{Endpoint: endpoint.URL}, nil); err == nil {
		t.Fatal("connected without a token")
	}
}
