#!/usr/bin/env python3
"""Signs the employee in (authorization code with PKCE) and keeps a fresh access token in a directory."""

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def fetch(url, form=None):
    body = urllib.parse.urlencode(form).encode() if form else None
    with urllib.request.urlopen(url, body, timeout=30) as answer:
        return json.load(answer)


def receive_code(port, state, url, browser):
    received = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(path.query))
            valid = path.path == "/callback" and secrets.compare_digest(query.get("state", ""), state) and "code" in query
            if valid:
                received["code"] = query["code"]
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Signed in, close this tab.\n" if valid else b"Not a sign-in answer.\n")

    with HTTPServer(("127.0.0.1", port), Callback) as server:
        print("Open this address to sign in:", url, sep="\n", flush=True)
        if browser:
            webbrowser.open(url)
        while "code" not in received:
            server.handle_request()
    return received["code"]


# The agent reads the directory, so the file appears complete or not at all.
def save(directory, token):
    handle, name = tempfile.mkstemp(dir=directory)
    with os.fdopen(handle, "w") as file:
        file.write(token)
    # The relay and the agent run as other users; the directory itself must be private to its owner.
    os.chmod(name, 0o644)
    os.replace(name, Path(directory) / "token")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issuer", required=True, help="issuer URL of the realm")
    parser.add_argument("--token-dir", required=True, type=Path, help="AGENT_TOKEN_DIR of compose.yaml")
    parser.add_argument("--client", default="agent-api")
    parser.add_argument("--port", type=int, default=8765, help="port of the registered redirect address")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    endpoints = fetch(args.issuer.rstrip("/") + "/.well-known/openid-configuration")
    verifier, state = b64(secrets.token_bytes(48)), b64(secrets.token_bytes(24))
    redirect = f"http://127.0.0.1:{args.port}/callback"
    query = urllib.parse.urlencode({
        "client_id": args.client, "response_type": "code", "scope": "openid", "redirect_uri": redirect, "state": state,
        "code_challenge": b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256",
    })
    args.token_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    code = receive_code(args.port, state, f"{endpoints['authorization_endpoint']}?{query}", not args.no_browser)
    tokens = fetch(endpoints["token_endpoint"], {
        "grant_type": "authorization_code", "client_id": args.client, "code": code,
        "redirect_uri": redirect, "code_verifier": verifier,
    })
    try:
        while True:
            save(args.token_dir, tokens["access_token"])
            time.sleep(max(1, tokens["expires_in"] - 60))
            tokens = fetch(endpoints["token_endpoint"], {
                "grant_type": "refresh_token", "client_id": args.client, "refresh_token": tokens["refresh_token"],
            })
    except KeyboardInterrupt:
        pass
    except OSError as error:
        sys.exit(f"login: the session ended, sign in again: {error}")
    finally:
        (args.token_dir / "token").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
