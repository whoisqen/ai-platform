// Command infra is the infra MCP server; later tasks add its tools.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "infra"

func main() {
	auth.Main(name, auth.NewServer(name))
}
