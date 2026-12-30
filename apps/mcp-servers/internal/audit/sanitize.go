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
	wrappers     = []string{"sudo", "env", "nohup", "time", "xargs", "exec", "command", "builtin", "timeout", "nice", "if", "then", "else", "elif", "do", "while", "until", "{", "!"}
	dataFlags    = []string{"-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "-F", "--form", "--form-string", "-m", "--message", "--body", "--title", "--prompt"}
)

// Database clients and the flags that take a statement.
var clientFlags = map[string][]string{
	"psql": {"-c", "--command"}, "mysql": {"-e", "--execute"}, "mariadb": {"-e", "--execute"},
	"mongosh": {"--eval"}, "mongo": {"--eval"},
}

// A delimiter that cannot be read as the right side of a shift.
var delimiter = regexp.MustCompile(`^<<(-?)[ \t]*(?:'([A-Za-z_][\w-]*)'|"([A-Za-z_][\w-]*)"|\\?([A-Za-z_][\w-]*))`)

// Names kept from text that cannot be parsed; anything else might be a line of a body.
var (
	knownCommands = strings.Fields("rm mv cp mkdir rmdir chmod chown ln dd truncate shred mkfs mount umount kill pkill killall reboot shutdown " +
		"systemctl service kubectl helm docker podman git gh tofu terraform aws nebius gcloud az talosctl argocd cilium kyverno vault bao " +
		"psql mysql redis-cli curl wget ssh scp rsync tar make go npm pnpm yarn pip uv cargo python python3 node bash sh zsh " +
		"cat tee sed awk grep find ls cd echo printf apt apt-get crontab iptables useradd userdel passwd let declare")
	knownSubcommands = strings.Fields("delete apply create destroy push reset clean rm remove uninstall install upgrade rollback drain cordon " +
		"scale patch replace exec run stop restart kill prune checkout rebase merge commit get describe logs")
	arithmeticCommands = []string{"", "let", "declare", "typeset", "local", "export", "readonly", "expr", "for", "[", "[["}
)

// safeLines reduces text to command and subcommand names; every argument is removed.
func safeLines(s string) []string {
	var out []string
	for _, line := range strings.FieldsFunc(s, func(r rune) bool { return strings.ContainsRune(";&|()<>`\n", r) }) {
		words := strings.Fields(line)
		for len(words) > 1 && (assignment.MatchString(words[0]) || slices.Contains(wrappers, words[0]) || strings.HasPrefix(words[0], "-")) {
			words = words[1:]
		}
		if len(words) == 0 {
			continue
		}
		var kept []string
		if name := path.Base(strings.Trim(words[0], `"'$`)); slices.Contains(knownCommands, name) {
			kept = append(kept, name)
			words = words[1:]
			if len(words) > 0 && slices.Contains(knownSubcommands, words[0]) {
				kept = append(kept, words[0])
				words = words[1:]
			}
		}
		if len(words) > 0 && !(len(words) == 1 && words[0] == removed && len(kept) == 0) || len(words) == 1 {
			kept = append(kept, removed)
		}
		if len(out) > 0 {
			if len(kept) == 1 && kept[0] == removed && out[len(out)-1] == removed {
				continue
			}
			out = append(out, ";")
		}
		out = append(out, kept...)
	}
	return out
}

