# Roll back a model release

## Automatic rollback during canary

The `model-rollback` workflow (`scripts/models/rollback.py`) checks the metrics every 15 seconds. When the new version breaks the error ratio or the latency limit, it:

1. switches off auto-sync of the `model-canary` application only;
2. deletes the `model-canary-traffic` route, so every conversation returns to the previous version;
3. opens a pull request that sets `canary.share` to 0 and `canaryHold` to false;
4. switches auto-sync on again after that pull request is merged.

Merge the pull request. Until then `model-canary` stays OutOfSync; do not sync it by hand.

## Manual rollback

```sh
kubectl -n argocd patch application model-canary --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
kubectl -n envoy-gateway-system delete aigatewayroute model-canary-traffic
```

Then open a pull request with `share: 0` in `apps/gateway/canary.yaml` and `canaryHold: false` in `clusters/local/apps/local-simulator.yaml`. After the merge, make Argo CD read the repository again. Sync must stay off until then, or the old revision brings the canary back:

```sh
kubectl -n argocd annotate application model-canary argocd.argoproj.io/refresh=hard --overwrite
kubectl -n argocd wait application model-canary --for=jsonpath='{.status.sync.status}'=Synced --timeout=5m
```

The wait is meaningful only after the refresh annotation has disappeared from the application. Then switch sync on:

```sh
kubectl -n argocd patch application model-canary --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
```

## A defect found after full rollout

Revert the release commit through a pull request. The previous version starts again from its weights in storage, so it is not instant.

## Check

`kubectl -n envoy-gateway-system get aigatewayroute` must not list `model-canary-traffic`.

None of these steps has been run on a live cluster.
