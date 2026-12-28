# Мала модель із зображеннями й ембединги для local та ci; запуск описано в README.md.
# Ваги не залежать від архітектури, тому стадія одна для обох платформ.
FROM --platform=$BUILDPLATFORM scratch AS assets
# Qwen3.5-0.8B (Apache-2.0), GGUF від ggml-org, ревізія закріплена.
ADD --chmod=0444 --checksum=sha256:49738991d8d1441056f9048043a518bf61ff8c83bb51eed9b621358f7797da30 \
    https://huggingface.co/ggml-org/Qwen3.5-0.8B-GGUF/resolve/1c0b5292de5ccd62235595d1557c0d70d46c3d9d/Qwen3.5-0.8B-Q8_0.gguf /models/chat.gguf
ADD --chmod=0444 --checksum=sha256:6c956be1be0cedf25f0c0452c0ec3d084608a5207ffca064f28ced88ace4d84d \
    https://huggingface.co/ggml-org/Qwen3.5-0.8B-GGUF/resolve/1c0b5292de5ccd62235595d1557c0d70d46c3d9d/mmproj-Qwen3.5-0.8B-Q8_0.gguf /models/mmproj.gguf
# Qwen3-Embedding-0.6B (Apache-2.0), офіційний GGUF від Qwen.
ADD --chmod=0444 --checksum=sha256:06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439 \
    https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/370f27d7550e0def9b39c1f16d3fbaa13aa67728/Qwen3-Embedding-0.6B-Q8_0.gguf /models/embedding.gguf
ADD --chmod=0444 --checksum=sha256:bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a \
    https://huggingface.co/Qwen/Qwen3.5-0.8B/resolve/2fc06364715b967f1860aea9cf38778875588b17/LICENSE /licenses/qwen-apache-2.0.txt
ADD --chmod=0444 --checksum=sha256:94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d \
    https://raw.githubusercontent.com/ggml-org/llama.cpp/7b923e60af99239b876f33c192b736623ab573cf/LICENSE /licenses/llama.cpp-mit.txt

# llama.cpp v1.2.0, digest індексу (amd64 і arm64).
FROM ghcr.io/ggml-org/llama.cpp:server-v1.2.0@sha256:e3f7294ef852457f7eaebcd34bf021e26a5d3433d5f8f01183787debd3e109ca
COPY --from=assets /models/ /models/
COPY --from=assets /licenses/ /licenses/
USER 65534:65534
# Змінна, а не прапорець у CMD: /metrics лишається й тоді, коли аргументи замінено.
ENV LLAMA_ARG_ENDPOINT_METRICS=1
# За замовчуванням чат; для ембедингів аргументи замінюються повністю.
CMD ["--model", "/models/chat.gguf", "--mmproj", "/models/mmproj.gguf", "--alias", "local-chat", \
     "--jinja", "--reasoning", "off", "--ctx-size", "8192", "--parallel", "1", "--threads", "4", \
     "--image-max-tokens", "1024", "--cache-ram", "0", "--ctx-checkpoints", "4", "--no-ui", "--offline"]
