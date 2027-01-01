package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestRemoteSources(t *testing.T) {
	t.Setenv("TEST_TOKEN", "value")
	load := func(source string) error {
		file := filepath.Join(t.TempDir(), "sources.json")
		if err := os.WriteFile(file, []byte(`{"sources":[`+source+`]}`), 0o600); err != nil {
			t.Fatal(err)
		}
		sources, err := loadSources(file, t.TempDir())
		if err == nil && (len(sources) != 1 || sources[0].Connector == nil) {
			t.Fatalf("%s: %+v", source, sources)
		}
		if err == nil && sources[0].Tickets != (sources[0].Name == "desk") {
			t.Fatalf("%s: tickets %v", source, sources[0].Tickets)
		}
		return err
	}
	const common = `"url":"https://api.example","token_env":"TEST_TOKEN","groups":["support"]`
	for _, good := range []string{
		`{"name":"wiki","type":"confluence","space":"42",` + common + `}`,
		`{"name":"tasks","type":"jira","project":"SUP",` + common + `}`,
		`{"name":"crm","type":"crm",` + common + `}`,
		`{"name":"desk","type":"helpdesk",` + common + `}`,
	} {
		if err := load(good); err != nil {
			t.Errorf("%s: %v", good, err)
		}
	}
	for _, bad := range []string{
		`{"name":"wiki","type":"confluence",` + common + `}`,
		`{"name":"wiki","type":"confluence","space":"../1",` + common + `}`,
		`{"name":"tasks","type":"jira","project":"SUP\" OR project = \"HR",` + common + `}`,
		`{"name":"crm","type":"crm","url":"http://api.example","token_env":"TEST_TOKEN","groups":["support"]}`,
		`{"name":"crm","type":"crm","url":"https://api.example","groups":["support"]}`,
		`{"name":"crm","type":"crm","url":"https://api.example","token_env":"UNSET_TOKEN","groups":["support"]}`,
		`{"name":"crm","type":"crm","url":"https://api.example","token_env":"TEST_TOKEN","path_groups":{"a/":["support"]}}`,
		`{"name":"crm","type":"crm","url":"https://api.example","token_env":"TEST_TOKEN"}`,
	} {
		if err := load(bad); err == nil {
			t.Errorf("%s is accepted", bad)
		}
	}
}

// The graph reads only directories and repositories; anything else would be cloned as if it were Git.
func TestRemoteSourcesDoNotBuildTheGraph(t *testing.T) {
	t.Setenv("TEST_TOKEN", "test")
	for name, field := range map[string]string{"records": `"records": true`, "service": `"service": "crm", "owner": "sales"`} {
		file := filepath.Join(t.TempDir(), "sources.json")
		config := `{"sources": [{"name": "crm", "type": "crm", "url": "https://crm.example.invalid", "token_env": "TEST_TOKEN", "groups": ["sales"], ` + field + `}]}`
		if err := os.WriteFile(file, []byte(config), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, graphs, err := loadConfig(file, t.TempDir()); err == nil {
			t.Errorf("%s: accepted as a graph source: %+v", name, graphs)
		}
	}
}
