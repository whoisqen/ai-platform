# Модель не готова

Алерт `scale.model_not_ready`: у робочий день з 07:50 до 19:00 (Europe/Kyiv) модель `deepseek`, `qwen-shared`, `qwen-closed` або `qwen-code` не має жодної готової репліки понад 5 хвилин чи не має Deployment, коли інші з цих моделей є. Правило: [models.yaml](../../observability/alerts/models.yaml).

## Чого ще немає

У репозиторії немає записів цих моделей у профілях, розкладу KEDA для пулів (006 T008), прогріву (006 T009), запасних маршрутів на шлюзі (005 T020, 006 T014) і Alertmanager. Тому алерт поки нікому не надходить, а команди нижче на кластері з цими моделями не перевірялися.

## Чи алерт справжній

- Свята взято зі [schedule.yaml](../../serving/schedule.yaml); список у правилі треба оновлювати разом із календарем.
- Назви Deployment дорівнюють назвам моделей за припущенням.
- Готовий под означає лише відповідь `/health`: прогрів ще не перевіряється, тому відсутність алерту не доводить, що модель прогріта.
- Якщо жодної з чотирьох моделей у кластері немає, алерт не спрацює.

## Діагностика

`KUBECONFIG` має вказувати на кластер із моделями. `NS` і `NAME` взяти з міток `namespace` і `service`; якщо мітки `namespace` немає, Deployment відсутній.

```bash
NS=<namespace>
NAME=<service>
mise exec -- kubectl -n "$NS" get deployment/"$NAME"
mise exec -- kubectl -n "$NS" get pods -l app.kubernetes.io/instance="$NAME" -o wide
mise exec -- kubectl -n "$NS" describe pods -l app.kubernetes.io/instance="$NAME"
mise exec -- kubectl -n "$NS" logs deployment/"$NAME" --all-containers --tail=100
mise exec -- kubectl -n "$NS" get events --sort-by=.lastTimestamp
```

## Дія

| Що видно | Що робити |
| --- | --- |
| Deployment немає | Перевірити, чи є запис моделі в Git і застосунок Argo CD; повернути з Git, не створювати вручну |
| `0/0` реплік | Розклад не підняв модель: перевірити `replicas` у записі каталогу й [schedule.yaml](../../serving/schedule.yaml) |
| Под `Pending` | Немає вузла з GPU: перевірити квоту й події вузлів, передати власнику інфраструктури |
| `check-weights` не завершується | Ваги не завантажені: [serving/weights](../../serving/weights/README.md) |
| Под перезапускається | Читати журнал контейнера `server`; якщо збій почався після зміни в Git, відкотити її через `git revert` |

Ручна зміна кількості реплік дозволена лише під час аварії: `mise exec -- kubectl -n "$NS" scale deployment/"$NAME" --replicas=1`. Argo CD або KEDA можуть її скасувати; зміну перенести в Git протягом доби.

## Закриття

Алерт закривається, коли з'являється готова репліка або закінчується робочий день. Записати причину й час готовності.
