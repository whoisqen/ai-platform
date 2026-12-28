// Command actions — MCP-сервер actions; інструменти додають наступні задачі.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "actions"

func main() {
	auth.Main(name, auth.NewServer(name))
}
