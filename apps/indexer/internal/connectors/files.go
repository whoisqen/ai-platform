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
)

// Files reads a directory tree; symbolic links are ignored so no file is reached through another path.
type Files struct {
	Root     string
	MaxBytes int64
}

func fileMeta(name string, info fs.FileInfo) Meta {
	return Meta{Path: name, Version: fmt.Sprintf("%d-%d", info.Size(), info.ModTime().UnixNano()), ModifiedAt: info.ModTime()}
}

// List walks the tree.
func (f *Files) List(ctx context.Context) ([]Meta, error) {
	root, err := os.OpenRoot(f.Root)
	if err != nil {
		return nil, fmt.Errorf("open source directory: %w", err)
	}
	defer root.Close()
	var out []Meta
	err = fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if entry.IsDir() && name != "." && strings.HasPrefix(entry.Name(), ".") {
			return fs.SkipDir
		}
		if !entry.Type().IsRegular() || !visible(name) {
			return nil
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		out = append(out, fileMeta(name, info))
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("list source directory: %w", err)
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
	if !fs.ValidPath(name) || !visible(name) {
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
