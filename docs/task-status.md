# Task status

Every task still unticked in `specs/*/tasks.md`, audited against `main` at `7337ce3` on 2027-01-02. Update a line when its task changes, and remove it when the task is ticked.

Each line names the main thing still missing; a task that needs code may need a live run afterwards.

Total: 68. code: 26, live local cluster: 32, GPU or cloud: 5, human decision: 5.

009 T018 is not listed: it is ticked together with `docs/verification/summary.md`.

## 001-cluster-foundation

| Task | Needs | What is missing |
| --- | --- | --- |
| T041 | GPU or cloud | create the prod states on Nebius and measure the time; the timed apply script exists |

## 002-gitops-delivery

| Task | Needs | What is missing |
| --- | --- | --- |
| T004 | live local cluster | show that the gateway serves the *.localhost addresses and that browser and pods reach Keycloak at one address; only chart renders are checked |
| T014 | human decision | cluster-ci.yml runs on pull requests only, so no run on main exists; accept a named pull request run or add a run on main |
| T034 | GPU or cloud | deploy the applications to prod and record the state |

## 003-identity-security

| Task | Needs | What is missing |
| --- | --- | --- |
| T013 | live local cluster | deploy Keycloak and PostgreSQL and verify them with the backup role; Keycloak work belongs to another session |
| T016 | live local cluster | run the live direction probes of tests/network/policies_test.sh |
| T024 | code | Talos does not accept Keycloak tokens yet, no application applies admin-access, and the audit log is not collected |

## 004-observability-backup

| Task | Needs | What is missing |
| --- | --- | --- |
| T005 | live local cluster | show Prometheus and Grafana running with Keycloak sign-in |
| T006 | live local cluster | show Loki collecting the logs of a running local cluster |
| T009 | code | platform/monitoring/langfuse/ does not exist |
| T010 | code | only the log format exists: no collector, no S3 prefix, no 12-month rule |
| T018 | live local cluster | restore one copy of each kind in a second cluster; only the offline restore has run |
| T023 | GPU or cloud | the weekly Nebius restore cluster and the in-cluster restore job do not exist; restore-check.yml fails closed |
| T036 | live local cluster | run tests/observability/gateway_dashboard_test.sh with AIP_LIVE=1; only synthetic series have run |

## 005-model-serving

| Task | Needs | What is missing |
| --- | --- | --- |
| T008 | human decision | choose the embedding, reranker and speech models, then add their catalog records |
| T010 | code | tests/gateway/routing_test.py has no cancellation test |
| T011 | live local cluster | show the two gateway replicas and the queue and cache_salt behaviour running; only renders are checked |
| T019 | code | fair queue tests are missing; the 115-request test also needs a running gateway |
| T021 | code | no fair queue between departments is implemented; the approach is still open |
| T022 | live local cluster | verify that a conversation stays on one replica with two replicas running |
| T023 | code | only developer routes get a cache salt; departments on general and qwen-closed share the prefix cache |
| T024 | code | Prometheus does not scrape the vLLM servers, so the cache metrics and the alert have no data |
| T040 | GPU or cloud | verify chat_template_kwargs and reasoning_effort with DeepSeek on real vLLM |
| T041 | code | duplicated JSON keys in a request can still change the reasoning mode; open pull request 390 addresses it |
| T047 | code | the semantic router has no chart or pinned images and Qwen does not admit the cache gateway |
| T048 | code | the indexer emits no reindex event; invalidation is a manual revision change |
| T050 | GPU or cloud | verify the Qwen thinking switch with the pinned checkpoint and tokenizer |
| T053 | live local cluster | verify the concurrency limit and the priority on a running gateway and vLLM |

## 006-gpu-autoscaling

| Task | Needs | What is missing |
| --- | --- | --- |
| T005 | live local cluster | run the live probes of tests/network/scaling_test.sh |
| T014 | live local cluster | verify the switch with zero endpoints; no qwen-code pool exists in the catalog |
| T016 | live local cluster | run AIP_LIVE=1 make test-nodes on a cluster with KWOK |
| T017 | live local cluster | install the Cluster Autoscaler with the KWOK provider and see it scale |
| T018 | code | the Nebius adapter has no chart, published digest or ingress policy, and preemptible pools cannot be ordered |
| T021 | code | Argo Workflows has only values: no chart or application, and the Keycloak client requires PKCE that Argo does not send |
| T022 | live local cluster | submit the night shift form in a running Argo Workflows (needs 006 T021) |
| T023 | live local cluster | show marker pods keeping a pool on; today only the local simulator enables the trigger |

## 007-assistants-knowledge

| Task | Needs | What is missing |
| --- | --- | --- |
| T004 | code | tests/network/assistants_test.sh does not exist |
| T005 | code | several file limit rows are skipped as not enforced |
| T006 | live local cluster | show LibreChat and MongoDB with token refresh and refusal running; LibreChat in the local profile belongs to another session |
| T008 | live local cluster | verify the limits and history compaction in a running chat |
| T009 | code | the gateway file limit filter exists but no profile loads it |
| T010 | code | consent is not recorded per recording, and only some recordings are deleted |
| T012 | code | tests/observability/no_prompts_chat_test.py does not exist |
| T014 | live local cluster | show Qdrant running with one replica and API keys |
| T016 | code | priority of employee queries over indexing needs the gateway queue of 005 T021 |
| T017 | code | nothing in the chat sends files to the temporary index or purges it |
| T020 | live local cluster | show the employee token reaching the MCP server from a running chat |
| T022 | code | the morning check has no schedule and there is no chart for a second indexer |
| T026 | code | nothing records unanswered questions or delivers the digest; storing question text also needs a decision |
| T028 | live local cluster | show Neo4j running from platform/data/neo4j |
| T034 | live local cluster | deploy the infra MCP server and read a running cluster |
| T037 | live local cluster | run OpenCode against a running gateway and check two parallel subagents |
| T039 | human decision | create the GitHub App and decide where its key lives, then wire and verify it; tests use a fake API |
| T042 | human decision | decide how the OAuth callback identifies the employee and how the consent link reaches them |
| T043 | live local cluster | run make demo on a running cluster |
| T050 | code | the archive command exists, but nothing schedules it and there is no S3 lifecycle rule for audit/ |

## 008-model-release

| Task | Needs | What is missing |
| --- | --- | --- |
| T003 | live local cluster | run the live probes of tests/network/release_test.sh |
| T006 | live local cluster | run the model test workflow in Argo Workflows; no egress to a judge is defined yet |
| T008 | human decision | the report goes to the job summary of the models check; accept that or require a pull request comment |
| T010 | code | the prompt version is not switched per conversation |
| T011 | live local cluster | run the canary workflow in Argo Workflows; no command deploys a candidate yet |
| T014 | live local cluster | run the rollback workflow against a running Argo CD; release metrics are not scraped yet |
| T018 | live local cluster | record a real trace in Langfuse (needs 004 T009); tracing is off |
| T019 | live local cluster | send a real rating to Langfuse (needs 004 T009); feedback is off |
| T021 | code | the described path lacks a command that deploys a candidate |
| T028 | live local cluster | run the pre-merge task in a cluster against a real pull request |

## 009-load-recovery

| Task | Needs | What is missing |
| --- | --- | --- |
| T007 | live local cluster | run tests/disaster/full_test.sh: delete the cluster, keep S3 and restore |
| T019 | code | update specs/ and README.md once the measurements exist |
