package connectors

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"strings"
	"syscall"
	"unicode/utf8"
)

// Files reads a directory tree; symbolic links are ignored so no file is reached through another path.
type Files struct {
	Root     string
	MaxBytes int64
	// Match selects other files than the documents the index supports.
	Match func(string) bool
}

func fileMeta(name string, info fs.FileInfo) Meta {
	return Meta{Path: name, Version: fmt.Sprintf("%d-%d", info.Size(), info.ModTime().UnixNano()), ModifiedAt: info.ModTime()}
}

// List walks the tree.
func (f *Files) List(ctx context.Context) (Listing, error) {
	root, err := os.OpenRoot(f.Root)
	if err != nil {
		return Listing{}, fmt.Errorf("open source directory: %w", err)
	}
	defer root.Close()
	var out Listing
	err = fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, err error) error {
		if ctxErr := ctx.Err(); ctxErr != nil {
			return ctxErr
		}
		if err != nil {
			if name == "." {
				return err
			}
			if !errors.Is(err, fs.ErrNotExist) {
				out.Unreadable = append(out.Unreadable, name+"/")
			}
			return fs.SkipDir
		}
		if name == "." {
			return nil
		}
		if entry.IsDir() && strings.HasPrefix(entry.Name(), ".") {
			return fs.SkipDir
		}
		// Checked before the directory is read, because such a name cannot be opened.
		if !utf8.ValidString(entry.Name()) {
			out.Skipped = append(out.Skipped, name)
			if entry.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		if !entry.Type().IsRegular() || !visible(name, f.Match) {
			return nil
		}
		info, err := entry.Info()
		switch {
		case errors.Is(err, fs.ErrNotExist):
		case err != nil:
			out.Unreadable = append(out.Unreadable, name)
		default:
			out.Documents = append(out.Documents, fileMeta(name, info))
		}
		return nil
	})
	if err != nil {
		return Listing{}, fmt.Errorf("list source directory: %w", err)
	}
	return out, nil
}

// Read returns one file.
func (f *Files) Read(_ context.Context, name string) (Document, error) {
	root, err := os.OpenRoot(f.Root)
	if err != nil {
		return Document{}, fmt.Errorf("open source directory: %w", err)
	}
	defer root.Close()
	if !fs.ValidPath(name) || !visible(name, f.Match) {
		return Document{}, ErrNotFound
	}
	parts := strings.Split(name, "/")
	var info fs.FileInfo
	for i := range parts {
		info, err = root.Lstat(strings.Join(parts[:i+1], "/"))
		if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ENOTDIR) {
			return Document{}, ErrNotFound
		}
		if err != nil {
			return Document{}, fmt.Errorf("stat document: %w", err)
		}
		if info.Mode()&fs.ModeSymlink != 0 {
			return Document{}, ErrNotFound
		}
	}
	if !info.Mode().IsRegular() {
		return Document{}, ErrNotFound
	}
	meta, max := fileMeta(name, info), limit(f.MaxBytes)
	if info.Size() > max {
		return Document{Meta: meta}, ErrRejected
	}
	file, err := root.Open(name)
	if err != nil {
		return Document{}, fmt.Errorf("open document: %w", err)
	}
	defer file.Close()
	content, err := io.ReadAll(io.LimitReader(file, max+1))
	if err != nil {
		return Document{}, fmt.Errorf("read document: %w", err)
	}
	if int64(len(content)) > max {
		return Document{Meta: meta}, ErrRejected
	}
	return checked(meta, content)
}
