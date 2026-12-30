// Package redact masks secrets in log text before an MCP tool returns it.
package redact

import (
	"regexp"
	"strings"
)

// Mask replaces every value that looks like a secret.
const Mask = "[REDACTED]"

const (
	keyword = `(?:password|passwd|pwd|passphrase|secret|token|api[_-]?key|access[_-]?key|secret[_-]?key|private[_-]?key|encryption[_-]?key|credentials?|session[_-]?id|signature)`
	// argSep also matches the comma between two elements of an argv array.
	argSep = `(?:\\*["']?\s*,\s*|(?:\s|\\\r?\n)+|=)`
	// element is a quoted string, possibly inside a JSON string or cut off.
	element = `(?:\\"(?:[^\\"\r\n]|\\{2,}.|\\[^"\\\r\n])*(?:\\")?|"(?:\\.|[^"\\\r\n])*"?|'(?:\\.|[^'\\\r\n])*'?)`
	// assign follows the name of a setting.
	assign = `(?:\\*["'])?\s*(?::=|=>|=|:)\s*`
	// pemEdge is the tail of a PEM BEGIN or END line.
	pemEdge = ` [A-Z ]*PRIVATE KEY(?: BLOCK)?-----`
)

type rule func(string) string

func replace(pattern, replacement string) rule {
	re := regexp.MustCompile(pattern)
	return func(s string) string { return re.ReplaceAllString(s, replacement) }
}

var (
	arrayPattern   = regexp.MustCompile(`(?i)((?:` + keyword + `|_pass|authorization|cookie)` + assign + `\[)((?:\s*` + element + `\s*,?)+)`)
	elementPattern = regexp.MustCompile(element)
)

// arrays masks every string of an array assigned to a secret name.
func arrays(s string) string {
	return arrayPattern.ReplaceAllStringFunc(s, func(found string) string {
		parts := arrayPattern.FindStringSubmatch(found)
		return parts[1] + elementPattern.ReplaceAllStringFunc(parts[2], func(e string) string {
			open := e[:strings.IndexAny(e, `"'`)+1]
			end := ""
			if len(e) >= 2*len(open) && strings.HasSuffix(e, open) {
				end = open
			}
			return open + Mask + end
		})
	})
}

var (
	vaultCommand = regexp.MustCompile(`\b(?:vault|bao)\s+(?:kv\s+(?:put|patch)|write)\b[^\n|;&]*`)
	vaultPair    = regexp.MustCompile(`(\s[\w.-]+=)[^\s"']+`)
)

