// Command infra — MCP-сервер infra; інструменти додають наступні задачі.
package main

import "github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"

const name = "infra"

func main() {
	auth.Main(name, auth.NewServer(name))
}
