// The audit program records coding agent actions: collector (default), relay, migrate or archive.
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/minio/minio-go/v7"
	"github.com/minio/minio-go/v7/pkg/credentials"
	sdkauth "github.com/modelcontextprotocol/go-sdk/auth"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/audit"
	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

func main() {
	mode := "collector"
	if len(os.Args) > 1 {
		mode = os.Args[1]
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, mode); err != nil {
		slog.Error("audit stopped", "mode", mode, "error", err)
		os.Exit(1)
	}
}

func env(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}
	return fallback
}

func oidcConfig() auth.Config {
	return auth.Config{Issuer: os.Getenv("MCP_OIDC_ISSUER"), JWKSURL: os.Getenv("MCP_OIDC_JWKS_URL"), Audience: os.Getenv("MCP_OIDC_AUDIENCE")}
}

func database(ctx context.Context) (audit.Postgres, error) {
	address := os.Getenv("AUDIT_DATABASE_URL")
	if address == "" {
		return audit.Postgres{}, errors.New("AUDIT_DATABASE_URL is required")
	}
	pool, err := pgxpool.New(ctx, address)
	if err != nil {
		return audit.Postgres{}, fmt.Errorf("database: %w", err)
	}
	return audit.Postgres{Pool: pool}, nil
}

func run(ctx context.Context, mode string) error {
	switch mode {
	case "collector":
		only, err := auth.OnlySubject(oidcConfig(), os.Getenv("AUDIT_RELAY_SUBJECT"))
		if err != nil {
			return fmt.Errorf("configure: %w", err)
		}
		store, err := database(ctx)
		if err != nil {
			return err
		}
		defer store.Pool.Close()
		return serve(ctx, env("MCP_LISTEN_ADDR", ":8080"), only(audit.CollectorHandler(store, time.Now)))
	case "relay":
		return relay(ctx)
	case "migrate", "archive":
		store, err := database(ctx)
		if err != nil {
			return err
		}
		defer store.Pool.Close()
		if mode == "migrate" {
			return store.Migrate(ctx, time.Now())
		}
		objects, err := bucket()
		if err != nil {
			return err
		}
		return audit.Archive(ctx, store, objects, time.Now())
	}
	return fmt.Errorf("unknown mode %q", mode)
}

func relay(ctx context.Context) error {
	protect, err := auth.Protect("audit", oidcConfig())
	if err != nil {
		return fmt.Errorf("configure: %w", err)
	}
	size, err := strconv.Atoi(env("AUDIT_QUEUE_MAX", "1000"))
	if err != nil {
		return fmt.Errorf("AUDIT_QUEUE_MAX: %w", err)
	}
	interval, err := time.ParseDuration(env("AUDIT_FLUSH_INTERVAL", "10s"))
	if err != nil || interval <= 0 {
		return errors.New("AUDIT_FLUSH_INTERVAL must be a positive duration")
	}
	handler, err := audit.NewRelay(audit.RelayConfig{
		CollectorURL: os.Getenv("AUDIT_COLLECTOR_URL"), TokenFile: os.Getenv("AUDIT_TOKEN_FILE"),
		QueueDir: os.Getenv("AUDIT_QUEUE_DIR"), MaxRecords: size, Timeout: 3 * time.Second,
		Starter: func(r *http.Request) string {
			if info := sdkauth.TokenInfoFromContext(r.Context()); info != nil {
				return info.UserID
			}
			return ""
		},
	})
	if err != nil {
		return fmt.Errorf("configure: %w", err)
	}
	go func() {
		ticker := time.NewTicker(interval)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				handler.Flush(ctx)
			}
		}
	}()
	// The agent shares the network namespace, so the default listens on loopback only.
	return serve(ctx, env("MCP_LISTEN_ADDR", "127.0.0.1:8090"), protect(handler))
}

func bucket() (audit.S3, error) {
	endpoint, err := url.Parse(os.Getenv("AUDIT_S3_ENDPOINT"))
	if err != nil || endpoint.Host == "" || os.Getenv("AUDIT_S3_BUCKET") == "" {
		return audit.S3{}, errors.New("AUDIT_S3_ENDPOINT (a URL) and AUDIT_S3_BUCKET are required")
	}
	client, err := minio.New(endpoint.Host, &minio.Options{
		Creds: credentials.NewEnvAWS(), Secure: endpoint.Scheme == "https", Region: os.Getenv("AWS_REGION"),
		BucketLookup: minio.BucketLookupPath,
	})
	if err != nil {
		return audit.S3{}, fmt.Errorf("S3: %w", err)
	}
	return audit.S3{Client: client, Bucket: os.Getenv("AUDIT_S3_BUCKET")}, nil
}

func serve(ctx context.Context, address string, handler http.Handler) error {
	web := &http.Server{Addr: address, Handler: handler, ReadHeaderTimeout: 10 * time.Second, ReadTimeout: 30 * time.Second}
	failed := make(chan error, 1)
	go func() { failed <- web.ListenAndServe() }()
	slog.Info("listening", "server", "audit", "address", address)
	select {
	case err := <-failed:
		return fmt.Errorf("listen: %w", err)
	case <-ctx.Done():
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := web.Shutdown(shutdown); err != nil && !errors.Is(err, http.ErrServerClosed) {
		return fmt.Errorf("shutdown: %w", err)
	}
	return nil
}
