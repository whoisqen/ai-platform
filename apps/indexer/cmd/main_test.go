package main

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestNextNight(t *testing.T) {
	for now, want := range map[string]time.Duration{
		"2026-12-30T01:00:00Z":      time.Hour,
		"2026-12-30T02:00:00Z":      24 * time.Hour,
		"2026-12-30T23:00:00Z":      3 * time.Hour,
		"2026-12-30T03:30:00+02:00": 30 * time.Minute,
	} {
		at, err := time.Parse(time.RFC3339, now)
		if err != nil {
			t.Fatal(err)
		}
		if got := untilNight(at); got != want {
			t.Errorf("%s: %v, want %v", now, got, want)
		}
	}
}

func load(t *testing.T, text string) ([]string, error) {
	t.Helper()
	file := filepath.Join(t.TempDir(), "sources.json")
	if err := os.WriteFile(file, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	sources, err := loadSources(file, t.TempDir())
	var names []string
	for _, s := range sources {
		names = append(names, s.Name)
	}
	return names, err
}

func TestLoadSources(t *testing.T) {
	names, err := load(t, `{"sources":[
		{"name":"docs","type":"files","root":"/srv/docs","path_groups":{"support/":["support"]}},
		{"name":"repo","type":"git","url":"https://git.example/r.git","branch":"main","groups":["developers"]}]}`)
	if err != nil || len(names) != 2 {
		t.Fatalf("%v %v", names, err)
	}
	for name, text := range map[string]string{
		"no sources":        `{"sources":[]}`,
		"leading slash":     `{"sources":[{"name":"a","type":"files","root":"/d","path_groups":{"/hr/":["hr"]}}]}`,
		"dot prefix":        `{"sources":[{"name":"a","type":"files","root":"/d","path_groups":{"./hr/":["hr"]}}]}`,
		"parent prefix":     `{"sources":[{"name":"a","type":"files","root":"/d","path_groups":{"../":["hr"]}}]}`,
		"double slash":      `{"sources":[{"name":"a","type":"files","root":"/d","path_groups":{"a//b/":["hr"]}}]}`,
		"default and rules": `{"sources":[{"name":"a","type":"files","root":"/d","groups":["support"],"path_groups":{"HR/":["hr"]}}]}`,
		"prefix no slash":   `{"sources":[{"name":"a","type":"files","root":"/d","path_groups":{"support":["support"]}}]}`,
		"unknown group":     `{"sources":[{"name":"a","type":"files","root":"/d","groups":["suport"]}]}`,
		"slash group":       `{"sources":[{"name":"a","type":"files","root":"/d","path_groups":{"x/":["/hr"]}}]}`,
		"slash name":        `{"sources":[{"name":"a/b","type":"files","root":"/d"}]}`,
		"duplicate":         `{"sources":[{"name":"a","type":"files","root":"/d"},{"name":"a","type":"files","root":"/e"}]}`,
		"unknown type":      `{"sources":[{"name":"a","type":"ftp"}]}`,
		"no root":           `{"sources":[{"name":"a","type":"files"}]}`,
		"no branch":         `{"sources":[{"name":"a","type":"git","url":"u"}]}`,
		"unknown field":     `{"sources":[{"name":"a","type":"files","root":"/d","group":["hr"]}]}`,
		"not valid JSON":    `{`,
	} {
		if _, err := load(t, text); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
}
