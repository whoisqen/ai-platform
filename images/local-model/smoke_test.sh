#!/usr/bin/env bash
# Перевіряє образ local-model: smoke_test.sh <образ>; потрібні docker і python3.
set -euo pipefail

image=${1:?вкажіть образ}
docker image inspect "$image" >/dev/null
memory=${MEMORY_LIMIT:-3g}
chat=local-model-smoke-chat-$$
embed=local-model-smoke-embed-$$
trap 'docker rm -f "$chat" "$embed" >/dev/null 2>&1 || true' EXIT

start() {
  local name=$1
  shift
  docker run -d --name "$name" --memory "$memory" --memory-swap "$memory" \
    --read-only --tmpfs /tmp --cap-drop ALL -p 127.0.0.1::8080 "$image" "$@" >/dev/null
}

url() {
  echo "http://$(docker port "$1" 8080/tcp | head -n1)"
}

start "$chat"
start "$embed" --model /models/embedding.gguf --embedding --pooling last \
  --ctx-size 2048 --batch-size 2048 --ubatch-size 2048 --parallel 1 --cache-ram 0

uid=$(docker exec "$chat" id -u)
[ "$uid" -ne 0 ] || { echo "образ працює від root"; exit 1; }

python3 -I - "$(url "$chat")" "$(url "$embed")" <<'PY'
import base64, json, struct, sys, time, urllib.error, urllib.request, zlib

chat, embed = sys.argv[1:3]


def call(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response)


def wait(url):
    for _ in range(180):
        try:
            return call(url + "/health")
        except OSError:
            time.sleep(1)
    sys.exit(f"немає відповіді від {url}/health")


def red_png(size=256):
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = (b"\0" + b"\xff\0\0" * size) * size
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


wait(chat)
wait(embed)

picture = "data:image/png;base64," + base64.b64encode(red_png()).decode()
answer = call(chat + "/v1/chat/completions", {
    "temperature": 0, "seed": 1, "max_tokens": 64,
    "messages": [{"role": "user", "content": [
        {"type": "text", "text": "What color is this image? Answer with one word."},
        {"type": "image_url", "image_url": {"url": picture}},
    ]}],
})["choices"][0]["message"]["content"]
assert "red" in answer.lower(), f"зображення не розпізнано: {answer!r}"
print("OK зображення:", answer.strip())

choice = call(chat + "/v1/chat/completions", {
    "temperature": 0, "seed": 1, "max_tokens": 256,
    "messages": [{"role": "user", "content": "What is the weather in Lviv right now?"}],
    "tools": [{"type": "function", "function": {
        "name": "get_weather",
        "description": "Get the current weather in a city",
        "parameters": {"type": "object", "required": ["city"],
                       "properties": {"city": {"type": "string"}}},
    }}],
})["choices"][0]
calls = choice["message"].get("tool_calls") or []
assert calls, f"немає виклику інструмента: {choice['message']}"
function = calls[0]["function"]
assert function["name"] == "get_weather", function
assert "lviv" in json.loads(function["arguments"])["city"].lower(), function
print("OK інструмент:", function["name"], function["arguments"])

texts = ["Як повернути товар?", "Повернення товару триває 14 днів.", "Курс валют на сьогодні."]
vectors = [item["embedding"] for item in call(embed + "/v1/embeddings", {"input": texts})["data"]]
assert [len(v) for v in vectors] == [1024] * 3, [len(v) for v in vectors]
score = [sum(a * b for a, b in zip(vectors[0], v)) for v in vectors[1:]]
assert score[0] > score[1], f"близький текст не ближчий: {score}"
print("OK ембединги: 1024, схожість", [round(s, 3) for s in score])

# Імена, на які спирається observability/README.md.
names = ["llamacpp:requests_processing", "llamacpp:requests_deferred",
         "llamacpp:prompt_tokens_cached_total", "llamacpp:prompt_tokens_total"]
for process, url in (("чат", chat), ("ембединги", embed)):
    try:
        with urllib.request.urlopen(url + "/metrics", timeout=60) as response:
            text = response.read().decode()
    except urllib.error.HTTPError as error:
        sys.exit(f"{process}: /metrics відповідає {error.code}")
    values = dict(line.rsplit(" ", 1) for line in text.splitlines() if line and line[0] != "#")
    missing = [name for name in names if name not in values]
    assert not missing, f"{process}: у /metrics немає {missing}"
    assert float(values["llamacpp:prompt_tokens_total"]) > 0, f"{process}: токени не пораховано"
    print(f"OK метрики ({process})")
PY

for name in "$chat" "$embed"; do
  echo "$name $(docker exec "$name" sh -c 'echo peak=$(cat /sys/fs/cgroup/memory.peak); grep -E "^(anon|file) " /sys/fs/cgroup/memory.stat' | tr "\n" " ")"
done
