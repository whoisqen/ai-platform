// Command calc is the calc MCP server: the calculator and table reading.
package main

import (
	"log/slog"
	"os"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/calc"
)

const name = "calc"

func main() {
	server := auth.NewServer(name)
	directory := os.Getenv("MCP_CALC_FILES_DIR")
	if directory == "" {
		slog.Warn("MCP_CALC_FILES_DIR is not set, read_table finds no files", "server", name)
	}
	calc.Register(server, directory)
	auth.Main(name, server)
}
