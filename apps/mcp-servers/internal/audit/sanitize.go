package audit

import (
	"path"
	"regexp"
	"slices"
	"strings"
)

// removed stands for anything that could carry file contents or prompt text.
const removed = "[REMOVED]"

// maxWord bounds one shell word; longer ones are taken for data.
const maxWord = 200

type token struct {
	text     string
	operator bool
}

var (
	interpreters = regexp.MustCompile(`^(?:sh|bash|zsh|dash|ksh|fish|python[\d.]*|node|bun|deno|ruby|perl|php)$`)
	inlineFlag   = regexp.MustCompile(`^(?:-[a-zA-Z]*[ceEpr]|--eval|--command|--print|eval)$`)
	commitFlag   = regexp.MustCompile(`^-[a-zA-Z]*m$`)
	assignment   = regexp.MustCompile(`^[A-Za-z_]\w*=`)
	wrappers     = []string{"sudo", "env", "nohup", "time", "xargs", "exec", "command", "timeout", "nice", "if", "then", "else", "elif", "do", "while", "until", "{", "!"}
	dataFlags    = []string{"-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "-F", "--form", "--form-string", "-m", "--message", "--body", "--title", "--prompt"}
)

// SanitizeCommand keeps the shape of a shell command and drops inline bodies; it errs towards removing.
func SanitizeCommand(command string) string {
	var out, segment []string
	flush := func() {
		out = append(out, simpleCommand(segment)...)
		segment = nil
	}
	for _, t := range tokenize(command) {
		if !t.operator {
			segment = append(segment, t.text)
			continue
		}
		flush()
		out = append(out, t.text)
	}
	flush()
	return strings.TrimSuffix(strings.TrimSpace(strings.Join(out, " ")), " ;")
}

// simpleCommand cleans the words between two operators.
func simpleCommand(words []string) []string {
	var out []string
	name := ""
	interpreter, redirected := false, false
	for i, word := range words {
		plain := strings.Trim(word, `"'`)
		if name == "" && !assignment.MatchString(word) && !slices.Contains(wrappers, path.Base(plain)) && !strings.HasPrefix(word, "-") && !isNumber(word) {
			name = path.Base(plain)
			interpreter = interpreters.MatchString(name)
			out = append(out, cleanWord(word))
			switch name {
			case "echo", "printf", "eval", "opencode", "claude":
				if i+1 < len(words) {
					out = append(out, removed)
				}
				return out
			}
			continue
		}
		if interpreters.MatchString(path.Base(plain)) {
			interpreter = true
		}
		out = append(out, cleanWord(word))
		if flag, _, found := strings.Cut(word, "="); found && slices.Contains(dataFlags, flag) {
			out[len(out)-1] = flag + "=" + removed
		}
		rest := i+1 < len(words)
		if interpreter && inlineFlag.MatchString(word) && rest {
			return append(out, removed)
		}
		if (slices.Contains(dataFlags, word) || name == "git" && commitFlag.MatchString(word)) && rest {
			return append(out, removed)
		}
		if name == "sed" || name == "awk" || name == "gawk" || name == "jq" {
			// The first non-flag word is the program, which may hold text to be written.
			if !redirected && !strings.HasPrefix(word, "-") {
				out[len(out)-1], redirected = removed, true
			} else if strings.ContainsAny(word, `"'`) {
				out[len(out)-1] = removed
			}
		}
	}
	return out
}

func isNumber(word string) bool {
	return word != "" && strings.Trim(word, "0123456789.smhd") == ""
}

func cleanWord(word string) string {
	if len(word) > maxWord || (strings.ContainsAny(word, `"'`) && strings.ContainsAny(word, " \t\r\n")) {
		return removed
	}
	return word
}

// tokenize splits a command into words and operators, skipping comments, here strings and heredoc bodies.
func tokenize(s string) []token {
	var (
		tokens   []token
		word     strings.Builder
		heredocs []string
		quote    byte
		dropNext bool
		delim    bool
		ansi     bool
	)
	emit := func() {
		if word.Len() == 0 {
			return
		}
		text := word.String()
		word.Reset()
		switch {
		case delim:
			heredocs = append(heredocs, strings.NewReplacer(`"`, "", `'`, "", `\`, "").Replace(text))
			text, delim = removed, false
		case dropNext:
			text, dropNext = removed, false
		}
		tokens = append(tokens, token{text: text})
	}
	operator := func(text string) {
		emit()
		tokens = append(tokens, token{text: text, operator: true})
	}
	// fail keeps what was read and drops the rest, where quoting cannot be followed.
	fail := func() []token { return append(tokens, token{text: removed}) }
	for i := 0; i < len(s); i++ {
		c := s[i]
		if quote != 0 {
			// A heredoc inside a quoted substitution has its own quoting.
			if quote == '"' && strings.HasPrefix(s[i:], "<<") {
				return fail()
			}
			word.WriteByte(c)
			if c == '\\' && (quote == '"' || ansi) && i+1 < len(s) {
				i++
				word.WriteByte(s[i])
			} else if c == quote {
				quote = 0
			}
			continue
		}
		switch c {
		case '\'', '"':
			quote, ansi = c, c == '\'' && i > 0 && s[i-1] == '$'
			word.WriteByte(c)
		case '\\':
			if i+1 < len(s) {
				i++
				if s[i] != '\n' {
					word.WriteByte(c)
					word.WriteByte(s[i])
				}
			}
		case ' ', '\t', '\r':
			emit()
		case '#':
			if word.Len() > 0 {
				word.WriteByte(c)
				continue
			}
			for i+1 < len(s) && s[i+1] != '\n' {
				i++
			}
		case '\n':
			operator(";")
			for _, end := range heredocs {
				i = skipBody(s, i, end)
			}
			heredocs = nil
		case '<':
			switch {
			case strings.HasPrefix(s[i:], "<<<"):
				operator("<<<")
				dropNext, i = true, i+2
			case strings.HasPrefix(s[i:], "<<"):
				operator("<<")
				delim, i = true, i+1
				if i+1 < len(s) && s[i+1] == '-' {
					i++
				}
			default:
				operator("<")
			}
		case ';', '&', '|', '(', ')', '>', '`':
			// Redirections stay inside the simple command, so that echo does not swallow them.
			if i+1 < len(s) && s[i+1] == c && strings.IndexByte("&|>", c) >= 0 {
				operator(s[i : i+2])
				i++
			} else {
				operator(string(c))
			}
		default:
			word.WriteByte(c)
		}
	}
	if quote != 0 {
		return fail()
	}
	emit()
	return tokens
}

// skipBody returns the index of the newline that ends the heredoc, or the end of the text.
func skipBody(s string, i int, end string) int {
	for i < len(s)-1 {
		next := strings.IndexByte(s[i+1:], '\n')
		if next < 0 {
			return len(s) - 1
		}
		line := s[i+1 : i+1+next]
		i += 1 + next
		if strings.TrimLeft(line, "\t") == end {
			return i
		}
	}
	return len(s) - 1
}
