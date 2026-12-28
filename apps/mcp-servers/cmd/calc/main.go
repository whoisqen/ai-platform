// Command calc is the calc MCP server; later tasks add its tools.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "calc"

func main() {
	auth.Main(name, auth.NewServer(name))
}
