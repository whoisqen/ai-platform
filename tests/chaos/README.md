# Stopping components under load

`make test-chaos` runs the [workday load](../load/README.md) on the local cluster, deletes one pod of a component during the load and passes only if the pod set recovers and the load criteria are met. `make test-chaos-script` checks the script without a cluster.

The load variables of `tests/load/README.md` apply. `PHASES` is `P1,P4` by default.

| Variable | Default | Meaning |
| --- | --- | --- |
| `COMPONENT` | `gateway` | `gateway` or `model` |
| `MODEL` | required for `model` | catalog entry name of the model server |
| `STOP_AFTER` | `360 * TIME_SCALE` | seconds from the start of the load to the stop |
| `RECOVERY_SECONDS` | `300` | time for the pods to be ready again |

```bash
BASE_URL=https://chat.localhost:8443/v1 SSL_CERT_FILE=$PWD/.local/local-ca.crt \
  MODEL_AGENT=local-simulator MODEL_CHAT=local-simulator INLINE_ONLY=1 PROMPT_SCALE=0.1 make test-chaos
```

The component needs at least two ready pods, otherwise the test refuses to run. The gateway chart runs one Envoy replica today (005 T011 asks for two), so the gateway case of 009 US1.3 cannot pass yet. The script has not run against a live cluster.

The pod is deleted with its normal grace period. A crash without one is not covered.
