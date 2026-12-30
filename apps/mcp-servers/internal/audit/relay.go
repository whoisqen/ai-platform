package audit

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// RelayConfig describes the process that stands between the agent and the collector.
type RelayConfig struct {
	CollectorURL string
	// TokenFile holds the relay's own credential, read again for every delivery.
	TokenFile string
	// QueueDir must not be mounted into the agent container.
	QueueDir   string
	MaxRecords int
	Timeout    time.Duration
	// Starter returns the subject of the verified user token, or "".
	Starter func(*http.Request) string
}

// Relay masks reports, delivers them and keeps them in a bounded queue while the collector is down.
type Relay struct {
	config RelayConfig
	client *http.Client
	mu     sync.Mutex
	// reserved keeps queue room for the outcome of an action that has started.
	reserved map[string]time.Time
}

const reservation = 2 * time.Hour

var errRejected = errors.New("the collector refused the record")

// NewRelay prepares the queue directory.
func NewRelay(config RelayConfig) (*Relay, error) {
	if config.CollectorURL == "" || config.TokenFile == "" || config.QueueDir == "" || config.MaxRecords < 1 || config.Starter == nil {
		return nil, errors.New("collector URL, token file, queue directory, queue size and starter are required")
	}
	if err := os.MkdirAll(config.QueueDir, 0o700); err != nil {
		return nil, fmt.Errorf("create queue: %w", err)
	}
	client := &http.Client{Timeout: config.Timeout, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	return &Relay{config: config, client: client, reserved: map[string]time.Time{}}, nil
}

// report is what the plugin may send; the starter and the time are set here.
type report struct {
	CallID     string `json:"call_id"`
	SessionID  string `json:"session_id"`
	Repository string `json:"repository"`
	Tool       string `json:"tool"`
	Target     string `json:"target"`
	Outcome    string `json:"outcome"`
	Commit     string `json:"commit"`
	Tokens     int64  `json:"tokens"`
}

// ServeHTTP answers 200 when the record is delivered or queued, or when the action only reads.
func (q *Relay) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost || r.URL.Path != "/v1/events" {
		http.NotFound(w, r)
		return
	}
	var in report
	if decode(w, r, &in) != nil {
		http.Error(w, "invalid event", http.StatusBadRequest)
		return
	}
	record := Record{
		ID: rand.Text(), CallID: in.CallID, At: time.Now(), Starter: q.config.Starter(r), SessionID: in.SessionID,
		Repository: in.Repository, Tool: in.Tool, Target: in.Target, Outcome: in.Outcome, Commit: in.Commit, Tokens: in.Tokens,
	}
	if err := Clean(&record); err != nil {
		http.Error(w, "invalid event", http.StatusBadRequest)
		return
	}
	err := q.deliver(r.Context(), record)
	call := record.SessionID + "/" + record.CallID
	switch {
	case err == nil:
		q.settle(call, record)
	case errors.Is(err, errRejected):
		slog.Error("record refused", "record", record.ID, "error", err)
	default:
		if err = q.enqueue(call, record); err != nil {
			slog.Error("record not queued", "record", record.ID, "error", err)
		}
	}
	if err != nil && !IsRead(record.Tool) {
		http.Error(w, "the action cannot be recorded", http.StatusServiceUnavailable)
	}
}

func (q *Relay) settle(call string, record Record) {
	q.mu.Lock()
	defer q.mu.Unlock()
	if record.Outcome != Started {
		delete(q.reserved, call)
	} else if !IsRead(record.Tool) {
		q.reserved[call] = time.Now()
	}
}

// enqueue writes a masked record; a start needs room for itself and for its outcome.
func (q *Relay) enqueue(call string, record Record) error {
	q.mu.Lock()
	defer q.mu.Unlock()
	for key, since := range q.reserved {
		if time.Since(since) > reservation {
			delete(q.reserved, key)
		}
	}
	files, err := q.files()
	if err != nil {
		return err
	}
	_, held := q.reserved[call]
	starting := record.Outcome == Started
	need := len(files) + len(q.reserved) + 1
	switch {
	case IsRead(record.Tool):
		// Reads are kept while there is spare room, so that they never block changes.
		if need > q.config.MaxRecords/2 {
			return errors.New("no spare room for a read")
		}
	case starting:
		need++
	case held:
		need--
	}
	if need > q.config.MaxRecords {
		return errors.New("the queue is full")
	}
	data, err := json.Marshal(record)
	if err != nil {
		return err
	}
	if err := writeFile(q.config.QueueDir, fmt.Sprintf("%020d-%s.json", record.At.UnixNano(), record.ID), data); err != nil {
		return fmt.Errorf("write queue: %w", err)
	}
	if !starting {
		delete(q.reserved, call)
	} else if !IsRead(record.Tool) {
		q.reserved[call] = time.Now()
	}
	return nil
}

func writeFile(dir, name string, data []byte) error {
	file, err := os.CreateTemp(dir, "tmp-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	_, err = file.Write(data)
	err = errors.Join(err, file.Sync(), file.Close())
	if err != nil {
		return err
	}
	if err := os.Rename(file.Name(), filepath.Join(dir, name)); err != nil {
		return err
	}
	parent, err := os.Open(dir)
	if err != nil {
		return err
	}
	return errors.Join(parent.Sync(), parent.Close())
}

func (q *Relay) files() ([]string, error) {
	entries, err := os.ReadDir(q.config.QueueDir)
	if err != nil {
		return nil, fmt.Errorf("read queue: %w", err)
	}
	var files []string
	for _, entry := range entries {
		if strings.HasSuffix(entry.Name(), ".json") {
			files = append(files, filepath.Join(q.config.QueueDir, entry.Name()))
		}
	}
	return files, nil
}

// Flush delivers queued records in order and stops at the first failure.
func (q *Relay) Flush(ctx context.Context) {
	files, err := q.files()
	if err != nil {
		slog.Error("flush failed", "error", err)
		return
	}
	for _, name := range files {
		data, err := os.ReadFile(name)
		if err != nil {
			slog.Error("flush failed", "error", err)
			return
		}
		var record Record
		err = json.Unmarshal(data, &record)
		if err == nil {
			err = q.deliver(ctx, record)
		} else {
			err = errRejected
		}
		switch {
		case errors.Is(err, errRejected):
			// Kept for inspection, out of the way of later records.
			slog.Error("record refused", "record", record.ID, "file", filepath.Base(name))
			err = os.Rename(name, name+".rejected")
		case err != nil:
			slog.Warn("delivery postponed", "record", record.ID, "error", err)
			return
		default:
			err = os.Remove(name)
		}
		if err != nil {
			slog.Error("flush failed", "error", err)
			return
		}
	}
}

func (q *Relay) deliver(ctx context.Context, record Record) error {
	token, err := os.ReadFile(q.config.TokenFile)
	if err != nil {
		return fmt.Errorf("read relay credential: %w", err)
	}
	body, err := json.Marshal(record)
	if err != nil {
		return err
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, strings.TrimSuffix(q.config.CollectorURL, "/")+"/v1/records", bytes.NewReader(body))
	if err != nil {
		return err
	}
	request.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(token)))
	request.Header.Set("Content-Type", "application/json")
	answer, err := q.client.Do(request)
	if err != nil {
		return fmt.Errorf("collector: %w", err)
	}
	defer answer.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(answer.Body, maxBody))
	switch answer.StatusCode {
	case http.StatusOK:
		return nil
	case http.StatusBadRequest:
		return errRejected
	}
	return fmt.Errorf("collector answered %d", answer.StatusCode)
}
