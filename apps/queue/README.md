# Fair queue

An HTTP proxy in front of the model gateway that shares model capacity fairly between departments (005 T021). It serves only `POST /v1/chat/completions`. There is no chart yet and the gateway does not send traffic through it.

## Behaviour

- The department comes only from a Keycloak token: RS256 signature against the JWKS, issuer, audience, `exp`, and the `groups` claim with the precedence of [metrics.yaml](../gateway/metrics.yaml). A bad token gets 401, a token without a department 403. The `Authorization` header is passed on unchanged and the gateway still decides who may call what.
- The pool comes from the body `model`. The body is passed on byte for byte. A body with a repeated or differently spelled `model` key is refused (400), so is an encoded one (415); an unknown model gets 404.
- Each pool runs a fixed number of requests; the rest wait. Departments take turns. Priority models (`code`) are served before all others, with turns between departments inside each class. Priority is strict: other requests can wait until `maxWait` while `code` requests keep coming.
- `modelConcurrency` caps one model inside a pool (the `reasoning` limit) without holding back the others.
- There are no per-employee quotas (FR-007).
- Streaming answers are flushed at once. A client that goes away leaves the queue, or has its request to the gateway cancelled.
- On SIGTERM the waiting requests get 503 and the running ones finish within `shutdownTimeout`.

| Refusal | Status |
| --- | --- |
| the queue of the department is full | 429 |
| the whole queue is full, `maxWait` passed, the body memory is used up, shutting down | 503 |
| the body is larger than `maxBodyBytes` | 413 |
| the gateway cannot be reached | 502 |

429 and 503 carry `Retry-After`.

## Configuration

`QUEUE_CONFIG` names a JSON file, read once at start; an unknown field or a wrong value stops the start.

| Field | Default | Meaning |
| --- | --- | --- |
| `upstream` | required | URL of the model gateway |
| `issuer`, `jwksUrl`, `audiences` | required | token check, as in [auth.yaml](../gateway/auth.yaml) |
| `pools` | required | `name`, `models`, `concurrency`, optional `modelConcurrency` |
| `priorityModels` | `["code"]` | served first |
| `departments` | as `metrics.yaml` | groups in order of precedence |
| `maxWaiting`, `maxWaitingPerDepartment` | 1024, 256 | bounds of the queue |
| `maxInFlightPerDepartment` | 0 (off) | running requests of one department in one pool |
| `maxWait` | `5m` | longest wait for a slot |
| `maxBodyBytes` | 209715200 | as `request.maxBodyBytes` of the gateway |
| `maxBufferedBytes` | 536870912 | all buffered bodies together, at least twice `maxBodyBytes` |
| `bodyTimeout` | `1m` | time to receive a body |
| `shutdownTimeout` | `1h` | time for running requests at shutdown |
| `listen`, `adminListen` | `:8080`, `:9090` | client port; `/healthz`, `/readyz` and `/metrics` |

```json
{
  "upstream": "http://models-gateway.example.test:8080",
  "issuer": "https://sso.example.test/realms/platform",
  "jwksUrl": "http://keycloak.keycloak.svc.cluster.local:8080/realms/platform/protocol/openid-connect/certs",
  "audiences": ["chat", "agent-api"],
  "pools": [
    {"name": "deepseek", "models": ["code", "reasoning"], "concurrency": 32, "modelConcurrency": {"reasoning": 16}},
    {"name": "qwen-shared", "models": ["general"], "concurrency": 64},
    {"name": "qwen-closed", "models": ["qwen-closed"], "concurrency": 16}
  ]
}
```

The numbers in this example are not measured.

## Metrics

`queue_waiting`, `queue_in_flight`, `queue_wait_seconds` (admitted requests) and `queue_rejected_total`, labelled by `pool` and `department`; the last one also by a fixed `reason`. No label, and no log line, holds a user, a token or a body.

## Limits

- Every replica has its own queue and capacity: with two replicas the pools run up to twice `concurrency`, and turns are kept per replica.
- A slot is held until the answer is sent, so a client that reads slowly keeps it.
- The proxy does not know that the gateway moved a request to a fallback model; it counts in the pool of the requested name.
- `/readyz` fails until the signing keys were fetched once, not on a later outage of Keycloak.

## Check

`go test -race ./...` in this directory, and `smoke_test.sh <image>` for a built image. Not verified: a live cluster, a real Keycloak token and the gateway behind the proxy.
