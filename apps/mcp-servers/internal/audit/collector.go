package audit

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"time"
)

// Appender stores a record; storing the same record again must succeed.
type Appender interface {
	Append(ctx context.Context, record Record) error
}

const (
	maxBody = 64 << 10
	// Older records are dated on arrival, so that nothing lands in an archived day.
	maxLate = 25 * 24 * time.Hour
	maxSkew = 5 * time.Minute
)

// decode reads one JSON object and refuses unknown fields such as file contents.
func decode(w http.ResponseWriter, r *http.Request, into any) error {
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, maxBody))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(into); err != nil {
		return err
	}
	if _, err := decoder.Token(); err != io.EOF {
		return errors.New("trailing data")
	}
	return nil
}

// CollectorHandler offers one operation: POST /v1/records appends a record.
func CollectorHandler(store Appender, now func() time.Time) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/records", func(w http.ResponseWriter, r *http.Request) {
		var record Record
		if decode(w, r, &record) != nil {
			http.Error(w, "invalid record", http.StatusBadRequest)
			return
		}
		if current := now(); record.At.Before(current.Add(-maxLate)) || record.At.After(current.Add(maxSkew)) {
			record.At = current
		}
		if err := Clean(&record); err != nil {
			http.Error(w, "invalid record", http.StatusBadRequest)
			return
		}
		if err := store.Append(r.Context(), record); err != nil {
			slog.Error("append failed", "record", record.ID, "error", err)
			http.Error(w, "unavailable", http.StatusServiceUnavailable)
		}
	})
	return mux
}
