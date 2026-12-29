package queue_test

import (
	"testing"

	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue"
	"github.com/whoisqen/ai-platform/apps/indexer/internal/queue/queuetest"
)

func TestMemoryStore(t *testing.T) {
	queuetest.Contract(t, func(*testing.T) queue.Store { return queuetest.NewMemory() })
}
