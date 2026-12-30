package auth

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestOnlySubject(t *testing.T) {
	issuer := newIssuer(t)
	if _, err := OnlySubject(issuer.config(), ""); err == nil {
		t.Fatal("empty subject accepted")
	}
	claims := issuer.claims()
	allowed, _ := claims["sub"].(string)
	only, err := OnlySubject(issuer.config(), allowed)
	if err != nil {
		t.Fatal(err)
	}
	other := issuer.claims()
	other["sub"] = "someone-else"
	for _, c := range []struct {
		token string
		want  int
	}{{issuer.token(t, claims), http.StatusOK}, {issuer.token(t, other), http.StatusForbidden}, {"forged", http.StatusUnauthorized}} {
		request := httptest.NewRequest(http.MethodPost, "/", nil)
		request.Header.Set("Authorization", "Bearer "+c.token)
		answer := httptest.NewRecorder()
		only(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {})).ServeHTTP(answer, request)
		if answer.Code != c.want {
			t.Errorf("got %d, want %d", answer.Code, c.want)
		}
	}
}
