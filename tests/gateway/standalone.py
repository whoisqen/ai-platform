"""Runs the rendered gateway chart in Agent Router standalone mode (aigw run) with a fake model server; needs docker, openssl, helm."""

import base64
import http.client
import json
import os
import pathlib
import subprocess
import tempfile
import time

import yaml

import render as gateway

# Agent Router of platform/network/agent-router, with the Envoy Gateway and Envoy it embeds.
AIGW_VERSION = "v1.3.0"
AIGW_IMAGE = f"envoyproxy/ai-gateway-cli:{AIGW_VERSION}@sha256:efaa8b0bc8a3fd43131dbcadab98cb260bd17487a020f3ea0c5b6d9babb2522e"
PYTHON_IMAGE = "python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e"

# aigw has no option for its Envoy Gateway settings, so Lua is switched on by editing the template in the binary.
TEMPLATE = b"logging:\n  level:\n    default: error\nextensionApis:\n  enableBackend: true\n"
ENABLED = b"extensionApis:\n  enableBackend: true\n  enableLua: true\n"

# BackendTrafficPolicy is left out: aigw standalone does not start Envoy with it.
KINDS = {"GatewayClass", "Gateway", "AIGatewayRoute", "AIServiceBackend", "Backend", "ClientTrafficPolicy",
         "SecurityPolicy", "EnvoyExtensionPolicy"}


def docker(*args):
    result = subprocess.run(["docker", *args], capture_output=True, encoding="utf-8", check=False)
    if result.returncode:
        raise AssertionError(f"docker {args[0]}: {result.stderr}")
    return result.stdout.strip()


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def published(container, port):
    host, number = docker("port", container, f"{port}/tcp").split()[0].rsplit(":", 1)
    return host, int(number)


def request(address, method, path, body=None, headers=()):
    connection = http.client.HTTPConnection(*address, timeout=30)
    try:
        connection.request(method, path, body=body, headers=dict(headers))
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class Gateway:
    """The gateway under test; cleanup is registered on the test class."""

    def __init__(self, test):
        root = gateway.REPO / ".local"
        root.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=root)
        test.addClassCleanup(directory.cleanup)
        self.work = pathlib.Path(directory.name)
        self.work.chmod(0o755)
        self.key()
        name = f"aip-gateway-test-{os.getpid()}"
        docker("network", "create", name)
        test.addClassCleanup(subprocess.run, ["docker", "network", "rm", name], capture_output=True, check=False)
        upstream = self.start(test, f"{name}-model", name, 8000, ["-v", f"{self.work}:/work:ro", "-v",
                              f"{gateway.REPO / 'tests/gateway/fake_upstream.py'}:/fake.py:ro"],
                              PYTHON_IMAGE, "python", "-I", "/fake.py")
        self.events_address = published(upstream, 8000)
        address = docker("inspect", upstream, "--format", f'{{{{(index .NetworkSettings.Networks "{name}").IPAddress}}}}')
        self.configure(address)
        self.patch()
        proxy = self.start(test, f"{name}-gateway", name, 8080, ["-v", f"{self.work / 'app'}:/app:ro", "-v",
                           f"{self.work / 'config.yaml'}:/config.yaml:ro"], AIGW_IMAGE, "run", "/config.yaml")
        self.address = published(proxy, 8080)
        self.wait(proxy)

    def start(self, test, name, network, port, volumes, image, *command):
        test.addClassCleanup(subprocess.run, ["docker", "rm", "-f", name], capture_output=True, check=False)
        docker("run", "-d", "--name", name, "--network", network, "-p", f"127.0.0.1::{port}", *volumes, image, *command)
        return name

    def key(self):
        subprocess.run(["openssl", "genrsa", "-out", str(self.work / "key.pem"), "2048"], capture_output=True, check=True)
        modulus = subprocess.run(["openssl", "rsa", "-in", str(self.work / "key.pem"), "-noout", "-modulus"],
                                 capture_output=True, encoding="utf-8", check=True).stdout.strip().split("=")[1]
        jwk = {"kty": "RSA", "kid": "test", "alg": "RS256", "use": "sig", "n": encode(bytes.fromhex(modulus)), "e": "AQAB"}
        (self.work / "jwks.json").write_text(json.dumps({"keys": [jwk]}))
        (self.work / "jwks.json").chmod(0o644)

    def configure(self, upstream):
        docs = [doc for doc in gateway.render() if doc["kind"] in KINDS]
        for doc in docs:
            doc["metadata"]["namespace"] = "default"
            if doc["kind"] == "Gateway":
                doc["spec"].pop("infrastructure")
                doc["metadata"].pop("annotations")
            if doc["kind"] == "Backend":
                doc["spec"]["endpoints"] = [{"ip": {"address": upstream, "port": 8000}}]
            if doc["kind"] == "SecurityPolicy":
                (provider,) = doc["spec"]["jwt"]["providers"]
                self.issuer = provider["issuer"]
                provider["remoteJWKS"]["uri"] = f"http://{upstream}:8000/jwks"
        (self.work / "config.yaml").write_text(yaml.safe_dump_all(docs))
        (self.work / "config.yaml").chmod(0o644)

    def patch(self):
        container = docker("create", AIGW_IMAGE)
        try:
            docker("cp", f"{container}:/app", str(self.work / "app"))
        finally:
            docker("rm", container)
        binary = (self.work / "app").read_bytes()
        if binary.count(TEMPLATE) != 1:
            raise AssertionError("aigw: the Envoy Gateway settings template has changed")
        padding = b"#" * (len(TEMPLATE) - len(ENABLED) - 1) + b"\n"
        (self.work / "app").write_bytes(binary.replace(TEMPLATE, ENABLED + padding))
        (self.work / "app").chmod(0o755)

    def token(self, groups):
        header = encode(json.dumps({"alg": "RS256", "kid": "test"}).encode())
        claims = {"iss": self.issuer, "aud": "chat", "exp": int(time.time()) + 600, "groups": groups}
        signed = f"{header}.{encode(json.dumps(claims).encode())}"
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(self.work / "key.pem")],
                                   input=signed.encode(), capture_output=True, check=True).stdout
        return f"{signed}.{encode(signature)}"

    def headers(self, groups, extra=()):
        headers = {"Content-Type": "application/json", **dict(extra)}
        if groups is not None:
            headers["Authorization"] = f"Bearer {self.token(groups)}"
        return headers

    def post(self, model, groups, headers=(), prompt="hi", **fields):
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], **fields}
        return request(self.address, "POST", gateway.CHAT, json.dumps(body), self.headers(groups, headers))

    def sent(self, model, groups, headers=(), **fields):
        """The body the model server received."""
        status, data = self.post(model, groups, headers, **fields)
        if status != 200:
            raise AssertionError(f"{model} {groups}: {status} {data[:300]}")
        return json.loads(json.loads(data)["choices"][0]["message"]["content"])

    def events(self):
        return [tuple(event) for event in json.loads(request(self.events_address, "GET", "/events")[1])]

    def wait(self, proxy):
        last = None
        for _ in range(90):
            try:
                last = self.post("general", ["support"])
                if last[0] == 200:
                    return
            except (OSError, http.client.HTTPException) as error:
                last = error
            time.sleep(1)
        raise AssertionError(f"gateway did not start: {last}\n{docker('logs', '--tail', '40', proxy)}")
