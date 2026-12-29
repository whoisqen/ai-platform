// Package connectors reads Markdown and plain text from directories and Git repositories.
package connectors

import (
	"bytes"
	"context"
	"errors"
	"path"
	"strings"
	"time"
	"unicode/utf8"
)

var (
	// ErrNotFound means the document no longer exists and must leave the index.
	ErrNotFound = errors.New("document not found")
	// ErrRejected means the document exists but is too large or not text; its metadata is still returned.
	ErrRejected = errors.New("document rejected")
)

// DefaultMaxBytes is the knowledge base limit from contracts/file-limits.md.
const DefaultMaxBytes = 500 << 20

// Meta identifies one revision of a document.
type Meta struct {
	Path, Version string
	ModifiedAt    time.Time
}

// Document is a revision with its content.
type Document struct {
	Meta
	Content []byte
}

// Connector is a source of documents.
type Connector interface {
	// List returns every document; on any failure it returns an error, never a partial list.
	List(ctx context.Context) ([]Meta, error)
	Read(ctx context.Context, path string) (Document, error)
}

// Supported reports whether the first version can index the file.
func Supported(name string) (markdown, ok bool) {
	switch strings.ToLower(path.Ext(name)) {
	case ".md", ".markdown":
		return true, true
	case ".txt":
		return false, true
	}
	return false, false
}

// visible rejects unsupported and hidden paths.
func visible(name string) bool {
	_, ok := Supported(name)
	return ok && !strings.HasPrefix(name, ".") && !strings.Contains(name, "/.")
}

func limit(max int64) int64 {
	if max <= 0 {
		return DefaultMaxBytes
	}
	return max
}

func checked(meta Meta, content []byte) (Document, error) {
	if !utf8.Valid(content) || bytes.IndexByte(content, 0) >= 0 {
		return Document{Meta: meta}, ErrRejected
	}
	return Document{Meta: meta, Content: content}, nil
}
