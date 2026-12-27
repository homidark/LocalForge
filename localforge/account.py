"""Optional LocalForge account with guest mode.

Guest mode is the default and the app never contacts a server for it: local
models, chats, settings and API keys all work offline. Signing in is additive
and only identifies the profile.

The Google flow is the RFC 8252 desktop pattern:

  * Authorization Code + PKCE (S256),
  * the system browser does the sign-in,
  * Google redirects to a one-shot loopback listener on ``127.0.0.1``,
  * the app exchanges the code and keeps the refresh token encrypted with
    Windows DPAPI in ``%LOCALAPPDATA%\\LocalForge\\account.dat``.

The GitHub flow uses GitHub's OAuth Device Flow:

  * the app never asks for a password and never embeds a client secret,
  * GitHub returns a short one-time code and the app opens the verification
    page in the system browser (``verification_uri_complete`` prefilled),
  * the app polls the token endpoint until the code is approved,
  * the access token is saved with the same DPAPI store.

No client secret is embedded in either flow. Client IDs come from
``localforge/data/google_client.json`` / ``github_client.json`` or the
``LOCALFORGE_GOOGLE_CLIENT_ID`` / ``LOCALFORGE_GITHUB_CLIENT_ID`` variables.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import http.server
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Callable

import requests

from . import config as app_config

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SCOPES = "openid email profile"
CLIENT_FILE_NAME = "google_client.json"
DEFAULT_TIMEOUT = 240

# GitHub OAuth Device Flow. Only a public client ID is needed; there is no
# secret and no redirect URI, so a desktop build can ship the client ID as-is.
GITHUB_DEVICE_URL = "https://github.com/login/device/code"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_USER_URL = "https://api.github.com/user"
GITHUB_EMAILS_URL = "https://api.github.com/user/emails"
GITHUB_SCOPES = "read:user user:email"
GITHUB_CLIENT_FILE_NAME = "github_client.json"
GITHUB_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
_GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "LocalForge",
}

# Bind the DPAPI blob to this application. The same bytes are required to
# decrypt, so another process cannot lift the file and read the tokens.
_ENTROPY = b"LocalForge.account.v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01

_CALLBACK_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>LocalForge</title></head>
<body style="margin:0;background:#0c1013;color:#e6edf3;
font-family:'Segoe UI',sans-serif;display:grid;place-items:center;height:100vh">
<div style="text-align:center">
<h1 style="font-weight:600;letter-spacing:.04em">LocalForge</h1>
<p>Sign-in finished. You can close this tab and return to the app.</p>
</div></body></html>
"""


class AccountError(RuntimeError):
    """A sign-in or token-storage problem the UI can show to the user."""


@dataclass
class Account:
    """A signed-in profile. Tokens live only in the encrypted store."""

    sub: str = ""
    email: str = ""
    name: str = ""
    picture: str = ""
    access_token: str = ""
    refresh_token: str = ""
    expires_at: float = 0.0
    scope: str = ""
    provider: str = "google"

    @property
    def display_name(self) -> str:
        return self.name or self.email or "Account"

    @property
    def is_expired(self) -> bool:
        # Google sessions carry an expiry; GitHub tokens here do not, so a
        # zero expiry means "no known expiry" rather than "already expired".
        return bool(self.expires_at) and self.expires_at <= time.time() + 60


