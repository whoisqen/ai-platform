# Сховище prod і stage

CSI-драйвер Nebius `csi-mounted-fs-path` 0.1.10: томи як каталоги на спільній файловій системі. Це офіційний чарт із `cr.eu-north1.nebius.cloud/mk8s/helm`; Nebius описує його лише для керованого Kubernetes.

## Залежить від

- Файлової системи ваг, приєднаної до сервера з mount tag `weights` (модулі `storage` і `nodes`).
- Тому `weights` у конфігурації Talos (`talos/prod/all-nodes.yaml`).
- Cilium: політика в `network-policy.yaml`.

Перед встановленням на кожному вузлі перевірити монтування. Без нього драйвер мовчки пише на локальний диск (`hostPath` має тип `DirectoryOrCreate`).

```bash
talosctl get volumestatus x-weights   # очікується ready
```

## Встановлення

```bash
helm dependency build platform/data/storage/prod
helm upgrade --install storage platform/data/storage/prod --namespace storage
kubectl apply -f platform/data/storage/prod/network-policy.yaml
```

Простір імен `storage` із дозволом на privileged створює сам чарт (`templates/namespace.yaml`), як його застосовує Argo CD. Для ручного `helm` простір імен треба створити заздалегідь і позначити для Helm:

```bash
kubectl create namespace storage
kubectl label namespace storage app.kubernetes.io/managed-by=Helm pod-security.kubernetes.io/enforce=privileged
kubectl annotate namespace storage meta.helm.sh/release-name=storage meta.helm.sh/release-namespace=storage
```

StorageClass: `csi-mounted-fs-path-sc`, не позначений типовим.

## Обмеження

- Блокових дисків немає. Драйвер дисків `compute.csi.nebius.com` вбудований лише в керований Kubernetes Nebius, публічного чарта для власного кластера не знайдено.
- Розмір у PVC не обмежується: усі томи ділять одну файлову систему з вагами моделей.
- Бази, яким потрібен власний диск, на такому сховищі не перевірені.

## Перевірка

Без кластера: `./tests/cluster/storage_prod_test.sh`.

Цей драйвер не закриває T042 і SC-008: вони вимагають перенесення диска, а дисків тут немає. На Nebius для нього можна перевірити лише RWX-том із подами на двох вузлах.
