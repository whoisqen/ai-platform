# Startup probe of a vLLM pod (006 T009): the pod gets traffic only after the control request succeeds.
import json
import sys
import urllib.request

# below the probe timeout in the chart
TIMEOUT = 280


def call(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    # loopback only: proxy variables must not apply
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=TIMEOUT) as response:
        return response.read()


def main(base, model):
    try:
        call(f"{base}/health")
        # the plain completion route needs no chat template
        answer = json.loads(call(f"{base}/v1/completions", {"model": model, "prompt": "Ready?", "max_tokens": 8}))
        tokens = answer["usage"]["completion_tokens"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"warm-up: {model}: {error!r}")
    if not tokens:
        sys.exit(f"warm-up: {model}: the control request returned no tokens")


if __name__ == "__main__":
    main(*sys.argv[1:])
