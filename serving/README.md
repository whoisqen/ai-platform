# serving

Моделі: каталог, чарт, ваги та розклад.
Один файл каталогу описує одну модель.

## Чарт

`chart/` розгортає один сервер моделі: `Deployment`, `Service` і `NetworkPolicy`. Один реліз на модель, запис каталогу передається файлом значень:

```sh
helm template <назва> serving/chart -f serving/catalog/tests/valid/example-chat.yaml
```

| `engine` | Образ | Аргументи з каталогу | Ваги |
| --- | --- | --- | --- |
| `vllm` | `vllm/vllm-openai:v0.36.0` | назва, `context.window`, `gpu.count`, частка пам'яті `gpu.memoryGiB / cardMemoryGiB` | том, `/models` |
| `llamacpp` | `llama.cpp:server-v1.2.0` | назва, `context.window` на кожен слот | том, `llamacpp.modelPath`, або в образі |
| `simulator` | `llm-d-inference-sim:v1.1.0` | назва, `model`, `context.window` | немає |

Симулятор отримує `POD_IP`, тому KV-кеш і метрики `vllm:prefix_cache_*` вмикає окремий файл значень чарта: `extraArgs: ["--enable-kvcache"]`. Схема каталогу поля `extraArgs` не має. Типово кеш вимкнено: у v1.1.0 він вміщує 1024 блоки по 16 токенів, і довший запит (або сума одночасних) отримує 500. Розмір збільшує `--kv-cache-size`.

Версії та digest записано в `chart/values.yaml`. Усі сервери слухають порт 8000.

- Том ваг: PVC `weights.claimName`, каталог `<name>/<revision>`, лише читання. Для ваг в образі `llamacpp` задають `weights.claimName: ""`.
- `extraArgs` доповнює аргументи, зокрема `--embedding` чи `--runner pooling` для ембедингів і реранкера. Прапорці, які задає чарт, заборонені.
- `cardMemoryGiB` (типово 96) змінюють для пулу з іншою карткою.
- Вхідний трафік заборонено, доки не задано `network.ingressFrom`; вихідний заборонено повністю.
- Межі CPU і пам'яті у `values.yaml` є припущеннями, вимірювань ще немає.

Суми ваг звіряє завдання з [`weights/`](weights/README.md). Под із томом ваг стартує лише з його позначкою (`initContainer` `check-weights`). Контрольного запиту чарт ще не робить, тому под стає готовим лише за `/health`. Жоден із трьох образів із цим чартом у кластері не запускався.

## Перевірка

```sh
mise exec -- make test-models
```

Ціль запускає `catalog_test.py` і `chart_test.py`; другому потрібен `helm` у `PATH`.