// heredocCommand returns the name of the command that the redirection at the end of tokens belongs to.
func heredocCommand(tokens []token) string {
	start := len(tokens)
	for start > 0 && (!tokens[start-1].operator || strings.ContainsAny(tokens[start-1].text, "<>")) {
		start--
	}
	for _, t := range tokens[start:] {
		if !t.operator && !assignment.MatchString(t.text) && !slices.Contains(wrappers, t.text) && !strings.HasPrefix(t.text, "-") {
			// Quoting does not change which command runs.
			return strings.NewReplacer(`\`, "", `'`, "", `"`, "").Replace(t.text)
		}
	}
	return ""
}

// openBrackets reports whether the text ends inside arithmetic, a subscript or a parameter expansion.
func openBrackets(text string) bool {
	// Each closer takes the latest opener, so an extra one cannot cancel a later "((" or "[".
	var parens []bool
	double, square := 0, 0
	for i := 0; i < len(text); i++ {
		switch text[i] {
		case '(':
			arithmetic := i+1 < len(text) && text[i+1] == '('
			parens = append(parens, arithmetic)
			if arithmetic {
				double++
			}
		case ')':
			if n := len(parens); n > 0 {
				if parens[n-1] {
					double--
				}
				parens = parens[:n-1]
			}
		case '[':
			square++
		case ']':
			square = max(0, square-1)
		}
	}
	return double > 0 || square > 0 || strings.LastIndex(text, "${") > strings.LastIndex(text, "}")
}

// substitution reports whether the text is inside a command substitution rather than plain or arithmetic.
func substitution(word string) bool {
	return strings.Count(word, "$(") > strings.Count(word, "$((") || strings.Contains(word, "`")
}

// SanitizeCommand keeps the shape of a shell command, drops inline bodies and masks each command on its own.
func SanitizeCommand(command string) string {
	var out, segment []string
	before, named := "", false
	flush := func() {
		if len(segment) == 0 {
			return
		}
		var words []string
		switch redirected := before == ">" || before == ">>"; {
		case redirected && named:
			// Words after the target are more arguments of the same command.
			words = []string{cleanWord(segment[0])}
			if len(segment) > 1 {
				words = append(words, removed)
			}
		case redirected:
			words = append([]string{cleanWord(segment[0])}, simpleCommand(segment[1:])...)
			named = len(segment) > 1
		default:
			words, named = simpleCommand(segment), true
		}
		out = append(out, maskCommand(before, words))
		segment = nil
	}
	tokens, unparsed := tokenize(command)
	for _, t := range tokens {
		if !t.operator {
			segment = append(segment, t.text)
			continue
		}
		flush()
		if !strings.ContainsAny(t.text, "<>") {
			named = false
		}
		out = append(out, t.text)
		before = t.text
	}
	flush()
	if safe := safeLines(unparsed); len(safe) > 0 {
		if len(out) > 0 && out[len(out)-1] != ";" {
			out = append(out, ";")
		}
		out = append(out, safe...)
	}
	return strings.Trim(strings.Join(out, " "), " ;")
}

// maskCommand masks one command, so that a mask never reaches into the next one.
func maskCommand(before string, words []string) string {
	// The "&" tells the URL rules that a query parameter starts here.
	prefix := ""
	if before == "&" {
		prefix = "&"
	}
	var out []string
	masked := func(text string) {
		out = append(out, strings.TrimPrefix(mask(prefix+text), prefix))
		prefix = ""
	}
	// Leading assignments are masked alone: a value must not take the command name with it.
	for len(words) > 0 && assignment.MatchString(words[0]) {
		masked(words[0])
		words = words[1:]
	}
	if len(words) > 0 {
		masked(strings.Join(words, " "))
	}
	return strings.Join(out, " ")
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
		if at := statementFlag(word, statements); at > 0 {
			if at < len(word) {
				out[len(out)-1] = word[:at] + removed
				continue
			}
			if rest {
				return append(out, removed)
			}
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

// statementFlag returns where the statement flag ends in the word, or 0.
func statementFlag(word string, flags []string) int {
	if slices.Contains(flags, word) {
		return len(word)
	}
	if len(flags) == 0 || len(word) < 3 || word[0] != '-' || word[1] == '-' {
		return 0
	}
	// What follows a letter that takes a value is not another flag; -U takes one only in psql.
	psql, valued := slices.Contains(flags, "-c"), "puhdPD"
	if psql {
		valued = "puhdUPD"
	}
	for i := 1; i < len(word) && (word[i]|0x20 >= 'a' && word[i]|0x20 <= 'z'); i++ {
		if slices.Contains(flags, "-"+word[i:i+1]) {
			return i + 1
		}
		if strings.ContainsRune(valued, rune(word[i])) {
			// A mysql password bundled after other flags is not seen by the redact rules.
			if !psql && word[i] == 'p' && i > 1 && i+1 < len(word) {
				return i + 1
			}
			break
		}
	}
	return 0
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

type heredoc struct {
	end  string
	tabs bool
}

// tokenize splits a command into words and operators; unparsed is the text it cannot read for sure.
func tokenize(s string) (tokens []token, unparsed string) {
	var (
		word     strings.Builder
		heredocs []heredoc
		quote    byte
		start    int
		dropNext bool
		ansi     bool
	)
	emit := func() {
		if word.Len() == 0 {
			return
		}
		text := word.String()
		word.Reset()
		if dropNext {
			text, dropNext = removed, false
		}
		tokens = append(tokens, token{text: text})
	}
	operator := func(text string) {
		emit()
		tokens = append(tokens, token{text: text, operator: true})
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if quote != 0 {
			// A heredoc inside a quoted substitution has its own quoting, which is not followed.
			if quote == '"' && strings.HasPrefix(s[i:], "<<") && substitution(word.String()) {
				return tokens, s[start:]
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
			quote, ansi, start = c, c == '\'' && i > 0 && s[i-1] == '$', i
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
			for _, h := range heredocs {
				end, found := skipBody(s, i, h)
				if !found {
					return tokens, s[i+1:]
				}
				i = end
			}
			heredocs = nil
		case '<':
			switch {
			case strings.HasPrefix(s[i:], "<<<"):
				emit()
				dropNext, i = true, i+2
			case strings.HasPrefix(s[i:], "<<"):
				emit()
				match := delimiter.FindStringSubmatch(s[i:])
				if match == nil || openBrackets(s[:i]) || slices.Contains(arithmeticCommands, heredocCommand(tokens)) ||
					i+len(match[0]) < len(s) && !strings.ContainsRune(" \t\r\n;&|<>)", rune(s[i+len(match[0])])) {
					return tokens, s[i:]
				}
				heredocs = append(heredocs, heredoc{end: match[2] + match[3] + match[4], tabs: match[1] == "-"})
				tokens = append(tokens, token{text: removed})
				i += len(match[0]) - 1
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
		return tokens, s[start:]
	}
	emit()
	return tokens, ""
}

// skipBody returns the index of the newline that ends the heredoc, and whether its delimiter was found.
func skipBody(s string, i int, h heredoc) (int, bool) {
	for i < len(s)-1 {
		line, _, more := strings.Cut(s[i+1:], "\n")
		i += len(line)
		if more {
			i++
		}
		if h.tabs {
			line = strings.TrimLeft(line, "\t")
		}
		if line == h.end {
			return i, true
		}
		if !more {
			break
		}
	}
	return len(s) - 1, false
}
