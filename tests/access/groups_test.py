#!/usr/bin/env python3
"""Login and denial checks per group (003, contracts/groups.md); AIP_LIVE=1 also uses a running Keycloak."""

import base64
import hashlib
import hmac
import html.parser
import json
import os
import pathlib
import random
import re
import secrets
import struct
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "specs/003-identity-security/contracts/groups.md"
ACCESS = ROOT / "infra/modules/keycloak/access.json"
ACCESS_TOKEN_SECONDS = 15 * 60
LIVE = os.environ.get("AIP_LIVE") == "1"


def contract_matrix():
    """Returns service -> set of groups, derived from the table in the contract."""
    rows = {}
    for line in CONTRACT.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        if len(cells) == 5 and cells[0].startswith("`"):
            rows[cells[0].strip("`")] = cells[1:]
    admins = {group for group, cells in rows.items() if cells[2].startswith("так")}
    return {
        # "як у відділі" gives nothing of its own: the department group grants the chat.
        "chat": {g for g, c in rows.items() if c[0] != "як у відділі"},
        "agent-api": {g for g, c in rows.items() if c[1] == "так"},
        "argocd": admins,
        "grafana": admins,
        "night-shift": admins | {g for g, c in rows.items() if "Нічна зміна" in c[2]},
        # cluster login is for administrators; every employee connects to the VPN
        "kubectl": admins,
        "netbird": set(rows),
    }


def contract_groups():
    return set(re.findall(r"^\| `([a-z-]+)` \|", CONTRACT.read_text(encoding="utf-8"), re.M))


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class Rejected(Exception):
    pass


def verify(token, keys, issuer, audience, now=None):
    """The reference resource server: signature, issuer, audience and lifetime."""
    try:
        head, body, signature = token.split(".")
        header = json.loads(unb64url(head))
        claims = json.loads(unb64url(body))
        key = keys[header["kid"]]
    except (ValueError, KeyError) as error:
        raise Rejected("malformed token or unknown key") from error
    if header.get("alg") != "RS256":
        raise Rejected("unexpected algorithm")
    modulus, exponent = key
    size = (modulus.bit_length() + 7) // 8
    digest = SHA256_PREFIX + hashlib.sha256(f"{head}.{body}".encode()).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    decrypted = pow(int.from_bytes(unb64url(signature), "big"), exponent, modulus)
    if not hmac.compare_digest(decrypted.to_bytes(size, "big"), expected):
        raise Rejected("bad signature")
    if claims.get("iss") != issuer:
        raise Rejected("wrong issuer")
    audiences = claims.get("aud", [])
    if audience not in ([audiences] if isinstance(audiences, str) else audiences):
        raise Rejected("wrong audience")
    if claims.get("exp", 0) <= (time.time() if now is None else now):
        raise Rejected("expired")
    return claims


def allowed(claims, service, matrix):
    return bool(set(claims.get("groups", [])) & set(matrix[service]))


def _prime(bits):
    while True:
        number = random.SystemRandom().getrandbits(bits) | (1 << (bits - 1)) | 1
        if any(number % p == 0 for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)):
            continue
        d, r = number - 1, 0
        while d % 2 == 0:
            d, r = d // 2, r + 1
        for base in (2, 325, 9375, 28178, 450775, 9780504, 1795265022):
            x = pow(base, d, number)
            if x in (0, 1, number - 1):
                continue
            for _ in range(r - 1):
                x = x * x % number
                if x == number - 1:
                    break
            else:
                break
        else:
            return number


class ContractTest(unittest.TestCase):
    def test_access_data_of_the_module_matches_the_contract(self):
        self.assertTrue(ACCESS.is_file(), f"{ACCESS.relative_to(ROOT)} is missing")
        data = json.loads(ACCESS.read_text(encoding="utf-8"))
        self.assertEqual(set(data["groups"]), contract_groups())
        self.assertEqual(
            {service: set(groups) for service, groups in data["services"].items()}, contract_matrix()
        )

    def test_nobody_without_a_group_and_closed_services_stay_closed(self):
        matrix = contract_matrix()
        for service in matrix:
            self.assertFalse(allowed({}, service, matrix), service)
            self.assertFalse(allowed({"groups": []}, service, matrix), service)
        for service in ("argocd", "grafana", "agent-api", "kubectl"):
            self.assertFalse(allowed({"groups": ["support"]}, service, matrix), service)
        self.assertTrue(allowed({"groups": ["gpu-operators"]}, "night-shift", matrix))
        self.assertFalse(allowed({"groups": ["gpu-operators"]}, "argocd", matrix))
        self.assertTrue(allowed({"groups": ["gpu-operators", "support"]}, "chat", matrix))


class VerifierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p, q = _prime(512), _prime(512)
        cls.modulus, cls.private = p * q, pow(65537, -1, (p - 1) * (q - 1))
        cls.keys = {"k": (cls.modulus, 65537)}

    def token(self, **changes):
        claims = {"iss": "issuer", "aud": "chat", "exp": 2000, "groups": ["hr"]} | changes
        signed = ".".join(b64url(json.dumps(part).encode()) for part in ({"alg": "RS256", "kid": "k"}, claims))
        size = (self.modulus.bit_length() + 7) // 8
        digest = SHA256_PREFIX + hashlib.sha256(signed.encode()).digest()
        block = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
        signature = pow(int.from_bytes(block, "big"), self.private, self.modulus).to_bytes(size, "big")
        return f"{signed}.{b64url(signature)}"

    def test_accepts_a_valid_token(self):
        self.assertEqual(verify(self.token(), self.keys, "issuer", "chat", now=1000)["groups"], ["hr"])

    def test_rejects_forged_and_foreign_tokens(self):
        head, _, signature = self.token().split(".")
        forged = b64url(json.dumps({"iss": "issuer", "aud": "chat", "exp": 2000, "groups": ["platform-admins"]}).encode())
        cases = {
            "signature": (f"{head}.{forged}.{signature}", "issuer", "chat", 1000),
            "issuer": (self.token(), "other", "chat", 1000),
            "audience": (self.token(), "issuer", "argocd", 1000),
            "expired": (self.token(), "issuer", "chat", 2000),
        }
        for reason, (token, issuer, audience, now) in cases.items():
            with self.assertRaisesRegex(Rejected, reason):
                verify(token, self.keys, issuer, audience, now=now)


class FormParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = {}
        self.current = None

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if tag == "form":
            self.current = self.forms.setdefault(attributes.get("id", ""), {"action": attributes.get("action"), "fields": {}})
        elif tag == "input" and self.current is not None and attributes.get("name"):
            self.current["fields"][attributes["name"]] = attributes.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def http(url, data=None, headers=None, method=None):
    """Returns status, headers and body; error statuses are results, not exceptions."""
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with OPENER.open(request, timeout=30) as response:
            return response.status, response.headers, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read().decode()


def form(url, fields, headers=None):
    headers = {"Content-Type": "application/x-www-form-urlencoded"} | (headers or {})
    return http(url, urllib.parse.urlencode(fields).encode(), headers)


