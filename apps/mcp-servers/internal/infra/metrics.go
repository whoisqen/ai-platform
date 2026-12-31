package infra

import (
	"context"
	"encoding/json"
	"math"
	"net/url"
	"strconv"
	"strings"
	"time"
)

const (
	maxSeries = 50
	maxAlerts = 50
)

// Series summarises one metric over the window.
type Series struct {
	Name   string  `json:"name"`
	Labels string  `json:"labels,omitempty"`
	Min    float64 `json:"min"`
	Max    float64 `json:"max"`
	Last   float64 `json:"last"`
}

// Alert is a firing alert or the state of a monitor, without its message.
type Alert struct {
	Name     string `json:"name"`
	State    string `json:"state"`
	Severity string `json:"severity,omitempty"`
}

// Metrics is the answer of infra_metrics.
type Metrics struct {
	Source    string   `json:"source"`
	Series    []Series `json:"series"`
	Alerts    []Alert  `json:"alerts"`
	Truncated bool     `json:"truncated,omitempty"`
}

func (m *Metrics) add(name, labels string, values []float64) {
	s := Series{Name: name, Labels: labels, Min: math.Inf(1), Max: math.Inf(-1)}
	for _, v := range values {
		if math.IsNaN(v) || math.IsInf(v, 0) {
			continue
		}
		s.Min, s.Max, s.Last = min(s.Min, v), max(s.Max, v), v
	}
	switch {
	case math.IsInf(s.Min, 1):
	case len(m.Series) == maxSeries:
		m.Truncated = true
	default:
		m.Series = append(m.Series, s)
	}
}

func (m *Metrics) alert(a Alert) {
	if len(m.Alerts) == maxAlerts {
		m.Truncated = true
		return
	}
	m.Alerts = append(m.Alerts, a)
}

type promReply struct {
	Status string `json:"status"`
	Data   struct {
		Result []struct {
			Metric map[string]string    `json:"metric"`
			Values [][2]json.RawMessage `json:"values"`
		} `json:"result"`
	} `json:"data"`
}

// promMetrics uses fixed queries; service is a checked DNS label, so it cannot change them.
func (env environment) promMetrics(ctx context.Context, service string, since time.Duration) (Metrics, error) {
	metrics := Metrics{Source: "prometheus", Series: []Series{}, Alerts: []Alert{}}
	end := time.Now()
	for _, q := range [][2]string{
		{"up", `up{job="` + service + `"}`},
		{"replicas_wanted", `kube_deployment_spec_replicas{deployment="` + service + `"}`},
		{"replicas_available", `kube_deployment_status_replicas_available{deployment="` + service + `"}`},
		{"restarts", `sum by (namespace, pod) (kube_pod_container_status_restarts_total{pod=~"` + service + `-([0-9]+|[a-z0-9]{6,10}-[a-z0-9]{5})"})`},
	} {
		var reply promReply
		err := env.prometheus.decode(ctx, "/api/v1/query_range", url.Values{"query": {q[1]}, "step": {"60"},
			"start": {strconv.FormatInt(end.Add(-since).Unix(), 10)}, "end": {strconv.FormatInt(end.Unix(), 10)}}, &reply)
		if err != nil {
			return Metrics{}, err
		}
		for _, r := range reply.Data.Result {
			values := make([]float64, 0, len(r.Values))
			for _, point := range r.Values {
				var text string
				if json.Unmarshal(point[1], &text) == nil {
					if v, err := strconv.ParseFloat(text, 64); err == nil {
						values = append(values, v)
					}
				}
			}
			metrics.add(q[0], strings.Trim(r.Metric["namespace"]+"/"+r.Metric["pod"], "/"), values)
		}
	}
	var alerts promReply
	if err := env.prometheus.decode(ctx, "/api/v1/query", url.Values{"query": {`ALERTS{alertstate="firing"}`}}, &alerts); err != nil {
		return Metrics{}, err
	}
	for _, r := range alerts.Data.Result {
		l := r.Metric
		if l["job"] == service || l["deployment"] == service || l["service"] == service {
			metrics.alert(Alert{Name: l["alertname"], State: "firing", Severity: l["severity"]})
		}
	}
	return metrics, nil
}

func (env environment) datadogMetrics(ctx context.Context, service string, since time.Duration) (Metrics, error) {
	metrics := Metrics{Source: "datadog", Series: []Series{}, Alerts: []Alert{}}
	scope := "kube_app_name:" + service
	if env.cluster != "" {
		scope += ",kube_cluster_name:" + env.cluster
	}
	end := time.Now()
	for _, q := range [][2]string{
		{"cpu", "avg:kubernetes.cpu.usage.total"},
		{"memory", "avg:kubernetes.memory.usage"},
		{"restarts", "max:kubernetes.containers.restarts"},
	} {
		var reply struct {
			Series []struct {
				Scope  string        `json:"scope"`
				Points [][2]*float64 `json:"pointlist"`
			} `json:"series"`
		}
		err := env.datadog.decode(ctx, "/api/v1/query", url.Values{"query": {q[1] + "{" + scope + "} by {pod_name}"},
			"from": {strconv.FormatInt(end.Add(-since).Unix(), 10)}, "to": {strconv.FormatInt(end.Unix(), 10)}}, &reply)
		if err != nil {
			return Metrics{}, err
		}
		for _, s := range reply.Series {
			values := make([]float64, 0, len(s.Points))
			for _, point := range s.Points {
				if point[1] != nil {
					values = append(values, *point[1])
				}
			}
			metrics.add(q[0], clean(s.Scope), values)
		}
	}
	var monitors []struct {
		Name  string `json:"name"`
		State string `json:"overall_state"`
	}
	if err := env.datadog.decode(ctx, "/api/v1/monitor", url.Values{"monitor_tags": {"service:" + service}}, &monitors); err != nil {
		return Metrics{}, err
	}
	for _, m := range monitors {
		metrics.alert(Alert{Name: clean(m.Name), State: m.State})
	}
	return metrics, nil
}
