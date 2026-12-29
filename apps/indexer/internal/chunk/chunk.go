// Package chunk splits documents by headings and paragraphs.
package chunk

import (
	"strings"
	"unicode"
)

// Version changes when the splitting rules change, so documents are indexed again.
const Version = "1"

// Chunk is one paragraph together with the headings above it.
type Chunk struct {
	Heading, Body string
}

// Input is the exact text sent to the embedding model.
func (c Chunk) Input() string {
	if c.Heading == "" || c.Body == "" {
		return c.Heading + c.Body
	}
	return c.Heading + "\n\n" + c.Body
}

// Split returns one chunk per paragraph; paragraphs are never merged, so an edit does not move other boundaries.
func Split(doc string, markdown bool, maxRunes int) []Chunk {
	doc = strings.ReplaceAll(strings.TrimPrefix(doc, "\ufeff"), "\r\n", "\n")
	var (
		chunks   []Chunk
		headings [6]string
		para     []string
		fence    string
	)
	path := func() string {
		var parts []string
		for _, h := range headings {
			if h != "" {
				parts = append(parts, h)
			}
		}
		return strings.Join(parts, " > ")
	}
	flush := func() {
		body := strings.Trim(strings.Join(para, "\n"), "\n")
		para = nil
		if strings.TrimSpace(body) == "" {
			return
		}
		for _, part := range cut(body, maxRunes) {
			chunks = append(chunks, Chunk{Heading: path(), Body: part})
		}
	}
	for _, line := range strings.Split(doc, "\n") {
		trimmed := strings.TrimSpace(line)
		if markdown {
			if fence != "" {
				para = append(para, line)
				if strings.HasPrefix(trimmed, fence) {
					fence = ""
				}
				continue
			}
			if strings.HasPrefix(trimmed, "```") || strings.HasPrefix(trimmed, "~~~") {
				fence = trimmed[:3]
				para = append(para, line)
				continue
			}
			if level, title, ok := heading(line); ok {
				flush()
				headings[level-1] = title
				clear(headings[level:])
				continue
			}
		}
		if trimmed == "" {
			flush()
			continue
		}
		para = append(para, line)
	}
	flush()
	if len(chunks) == 0 && path() != "" {
		for _, part := range cut(path(), maxRunes) {
			chunks = append(chunks, Chunk{Body: part})
		}
	}
	return chunks
}

func heading(line string) (int, string, bool) {
	level := len(line) - len(strings.TrimLeft(line, "#"))
	if level < 1 || level > 6 || len(line) == level || line[level] != ' ' {
		return 0, "", false
	}
	title := strings.TrimSpace(line[level:])
	// Closing hashes count only after a space, so "C#" keeps its sign.
	if open := strings.TrimRight(title, "#"); open == "" || strings.HasSuffix(open, " ") {
		title = strings.TrimSpace(open)
	}
	return level, title, true
}

// cut breaks a paragraph longer than maxRunes at the last whitespace that fits.
func cut(text string, maxRunes int) []string {
	runes := []rune(text)
	var parts []string
	for len(runes) > maxRunes {
		end := maxRunes
		for i := maxRunes; i > maxRunes/2; i-- {
			if unicode.IsSpace(runes[i]) {
				end = i
				break
			}
		}
		parts = append(parts, strings.TrimSpace(string(runes[:end])))
		runes = runes[end:]
	}
	if rest := strings.TrimSpace(string(runes)); rest != "" {
		parts = append(parts, rest)
	}
	return parts
}
