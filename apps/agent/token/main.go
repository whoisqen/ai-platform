// Command agent-token writes a one-hour GitHub App token for one repository to a file readable by its owner only.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
)

func main() {
	if err := run(context.Background(), os.Args[1:], os.Getenv); err != nil {
		slog.Error("no token issued", "error", err)
		os.Exit(1)
	}
}

func run(ctx context.Context, args []string, env func(string) string) error {
	flags := flag.NewFlagSet("agent-token", flag.ContinueOnError)
	repository := flags.String("repo", "", "repository as owner/name")
	out := flags.String("out", "", "file for the token")
	if err := flags.Parse(args); err != nil {
		return err
	}
	id, keyFile := env("GITHUB_APP_ID"), env("GITHUB_APP_PRIVATE_KEY_FILE")
	if id == "" || keyFile == "" || *out == "" {
		return errors.New("GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY_FILE and -out are required")
	}
	api := env("GITHUB_API_URL")
	if api == "" {
		api = "https://api.github.com"
	}
	content, err := os.ReadFile(keyFile)
	if err != nil {
		return fmt.Errorf("read private key: %w", err)
	}
	key, err := parseKey(content)
	if err != nil {
		return err
	}
	application, err := newApp(id, key, api)
	if err != nil {
		return err
	}
	issued, err := application.issue(ctx, *repository)
	if err != nil {
		return err
	}
	if err := write(*out, issued.Value); err != nil {
		return errors.Join(err, application.revoke(ctx, issued.Value))
	}
	slog.Info("token issued", "repository", *repository, "expires", issued.Expires)
	return nil
}

// write replaces the file, so an older file with wider rights is never reused.
func write(path, value string) error {
	file, err := os.CreateTemp(filepath.Dir(path), ".token-*")
	if err != nil {
		return fmt.Errorf("create token file: %w", err)
	}
	defer func() { _ = os.Remove(file.Name()) }()
	_, err = file.WriteString(value)
	if err := errors.Join(err, file.Close()); err != nil {
		return fmt.Errorf("write token file: %w", err)
	}
	if err := os.Rename(file.Name(), path); err != nil {
		return fmt.Errorf("place token file: %w", err)
	}
	return nil
}
