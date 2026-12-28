# Приклад застосунку

Показує склад сервісу в `platform/` і його підключення в `clusters/<профіль>/apps/`. Нового сервісу починають із копії цього каталогу. Роботи платформи не виконує: вебсервер busybox віддає одну сторінку.

## Залежить від

- Argo CD читає `clusters/local/apps/example.yaml` з локального Git-сховища.
- Мережева політика забороняє весь трафік. Helm включає `network-policy.yaml` через `templates/network-policy.yaml`.

## Перевірка

Без кластера: `mise exec -- tests/gitops/example_app_test.sh`.

Запуск пода й синхронізацію Argo CD ще не перевірено.
