# Night shift

A form in Argo Workflows that keeps GPU pools on until a chosen Kyiv time (006 US4). The caller picks pools, an end time and a reason; no YAML is written. Hourly prices are shown next to the pool fields, the estimated total is in the audit record.

## How it works

1. `plan` checks the input. An end time earlier than now means the next day; more than 16 hours is refused (an assumption, not in the specification).
2. `audit` creates a ConfigMap `night-shift-audit-*` with the submitter labels, reason, pools, end and cost.
3. For each pool a Job `night-shift-<pool>-*` starts a marker pod in `models` with the label `ai-platform/night-shift-pool`. Its deadline is the end of the shift.
4. The `kubernetes-workload` trigger of `serving/chart` counts the markers. Its value is 1000, so any number of markers asks for one replica, and a second run only moves the end later.

## Access

Only `gpu-operators` and `platform-admins` (`infra/modules/keycloak/access.json`). They can submit the form and read, not edit it or the records.

Argo's `templateReferencing: Strict` still lets a caller choose the entrypoint, workflow labels and a stored spec in `status`, which would run the marker step without the check and the record. `admission.yaml` (a `ValidatingAdmissionPolicy`) accepts only the `night-shift` template with its parameters as plain names and values (Argo would expand a `{{...}}` value again in a later step); it must be applied before anyone gets access to the Argo server.

## Limits

- Nothing deploys these files yet: Argo Workflows is not installed, see [argo-workflows](../argo-workflows/README.md).
- The trigger keeps a replica only for releases with `autoscaling.enabled` and `autoscaling.nightShift`: the local simulator and the prod Applications of `qwen-shared`, `qwen-closed` and `deepseek`. No `serving/catalog` entry sets them, the Applications do. A pool goes to zero only where `serving/schedule.yaml` is passed to the release; the local simulator does not pass it and keeps at least one replica, so there the form changes nothing.
- The shift ends by the Job deadline even if Argo is down. To end it early see [gpu-pools](../../../docs/runbooks/gpu-pools.md).
- Audit ConfigMaps can be deleted by cluster administrators and are not copied anywhere.
- A price change in `serving/prices.yaml` must be repeated in `template.yaml`; `make test-night-shift` fails until it is.

## Verification

`make test-night-shift` runs the plan script and checks rights, markers and the record without a cluster.
