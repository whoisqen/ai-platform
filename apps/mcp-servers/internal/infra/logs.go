package infra

import (
	"context"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/redact"
)

const (
	maxPods       = 5
	maxContainers = 8
	tailLines     = 200
	logBytes      = 64 << 10
)

// PodLog is the masked tail of one container.
type PodLog struct {
	Pod       string `json:"pod"`
	Namespace string `json:"namespace"`
	Container string `json:"container"`
	Log       string `json:"log"`
}

// Logs is the answer of infra_logs.
type Logs struct {
	Containers []PodLog `json:"containers"`
	Truncated  bool     `json:"truncated,omitempty"`
}

// logs reads the pods labelled app.kubernetes.io/name=service; the name is already checked.
func (env environment) logs(ctx context.Context, service string, since time.Duration) (Logs, error) {
	var list struct {
		Items []kubeObject `json:"items"`
	}
	selector := url.Values{"labelSelector": {"app.kubernetes.io/name=" + service}}
	if err := env.kube.decode(ctx, kubeKinds["pods"], selector, &list); err != nil {
		return Logs{}, err
	}
	if len(list.Items) == 0 {
		return Logs{}, errNotFound
	}
	logs := Logs{Containers: []PodLog{}, Truncated: len(list.Items) > maxPods}
	for _, pod := range list.Items[:min(len(list.Items), maxPods)] {
		for _, c := range pod.Spec.Containers {
			if len(logs.Containers) == maxContainers {
				logs.Truncated = true
				return logs, nil
			}
			path := "/api/v1/namespaces/" + url.PathEscape(pod.Metadata.Namespace) + "/pods/" + url.PathEscape(pod.Metadata.Name) + "/log"
			body, err := env.kube.fetch(ctx, path, url.Values{
				"container": {c.Name}, "sinceSeconds": {strconv.Itoa(int(since.Seconds()))},
				"tailLines": {strconv.Itoa(tailLines)}, "limitBytes": {strconv.Itoa(logBytes)},
			})
			// A container that has not started has no log yet; the others are still useful.
			if err != nil {
				logs.Truncated = true
				continue
			}
			text := string(body)
			// A cut line could hide the shape of a secret, so it is dropped.
			if len(body) >= logBytes {
				text = text[:strings.LastIndexByte(text, '\n')+1]
				logs.Truncated = true
			}
			// The whole text is masked at once: a private key spans several lines.
			logs.Containers = append(logs.Containers, PodLog{Pod: pod.Metadata.Name, Namespace: pod.Metadata.Namespace,
				Container: c.Name, Log: redact.Text(strings.ToValidUTF8(text, "?"))})
		}
	}
	return logs, nil
}
