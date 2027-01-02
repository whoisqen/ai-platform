package identity

import (
	"context"
	"encoding/base64"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"

	"github.com/whoisqen/ai-platform/apps/queue/internal/identity/identitytest"
)

func verifier(t *testing.T, issuer *identitytest.TestIssuer) *Verifier {
	t.Helper()
	v, err := New(Config{
		Issuer: identitytest.Issuer, JWKSURL: issuer.JWKSURL,
		Audiences: []string{"chat", "agent-api"}, Departments: DefaultDepartments,
	})
	if err != nil {
		t.Fatal(err)
	}
	return v
}

func request(headers ...string) *http.Request {
	r := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", nil)
	for _, h := range headers {
		r.Header.Add("Authorization", h)
	}
	return r
}

func TestDepartment(t *testing.T) {
	issuer := identitytest.New(t)
	v := verifier(t, issuer)
	for _, c := range []struct {
		groups []string
		want   string
	}{
		{[]string{"support"}, "support"},
		{[]string{"developers", "hr"}, "hr"},
		{[]string{"platform-admins", "sales", "developers"}, "developers"},
		{[]string{"marketing", "management"}, "management"},
	} {
		got, err := v.Department(request("Bearer " + issuer.Token(t, c.groups...)))
		if err != nil || got != c.want {
			t.Errorf("%v: got %q, %v; want %q", c.groups, got, err, c.want)
		}
	}
	claims := identitytest.Claims(map[string]any{"aud": []string{"account", "agent-api"}}, "product")
	got, err := v.Department(request("Bearer " + identitytest.Sign(t, jose.RS256, issuer.Key, claims)))
	if err != nil || got != "product" {
		t.Errorf("agent-api audience: %q, %v", got, err)
	}
}

func TestClientHeaderDoesNotChooseTheDepartment(t *testing.T) {
	issuer := identitytest.New(t)
	r := request("Bearer " + issuer.Token(t, "support"))
	r.Header.Set("X-Department", "developers")
	if got, err := verifier(t, issuer).Department(r); err != nil || got != "support" {
		t.Fatalf("got %q, %v", got, err)
	}
}

func TestNoDepartment(t *testing.T) {
	issuer := identitytest.New(t)
	v := verifier(t, issuer)
	for name, changes := range map[string]map[string]any{
		"roles only": {"groups": []string{"platform-admins", "gpu-operators"}},
		"no claim":   {"groups": nil},
		"not a list": {"groups": "developers"},
		"other case": {"groups": nil, "Groups": []string{"developers"}},
	} {
		token := identitytest.Sign(t, jose.RS256, issuer.Key, identitytest.Claims(changes))
		if _, err := v.Department(request("Bearer " + token)); !errors.Is(err, ErrNoDepartment) {
			t.Errorf("%s: got %v", name, err)
		}
	}
}

func TestBadTokens(t *testing.T) {
	issuer := identitytest.New(t)
	v := verifier(t, issuer)
	sign := func(changes map[string]any) string {
		return "Bearer " + identitytest.Sign(t, jose.RS256, issuer.Key, identitytest.Claims(changes, "developers"))
	}
	valid := sign(nil)
	unsigned := "Bearer " + base64.RawURLEncoding.EncodeToString([]byte(`{"alg":"none"}`)) + "." + strings.Split(valid, ".")[1] + "."
	for name, headers := range map[string][]string{
		"none":          nil,
		"empty":         {""},
		"not bearer":    {"Basic " + valid[7:]},
		"not a token":   {"Bearer abc"},
		"two headers":   {valid, valid},
		"unsigned":      {unsigned},
		"foreign key":   {"Bearer " + identitytest.Sign(t, jose.RS256, identitytest.NewKey(t), identitytest.Claims(nil, "developers"))},
		"HMAC":          {"Bearer " + identitytest.Sign(t, jose.HS256, []byte(strings.Repeat("k", 32)), identitytest.Claims(nil, "developers"))},
		"issuer":        {sign(map[string]any{"iss": "https://other.test"})},
		"audience":      {sign(map[string]any{"aud": "mcp"})},
		"no audience":   {sign(map[string]any{"aud": nil})},
		"expired":       {sign(map[string]any{"exp": time.Now().Add(-time.Minute).Unix()})},
		"no expiry":     {sign(map[string]any{"exp": nil})},
		"not valid yet": {sign(map[string]any{"nbf": time.Now().Add(time.Hour).Unix()})},
	} {
		if _, err := v.Department(request(headers...)); !errors.Is(err, ErrToken) {
			t.Errorf("%s: got %v", name, err)
		}
	}
}

func TestReadyNeedsTheKeys(t *testing.T) {
	issuer := identitytest.New(t)
	if err := verifier(t, issuer).Ready(context.Background()); err != nil {
		t.Fatal(err)
	}
	down := &identitytest.TestIssuer{JWKSURL: "http://127.0.0.1:1/certs"}
	if err := verifier(t, down).Ready(context.Background()); err == nil {
		t.Fatal("ready without keys")
	}
}

func TestConfigIsComplete(t *testing.T) {
	if _, err := New(Config{Issuer: "i", JWKSURL: "http://k", Departments: []string{"hr"}}); err == nil {
		t.Fatal("accepted a config without audiences")
	}
}

func TestDefaultDepartmentsMatchTheGateway(t *testing.T) {
	data, err := os.ReadFile("../../../gateway/metrics.yaml")
	if err != nil {
		t.Fatal(err)
	}
	_, rest, _ := strings.Cut(string(data), "\n  groups: [")
	list, _, _ := strings.Cut(rest, "]")
	if want := strings.Split(list, ", "); !slices.Equal(DefaultDepartments, want) {
		t.Fatalf("got %v, gateway has %v", DefaultDepartments, want)
	}
}
