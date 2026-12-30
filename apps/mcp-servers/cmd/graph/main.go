// Command graph is the graph MCP server: links between services, teams and records with the employee's groups.
package main

import (
	"log/slog"
	"os"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/graph"
)

const name = "graph"

func main() {
	config := graph.Config{URL: os.Getenv("NEO4J_URL"), User: os.Getenv("NEO4J_USER"), Password: os.Getenv("NEO4J_PASSWORD")}
	if config.URL == "" {
		slog.Warn("NEO4J_URL is not set, query_graph is unavailable", "server", name)
	}
	querier, err := graph.New(config)
	if err != nil {
		slog.Error("server stopped", "server", name, "error", err)
		os.Exit(1)
	}
	server := auth.NewServer(name)
	graph.Register(server, querier)
	auth.Main(name, server)
}
