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
	gluedCode    = regexp.MustCompile(`^-[ceEr].*["'=(;/ ]`)
	gluedBody    = regexp.MustCompile(`^-[dF].`)
	gluedMessage = regexp.MustCompile(`^-m.`)
	printers     = []string{"echo", "printf", "eval", "opencode", "claude"}
	commitFlag   = regexp.MustCompile(`^-[a-zA-Z]*m$`)
	assignment   = regexp.MustCompile(`^[A-Za-z_]\w*=`)
	wrappers     = []string{"sudo", "env", "nohup", "time", "xargs", "exec", "command", "timeout", "nice", "if", "then", "else", "elif", "do", "while", "until", "{", "!"}
	dataFlags    = []string{"-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "-F", "--form", "--form-string", "-m", "--message", "--body", "--title", "--prompt"}
)

// Database clients and the flags that take a statement.
var clientFlags = map[string][]string{
	"psql": {"-c", "--command"}, "mysql": {"-e", "--execute"}, "mariadb": {"-e", "--execute"},
	"mongosh": {"--eval"}, "mongo": {"--eval"},
}

var (
	adjacentWords = regexp.MustCompile(`\w\s+\w`)
	delimiter     = regexp.MustCompile(`^<<-?[ \t]*["'\\]?([A-Za-z_][\w-]*)`)
)

// arithmetic returns the length of a leading "((...))" expression, or 0; "<<" there is a shift.
func arithmetic(s string) int {
	depth := 0
	for i := 0; i < len(s); i++ {
		switch s[i] {
		case '(':
			depth++
		case ')':
			depth--
			if depth == 0 {
				if s[i-1] != ')' || adjacentWords.MatchString(s[:i]) || strings.ContainsAny(s[:i], "\"'\n`") {
					return 0
				}
				return i + 1
			}
		}
	}
	return 0
}

// substitution reports whether the text is inside a command substitution rather than plain or arithmetic.
func substitution(word string) bool {
	return strings.Count(word, "$(") > strings.Count(word, "$((") || strings.Contains(word, "`")
}

// SanitizeCommand keeps the shape of a shell command and drops inline bodies; it errs towards removing.
func SanitizeCommand(command string) string {
	var out, segment []string
	redirected := false
	flush := func() {
		if redirected && len(segment) > 1 {
			segment = []string{segment[0], removed}
		}
		if redirected {
			for _, word := range segment {
				out = append(out, cleanWord(word))
			}
		} else {
			out = append(out, simpleCommand(segment)...)
		}
		segment = nil
	}
	for _, t := range tokenize(command) {
		if !t.operator {
			segment = append(segment, t.text)
			continue
		}
		flush()
		out = append(out, t.text)
		redirected = t.text == ">" || t.text == ">>"
	}
	flush()
	return strings.TrimSuffix(strings.TrimSpace(strings.Join(out, " ")), " ;")
}

// simpleCommand cleans the words between two operators.
func simpleCommand(words []string) []string {
	var out []string
	name := ""
	var statements []string
	interpreter, programSeen := false, false
	for i, word := range words {
		plain := strings.Trim(word, `"'`)
		base := path.Base(plain)
		rest := i+1 < len(words)
		out = append(out, cleanWord(word))
		// These print their arguments, whatever stands before them.
		if slices.Contains(printers, base) {
			if rest {
				out = append(out, removed)
			}
			return out
		}
		if flags, found := clientFlags[base]; found {
			statements = flags
		}
		if name == "" && !assignment.MatchString(word) && !slices.Contains(wrappers, base) && !strings.HasPrefix(word, "-") && !isNumber(word) {
			name = base
			interpreter = interpreters.MatchString(base)
			continue
		}
		interpreter = interpreter || interpreters.MatchString(base)
		if flag, _, found := strings.Cut(word, "="); found && slices.Contains(dataFlags, flag) {
			out[len(out)-1] = flag + "=" + removed
			continue
		}
		if flag, _, found := strings.Cut(word, "="); found && slices.Contains(statements, flag) {
			out[len(out)-1] = flag + "=" + removed
			continue
		}
		if rest && slices.Contains(statements, word) {
			return append(out, removed)
		}
		if len(word) > 2 && word[0] == '-' && word[1] != '-' && slices.Contains(statements, word[:2]) {
			out[len(out)-1] = word[:2] + removed
			continue
		}
		takesText := interpreter || name == "curl" || name == "git"
		if takesText && len(word) > 2 && attachedFlag(interpreter, name).MatchString(word) {
			out[len(out)-1] = word[:2] + removed
			continue
		}
		if rest && (interpreter && inlineFlag.MatchString(word) || slices.Contains(dataFlags, word) || name == "git" && commitFlag.MatchString(word)) {
			return append(out, removed)
		}
		if name == "sed" || name == "awk" || name == "gawk" || name == "jq" {
			// The first non-flag word is the program, which may hold text to be written.
			if !programSeen && !strings.HasPrefix(word, "-") {
				out[len(out)-1], programSeen = removed, true
			} else if strings.ContainsAny(word, `"'`) {
				out[len(out)-1] = removed
			}
		}
	}
	return out
}

// attachedFlag matches a short flag with its text glued to it.
func attachedFlag(interpreter bool, name string) *regexp.Regexp {
	switch {
	case interpreter:
		return gluedCode
	case name == "curl":
		return gluedBody
	}
	return gluedMessage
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
		// Heredocs opened by a substitution inside a quoted word.
		quoted []string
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
			// A heredoc inside a quoted substitution has its own quoting, so its body is skipped.
			if quote == '"' && substitution(word.String()) {
				if match := delimiter.FindStringSubmatch(s[i:]); match != nil {
					quoted = append(quoted, match[1])
					word.WriteString(match[0])
					i += len(match[0]) - 1
					continue
				}
				if c == '\n' && len(quoted) > 0 {
					word.WriteByte(c)
					for _, end := range quoted {
						i = skipBody(s, i, end)
					}
					quoted = nil
					continue
				}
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
			letting := false
			for j := len(tokens) - 1; j >= 0 && !tokens[j].operator; j-- {
				letting = letting || tokens[j].text == "let"
			}
			switch {
			case strings.HasPrefix(s[i:], "<<<"):
				operator("<<<")
				dropNext, i = true, i+2
			case strings.HasPrefix(s[i:], "<<") && letting:
				word.WriteString("<<")
				i++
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
			if n := arithmetic(s[i:]); c == '(' && n > 0 {
				word.WriteString(s[i : i+n])
				i += n - 1
				continue
			}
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
