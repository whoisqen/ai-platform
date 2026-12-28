// Command actions is the actions MCP server; later tasks add its tools.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "actions"

func main() {
	auth.Main(name, auth.NewServer(name))
}
