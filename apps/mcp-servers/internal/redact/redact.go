// Package redact masks secrets in log text before an MCP tool returns it.
package redact

import (
	"regexp"
	"strings"
)

// Mask replaces every value that looks like a secret.
const Mask = "[REDACTED]"

const (
	keyword = `(?:password|passwd|pwd|passphrase|secret|token|api[_-]?key|access[_-]?key|secret[_-]?key|private[_-]?key|credentials?|session[_-]?id|signature)`
	// argSep also matches the comma between two elements of an argv array.
	argSep = `(?:\\*["']?\s*,\s*|\s+|=)`
	// pemEdge is the tail of a PEM BEGIN or END line.
	pemEdge = ` [A-Z ]*PRIVATE KEY(?: BLOCK)?-----`
)

type rule struct {
	pattern     *regexp.Regexp
	replacement string
}

func replace(pattern, replacement string) rule {
	return rule{regexp.MustCompile(pattern), replacement}
}

// values masks what follows prefix, keeping the quotes; prefix must not capture.
func values(prefix, bare string) []rule {
	p := `(` + prefix + `)`
	return []rule{
		// A quoted value inside a JSON string.
		replace(p+`\\"(?:[^\\"\r\n]|\\{2,}.|\\[^"\\\r\n])*\\"`, `${1}\"`+Mask+`\"`),
		replace(p+`"(?:\\.|[^"\\\r\n])*("?)`, `${1}"`+Mask+`${2}`),
		replace(p+`'(?:\\.|[^'\\\r\n])*('?)`, `${1}'`+Mask+`${2}`),
		replace(p+`(?:`+bare+`)`, `${1}`+Mask),
	}
}

var rules = build()

func build() []rule {
	list := []rule{
		// A key that was cut off is masked up to the end of the text.
		replace(`(?s)-----BEGIN`+pemEdge+`.*?(?:-----END`+pemEdge+`|$)`, Mask),
		replace(`(?:[A-Za-z0-9+/=]{16,}(?:\r?\n|\\n))+-----END`+pemEdge, Mask),

		// Tokens recognised by their shape.
		replace(`\beyJ[\w-]+\.eyJ[\w-]+\.[\w-]*`, Mask),
		replace(`\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[\w-]{20,}|hv[sbr]\.[\w-]{20,})`, Mask),
		replace(`(hooks\.slack\.com/services/)[\w/-]+`, `${1}`+Mask),

		replace(`(?i)((?:authorization|cookie)\\*["']?\s*[:=]\s*\\*["']?)[^"'\r\n\\]+`, `${1}`+Mask),
		replace(`(?i)\b(bearer\s+)[\w.~+/=-]{8,}`, `${1}`+Mask),

		// URL user information; the second form allows /, ? and # in the password but not a port.
		replace(`([a-zA-Z][\w+.-]*://)[^\s/?#"'\\]*@`, `${1}`+Mask+`@`),
		replace(`([a-zA-Z][\w+.-]*://)[^\s/?#:@"'\\\[]*:[^\s"'@\\/?#]*[^\d\s"'@\\/?#][^\s"'@\\/?#]*[/?#][^\s"'@\\]*@`, `${1}`+Mask+`@`),
		replace(`(?i)([?&](?:sig|signature|key|code|auth|x-amz-signature|x-goog-signature)=)[^&\s"'#\\]+`, `${1}`+Mask),
	}
	bare := `[^\s"'\\,;|&-][^\s"'\\]*`
	attached := `[^\s"'\\]+`
	list = append(list, values(`(?i)--?[\w-]*`+keyword+argSep, bare)...)
	list = append(list, values(`\bmysql(?:dump|admin)?\b[^\n|;&]*?[\s"',]-p`, `[^\s"'\\,]+`)...)
	list = append(list, values(`\bsshpass\b["']?\s*,?\s*["']?-p(?:`+argSep+`)?`, attached)...)
	list = append(list, values(`\bredis-cli\b[^\n|;]*?[\s"',](?:-a|--pass)`+argSep, attached)...)
	list = append(list, values(`\b(?:docker|podman|oras|helm\s+registry)\b["',\s]+login\b[^\n|;]*?[\s"',]-p`+argSep, attached)...)
	list = append(list, values(`\bcurl\b[^\n]*?[\s"',](?:-u|-U|--user|--proxy-user)`+argSep, `[^\s"'\\]*:[^\s"'\\]*`)...)
	list = append(list,
		replace(`\b((?:echo|printf)\s+(?:-n\s+|["']%s["']\s+)?)[^|\n]+?(\s*\|[^\n]*--(?:password|token)-stdin)`, `${1}`+Mask+`${2}`),
	)
	// Assignments in environment, YAML, JSON and key=value logs.
	list = append(list, values(`(?i)`+keyword+`(?:\\*["'])?\s*(?::=|=>|=|:)\s*`, `[^\s"'\\,;&][^\s"'\\,;&]*`)...)
	return list
}

// Text returns s with secrets replaced by Mask; it is best effort and errs towards masking.
func Text(s string) string {
	if strings.TrimSpace(s) == "" {
		return s
	}
	for _, r := range rules {
		s = r.pattern.ReplaceAllString(s, r.replacement)
	}
	return s
}
