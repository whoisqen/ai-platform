// Command actions is the actions MCP server: drafts and confirmed writes to work systems.
package main

import (
	"log/slog"
	"os"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/actions"
	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

const name = "actions"

func main() {
	// There are no real connectors yet, so writes exist only when the imitations are asked for.
	imitations := os.Getenv("MCP_ACTIONS_IMITATIONS") == "1"
	if !imitations {
		slog.Warn("MCP_ACTIONS_IMITATIONS is not 1, actions are unavailable", "server", name)
	}
	server := auth.NewServer(name)
	actions.Register(server, actions.NewStore(imitations))
	auth.Main(name, server)
}
