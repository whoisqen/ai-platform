package index

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestDeleteExpired(t *testing.T) {
	var path, body string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		data, _ := io.ReadAll(r.Body)
		path, body = r.URL.Path, string(data)
	}))
	defer server.Close()
	q := &Qdrant{URL: server.URL, Collection: "uploads"}
	if err := q.DeleteExpired(context.Background(), time.Unix(1000, 0)); err != nil {
		t.Fatal(err)
	}
	want := `{"filter":{"must":[{"key":"expires_at","range":{"lte":1000}}]}}`
	if path != "/collections/uploads/points/delete" || body != want {
		t.Fatalf("%s %s", path, body)
	}
}
