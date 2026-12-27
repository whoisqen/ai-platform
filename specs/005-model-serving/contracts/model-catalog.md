# Запис каталогу моделей

```yaml
name: qwen-shared
model: Qwen4-35B-A3B
revision: "<коміт ваг>"
sha256: "<контрольна сума>"
license: "<ідентифікатор SPDX>"
engine: vllm
pool: shared
replicas: {min: 1, max: 4}
context: {window: 256000, output: 32000, compactAt: 205000}
cache: {format: nvfp4, offload: false}
limits: {images: 50, videos: 1, videoFrames: 128, audioMB: 100}
gpu: {count: 1, memoryGiB: 70}
inputs: [text, image, video]
fallback: qwen-code
groups: [support, sales, marketing, product]
```

| Поле | Правило |
| --- | --- |
| `name` | Унікальна назва, її бачить шлюз |
| `revision`, `sha256` | Обов'язкові; гілка замість коміту не приймається. `sha256` є сумою файлу `SHA256SUMS` |
| `license` | Лише зі списку `serving/catalog/licenses.yaml` |
| `engine` | `vllm`, `llamacpp` або `simulator` |
| `pool` | `shared`, `closed`, `code` або `deepseek` |
| `context` | `window` не більше за максимум моделі, `output` менше за `window`, бо входить у нього. Для ембедингів і реранкера `output` не вказують |
| `gpu.memoryGiB` | Сума на картці не більша за 90 ГіБ |
| `fallback` | Інший запис каталогу. Шлюз робить не більше одного переходу, тому взаємна заміна дозволена. Перевіряється група основного запису, ключ кешу відділу зберігається. Нічна підміна пулу не рахується переходом |
| `groups` | Групи з контракту етапу 003 |

## Вікна моделей

| Запис | Вікно | Резерв | Стиснення історії |
| --- | --- | --- | --- |
| `deepseek` | 512 000 | 64 000 | 410 000 |
| `qwen-code` | 512 000 | 32 000 | 410 000 |
| `qwen-shared`, `qwen-closed` | 256 000 | 32 000 | 205 000 |
| Ембединги, реранкер | 8 000 | немає | немає |
