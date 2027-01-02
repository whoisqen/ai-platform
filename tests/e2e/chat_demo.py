#!/usr/bin/env python3
"""Local demo step: sign in to LibreChat through Keycloak and search with the employee's own token.

Needs a running local cluster. It does not send a chat message: that is a manual step in the browser.
"""

import base64
import hashlib
import html.parser
import http.client
import http.cookiejar
import json
import os
import pathlib
import secrets
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/local"))
import demo_scenario as demo  # noqa: E402

CHAT = "https://assistant.localhost:8443"
ISSUER = "https://keycloak.localhost:8443/realms/platform"
REDIRECT = "/oauth/openid/callback"


class LoginForm(html.parser.HTMLParser):
    action = None

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if tag == "form" and attributes.get("id") == "kc-form-login":
            self.action = attributes.get("action")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Loopback(urllib.request.HTTPSHandler):
    """Connects every host to the published gateway port; the name still goes into TLS and the Host header."""

    def __init__(self, ca, port):
        super().__init__(context=ssl.create_default_context(cafile=ca))
        self.port = port

    def https_open(self, request):
        port, context = self.port, self._context

        class Connection(http.client.HTTPSConnection):
            def connect(self):
                raw = socket.create_connection(("127.0.0.1", port), self.timeout)
                self.sock = context.wrap_socket(raw, server_hostname=self.host)

        return self.do_open(Connection, request)


class Platform:
    def __init__(self, chat, issuer, client_secret, handlers=()):
        self.chat, self.issuer, self.client_secret, self.handlers = chat, issuer, client_secret, list(handlers)

    def browser(self):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect, urllib.request.HTTPCookieProcessor(jar), *self.handlers)
        return opener, jar

    @staticmethod
    def request(opener, url, fields=None):
        """Returns status, Location and body; redirects and error statuses are results."""
        data = urllib.parse.urlencode(fields).encode() if fields else None
        try:
            with opener.open(urllib.request.Request(url, data), timeout=60) as response:
                return response.status, response.headers.get("Location", ""), response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("Location", ""), error.read().decode()

    def login(self, opener, url, user, password):
        """Opens a page that leads to the login form, sends the password; returns the address of the callback."""
        for _ in range(5):
            status, location, body = self.request(opener, url)
            if status not in (302, 303):
                break
            url = urllib.parse.urljoin(url, location)
        form = LoginForm()
        form.feed(body)
        demo.check(form.action, f"no login form: status {status} at {url.split('?')[0]}")
        status, location, _ = self.request(opener, form.action, {"username": user, "password": password, "credentialId": ""})
        demo.check(status in (302, 303) and "code=" in location, f"{user}: Keycloak did not accept the password")
        return location

    def sign_in(self, user, password):
        """The whole way of an employee: LibreChat, Keycloak and back to a LibreChat session."""
        opener, jar = self.browser()
        status, _, _ = self.request(opener, self.chat + "/health")
        demo.check(status == 200, f"the chat answers {status} on /health")
        callback = self.login(opener, self.chat + "/oauth/openid", user, password)
        demo.check(callback.startswith(self.chat + REDIRECT), "Keycloak does not return to the chat")
        status, _, _ = self.request(opener, callback)
        demo.check(any(cookie.name == "refreshToken" for cookie in jar),
                   f"{user}: the chat opened no session, status {status}")

    def token(self, user, password):
        """An access token of the client chat, the one LibreChat passes to the search server."""
        opener, _ = self.browser()
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        oidc = self.issuer + "/protocol/openid-connect"
        query = urllib.parse.urlencode({
            "client_id": "chat", "response_type": "code", "scope": "openid", "state": secrets.token_urlsafe(8),
            "redirect_uri": self.chat + REDIRECT, "code_challenge": challenge, "code_challenge_method": "S256"})
        callback = self.login(opener, f"{oidc}/auth?{query}", user, password)
        code = urllib.parse.parse_qs(urllib.parse.urlsplit(callback).query)["code"][0]
        status, _, body = self.request(opener, oidc + "/token", {
            "grant_type": "authorization_code", "client_id": "chat", "client_secret": self.client_secret,
            "code": code, "code_verifier": verifier, "redirect_uri": self.chat + REDIRECT})
        demo.check(status == 200, f"{user}: no token, status {status}")
        return json.loads(body)["access_token"]


def output(*command, env=None):
    # stderr is left to the terminal; the command line holds no secret
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, encoding="utf-8", env=env).stdout.strip()


def main():
    cluster = os.environ.get("AIP_CLUSTER", "ai-platform-local")
    state = pathlib.Path(os.environ.get("AIP_DIR", ROOT / ".local" / cluster))
    kubectl = ["kubectl", "--kubeconfig", str(state / "kubeconfig")]

    def secret(namespace, name, key):
        value = output(*kubectl, "-n", namespace, "get", "secret", name, "-o", "jsonpath={.data." + key + "}")
        demo.check(value, f"secret {namespace}/{name} has no such key")
        return base64.b64decode(value).decode()

    ca = state / "local-ca.crt"
    ca.write_text(secret("ingress", "local-ca", r"ca\.crt"), encoding="utf-8")
    port = int(output("docker", "port", f"{cluster}-controlplane-1", "8443/tcp").splitlines()[0].rsplit(":", 1)[1])
    platform = Platform(CHAT, ISSUER, secret("librechat", "librechat", "oidc-client-secret"), [Loopback(str(ca), port)])

    def password(group):
        return output(str(ROOT / "scripts/local/bootstrap-secrets.sh"), "password", f"test-{group}")

    tokens = {}
    for group in ("support", "sales"):
        value = password(group)
        platform.sign_in(f"test-{group}", value)
        tokens[group] = platform.token(f"test-{group}", value)
        print(f"test-{group} signed in to {CHAT} through Keycloak")

    local = demo.free_port()
    forward = subprocess.Popen([*kubectl, "-n", "mcp", "port-forward", "svc/mcp-search", f"{local}:8080"],
                               stdout=subprocess.PIPE, encoding="utf-8")
    try:
        demo.check(forward.stdout.readline().startswith("Forwarding"), "cannot forward the port of mcp-search")
        questions = json.loads((demo.DATA / "questions/questions.json").read_text(encoding="utf-8"))
        demo.departments(f"http://127.0.0.1:{local}", tokens.get, questions)
    finally:
        forward.terminate()
        forward.wait(timeout=30)
    print(f"Open {CHAT} and ask an assistant a question to see the chat itself")
    print("PASS: chat demo")


if __name__ == "__main__":
    try:
        main()
    except (demo.DemoError, OSError, subprocess.SubprocessError) as error:
        print(f"chat_demo.py: {error}", file=sys.stderr)
        sys.exit(1)
