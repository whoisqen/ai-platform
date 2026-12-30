package actions

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/go-jose/go-jose/v4"
	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

var alice = auth.Identity{Subject: "alice", Groups: []string{"support"}}

func issue(summary string) map[string]string {
	return map[string]string{"project": "SUP", "summary": summary}
}

func draft(t *testing.T, store *Store, who auth.Identity) Draft {
	t.Helper()
	d, err := store.Draft(who, "jira", "create_issue", issue("Помилка"))
	if err != nil {
		t.Fatal(err)
	}
	return d
}

func TestDraftExpires(t *testing.T) {
	store := NewStore(true)
	now := time.Now()
	store.now = func() time.Time { return now }
	d := draft(t, store, alice)
	now = now.Add(draftLife)
	if _, _, err := store.Ask(alice, d.Code); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expired draft: %v", err)
	}
}

func TestDraftExpiresWhileTheDialogIsOpen(t *testing.T) {
	store := NewStore(true)
	now := time.Now()
	store.now = func() time.Time { return now }
	d := draft(t, store, alice)
	_, state, err := store.Ask(alice, d.Code)
	if err != nil {
		t.Fatal(err)
	}
	now = now.Add(draftLife)
	if _, err := store.Confirm(alice, d.Code, state, true); !errors.Is(err, ErrNotFound) || len(store.written) != 0 {
		t.Fatalf("expired draft was confirmed: %v %v", err, store.written)
	}
}

func TestPendingDraftsAreBounded(t *testing.T) {
	store := NewStore(true)
	for range maxDrafts {
		draft(t, store, alice)
	}
	if _, err := store.Draft(alice, "jira", "create_issue", issue("ще")); !errors.Is(err, ErrTooMany) {
		t.Fatalf("limit: %v", err)
	}
	draft(t, store, auth.Identity{Subject: "bob", Groups: []string{"support"}})
}

func TestDraftKeepsItsOwnCopyOfFields(t *testing.T) {
	store := NewStore(true)
	fields := issue("Помилка")
	d, err := store.Draft(alice, "jira", "create_issue", fields)
	if err != nil {
		t.Fatal(err)
	}
	fields["summary"] = "інше"
	d.Fields["summary"] = "інше"
	asked, _, err := store.Ask(alice, d.Code)
	if err != nil || asked.Fields["summary"] != "Помилка" {
		t.Fatalf("fields changed after the draft: %v %v", asked.Fields, err)
	}
}

func TestMessageCannotBeSpoofedByAFieldValue(t *testing.T) {
	store := NewStore(true)
	d, err := store.Draft(alice, "jira", "create_issue", issue("a\nproject: \"HR\"\u202e"))
	if err != nil {
		t.Fatal(err)
	}
	got := message(d)
	if strings.ContainsRune(got, '\u202e') || strings.Count(got, "\n") != 2 {
		t.Fatalf("value breaks the dialog: %q", got)
	}
}

func TestConcurrentAnswersWriteOnce(t *testing.T) {
	store := NewStore(true)
	d := draft(t, store, alice)
	_, state, err := store.Ask(alice, d.Code)
	if err != nil {
		t.Fatal(err)
	}
	var written sync.Map
	var group sync.WaitGroup
	for i := range 20 {
		group.Add(1)
		go func() {
			defer group.Done()
			if _, err := store.Confirm(alice, d.Code, state, true); err == nil {
				written.Store(i, true)
			}
		}()
	}
	group.Wait()
	count := 0
	written.Range(func(_, _ any) bool { count++; return true })
	if count != 1 || len(store.written) != 1 || store.written[0].author != "alice" {
		t.Fatalf("writes: %d %v", count, store.written)
	}
}

type bearer string

func (b bearer) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Authorization", "Bearer "+string(b))
	return http.DefaultTransport.RoundTrip(r)
}

// connect runs the server behind real token verification and returns a client with the given dialog.
func connect(t *testing.T, store *Store, dialog func(context.Context, *mcp.ElicitRequest) (*mcp.ElicitResult, error)) *mcp.ClientSession {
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
	server := auth.NewServer("actions")
	Register(server, store)
	handler, err := auth.Handler("actions", auth.Config{Issuer: issuer.URL, JWKSURL: issuer.URL, Audience: "chat"}, server)
	if err != nil {
		t.Fatal(err)
	}
	web := httptest.NewServer(handler)
	t.Cleanup(web.Close)
	signer, err := jose.NewSigner(jose.SigningKey{Algorithm: jose.RS256, Key: key}, (&jose.SignerOptions{}).WithHeader("kid", "k"))
	if err != nil {
		t.Fatal(err)
	}
	payload, _ := json.Marshal(map[string]any{
		"iss": issuer.URL, "aud": "chat", "sub": "alice", "exp": time.Now().Add(time.Minute).Unix(), "groups": []string{"support"},
	})
	signed, err := signer.Sign(payload)
	if err != nil {
		t.Fatal(err)
	}
	token, err := signed.CompactSerialize()
	if err != nil {
		t.Fatal(err)
	}
	client := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "0"}, &mcp.ClientOptions{ElicitationHandler: dialog})
	session, err := client.Connect(context.Background(), &mcp.StreamableClientTransport{
		Endpoint: web.URL, HTTPClient: &http.Client{Transport: bearer(token)}, DisableStandaloneSSE: true,
	}, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = session.Close() })
	return session
}

func TestChatClientAsksTheEmployee(t *testing.T) {
	for _, answer := range []string{"accept", "decline"} {
		t.Run(answer, func(t *testing.T) {
			store := NewStore(true)
			asked := 0
			session := connect(t, store, func(context.Context, *mcp.ElicitRequest) (*mcp.ElicitResult, error) {
				asked++
				return &mcp.ElicitResult{Action: answer}, nil
			})
			d := draft(t, store, alice)
			result, err := session.CallTool(context.Background(), &mcp.CallToolParams{Name: "confirm_action", Arguments: map[string]any{"code": d.Code}})
			if err != nil {
				t.Fatal(err)
			}
			want := 0
			if answer == "accept" {
				want = 1
			}
			if asked != 1 || result.IsError == (answer == "accept") || len(store.written) != want {
				t.Fatalf("asked %d, result %+v, written %v", asked, result, store.written)
			}
		})
	}
}
