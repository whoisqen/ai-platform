// Package proxy queues chat requests and passes them to the model gateway.
package proxy

import (
	"net/http"
	"net/url"
	"time"

	"github.com/prometheus/client_golang/prometheus"

	"github.com/whoisqen/ai-platform/apps/queue/internal/fair"
)

type Identity interface {
	Department(*http.Request) (string, error)
}

type Config struct {
	Upstream *url.URL
	// Pools maps a model name to its pool.
	Pools            map[string]string
	PriorityModels   []string
	MaxBodyBytes     int64
	MaxBufferedBytes int64
	BodyTimeout      time.Duration
	MaxWait          time.Duration
}

func New(Config, Identity, *fair.Scheduler, *prometheus.Registry) http.Handler {
	return http.NotFoundHandler()
}
