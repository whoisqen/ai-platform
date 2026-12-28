# local-path-provisioner

StorageClass `local-path` за замовчуванням для профілю `local`: PVC отримує каталог на диску вузла.

- Залежить від: Cilium.
- Встановлення: `scripts/local/up.sh`, реліз `local-path` у `kube-system`, ресурси в `local-path-storage`.
- Перевірка: `tests/cluster/local_test.sh`.
- Дані лежать у `/var/local-path-provisioner` вузла і зникають разом із кластером (`scripts/local/down.sh`).
- Namespace має рівень PodSecurity `privileged`, бо допоміжні поди монтують hostPath. Сам provisioner працює без root.
- `network-policy.yaml` забороняє вхідні з'єднання й дозволяє вихідні лише до API-сервера.
