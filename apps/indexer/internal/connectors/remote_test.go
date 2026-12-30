package connectors

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"testing"
)

// recorded serves testdata files by path and page cursor; anything else is missing.
func recorded(t *testing.T, routes map[string]string, seen *[]string) string {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		key := r.URL.Path
		for _, name := range []string{"cursor", "nextPageToken"} {
			if page := r.URL.Query().Get(name); page != "" {
				key += "?" + page
			}
		}
		if seen != nil {
			*seen = append(*seen, r.Header.Get("Authorization"))
		}
		file, ok := routes[key]
		switch {
		case !ok:
			w.WriteHeader(http.StatusNotFound)
		case strings.HasPrefix(file, "{"):
			_, _ = w.Write([]byte(file))
		default:
			data, err := os.ReadFile("testdata/" + file)
			if err != nil {
				t.Error(err)
			}
			_, _ = w.Write(data)
		}
	}))
	t.Cleanup(server.Close)
	return server.URL
}

func listed(l Listing) []string {
	var out []string
	for _, d := range l.Documents {
		out = append(out, d.Path)
	}
	slices.Sort(out)
	return out
}

func confluenceRoutes() map[string]string {
	routes := map[string]string{
		"/wiki/api/v2/spaces/42/pages":     "confluence-pages-1.json",
		"/wiki/api/v2/spaces/42/pages?two": "confluence-pages-2.json",
		"/wiki/api/v2/pages/101":           "confluence-page-101.json",
		"/wiki/api/v2/pages/100":           `{"id":"100","status":"current","spaceId":"42","version":{"number":3,"createdAt":"2026-12-01T10:00:00.000Z"}}`,
	}
	for _, id := range []string{"100", "101", "103", "104"} {
		routes["/wiki/rest/api/content/"+id+"/restriction/byOperation/read"] = "confluence-open.json"
	}
	routes["/wiki/rest/api/content/102/restriction/byOperation/read"] = "confluence-restricted.json"
	return routes
}

// matches checks the rule of the pipeline: a read revision equals the listed one.
func matches(t *testing.T, c Connector, path string) Document {
	t.Helper()
	listing, err := c.List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	document, err := c.Read(context.Background(), path)
	if err != nil {
		t.Fatal(err)
	}
	i := slices.IndexFunc(listing.Documents, func(m Meta) bool { return m.Path == path })
	if i < 0 || listing.Documents[i].Version != document.Version || !listing.Documents[i].ModifiedAt.Equal(document.ModifiedAt) {
		t.Fatalf("listed %+v, read %+v", listing.Documents, document.Meta)
	}
	return document
}

func TestConfluence(t *testing.T) {
	var auth []string
	c := &Confluence{Space: "42", API: API{BaseURL: recorded(t, confluenceRoutes(), &auth), User: "bot", Token: "secret"}}
	listing, err := c.List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	// 102 is restricted, 103 is below it and 104 is in a folder whose restrictions are unknown.
	if got := listed(listing); !slices.Equal(got, []string{"100.md", "101.md"}) {
		t.Fatalf("listed %q", got)
	}
	if !strings.HasPrefix(auth[0], "Basic ") {
		t.Fatalf("authorization %q", auth[0])
	}
	want := "# Повернення коштів\n\n## Строки\n\nКошти повертають за 5\u00a0днів.\n\nmake refund\n\nПерший\n\nДругий\n"
	if got := string(matches(t, c, "101.md").Content); got != want {
		t.Fatalf("content %q", got)
	}
	for _, path := range []string{"102.md", "999.md", "../1.md", "101"} {
		if _, err := c.Read(context.Background(), path); !errors.Is(err, ErrNotFound) {
			t.Errorf("%s: %v", path, err)
		}
	}
}

func TestConfluenceNeverGuessesAccess(t *testing.T) {
	routes := confluenceRoutes()
	delete(routes, "/wiki/rest/api/content/101/restriction/byOperation/read")
	c := &Confluence{Space: "42", API: API{BaseURL: recorded(t, routes, nil)}}
	if _, err := c.List(context.Background()); err == nil || errors.Is(err, ErrNotFound) {
		t.Fatalf("a failed restriction check must fail the listing: %v", err)
	}
	if _, err := c.Read(context.Background(), "101.md"); err == nil || errors.Is(err, ErrNotFound) {
		t.Fatalf("read without a restriction check: %v", err)
	}
	// A parent restricted after the listing hides the child on read.
	routes = confluenceRoutes()
	routes["/wiki/rest/api/content/100/restriction/byOperation/read"] = "confluence-restricted.json"
	c.BaseURL = recorded(t, routes, nil)
	if _, err := c.Read(context.Background(), "101.md"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("child of a restricted page: %v", err)
	}
}

