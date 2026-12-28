# Cilium

Мережа кластера замість вбудованого CNI та kube-proxy. Ставиться першою, бо без неї вузли не переходять у Ready.

- Залежить від: вузлів Talos із вимкненими CNI та kube-proxy (`talos/<профіль>/cluster.yaml`), KubePrism на порту 7445.
- Встановлення: `scripts/local/up.sh`, реліз `cilium` у `kube-system`.
- Gateway API: увімкнено в `values.yaml`; у `local` `values-local.yaml` відкриває слухач на мережі вузлів (`scripts/local/up.sh` його ще не передає). CRD і їхні sha256: `files/gateway-api.sha256`; без них оператор вимикає контролер, а після встановлення CRD його треба перезапустити.
- Права з Gateway API: оператор у всіх просторах керує `Service` і `EndpointSlice` та пише `Secret` лише в `cilium-secrets`; доступ агента й оператора до `Secret` усіх просторів не розширюється.
- Перевірка: `tests/cluster/local_test.sh`, без кластера `tests/gitops/ingress_test.sh`.

## Обмеження

- Агент і оператор працюють у мережі хоста, тому `NetworkPolicy` їх не обмежує. `network-policy.yaml` не містить правил, це не захист.
- Агент працює від root із переліченими у `values.yaml` capabilities: інакше він не може керувати eBPF. Це відхилення від правила «без root».
- Hubble та окремий DaemonSet Envoy вимкнені.
