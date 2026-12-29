# Додавання моделі

Модель описується одним записом `serving/catalog/<профіль>/<назва>.yaml` (`local` або `prod`). Поля й правила: [schema.json](../../serving/catalog/schema.json) і [контракт каталогу](../../specs/005-model-serving/contracts/model-catalog.md).

## Чого ще немає

- `serving/catalog/licenses.yaml`: без цього списку кожен запис відхиляється з помилкою `license не зі списку`.
- Записів моделей у `serving/catalog/prod/` і `serving/catalog/local/` та їхніх наборів у `clusters/` (005 T008).
- Застосунків Argo CD для моделей і маршрутів шлюзу (`apps/gateway/`, 005 T013): після злиття запису модель сама не розгортається й клієнтам не доступна.
- PVC `model-weights` і запуску завдання ваг у кластері. Жоден образ чарту в кластері не запускався.

## Порядок

1. Вибрати ревізію ваг (40 символів SHA коміту) і скласти `SHA256SUMS` у форматі виводу `sha256sum`. `sha256` запису є сумою самого файлу `SHA256SUMS`.
2. Перевірити ліцензію моделі. Ідентифікатор має бути в `serving/catalog/licenses.yaml`; якщо списку чи ідентифікатора немає, їх додає окремий pull request зі схваленням власника.
3. Створити файл запису. `name` дорівнює назві файлу. Приклад із вигаданими значеннями: [example-chat.yaml](../../serving/catalog/tests/valid/example-chat.yaml).
4. Для пулу `shared` сума `gpu.memoryGiB` усіх моделей не перевищує 90 ГіБ. Для інших пулів це межа для кожної моделі.
5. Якщо задано `fallback`, цей запис має бути в тому самому профілі.
6. Перевірити з кореня репозиторію:

   ```sh
   mise exec -- make test-models
   RECORD=serving/catalog/<профіль>/<назва>.yaml
   mise exec -- helm template <назва> serving/chart -f "$RECORD"
   mise exec -- helm template <назва> serving/weights -f "$RECORD" --set sourceRepo=<організація>/<назва> --set-file sums=<шлях>/SHA256SUMS
   ```

   Чарт моделі типово забороняє весь вхідний трафік: дозволені джерела задає `network.ingressFrom`. Симулятору ваги не потрібні, тому третя команда для нього зайва.
7. Відкрити pull request. Перевірка [models](../../.github/workflows/models.yml) перевіряє ліцензію, схему та пам'ять карток.

Ваги завантажує окреме завдання: [serving/weights](../../serving/weights/README.md). Під моделі стартує лише з позначкою перевірених ваг.

## Нова назва моделі для алертів

Алерт [scale.model_not_ready](model-not-ready.md) знає лише `deepseek`, `qwen-shared`, `qwen-closed` і `qwen-code`. Модель, яка працює за розкладом під іншою назвою, треба додати в [правило](../../observability/alerts/models.yaml) та монітор [Datadog](../../infra/modules/datadog/main.tf).

## Відкат

Скасувати коміт із записом через `git revert` і pull request. Ваги на томі лишаються; їх прибирає людина.
