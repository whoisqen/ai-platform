#!/usr/bin/env python3
"""Watches a canary and takes its traffic away when the metrics break; exit 0 promote, 1 rolled back, 2 error."""

import argparse
import base64
import http.client
import json
import math
import os
import pathlib
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import canary

CANARY_FILE = "apps/gateway/canary.yaml"
STABLE_APP_FILE = "clusters/local/apps/local-simulator.yaml"
INTERVAL = 15
# A garbled reply is transient; a plain ValueError is a wrong file in Git and must stop the script.
API_ERRORS = (OSError, KeyError, http.client.HTTPException, json.JSONDecodeError, UnicodeDecodeError)


def pull_request_files(read):
    """Share 0 and the released hold go into one pull request."""
    changes = {CANARY_FILE: (r"(?m)^(  share: )\d+$", r"\g<1>0"), STABLE_APP_FILE: (r"(?m)^(\s*canaryHold: )true$", r"\g<1>false")}
    files = {}
    for path, (pattern, replacement) in changes.items():
        files[path], count = re.subn(pattern, replacement, read(path))
        if count != 1:
            raise ValueError(f"{path}: expected exactly one line to change, found {count}")
    return files


def watch(sample, cluster, repository, clock=time.monotonic, sleep=time.sleep, interval=INTERVAL, iterations=None):
    """Returns the rollback reason, "promote", or None when the iterations run out."""
    started, done = clock(), 0
    while iterations is None or done < iterations:
        done += 1
        try:
            action, reason = canary.verdict(sample(), (clock() - started) / 3600)
        except (ValueError, *API_ERRORS) as error:
            print(f"rollback: metrics query failed: {type(error).__name__}", file=sys.stderr)
            action, reason = "wait", None
        if action == "promote":
            return "promote"
        if action == "rollback":
            roll_back(cluster, repository, reason, sleep, interval)
            return reason
        sleep(interval)
    return None


def retry(step, sleep, interval):
    """A rollback stopped halfway leaves the canary serving or its sync off, so API errors are retried."""
    while True:
        try:
            return step()
        except API_ERRORS as error:
            # The status tells a missing permission from an outage.
            print(f"rollback: API call failed: {type(error).__name__} {getattr(error, 'code', '')}", file=sys.stderr)
            sleep(interval)


def roll_back(cluster, repository, reason, sleep, interval):
    def until_done(step):
        return retry(step, sleep, interval)

    branch = f"release/rollback-{int(time.time())}"

    def propose():
        return repository.open_pull_request(branch, f"Roll back the canary: {reason}", pull_request_files(repository.read))

    # Sync goes off first, otherwise Argo CD would recreate the route at once.
    until_done(lambda: cluster.set_auto_sync(False))
    until_done(cluster.delete_canary_route)
    number = until_done(propose)
    while not repository.merged(number):
        sleep(interval)
    # Argo CD may still see the old share; sync goes on only when the cluster matches the merged revision.
    until_done(cluster.refresh)
    while not until_done(cluster.synced):
        sleep(interval)
    until_done(lambda: cluster.set_auto_sync(True))


def request(url, token, method="GET", body=None, content_type="application/json", context=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Accept": "application/json", "Content-Type": content_type}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=10, context=context) as response:
        return json.load(response)


class Cluster:
    ACCOUNT = pathlib.Path("/var/run/secrets/kubernetes.io/serviceaccount")
    API = "https://kubernetes.default.svc"

    def _call(self, path, method, body=None, content_type="application/json"):
        context = ssl.create_default_context(cafile=str(self.ACCOUNT / "ca.crt"))
        return request(self.API + path, (self.ACCOUNT / "token").read_text(), method, body, content_type, context)

    APPLICATION = "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/model-canary"
    REFRESH = "argocd.argoproj.io/refresh"

    def refresh(self):
        self._call(self.APPLICATION, "PATCH", {"metadata": {"annotations": {self.REFRESH: "hard"}}}, "application/merge-patch+json")

    def synced(self):
        app = self._call(self.APPLICATION, "GET")
        # Argo CD removes the annotation once it has read the repository again.
        return self.REFRESH not in app["metadata"].get("annotations", {}) and app["status"]["sync"]["status"] == "Synced"

    def get(self, path):
        return self._call(path, "GET")["items"]

    def set_auto_sync(self, enabled):
        policy = {"automated": {"prune": True, "selfHeal": True} if enabled else None}
        self._call(self.APPLICATION, "PATCH",
                   {"spec": {"syncPolicy": policy}}, "application/merge-patch+json")

    def delete_canary_route(self):
        try:
            self._call("/apis/aigateway.envoyproxy.io/v1beta1/namespaces/envoy-gateway-system/aigatewayroutes/model-canary-traffic", "DELETE")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise


class Repository:
    def __init__(self, name, token):
        self.base, self.token, self.owner = f"https://api.github.com/repos/{name}", token, name.split("/")[0]

    def _call(self, path, method="GET", body=None):
        return request(self.base + path, self.token, method, body)

    def read(self, path):
        content = base64.b64decode(self._call(f"/contents/{path}?ref=main")["content"])
        try:
            return content.decode()
        except UnicodeDecodeError:
            raise ValueError(f"{path}: not UTF-8") from None

    def open_pull_request(self, branch, title, files):
        """Safe to repeat with the same branch: whatever an earlier attempt did is kept."""
        head = self._call("/git/ref/heads/main")["object"]["sha"]
        try:
            self._call("/git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": head})
        except urllib.error.HTTPError as error:
            if error.code != 422:
                raise
        for path, text in files.items():
            current = self._call(f"/contents/{path}?ref={branch}")
            if base64.b64decode(current["content"]).decode() != text:
                self._call(f"/contents/{path}", "PUT", {"message": title, "branch": branch, "sha": current["sha"], "content": base64.b64encode(text.encode()).decode()})
        existing = self._call(f"/pulls?head={self.owner}:{branch}&state=all")
        if existing:
            return existing[0]["number"]
        return self._call("/pulls", "POST", {"title": title, "head": branch, "base": "main", "body": "Opened by the automatic canary rollback."})["number"]

    def merged(self, number):
        try:
            return bool(self._call(f"/pulls/{number}")["merged"])
        except API_ERRORS:
            return False


def query(prometheus, expression):
    """Returns the single value of an instant query, or None when there is no series."""
    url = f"{prometheus}/api/v1/query?" + urllib.parse.urlencode({"query": expression})
    result = request(url, None)["data"]["result"]
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if math.isnan(value) else value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prometheus", default="http://prometheus.monitoring.svc:9090")
    parser.add_argument("--repository", required=True, help="owner/name")
    parser.add_argument("--slo-ms", type=float, required=True)
    for name in ("requests", "error-ratio", "stable-error-ratio", "latency-ms"):
        parser.add_argument(f"--{name}-query", required=True)
    args = parser.parse_args()

    def sample():
        names = ("requests", "error_ratio", "stable_error_ratio", "latency_ms")
        return {**{n: query(args.prometheus, getattr(args, f"{n}_query")) for n in names}, "slo_ms": args.slo_ms}

    try:
        outcome = watch(sample, Cluster(), Repository(args.repository, os.environ["GITHUB_TOKEN"]))
    except (OSError, KeyError, ValueError) as error:
        print(f"rollback: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(outcome)
    return 0 if outcome == "promote" else 1


if __name__ == "__main__":
    sys.exit(main())
