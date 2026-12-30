package index

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
)

type recorder struct {
	requests []string
	exists   bool
}

func (r *recorder) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	body, _ := io.ReadAll(req.Body)
	var compact any
	_ = json.Unmarshal(body, &compact)
	encoded, _ := json.Marshal(compact)
	if req.Header.Get("api-key") != "k" {
		w.WriteHeader(http.StatusUnauthorized)
		return
	}
	r.requests = append(r.requests, req.Method+" "+req.URL.RequestURI()+" "+string(encoded))
	if !r.exists && req.URL.Path != "/collections/docs" {
		w.WriteHeader(http.StatusNotFound)
		return
	}
	switch {
	case req.Method == http.MethodGet && !r.exists:
		w.WriteHeader(http.StatusNotFound)
	case req.Method == http.MethodPut && req.URL.Path == "/collections/docs":
		r.exists = true
	}
}

func TestQdrantRequests(t *testing.T) {
	rec := &recorder{}
	server := httptest.NewServer(rec)
	defer server.Close()
	q := &Qdrant{URL: server.URL, APIKey: "k", Collection: "docs"}
	ctx := context.Background()

	// A missing collection has nothing to delete or update.
	if err := q.DeleteExcept(ctx, "s/a", nil); err != nil {
		t.Fatal(err)
	}
	if err := q.SetGroups(ctx, "s/a", []string{"hr"}); err != nil {
		t.Fatal(err)
	}
	rec.requests = nil
	point := Point{ID: "id1", Vector: []float32{1, 2}, Payload: Payload{DocID: "s/a", Text: "export", Groups: []string{"hr"}}}
	if err := q.Upsert(ctx, []Point{point}); err != nil {
		t.Fatal(err)
	}
	if err := q.DeleteExcept(ctx, "s/a", []string{"id1"}); err != nil {
		t.Fatal(err)
	}
	if err := q.DeleteExcept(ctx, "s/a", nil); err != nil {
		t.Fatal(err)
	}
	if err := q.SetGroups(ctx, "s/a", []string{"sales"}); err != nil {
		t.Fatal(err)
	}
	want := []string{
		`GET /collections/docs null`,
		`PUT /collections/docs {"sparse_vectors":{"text":{"modifier":"idf"}},"vectors":{"dense":{"distance":"Cosine","size":2}}}`,
		`PUT /collections/docs/index?wait=true {"field_name":"doc_id","field_schema":"keyword"}`,
		`PUT /collections/docs/index?wait=true {"field_name":"groups","field_schema":"keyword"}`,
		`PUT /collections/docs/points?wait=true {"points":[{"id":"id1","payload":`,
		`POST /collections/docs/points/delete?wait=true {"filter":{"must":[{"key":"doc_id","match":{"value":"s/a"}}],"must_not":[{"has_id":["id1"]}]}}`,
		`POST /collections/docs/points/delete?wait=true {"filter":{"must":[{"key":"doc_id","match":{"value":"s/a"}}]}}`,
		`POST /collections/docs/points/payload?wait=true {"filter":{"must":[{"key":"doc_id","match":{"value":"s/a"}}]},"payload":{"groups":["sales"]}}`,
	}
	if !slices.EqualFunc(rec.requests, want, strings.HasPrefix) {
		t.Fatalf("requests:\n%s", strings.Join(rec.requests, "\n"))
	}
}

func TestQdrantError(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusBadRequest)
		_, _ = w.Write([]byte("secret text"))
	}))
	defer server.Close()
	q := &Qdrant{URL: server.URL, Collection: "docs"}
	err := q.Upsert(context.Background(), []Point{{ID: "i", Vector: []float32{1}}})
	if err == nil || strings.Contains(err.Error(), "secret") {
		t.Fatalf("%v", err)
	}
}

func TestPointVectors(t *testing.T) {
	data, err := json.Marshal(Point{ID: "i", Vector: []float32{1}, Payload: Payload{Heading: "Export", Text: "error"}})
	if err != nil {
		t.Fatal(err)
	}
	var got struct {
		Vector struct {
			Dense []float32 `json:"dense"`
			Text  struct {
				Indices []uint32 `json:"indices"`
			} `json:"text"`
		} `json:"vector"`
	}
	// The sparse vector covers the heading and the body.
	if err := json.Unmarshal(data, &got); err != nil || len(got.Vector.Dense) != 1 || len(got.Vector.Text.Indices) != 2 {
		t.Fatalf("%v %s", err, data)
	}
}
