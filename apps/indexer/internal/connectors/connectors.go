// Package connectors reads documents from directories, Git repositories, Confluence, Jira, CRM and helpdesk.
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

// Listing is what a source holds now.
type Listing struct {
	Documents []Meta
	// Skipped names are not valid UTF-8 and cannot be indexed.
	Skipped []string
	// Unreadable paths could not be listed; a directory ends with "/". Their documents must be kept.
	Unreadable []string
}

// Connector is a source of documents.
type Connector interface {
	// List returns every document. What it cannot read is named in the listing; a failure of the whole source is an error.
	List(ctx context.Context) (Listing, error)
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

// visible rejects hidden paths and those match refuses; without match only supported documents pass.
func visible(name string, match func(string) bool) bool {
	ok := false
	if match != nil {
		ok = match(name)
	} else {
		_, ok = Supported(name)
	}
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
