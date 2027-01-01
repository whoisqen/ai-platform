# Startup probe of a vLLM pod (006 T009): the pod gets traffic only after the control request and the cache warm-up succeed.
import json
import sys
import time
import urllib.request

# for the whole run, below the probe timeout in the chart
TIMEOUT = 280


def call(url, deadline, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    # loopback only: proxy variables must not apply
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=max(deadline - time.monotonic(), 1)) as response:
        return response.read()


def generate(url, deadline, body):
    if not json.loads(call(url, deadline, body))["usage"]["completion_tokens"]:
        raise ValueError("no tokens")


def chat(model, prompt):
    # the salt and the chat template switches must match the gateway, otherwise the cached prefix differs
    body = {"model": model, "max_tokens": 1,
            "messages": [{"role": "system", "content": prompt["system"]}, {"role": "user", "content": "Ready?"}]}
    if prompt.get("cacheSalt"):
        body["cache_salt"] = prompt["cacheSalt"]
    if prompt.get("chatTemplateKwargs"):
        body["chat_template_kwargs"] = prompt["chatTemplateKwargs"]
    return body


def main(base, model, prompts="[]"):
    deadline = time.monotonic() + TIMEOUT
    step = "the control request"
    try:
        call(f"{base}/health", deadline)
        # the plain completion route needs no chat template
        generate(f"{base}/v1/completions", deadline, {"model": model, "prompt": "Ready?", "max_tokens": 8})
        for number, prompt in enumerate(json.loads(prompts), 1):
            step = f"department prompt {number}"
            generate(f"{base}/v1/chat/completions", deadline, chat(model, prompt))
    except (OSError, ValueError, KeyError, TypeError) as error:
        # prompt texts are never printed
        sys.exit(f"warm-up: {model}: {step}: {type(error).__name__}: {getattr(error, 'code', '')}")


if __name__ == "__main__":
    main(*sys.argv[1:])
