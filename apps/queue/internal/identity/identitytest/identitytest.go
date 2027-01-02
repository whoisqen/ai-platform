// Package identitytest is a token issuer with a locally generated key, for tests only.
package identitytest

import (
	"crypto/rand"
	"crypto/rsa"
	"encoding/json"
	"maps"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"
)

const (
	Issuer = "https://issuer.test/realms/platform"
	keyID  = "test-key"
)

type TestIssuer struct {
	Key     *rsa.PrivateKey
	JWKSURL string
}

func NewKey(t testing.TB) *rsa.PrivateKey {
	t.Helper()
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	return key
}

func New(t testing.TB) *TestIssuer {
	t.Helper()
	i := &TestIssuer{Key: NewKey(t)}
	set := jose.JSONWebKeySet{Keys: []jose.JSONWebKey{{Key: &i.Key.PublicKey, KeyID: keyID, Algorithm: "RS256", Use: "sig"}}}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(set)
	}))
	t.Cleanup(server.Close)
	i.JWKSURL = server.URL
	return i
}

// Claims returns valid claims for the groups; a nil value in changes removes the claim.
func Claims(changes map[string]any, groups ...string) map[string]any {
	claims := map[string]any{
		"iss": Issuer, "aud": "chat", "sub": "user-1", "groups": groups,
		"iat": time.Now().Unix(), "exp": time.Now().Add(time.Hour).Unix(),
	}
	maps.Copy(claims, changes)
	maps.DeleteFunc(claims, func(_ string, v any) bool { return v == nil })
	return claims
}

func Sign(t testing.TB, alg jose.SignatureAlgorithm, key any, claims map[string]any) string {
	t.Helper()
	signer, err := jose.NewSigner(jose.SigningKey{Algorithm: alg, Key: key}, (&jose.SignerOptions{}).WithHeader("kid", keyID))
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

func (i *TestIssuer) Token(t testing.TB, groups ...string) string {
	t.Helper()
	return Sign(t, jose.RS256, i.Key, Claims(nil, groups...))
}
