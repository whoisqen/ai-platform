// Command search is the search MCP server; later tasks add its tools.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "search"

func main() {
	auth.Main(name, auth.NewServer(name))
}
