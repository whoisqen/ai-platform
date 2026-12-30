package audit

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

type memory struct {
	mu      sync.Mutex
	records []Record
	down    bool
}

func (m *memory) Append(_ context.Context, r Record) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.down {
		return os.ErrDeadlineExceeded
	}
	m.records = append(m.records, r)
	return nil
}

func setup(t *testing.T, max int) (*Relay, *memory, string) {
	t.Helper()
	store := &memory{}
	collector := httptest.NewServer(CollectorHandler(store, time.Now))
	t.Cleanup(collector.Close)
	dir := t.TempDir()
	token := filepath.Join(dir, "token")
	if err := os.WriteFile(token, []byte("relay-token\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	queue := filepath.Join(dir, "queue")
	relay, err := NewRelay(RelayConfig{
		CollectorURL: collector.URL, TokenFile: token, QueueDir: queue, MaxRecords: max,
		Timeout: time.Second, Starter: func(*http.Request) string { return "user-1" },
	})
	if err != nil {
		t.Fatal(err)
	}
	return relay, store, queue
}

func send(t *testing.T, relay *Relay, call, tool, target, outcome string) int {
	t.Helper()
	body, _ := json.Marshal(map[string]any{"call_id": call, "session_id": "s1", "repository": "repo", "tool": tool, "target": target, "outcome": outcome})
	answer := httptest.NewRecorder()
	relay.ServeHTTP(answer, httptest.NewRequest(http.MethodPost, "/v1/events", strings.NewReader(string(body))))
	return answer.Code
}

func queued(t *testing.T, dir string) string {
	t.Helper()
	all := ""
	entries, _ := os.ReadDir(dir)
	for _, e := range entries {
		data, err := os.ReadFile(filepath.Join(dir, e.Name()))
		if err != nil {
			t.Fatal(err)
		}
		all += string(data) + "\n"
	}
	return all
}

func TestRelayDeliversWithVerifiedStarter(t *testing.T) {
	relay, store, _ := setup(t, 10)
	if code := send(t, relay, "c1", "bash", "ls", "started"); code != http.StatusOK {
		t.Fatal(code)
	}
	if len(store.records) != 1 || store.records[0].Starter != "user-1" || store.records[0].ID == "" {
		t.Fatalf("records: %+v", store.records)
	}
}

func TestRelayQueuesMaskedRecordsAndDeliversLater(t *testing.T) {
	relay, store, dir := setup(t, 10)
	store.down = true
	if code := send(t, relay, "c1", "bash", "x --password canary-secret", "started"); code != http.StatusOK {
		t.Fatal(code)
	}
	text := queued(t, dir)
	if text == "" || strings.Contains(text, "canary-secret") || strings.Contains(text, "relay-token") {
		t.Fatalf("queue: %q", text)
	}
	store.down = false
	relay.Flush(context.Background())
	if len(store.records) != 1 || queued(t, dir) != "" {
		t.Fatalf("records %d, queue %q", len(store.records), queued(t, dir))
	}
}

func TestFullQueueBlocksChangesNotReads(t *testing.T) {
	relay, store, _ := setup(t, 2)
	store.down = true
	if code := send(t, relay, "c1", "bash", "ls", "started"); code != http.StatusOK {
		t.Fatal(code)
	}
	for _, tool := range []string{"bash", "edit", "some_mcp_tool"} {
		if code := send(t, relay, "c2", tool, "a", "started"); code != http.StatusServiceUnavailable {
			t.Errorf("%s: %d", tool, code)
		}
	}
	if code := send(t, relay, "c3", "read", "a", "started"); code != http.StatusOK {
		t.Errorf("read: %d", code)
	}
	// The room reserved for the outcome of c1 is still there.
	if code := send(t, relay, "c1", "bash", "ls", "succeeded"); code != http.StatusOK {
		t.Errorf("outcome: %d", code)
	}
}

func TestQueueSurvivesRestartWithItsBound(t *testing.T) {
	relay, store, dir := setup(t, 2)
	store.down = true
	send(t, relay, "c1", "bash", "ls", "started")
	send(t, relay, "c1", "bash", "ls", "succeeded")
	again, err := NewRelay(relay.config)
	if err != nil {
		t.Fatal(err)
	}
	if code := send(t, again, "c2", "bash", "ls", "started"); code != http.StatusServiceUnavailable {
		t.Fatalf("code %d, queue %s", code, queued(t, dir))
	}
}

func TestUnwritableQueueBlocksChanges(t *testing.T) {
	relay, store, dir := setup(t, 10)
	store.down = true
	if err := os.RemoveAll(dir); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(dir, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if code := send(t, relay, "c1", "write", "a", "started"); code != http.StatusServiceUnavailable {
		t.Fatal(code)
	}
	if code := send(t, relay, "c2", "read", "a", "started"); code != http.StatusOK {
		t.Fatal(code)
	}
}

func TestRelayRefusesContentFields(t *testing.T) {
	relay, store, _ := setup(t, 10)
	answer := httptest.NewRecorder()
	relay.ServeHTTP(answer, httptest.NewRequest(http.MethodPost, "/v1/events",
		strings.NewReader(`{"call_id":"c","session_id":"s","tool":"write","outcome":"started","content":"body"}`)))
	if answer.Code != http.StatusBadRequest || len(store.records) != 0 {
		t.Fatal(answer.Code)
	}
}

func TestCollectorOffersAppendOnly(t *testing.T) {
	handler := CollectorHandler(&memory{}, time.Now)
	for _, method := range []string{http.MethodGet, http.MethodPut, http.MethodPatch, http.MethodDelete} {
		answer := httptest.NewRecorder()
		handler.ServeHTTP(answer, httptest.NewRequest(method, "/v1/records", nil))
		if answer.Code != http.StatusMethodNotAllowed {
			t.Errorf("%s: %d", method, answer.Code)
		}
	}
}

func TestRefusedRecordDoesNotJamTheQueue(t *testing.T) {
	relay, store, dir := setup(t, 10)
	store.down = true
	send(t, relay, "c1", "bash", "ls", "started")
	if err := os.WriteFile(filepath.Join(dir, "0-bad.json"), []byte(`{"id":"bad"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	store.down = false
	relay.Flush(context.Background())
	if len(store.records) != 1 {
		t.Fatalf("delivered %d", len(store.records))
	}
	if _, err := os.Stat(filepath.Join(dir, "0-bad.json.rejected")); err != nil {
		t.Fatal(err)
	}
}
