# Stage goals and measurements

Every success criterion of stages 001-009 against what has been measured, as of 2027-01-02 (`main` at `7337ce3`). `make test-stage-summary` checks that no criterion is missing and that every `met` links to a CI run or a report.

- `met`: a CI run or a committed report shows it.
- `not met`: a measurement or the code shows that it fails today.
- `not measured`: nothing shows it either way; a test that exists or a finished task does not count.

GitHub keeps run logs for a limited time, so a link older than that shows only the result.

| Group | met | not met | not measured |
| --- | --- | --- | --- |
| Local | 6 | 6 | 28 |
| Prod code | 14 | 0 | 3 |
| Nebius | 0 | 0 | 26 |

## 001 Cluster foundation

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 001 SC-001 | First `make local` within 30 minutes, repeated within 10 | Local | not met | The latest [nightly 53120781804](https://github.com/whoisqen/ai-platform/actions/runs/53120781804) on `0b095fa` failed in `make local` (S3 bucket creation). An earlier [nightly 52491222994](https://github.com/whoisqen/ai-platform/actions/runs/52491222994) on `038ba05` took 2 min 18 s and 7 s. |
| 001 SC-002 | Profile `ci` fits a GitHub runner | Local | met | [cluster-ci 53196630513](https://github.com/whoisqen/ai-platform/actions/runs/53196630513) (`de47442`) created the cluster on `ubuntu-24.04`, built the changed images and delivered the commit; sizes are in the `ci` rows of [local-resources.md](../local-resources.md). |
| 001 SC-003 | No image is built during `make local` | Local | not met | [up.sh](../../scripts/local/up.sh) builds `local-model` for profiles other than `ci` when neither the registry nor Docker has it. |
| 001 SC-004 | Memory and disk recorded for every profile | Local | not met | [local-resources.md](../local-resources.md) says `local-lite` is not measured. |
| 001 SC-005 | OpenTofu module and adapter tests pass without a cloud account | Prod code | met | [infra 53206213908](https://github.com/whoisqen/ai-platform/actions/runs/53206213908) for the modules, [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) for the adapter, both on `7337ce3`. |
| 001 SC-006 | Adapter tests cover lack of capacity, repeated calls and restart | Prod code | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran [provider_test.go](../../apps/nebius-autoscaler/internal/provider/provider_test.go), which holds these cases. |
| 001 SC-007 | Cluster created within 2 hours in one run | Nebius | not measured | Needs Nebius; no report. |
| 001 SC-008 | CSI driver attaches a disk and moves it to another node | Nebius | not measured | Needs Nebius; no report. |
| 001 SC-009 | GPU server added and removed automatically | Nebius | not measured | Needs Nebius; no report. |
| 001 SC-010 | DeepSeek starts within 20 minutes and runs for a day | Nebius | not measured | Needs Nebius; no report. |

## 002 GitOps delivery

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 002 SC-001 | Rollback within 10 minutes | Local | not measured | [delivery.md](../delivery.md): the live measurement has not been run. |
| 002 SC-002 | A manual change is reverted within 5 minutes | Local | not measured | CI runs the drift test without a live cluster. |
| 002 SC-003 | All four image policy cases checked automatically | Local | met | [checks 52867198259](https://github.com/whoisqen/ai-platform/actions/runs/52867198259) (`d0812ef`) ran the signature and profile tests (they run only when policies or tools change); [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) (`7337ce3`) ran the [public image cases](../../policies/images/tests/public/kyverno-test.yaml). |
| 002 SC-004 | Pull request check within 20 minutes | Local | not met | The `checks` job of [checks 53202486581](https://github.com/whoisqen/ai-platform/actions/runs/53202486581) (`b266fd5`) took 20 min 18 s. |
| 002 SC-005 | `prod` manifests pass schemas and policies | Prod code | met | [manifests 53206214115](https://github.com/whoisqen/ai-platform/actions/runs/53206214115) on `7337ce3`. |
| 002 SC-006 | Protection of `main` is described in code | Prod code | met | [infra 53206213908](https://github.com/whoisqen/ai-platform/actions/runs/53206213908) tested [the GitHub module](../../infra/modules/github/tests/github.tftest.hcl). Applying it is not covered. |
| 002 SC-007 | Same applications are Synced on prod | Nebius | not measured | Needs Nebius; no report. |
| 002 SC-008 | Rollback on prod within 10 minutes | Nebius | not measured | Needs Nebius; no report. |

## 003 Identity and security

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 003 SC-001 | All forbidden group and service combinations checked automatically | Local | not measured | The checks against a running Keycloak are skipped in CI; only the module data is compared with the contract. |
| 003 SC-002 | OpenBao unseals within 2 minutes after a restart | Local | not measured | [threat-model.md](../threat-model.md): not measured in a cluster. |
| 003 SC-003 | A model pod opens no external address | Local | not measured | Only offline policy checks; live probes are skipped in CI. |
| 003 SC-004 | Keycloak, NetBird and KMS plans pass | Prod code | met | [infra 53206213908](https://github.com/whoisqen/ai-platform/actions/runs/53206213908) on `7337ce3`. |
| 003 SC-005 | Only VPN and the sign-in page are open from outside | Prod code | not measured | [infra 53206213908](https://github.com/whoisqen/ai-platform/actions/runs/53206213908) tests the [firewall rules](../../infra/modules/network/tests/network.tftest.hcl); no check covers every public endpoint, the sign-in page included. |
| 003 SC-006 | Internal addresses unreachable without VPN | Nebius | not measured | Needs Nebius; no report. |
| 003 SC-007 | Administrator signs in with Keycloak off | Nebius | not measured | Needs Nebius; no report. |

## 004 Observability and backup

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 004 SC-001 | An artificial failure raises an alert within 12 minutes | Local | not measured | Rules are tested on synthetic series only. |
| 004 SC-002 | A database is restored in a second cluster without losing control records | Local | not measured | The restore test in CI uses stub servers. |
| 004 SC-003 | Expired copies are deleted, valid ones stay | Local | not measured | The expiry checks need Docker and are skipped in CI. |
| 004 SC-004 | The control phrase is not found in logs and metrics | Local | not measured | Only offline configuration checks ran. |
| 004 SC-005 | Every alert has a runbook | Local | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran [alerts_test.py](../../observability/alerts/tests/alerts_test.py), which fails on a missing runbook. |
| 004 SC-006 | Datadog rules match Prometheus rules by name and threshold | Prod code | met | [infra 53206213908](https://github.com/whoisqen/ai-platform/actions/runs/53206213908) ran [datadog.tftest.hcl](../../infra/modules/datadog/tests/datadog.tftest.hcl). |
| 004 SC-007 | The same alerts arrive from Datadog | Nebius | not measured | Needs Nebius; no report. |
| 004 SC-008 | Copies appear in another region | Nebius | not measured | Needs Nebius; no report. |
| 004 SC-009 | After a test load every gateway dashboard panel returns data | Local | not measured | Panels were checked on synthetic series, not after a load on the demo cluster. |
| 004 SC-010 | A panel with a non-existent metric fails CI | Local | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran [dashboards_test.py](../../observability/dashboards/dashboards_test.py), which rejects metrics outside the recorded list. |

## 005 Model serving

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 005 SC-001 | Chat answers through the gateway with a small model | Local | not measured | No recorded live run. |
| 005 SC-002 | The fallback model answers within 5 seconds | Local | not measured | The fallback is tested on rendered configuration only. |
| 005 SC-003 | Four models share one imitated card | Local | met | The `fake-gpu` job of [checks 53199358106](https://github.com/whoisqen/ai-platform/actions/runs/53199358106) (`c96d901`) placed them on a throwaway cluster. |
| 005 SC-004 | 115 concurrent requests to the simulator without errors | Local | not measured | The burst test uses a stub server, not the simulator. |
| 005 SC-005 | vLLM manifests pass schema checks | Prod code | met | [manifests 53206214115](https://github.com/whoisqen/ai-platform/actions/runs/53206214115) on `7337ce3`. |
| 005 SC-006 | Model memory is at most 90 GiB per card | Prod code | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915): four models need 88 GiB. |
| 005 SC-007 | Quality at least 90% of Claude Sonnet on 100 tasks | Nebius | not measured | Needs Nebius; no report. |
| 005 SC-008 | 115 concurrent generations within SLO | Nebius | not measured | Needs Nebius; no report. |
| 005 SC-009 | 95% of hidden facts found at 100k, 200k and 400k tokens | Nebius | not measured | Needs Nebius; no report. |
| 005 SC-010 | First chat token within 1.5 s for 95% of requests | Nebius | not measured | Needs Nebius; no report. |
| 005 SC-011 | Report on speed and price per million tokens | Nebius | not measured | Needs Nebius; no report. |
| 005 SC-012 | All three routes answer, every DeepSeek request has an explicit mode | Local | not measured | Routes are tested on rendered configuration, not through a running gateway. |
| 005 SC-013 | With one replica stopped the other serves both modes | Local | not measured | No live run. |
| 005 SC-014 | Excluded and cross-department requests get no semantic cache hits | Local | not measured | The cache is disabled; only its configuration is tested. |
| 005 SC-015 | Report on hit rate, saved tokens and false hits | Local | not met | No report exists in the repository. |

## 006 GPU autoscaling

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 006 SC-001 | Simulator scales 0 to N to 0 without lost requests | Local | not measured | CI runs the scale script against a local stub. |
| 006 SC-002 | KWOK adds and removes nodes in a separate test | Local | not measured | No recorded run of the KWOK part. |
| 006 SC-003 | The form turns pools on and off at the given time | Local | not measured | Only offline rendering of the night shift. |
| 006 SC-004 | Schedule tested a year ahead | Prod code | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran [schedule_test.py](../../tests/scaling/schedule_test.py). |
| 006 SC-005 | Replica limits match the catalog | Prod code | not measured | Tests compare rendered limits with the catalog for DeepSeek and the local simulator only, not for every pool. |
| 006 SC-006 | Models ready by 08:00 for five working days | Nebius | not measured | Needs Nebius; no report. |
| 006 SC-007 | An empty server is removed within 15 minutes | Nebius | not measured | Needs Nebius; no report. |

## 007 Assistants and knowledge

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 007 SC-001 | No leaks on the two-department check set | Local | not measured | The offline run uses a fake index and models; the live part is skipped. |
| 007 SC-002 | A new document is found within 5 minutes | Local | not measured | No timed run. |
| 007 SC-003 | The agent cannot read the control secret or change the cluster | Local | not measured | The live checks are skipped in CI. |
| 007 SC-004 | 20 of 20 loops interrupted, at most 1 false stop per 100 tasks | Local | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran [loop_test.ts](../../tests/agent/loop_test.ts) on generated logs: both cases pass. |
| 007 SC-010 | All agent actions are logged and no planted secret is in the log or archive | Local | not measured | The database and archive part needs Docker and is skipped in CI. |
| 007 SC-005 | Connectors pass tests on recorded responses | Prod code | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran the [connector tests](../../apps/indexer/internal/connectors). |
| 007 SC-006 | The agent role has no forbidden rights | Prod code | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran [agent_role_test.py](../../tests/access/agent_role_test.py). |
| 007 SC-007 | 85% correct answers on 150 questions | Nebius | not measured | Needs Nebius; no report. |
| 007 SC-008 | No leaks on the full set of sources | Nebius | not measured | Needs Nebius; no report. |
| 007 SC-009 | Knowledge base answers within 10 s for 95% of requests | Nebius | not measured | Needs Nebius; no report. |

## 008 Model release

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 008 SC-001 | A degraded version fails the check | Local | not measured | [compare_test.py](../../scripts/models/compare_test.py) blocks constructed degraded result fixtures; no model version was run. |
| 008 SC-002 | Canary share between 8% and 12% | Local | not measured | The split is computed from rendered routes, not measured on a running gateway. |
| 008 SC-003 | Automatic rollback within 2 minutes | Local | not measured | No timed run. |
| 008 SC-004 | Thresholds and process are tested | Prod code | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran the release tests. |
| 008 SC-008 | No run without approval, after a new commit or for a fork | Prod code | not measured | [premerge_test.py](../../tests/release/premerge_test.py) uses a stubbed GitHub API and evaluation, not the simulator. |
| 008 SC-005 | A degraded real model gets no employee requests | Nebius | not measured | Needs Nebius; no report. |
| 008 SC-006 | Full release of a new Qwen version without downtime | Nebius | not measured | Needs Nebius; no report. |
| 008 SC-007 | The judge agrees with human grades on at least 90% of 50 answers | Nebius | not measured | Needs Nebius; no report. |

## 009 Load and recovery

| Criterion | Target | Group | Status | Evidence |
| --- | --- | --- | --- | --- |
| 009 SC-001 | The workday scenario passes with under 1% errors | Local | not measured | The scenario has run against a stub only. |
| 009 SC-002 | The cluster is deleted and restored, time recorded | Local | not met | [The disaster test](../../tests/disaster/README.md) cannot pass yet: the local profile has no backup application. |
| 009 SC-003 | An artificial overspend raises a notification | Local | not measured | Cost rules fire on synthetic series; delivery to a receiver is not exercised. |
| 009 SC-004 | A plan with another location and GPU type passes | Prod code | met | [infra 53206213908](https://github.com/whoisqen/ai-platform/actions/runs/53206213908) ran [relocation.tftest.hcl](../../infra/envs/prod/tests/relocation.tftest.hcl). |
| 009 SC-005 | The H200 catalog fits the card memory | Prod code | met | [checks 53206213915](https://github.com/whoisqen/ai-platform/actions/runs/53206213915) ran [gpu_types_test.py](../../tests/serving/gpu_types_test.py). |
| 009 SC-006 | Platform moved to another location within a working day | Nebius | not measured | Needs Nebius; no report. |
| 009 SC-007 | SLO met for a week of pilot | Nebius | not measured | Needs Nebius; no report. |
| 009 SC-008 | Monthly forecast at most $20,000 | Nebius | not measured | Needs Nebius; no report. |
