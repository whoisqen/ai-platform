package infra

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/url"
	"os"
	"strconv"
)

// kubeKinds are the only resources read; platform/security/agent-access/role.yaml grants each of them.
var kubeKinds = map[string]string{
	"events":                   "/api/v1/events",
	"namespaces":               "/api/v1/namespaces",
	"nodes":                    "/api/v1/nodes",
	"persistentvolumeclaims":   "/api/v1/persistentvolumeclaims",
	"pods":                     "/api/v1/pods",
	"services":                 "/api/v1/services",
	"daemonsets":               "/apis/apps/v1/daemonsets",
	"deployments":              "/apis/apps/v1/deployments",
	"replicasets":              "/apis/apps/v1/replicasets",
	"statefulsets":             "/apis/apps/v1/statefulsets",
	"horizontalpodautoscalers": "/apis/autoscaling/v2/horizontalpodautoscalers",
	"cronjobs":                 "/apis/batch/v1/cronjobs",
	"jobs":                     "/apis/batch/v1/jobs",
	"poddisruptionbudgets":     "/apis/policy/v1/poddisruptionbudgets",
}

const maxItems = 200

// Container is what is shown of a container: no environment, command or arguments.
type Container struct {
	Name     string `json:"name"`
	Image    string `json:"image,omitempty"`
	Ready    *bool  `json:"ready,omitempty"`
	Restarts int    `json:"restarts,omitempty"`
	State    string `json:"state,omitempty"`
}

// Item is one object; only these fields ever leave the server.
type Item struct {
	Name        string         `json:"name"`
	Namespace   string         `json:"namespace,omitempty"`
	Kind        string         `json:"kind,omitempty"`
	Type        string         `json:"type,omitempty"`
	Phase       string         `json:"phase,omitempty"`
	Node        string         `json:"node,omitempty"`
	Reason      string         `json:"reason,omitempty"`
	Message     string         `json:"message,omitempty"`
	Count       int            `json:"count,omitempty"`
	LastSeen    string         `json:"lastSeen,omitempty"`
	Replicas    *int           `json:"replicas,omitempty"`
	Ready       *int           `json:"ready,omitempty"`
	Succeeded   int            `json:"succeeded,omitempty"`
	Failed      int            `json:"failed,omitempty"`
	Schedule    string         `json:"schedule,omitempty"`
	Version     string         `json:"version,omitempty"`
	Containers  []Container    `json:"containers,omitempty"`
	Conditions  []string       `json:"conditions,omitempty"`
	Sync        string         `json:"sync,omitempty"`
	Health      string         `json:"health,omitempty"`
	Revision    string         `json:"revision,omitempty"`
	Path        string         `json:"path,omitempty"`
	Destination string         `json:"destination,omitempty"`
	Address     string         `json:"address,omitempty"`
	Attributes  map[string]any `json:"attributes,omitempty"`
}

// State is the answer of infra_state.
type State struct {
	Items     []Item `json:"items"`
	Truncated bool   `json:"truncated,omitempty"`
}

func (s *State) add(item Item) {
	if len(s.Items) >= maxItems {
		s.Truncated = true
		return
	}
	s.Items = append(s.Items, item)
}

type kubeContainer struct {
	Name  string `json:"name"`
	Image string `json:"image"`
}

