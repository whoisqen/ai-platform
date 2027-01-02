# Alertmanager

Decides who is notified about an alert of [observability/alerts](../../../observability/alerts/) and when (004 T014, US2). Namespace `monitoring`, release `alertmanager`, address `http://alertmanager.monitoring.svc:9093`; Prometheus sends the alerts.

Chart `prometheus-community/alertmanager` 2.6.1 with Alertmanager v0.35.1, one replica, images pinned by digest.

## Routing

Alerts are grouped by `service`. Hours are Europe/Kyiv.

| When | Alert | Receiver |
| --- | --- | --- |
| any time | `night_page="true"` (money being spent: GPU running idle, a pool outside its schedule) | `on-call` |
| working hours: Monday to Friday 07:00-19:00, not a holiday | all others | `on-call` |
| the rest | all others | `jira` |

- No specification defines on-call hours. Assumption: the day of [serving/schedule.yaml](../../../serving/schedule.yaml), from the first pool start to `dayEnd`, so that a model not ready at 07:50 reaches `on-call` (006 US1.3). Workdays and holidays come from the same file. `make test-alert-routing` fails when the calendars differ. The calendar ends with 2027.
- An alert that is still firing when a period starts is sent to the receiver of that period, so a failure of the night reaches `on-call` in the morning.
- A resolved notification is sent only while the route is active. In prod `resolve_transition: Done` moves the Jira task to `Done` when the alert resolves outside working hours; after a resolution during working hours the task stays open.

## Profiles

One routing tree for all profiles; only the receivers differ.

- `values.yaml` (local, local-lite, ci): both receivers are `alertmanager-test-receiver`, which writes every request to its log: `kubectl -n monitoring logs deployment/alertmanager-test-receiver`.
- `values-prod.yaml`: webhook address and Jira credentials are files of the Secret `alertmanager-receivers` (keys `oncall-url`, `jira-user`, `jira-token`).

## Not built yet

- The on-call channel is not chosen (docs/secrets.md S14); `on-call` is a generic webhook.
- The Jira address `https://jira.example.invalid`, project `OPS` and transition `Done` are placeholders.
- In prod `ExternalSecret` `alertmanager-receivers` fills the Secret from `secret/monitoring/alertmanager-receivers` of OpenBao, through the `SecretStore` `openbao` of [openbao](../../security/openbao/README.md); without the values the prod pod does not start.
- No Argo CD application installs the chart in any profile.
- In prod the alerts are planned to come from Datadog (`infra/modules/datadog`); running both would notify twice.
- Nothing alerts when Alertmanager itself cannot deliver: Prometheus does not scrape it yet (kube-state-metrics only sees its pods).

## Network

Ingress only from Prometheus. Egress: DNS and, per profile, the test receiver or port 443 outside private ranges.

## Verification

- `make test-alert-routing`: who is notified at which time, without a cluster. The test evaluates the routing tree itself; Alertmanager was not run with a changed clock.
- `make test-alertmanager`: renders the chart and checks the configuration with `amtool` (downloads the chart and amtool).

Run once by hand (2026-12-29, 19:39 Europe/Kyiv, the local configuration in containers): `service.up` reached only `/jira`, the night page only `/on-call`. Working hours were not run live.

Not verified in a cluster: delivery, the delay of SC-001, Jira, the holidays at run time and network directions.