# --------------------------------------------------------------- identity
def guest_name() -> str:
    """The local profile name shown in guest mode."""
    for key in ("USERNAME", "USER"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    return "Guest"


# ------------------------------------------------------------ client file
def _data_dir() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "localforge" / "data"
    return Path(__file__).with_name("data")


def client_file() -> Path:
    return _data_dir() / CLIENT_FILE_NAME


def load_client(path: Path | str | None = None) -> tuple[str, str]:
    """Return ``(client_id, client_secret)`` for the desktop OAuth client.

    ``LOCALFORGE_GOOGLE_CLIENT_ID`` / ``LOCALFORGE_GOOGLE_CLIENT_SECRET`` win,
    which keeps the test suite and developer builds independent of the bundled
    JSON file.
    """
    env_id = (os.environ.get("LOCALFORGE_GOOGLE_CLIENT_ID") or "").strip()
    env_secret = (os.environ.get("LOCALFORGE_GOOGLE_CLIENT_SECRET") or "").strip()
    if env_id:
        return env_id, env_secret

    file = Path(path) if path else client_file()
    if not file.exists():
        raise AccountError(
            "Google sign-in is not configured in this build. "
            "Guest mode still works normally."
        )
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except Exception as exc:
        raise AccountError(f"The Google client file could not be read: {exc}") from exc
    block = data.get("installed") or data.get("web") or data
    client_id = str(block.get("client_id") or "").strip()
    client_secret = str(block.get("client_secret") or "").strip()
    if not client_id:
        raise AccountError("The Google client file has no client_id.")
    return client_id, client_secret


def github_client_file() -> Path:
    return _data_dir() / GITHUB_CLIENT_FILE_NAME


def load_github_client(path: Path | str | None = None) -> str:
    """Return the public GitHub OAuth client ID (no secret is used).

    ``LOCALFORGE_GITHUB_CLIENT_ID`` wins over the bundled JSON file. The file
    may be a GitHub "OAuth App" export or a small ``{"client_id": "..."}``.
    """
    env_id = (os.environ.get("LOCALFORGE_GITHUB_CLIENT_ID") or "").strip()
    if env_id:
        return env_id

    file = Path(path) if path else github_client_file()
    if not file.exists():
        raise AccountError(
            "GitHub sign-in is not configured in this build. "
            "Guest mode still works normally."
        )
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except Exception as exc:
        raise AccountError(f"The GitHub client file could not be read: {exc}") from exc
    block = data.get("installed") or data.get("web") or data.get("oauth") or data
    client_id = str(block.get("client_id") or "").strip()
    if not client_id:
        raise AccountError("The GitHub client file has no client_id.")
    return client_id


# ------------------------------------------------------------------- PKCE
def pkce_pair() -> tuple[str, str]:
    """Return ``(verifier, challenge)`` for the S256 PKCE method."""
    verifier = (
        base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode("ascii")
    )
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    return verifier, challenge


def _jwt_claims(token: str) -> dict:
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        data = base64.urlsafe_b64decode(payload.encode("ascii"))
        claims = json.loads(data.decode("utf-8"))
    except Exception:
        return {}
    return claims if isinstance(claims, dict) else {}


# ----------------------------------------------------------- token storage
if os.name == "nt":
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]


def _blob(data: bytes):
    buffer = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    return blob, buffer


def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise AccountError("DPAPI encryption is only available on Windows.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]

    in_blob, in_buffer = _blob(data)
    entropy, entropy_buffer = _blob(_ENTROPY)
    out = _DataBlob()
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "LocalForge account",
            ctypes.byref(entropy),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out),
        )
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            ctypes.byref(entropy),
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out),
        )
    if not ok:
        raise AccountError(
            "Windows could not decrypt the saved LocalForge account."
            if not protect
            else "Windows could not encrypt the LocalForge account."
        )
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))
        del in_buffer, entropy_buffer


