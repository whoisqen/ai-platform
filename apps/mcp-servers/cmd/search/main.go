// Command search is the search MCP server: document search with the employee's groups.
package main

import (
	"log/slog"
	"os"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/search"
)

const name = "search"

func main() {
	config := search.Config{
		QdrantURL: os.Getenv("QDRANT_URL"), QdrantKey: os.Getenv("QDRANT_API_KEY"), Collection: os.Getenv("QDRANT_COLLECTION"),
		EmbeddingsURL: os.Getenv("EMBEDDINGS_URL"), EmbeddingsKey: os.Getenv("EMBEDDINGS_API_KEY"),
		EmbeddingsModel: os.Getenv("EMBEDDINGS_MODEL"), EmbeddingsVersion: os.Getenv("EMBEDDINGS_MODEL_VERSION"),
		RerankURL: os.Getenv("RERANK_URL"), RerankKey: os.Getenv("RERANK_API_KEY"), RerankModel: os.Getenv("RERANK_MODEL"),
		CandidateCollection: os.Getenv("QDRANT_CANDIDATE_COLLECTION"), CanaryShare: os.Getenv("MCP_SEARCH_CANARY_SHARE"),
		Links: os.Getenv("MCP_SEARCH_LINKS"), Uploads: os.Getenv("QDRANT_UPLOADS_COLLECTION"),
		Summaries: os.Getenv("QDRANT_SUMMARIES_COLLECTION"),
	}
	if config.QdrantURL == "" {
		slog.Warn("QDRANT_URL is not set, search_docs is unavailable", "server", name)
	}
	searcher, err := search.New(config)
	if err != nil {
		slog.Error("server stopped", "server", name, "error", err)
		os.Exit(1)
	}
	server := auth.NewServer(name)
	search.Register(server, searcher)
	auth.Main(name, server)
}