// vault masks every value written to a secret store.
func vault(s string) string {
	return vaultCommand.ReplaceAllStringFunc(s, func(command string) string {
		return vaultPair.ReplaceAllString(command, `${1}`+Mask)
	})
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
		replace(`\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[\w-]{20,}|hv[sbr]\.[\w-]{20,}|glpat-[\w-]{20,}(?:\.[\w-]+)*)`, Mask),
		replace(`(hooks\.slack\.com/services/)[\w/-]+`, `${1}`+Mask),
		// Telegram bot API URLs carry the token in the path.
		replace(`(/bot)\d+:[\w-]{10,}`, `${1}`+Mask),

		arrays,

		replace(`(?i)((?:authorization|cookie)\\*["']?\s*[:=]\s*\\*["']?)(?:\[[ \t]*[^"' \t\r\n\\\[]|[^"'\r\n\\\[])(?:\\ |[^"'\r\n\\])*`, `${1}`+Mask),
		replace(`(?i)\b(bearer\s+)[\w.~+/=-]{8,}`, `${1}`+Mask),

		// URL user information; the second form allows /, ? and # in the password but not a port.
		replace(`([a-zA-Z][\w+.-]*://)[^\s/?#"'\\]*@`, `${1}`+Mask+`@`),
		replace(`([a-zA-Z][\w+.-]*://)[^\s/?#:@"'\\\[]*:[^\s"'@\\/?#]*[^\d\s"'@\\/?#][^\s"'@\\/?#]*[/?#][^\s"'@\\]*@`, `${1}`+Mask+`@`),
		replace(`(?i)([?&](?:sig|signature|key|code|auth|x-amz-signature|x-goog-signature)=)[^&\s"'#\\]+`, `${1}`+Mask),
	}
	bare := `[^\s"'\\,;|&-][^\s"'\\]*`
	attached := `[^\s"'\\]+`
	list = append(list, values(`(?i)--?[\w-]*`+keyword+argSep, bare)...)
	list = append(list, values(`\b(?:mysql(?:dump|admin)?|mariadb(?:-dump|-admin)?)\b(?:[^\n|;&]|\\\r?\n)*?[\s"',]-p`, `[^\s"'\\,]+`)...)
	list = append(list, values(`\bsshpass\b["']?\s*,?\s*["']?-p(?:`+argSep+`)?`, attached)...)
	list = append(list, values(`\bredis-cli\b(?:[^\n|;]|\\\r?\n)*?[\s"',](?:-a|--pass)`+argSep, attached)...)
	list = append(list, values(`\b(?:docker|podman|oras|helm\s+registry)\b["',\s]+login\b(?:[^\n|;]|\\\r?\n)*?[\s"',]-p(?:`+argSep+`)?`, attached)...)
	// curl may continue on the next line after a backslash.
	curl := `\bcurl\b(?:[^\n]|\\\r?\n)*?[\s"',]`
	list = append(list, values(curl+`(?:-[a-zA-Z]*?[uU](?:`+argSep+`)?|(?:--user|--proxy-user)`+argSep+`)`, `[^\s"'\\]*:[^\s"'\\]*`)...)
	// A cookie argument without "=" is a file name.
	cookie := `(` + curl + `(?:-[a-zA-Z]*?b(?:` + argSep + `)?|--cookie` + argSep + `))`
	list = append(list,
		replace(cookie+`(\\*["'])[^"'\\\r\n=]*=[^"'\\\r\n]*`, `${1}${2}`+Mask),
		replace(cookie+`[^\s"'\\=]+=[^\s"'\\]*`, `${1}`+Mask),
	)
	list = append(list,
		replace(`\b((?:echo|printf)\s+(?:-n\s+|["']%s["']\s+)?)[^|\n]+?(\s*\|[^\n]*--(?:password|token)-stdin)`, `${1}`+Mask+`${2}`),
	)
	// A bare value may start with "[" but not open an array of strings.
	scalar := `(?:\[[^\s"'\\,;&\[]|-[^\s"'\\,;&]|[^\s"'\\,;&\[-])[^\s"'\\,;&]*`
	// A name and value pair, as in a container environment in JSON or YAML.
	name := `(?i)\bname(?:\\*["'])?\s*:\s*(?:\\*["'])?[\w.-]*(?:` + keyword + `|_pass|sshpass|authorization|cookie)`
	list = append(list, values(name+`(?:\\*["'])?(?:\s|,|\\n)+(?:\\*["'])?value(?:\\*["'])?\s*:\s*`, `[^\s"'\\,;&{}\[\]|>][^"'\\\r\n]*`)...)
	// YAML block scalars and list items put the value on the next line.
	list = append(list, values(name+`(?:\\*["'])?\s+value\s*:\s*[|>][+-]?\s*\n\s*`, `[^\r\n]+`)...)
	list = append(list, values(`(?i)(?:`+keyword+`|_pass):[ \t]*(?:[|>][+-]?[ \t]*\r?\n[ \t]+|\r?\n[ \t]*-[ \t]+)`, `(?m:[^\s"'\\\[][^\n:]*$)`)...)
	// Secrets passed as arguments of particular tools.
	for _, prefix := range []string{
		`(?i)\bconfigure\s+set\s+[\w.-]*(?:secret|token|key)[\w.-]*\s+`,
		`--from-literal(?:=|\s+)[\w.-]+=`,
		`-pass(?:in|out)?\s+pass:`,
		`\bopenssl\b[^\n|;&]*?\s-[kK]\s+`,
		`\b(?:un)?zip\b[^\n|;&]*?\s-P\s*`,
		`\bgh\s+secret\s+set\b[^\n|;&]*?\s(?:-b|--body)(?:\s+|=)?`,
		`--value(?:=|\s+)`,
	} {
		list = append(list, values(prefix, attached)...)
	}
	list = append(list,
		// htpasswd -b takes the password as its last argument.
		replace(`(\bhtpasswd\b[^\n|;&<>]*?\s-[a-zA-Z]*b[a-zA-Z]*\s(?:[^\n|;&<>]*\s)?)[^\s|;&<>]+([ \t]*(?:$|[|;&<>\r\n]))`, `${1}`+Mask+`${2}`),
		vault,
	)
	// Assignments in environment, YAML, JSON and key=value logs.
	list = append(list, values(`(?i)`+keyword+assign, scalar)...)
	// "pass" alone is an ordinary word, so only these forms count.
	list = append(list, values(`(?i)(?:[_-](?:pass|auth)`+assign+`|\bsshpass=|[?&]pass=)`, scalar)...)
	return list
}

// Text returns s with secrets replaced by Mask; it is best effort and errs towards masking.
func Text(s string) string {
	if strings.TrimSpace(s) == "" {
		return s
	}
	for _, r := range rules {
		s = r(s)
	}
	return s
}