class AccountStore:
    """Encrypted account/token file (DPAPI on Windows, 0600 plain elsewhere)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else app_config.ACCOUNT_FILE

    def load(self) -> Account | None:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise AccountError(f"The saved account could not be opened: {exc}") from exc
        try:
            envelope = json.loads(raw.decode("utf-8"))
            payload = base64.b64decode(envelope.get("data") or "")
            if envelope.get("prot") == "dpapi":
                payload = _dpapi(payload, protect=False)
            elif envelope.get("prot") != "plain":
                return None
            data = json.loads(payload.decode("utf-8"))
        except AccountError:
            raise
        except Exception:
            raise AccountError(
                "The saved LocalForge account is damaged. Sign in again."
            )
        if not isinstance(data, dict):
            return None
        known = {field.name for field in fields(Account)}
        return Account(**{key: value for key, value in data.items() if key in known})

    def save(self, account: Account) -> None:
        payload = json.dumps(asdict(account), ensure_ascii=False).encode("utf-8")
        if os.name == "nt":
            envelope = {
                "v": 1,
                "prot": "dpapi",
                "data": base64.b64encode(_dpapi(payload, protect=True)).decode("ascii"),
            }
        else:  # pragma: no cover - Windows is the shipped target
            envelope = {
                "v": 1,
                "prot": "plain",
                "data": base64.b64encode(payload).decode("ascii"),
            }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".dat.tmp")
        tmp.write_text(json.dumps(envelope), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.path)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


_default_store: AccountStore | None = None


def default_store() -> AccountStore:
    global _default_store
    if _default_store is None:
        _default_store = AccountStore()
    return _default_store


def load_account() -> Account | None:
    return default_store().load()


def save_account(account: Account) -> None:
    default_store().save(account)


def sign_out() -> None:
    default_store().clear()


# ----------------------------------------------------------------- sign-in
def _loopback_server(handler_cls):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def sign_in_google(
    *,
    open_url: Callable[[str], object] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    client_file_path: Path | str | None = None,
    auth_url: str | None = None,
    token_url: str | None = None,
) -> Account:
    """Run the desktop Google sign-in and return the signed-in account.

    Blocks until the browser redirects back, so call it from a worker thread.
    ``open_url`` defaults to the system browser; tests pass a local opener.
    """
    client_id, client_secret = load_client(client_file_path)
    auth_endpoint = auth_url or AUTH_URL
    token_endpoint = token_url or TOKEN_URL
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(32)
    result: dict[str, str] = {}
    done = threading.Event()

    class Callback(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            query = urllib.parse.parse_qs(parsed.query)
            result.update({key: values[0] for key, values in query.items() if values})
            body = _CALLBACK_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done.set()

        def log_message(self, *args) -> None:
            pass

    server = _loopback_server(Callback)
    try:
        redirect_uri = f"http://127.0.0.1:{server.server_address[1]}/callback"
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        }
        url = f"{auth_endpoint}?{urllib.parse.urlencode(params)}"
        opener = open_url or webbrowser.open
        try:
            opener(url)
        except Exception as exc:
            raise AccountError(f"The browser could not be opened: {exc}") from exc

        if not done.wait(timeout):
            raise AccountError(
                "Google sign-in timed out. Try again; guest mode still works."
            )
    finally:
        server.shutdown()
        server.server_close()

    if result.get("state") != state:
        raise AccountError("Google sign-in failed: the security state did not match.")
    error = result.get("error")
    if error:
        raise AccountError(f"Google sign-in was cancelled ({error}).")
    code = result.get("code")
    if not code:
        raise AccountError("Google sign-in failed: no authorization code was returned.")

    try:
        response = requests.post(
            token_endpoint,
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
            timeout=30,
        )
    except requests.RequestException as exc:
        raise AccountError(f"Google could not be reached: {exc}") from exc
    if response.status_code != 200:
        detail = response.text.strip().replace("\n", " ")[:300]
        raise AccountError(
            f"Google token exchange failed (HTTP {response.status_code}). {detail}"
        )

    payload = response.json()
    access_token = str(payload.get("access_token") or "")
    refresh_token = str(payload.get("refresh_token") or "")
    expires_in = int(payload.get("expires_in") or 3600)
    scope = str(payload.get("scope") or "")

    claims = _jwt_claims(str(payload.get("id_token") or ""))
    if claims.get("aud") and claims["aud"] != client_id:
        raise AccountError("Google returned a token for a different application.")
    if not claims.get("sub"):
        # Some configurations omit the id_token: ask the userinfo endpoint.
        try:
            info = requests.get(
                USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=20,
            )
        except requests.RequestException as exc:
            raise AccountError(f"Google could not be reached: {exc}") from exc
        if info.status_code == 200:
            claims = info.json()
    if not claims.get("sub"):
        raise AccountError("Google did not return an account identity.")

    return Account(
        sub=str(claims.get("sub") or ""),
        email=str(claims.get("email") or ""),
        name=str(claims.get("name") or ""),
        picture=str(claims.get("picture") or ""),
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=time.time() + expires_in,
        scope=scope,
        provider="google",
    )


def refresh_account(
    account: Account,
    *,
    client_file_path: Path | str | None = None,
    token_url: str | None = None,
) -> Account:
    """Refresh the access token with the stored refresh token."""
    if not account.refresh_token:
        raise AccountError("This account has no refresh token. Sign in again.")
    client_id, client_secret = load_client(client_file_path)
    try:
        response = requests.post(
            token_url or TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": account.refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=30,
        )
    except requests.RequestException as exc:
        raise AccountError(f"Google could not be reached: {exc}") from exc
    if response.status_code != 200:
        raise AccountError(
            f"Google token refresh failed (HTTP {response.status_code}). Sign in again."
        )
    payload = response.json()
    account.access_token = str(payload.get("access_token") or account.access_token)
    if payload.get("refresh_token"):
        account.refresh_token = str(payload["refresh_token"])
    account.expires_at = time.time() + int(payload.get("expires_in") or 3600)
    if payload.get("scope"):
        account.scope = str(payload["scope"])
    return account


# ----------------------------------------------------------- github flow
def _oauth_json(response) -> dict:
    """Parse a JSON body, falling back to form encoding (GitHub does both)."""
    try:
        data = response.json()
    except ValueError:
        data = {
            key: values[0]
            for key, values in urllib.parse.parse_qs(response.text).items()
            if values
        }
    return data if isinstance(data, dict) else {}


def _github_primary_email(endpoint: str, headers: dict) -> str:
    """Best-effort primary verified email; GitHub hides it from /user."""
    try:
        response = requests.get(endpoint, headers=headers, timeout=20)
    except requests.RequestException:
        return ""
    if response.status_code != 200:
        return ""
    try:
        rows = response.json()
    except ValueError:
        return ""
    if not isinstance(rows, list):
        return ""
    verified = [
        row for row in rows
        if isinstance(row, dict) and row.get("verified") and row.get("email")
    ]
    for row in verified:
        if row.get("primary"):
            return str(row["email"])
    return str(verified[0]["email"]) if verified else ""


def sign_in_github(
    *,
    open_url: Callable[[str], object] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    client_id: str | None = None,
    client_file_path: Path | str | None = None,
    device_url: str | None = None,
    token_url: str | None = None,
    user_url: str | None = None,
    emails_url: str | None = None,
    on_code: Callable[[str, str], object] | None = None,
    poll_interval: float | None = None,
    sleep: Callable[[float], object] = time.sleep,
) -> Account:
    """Run GitHub's OAuth Device Flow and return the signed-in account.

    Blocks while GitHub waits for approval, so call it from a worker thread.
    ``on_code(user_code, verification_uri)`` fires as soon as GitHub issues the
    code, which lets the UI show it; ``open_url`` defaults to the system
    browser and ``sleep``/``poll_interval`` are injectable for tests.
    """
    client = (client_id or "").strip() or load_github_client(client_file_path)
    device_endpoint = device_url or GITHUB_DEVICE_URL
    token_endpoint = token_url or GITHUB_TOKEN_URL
    user_endpoint = user_url or GITHUB_USER_URL
    emails_endpoint = emails_url or GITHUB_EMAILS_URL

    try:
        response = requests.post(
            device_endpoint,
            data={"client_id": client, "scope": GITHUB_SCOPES},
            headers=_GITHUB_HEADERS,
            timeout=30,
        )
    except requests.RequestException as exc:
        raise AccountError(f"GitHub could not be reached: {exc}") from exc
    payload = _oauth_json(response)
    if response.status_code != 200:
        detail = payload.get("error_description") or payload.get("error") or ""
        suffix = f" {detail}" if detail else ""
        raise AccountError(
            f"GitHub sign-in could not start (HTTP {response.status_code}).{suffix}"
        )
    if payload.get("error"):
        detail = payload.get("error_description") or payload["error"]
        raise AccountError(f"GitHub sign-in could not start: {detail}")

    device_code = str(payload.get("device_code") or "")
    user_code = str(payload.get("user_code") or "")
    uri = str(payload.get("verification_uri") or payload.get("verification_url") or "")
    verification = str(payload.get("verification_uri_complete") or "")
    if not device_code or not user_code or not (verification or uri):
        raise AccountError("GitHub sign-in did not return a device code.")
    if not verification:
        # GitHub does not always include verification_uri_complete. Its device
        # page accepts the code as a query parameter, so build the prefilled
        # link instead of making the user type it.
        joiner = "&" if "?" in uri else "?"
        verification = f"{uri}{joiner}user_code={urllib.parse.quote(user_code)}"
    expires_in = float(payload.get("expires_in") or 900)
    interval = float(payload.get("interval") or 5)
    if poll_interval is not None:
        interval = float(poll_interval)

    if on_code:
        try:
            on_code(user_code, verification)
        except Exception:
            pass
    opener = open_url or webbrowser.open
    try:
        opener(verification)
    except Exception as exc:
        raise AccountError(f"The browser could not be opened: {exc}") from exc

    deadline = time.monotonic() + min(float(timeout), expires_in)
    access_token = ""
    while not access_token:
        if time.monotonic() >= deadline:
            raise AccountError(
                "GitHub sign-in timed out. Try again; guest mode still works."
            )
        try:
            poll = requests.post(
                token_endpoint,
                data={
                    "client_id": client,
                    "device_code": device_code,
                    "grant_type": GITHUB_GRANT,
                },
                headers=_GITHUB_HEADERS,
                timeout=30,
            )
        except requests.RequestException as exc:
            raise AccountError(f"GitHub could not be reached: {exc}") from exc
        poll_payload = _oauth_json(poll)
        if poll.status_code != 200:
            raise AccountError(
                f"GitHub token exchange failed (HTTP {poll.status_code})."
            )
        if poll_payload.get("access_token"):
            access_token = str(poll_payload["access_token"])
            break
        error = str(poll_payload.get("error") or "")
        if error == "authorization_pending":
            sleep(interval)
            continue
        if error == "slow_down":
            interval += 5.0
            sleep(interval)
            continue
        if error == "access_denied":
            raise AccountError("GitHub sign-in was cancelled.")
        if error == "expired_token":
            raise AccountError("The GitHub code expired. Try again.")
        if error == "device_flow_disabled":
            raise AccountError("Device flow is not enabled for this GitHub OAuth app.")
        if error:
            raise AccountError(f"GitHub sign-in failed ({error}).")
        message = str(poll_payload.get("message") or "").strip()
        if message:
            raise AccountError(f"GitHub sign-in failed: {message}")
        raise AccountError("GitHub sign-in failed: the token response was not understood.")

    auth_headers = dict(_GITHUB_HEADERS, Authorization=f"Bearer {access_token}")
    try:
        user = requests.get(user_endpoint, headers=auth_headers, timeout=30)
    except requests.RequestException as exc:
        raise AccountError(f"GitHub could not be reached: {exc}") from exc
    if user.status_code != 200:
        raise AccountError(
            f"GitHub profile could not be read (HTTP {user.status_code})."
        )
    try:
        profile = user.json()
    except ValueError:
        profile = None
    if not isinstance(profile, dict) or profile.get("id") is None:
        raise AccountError("GitHub did not return an account identity.")

    login = str(profile.get("login") or "")
    email = str(profile.get("email") or "")
    if not email:
        email = _github_primary_email(emails_endpoint, auth_headers)
    return Account(
        sub=str(profile.get("id")),
        email=email,
        name=str(profile.get("name") or login),
        picture=str(profile.get("avatar_url") or ""),
        access_token=access_token,
        refresh_token="",
        expires_at=0.0,
        scope=GITHUB_SCOPES,
        provider="github",
    )
