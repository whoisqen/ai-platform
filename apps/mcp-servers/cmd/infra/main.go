// Command infra is the infra MCP server: read-only state, logs and metrics of the environments.
package main

import (
	"log/slog"
	"os"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/infra"
)

const name = "infra"

func main() {
	server := auth.NewServer(name)
	var config infra.Config
	if path := os.Getenv("MCP_INFRA_CONFIG"); path == "" {
		slog.Warn("MCP_INFRA_CONFIG is not set, no environment can be read", "server", name)
	} else {
		loaded, err := infra.Load(path)
		if err != nil {
			slog.Error("server stopped", "server", name, "error", err)
			os.Exit(1)
		}
		config = loaded
	}
	backend, err := infra.New(config)
	if err != nil {
		slog.Error("server stopped", "server", name, "error", err)
		os.Exit(1)
	}
	infra.Register(server, backend)
	auth.Main(name, server)
}
