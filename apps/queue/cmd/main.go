// Command queue is the fair queue between departments in front of the model gateway.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"slices"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"

	"github.com/whoisqen/ai-platform/apps/queue/internal/fair"
	"github.com/whoisqen/ai-platform/apps/queue/internal/identity"
	"github.com/whoisqen/ai-platform/apps/queue/internal/proxy"
)

// duration is written as "30s" or "5m" in the file.
type duration time.Duration

func (d *duration) UnmarshalText(text []byte) error {
	value, err := time.ParseDuration(string(text))
	*d = duration(value)
	return err
}

type pool struct {
	Name             string         `json:"name"`
	Models           []string       `json:"models"`
	Concurrency      int            `json:"concurrency"`
	ModelConcurrency map[string]int `json:"modelConcurrency"`
}

type config struct {
	Listen                   string   `json:"listen"`
	AdminListen              string   `json:"adminListen"`
	Upstream                 string   `json:"upstream"`
	Issuer                   string   `json:"issuer"`
	JWKSURL                  string   `json:"jwksUrl"`
	Audiences                []string `json:"audiences"`
	Departments              []string `json:"departments"`
	Pools                    []pool   `json:"pools"`
	PriorityModels           []string `json:"priorityModels"`
	MaxWaiting               int      `json:"maxWaiting"`
	MaxWaitingPerDepartment  int      `json:"maxWaitingPerDepartment"`
	MaxInFlightPerDepartment int      `json:"maxInFlightPerDepartment"`
	MaxWait                  duration `json:"maxWait"`
	MaxBodyBytes             int64    `json:"maxBodyBytes"`
	MaxBufferedBytes         int64    `json:"maxBufferedBytes"`
	BodyTimeout              duration `json:"bodyTimeout"`
	ShutdownTimeout          duration `json:"shutdownTimeout"`
}

// loadConfig reads the JSON file over the defaults and checks it.
func loadConfig(path string) (config, error) {
	c := config{
		Listen: ":8080", AdminListen: ":9090",
		Departments: slices.Clone(identity.DefaultDepartments),
		MaxWaiting:  1024, MaxWaitingPerDepartment: 256,
		MaxWait:      duration(5 * time.Minute),
		MaxBodyBytes: 200 << 20, MaxBufferedBytes: 512 << 20,
		BodyTimeout: duration(time.Minute), ShutdownTimeout: duration(time.Hour),
	}
	if path == "" {
		return c, errors.New("QUEUE_CONFIG is required: the path of the configuration file")
	}
	file, err := os.Open(path)
	if err != nil {
		return c, fmt.Errorf("open configuration: %w", err)
	}
	defer func() { _ = file.Close() }()
	decoder := json.NewDecoder(file)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&c); err != nil {
		return c, fmt.Errorf("read %s: %w", path, err)
	}
	if _, err := decoder.Token(); err != io.EOF {
		return c, fmt.Errorf("read %s: data after the configuration object", path)
	}
	if err := c.check(); err != nil {
		return c, fmt.Errorf("%s: %w", path, err)
	}
	return c, nil
}

func (c *config) check() error {
	for name, value := range map[string]string{"upstream": c.Upstream, "jwksUrl": c.JWKSURL} {
		u, err := url.Parse(value)
		if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
			return fmt.Errorf("%s must be an http or https URL", name)
		}
	}
	if c.Issuer == "" || len(c.Audiences) == 0 || len(c.Departments) == 0 || len(c.Pools) == 0 {
		return errors.New("issuer, audiences, departments and pools are required")
	}
	models, names := map[string]bool{}, map[string]bool{}
	for _, p := range c.Pools {
		if p.Name == "" || names[p.Name] {
			return fmt.Errorf("pool %q: the name of a pool must be set and unique", p.Name)
		}
		names[p.Name] = true
		if p.Concurrency <= 0 || len(p.Models) == 0 {
			return fmt.Errorf("pool %s: models and a positive concurrency are required", p.Name)
		}
		for _, model := range p.Models {
			if model == "" || models[model] {
				return fmt.Errorf("pool %s: model %q is empty or already in a pool", p.Name, model)
			}
			models[model] = true
		}
		for model, most := range p.ModelConcurrency {
			if !slices.Contains(p.Models, model) || most <= 0 {
				return fmt.Errorf("pool %s: modelConcurrency of %s needs a model of the pool and a positive value", p.Name, model)
			}
		}
	}
	for _, model := range c.PriorityModels {
		if !models[model] {
			return fmt.Errorf("priorityModels: %s is in no pool", model)
		}
	}
	if c.PriorityModels == nil {
		c.PriorityModels = []string{"code"}
	}
	if c.MaxWaiting < 0 || c.MaxWaitingPerDepartment < 0 || c.MaxInFlightPerDepartment < 0 {
		return errors.New("maxWaiting, maxWaitingPerDepartment and maxInFlightPerDepartment must not be negative")
	}
	if c.MaxWait <= 0 || c.BodyTimeout <= 0 || c.ShutdownTimeout <= 0 {
		return errors.New("maxWait, bodyTimeout and shutdownTimeout must be positive")
	}
	// A growing buffer holds its old and new copy at once.
	if c.MaxBodyBytes <= 0 || c.MaxBufferedBytes/2 < c.MaxBodyBytes {
		return errors.New("maxBodyBytes must be positive and maxBufferedBytes at least twice as large")
	}
	return nil
}

