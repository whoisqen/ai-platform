// Command search — MCP-сервер search; інструменти додають наступні задачі.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "search"

func main() {
	auth.Main(name, auth.NewServer(name))
}
