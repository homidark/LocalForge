"""Account tests: PKCE, Google loopback flow, DPAPI token storage.

The OAuth flow is exercised against a local mock authorization + token server,
so the suite never contacts Google.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

from localforge import account


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwt(claims: dict) -> str:
    header = _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    body = _b64url(json.dumps(claims).encode())
    return f"{header}.{body}."


class _Server:
    def __init__(self, handler) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class _MockOAuth:
    """Authorization endpoint + token endpoint with configurable failures."""

    def __init__(self, *, state_override: str = "", error: str = "",
                 token_status: int = 200, client_id: str = "test-client") -> None:
        self.state_override = state_override
        self.error = error
        self.token_status = token_status
        self.client_id = client_id
        self.token_requests: list[dict] = []
        mock = self

        class Auth(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                redirect = query["redirect_uri"][0]
                state = mock.state_override or query["state"][0]
                params = {"state": state}
                if mock.error:
                    params["error"] = mock.error
                else:
                    params["code"] = "test-code"
                location = f"{redirect}?{urllib.parse.urlencode(params)}"
                self.send_response(302)
                self.send_header("Location", location)
                self.end_headers()

            def log_message(self, *args) -> None:
                pass

        class Token(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode()
                form = {k: v[0] for k, v in urllib.parse.parse_qs(body).items()}
                mock.token_requests.append(form)
                if mock.token_status != 200:
                    payload = b'{"error":"invalid_grant"}'
                    self.send_response(mock.token_status)
                else:
                    payload = json.dumps({
                        "access_token": "access-token-1",
                        "refresh_token": "refresh-token-1",
                        "expires_in": 3599,
                        "scope": "openid email profile",
                        "id_token": _jwt({
                            "aud": mock.client_id,
                            "iss": "https://accounts.google.com",
                            "sub": "1234567890",
                            "email": "guest@example.com",
                            "name": "Guest Person",
                            "picture": "https://example.com/a.png",
                        }),
                    }).encode()
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args) -> None:
                pass

        self.auth = _Server(Auth)
        self.token = _Server(Token)

    def close(self) -> None:
        self.auth.close()
        self.token.close()

    def opener(self):
        """A browser stand-in: follows the auth redirect on loopback."""
        session = requests.Session()
        session.trust_env = False

        def open_url(url: str) -> None:
            response = session.get(url, allow_redirects=False, timeout=10)
            if response.status_code in (301, 302, 303, 307, 308):
                session.get(response.headers["Location"], timeout=10)

        return open_url


class _ClientFile:
    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="lf-account-"))
        self.path = self.dir / "google_client.json"
        self.path.write_text(json.dumps({
            "installed": {
                "client_id": "test-client",
                "client_secret": "test-secret",
            }
        }), encoding="utf-8")

    def close(self) -> None:
        import shutil

        shutil.rmtree(self.dir, ignore_errors=True)


class PkceTests(unittest.TestCase):
    def test_challenge_is_sha256_of_verifier(self):
        import hashlib

        verifier, challenge = account.pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        expected = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        self.assertEqual(challenge, expected)

    def test_pairs_are_unique(self):
        self.assertNotEqual(account.pkce_pair(), account.pkce_pair())


class ClientFileTests(unittest.TestCase):
    def test_reads_installed_block(self):
        client = _ClientFile()
        try:
            self.assertEqual(account.load_client(client.path), ("test-client", "test-secret"))
        finally:
            client.close()

    def test_missing_file_is_a_clear_error(self):
        with self.assertRaises(account.AccountError):
            account.load_client(Path(tempfile.gettempdir()) / "nope" / "none.json")

    def test_env_override_wins(self):
        old = (os.environ.get("LOCALFORGE_GOOGLE_CLIENT_ID"),
               os.environ.get("LOCALFORGE_GOOGLE_CLIENT_SECRET"))
        os.environ["LOCALFORGE_GOOGLE_CLIENT_ID"] = "env-client"
        os.environ["LOCALFORGE_GOOGLE_CLIENT_SECRET"] = "env-secret"
        try:
            self.assertEqual(account.load_client(), ("env-client", "env-secret"))
        finally:
            for key, value in zip(
                ("LOCALFORGE_GOOGLE_CLIENT_ID", "LOCALFORGE_GOOGLE_CLIENT_SECRET"), old
            ):
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


class DpapiStoreTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "DPAPI is Windows-only")
    def test_roundtrip_and_no_plaintext(self):
        store = account.AccountStore(Path(tempfile.mkdtemp(prefix="lf-store-")) / "account.dat")
        original = account.Account(
            sub="42", email="secret@example.com", name="Secret Person",
            access_token="access", refresh_token="refresh", expires_at=9999999999,
        )
        store.save(original)
        raw = store.path.read_bytes()
        self.assertNotIn(b"secret@example.com", raw)
        self.assertNotIn(b'"refresh_token"', raw)
        loaded = store.load()
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.email, "secret@example.com")
        self.assertEqual(loaded.refresh_token, "refresh")
        store.clear()
        self.assertIsNone(store.load())

    def test_missing_store_is_guest(self):
        store = account.AccountStore(Path(tempfile.mkdtemp(prefix="lf-store-")) / "account.dat")
        self.assertIsNone(store.load())


class _MockGitHub:
    """Device + token + user endpoints for the GitHub device flow."""

    def __init__(self, *, email="dev@example.com", emails=None,
                 poll=("authorization_pending", "access_token"),
                 device_status=200, token_status=200, user_status=200,
                 complete_uri=True) -> None:
        self.email = email
        self.emails = emails or []
        self.poll = list(poll)
        self.device_status = device_status
        self.token_status = token_status
        self.user_status = user_status
        self.complete_uri = complete_uri
        self.polls = 0
        self.requests: list[dict] = []
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, payload: dict) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                form = {
                    key: values[0]
                    for key, values in urllib.parse.parse_qs(
                        self.rfile.read(length).decode()
                    ).items()
                }
                mock.requests.append({"path": self.path, "form": form})
                if self.path.startswith("/device"):
                    if mock.device_status != 200:
                        self._send(mock.device_status, {"error": "bad_verification_code"})
                        return
                    body = {
                        "device_code": "device-1",
                        "user_code": "ABCD-1234",
                        "verification_uri": "https://github.com/login/device",
                        "expires_in": 900,
                        "interval": 1,
                    }
                    if mock.complete_uri:
                        body["verification_uri_complete"] = (
                            "https://github.com/login/device?user_code=ABCD-1234"
                        )
                    self._send(200, body)
                    return
                if mock.token_status != 200:
                    self._send(mock.token_status, {"error": "bad"})
                    return
                step = (
                    mock.poll[mock.polls]
                    if mock.polls < len(mock.poll) else "authorization_pending"
                )
                mock.polls += 1
                if step == "access_token":
                    self._send(200, {
                        "access_token": "gho_test",
                        "token_type": "bearer",
                        "scope": "read:user user:email",
                    })
                else:
                    self._send(200, {"error": step})

            def do_GET(self) -> None:  # noqa: N802
                mock.requests.append({"path": self.path, "form": {}})
                if self.path.startswith("/user/emails"):
                    self._send(200, mock.emails)
                    return
                if mock.user_status != 200:
                    self._send(mock.user_status, {"message": "Bad credentials"})
                    return
                self._send(200, {
                    "id": 123456,
                    "login": "octocat",
                    "name": "Octo Cat",
                    "email": mock.email,
                    "avatar_url": "https://example.com/o.png",
                })

            def log_message(self, *args) -> None:
                pass

        self.server = _Server(Handler)

    @property
    def base(self) -> str:
        return self.server.base

    def opener(self):
        opened: list[str] = []

        def open_url(url: str) -> None:
            opened.append(url)

        open_url.opened = opened  # type: ignore[attr-defined]
        return open_url

    def close(self) -> None:
        self.server.close()


class GitHubFlowTests(unittest.TestCase):
    def setUp(self):
        self.mock = _MockGitHub()
        self.saved_env = os.environ.pop("LOCALFORGE_GITHUB_CLIENT_ID", None)

    def tearDown(self):
        self.mock.close()
        if self.saved_env is not None:
            os.environ["LOCALFORGE_GITHUB_CLIENT_ID"] = self.saved_env
        else:
            os.environ.pop("LOCALFORGE_GITHUB_CLIENT_ID", None)

    def sign_in(self, **kwargs):
        opener = self.mock.opener()
        codes: list[tuple[str, str]] = []
        sleeps: list[float] = []
        defaults = dict(
            open_url=opener,
            timeout=10,
            client_id="gh-client",
            device_url=f"{self.mock.base}/device",
            token_url=f"{self.mock.base}/token",
            user_url=f"{self.mock.base}/user",
            emails_url=f"{self.mock.base}/user/emails",
            on_code=lambda code, url: codes.append((code, url)),
            poll_interval=0.01,
            sleep=lambda seconds: sleeps.append(seconds),
        )
        defaults.update(kwargs)
        signed = account.sign_in_github(**defaults)
        return signed, opener.opened, codes, sleeps

    def test_full_device_sign_in(self):
        signed, opened, codes, _sleeps = self.sign_in()
        self.assertEqual(signed.provider, "github")
        self.assertEqual(signed.sub, "123456")
        self.assertEqual(signed.email, "dev@example.com")
        self.assertEqual(signed.name, "Octo Cat")
        self.assertEqual(signed.access_token, "gho_test")
        self.assertEqual(signed.refresh_token, "")
        self.assertFalse(signed.is_expired)
        # The browser opened the prefilled device page; the UI got the code.
        self.assertEqual(opened, ["https://github.com/login/device?user_code=ABCD-1234"])
        self.assertEqual(codes, [("ABCD-1234",
                                  "https://github.com/login/device?user_code=ABCD-1234")])
        # One pending poll, then the token.
        self.assertEqual(self.mock.polls, 2)
        grant = {
            item["form"].get("grant_type")
            for item in self.mock.requests if item["path"].startswith("/token")
        }
        self.assertIn("urn:ietf:params:oauth:grant-type:device_code", grant)

    def test_prefilled_url_is_built_when_github_omits_it(self):
        # Real GitHub answers without verification_uri_complete, so the opener
        # still needs the prefilled device page.
        self.mock.close()
        self.mock = _MockGitHub(complete_uri=False)
        _signed, opened, codes, _sleeps = self.sign_in()
        expected = "https://github.com/login/device?user_code=ABCD-1234"
        self.assertEqual(opened, [expected])
        self.assertEqual(codes, [("ABCD-1234", expected)])

    def test_verified_email_is_used_when_profile_hides_it(self):
        self.mock.close()
        self.mock = _MockGitHub(
            email="",
            emails=[
                {"email": "unverified@example.com", "primary": True, "verified": False},
                {"email": "other@example.com", "primary": False, "verified": True},
            ],
        )
        signed, _opened, _codes, _sleeps = self.sign_in()
        self.assertEqual(signed.email, "other@example.com")

    def test_cancelled_sign_in_is_reported(self):
        self.mock.close()
        self.mock = _MockGitHub(poll=("access_denied",))
        with self.assertRaises(account.AccountError) as caught:
            self.sign_in()
        self.assertIn("cancelled", str(caught.exception).lower())

    def test_slow_down_increases_the_poll_interval(self):
        self.mock.close()
        self.mock = _MockGitHub(poll=("slow_down", "access_token"))
        _signed, _opened, _codes, sleeps = self.sign_in()
        # slow_down adds GitHub's 5 s penalty to the configured interval.
        self.assertEqual(len(sleeps), 1)
        self.assertGreater(sleeps[0], 5.0)

    def test_device_endpoint_error_is_reported(self):
        self.mock.close()
        self.mock = _MockGitHub(device_status=404)
        with self.assertRaises(account.AccountError) as caught:
            self.sign_in()
        self.assertIn("404", str(caught.exception))

    def test_missing_client_is_a_clear_error(self):
        with self.assertRaises(account.AccountError) as caught:
            account.sign_in_github(
                client_file_path=Path(tempfile.gettempdir()) / "nope" / "gh.json"
            )
        self.assertIn("GitHub sign-in is not configured", str(caught.exception))

    def test_timeout_is_reported(self):
        self.mock.close()
        self.mock = _MockGitHub(poll=("authorization_pending",) * 1000)
        with self.assertRaises(account.AccountError) as caught:
            self.sign_in(timeout=0.02, sleep=lambda _s: None)
        self.assertIn("timed out", str(caught.exception).lower())

    def test_env_client_id_override(self):
        os.environ["LOCALFORGE_GITHUB_CLIENT_ID"] = "env-gh-client"
        try:
            self.assertEqual(account.load_github_client(), "env-gh-client")
        finally:
            os.environ.pop("LOCALFORGE_GITHUB_CLIENT_ID", None)


class GoogleFlowTests(unittest.TestCase):
    def setUp(self):
        self.client = _ClientFile()
        self.mock = _MockOAuth(client_id="test-client")

    def tearDown(self):
        self.mock.close()
        self.client.close()

    def sign_in(self):
        return account.sign_in_google(
            open_url=self.mock.opener(),
            timeout=15,
            client_file_path=self.client.path,
            auth_url=f"{self.mock.auth.base}/auth",
            token_url=f"{self.mock.token.base}/token",
        )

    def test_full_sign_in(self):
        signed = self.sign_in()
        self.assertEqual(signed.email, "guest@example.com")
        self.assertEqual(signed.name, "Guest Person")
        self.assertEqual(signed.sub, "1234567890")
        self.assertEqual(signed.refresh_token, "refresh-token-1")
        self.assertEqual(signed.provider, "google")
        self.assertFalse(signed.is_expired)
        # The code verifier travelled with the exchange.
        form = self.mock.token_requests[-1]
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertEqual(form["code"], "test-code")
        self.assertTrue(form["code_verifier"])

    def test_state_mismatch_is_rejected(self):
        self.mock.close()
        self.mock = _MockOAuth(state_override="not-the-state", client_id="test-client")
        with self.assertRaises(account.AccountError) as caught:
            self.sign_in()
        self.assertIn("state", str(caught.exception).lower())

    def test_cancelled_sign_in_is_reported(self):
        self.mock.close()
        self.mock = _MockOAuth(error="access_denied", client_id="test-client")
        with self.assertRaises(account.AccountError) as caught:
            self.sign_in()
        self.assertIn("access_denied", str(caught.exception))

    def test_token_http_error_is_reported(self):
        self.mock.close()
        self.mock = _MockOAuth(token_status=400, client_id="test-client")
        with self.assertRaises(account.AccountError) as caught:
            self.sign_in()
        self.assertIn("400", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
