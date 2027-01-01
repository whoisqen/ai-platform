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
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const secret = "ghs_" + "canary4c1d"

// github is a fake of the two App endpoints and of token revocation.
type github struct {
	t       *testing.T
	key     *rsa.PrivateKey
	grant   map[string]any
	status  int
	body    map[string]any
	calls   []string
	revoked string
}

func (g *github) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	g.calls = append(g.calls, r.Method+" "+r.URL.Path)
	if r.Method == http.MethodDelete && r.URL.Path == "/installation/token" {
		g.revoked = r.Header.Get("Authorization")
		w.WriteHeader(http.StatusNoContent)
		return
	}
	g.checkJWT(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
	if g.status != 0 {
		w.Header().Set("Location", "/elsewhere")
		w.WriteHeader(g.status)
		_, _ = io.WriteString(w, secret)
		return
	}
	switch r.Method + " " + r.URL.Path {
	case "GET /repos/acme/shop/installation":
		_, _ = io.WriteString(w, `{"id":42}`)
	case "POST /app/installations/42/access_tokens":
		if err := json.NewDecoder(r.Body).Decode(&g.body); err != nil {
			g.t.Error(err)
		}
		w.WriteHeader(http.StatusCreated)
		_ = json.NewEncoder(w).Encode(g.grant)
	default:
		w.WriteHeader(http.StatusNotFound)
	}
}

func (g *github) checkJWT(token string) {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		g.t.Errorf("not a JWT: %d parts", len(parts))
		return
	}
	signature, _ := base64.RawURLEncoding.DecodeString(parts[2])
	digest := sha256.Sum256([]byte(parts[0] + "." + parts[1]))
	if err := rsa.VerifyPKCS1v15(&g.key.PublicKey, crypto.SHA256, digest[:], signature); err != nil {
		g.t.Error("bad signature:", err)
	}
	payload, _ := base64.RawURLEncoding.DecodeString(parts[1])
	var claims struct {
		Iss      string
		Iat, Exp int64
	}
	_ = json.Unmarshal(payload, &claims)
	now := time.Now().Unix()
	if claims.Iss != "123" || claims.Iat > now || claims.Exp <= now || claims.Exp-claims.Iat > 600 {
		g.t.Errorf("claims %+v", claims)
	}
}

func goodGrant() map[string]any {
	return map[string]any{
		"token": secret, "expires_at": time.Now().Add(time.Hour).UTC().Format(time.RFC3339),
		"permissions":  map[string]string{"contents": "write", "metadata": "read"},
		"repositories": []map[string]string{{"full_name": "acme/shop"}},
	}
}

type setup struct {
	fake    *github
	env     map[string]string
	out     string
	logs    *bytes.Buffer
	keyText string
}

func prepare(t *testing.T) *setup {
	t.Helper()
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	text := string(pem.EncodeToMemory(&pem.Block{Type: "RSA PRIVATE KEY", Bytes: x509.MarshalPKCS1PrivateKey(key)}))
	dir := t.TempDir()
	keyFile := filepath.Join(dir, "app.pem")
	if err := os.WriteFile(keyFile, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	fake := &github{t: t, key: key, grant: goodGrant()}
	web := httptest.NewServer(fake)
	t.Cleanup(web.Close)
	logs := &bytes.Buffer{}
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(logs, &slog.HandlerOptions{Level: slog.LevelDebug})))
	t.Cleanup(func() { slog.SetDefault(previous) })
	return &setup{fake: fake, logs: logs, keyText: text, out: filepath.Join(dir, "token"), env: map[string]string{
		"GITHUB_APP_ID": "123", "GITHUB_APP_PRIVATE_KEY_FILE": keyFile, "GITHUB_API_URL": web.URL,
	}}
}

func (s *setup) run(repository string) error {
	return run(context.Background(), []string{"-repo", repository, "-out", s.out}, func(k string) string { return s.env[k] })
}

// quiet checks that neither the logs nor the error carry the token or a part of the key.
func (s *setup) quiet(t *testing.T, err error) {
	t.Helper()
	text := s.logs.String()
	if err != nil {
		text += err.Error()
	}
	if strings.Contains(text, secret) || strings.Contains(text, strings.Split(s.keyText, "\n")[1]) {
		t.Errorf("secret in output: %s", text)
	}
}

