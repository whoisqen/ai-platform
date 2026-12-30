# Вузли prod

Конфігурація Talos 1.14.9 для Nebius: системні вузли (control plane і системні поди) та пули GPU. Нічого з цього не запускалося на справжньому Nebius.

| Файл | Що в ньому |
| --- | --- |
| `gpu-schematic.yaml` | розширення образу GPU для Image Factory |
| `all-nodes.yaml` | спільна файлова система ваг у `/var/mnt/weights` |
| `controlplane.yaml` | без вбудованого CNI та kube-proxy, поди на системних вузлах |
| `gpu-worker.yaml` | модулі NVIDIA, `providerID`, назва сервера, taint |
| `generate.sh` | збирає конфігурацію вузлів із цих файлів |

The pool name is the one from the model catalog (`shared`, `closed`, `code`, `deepseek`). `shared` and `shared-preemptible` also get `nvidia.com/device-plugin.config: shared`, which turns on time-slicing.

Перевірка без хмари: `./tests/cluster/talos_prod_test.sh`.

## Образи

| Вузли | Schematic ID | Installer |
| --- | --- | --- |
| системні, без розширень | `376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba` | digest у `generate.sh` |
| GPU | `7a0d3c7cf37e464c7b709f895e3bf758f8596a6ccf2b7fe89c4a95ed50e2845e` | digest у `generate.sh` |

ID schematic є sha256 файла `gpu-schematic.yaml`, тому в ньому немає коментарів. Версії розширень визначає версія Talos; для v1.14.9 це:

| Розширення | Версія | Digest |
| --- | --- | --- |
| `nvidia-open-gpu-kernel-modules-production` | `595.112.07-v1.14.9` | `sha256:2b6da2158946fe7215ba98446eda5c81283028b8631620367b1706a4562ff396` |
| `nvidia-container-toolkit-production` | `595.112.07-v1.19.1` | `sha256:68c9e2a1a813336866a10099b6dc5bed80f9af087886aff9459de6c762c48d42` |
| `nvidia-fabricmanager-production` | `595.112.07` | `sha256:3c173f3558c1fd0df1affb43a3a13f944a3c4e55edbb061a62128a1c5316b475` |

- Відкриті модулі ядра обрано тому, що вони підтримують Ada, Hopper і Blackwell, а для Blackwell (B300, RTX PRO 6000) потрібні саме вони.
- Fabric Manager потрібен для NVSwitch (H100, H200, B300 з 8 GPU). Чи не заважає він на L40S або сервері з 1 GPU і чи не керує NVSwitch гіпервізор, не перевірено.
- Оновлюючи Talos, змінити версію й обидва digest у `generate.sh` та цю таблицю.

Під час зміни Talos digest installer отримується так:

```bash
curl -sSIL -H 'Accept: application/vnd.oci.image.index.v1+json' \
  https://factory.talos.dev/v2/nocloud-installer/<schematic>/manifests/<версія>
```

## Завантаження образу в Nebius

Nebius приймає образ у режимі BIOS у форматі qcow2. Для GPU schematic перевірено образ `nocloud-amd64.raw.zst`: у нього GRUB у MBR і розділ BIOS. Сам `qcow2` і образ без розширень не завантажувалися й не перевірялися. Кроки повторюються для обох schematic, в тому самому регіоні, що й сервери.

```bash
curl -fL -o talos.qcow2 https://factory.talos.dev/image/<schematic>/v1.14.9/nocloud-amd64.qcow2
sha256sum talos.qcow2   # записати в приватному репозиторії
aws s3 cp talos.qcow2 s3://<бакет>/talos.qcow2 --endpoint-url https://storage.<регіон>.nebius.cloud
nebius compute image create --name <назва> --parent-id <проєкт> \
  --source-storage-bucket-name <бакет> --source-storage-object-name talos.qcow2
```

ID образу без розширень іде в `talos_image_id` середовища, ID образу GPU в `nebius.imageID` конфігурації autoscaler.

## Перший запуск

1. Згенерувати конфігурацію в каталог поза Git. Адреса кластера: перша адреса з `system_node_addresses`, бо балансувальника немає.

   ```bash
   ./talos/prod/generate.sh https://10.10.1.11:6443 .local/talos/prod shared:h200
   ```

2. Зберегти `secrets.yaml` разом з іншими кореневими ключами: без нього не можна додати вузол.
3. Застосувати стан `cluster` ([infra/envs](../../infra/envs/README.md)), передавши `TF_VAR_system_user_data="$(cat .local/talos/prod/controlplane.yaml)"`. Уся конфігурація разом із ключами потрапляє в зашифрований стан і в user data сервера.
4. Через VPN один раз запустити etcd на першому вузлі й отримати kubeconfig:

   ```bash
   export TALOSCONFIG=.local/talos/prod/talosconfig
   talosctl config endpoint 10.10.1.11 10.10.1.12 10.10.1.13
   talosctl config node 10.10.1.11
   talosctl bootstrap
   talosctl kubeconfig .local/talos/prod/kubeconfig
   ```

5. Встановити Cilium: до цього вузли не Ready. Далі [сховище](../../platform/data/storage/prod/README.md).
6. Конфігурацію пулів (`<пул>.yaml`) передати адаптеру як `machineConfigFile`. `${PROVIDER_ID}` і `${NODE_NAME}` у ній підставляє адаптер.

## Не перевірено

- Чи читає Talos (платформа `nocloud`) user data сервера Nebius.
- Назва диска `/dev/vda`.
- DNS і NTP: група безпеки вузлів пропускає назовні лише TCP 443 і UDP 123, а Talos за замовчуванням звертається до публічних DNS на порту 53.
- Монтування тому `weights` на справжньому сервері. Адаптер приєднує файлові системи з `nebius.filesystems` ([налаштування](../../apps/nebius-autoscaler/README.md)), `mountTag` має бути `weights`, як `tag` в `all-nodes.yaml`.
- Вузли реєструються в публічному `discovery.talos.dev` (типова поведінка Talos, дані зашифровані).
