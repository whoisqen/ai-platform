// Package proxy queues chat requests and passes them to the model gateway.
package proxy

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httputil"
	"net/url"
	"slices"
	"time"

	"github.com/prometheus/client_golang/prometheus"

	"github.com/whoisqen/ai-platform/apps/queue/internal/fair"
	"github.com/whoisqen/ai-platform/apps/queue/internal/identity"
)

// retryAfter is the pause, in seconds, that a refused client is asked for.
const retryAfter = "5"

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

type handler struct {
	config   Config
	identity Identity
	queue    *fair.Scheduler
	budget   budget
	proxy    *httputil.ReverseProxy
	waits    *prometheus.HistogramVec
	rejected *prometheus.CounterVec
}

type bodyKey struct{}

// New serves POST /v1/chat/completions and registers the queue metrics.
func New(config Config, who Identity, queue *fair.Scheduler, registry *prometheus.Registry) http.Handler {
	h := &handler{
		config: config, identity: who, queue: queue, budget: budget{free: config.MaxBufferedBytes},
		waits: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "queue_wait_seconds", Help: "Time admitted requests waited for a slot.",
			Buckets: []float64{0.01, 0.1, 0.5, 1, 5, 10, 30, 60, 120, 300, 600},
		}, labels),
		rejected: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "queue_rejected_total", Help: "Requests refused by the queue.",
		}, append(slices.Clone(labels), "reason")),
	}
	registry.MustRegister(h.waits, h.rejected, gauges{queue})

	transport := http.DefaultTransport.(*http.Transport).Clone()
	// The gateway is inside the cluster; the response passes through as it is.
	transport.Proxy, transport.DisableCompression = nil, true
	transport.MaxIdleConnsPerHost, transport.IdleConnTimeout = 256, 30*time.Second
	h.proxy = &httputil.ReverseProxy{
		Transport:     transport,
		FlushInterval: -1,
		Rewrite: func(r *httputil.ProxyRequest) {
			r.SetURL(config.Upstream)
			// The transport closes the body once it is sent, which frees its memory.
			buffered := r.In.Context().Value(bodyKey{}).(*body)
			r.Out.Body, r.Out.ContentLength = buffered, buffered.reader.Size()
			r.Out.TransferEncoding, r.Out.GetBody = nil, nil
			for _, name := range []string{"Connection", "Upgrade", "Expect"} {
				r.Out.Header.Del(name)
			}
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			if r.Context().Err() != nil {
				return
			}
			slog.Error("model gateway request failed", "error", err)
			refuse(w, http.StatusBadGateway, "the model gateway is unavailable")
		},
	}

	mux := http.NewServeMux()
	mux.Handle("POST /v1/chat/completions", h)
	return mux
}

func (h *handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	department, err := h.identity.Department(r)
	switch {
	case errors.Is(err, identity.ErrNoDepartment):
		slog.Warn("request refused", "error", err)
		refuse(w, http.StatusForbidden, "the token has no department")
		return
	case err != nil:
		slog.Warn("request refused", "error", err)
		w.Header().Set("WWW-Authenticate", "Bearer")
		refuse(w, http.StatusUnauthorized, "a valid token is required")
		return
	}
	if encoding := r.Header.Get("Content-Encoding"); encoding != "" && encoding != "identity" {
		refuse(w, http.StatusUnsupportedMediaType, "encoded bodies are not accepted")
		return
	}

	// A slow sender must not hold buffered memory for ever; the server clears the deadline after the body.
	_ = http.NewResponseController(w).SetReadDeadline(time.Now().Add(h.config.BodyTimeout))
	data, held, err := buffer(r.Body, r.ContentLength, h.config.MaxBodyBytes, &h.budget)
	switch {
	case errors.Is(err, errTooLarge):
		refuse(w, http.StatusRequestEntityTooLarge, err.Error())
		return
	case errors.Is(err, errBusy):
		h.reject(w, "", department, "memory", http.StatusServiceUnavailable, err)
		return
	case err != nil:
		refuse(w, http.StatusBadRequest, "the body could not be read")
		return
	}
	buffered := &body{reader: bytes.NewReader(data), held: held, budget: &h.budget}
	defer func() { _ = buffered.Close() }()

	name, err := model(data)
	if err != nil {
		refuse(w, http.StatusBadRequest, err.Error())
		return
	}
	pool, ok := h.config.Pools[name]
	if !ok {
		refuse(w, http.StatusNotFound, "unknown model")
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), h.config.MaxWait)
	defer cancel()
	start := time.Now()
	release, err := h.queue.Acquire(ctx, fair.Request{
		Pool: pool, Department: department, Model: name, Priority: slices.Contains(h.config.PriorityModels, name),
	})
	switch {
	case err == nil:
	case r.Context().Err() != nil:
		return // the client has gone
	case errors.Is(err, fair.ErrDepartmentFull):
		h.reject(w, pool, department, "department_full", http.StatusTooManyRequests, err)
		return
	case errors.Is(err, fair.ErrQueueFull):
		h.reject(w, pool, department, "queue_full", http.StatusServiceUnavailable, err)
		return
	case errors.Is(err, fair.ErrClosed):
		h.reject(w, pool, department, "shutdown", http.StatusServiceUnavailable, err)
		return
	default:
		h.reject(w, pool, department, "timeout", http.StatusServiceUnavailable, errors.New("no capacity in time"))
		return
	}
	defer release()
	h.waits.WithLabelValues(pool, department).Observe(time.Since(start).Seconds())
	h.proxy.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), bodyKey{}, buffered)))
}

func (h *handler) reject(w http.ResponseWriter, pool, department, reason string, status int, err error) {
	h.rejected.WithLabelValues(pool, department, reason).Inc()
	w.Header().Set("Retry-After", retryAfter)
	refuse(w, status, err.Error())
}

func refuse(w http.ResponseWriter, status int, message string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{"error": map[string]string{"message": message}})
}
