package main

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func getenvOf(values map[string]string) func(string) string {
	return func(name string) string { return values[name] }
}

func questionsFile(t *testing.T, content string) string {
	t.Helper()
	file := filepath.Join(t.TempDir(), "questions.json")
	if err := os.WriteFile(file, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	return file
}

const oneQuestion = `[{"question":"leave","groups":["hr"],"source":"docs","path":"hr/leave.md"}]`

func TestMorningCheckNeedsControlQuestions(t *testing.T) {
	check, err := morningCheck(getenvOf(nil), slog.Default())
	if err != nil || check != nil {
		t.Fatalf("without questions: check set %v, error %v", check != nil, err)
	}
	for name, file := range map[string]string{
		"missing file": filepath.Join(t.TempDir(), "none.json"),
		"not JSON":     questionsFile(t, "["),
		"no questions": questionsFile(t, "[]"),
		"no groups":    questionsFile(t, `[{"question":"leave","source":"docs","path":"a.md"}]`),
	} {
		if _, err := morningCheck(getenvOf(map[string]string{"VERSIONS_QUESTIONS": file}), slog.Default()); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	check, err = morningCheck(getenvOf(map[string]string{"VERSIONS_QUESTIONS": questionsFile(t, oneQuestion)}), slog.Default())
	if err != nil || check == nil {
		t.Fatalf("with questions: check set %v, error %v", check != nil, err)
	}
}

func TestMorningCheckRunsTheCheckCommand(t *testing.T) {
	file := questionsFile(t, oneQuestion)
	t.Setenv("VERSIONS_QUESTIONS", file)
	t.Setenv("DATABASE_URL", "not a database address")
	t.Setenv("QDRANT_URL", "http://127.0.0.1:1")
	t.Setenv("EMBEDDINGS_URL", "http://127.0.0.1:1")
	check, err := morningCheck(os.Getenv, slog.Default())
	if err != nil {
		t.Fatal(err)
	}
	// The command reads its own settings, so its complaint shows that it ran.
	if err := check(context.Background()); err == nil || !strings.Contains(err.Error(), "DATABASE_URL") {
		t.Fatalf("got %v", err)
	}
}

func TestVersionsDatabaseCanBeShared(t *testing.T) {
	values := map[string]string{"DATABASE_URL": "postgres://own"}
	if got := versionsDatabase(getenvOf(values)); got != "postgres://own" {
		t.Errorf("default: %q", got)
	}
	values["VERSIONS_DATABASE_URL"] = "postgres://shared"
	if got := versionsDatabase(getenvOf(values)); got != "postgres://shared" {
		t.Errorf("shared: %q", got)
	}
}

func TestMorningCheckFollowsTheNightJobs(t *testing.T) {
	if checkHour <= summaryHour {
		t.Fatalf("check at %d, summaries at %d", checkHour, summaryHour)
	}
	if got := untilHour(time.Date(2027, 1, 2, checkHour, 0, 0, 0, time.UTC), checkHour); got != 24*time.Hour {
		t.Errorf("next check after %s", got)
	}
}

func TestDailyLoopRunsEveryMorningAndKeepsGoingAfterAFailure(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	mornings := make(chan time.Time)
	results := []error{errors.New("documents_v2 answers 0.50, at the switch 1.00"), nil}
	calls := 0
	var output bytes.Buffer
	done := make(chan struct{})
	go func() {
		defer close(done)
		dailyLoop(ctx, func() <-chan time.Time { return mornings }, func(context.Context) error {
			calls++
			return results[calls-1]
		}, slog.New(slog.NewTextHandler(&output, nil)))
	}()
	mornings <- time.Now()
	mornings <- time.Now()
	cancel()
	<-done
	if calls != 2 {
		t.Fatalf("%d checks", calls)
	}
	if got := output.String(); strings.Count(got, "morning check failed") != 1 || !strings.Contains(got, "0.50") || !strings.Contains(got, "morning check passed") {
		t.Errorf("log: %s", got)
	}
}
