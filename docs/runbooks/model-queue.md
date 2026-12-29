# Model request queue (`model.waiting`)

The alert means that requests have been waiting for a free model replica for more than 30 seconds.

1. Check the replica count and the autoscaling state: `kubectl -n models get deployment,scaledobject,hpa`.
2. If there are already `replicas.max` replicas, the load exceeds the limit of the catalog entry (`serving/catalog/`).
3. If there are fewer replicas than the limit, check the `ScaledObject` events and that Prometheus is reachable from the `keda` namespace.

The alert closes by itself when the queue has been empty for more than 30 seconds. Notifications are not sent anywhere yet: there is no Alertmanager in the local demo.
