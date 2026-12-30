# Kyverno

Перевіряє кожен под під час створення за політиками з `policies/` (002, T020). The only rule installed so far is `policies/gateway/` (application `gateway-admission`). Простір імен і реліз: `kyverno`.

Чарт `kyverno/kyverno` 3.10.0 (Kyverno v1.20.0, як `kyverno` у `mise.toml`), образи з `ghcr.io` за digest, по одній репліці. Типовий реєстр чарта `reg.kyverno.io` не входить до дозволених у `policies/images/public-images.yaml`.

Працює лише `admission-controller`. Контролери `background`, `cleanup` і `reports` вимкнено: політики тільки перевіряють поди й образи. Тому звітів про порушення та фонового сканування немає, а вже запущені поди повторно не перевіряються.

## Залежить від

- API-сервера Kubernetes і DNS кластера.
- `ghcr.io` і Sigstore на порту 443 для перевірки підписів власних образів.
- Argo CD: `clusters/<профіль>/apps/kyverno.yaml`. Політики з `policies/` цей чарт не встановлює.

## Встановлення

Частина CRD більша за межу анотації клієнтського `kubectl apply`, тому маніфести застосовують `helm install` або `kubectl apply --server-side`, а Argo CD має `ServerSideApply=true`. Спочатку Kyverno і CRD, потім політики.

Перевірку старих `ClusterPolicy` і міграцію CRD вимкнено, бо встановлення нове. Перед оновленням версії чарта треба перевірити, чи потрібна `crds.migration`.

## Видалення

CRD політик мають `helm.sh/resource-policy: keep`. CRD звітів, `updaterequests` і `globalcontextentries` з `kyverno.io` можуть видалятися разом із релізом.

`helm uninstall` запускає Job `kyverno-scale-to-zero` і `kyverno-rm-webhooks`. Якщо вебхуки лишилися без подів Kyverno, нові поди не створюються. Тоді їх видаляють вручну:

```bash
kubectl delete validatingwebhookconfigurations,mutatingwebhookconfigurations -l webhook.kyverno.io/managed-by=kyverno
```

Мітку звірено з кодом v1.20.0. Чи виконає ці Job Argo CD під час видалення застосунку, не перевірено.

## Права

`ServiceAccount` один: `kyverno-admission-controller`, його ж використовують Job видалення.

На весь кластер (`ClusterRole`):

- створення, зміна й видалення `ValidatingWebhookConfiguration`, `MutatingWebhookConfiguration` та admission-політик Kubernetes. Це фактично контроль над прийняттям будь-яких ресурсів;
- повне керування політиками `policies.kyverno.io` (крім `deletingpolicies`), `updaterequests`, `globalcontextentries` та звітами; читання й статуси старих політик;
- читання ConfigMap, просторів імен, ролей і прив'язок, CRD; створення `events`, `leases` і `subjectaccessreviews`;
- стандартна роль `view` (прив'язка чарта): читання більшості ресурсів без Secret.

У просторі `kyverno` (`Role`): читання й зміна Secret і ServiceAccount (сертифікати вебхука), leases, Deployment.

Права Kyverno не додаються до стандартних ролей `admin` і `view`. Чарт створює `ClusterRole` з назвами `kyverno:rbac:*`, але ні до чого їх не прив'язує.

## Поза перевіркою

Вебхуки не охоплюють простори `kube-system` і `kyverno`, інакше відмова Kyverno заблокувала б мережу кластера та його власний перезапуск. Образи в цих просторах політики не перевіряють, тому право створювати там поди треба обмежувати окремо. Фільтри чарта для `kube-public` і `kube-node-lease` прибрано. Лишився типовий `excludeGroups: system:nodes`: запити від вузлів (kubelet, зокрема mirror-поди) можуть не перевірятися. Чи діють `resourceFilters` і `excludeGroups` на CEL-політики, не перевірено.

Коли Kyverno недоступний, нові поди в інших просторах не створюються, а запущені працюють далі (`failurePolicy: Fail` у політиках).

## Мережа

Дозволено лише напрямки з `network-policy.yaml`. Порти 9443 і 6443 не обмежені за адресою. Порт 443 відкритий лише до публічних адрес. In `local` and `ci` port 5000 of the registry `10.5.0.230` is also open (`values-local.yaml`, `values-ci.yaml`, 002 T023). Метрики на порту 8000 припускають Prometheus у просторі `monitoring` з міткою `app.kubernetes.io/name: prometheus`.

## Обмеження

- Межі ресурсів не вимірювалися.
- Чарт не дає задати `enableServiceLinks: false`.
- Підтримку Kubernetes 1.37 (його ставить `local`) у Kyverno 1.20 не підтверджено.
- Вразливості повністю не перевірено: частина записів GitHub advisory `kyverno/kyverno` не має верхньої межі версії, тому формально охоплює v1.20.0.

## Перевірка

Без кластера (потрібні репозиторій чарта, PyPI і схеми Kubernetes): `mise exec -- tests/gitops/kyverno_test.sh`.

Встановлення, реєстрацію вебхуків, відмову подам, перевірку підписів через мережеву політику, межі ресурсів і видалення на живому кластері не перевірено.

## Exceptions

System pods that cannot meet the pod policies are listed in `clusters/<profile>/policies.yaml` (003, T028). Kyverno reads a `PolicyException` only from namespace `kyverno`, so whoever can write there can switch a policy off. Image and secret policies have no exception.

| Exception | Profiles | Policies | Limited to |
| --- | --- | --- | --- |
| `cilium` | `local`, `ci`, `prod` | non-root, privileges, limits | namespace `kube-system`, the two Cilium accounts and images |
| `local-path-helper` | `local`, `ci`, `prod` | non-root, privileges, limits | helper pods of the provisioner: its account, pinned image, volume directory; not privileged |
| `datadog-node-agent` | `prod` | non-root, privileges | agent image and three host paths; all other privilege rules still apply |
| `csi-mounted-fs-path` | `prod` | non-root, privileges, limits | namespace `storage`, the driver label and images, no host namespaces |

Only `policies/gateway/` is applied (application `gateway-admission`); no Application applies the other policies or the exceptions yet. Open before they are enabled:

- The CSI chart could not be rendered here (its registry is not reachable), so its exception rests on `values.yaml` of the chart and the network policy; compare it with the real pods.
- The Datadog cluster agent does not set `runAsNonRoot` and has no exception: it would be rejected.
- The GPU Operator creates its own privileged pods, which no exception covers.

Checks: `make test-policies` and `make test-policy-exceptions`.
