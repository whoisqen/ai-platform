# serving

Моделі: каталог, чарт, ваги та розклад.
Один файл каталогу описує одну модель.
Порядок частин промпту для кешу префікса: [prompt-order.md](prompt-order.md).

## Каталог local

| Запис | Сервер | `revision` | `sha256` |
| --- | --- | --- | --- |
| `local-chat` | llama.cpp, Qwen3.5-0.8B | ревізія репозиторію GGUF із `images/local-model` | сума `SHA256SUMS` з одним рядком для `Qwen3.5-0.8B-Q8_0.gguf` |
| `local-embedding` | llama.cpp, Qwen3-Embedding-0.6B | GGUF repository revision from `images/local-model` | checksum of a one-line `SHA256SUMS` for `Qwen3-Embedding-0.6B-Q8_0.gguf` |
| `local-simulator` | симулятор, вигадана модель `Demo-Chat-1B` | коміт тегу v1.1.0 `llm-d-inference-sim` | digest образу симулятора з `chart/values.yaml` |

Симулятор не має ваг, тому обидва поля фіксують його образ, а `license` є ліцензією самого симулятора. `local-chat` приймає лише текст: `mmproj` чарт не підключає. Список `catalog/licenses.yaml` має затвердити людина.

`local-embedding` is served today by `apps/indexer/chart`, not by a model release: no Argo CD application installs it through `serving/chart`.

## Prod catalog

| Record | Source repository | Pool | Replicas | Card |
| --- | --- | --- | --- | --- |
| `deepseek` | `deepseek-ai/DeepSeek-V4.1-Flash-1214` | `deepseek` | 0-4 | 8 x H200 |
| `qwen-shared` | `Qwen/Qwen4-35B-A3B-FP8` | `shared` | 1-4 | 1 x RTX PRO 6000 |
| `qwen-closed` | `Qwen/Qwen4-35B-A3B-FP8` | `closed` | 0-4 | 1 x RTX PRO 6000 |

The publisher's FP8 checkpoint of Qwen4-35B-A3B is used because the base weights (about 106 GiB) do not fit a 96 GB card. `replicas.min` equals the `always` value of `schedule.yaml`; scheduled starts of `deepseek` and `closed` come from the chart's cron triggers.

`revision` is the repository commit. `sha256` is the checksum of `weights/sums/<repository>.sha256`, which lists every file of the revision except `.gitattributes`, sorted by path. Sums of LFS files are `lfs.sha256` from the Hugging Face API; the API has no SHA-256 for small files, so they were downloaded at that revision, checked against the git `blobId` and hashed. No weights were downloaded.

vLLM flags were checked against the v0.36.0 sources only; no record has been started on a GPU. Not verified: `nvfp4` KV cache with Qwen4, DSpark and MTP speculative decoding, host memory limits for DeepSeek. `limits.videoFrames` is a sampling default. A `vllm` record with `image`, `video` or `audio` input must set `limits.images`, `limits.videos` or `limits.audioMB`; audio input allows one clip per request, and `limits.audioMB` becomes `VLLM_MAX_AUDIO_CLIP_FILESIZE_MB`. No record takes audio yet.

`reasoningParser` (`deepseek_v41` for `deepseek`, `qwen4` for `qwen-shared` and `qwen-closed`) splits reasoning from the answer and enables the `thinking_token_budget` that the gateway sends. `schedulingPolicy: priority` on all three records makes vLLM serve the lower request priority first. The pinned simulator exits on both flags, so only `vllm` servers get them.

`trustRemoteCode: true` on `qwen-shared` and `qwen-closed` makes the chart pass `--trust-remote-code`: the `qwen4` prompt encoder is Python code in the checkpoint, and vLLM does not answer chat requests without loading it (005 T050). That code runs inside the server that sees the prompts. The chart and the catalog check refuse the field for any other record name or engine, `extraArgs` cannot set the flag, and `catalog_test.py` pins the approved `revision` and `sha256`, so new checkpoint files need a new review. The `NetworkPolicy` of a model server allows no egress; it does not restrict what the server returns to callers. The exposure is described in the [threat model](../docs/threat-model.md).

`repetitionDetection` and `thinkingTokenBudget` are not server flags: vLLM 0.36.0 takes both only per request, so the gateway chart reads them from the record and sets them (005 T027). A model called past the gateway has neither. Repeat detection ends a generation with `finish_reason` `repetition`; how clients and Agent Router treat that value, and false stops on repetitive code or tables, are not verified.

The Service of a `vllm` server is headless (`clusterIP: None`): the gateway Backend resolves every ready replica, so conversation affinity can pick one. `llamacpp` and `simulator` keep a ClusterIP. Not verified: affinity across replicas, and DNS refresh when replicas are added, replaced or scaled to 0.

## Schedule and monthly cost

`schedule.yaml` sets DeepSeek replicas on workdays (Europe/Kyiv): one from 07:00, two from 09:30 (ready by 10:00), one from 17:00, zero from 19:00 and on weekends and holidays (start on request). `closed` and `code` run one replica 07:30-19:00; `shared` runs one always. A stopping replica finishes its in-flight answers for up to 15 minutes (`drainSeconds`): vLLM gets `--shutdown-timeout`, the pod gets `terminationGracePeriodSeconds` with a margin and a 10 second `preStop` delay. Draining of `llamacpp` and the simulator is not verified; no drain was run live.

Estimate from `prices.yaml` (on-demand, 21 workdays, 30-day month), budget $20,000:

