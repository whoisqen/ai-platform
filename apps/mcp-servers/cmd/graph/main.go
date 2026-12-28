// Command graph — MCP-сервер graph; інструменти додають наступні задачі.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "graph"

func main() {
	auth.Main(name, auth.NewServer(name))
}