// run serves until ctx ends, then rejects the waiting requests and lets the running ones finish.
func run(ctx context.Context, c config, public, admin net.Listener) error {
	verifier, err := identity.New(identity.Config{
		Issuer: c.Issuer, JWKSURL: c.JWKSURL, Audiences: c.Audiences, Departments: c.Departments,
	})
	if err != nil {
		return err
	}
	upstream, err := url.Parse(c.Upstream)
	if err != nil {
		return fmt.Errorf("upstream: %w", err)
	}
	limits := fair.Limits{
		MaxWaiting: c.MaxWaiting, MaxWaitingPerDepartment: c.MaxWaitingPerDepartment,
		MaxInFlightPerDepartment: c.MaxInFlightPerDepartment,
	}
	pools := map[string]string{}
	for _, p := range c.Pools {
		limits.Pools = append(limits.Pools, fair.Pool{Name: p.Name, Concurrency: p.Concurrency, ModelConcurrency: p.ModelConcurrency})
		for _, model := range p.Models {
			pools[model] = p.Name
		}
	}
	queue := fair.New(limits)
	registry := prometheus.NewRegistry()
	front := server(proxy.New(proxy.Config{
		Upstream: upstream, Pools: pools, PriorityModels: c.PriorityModels,
		MaxBodyBytes: c.MaxBodyBytes, MaxBufferedBytes: c.MaxBufferedBytes,
		BodyTimeout: time.Duration(c.BodyTimeout), MaxWait: time.Duration(c.MaxWait),
	}, verifier, queue, registry))

	var draining atomic.Bool
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(http.ResponseWriter, *http.Request) {})
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		if draining.Load() {
			http.Error(w, "shutting down", http.StatusServiceUnavailable)
		} else if err := verifier.Ready(r.Context()); err != nil {
			slog.Warn("not ready", "error", err)
			http.Error(w, "no signing keys", http.StatusServiceUnavailable)
		}
	})
	mux.Handle("GET /metrics", promhttp.HandlerFor(registry, promhttp.HandlerOpts{}))
	back := server(mux)

	failed := make(chan error, 2)
	go func() { failed <- front.Serve(public) }()
	go func() { failed <- back.Serve(admin) }()
	slog.Info("listening", "address", public.Addr().String(), "admin", admin.Addr().String())
	select {
	case err = <-failed:
	case <-ctx.Done():
	}

	draining.Store(true)
	queue.Close()
	deadline, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Duration(c.ShutdownTimeout))
	defer cancel()
	if shutdown := front.Shutdown(deadline); shutdown != nil {
		err = errors.Join(err, fmt.Errorf("requests did not finish in time: %w", shutdown), front.Close())
	}
	// The probes and metrics stay up while requests drain.
	return errors.Join(err, back.Close())
}

func server(h http.Handler) *http.Server {
	// No write timeout: a generation may stream for a long time.
	return &http.Server{Handler: h, ReadHeaderTimeout: 10 * time.Second, IdleTimeout: 2 * time.Minute, MaxHeaderBytes: 64 << 10}
}

func start(ctx context.Context) error {
	c, err := loadConfig(os.Getenv("QUEUE_CONFIG"))
	if err != nil {
		return err
	}
	public, err := net.Listen("tcp", c.Listen)
	if err != nil {
		return fmt.Errorf("listen: %w", err)
	}
	admin, err := net.Listen("tcp", c.AdminListen)
	if err != nil {
		return fmt.Errorf("listen: %w", err)
	}
	return run(ctx, c, public, admin)
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := start(ctx); err != nil {
		slog.Error("queue stopped", "error", err)
		os.Exit(1)
	}
}
