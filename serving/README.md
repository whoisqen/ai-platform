# serving

Моделі: каталог, чарт, ваги та розклад.
Один файл каталогу описує одну модель.

## Каталог local

| Запис | Сервер | `revision` | `sha256` |
| --- | --- | --- | --- |
| `local-chat` | llama.cpp, Qwen3.5-0.8B | ревізія репозиторію GGUF із `images/local-model` | сума `SHA256SUMS` з одним рядком для `Qwen3.5-0.8B-Q8_0.gguf` |
| `local-simulator` | симулятор, вигадана модель `Demo-Chat-1B` | коміт тегу v1.1.0 `llm-d-inference-sim` | digest образу симулятора з `chart/values.yaml` |

Симулятор не має ваг, тому обидва поля фіксують його образ, а `license` є ліцензією самого симулятора. `local-chat` приймає лише текст: `mmproj` чарт не підключає. Список `catalog/licenses.yaml` має затвердити людина.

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

Суми ваг звіряє завдання з [`weights/`](weights/README.md). Под із томом ваг стартує лише з його позначкою (`initContainer` `check-weights`). Контрольного запиту чарт ще не робить, тому под стає готовим лише за `/health`. У кластері `local` із цим чартом запускались симулятор і llama.cpp (образ `local-model` з вагами всередині); vLLM не запускався.

## Масштабування за чергою

`autoscaling.enabled: true` (типово вимкнено) додає три речі:

- `ScaledObject` KEDA з межами `replicas.min` і `replicas.max` запису. Тригер один: `vllm:num_requests_waiting` моделі з Prometheus, `autoscaling.waitingPerReplica` запитів на репліку. Розкладу ще немає.
- headless Service `<name>-metrics`, щоб Prometheus збирав метрики з кожної репліки;
- дозвіл входу від Prometheus у `NetworkPolicy`.

Для `llamacpp` і для `replicas.min: 0` рендер завершується помилкою. Prometheus має збирати `<name>-metrics` сам: чарт `platform/monitoring/prometheus` знаходить так лише `local-simulator`. У `local` масштабування 1→3→1 симулятора перевіряє `make demo`.

## Перевірка

```sh
mise exec -- make test-models
```

Ціль запускає `catalog_test.py` і `chart_test.py`; другому потрібен `helm` у `PATH`.
