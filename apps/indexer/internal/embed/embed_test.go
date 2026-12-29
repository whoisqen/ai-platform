package embed

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"
)

type fakeModel struct{ calls []string }

func (f *fakeModel) Embed(_ context.Context, texts []string) ([][]float32, error) {
	f.calls = append(f.calls, texts...)
	out := make([][]float32, len(texts))
	for i, text := range texts {
		out[i] = []float32{float32(len(text))}
	}
	return out, nil
}

type mapCache map[string][]float32

func (m mapCache) Vectors(_ context.Context, model, version string, hashes []string) (map[string][]float32, error) {
	out := map[string][]float32{}
	for _, h := range hashes {
		if v, ok := m[model+"/"+version+"/"+h]; ok {
			out[h] = v
		}
	}
	return out, nil
}

func (m mapCache) SaveVectors(_ context.Context, model, version string, vectors map[string][]float32) error {
	for h, v := range vectors {
		m[model+"/"+version+"/"+h] = v
	}
	return nil
}

func TestCachedCallsModelOnlyForNewText(t *testing.T) {
	model, cache := &fakeModel{}, mapCache{}
	c := Cached{Model: model, Cache: cache, Name: "m", Version: "1", Batch: 2}
	got, err := c.Embed(context.Background(), []string{"a", "bb", "a", "ccc"})
	if err != nil {
		t.Fatal(err)
	}
	if len(got) != 4 || got[0][0] != 1 || got[1][0] != 2 || got[2][0] != 1 || got[3][0] != 3 {
		t.Fatalf("vectors %v", got)
	}
	if !slices.Equal(model.calls, []string{"a", "bb", "ccc"}) {
		t.Fatalf("calls %q", model.calls)
	}
	model.calls = nil
	if _, err := c.Embed(context.Background(), []string{"a", "new"}); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(model.calls, []string{"new"}) {
		t.Fatalf("calls %q", model.calls)
	}
	for _, other := range []Cached{{Model: model, Cache: cache, Name: "m", Version: "2"}, {Model: model, Cache: cache, Name: "n", Version: "1"}} {
		model.calls = nil
		if _, err := other.Embed(context.Background(), []string{"a"}); err != nil {
			t.Fatal(err)
		}
		if len(model.calls) != 1 {
			t.Fatalf("%s/%s reused another model's vector", other.Name, other.Version)
		}
	}
}

func TestHTTPRetriesBusyAndOrdersByIndex(t *testing.T) {
	requests := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests++
		if requests == 1 {
			w.WriteHeader(http.StatusTooManyRequests)
			return
		}
		var body struct {
			Model string   `json:"model"`
			Input []string `json:"input"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil || body.Model != "m" || len(body.Input) != 2 {
			t.Errorf("request %+v %v", body, err)
		}
		if r.URL.Path != "/v1/embeddings" || r.Header.Get("Authorization") != "Bearer k" {
			t.Errorf("path %s", r.URL.Path)
		}
		_, _ = w.Write([]byte(`{"data":[{"index":1,"embedding":[2]},{"index":0,"embedding":[1]}]}`))
	}))
	defer server.Close()
	client := &HTTP{BaseURL: server.URL, APIKey: "k", ModelName: "m", Backoff: time.Millisecond}
	got, err := client.Embed(context.Background(), []string{"x", "y"})
	if err != nil {
		t.Fatal(err)
	}
	if requests != 2 || got[0][0] != 1 || got[1][0] != 2 {
		t.Fatalf("requests %d vectors %v", requests, got)
	}
}

func TestHTTPErrorsDoNotCarryText(t *testing.T) {
	for _, reply := range []struct {
		status int
		body   string
	}{{400, "secret paragraph"}, {200, `{"data":[]}`}, {200, `{"data":[{"index":0,"embedding":[]}]}`}, {200, `secret paragraph`}, {503, "secret paragraph"}} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(reply.status)
			_, _ = w.Write([]byte(reply.body))
		}))
		client := &HTTP{BaseURL: server.URL, ModelName: "m", Backoff: time.Millisecond}
		_, err := client.Embed(context.Background(), []string{"secret paragraph"})
		server.Close()
		if err == nil || strings.Contains(err.Error(), "secret") {
			t.Fatalf("status %d: %v", reply.status, err)
		}
		if reply.status == 503 && !errors.Is(err, ErrBusy) {
			t.Fatalf("want ErrBusy, got %v", err)
		}
	}
}
