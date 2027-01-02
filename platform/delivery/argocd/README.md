# Argo CD

Розгортає платформу з Git (002, T008). Простір імен і реліз: `argocd`.

Чарт `argo/argo-cd` 10.20.14 (Argo CD v3.6.7), Redis 8.6.10, образи за digest, по одній репліці. Argo CD 3.6 тестується на Kubernetes 1.34–1.37; `local` ставить 1.37.

## Залежить від

- Cilium і DNS кластера.
- Git і репозиторії чартів поза кластером на порту 443.

## Встановлення

У `local` усе робить `scripts/local/up.sh`: ставить реліз із `values-local.yaml`, застосовує `network-policy.yaml`, відправляє поточний коміт гілкою `main` у локальне Git-сховище та застосовує `clusters/local/root.yaml`. `AIP_ROOT=0` пропускає останній крок, щоб додавати застосунки по одному. Порядок застосунків описано у [waves.md](waves.md).

CRD `applicationsets` більший за межу анотації клієнтського `kubectl apply`, тому маніфести застосовують `helm install` або `kubectl apply --server-side`. Для наступних синхронізацій CRD мають `ServerSideApply=true`. Пароль Redis створює Job `argocd-redis-secret-init` у самому кластері, ключ і сертифікат сервера створює `argocd-server`.

## Доступ

- The local `admin` account and Dex are off. `values-prod.yaml` signs users in through Keycloak (003, T015): client `argocd` of `infra/modules/keycloak/`, authorization code flow with PKCE, rights from the `groups` claim.
- `platform-admins` get `role:readonly`; nobody else gets anything. Rights to change something are granted for an hour, see [admin access](../../security/admin-access/README.md).
- Before the first login create `Secret` `argocd-oidc` in namespace `argocd` with key `clientSecret` (S3 in [secrets.md](../../../docs/secrets.md)) and the label `app.kubernetes.io/part-of: argocd`, without which Argo CD ignores it. External Secrets does not serve this namespace yet, so it is created by hand.
- `local` and `ci` have no sign-in: the local Keycloak address `http://localhost:8080` cannot be reached from a pod. Read the state with `kubectl -n argocd get applications`.
- There is no gateway route to `argocd-server` yet and no inbound connection is allowed, so the web interface cannot be opened in `prod` either. A login has not been run against a live Keycloak.

## Права

- `argocd-application-controller` має `ClusterRole` з повними правами: він створює будь-які ресурси платформи. Це свідоме відхилення від найменших прав.
- `argocd-server` лише читає перелічені ресурси і не бачить секретів інших просторів. Тому у вебінтерфейсі не працюють зміна й видалення живих ресурсів, запуск Job і перегляд Secret та власних ресурсів (CRD).
- ApplicationSet вимкнено нулем реплік, але чарт все одно створює його ServiceAccount і `Role` у просторі `argocd`.

## Обмеження

- Чарт не дає задати `enableServiceLinks: false`.
- Вразливості (перевірено 2026-12-28): в advisory Argo CD немає відкритих для v3.6.7. Для Redis CVE-2026-23479, CVE-2026-25243 і CVE-2026-23631 виправлені в 8.6.3, CVE-2025-46817, -46818 і -46819 у гілці 8.2, тобто до 8.6; advisory GitHub для частини з них не називає виправленої версії. Redis приймає з'єднання лише від трьох подів Argo CD.
- Репозиторій argo-helm має advisory [GHSA-jh6c-5r67-5fvr](https://github.com/argoproj/argo-helm/security/advisories/GHSA-jh6c-5r67-5fvr): ключ підпису чартів міг витекти, тому підпису чарта не довіряємо. Власні файли архіву звірено з тегом `argo-cd-10.20.14`, вкладений чарт redis-ha не звірявся (вимкнений і не рендериться). Увесь архів закріплено за sha256 у тесті.

## Мережа

Дозволено лише напрямки з `network-policy.yaml`. Порт 6443 не обмежений за адресою; 443 з `repo-server` відкритий лише до публічних адрес. `values-local.yaml` додатково відкриває `repo-server` порт 9418 локального Git-сховища `10.5.0.231`. Метрики для Prometheus не відкриті.

## Перевірка

Без кластера (потрібен доступ до репозиторію чарта): `mise exec -- tests/gitops/argocd_test.sh`.

Застосунки `local`, хвилі й мережевий напрямок до Git (потрібні `helm` із `mise.toml`, `jq`, `kubeconform`, `kyverno`, репозиторії чартів і PyPI для PyYAML):

```bash
mise exec -- make test-drift
```

The same script checks the Synced state and the revert of a manual change on a live cluster. Run `make test-drift` once to create its environment, set `KUBECONFIG`, then:

```bash
mise exec -- bash -c 'AIP_LIVE=1 PATH="$PWD/.local/venv-drift/bin:$PATH" tests/gitops/drift_test.sh'
```

The live part (`tests/gitops/drift_live.sh`) also pins `local-simulator` to one more replica with the KEDA pause annotation, checks that Argo CD keeps that count and stays `Synced`, and removes the annotation. It needs rights to annotate the `ScaledObject` and has only run against a stub `kubectl` (`tests/gitops/drift_live_test.py`), not on a cluster. Scaling is checked by `make demo`.

Наживо в `local` перевірено встановлення, синхронізацію всіх застосунків і повернення ручної зміни (`make demo`). Заборонні напрямки мережевих політик і межі ресурсів під тривалим навантаженням не перевірялись.
