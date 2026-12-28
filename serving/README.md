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

Версії та digest записано в `chart/values.yaml`. Усі сервери слухають порт 8000.

- Том ваг: PVC `weights.claimName`, каталог `<name>/<revision>`, лише читання. Для ваг в образі `llamacpp` задають `weights.claimName: ""`.
- `extraArgs` доповнює аргументи, зокрема `--embedding` чи `--runner pooling` для ембедингів і реранкера. Прапорці, які задає чарт, заборонені.
- `cardMemoryGiB` (типово 96) змінюють для пулу з іншою карткою.
- Вхідний трафік заборонено, доки не задано `network.ingressFrom`; вихідний заборонено повністю.
- Межі CPU і пам'яті у `values.yaml` є припущеннями, вимірювань ще немає.

Чарт ще не перевіряє суми ваг і не робить контрольного запиту, тому под стає готовим лише за `/health`. Жоден із трьох образів із цим чартом у кластері не запускався.

## Перевірка

```sh
python3 -m venv .local/catalog-venv
.local/catalog-venv/bin/pip install --require-hashes -r serving/catalog/tests/requirements.txt
.local/catalog-venv/bin/python serving/catalog/tests/catalog_test.py
.local/catalog-venv/bin/python serving/catalog/tests/chart_test.py
```

`chart_test.py` потребує `helm` у `PATH` (`mise exec --`).
