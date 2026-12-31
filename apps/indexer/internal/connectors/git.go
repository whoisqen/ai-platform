package connectors

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode/utf8"
)

// Git reads one branch of a repository through a local mirror, using the git command.
type Git struct {
	URL, Branch, Dir string
	MaxBytes         int64
	// Match selects other files than the documents the index supports.
	Match func(string) bool

	// One clone or fetch at a time: polling and reconciliation share the mirror.
	syncing sync.Mutex

	mu     sync.Mutex
	commit string
	times  map[string]int64
}

// run executes git; stderr is dropped because it can repeat the URL with credentials.
func (g *Git) run(ctx context.Context, args ...string) ([]byte, error) {
	command := exec.CommandContext(ctx, "git", append([]string{"--literal-pathspecs", "-c", "core.quotePath=false"}, args...)...)
	command.Env = append(os.Environ(), "GIT_TERMINAL_PROMPT=0")
	// Transport helpers inherit the pipes, so the whole process group must end with the context.
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	command.Cancel = func() error { return syscall.Kill(-command.Process.Pid, syscall.SIGTERM) }
	command.WaitDelay = 2 * time.Second
	out, err := command.Output()
	if ctx.Err() != nil && command.Process != nil {
		// SIGTERM lets git remove its lock files; whatever ignored it is killed now.
		_ = syscall.Kill(-command.Process.Pid, syscall.SIGKILL)
	}
	if err != nil {
		name := args[0]
		if name == "-C" && len(args) > 2 {
			name = args[2]
		}
		return nil, fmt.Errorf("git %s: %w", name, err)
	}
	return out, nil
}

// complete marks a finished clone; a killed one leaves a directory without it.
const complete = "indexer-complete"

func (g *Git) cloned() bool {
	_, err := os.Stat(filepath.Join(g.Dir, complete))
	return err == nil
}

func (g *Git) head(ctx context.Context) (string, error) {
	out, err := g.run(ctx, "-C", g.Dir, "rev-parse", "--verify", "refs/heads/"+g.Branch+"^{commit}")
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(string(out)), nil
}

// commitTimes maps every path to the date of the last commit that touched it.
func (g *Git) commitTimes(ctx context.Context, commit string) (map[string]int64, error) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.commit == commit {
		return g.times, nil
	}
	out, err := g.run(ctx, "-C", g.Dir, "log", "-z", "--name-only", "--no-renames", "--diff-merges=first-parent", "--format=%x01%ct", commit)
	if err != nil {
		return nil, err
	}
	times := map[string]int64{}
	var current int64
	for _, field := range strings.Split(string(out), "\x00") {
		field = strings.TrimPrefix(field, "\n")
		if stamp, ok := strings.CutPrefix(field, "\x01"); ok {
			// The first name can share the field with the date.
			stamp, field, _ = strings.Cut(stamp, "\n")
			if current, err = strconv.ParseInt(stamp, 10, 64); err != nil {
				return nil, fmt.Errorf("git log: bad date: %w", err)
			}
		}
		if field != "" {
			times[field] = max(times[field], current)
		}
	}
	g.commit, g.times = commit, times
	return times, nil
}

type entry struct{ mode, sha, path string }

func (g *Git) tree(ctx context.Context, args ...string) ([]entry, error) {
	out, err := g.run(ctx, append([]string{"-C", g.Dir, "ls-tree", "-r", "-z", "--full-tree"}, args...)...)
	if err != nil {
		return nil, err
	}
	var entries []entry
	for _, record := range bytes.Split(out, []byte{0}) {
		info, name, ok := strings.Cut(string(record), "\t")
		fields := strings.Fields(info)
		// Only regular files: symlinks and submodules are skipped.
		if ok && len(fields) == 3 && strings.HasPrefix(fields[0], "100") {
			entries = append(entries, entry{mode: fields[0], sha: fields[2], path: name})
		}
	}
	return entries, nil
}

func gitMeta(e entry, stamp int64) Meta {
	return Meta{Path: e.path, Version: fmt.Sprintf("%s-%d", e.sha, stamp), ModifiedAt: time.Unix(stamp, 0).UTC()}
}

// update clones or fetches the mirror.
func (g *Git) update(ctx context.Context) error {
	g.syncing.Lock()
	defer g.syncing.Unlock()
	if !g.cloned() {
		if err := os.RemoveAll(g.Dir); err != nil {
			return fmt.Errorf("clear unfinished mirror: %w", err)
		}
		if _, err := g.run(ctx, "clone", "--quiet", "--mirror", "--", g.URL, g.Dir); err != nil {
			return err
		}
		if err := os.WriteFile(filepath.Join(g.Dir, complete), nil, 0o600); err != nil {
			return fmt.Errorf("mark mirror: %w", err)
		}
	} else {
		if _, err := g.run(ctx, "-C", g.Dir, "remote", "set-url", "origin", g.URL); err != nil {
			return err
		}
		if _, err := g.run(ctx, "-C", g.Dir, "fetch", "--quiet", "--prune", "origin"); err != nil {
			return err
		}
	}
	return nil
}

// List fetches the branch and lists its files.
func (g *Git) List(ctx context.Context) (Listing, error) {
	if err := g.update(ctx); err != nil {
		return Listing{}, err
	}
	commit, err := g.head(ctx)
	if err != nil {
		return Listing{}, err
	}
	times, err := g.commitTimes(ctx, commit)
	if err != nil {
		return Listing{}, err
	}
	entries, err := g.tree(ctx, commit)
	if err != nil {
		return Listing{}, err
	}
	var out Listing
	for _, e := range entries {
		switch {
		case !utf8.ValidString(e.path):
			out.Skipped = append(out.Skipped, e.path)
		case visible(e.path, g.Match):
			out.Documents = append(out.Documents, gitMeta(e, times[e.path]))
		}
	}
	return out, nil
}

// Read returns one file from the mirror as last fetched.
func (g *Git) Read(ctx context.Context, name string) (Document, error) {
	if !g.cloned() {
		return Document{}, fmt.Errorf("repository is not fetched yet")
	}
	commit, err := g.head(ctx)
	if err != nil {
		return Document{}, err
	}
	if !visible(name, g.Match) {
		return Document{}, ErrNotFound
	}
	entries, err := g.tree(ctx, commit, "--", name)
	if err != nil {
		return Document{}, err
	}
	if len(entries) != 1 || entries[0].path != name {
		return Document{}, ErrNotFound
	}
	times, err := g.commitTimes(ctx, commit)
	if err != nil {
		return Document{}, err
	}
	meta := gitMeta(entries[0], times[name])
	out, err := g.run(ctx, "-C", g.Dir, "cat-file", "-s", entries[0].sha)
	if err != nil {
		return Document{}, err
	}
	size, err := strconv.ParseInt(strings.TrimSpace(string(out)), 10, 64)
	if err != nil {
		return Document{}, fmt.Errorf("git cat-file: bad size: %w", err)
	}
	if size > limit(g.MaxBytes) {
		return Document{Meta: meta}, ErrRejected
	}
	content, err := g.run(ctx, "-C", g.Dir, "cat-file", "blob", entries[0].sha)
	if err != nil {
		return Document{}, err
	}
	return checked(meta, content)
}
