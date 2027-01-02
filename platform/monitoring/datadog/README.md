# Datadog

The Datadog agent for `prod` (004, T008): chart `datadog` 3.293.1, agent and cluster agent 7.86.3, images pinned by digest from `docker.io/datadog`, EU site `datadoghq.eu`. Release and namespace: `datadog`. It feeds the monitors of [infra/modules/datadog](../../../infra/modules/datadog/README.md). Not installed anywhere: no `clusters/prod/apps/datadog.yaml` yet, and no live Datadog has seen it.

## Only metrics leave the cluster

Prompts and documents must not reach Datadog (004, FR-002), so these are off: container logs, APM (port, socket and auto-instrumentation), OTLP, process and container collection, orchestrator explorer, Kubernetes events, Remote Configuration, admission controller, AppSec injector, discovery and network or service monitoring (system-probe), security agent, private action runner, SBOM, agent telemetry and access to the container runtime. `templates/guard.yaml` stops the render if a values file turns one of these on (agent telemetry is only an `env` value and is not guarded), and also for data security or observability, DogStatsD on the host or for other pods, and host networking. DogStatsD accepts events with text, so it listens only inside the agent pod. The guard does not inspect `env` or `confd`: review changes of them.

The cluster agent reads cluster objects for the Kubernetes state check. It writes only for leader election and events: it creates Leases, ConfigMaps and Events (RBAC cannot limit creation by name, and the chart always renders that rule) and updates the objects named `datadog-leader-election`.

## Depends on

- Secret `datadog-api-key` (key `api-key`) and Secret `datadog-cluster-agent-token` (key `token`, at least 32 characters) in namespace `datadog`: `ExternalSecret`s fill them from `secret/datadog/` of OpenBao through the `SecretStore` `openbao` of [openbao](../../security/openbao/README.md).
- Cilium: egress is limited by DNS name to `datadoghq.eu`.
- `gpu.idle_at_night` needs dcgm-exporter pods with the label `app: nvidia-dcgm-exporter` on port 9400 (stage 005).

## Exceptions it needs

The node agent runs as root and mounts three paths of the node: `/proc`, `/sys/fs/cgroup` and `/etc/os-release` (no `/var/run`, no runtime socket, no `/etc/passwd`). `require-non-root` and `disallow-privileges` (hostPath) reject it, and Pod Security admission of Talos needs namespace `datadog` labelled `privileged`. The exception belongs to `clusters/prod/policies.yaml` (003, T028). Capabilities are all dropped; whether the agent works without them is not verified. The cluster agent image starts as root, so the values run it as its `dd-agent` user (100); it was only started in a container without an API server, not on a cluster.

Kubelet certificates are not verified (`tlsVerify: false`), because Talos serving certificates are self-signed here.

## Check

```bash
mise exec -- make test-datadog  # no cluster: charts from helm.datadoghq.com
```

Not verified on a live cluster: metric collection, the network rules, resource limits, `nodes/proxy` replaced by fine-grained kubelet authorization.