func TestIssuesATokenForOneRepository(t *testing.T) {
	s := prepare(t)
	if err := os.WriteFile(s.out, []byte("old"), 0o644); err != nil {
		t.Fatal(err)
	}
	err := s.run("acme/shop")
	if err != nil {
		t.Fatal(err)
	}
	s.quiet(t, err)
	want := `{"permissions":{"contents":"write"},"repositories":["shop"]}`
	if got, _ := json.Marshal(s.fake.body); string(got) != want {
		t.Errorf("requested %s, want %s", got, want)
	}
	content, err := os.ReadFile(s.out)
	if err != nil || string(content) != secret {
		t.Fatalf("token file %q, %v", content, err)
	}
	if info, _ := os.Stat(s.out); info.Mode().Perm() != 0o600 {
		t.Errorf("mode %v", info.Mode())
	}
}

func TestRefusesAndRevokesABroaderToken(t *testing.T) {
	for name, change := range map[string]func(map[string]any){
		"another repository": func(g map[string]any) { g["repositories"] = []map[string]string{{"full_name": "acme/other"}} },
		"two repositories": func(g map[string]any) {
			g["repositories"] = []map[string]string{{"full_name": "acme/shop"}, {"full_name": "acme/other"}}
		},
		"all repositories":     func(g map[string]any) { delete(g, "repositories") },
		"extra permission":     func(g map[string]any) { g["permissions"] = map[string]string{"contents": "write", "actions": "write"} },
		"no permissions named": func(g map[string]any) { delete(g, "permissions") },
		"longer than an hour": func(g map[string]any) {
			g["expires_at"] = time.Now().Add(2 * time.Hour).UTC().Format(time.RFC3339)
		},
	} {
		s := prepare(t)
		change(s.fake.grant)
		err := s.run("acme/shop")
		if err == nil {
			t.Errorf("%s: accepted", name)
		}
		s.quiet(t, err)
		if s.fake.revoked != "Bearer "+secret {
			t.Errorf("%s: not revoked", name)
		}
		if _, err := os.Stat(s.out); err == nil {
			t.Errorf("%s: token written", name)
		}
	}
}

func TestRefusesBadInputWithoutARequest(t *testing.T) {
	s := prepare(t)
	for _, repository := range []string{"", "shop", "acme/shop/x", "acme/..", "../shop", "acme/sh op", "acme/shop?x=1"} {
		if err := s.run(repository); err == nil {
			t.Errorf("%q accepted", repository)
		}
	}
	s.env["GITHUB_API_URL"] = "http://api.github.test"
	if err := s.run("acme/shop"); err == nil {
		t.Error("plain http accepted")
	}
	if len(s.fake.calls) != 0 {
		t.Errorf("calls %v", s.fake.calls)
	}
}

func TestGitHubErrorsCarryNoReplyAndRedirectsAreNotFollowed(t *testing.T) {
	for _, status := range []int{http.StatusFound, http.StatusUnauthorized, http.StatusUnprocessableEntity} {
		s := prepare(t)
		s.fake.status = status
		err := s.run("acme/shop")
		if err == nil {
			t.Fatalf("%d accepted", status)
		}
		s.quiet(t, err)
		if len(s.fake.calls) != 1 {
			t.Errorf("%d: calls %v", status, s.fake.calls)
		}
	}
}

func TestBadKeyIsNotEchoed(t *testing.T) {
	s := prepare(t)
	if err := os.WriteFile(s.env["GITHUB_APP_PRIVATE_KEY_FILE"], []byte(secret), 0o600); err != nil {
		t.Fatal(err)
	}
	err := s.run("acme/shop")
	if err == nil {
		t.Fatal("accepted")
	}
	s.quiet(t, err)
}

func TestRevokesATokenOfAnUnreadableReply(t *testing.T) {
	s := prepare(t)
	s.fake.grant["expires_at"] = "soon"
	err := s.run("acme/shop")
	if err == nil {
		t.Error("accepted")
	}
	s.quiet(t, err)
	if s.fake.revoked != "Bearer "+secret {
		t.Error("not revoked")
	}
	if _, err := os.Stat(s.out); err == nil {
		t.Error("token written")
	}
}