func TestJira(t *testing.T) {
	var auth []string
	url := recorded(t, map[string]string{
		"/rest/api/3/search/jql":     "jira-search-1.json",
		"/rest/api/3/search/jql?two": "jira-search-2.json",
		"/rest/api/3/issue/SUP-1":    "jira-issue-SUP-1.json",
		"/rest/api/3/issue/SUP-2":    `{"key":"SUP-2","fields":{"updated":"2026-12-01T12:00:00.000+0200","project":{"key":"SUP"},"security":{"name":"HR only"}}}`,
		"/rest/api/3/issue/SUP-9":    `{"key":"OPS-1","fields":{"updated":"2026-12-01T12:00:00.000+0200","project":{"key":"OPS"}}}`,
	}, &auth)
	c := &Jira{Project: "SUP", API: API{BaseURL: url, Token: "secret"}}
	listing, err := c.List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if got := listed(listing); !slices.Equal(got, []string{"SUP-1.md", "SUP-3.md"}) || auth[0] != "Bearer secret" {
		t.Fatalf("listed %q, %q", got, auth[0])
	}
	content := string(matches(t, c, "SUP-1.md").Content)
	for _, want := range []string{"# SUP-1: Помилка експорту", "Status: Open", "Експорт падає з кодом EXP-101.", "Відомо, виправляємо."} {
		if !strings.Contains(content, want) {
			t.Errorf("content lacks %q: %q", want, content)
		}
	}
	if strings.Contains(content, "АДМІНАМ") || strings.Contains(content, "ВНУТРІШНІЙ") {
		t.Fatalf("restricted comments: %q", content)
	}
	// Restricted, moved to another project, deleted, and a path that is not a key.
	for _, path := range []string{"SUP-2.md", "SUP-9.md", "SUP-4.md", "SUP-1/../x.md"} {
		if _, err := c.Read(context.Background(), path); !errors.Is(err, ErrNotFound) {
			t.Errorf("%s: %v", path, err)
		}
	}
}

func TestRecords(t *testing.T) {
	url := recorded(t, map[string]string{
		"/api/records": "records-1.json", "/api/records?two": "records-2.json", "/api/records/T-1": "records-T-1.json",
		"/api/records/T-2": `{"id":"T-2","updated_at":"2026-12-01T09:00:00Z","restricted":true}`,
	}, nil)
	c := &Records{API: API{BaseURL: url, Token: "secret"}}
	listing, err := c.List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if got := listed(listing); !slices.Equal(got, []string{"T-1.md", "T-3.md"}) {
		t.Fatalf("listed %q", got)
	}
	want := "# Не працює вхід\n\nservice: auth\nstatus: open\n\nКлієнт не може увійти.\n"
	if got := string(matches(t, c, "T-1.md").Content); got != want {
		t.Fatalf("content %q", got)
	}
	for _, path := range []string{"T-2.md", "T-9.md"} {
		if _, err := c.Read(context.Background(), path); !errors.Is(err, ErrNotFound) {
			t.Errorf("%s: %v", path, err)
		}
	}
}

// An incomplete listing would be read as deletions, so it must be an error.
func TestIncompleteListingsFail(t *testing.T) {
	issues := `{"issues":[],"nextPageToken":"two","isLast":false}`
	for name, c := range map[string]func() Connector{
		"jira without an end marker": func() Connector {
			return &Jira{Project: "SUP", API: API{BaseURL: recorded(t, map[string]string{"/rest/api/3/search/jql": `{"issues":[]}`}, nil)}}
		},
		"jira repeating a page": func() Connector {
			return &Jira{Project: "SUP", API: API{BaseURL: recorded(t, map[string]string{"/rest/api/3/search/jql": issues, "/rest/api/3/search/jql?two": issues}, nil)}}
		},
		"records without a cursor field": func() Connector {
			return &Records{API: API{BaseURL: recorded(t, map[string]string{"/api/records": `{"records":[]}`}, nil)}}
		},
		"missing second page": func() Connector {
			return &Records{API: API{BaseURL: recorded(t, map[string]string{"/api/records": "records-1.json"}, nil)}}
		},
		"confluence link to another host": func() Connector {
			return &Confluence{Space: "42", API: API{BaseURL: recorded(t, map[string]string{
				"/wiki/api/v2/spaces/42/pages": `{"results":[],"_links":{"next":"https://other.example/x"}}`}, nil)}}
		},
	} {
		if _, err := c().List(context.Background()); err == nil || errors.Is(err, ErrNotFound) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestAPIKeepsTheTokenAndHidesIt(t *testing.T) {
	leaked := false
	other := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { leaked = true }))
	defer other.Close()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, other.URL, http.StatusFound)
	}))
	defer server.Close()
	c := &Records{API: API{BaseURL: server.URL, Token: "secret"}}
	if _, err := c.List(context.Background()); err == nil || strings.Contains(err.Error(), "secret") || leaked {
		t.Fatalf("error %v, followed %v", err, leaked)
	}
	for _, bad := range []string{"http://crm.example", "ftp://127.0.0.1", "https://user:pass@crm.example", "crm.example", "https://crm.example?a=1"} {
		if err := CheckBaseURL(bad); err == nil {
			t.Errorf("%s is accepted", bad)
		}
	}
	for _, good := range []string{"https://crm.example", "https://crm.example/base", "http://127.0.0.1:8080", "http://localhost"} {
		if err := CheckBaseURL(good); err != nil {
			t.Errorf("%s: %v", good, err)
		}
	}
}
