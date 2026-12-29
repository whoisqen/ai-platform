# Оновлення Talos і Kubernetes

Оновлення `prod` виконує людина через VPN. Вузли змінюються **по одному**: системних три, і etcd витримує відсутність лише одного з них. Нічого з цього не запускалося на справжньому Nebius.

Адреси, ключі й знімки etcd не комітяться та не копіюються в issue, pull request чи журнали CI.

## Підготовка

1. Прочитати примітки випуску Talos і таблицю сумісності з Kubernetes. Переходити не більше ніж на одну мінорну версію за раз. Перевірити, чи підтримує нову версію Kubernetes встановлений Cilium.
2. Pull request із новими версіями:
   - `mise.toml` і `mise.lock` (`talosctl`, `kubectl`);
   - `talos/prod/generate.sh`: `talos_version` і digest обох installer (як отримати, див. [talos/prod](../../talos/prod/README.md));
   - таблиця розширень у `talos/prod/README.md`.
3. Узгодити вікно: реплік сервісів і баз немає, тому під час переїзду подів буде простій.
4. Задати доступ (ключі з `.local/talos/prod/` або сховища кореневих ключів):

   ```bash
   export TALOSCONFIG=.local/talos/prod/talosconfig KUBECONFIG=.local/talos/prod/kubeconfig
   talosctl config endpoint <адреси системних вузлів>
   ```

5. Перевірити стан і зняти копію etcd. Знімок містить усі секрети кластера: зберігати його лише разом із кореневими ключами.

   ```bash
   talosctl health -n <перший вузол>
   talosctl etcd members -n <перший вузол>
   talosctl etcd snapshot .local/talos/prod/etcd-$(date +%F).db -n <перший вузол>
   kubectl get nodes
   kubectl get pdb -A
   ```

Якщо кластер уже нездоровий, оновлення не починати.

## Talos

`--image` вказувати завжди: типовий образ `talosctl` це `metal-installer`, а вузли `prod` використовують `nocloud-installer`. Повне посилання з тегом і digest узяти з `talos/prod/generate.sh`: `system_image` для системних вузлів, `gpu_image` для вузлів GPU.

### Системні вузли

Для кожного вузла окремо, наступний лише після успішної перевірки попереднього:

```bash
talosctl upgrade -n <вузол> --image <system_image>
talosctl version -n <вузол>
talosctl health -n <вузол>
talosctl etcd members -n <вузол>
kubectl get nodes
kubectl get pods -A --field-selector=status.phase!=Running,status.phase!=Succeeded
```

Далі можна йти, лише коли вузол `Ready` з новою версією, в etcd три учасники, а поди запущені.

`upgrade` сам виконує cordon і drain. Якщо drain не завершується, знайти причину (`kubectl get pdb -A`: база з однією копією може забороняти витіснення) і виправити її. `--drain=false` не використовувати без розуміння, які поди будуть убиті.

### Вузли GPU

Вони мають інший schematic, а створює їх Cluster Autoscaler.

1. Завантажити в Nebius новий образ GPU ([talos/prod](../../talos/prod/README.md), «Завантаження образу в Nebius»).
2. Згенерувати конфігурацію пулів тим самим `generate.sh` з наявним `secrets.yaml`.
3. У приватній конфігурації оновити `nebius.imageID` і `machineConfigFile` адаптера, щоб нові вузли створювалися вже оновленими.
4. Наявні вузли оновити по одному: `talosctl upgrade -n <вузол> --image <gpu_image>`, потім перевірити, що вузол `Ready` і кластер знову бачить його GPU.

### Нові системні вузли

`apply` не перестворює наявні диски й не змінює user data вузлів. Щоб нові вузли отримали нову версію: завантажити образ без розширень, оновити `talos_image_id` у приватній конфігурації та секрет `SYSTEM_USER_DATA` в обох середовищах GitHub вмістом нового `controlplane.yaml`.

## Kubernetes

Окремо від Talos і після того, як усі вузли оновлені. `upgrade-k8s` сам проходить control plane і kubelet усіх вузлів по черзі, тому запускається один раз, з одним вузлом у `-n`. Версію задавати явно через `--to`: типова залежить від версії `talosctl`.

```bash
talosctl upgrade-k8s -n <перший вузол> --to <версія> --dry-run
talosctl upgrade-k8s -n <перший вузол> --to <версія> --with-docs=false --with-examples=false
kubectl get nodes
talosctl health -n <перший вузол>
```

`generate.sh` не фіксує версію Kubernetes. Перед створенням нових вузлів перевірити `image` компонентів у згенерованій конфігурації: вона має збігатися з версією кластера.

## Відкат

- Talos: `talosctl rollback -n <вузол>` повертає попереднє встановлення на цьому вузлі. Потім вернути версії в Git.
- Kubernetes: повторити `upgrade-k8s` із попередньою патч-версією. Повернення на попередню мінорну версію Kubernetes не підтримує: тоді відновлення зі знімка etcd.
- Вузол не повертається: інші не чіпати. Відновлення кластера з копій описує етап 009.

## Після оновлення

- Усі застосунки Argo CD мають стан Synced і Healthy.
- Видалити локальний знімок etcd, коли він більше не потрібен.
- Ручні зміни, зроблені під час оновлення, перенести в Git протягом доби.

## Не перевірено

Жодна команда не виконувалася на кластері `prod`; перевірено лише, що команди й прапорці є в `talosctl` 1.14.9. Не перевірено: тривалість, поведінку drain із базами, оновлення вузлів GPU, чи перечитує адаптер нові `imageID` і `machineConfigFile` без перезапуску, відкат і відновлення зі знімка etcd.