type kubeObject struct {
	Metadata struct {
		Name      string `json:"name"`
		Namespace string `json:"namespace"`
	} `json:"metadata"`
	Type           string `json:"type"`
	Reason         string `json:"reason"`
	Message        string `json:"message"`
	Count          int    `json:"count"`
	LastTimestamp  string `json:"lastTimestamp"`
	InvolvedObject struct {
		Kind string `json:"kind"`
		Name string `json:"name"`
	} `json:"involvedObject"`
	Spec struct {
		Replicas   *int            `json:"replicas"`
		NodeName   string          `json:"nodeName"`
		Type       string          `json:"type"`
		Schedule   string          `json:"schedule"`
		Containers []kubeContainer `json:"containers"`
		Template   struct {
			Spec struct {
				Containers []kubeContainer `json:"containers"`
			} `json:"spec"`
		} `json:"template"`
	} `json:"spec"`
	Status struct {
		Phase             string `json:"phase"`
		Reason            string `json:"reason"`
		ReadyReplicas     *int   `json:"readyReplicas"`
		NumberReady       *int   `json:"numberReady"`
		DesiredScheduled  *int   `json:"desiredNumberScheduled"`
		CurrentReplicas   *int   `json:"currentReplicas"`
		Succeeded         int    `json:"succeeded"`
		Failed            int    `json:"failed"`
		ContainerStatuses []struct {
			Name         string `json:"name"`
			Image        string `json:"image"`
			Ready        bool   `json:"ready"`
			RestartCount int    `json:"restartCount"`
			State        map[string]struct {
				Reason   string `json:"reason"`
				ExitCode int    `json:"exitCode"`
			} `json:"state"`
		} `json:"containerStatuses"`
		Conditions []struct {
			Type   string `json:"type"`
			Status string `json:"status"`
			Reason string `json:"reason"`
		} `json:"conditions"`
		NodeInfo struct {
			KubeletVersion string `json:"kubeletVersion"`
		} `json:"nodeInfo"`
	} `json:"status"`
}

func (o kubeObject) item(kind string) Item {
	item := Item{Name: o.Metadata.Name, Namespace: o.Metadata.Namespace}
	if kind == "events" {
		item.Name, item.Kind = o.InvolvedObject.Name, o.InvolvedObject.Kind
		item.Type, item.Reason, item.Message = o.Type, o.Reason, clean(o.Message)
		item.Count, item.LastSeen = o.Count, o.LastTimestamp
		return item
	}
	item.Type, item.Phase, item.Node = o.Spec.Type, o.Status.Phase, o.Spec.NodeName
	item.Reason, item.Schedule = o.Status.Reason, o.Spec.Schedule
	item.Replicas, item.Ready = o.Spec.Replicas, o.Status.ReadyReplicas
	if kind == "daemonsets" {
		item.Replicas, item.Ready = o.Status.DesiredScheduled, o.Status.NumberReady
	}
	if kind == "horizontalpodautoscalers" {
		item.Replicas = o.Status.CurrentReplicas
	}
	item.Succeeded, item.Failed, item.Version = o.Status.Succeeded, o.Status.Failed, o.Status.NodeInfo.KubeletVersion
	for _, c := range o.Status.Conditions {
		condition := c.Type + "=" + c.Status
		if c.Reason != "" {
			condition += " " + c.Reason
		}
		item.Conditions = append(item.Conditions, condition)
	}
	for _, s := range o.Status.ContainerStatuses {
		ready := s.Ready
		container := Container{Name: s.Name, Image: clean(s.Image), Ready: &ready, Restarts: s.RestartCount}
		for state, detail := range s.State {
			container.State = state
			if detail.Reason != "" {
				container.State += " " + detail.Reason
			}
			if state == "terminated" {
				container.State += " exit " + strconv.Itoa(detail.ExitCode)
			}
		}
		item.Containers = append(item.Containers, container)
	}
	if len(item.Containers) == 0 {
		for _, c := range append(o.Spec.Containers, o.Spec.Template.Spec.Containers...) {
			item.Containers = append(item.Containers, Container{Name: c.Name, Image: clean(c.Image)})
		}
	}
	return item
}

func (env environment) kubeState(ctx context.Context, kind, name string) (State, error) {
	var list struct {
		Metadata struct {
			Continue string `json:"continue"`
		} `json:"metadata"`
		Items []kubeObject `json:"items"`
	}
	if err := env.kube.decode(ctx, kubeKinds[kind], url.Values{"limit": {"500"}}, &list); err != nil {
		return State{}, err
	}
	state := State{Items: []Item{}, Truncated: list.Metadata.Continue != ""}
	for _, object := range list.Items {
		if item := object.item(kind); name == "" || item.Name == name {
			state.add(item)
		}
	}
	return state, nil
}

