# Cilium

Мережа кластера замість вбудованого CNI та kube-proxy. Ставиться першою, бо без неї вузли не переходять у Ready.

- Залежить від: вузлів Talos із вимкненими CNI та kube-proxy (`talos/<профіль>/cluster.yaml`), KubePrism на порту 7445.
- Встановлення: `scripts/local/up.sh`, реліз `cilium` у `kube-system`; in `prod` by hand, see the [bootstrap runbook](../../../docs/runbooks/prod-bootstrap.md).
- `prod` (`values-prod.yaml`): the gateway listens on the host network of the system nodes, port 443, so the agent also has `NET_BIND_SERVICE`. There is no load balancer: the gateway names resolve to the addresses of the system nodes, reachable through the VPN.
- Gateway API: увімкнено в `values.yaml`; у `local` `scripts/local/up.sh` додає `values-local.yaml`, який відкриває слухач на мережі вузлів. Профіль `ci` отримує CRD і сам контролер Gateway API, але без слухача на мережі вузла, опублікованого порту й правила DNS. CRD і їхні sha256: `files/gateway-api.sha256`; без них оператор вимикає контролер, а після встановлення CRD його треба перезапустити.
- Права з Gateway API: оператор у всіх просторах керує `Service` і `EndpointSlice` та пише `Secret` лише в `cilium-secrets`; оператор також має `get`, `list`, `watch` на `ConfigMap` усіх просторів; доступ агента й оператора до `Secret` усіх просторів не розширюється.
- Перевірка: `tests/cluster/local_test.sh`, без кластера `tests/gitops/ingress_test.sh`.

## Обмеження

- Агент і оператор працюють у мережі хоста, тому `NetworkPolicy` їх не обмежує. `network-policy.yaml` не містить правил, це не захист.
- Агент працює від root із переліченими у `values.yaml` capabilities: інакше він не може керувати eBPF. Це відхилення від правила «без root».
- Hubble та окремий DaemonSet Envoy вимкнені.
