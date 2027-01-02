package proxy

import (
	"github.com/prometheus/client_golang/prometheus"

	"github.com/whoisqen/ai-platform/apps/queue/internal/fair"
)

var (
	labels   = []string{"pool", "department"}
	waiting  = prometheus.NewDesc("queue_waiting", "Requests waiting for a slot.", labels, nil)
	inFlight = prometheus.NewDesc("queue_in_flight", "Requests sent to the model gateway.", labels, nil)
)

// gauges reads the queue at scrape time, so the values cannot drift.
type gauges struct{ queue *fair.Scheduler }

func (g gauges) Describe(c chan<- *prometheus.Desc) {
	c <- waiting
	c <- inFlight
}

func (g gauges) Collect(c chan<- prometheus.Metric) {
	for _, s := range g.queue.Stats() {
		c <- prometheus.MustNewConstMetric(waiting, prometheus.GaugeValue, float64(s.Waiting), s.Pool, s.Department)
		c <- prometheus.MustNewConstMetric(inFlight, prometheus.GaugeValue, float64(s.InFlight), s.Pool, s.Department)
	}
}
