# serving

Моделі: каталог, чарт, ваги та розклад.
Один файл каталогу описує одну модель.
Порядок частин промпту для кешу префікса: [prompt-order.md](prompt-order.md).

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
- `canaryHold` (008 T015, default `false`): set it on the release of the previous version while its successor is in canary and remove it after canary ends. It keeps at least one replica even when `replicas.min` is 0, and changes nothing else. A catalog update that keeps the same `name` is a rolling update of the same release and replaces the previous pods. The previous replica is kept only if the new version is installed under another name, as a separate release (008 T012, not implemented). Nothing sets the value yet (008 T011, T014).
- `cardMemoryGiB` (типово 96) змінюють для пулу з іншою карткою.
- Вхідний трафік заборонено, доки не задано `network.ingressFrom`; вихідний заборонено повністю.
- Межі CPU і пам'яті у `values.yaml` є припущеннями, вимірювань ще немає.

Суми ваг звіряє завдання з [`weights/`](weights/README.md). Под із томом ваг стартує лише з його позначкою (`initContainer` `check-weights`). Контрольного запиту чарт ще не робить, тому под стає готовим лише за `/health`. Жоден із трьох образів із цим чартом у кластері не запускався.

## Перевірка

```sh
mise exec -- make test-models
```

Ціль запускає `catalog_test.py` і `chart_test.py`; другому потрібен `helm` у `PATH`.

## Заміри на одній картці

`bench/` вимірює, як пакетна обробка, кеш префікса, довжина контексту й квантизація змінюють швидкість і ціну мільйона токенів (SC-011). Навантаження створює `vllm bench serve` із vLLM 0.36.0; власні лише `matrix.json` (випадки, моделі, ревізії), `run.py` (сервер і записи результатів) і `report.py` (перевірка записів і звіт).

У кожній осі змінюється один параметр. Квантизація порівнює float16 з AWQ тієї самої моделі Qwen2.5-1.5B-Instruct: T4 не має bfloat16 і FP8. Сервер перезапускається перед кожним випадком і слухає лише `127.0.0.1`.

Запускає людина: [`bench/colab.ipynb`](bench/colab.ipynb) відкривають у Google Colab, обирають T4 і задають ціну години картки. Типової ціни немає: у `prices.yaml` немає T4. Числа з T4 не описують швидкість карток prod.

```sh
make test-bench
```

Звіт складається з уже зібраних записів без GPU:

```sh
python3 serving/bench/report.py --results <каталог> --hour-price <ціна> --currency USD
```

Звіт не складається, якщо бракує випадку чи поля, є невдалі запити або кеш префікса не відповідає налаштуванню.
