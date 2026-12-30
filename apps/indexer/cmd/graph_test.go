package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestGraphSourcesNeedGroupsAndAnOwner(t *testing.T) {
	load := func(source string) (int, error) {
		file := filepath.Join(t.TempDir(), "sources.json")
		if err := os.WriteFile(file, []byte(`{"sources":[`+source+`]}`), 0o600); err != nil {
			t.Fatal(err)
		}
		_, graphs, err := loadConfig(file, t.TempDir())
		return len(graphs), err
	}
	for source, want := range map[string]int{
		`{"name":"a","type":"files","root":"/r","groups":["hr"]}`:                              0,
		`{"name":"a","type":"files","root":"/r","groups":["hr"],"service":"a","owner":"team"}`: 1,
		`{"name":"a","type":"git","url":"u","branch":"main","groups":["hr"],"records":true}`:   1,
	} {
		if got, err := load(source); err != nil || got != want {
			t.Errorf("%s: %d %v", source, got, err)
		}
	}
	for _, source := range []string{
		`{"name":"a","type":"files","root":"/r","groups":["hr"],"service":"a"}`,
		`{"name":"a","type":"files","root":"/r","groups":["hr"],"service":"A b","owner":"t"}`,
		`{"name":"a","type":"files","root":"/r","service":"a","owner":"t"}`,
		`{"name":"a","type":"files","root":"/r","path_groups":{"x/":["hr"]},"records":true}`,
		`{"name":"a","type":"files","root":"/r","groups":["hr"],"records":true,"service":"a","owner":"t"}`,
	} {
		if _, err := load(source); err == nil {
			t.Errorf("accepted: %s", source)
		}
	}
}