// applications omits the repository address and Helm values, which can hold credentials.
func (env environment) applications(ctx context.Context, name string) (State, error) {
	var list struct {
		Items []struct {
			Metadata struct {
				Name string `json:"name"`
			} `json:"metadata"`
			Spec struct {
				Destination struct {
					Namespace string `json:"namespace"`
				} `json:"destination"`
				Source struct {
					Path           string `json:"path"`
					TargetRevision string `json:"targetRevision"`
				} `json:"source"`
			} `json:"spec"`
			Status struct {
				Sync struct {
					Status   string `json:"status"`
					Revision string `json:"revision"`
				} `json:"sync"`
				Health struct {
					Status string `json:"status"`
				} `json:"health"`
				OperationState struct {
					Phase string `json:"phase"`
				} `json:"operationState"`
			} `json:"status"`
		} `json:"items"`
	}
	if err := env.argo.decode(ctx, "/api/v1/applications", nil, &list); err != nil {
		return State{}, err
	}
	state := State{Items: []Item{}}
	for _, a := range list.Items {
		if name != "" && a.Metadata.Name != name {
			continue
		}
		state.add(Item{
			Name: a.Metadata.Name, Destination: a.Spec.Destination.Namespace, Path: clean(a.Spec.Source.Path),
			Version: clean(a.Spec.Source.TargetRevision), Revision: a.Status.Sync.Revision, Sync: a.Status.Sync.Status,
			Health: a.Status.Health.Status, Phase: a.Status.OperationState.Phase,
		})
	}
	return state, nil
}

// stateAttributes is the allowlist of resource attributes; state holds secrets, so nothing else is read.
var stateAttributes = []string{"name", "region", "zone", "version", "status", "replicas", "node_count", "size"}

type tofuModule struct {
	Resources []struct {
		Address   string         `json:"address"`
		Mode      string         `json:"mode"`
		Type      string         `json:"type"`
		Name      string         `json:"name"`
		Values    map[string]any `json:"values"`
		Sensitive map[string]any `json:"sensitive_values"`
	} `json:"resources"`
	ChildModules []tofuModule `json:"child_modules"`
}

func (m tofuModule) collect(name string, state *State) {
	for _, r := range m.Resources {
		if name != "" && r.Name != name {
			continue
		}
		item := Item{Name: r.Name, Type: r.Type, Kind: r.Mode, Address: clean(r.Address), Attributes: map[string]any{}}
		for _, key := range stateAttributes {
			if marked, found := r.Sensitive[key]; found && marked != false {
				continue
			}
			switch value := r.Values[key].(type) {
			case string:
				item.Attributes[key] = clean(value)
			case float64, bool:
				item.Attributes[key] = value
			}
		}
		state.add(item)
	}
	for _, child := range m.ChildModules {
		child.collect(name, state)
	}
}

const maxStateFile = 64 << 20

func (env environment) resources(name string) (State, error) {
	if len(env.stateFiles) == 0 {
		return State{}, errNotFound
	}
	state := State{Items: []Item{}}
	for _, path := range env.stateFiles {
		var export struct {
			Values struct {
				RootModule tofuModule `json:"root_module"`
			} `json:"values"`
		}
		file, err := os.Open(path)
		if err != nil {
			slog.Error("state export unreadable", "error", err)
			return State{}, errUnavailable
		}
		err = json.NewDecoder(io.LimitReader(file, maxStateFile)).Decode(&export)
		_ = file.Close()
		if err != nil {
			slog.Error("state export is not valid JSON")
			return State{}, errUnavailable
		}
		export.Values.RootModule.collect(name, &state)
	}
	return state, nil
}