| Pool | Calculation | USD per month |
| --- | --- | --- |
| `deepseek` | 19.5 h x 21 x 8 GPU x $5.40 | 17,690.40 |
| `closed`, `code` | 2 x 11.5 h x 21 x $1.80 | 869.40 |
| `shared` | 720 h x $1.80 | 1,296.00 |
| Total | | 19,855.80 |

It excludes taxes, disks, CPU nodes, network, object storage, replicas added by load, on-request and night-shift starts, drain and empty-node delay (about $300 per month for DeepSeek with 10 minutes per stop) and canary releases. The headroom is about $144: a 22-workday month (about $20,740) or the empty-node delay exceeds the budget.

The prod values of the chart are `chart/values-prod.yaml`, which enables autoscaling. A prod release takes `valueFiles: [values.yaml, ../catalog/prod/<name>.yaml, ../schedule.yaml, ../../apps/gateway/metrics.yaml, values-prod.yaml, ../warmup/prod/<name>.yaml]` and ignores `spec.replicas` of its Deployment. No prod Application in `clusters/prod` does this yet, so prod releases are not autoscaled or warmed with department prompts.

## Чарт

`chart/` розгортає один сервер моделі: `Deployment`, `Service` і `NetworkPolicy`. Один реліз на модель, запис каталогу передається файлом значень:

```sh
helm template <назва> serving/chart -f serving/catalog/tests/valid/example-chat.yaml
```

| `engine` | Образ | Аргументи з каталогу | Ваги |
| --- | --- | --- | --- |
| `vllm` | `vllm/vllm-openai:v0.36.0` | назва, `context.window`, `gpu.count`, частка пам'яті `gpu.memoryGiB / cardMemoryGiB`, KV cache format, output cap, media limits, speculative decoding, reasoning parser, scheduling policy | том, `/models` |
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

Суми ваг звіряє завдання з [`weights/`](weights/README.md). Под із томом ваг стартує лише з його позначкою (`initContainer` `check-weights`). A vLLM server becomes ready only after a control request, see [`warmup/`](warmup/README.md). У кластері `local` із цим чартом запускались симулятор і llama.cpp (образ `local-model` з вагами всередині); vLLM не запускався.

## Autoscaling

`autoscaling.enabled: true` (типово вимкнено) додає три речі:

- A KEDA `ScaledObject` bounded by `replicas.min` and `replicas.max` of the record. Load from Prometheus: `vllm:num_requests_waiting` (`waitingPerReplica` requests per replica), `vllm:num_requests_running` (`busyRatio` of `slotsPerReplica`, which is `--max-num-seqs`) and `vllm:kv_cache_usage_perc` (`kvCacheRatio`). When Prometheus is unreachable KEDA keeps the current count, and the schedule can still add a replica. Schedule: cron triggers, see below.
- headless Service `<name>-metrics`, щоб Prometheus збирав метрики з кожної репліки;
- дозвіл входу від Prometheus у `NetworkPolicy`.

The render fails for `llamacpp`, and for `replicas.min: 0` without scheduled starts. Prometheus must scrape every replica itself: the `platform/monitoring/prometheus` chart scrapes `local-simulator` through `<name>-metrics` and the prod vLLM servers through their headless `<name>` Service, whether autoscaling is on or not. In `local`, `make demo` checks the 1 to 3 to 1 scaling of the simulator.

The technical limit (006 FR-005) is `replicas.max`, and `catalog/schema.json` caps it at 4 per record. The chart itself does not check the cap.

### Schedule

Pass `schedule.yaml` as a values file (`valueFiles: [values.yaml, ../catalog/prod/<name>.yaml, ../schedule.yaml]`). The chart turns the steps of the record's pool into KEDA cron triggers and takes `minReplicaCount` from `replicas.min`, `always` and `canaryHold`.

- Cron cannot exclude dates, so a month with a weekday holiday lists its working days. The lists are right only up to `calendar.to`: extend the calendar before it ends.
- `cooldownSeconds` (30 minutes) delays only the step to zero. The last window of a pool that stops therefore closes at 18:30, and the replica leaves at 19:00 if idle, or 30 minutes after the last request.
- A schedule above `replicas.max` fails the render.
- A model with an entry in `apps/gateway/metrics.yaml` (`deepseek`) is also woken by requests counted at the gateway.
- Prometheus scrapes `deepseek`, `qwen-shared` and `qwen-closed` through their headless `<name>` Service (005 T024, not verified on a GPU cluster); the Prometheus peer stays in their Applications until autoscaling is enabled there, when the chart adds it too. For a model with cron triggers a missing series counts as zero: the schedule still scales it down, but load adds no replicas and a model started outside the schedule stops even while it answers. A model without a schedule keeps its current count instead.
- The HPA tolerance (10% by default) applies to the busy-slot threshold, so a replica is expected at about 77% of busy slots rather than 70%. Not measured.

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

## Layout

The model layer is split between two directories:

| Path | Content |
| --- | --- |
| `serving/catalog/<profile>/` | One file per model, validated by `catalog/schema.json` |
| `serving/chart/` | One model server per release, configured by a catalog entry |
| `serving/weights/` | Weight download and checksum verification |
| `serving/warmup/` | Control request that gates traffic to a vLLM pod |
| `serving/bench/` | Speed and cost measurements on one GPU |
| `serving/prices.yaml`, `serving/schedule.yaml` | GPU hour prices and working hours |
| `apps/gateway/` | The single entry point to the models: `chart/` and `routes.yaml`, see [its README](../apps/gateway/README.md) |