def totp(secret):
    counter = struct.pack(">Q", int(time.time()) // 30)
    digest = hmac.new(secret.encode(), counter, hashlib.sha1).digest()
    offset = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


class Browser:
    """Keeps cookies by hand: cookiejar drops the Secure cookies of a plain HTTP localhost."""

    def __init__(self):
        self.cookies = {}

    def send(self, url, fields=None):
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        status, received, body = form(url, fields, headers) if fields else http(url, headers=headers)
        for cookie in received.get_all("Set-Cookie") or []:
            name, _, value = cookie.split(";")[0].partition("=")
            self.cookies[name] = value
        return status, received.get("Location", ""), body


class Keycloak:
    def __init__(self):
        self.url = os.environ.get("AIP_KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        self.realm = os.environ.get("AIP_KEYCLOAK_REALM", "platform")
        self.issuer = f"{self.url}/realms/{self.realm}"
        self.oidc = f"{self.issuer}/protocol/openid-connect"
        user = os.environ.get("AIP_KEYCLOAK_ADMIN_USER")
        password = os.environ.get("AIP_KEYCLOAK_ADMIN_PASSWORD")
        client = os.environ.get("AIP_KEYCLOAK_ADMIN_CLIENT_ID")
        secret = os.environ.get("AIP_KEYCLOAK_ADMIN_CLIENT_SECRET")
        self.administrator = {"username": user, "password": password} if user and password else None
        if client and secret:
            self.credentials = {"grant_type": "client_credentials", "client_id": client, "client_secret": secret}
        elif self.administrator:
            self.credentials = {"grant_type": "password", "client_id": "admin-cli"} | self.administrator
        else:
            raise RuntimeError("set AIP_KEYCLOAK_ADMIN_CLIENT_ID and _SECRET, or AIP_KEYCLOAK_ADMIN_USER and _PASSWORD")
        keys = json.loads(http(f"{self.oidc}/certs")[2])["keys"]
        self.keys = {
            k["kid"]: tuple(int.from_bytes(unb64url(k[part]), "big") for part in ("n", "e"))
            for k in keys
            if k["kty"] == "RSA" and k.get("use") == "sig"
        }

    def admin_token(self):
        status, _, answer = form(f"{self.url}/realms/master/protocol/openid-connect/token", self.credentials)
        if status != 200:
            raise RuntimeError(f"admin login failed with status {status}")
        return json.loads(answer)["access_token"]

    def call(self, method, url, body=None, token=None):
        headers = {"Authorization": f"Bearer {token or self.admin_token()}", "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        return http(url, data, headers, method)

    def admin(self, method, path, body=None):
        status, received, answer = self.call(method, f"{self.url}/admin/realms/{self.realm}{path}", body)
        if status >= 300:
            raise RuntimeError(f"{method} {path.split('?')[0]} failed with status {status}")
        return json.loads(answer) if answer else received.get("Location", "")

    def client(self, client_id):
        found = self.admin("GET", f"/clients?clientId={client_id}")
        if not found:
            raise RuntimeError(f"client {client_id} is not in the realm")
        client = found[0]
        if not client["publicClient"]:
            client["secret"] = self.admin("GET", f"/clients/{client['id']}/client-secret")["value"]
        return client

    def create_user(self, group):
        name = f"aip-test-{group or 'nogroup'}-{secrets.token_hex(4)}"
        password = secrets.token_urlsafe(24)
        location = self.admin("POST", "/users", {
            "username": name, "email": f"{name}@example.test", "emailVerified": True,
            "firstName": "Test", "lastName": "Temporary", "enabled": True,
            "credentials": [{"type": "password", "value": password, "temporary": False}],
        })
        user = {"id": location.rsplit("/", 1)[1], "username": name, "password": password, "totp": None}
        if group:
            found = [g for g in self.admin("GET", f"/groups?search={group}&exact=true") if g["name"] == group]
            self.admin("PUT", f"/users/{user['id']}/groups/{found[0]['id']}")
        return user

    def authorize(self, client, browser):
        verifier = secrets.token_urlsafe(48)
        query = urllib.parse.urlencode({
            "client_id": client["clientId"], "response_type": "code", "scope": "openid",
            "redirect_uri": client["redirectUris"][0], "state": secrets.token_urlsafe(8),
            "code_challenge": b64url(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256",
        })
        return verifier, browser.send(f"{self.oidc}/auth?{query}")

    def login(self, client, user, browser=None):
        """Walks the login pages; returns (tokens or None, the second factor was asked)."""
        browser = browser or Browser()
        verifier, (status, location, body) = self.authorize(client, browser)
        asked = False
        for _ in range(5):
            if status in (302, 303) and location.startswith(self.url):
                status, location, body = browser.send(location)
                continue
            if status in (302, 303):
                code = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query).get("code")
                return (self.token(client, code=code[0], verifier=verifier) if code else None), asked
            page = FormParser()
            page.feed(body)
            if "kc-form-login" in page.forms:
                target = page.forms["kc-form-login"]
                fields = {"username": user["username"], "password": user["password"], "credentialId": ""}
            elif "kc-totp-settings-form" in page.forms:
                asked = True
                target = page.forms["kc-totp-settings-form"]
                user["totp"] = target["fields"]["totpSecret"]
                fields = target["fields"] | {"totp": totp(user["totp"]), "userLabel": "test"}
            elif "kc-otp-login-form" in page.forms and user["totp"]:
                asked = True
                target = page.forms["kc-otp-login-form"]
                # A code is single use, so the next login waits for the next 30 second window.
                time.sleep(31 - time.time() % 30)
                fields = target["fields"] | {"otp": totp(user["totp"])}
            else:
                return None, asked
            previous = body
            status, location, body = browser.send(target["action"], fields)
            if status == 200 and "kc-form-login" in previous and "kc-form-login" in body:
                return None, asked
        return None, asked

    def master_login(self):
        """Sends only the password of the administrator; returns (status, redirect, page)."""
        browser = Browser()
        query = urllib.parse.urlencode({
            "client_id": "security-admin-console", "response_type": "code", "scope": "openid",
            "redirect_uri": f"{self.url}/admin/master/console/",
            "code_challenge": b64url(hashlib.sha256(secrets.token_bytes(32)).digest()), "code_challenge_method": "S256",
        })
        _, _, body = browser.send(f"{self.url}/realms/master/protocol/openid-connect/auth?{query}")
        page = FormParser()
        page.feed(body)
        fields = {"username": self.administrator["username"], "password": self.administrator["password"], "credentialId": ""}
        status, location, body = browser.send(page.forms["kc-form-login"]["action"], fields)
        # The set up of a generator is a redirect away; the console redirect itself carries the code.
        while status in (302, 303) and "/login-actions/" in location:
            status, location, body = browser.send(location)
        return status, location, body

    def token(self, client, code=None, verifier=None, refresh=None):
        fields = {"client_id": client["clientId"]}
        if "secret" in client:
            fields["client_secret"] = client["secret"]
        if refresh:
            fields |= {"grant_type": "refresh_token", "refresh_token": refresh}
        else:
            fields |= {"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                       "redirect_uri": client["redirectUris"][0]}
        status, _, answer = form(f"{self.oidc}/token", fields)
        return json.loads(answer) if status == 200 else None


@unittest.skipUnless(LIVE, "set AIP_LIVE=1 to run against a Keycloak")
class LiveTest(unittest.TestCase):
    SECOND_FACTOR = os.environ.get("AIP_SECOND_FACTOR", "0") == "1"

    @classmethod
    def setUpClass(cls):
        cls.keycloak = Keycloak()
        cls.matrix = contract_matrix()
        cls.clients = {service: cls.keycloak.client(service) for service in cls.matrix}
        cls.users = []

    @classmethod
    def tearDownClass(cls):
        for user in cls.users:
            cls.keycloak.admin("DELETE", f"/users/{user['id']}")

    def user(self, group):
        user = self.keycloak.create_user(group)
        self.users.append(user)
        return user

    def session(self, service, user, browser=None, signed_in=False):
        tokens, asked = self.keycloak.login(self.clients[service], user, browser)
        self.assertIsNotNone(tokens, f"{user['username']} cannot log in to {service}")
        # A signed in browser gets the next service without any login page.
        self.assertEqual(asked, self.SECOND_FACTOR and not signed_in, "second factor differs from AIP_SECOND_FACTOR")
        return tokens

    def check(self, token, service):
        return verify(token, self.keycloak.keys, self.keycloak.issuer, service)

    def test_every_group_against_every_service(self):
        for group in [*sorted(contract_groups()), None]:
            user, browser = self.user(group), Browser()
            for number, service in enumerate(self.matrix):
                with self.subTest(group=group, service=service):
                    token = self.session(service, user, browser, signed_in=number > 0)["access_token"]
                    claims = self.check(token, service)
                    self.assertEqual(claims.get("groups", []), [group] if group else [])
                    self.assertLessEqual(claims["exp"] - claims["iat"], ACCESS_TOKEN_SECONDS)
                    self.assertEqual(allowed(claims, service, self.matrix), group in self.matrix[service])
                    for other in self.matrix.keys() - {service}:
                        with self.assertRaisesRegex(Rejected, "audience"):
                            self.check(token, other)

    def test_local_test_users_are_in_their_groups(self):
        text = (ROOT / "clusters/local/users.yaml").read_text(encoding="utf-8")
        users = re.findall(r"username: (\S+)(?:\n    \w+: \S+)*?\n    groups: \[([a-z-]*)\]", text)
        self.assertTrue(users)
        for username, group in users:
            found = self.keycloak.admin("GET", f"/users?username={username}&exact=true")
            self.assertEqual(len(found), 1, username)
            groups = self.keycloak.admin("GET", f"/users/{found[0]['id']}/groups")
            self.assertEqual([g["name"] for g in groups], [group] if group else [], username)

    def test_password_grant_is_refused(self):
        user = self.user("support")
        for client in [*self.clients.values(), {"clientId": "admin-cli"}]:
            fields = {"grant_type": "password", "client_id": client["clientId"],
                      "username": user["username"], "password": user["password"]}
            if "secret" in client:
                fields["client_secret"] = client["secret"]
            status, _, _ = form(f"{self.keycloak.oidc}/token", fields)
            self.assertGreaterEqual(status, 400, client["clientId"])

    def test_master_realm_administrator(self):
        if not self.keycloak.administrator:
            self.skipTest("set AIP_KEYCLOAK_ADMIN_USER and AIP_KEYCLOAK_ADMIN_PASSWORD")
        status, location, body = self.keycloak.master_login()
        page = FormParser()
        page.feed(body)
        asked = bool({"kc-totp-settings-form", "kc-otp-login-form"} & page.forms.keys())
        # The code is never submitted: the test must not enrol the real administrator.
        self.assertEqual(asked, self.SECOND_FACTOR, f"status {status}")
        self.assertEqual("code=" in location, not self.SECOND_FACTOR)
        fields = {"grant_type": "password", "client_id": "admin-cli"} | self.keycloak.administrator
        status, _, _ = form(f"{self.keycloak.url}/realms/master/protocol/openid-connect/token", fields)
        self.assertEqual(status >= 400, self.SECOND_FACTOR, f"password grant returned {status}")

    def test_ci_account_cannot_reach_the_master_realm(self):
        if self.keycloak.credentials["grant_type"] != "client_credentials":
            self.skipTest("set AIP_KEYCLOAK_ADMIN_CLIENT_ID and AIP_KEYCLOAK_ADMIN_CLIENT_SECRET")
        token = self.keycloak.admin_token()
        own_id = json.loads(unb64url(token.split(".")[1]))["sub"]
        base = f"{self.keycloak.url}/admin/realms"
        self.assertEqual(self.keycloak.call("GET", f"{base}/{self.keycloak.realm}", token=token)[0], 200)
        attempts = {
            "read the administrators": ("GET", "/master/users", None),
            "turn the second factor off": ("PUT", "/master", {"browserFlow": "browser", "directGrantFlow": "direct grant"}),
            "grant itself admin": ("POST", f"/master/users/{own_id}/role-mappings/realm", [{"name": "admin"}]),
            "create a realm": ("POST", "", {"realm": f"aip-test-{secrets.token_hex(4)}"}),
        }
        for attempt, (method, path, body) in attempts.items():
            with self.subTest(attempt):
                self.assertEqual(self.keycloak.call(method, base + path, body, token)[0], 403)

    def test_disabled_employee_loses_access_within_15_minutes(self):
        user = self.user("developers")
        browser = Browser()
        tokens = self.session("chat", user, browser)
        client = self.clients["chat"]
        fresh = self.keycloak.token(client, refresh=tokens["refresh_token"])
        self.assertIsNotNone(fresh, "refresh must work before the user is disabled")

        self.keycloak.admin("PUT", f"/users/{user['id']}", {"enabled": False})

        self.assertIsNone(self.keycloak.token(client, refresh=fresh["refresh_token"]))
        _, (status, location, _) = self.keycloak.authorize(client, browser)
        self.assertNotIn("code=", location, f"the old session still logs in (status {status})")
        self.assertIsNone(self.keycloak.login(client, user)[0])
        auth = {"client_id": client["clientId"], "client_secret": client["secret"], "token": fresh["access_token"]}
        _, _, answer = form(f"{self.keycloak.oidc}/token/introspect", auth)
        self.assertFalse(json.loads(answer)["active"])
        # Offline validation still accepts the last token, so its lifetime is the bound.
        claims = self.check(fresh["access_token"], "chat")
        self.assertLessEqual(claims["exp"] - time.time(), ACCESS_TOKEN_SECONDS)


if __name__ == "__main__":
    unittest.main()
