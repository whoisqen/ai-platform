// Command calc — MCP-сервер calc; інструменти додають наступні задачі.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "calc"

func main() {
	auth.Main(name, auth.NewServer(name))
}
