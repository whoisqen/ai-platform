package connectors

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"sync"
	"testing"
	"time"
)

func write(t *testing.T, root, path, text string) {
	t.Helper()
	full := filepath.Join(root, path)
	if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(full, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}

func paths(metas []Meta) []string {
	out := []string{}
	for _, m := range metas {
		out = append(out, m.Path)
	}
	slices.Sort(out)
	return out
}

func list(t *testing.T, c Connector) []Meta {
	t.Helper()
	listing, err := c.List(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	return listing.Documents
}

func TestFiles(t *testing.T) {
	ctx := context.Background()
	root, outside := t.TempDir(), t.TempDir()
	write(t, outside, "secret.md", "secret")
	write(t, root, "support/a.md", "alpha")
	write(t, root, "sales/b.TXT", "beta")
	write(t, root, "sales/c.pdf", "pdf")
	write(t, root, ".hidden/d.md", "hidden")
	write(t, root, "big.md", "0123456789012345678901234567890")
	write(t, root, "binary.md", "a\x00b")
	if err := os.Symlink(filepath.Join(outside, "secret.md"), filepath.Join(root, "support/link.md")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("sales", filepath.Join(root, "alias")); err != nil {
		t.Fatal(err)
	}
	files := &Files{Root: root, MaxBytes: 20}
	if got := paths(list(t, files)); !slices.Equal(got, []string{"big.md", "binary.md", "sales/b.TXT", "support/a.md"}) {
		t.Fatalf("listed %v", got)
	}
	doc, err := files.Read(ctx, "support/a.md")
	if err != nil || string(doc.Content) != "alpha" || doc.Version == "" || doc.ModifiedAt.IsZero() {
		t.Fatalf("%+v %v", doc, err)
	}
	for _, path := range []string{"support/link.md", "alias/b.TXT", "gone.md", "../secret.md", "sales/c.pdf", "support/a.md/x.md"} {
		if _, err := files.Read(ctx, path); !errors.Is(err, ErrNotFound) {
			t.Fatalf("%s: %v", path, err)
		}
	}
	for _, path := range []string{"big.md", "binary.md"} {
		doc, err := files.Read(ctx, path)
		if !errors.Is(err, ErrRejected) || doc.Version == "" || doc.Content != nil {
			t.Fatalf("%s: %+v %v", path, doc, err)
		}
	}
	before := doc.Version
	write(t, root, "support/a.md", "alpha changed")
	if after, err := files.Read(ctx, "support/a.md"); err != nil || after.Version == before {
		t.Fatalf("version did not change: %v", err)
	}
}

func TestFilesMissingRootIsNotEmpty(t *testing.T) {
	files := &Files{Root: filepath.Join(t.TempDir(), "unmounted")}
	if _, err := files.List(context.Background()); err == nil {
		t.Fatal("missing root listed as empty")
	}
	if _, err := files.Read(context.Background(), "a.md"); err == nil || errors.Is(err, ErrNotFound) {
		t.Fatalf("missing root read as deleted: %v", err)
	}
}

func TestGitRecoversFromAnInterruptedClone(t *testing.T) {
	origin := t.TempDir()
	git(t, origin, "2026-01-01T00:00:00Z", "init", "-q", "-b", "main")
	write(t, origin, "a.md", "a")
	git(t, origin, "2026-01-01T00:00:00Z", "add", "-A")
	git(t, origin, "2026-01-01T00:00:00Z", "commit", "-qm", "one")
	repo := &Git{URL: origin, Branch: "main", Dir: filepath.Join(t.TempDir(), "mirror")}
	write(t, repo.Dir, "HEAD", "half written")
	if got := paths(list(t, repo)); !slices.Equal(got, []string{"a.md"}) {
		t.Fatalf("listed %v", got)
	}
}

// Polling and reconciliation list the same source at the same time.
func TestGitListsConcurrently(t *testing.T) {
	origin := t.TempDir()
	git(t, origin, "2026-01-01T00:00:00Z", "init", "-q", "-b", "main")
	write(t, origin, "a.md", "a")
	git(t, origin, "2026-01-01T00:00:00Z", "add", "-A")
	git(t, origin, "2026-01-01T00:00:00Z", "commit", "-qm", "one")
	repo := &Git{URL: origin, Branch: "main", Dir: filepath.Join(t.TempDir(), "mirror")}
	var lists sync.WaitGroup
	for range 8 {
		lists.Go(func() {
			if _, err := repo.List(context.Background()); err != nil {
				t.Error(err)
			}
		})
	}
	lists.Wait()
}

func git(t *testing.T, dir, date string, args ...string) {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", dir, "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"}, args...)...)
	cmd.Env = append(os.Environ(), "GIT_AUTHOR_DATE="+date, "GIT_COMMITTER_DATE="+date, "GIT_CONFIG_GLOBAL=/dev/null")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("git %v: %v %s", args, err, out)
	}
}

func TestGit(t *testing.T) {
	ctx := context.Background()
	origin := t.TempDir()
	const old, recent = "2024-01-02T03:04:05Z", "2026-05-06T07:08:09Z"
	git(t, origin, old, "init", "-q", "-b", "main")
	write(t, origin, "docs/old name.md", "old")
	write(t, origin, "docs/пароль.md", "v1")
	write(t, origin, "code.go", "package x")
	if err := os.Symlink("/etc/hostname", filepath.Join(origin, "link.md")); err != nil {
		t.Fatal(err)
	}
	git(t, origin, old, "add", "-A")
	git(t, origin, old, "commit", "-qm", "one")
	write(t, origin, "docs/пароль.md", "v2")
	git(t, origin, recent, "commit", "-qam", "two")

	repo := &Git{URL: origin, Branch: "main", Dir: filepath.Join(t.TempDir(), "mirror")}
	if _, err := repo.Read(ctx, "docs/old name.md"); err == nil || errors.Is(err, ErrNotFound) {
		t.Fatalf("read before the first fetch: %v", err)
	}
	metas := list(t, repo)
	if got := paths(metas); !slices.Equal(got, []string{"docs/old name.md", "docs/пароль.md"}) {
		t.Fatalf("listed %v", got)
	}
	for _, m := range metas {
		want := old
		if m.Path == "docs/пароль.md" {
			want = recent
		}
		if m.ModifiedAt.UTC().Format(time.RFC3339) != want {
			t.Fatalf("%s modified %s", m.Path, m.ModifiedAt)
		}
		doc, err := repo.Read(ctx, m.Path)
		if err != nil || doc.Version != m.Version || !doc.ModifiedAt.Equal(m.ModifiedAt) {
			t.Fatalf("read %s: %+v %v", m.Path, doc, err)
		}
	}
	if _, err := repo.Read(ctx, "link.md"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("symlink: %v", err)
	}

	git(t, origin, recent, "rm", "-q", "docs/old name.md")
	git(t, origin, recent, "commit", "-qm", "three")
	if got := paths(list(t, repo)); !slices.Equal(got, []string{"docs/пароль.md"}) {
		t.Fatalf("after delete %v", got)
	}
	if _, err := repo.Read(ctx, "docs/old name.md"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("deleted: %v", err)
	}
	if err := os.Rename(origin, origin+".moved"); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = os.Rename(origin+".moved", origin) }()
	if _, err := repo.List(ctx); err == nil {
		t.Fatal("unreachable repository listed")
	}
}
