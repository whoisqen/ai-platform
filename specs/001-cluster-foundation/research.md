# Research: Кластер, інфраструктура як код і власні образи

## Локальний кластер: Talos у Docker

**Decision**: Три вузли в контейнерах, CNI вимкнено, Cilium встановлюється скриптом.

**Rationale**: Та сама операційна система й мережа, що в prod.

**Alternatives considered**: kind простіший, але не перевіряє конфігурацію Talos. QEMU ближчий до справжніх серверів, але потребує KVM; це запасний варіант.

## Зв'язок із Nebius: externalgrpc

**Decision**: Окремий сервіс реалізує протокол externalgrpc.

**Rationale**: Не потрібно підтримувати власну збірку Cluster Autoscaler.

**Alternatives considered**: Керований Kubernetes від Nebius має готові групи вузлів, але прив'язує до провайдера. Це запасний варіант.

## Перевірка автомасштабування локально: KWOK

**Decision**: Вбудований провайдер KWOK створює й видаляє імітовані вузли.

**Rationale**: Перевіряє рішення autoscaler без хмари.

**Alternatives considered**: Контейнери на таких вузлах не працюють, тому адаптер Nebius тестується окремо.

## Підпис: Cosign без постійного ключа

**Decision**: Підпис прив'язаний до пайплайна в GitHub через OIDC.

**Rationale**: Немає ключа, який можна викрасти.

**Alternatives considered**: Постійний ключ потрібно зберігати й міняти.

## Перевірка структури: власний скрипт

**Decision**: `scripts/checks/structure.py` читає дерево з `docs/structure.md`.

**Rationale**: Готові лінтери структури потребують окремого опису правил, який дублював би `docs/structure.md`.

**Alternatives considered**: Конфігурація стороннього лінтера, яку довелося б синхронізувати з документом вручну.

## Cilium у Talos у Docker: перевірено в T009

Cilium 1.20.6 працює в Talos 1.14.8 у Docker без kube-proxy, QEMU не потрібен. Після T015 образ Talos вирівняно з `talosctl` на 1.14.9, `make test-cluster` пройшов. KubePrism `localhost:7445`, `cgroup.autoMount` вимкнено (`hostRoot=/sys/fs/cgroup`), capabilities задані явно без `SYS_MODULE`, Hubble й окремий Envoy вимкнені.

- `$patch: delete` для `KubeProxyConfig` не вимикає kube-proxy: потрібне `enabled: false`, і цей документ дозволений лише на control plane.
- Docker віддає вузлам DNS-сервери хоста, мертвий сервер затримує відповідь довше за тайм-аут Talos, тому `up.sh` передає лише ті, що відповідають.
- `talosctl cluster create` перевикористовує наявну мережу з мітками `talos.owned` і `talos.cluster.name`.
- `talosctl cluster destroy` в експерименті впав із `strconv.Atoi`, тому `down.sh` видаляє ресурси через Docker.
- Відхилення від правила `kubernetes.md`: агент Cilium і допоміжні поди local-path працюють від root.

## Неперевірене

- CSI-драйвер Nebius описаний лише для керованого Kubernetes провайдера.
- Запуск Talos на серверах Nebius.
- Передача конфігурації Talos через дані користувача сервера Nebius.
- Імітація провайдера в тестах OpenTofu не доводить: завантаження Talos через user data, сталі приватні адреси, справжні права IAM, блокування стану `use_lockfile`.
- Зони DNS у Nebius лише приватні: для публічних імен потрібен інший провайдер DNS.
- Вузької ролі IAM для створення серверів не знайдено: адаптеру, ймовірно, потрібна `editor` на проєкт.
- Як відкрити сторінку входу назовні, не визначено: балансувальника в схемі провайдера не знайдено.
- Адаптер не перевірено на справжньому Nebius: зміна `cloud_init_user_data` через `Update`, читання її Talos, межа 32768 байтів, унікальність назв серверів, поведінка `X-Idempotency-Key`, момент помилки про брак місць.

## Вибір змінених образів: власний скрипт

**Decision**: `scripts/ci/changed-images.py` порівнює коміти через `git diff` і повертає образи з Dockerfile.

**Rationale**: Без сторонньої дії в пайплайні з правом публікації; поведінку для нульової бази, видаленого каталогу й merge-base перевіряє тест.

**Alternatives considered**: Фільтр `paths` у GitHub Actions не дає списку образів для matrix; сторонні дії додають залежність у ланцюжку постачання.

## Prod у Nebius: висновки з T029–T032

- Для власного кластера доступний лише CSI `csi-mounted-fs-path` (RWX на спільній файловій системі, розмір PVC не обмежується). Блоковий `compute.csi.nebius.com` є тільки в керованому Kubernetes, тому T029 виконана частково, а SC-008 не закрито.
- Власні образи приймаються лише в режимі BIOS у форматах qcow2, raw, vmdk або vhd.
- Для GPU обрано відкриті модулі NVIDIA гілки production із Fabric Manager; файлова система ваг монтується через Talos `ExternalVolumeConfig` (virtiofs).
- До T041 вирішити: вихід вузлів дозволено лише на TCP 443 і UDP 123, а Talos за замовчуванням звертається до публічних DNS на 53 і до `discovery.talos.dev`.
- До T041: образи Kubernetes у конфігурації Talos закріплені за тегами, а не за digest (FR-004).

## Політики OpenTofu: Trivy з власною перевіркою Rego

**Decision**: Trivy перевіряє власною Rego-перевіркою обчислений стан із `tofu test -json -verbose`.

**Rationale**: Нового інструмента не треба. Звичайне сканування Terraform у Trivy не розгортає `for_each`, тому `ingress` і `egress` лишаються невідомими.

**Alternatives considered**: Conftest потребував би того самого JSON і додав би ще один інструмент.
