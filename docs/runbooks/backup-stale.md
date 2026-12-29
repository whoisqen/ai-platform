# Застаріла копія

Алерт `backup.job_last_success`: понад 12 годин немає успішного запуску CronJob копії. Копії мають створюватися кожні 6 годин. Правило: [backup.yaml](../../observability/alerts/backup.yaml).

## Limits

The CronJobs exist in Git: `<database>-backup` (six-hourly), `-backup-daily` and `-backup-weekly` from [platform/data/postgres](../../platform/data/postgres/README.md) once a database is listed, and `openbao-backup` from [platform/data/backup](../../platform/data/backup/README.md). No backup CronJob is deployed in `local` yet: there is no application for `platform/data/backup` and no database is listed, so the alert is expected there without a `cronjob` label. The rule watches job success only, not the object in storage, and excludes the daily and weekly tiers. The commands below have not been run against a cluster with backups; restore verification (004 T023) does not exist yet.

## Два випадки

- **Є мітка `cronjob`**: CronJob існує (або існував щойно), але успіху понад 12 годин немає.
- **Мітки `cronjob` немає**: Prometheus не бачить жодного CronJob копії. Його не створено, видалено, перейменовано (у назві немає `backup`) або не працює kube-state-metrics. Якщо `get cronjobs -A` показує CronJob копії, шукати причину в назві чи kube-state-metrics, а не в самій копії.

## Діагностика

З кореня репозиторію. У `local`:

```bash
export KUBECONFIG="$PWD/.local/ai-platform-local/kubeconfig"
mise exec -- kubectl get cronjobs -A
```

Далі для CronJob із міток `namespace` і `cronjob`:

```bash
NS=<namespace>
CRONJOB=<cronjob>
mise exec -- kubectl -n "$NS" describe cronjob/"$CRONJOB"
mise exec -- kubectl -n "$NS" get jobs --sort-by=.metadata.creationTimestamp
mise exec -- kubectl -n "$NS" get events --sort-by=.lastTimestamp
mise exec -- kubectl -n "$NS" logs job/<job> --all-containers --tail=100
```

Перевірити: чи не стоїть `suspend: true`, чи доступна база й сховище, чи не заповнений диск, чи не відхилила мережева політика з'єднання.

## Дія

Після усунення причини запустити копію, не чекаючи розкладу:

```bash
JOB="$CRONJOB-manual-$(date +%s)"
mise exec -- kubectl -n "$NS" create job "$JOB" --from=cronjob/"$CRONJOB"
mise exec -- kubectl -n "$NS" wait --for=condition=complete job/"$JOB" --timeout=30m
```

Невдале завдання `wait` чекатиме всі 30 хвилин, тому в іншому терміналі (з тими самими `KUBECONFIG`, `NS`, `JOB`) дивитися:

```bash
mise exec -- kubectl -n "$NS" get job/"$JOB"
mise exec -- kubectl -n "$NS" logs job/"$JOB" --all-containers --tail=100
```

Якщо CronJob зник, повернути його з Git, а не створювати вручну. Наявні копії не видаляти: старі прибирає правило зберігання сховища.

## Копія OpenBao й ключ

Копія OpenBao без ключа розпечатування марна. Де лежить ключ prod, описано в рядку R6 [secrets.md](../secrets.md); копію й ключ тримають дві різні людини. Ключ не копіювати в задачі, журнали чи кластер перевірки.

## Закриття

Переконатися, що завдання завершилося успішно, а алерт зник: успіх ручного запуску може не оновити час останнього успіху CronJob (не перевірено), тоді алерт закриє наступний запуск за розкладом. Успішне завдання не доводить, що копію можна відновити: чинною вона є лише після перевірки відновлення.
