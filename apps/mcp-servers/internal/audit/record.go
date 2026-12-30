// Package audit keeps the append-only log of coding agent actions.
package audit

import (
	"errors"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/redact"
)

// Record is one entry of the log; it has no field for prompts, responses or file contents.
type Record struct {
	ID         string    `json:"id"`
	CallID     string    `json:"call_id"`
	At         time.Time `json:"at"`
	Starter    string    `json:"starter"`
	SessionID  string    `json:"session_id"`
	Repository string    `json:"repository"`
	Tool       string    `json:"tool"`
	Target     string    `json:"target"`
	Outcome    string    `json:"outcome"`
	Commit     string    `json:"commit"`
	Tokens     int64     `json:"tokens"`
}

// Started marks the record written before an action; the others give its result.
const Started = "started"

var (
	outcomes = []string{Started, "succeeded", "failed", "denied"}
	// Tools that change nothing; every other tool needs a record before it runs.
	reads      = []string{"read", "glob", "grep", "list"}
	identifier = regexp.MustCompile(`^[A-Za-z0-9_.:-]{1,128}$`)
	toolName   = regexp.MustCompile(`^[A-Za-z0-9_.-]{1,100}$`)
	commitHash = regexp.MustCompile(`^(?:[0-9a-f]{7,64})?$`)
	pathTools  = []string{"read", "edit", "write", "apply_patch", "patch", "glob", "grep", "list", "webfetch", "task"}
)

const (
	maxTarget     = 1000
	maxRepository = 300
	// Marks a target that could not hold every subcommand and argument.
	truncated = " ; [TRUNCATED]"
	// Shell text past this length is not parsed.
	maxCommand = 32 << 10
)

// IsRead reports whether the tool only reads.
func IsRead(tool string) bool { return slices.Contains(reads, tool) }

// Clean validates the record and masks every free-text field; it must run before anything is written.
func Clean(r *Record) error {
	switch {
	case !identifier.MatchString(r.ID), !identifier.MatchString(r.CallID), !identifier.MatchString(r.SessionID):
		return errors.New("invalid identifier")
	case r.Starter == "" || len(r.Starter) > 256:
		return errors.New("invalid starter")
	case !toolName.MatchString(r.Tool):
		return errors.New("invalid tool")
	case !slices.Contains(outcomes, r.Outcome):
		return errors.New("invalid outcome")
	case !commitHash.MatchString(r.Commit):
		return errors.New("invalid commit")
	case r.Tokens < 0:
		return errors.New("invalid token count")
	case r.At.IsZero():
		return errors.New("no time")
	}
	r.At = r.At.UTC().Truncate(time.Microsecond)
	r.Repository = clip(mask(firstLine(r.Repository)), maxRepository)
	// Anything that is not a known path tool is treated as shell text, the stricter rule.
	if slices.Contains(pathTools, r.Tool) {
		r.Target = clip(mask(firstLine(r.Target)), maxTarget)
	} else {
		r.Target = commandTarget(r.Target)
	}
	return nil
}

// commandTarget cleans shell text; what does not fit is reduced to command names rather than cut off.
func commandTarget(command string) string {
	var target string
	if len(command) > maxCommand {
		target = strings.Join(safeLines(command), " ")
	} else {
		target = SanitizeCommand(command)
	}
	if len(target) <= maxTarget {
		return target
	}
	// Each distinct command is listed once, so padding cannot push a later one out.
	entries := strings.Split(strings.Join(safeLines(target), " "), " ; ")
	tail := distinct(entries)
	if len(tail) > maxTarget-len(truncated) {
		// Only the names are left: the known ones are few enough to always fit.
		for i, entry := range entries {
			entries[i], _, _ = strings.Cut(entry, " ")
		}
		tail = distinct(entries) + truncated
	}
	head := strings.TrimRight(clip(target, max(0, min(maxTarget/2, maxTarget-len(tail)-3))), " ;")
	return head + " ; " + tail
}

// distinct joins the entries, each one only once.
func distinct(entries []string) string {
	var out []string
	for _, entry := range entries {
		if !slices.Contains(out, entry) {
			out = append(out, entry)
		}
	}
	return strings.Join(out, " ; ")
}

// mask never returns the raw value when masking fails.
func mask(s string) (masked string) {
	defer func() {
		if recover() != nil {
			masked = removed
		}
	}()
	return strings.ReplaceAll(strings.ToValidUTF8(redact.Text(s), "?"), "\x00", "?")
}

func firstLine(s string) string {
	if i := strings.IndexAny(s, "\r\n"); i >= 0 {
		return s[:i] + " " + removed
	}
	return s
}

func clip(s string, limit int) string {
	if len(s) <= limit {
		return s
	}
	for limit > 0 && !utf8.RuneStart(s[limit]) {
		limit--
	}
	return s[:limit]
}
