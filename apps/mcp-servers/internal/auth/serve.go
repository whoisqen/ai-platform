package auth

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// Handler serves the MCP server behind token verification.
func Handler(name string, cfg Config, server *mcp.Server) (http.Handler, error) {
	protect, err := Protect(name, cfg)
	if err != nil {
		return nil, err
	}
	// Stateless: the identity comes from the token of each request.
	streamable := mcp.NewStreamableHTTPHandler(
		func(*http.Request) *mcp.Server { return server },
		&mcp.StreamableHTTPOptions{Stateless: true},
	)
	return protect(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		streamable.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), requestKey{}, r.Context())))
	})), nil
}

type requestKey struct{}

// BindToRequest cancels a tool's context when its HTTP request ends; the SDK does not for older protocols.
func BindToRequest(ctx context.Context) (context.Context, context.CancelFunc) {
	bound, cancel := context.WithCancel(ctx)
	request, ok := ctx.Value(requestKey{}).(context.Context)
	if !ok {
		return bound, cancel
	}
	stop := context.AfterFunc(request, cancel)
	return bound, func() { stop(); cancel() }
}

// Main runs the program of a single MCP server and exits the process on error.
func Main(name string, server *mcp.Server) {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, name, server); err != nil {
		slog.Error("server stopped", "server", name, "error", err)
		os.Exit(1)
	}
}

// NewServer creates an empty MCP server; its program adds the tools.
func NewServer(name string) *mcp.Server {
	return mcp.NewServer(&mcp.Implementation{Name: name, Version: "0.1.0"}, nil)
}

func run(ctx context.Context, name string, server *mcp.Server) error {
	handler, err := Handler(name, Config{
		Issuer:   os.Getenv("MCP_OIDC_ISSUER"),
		JWKSURL:  os.Getenv("MCP_OIDC_JWKS_URL"),
		Audience: os.Getenv("MCP_OIDC_AUDIENCE"),
	}, server)
	if err != nil {
		return fmt.Errorf("configure: %w", err)
	}
	address := os.Getenv("MCP_LISTEN_ADDR")
	if address == "" {
		address = ":8080"
	}
	web := &http.Server{Addr: address, Handler: handler, ReadHeaderTimeout: 10 * time.Second}
	failed := make(chan error, 1)
	go func() { failed <- web.ListenAndServe() }()
	slog.Info("listening", "server", name, "address", address)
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
