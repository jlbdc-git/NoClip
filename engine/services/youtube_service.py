"""Phase 8 — YouTube Data API v3 publishing service.

Local-first: OAuth helpers + uploads run    in-process with urllib only (std
    lib), every deployment-environment decision is configurable, and real reason
    echoing for failures with a machine-readable code + human detail shown in the
    UI.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets as _secrets
import sys
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from core import paths
from core.errors import EngineError, InvalidParamsError
from services.secrets_service import SecretsService

LOGGER = logging.getLogger("engine.youtube")

SERVICE_SCHEMA_VERSION = 1

# ---------------------------------------------------------------- constants
YT_API_BASE = "https://www.googleapis.com/"
UPLOAD_CHUNK_BYTES = 256 * 1024 * 8  # 2 MiB — must be a multiple of 256 KiB

TRANSPORT_LOCK = threading.Lock()

#: Injected by tests to point the service at the local sandbox.
TRANSPORT_OVERRIDES: Dict[str, str] = {}

ENV_OVERRIDE_PREFIX = "NCLIP_TEST_YT_"

MAX_METADATA_BYTES = 10_000

#: Statuses that are safe to retry; anything else is terminal (4xx except
#: 401/403 quota-ish) and must be surfaced to the human, never retried.
RETRY_STATUSES = (500, 502, 503, 504)

#: Backoff between automatic retries of a failed upload. 3 attempts, then
#: the job fails and publish.retry decides what happens next.
RETRY_DELAYS_S = (2.0, 5.0, 15.0)

VIDEO_STATUSES = ("private", "unlisted", "public")

#: Custom thumbnails: JPEG/PNG, <= 50 MB per the Data API's media-upload
#: constraints, at least 640x360. 1280x720 (16:9) is what YouTube
#: recommends; anything else still uploads but is warned about.
THUMB_MAX_BYTES = 50 * 1024 * 1024
THUMB_MIN_WIDTH = 640
THUMB_MIN_HEIGHT = 360
THUMB_RECOMMENDED = (1280, 720)

#: BCP-47-ish tag check for snippet.defaultLanguage / defaultAudioLanguage.
LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")

#: YouTube rejects angle brackets in titles/descriptions.
_ANGLE_RE = re.compile(r"[<>]")

#: Engine codes that must NEVER be auto-retried: the user's decision or a
#: fact that will not change by trying again.
NON_RETRYABLE_CODES = {
    "INVALID_PARAMS", "NOT_FOUND", "YT_NOT_CONNECTED", "YT_GRANT_REVOKED",
    "YT_SESSION_EXPIRED", "YT_QUOTA_EXCEEDED", "YT_FORBIDDEN",
    "YT_UPLOAD_INIT_FAILED",
    "YT_VIDEO_NOT_READY", "YT_STATE_MISMATCH", "USER_CANCELLED",
    "YT_METADATA_TOO_LARGE", "SECRET_SCOPE_MISMATCH", "SECRET_BLOB_INVALID",
    "SECRET_WRONG_USER",
}

#: Max seconds the loopback server waits for the OAuth redirect.
OAUTH_WAIT_S = 300.0

#: Ports bound by an ACTIVE authorize() call anywhere in this process.
#: Module-level on purpose: two YoutubeService instances must not bind the
#: same redirect port concurrently.
EXCLUSIVE_PORTS: set = set()


def cap_string(value: str, limit: int) -> str:
    """Trim a value to `limit` characters.

    cap_string exists because [:limit] on a None value raises; this guards
    against upstream API payloads occasionally returning None for fields
    like email. Never throws.
    """
    text = value or ""
    return str(text)[:limit]

# --------------------------------------------------------------- HTTP helper


def http_json_call(url: str, method: str = "GET", body: Optional[bytes] = None,
                   headers: Optional[Dict[str, str]] = None,
                   timeout: float = 30.0) -> Dict[str, Any]:
    """One urllib call; returns {status, json} and raises EngineError on transport failure.

    All endpoint URLs are supplied by the caller (tests point them at the
    local sandbox). Non-JSON bodies are tolerated: raw text is returned under
    'text'. Transport failures (DNS, refused, timeout) get code
    YT_NETWORK_ERROR.
    """
    req = urllib.request.Request(url, data=body, method=method)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise EngineError(f"Network error talking to the API: {exc}",
                          code="YT_NETWORK_ERROR")
    parsed: Any = None
    text = raw.decode("utf-8", "replace")
    if text:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
    if parsed is None and text:
        parsed = {"raw": text}
    return {"status": status, "json": parsed if isinstance(parsed, dict) else {}}


def _normalize_publish_at(value: str) -> str:
    """Parse a user timestamp and return the RFC 3339 UTC form YouTube wants.

    Accepts a trailing Z or an offset. Naive timestamps are refused rather
    than guessed at: the UI always sends the user's local time with its
    offset, and a silent guess could publish hours away from what was chosen.
    """
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise InvalidParamsError(
            "publishAt must be an ISO-8601 timestamp with a timezone offset"
            " (for example 2026-11-07T18:30:00+01:00)") from None
    if parsed.tzinfo is None:
        raise InvalidParamsError(
            "publishAt must include a timezone offset")
    utc = parsed.astimezone(timezone.utc)
    now = datetime.now(timezone.utc)
    if utc <= now:
        raise InvalidParamsError(
            "publishAt is in the past; choose a future date and time "
            f"(now is {now.isoformat(timespec='minutes')})")
    if utc > now + timedelta(days=3650):
        raise InvalidParamsError("publishAt is too far in the future")
    return utc.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def image_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    """Width/height from PNG or JPEG bytes, or None when unreadable.

    Deliberately dependency-free (no Pillow in the engine's base install) and
    bounded: it reads headers only and never decodes pixels.
    """
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return (int.from_bytes(data[16:20], "big"),
                int.from_bytes(data[20:24], "big"))
    if data[:2] != b"\xff\xd8":
        return None
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        length = int.from_bytes(data[index + 2:index + 4], "big")
        if length < 2:
            return None
        # SOF0..SOF15, excluding DHT/JPG/DAC (C4/C8/CC).
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if index + 9 >= len(data):
                return None
            height = int.from_bytes(data[index + 5:index + 7], "big")
            width = int.from_bytes(data[index + 7:index + 9], "big")
            return (width, height)
        index += 2 + length
    return None


# ---------------------------------------------------------------- OAuth cfg
#: Environment overrides for the desktop app's own OAuth client. A shipped
#: build must never carry a secret in source: the user (or the installer)
#: provides their Google "Desktop app" client here, or stores it in the DPAPI
#: vault via ``youtube.client.set``. Publishing refuses to start until a
#: client is present, with an error that says exactly what to do.
ENV_CLIENT_ID = "NOCLIP_YT_CLIENT_ID"
ENV_CLIENT_SECRET = "NOCLIP_YT_CLIENT_SECRET"

#: Used ONLY when the NCLIP_TEST_YT_* sandbox endpoints are active (tests).
SANDBOX_CLIENT_ID = "noclip-sandbox-client.apps.googleusercontent.com"
SANDBOX_CLIENT_SECRET = "noclip-sandbox-secret"

#: Placeholder values that must never be treated as real credentials.
_PLACEHOLDER_MARKERS = ("PASTE-", "YOUR_", "CHANGEME", "<")


def _looks_like_placeholder(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return True
    return any(marker in text for marker in _PLACEHOLDER_MARKERS)


def sandbox_active() -> bool:
    """True when tests redirected the endpoints at a local server."""
    return any(os.environ.get(key) for key in (
        ENV_OVERRIDE_PREFIX + "TOKEN_URL",
        ENV_OVERRIDE_PREFIX + "UPLOAD_URL",
        ENV_OVERRIDE_PREFIX + "VIDEO_URL",
        ENV_OVERRIDE_PREFIX + "USERINFO_URL",
        ENV_OVERRIDE_PREFIX + "CHANNEL_URL",
        ENV_OVERRIDE_PREFIX + "THUMB_URL",
        ENV_OVERRIDE_PREFIX + "ANALYTICS_URL",
    ))


def resolve_client(settings: Any = None, protected: Optional[Dict[str, Any]] = None
                   ) -> Optional[Tuple[str, str]]:
    """Find the OAuth client: env, then the DPAPI vault, then the sandbox.

    Returns None when none is configured — callers raise YT_NOT_CONFIGURED
    rather than sending a placeholder to Google and surfacing the resulting
    400 as if it were the user's fault.
    """
    client_id = (os.environ.get(ENV_CLIENT_ID) or "").strip()
    client_secret = (os.environ.get(ENV_CLIENT_SECRET) or "").strip()
    if client_id and client_secret and not _looks_like_placeholder(client_secret):
        return client_id, client_secret
    if protected:
        stored_id = str(protected.get("client_id") or "").strip()
        stored_secret = str(protected.get("client_secret") or "").strip()
        if (stored_id and stored_secret
                and not _looks_like_placeholder(stored_secret)):
            return stored_id, stored_secret
    if sandbox_active():
        return SANDBOX_CLIENT_ID, SANDBOX_CLIENT_SECRET
    return None

OAUTH_AUTH_BASE = "https://accounts.google.com/o/oauth2/v2/auth"
OAUTH_TOKEN_PATH = "token"
OAUTH_TOKEN_URL = YT_API_BASE + OAUTH_TOKEN_PATH
OAUTH_REDIRECT_HOST = "http://127.0.0.1"


def effective_endpoints() -> Dict[str, str]:
    """Prod Google endpoints, or the Phase 8 sandbox when NCLIP_TEST_YT_* is set.

    Adopted at call time. The sandbox swaps:
        NCLIP_TEST_YT_TOKEN_URL     auth-code/token exchanges + refreshes
        NCLIP_TEST_YT_UPLOAD_URL    resumable upload sessions
        NCLIP_TEST_YT_VIDEO_URL     GET videos?part=...
        NCLIP_TEST_YT_USERINFO_URL  account-email lookup after connect
    Production values are fixed constants below each override read.
    """
    token_url = os.environ.get(ENV_OVERRIDE_PREFIX + "TOKEN_URL")
    upload_url = os.environ.get(ENV_OVERRIDE_PREFIX + "UPLOAD_URL")
    video_url = os.environ.get(ENV_OVERRIDE_PREFIX + "VIDEO_URL")
    userinfo_url = os.environ.get(ENV_OVERRIDE_PREFIX + "USERINFO_URL")
    thumb_url = os.environ.get(ENV_OVERRIDE_PREFIX + "THUMB_URL")
    return {
        "token": token_url or YT_API_BASE + OAUTH_TOKEN_PATH,
        "upload": upload_url or YT_API_BASE + "upload/youtube/v3/videos",
        "video": video_url or YT_API_BASE + "youtube/v3/videos",
        "thumb": thumb_url or YT_API_BASE + "upload/youtube/v3/thumbnails/set",
        "userinfo": userinfo_url or YT_API_BASE + "oauth2/v3/userinfo",
        "channel": (os.environ.get(ENV_OVERRIDE_PREFIX + "CHANNEL_URL")
                    or YT_API_BASE + "youtube/v3/channels"),
        "analytics": (os.environ.get(ENV_OVERRIDE_PREFIX + "ANALYTICS_URL")
                      or "https://youtubeanalytics.googleapis.com/v2/reports"),
    }


class FakeMinimalJob:
    """Stand-in job for publish() calls that arrive without a job object
    (direct tests): update() and check_cancel() do nothing, silently."""

    def update(self, **kwargs):
        pass

    def check_cancel(self):
        return None


class _LoopbackServer:
    """Binds 127.0.0.1:<port>, serves ONE GET, parses the ?code= parameter."""

    def __init__(self, port: int):
        self.port = port
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", port))
        # bind(0) lets the OS choose; remember what we actually got so the
        # redirect_uri matches the listening socket.
        self.port = self._sock.getsockname()[1]
        self._sock.listen(1)
        self._sock.settimeout(OAUTH_WAIT_S)

    def accept_one(self, expected_state: Optional[str] = None) -> str:
        """Wait for the browser redirect and return the ?code= value.

        Raises EngineError(USER_CANCELLED) on timeout/close and
        YT_NETWORK_ERROR on socket garbage. Only an explicit
        ?error=access_denied maps to USER_CANCELLED; any other redirect
        (?error=...) is treated as the network failure it is.
        """
        try:
            conn, _addr = self._sock.accept()
        except socket.timeout as exc:
            raise EngineError(
                "No OAuth redirect arrived in time — user gave up",
                code="USER_CANCELLED")
        conn.settimeout(5)
        try:
            data = conn.recv(65536)
        except OSError as exc:
            raise EngineError(f"Loopback socket error: {exc}",
                              code="YT_NETWORK_ERROR")
        reply = (b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
                 b"Content-Length: 79\r\nConnection: close\r\n\r\n"
                 b"<html><body>Return to the desktop app to continue.</body></html>")
        try:
            conn.sendall(reply)
        finally:
            conn.close()
        request_line = data.split(b"\r\n", 1)[0].decode("latin1")
        try:
            _, path, _ = request_line.split(" ", 2)
        except ValueError:
            raise EngineError("Malformed OAuth redirect", code="YT_NETWORK_ERROR")
        # Code must be urlencoded by the issuer; spaces in codes are
        # impossible per Google's spec, so plain unquote is correct here.
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        if "error" in query:
            raise EngineError(
                "OAuth redirect carried an error: " + query["error"][0],
                code="USER_CANCELLED" if query["error"][0] == "access_denied"
                else "YT_NETWORK_ERROR")
        codes = query.get("code")
        if not codes:
            raise EngineError("OAuth redirect carried no code",
                              code="YT_NETWORK_ERROR")
        if (expected_state is not None
                and query.get("state", [None])[0] != expected_state):
            raise EngineError(
                "OAuth state mismatch — redirect may be forged",
                code="YT_STATE_MISMATCH")
        return codes[0]

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


class YoutubeService:
    """OAuth connect + resumable upload + processing-status polling.

    All secrets flow through SecretsService (DPAPI). No in-memory token
    caches: every request refreshes from storage, because publishing is
    assumed to be rare and correctness beats tearing over speed here.
    """

    #: OAuth scope: publish + identity. One source of truth — the same
    #: value SecretsService stores INSIDE the encrypted envelope, so a
    #: future scope change makes stored grants detectable as stale.
    SCOPE = SecretsService.OAUTH_SCOPE

    def __init__(self, settings_service, secrets_service):
        self._settings = settings_service
        self._secrets = secrets_service

    # ------------------------------------------------------------ credentials
    def _stored(self) -> Dict[str, Any]:
        """Decrypt the vault; an unreadable/absent vault is an empty dict.

        Never raises: status() must be callable on a fresh install, and an
        unreadable blob is reported by status() as a reconnect requirement.
        """
        try:
            return dict(self._secrets.load() or {})
        except EngineError:
            return {}

    def credentials(self) -> Tuple[str, str]:
        """The OAuth client to use right now, or YT_NOT_CONFIGURED."""
        found = resolve_client(self._settings, self._stored())
        if not found:
            raise EngineError(
                "No YouTube OAuth client is configured. Add your Google "
                "\"Desktop app\" client ID and secret in Settings, or set "
                f"{ENV_CLIENT_ID} and {ENV_CLIENT_SECRET}.",
                code="YT_NOT_CONFIGURED")
        return found

    def configured(self) -> bool:
        return resolve_client(self._settings, self._stored()) is not None

    def set_client(self, client_id: str, client_secret: str) -> Dict[str, Any]:
        """Store the user's OAuth client in the DPAPI vault (never in source).

        Replacing the client invalidates any existing grant: a refresh token
        issued to the old client cannot be used by the new one, so the stored
        grant is dropped and the user is told to reconnect.
        """
        cid = (client_id or "").strip()
        secret = (client_secret or "").strip()
        if not cid or not secret:
            raise InvalidParamsError("client_id and client_secret are required")
        if _looks_like_placeholder(secret):
            raise InvalidParamsError(
                "That looks like a placeholder, not a real client secret.")
        previous = self._stored()
        self._secrets.save({"client_id": cid, "client_secret": secret})
        grant_dropped = bool(previous.get("refresh_token"))
        return {"configured": True, "grant_dropped": grant_dropped,
                "status": self.status()}

    # --------------------------------------------------------------- oauth
    def authorize(self, port: int) -> Dict[str, Any]:
        """Open the OAuth consent URL and wait for the browser redirect.

        The redirect listener is bound BEFORE the browser opens, so a slow
        user cannot lose a redirect that lands on an unbound port.
        """
        # port == 0 means "let the OS pick a free loopback port", which is
        # what the app asks for: Google's installed-app flow accepts any
        # loopback port for a Desktop client, so pinning a fixed one only
        # creates collisions with whatever else is running.
        if not isinstance(port, int) or port < 0 or (port and not 1024 <= port <= 65535):
            raise InvalidParamsError("port must be 0 (auto) or 1024-65535")
        if port and port in EXCLUSIVE_PORTS:
            raise EngineError(
                f"Port {port} is already in use by this service",
                code="YT_PORT_IN_USE")
        try:
            server = _LoopbackServer(port)
        except OSError as exc:
            raise EngineError(
                f"Cannot listen on 127.0.0.1:{port}: {exc}",
                code="YT_PORT_IN_USE")
        port = server.port
        if port in EXCLUSIVE_PORTS:
            server.close()
            raise EngineError(
                f"Port {port} is already in use by this service",
                code="YT_PORT_IN_USE")
        EXCLUSIVE_PORTS.add(port)
        try:
            state = _secrets.token_urlsafe(16)
            redirect_uri = f"{OAUTH_REDIRECT_HOST}:{port}/"
            client_id, _client_secret = self.credentials()
            # PKCE (RFC 7636, S256): the loopback redirect is plain HTTP, so
            # another local process could in principle observe the code. The
            # verifier never leaves this process except in the token exchange,
            # which makes an intercepted code useless.
            code_verifier = _secrets.token_urlsafe(48)
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(code_verifier.encode("ascii")).digest()
            ).decode("ascii").rstrip("=")
            qs = urllib.parse.urlencode({
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": self.SCOPE,
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            })
            auth_url = f"{OAUTH_AUTH_BASE}?{qs}"
            # AUTOMATION CHANNEL: the consent URL always goes to stderr,
            # unconditionally. The Flutter app surfaces it from captured
            # engine logs; automation (E2E) reads it from there too.
            print(f"NCLIP-OAUTH-URL {auth_url}", file=sys.stderr, flush=True)
            try:
                import webbrowser
                webbrowser.open(auth_url)
            except Exception as exc:  # headless: give the user the URL
                LOGGER.warning("webbrowser failed (%s); user must open manually", exc)
            # accept_one verifies the state parameter against this value.
            code = server.accept_one(expected_state=state)
            return self.complete_authorize(code, redirect_uri,
                                           code_verifier=code_verifier)
        finally:
            EXCLUSIVE_PORTS.discard(port)
            server.close()

    def complete_authorize(self, code: str, redirect_uri: str,
                           code_verifier: Optional[str] = None) -> Dict[str, Any]:
        """Exchange the authorization code; store the grant via SecretsService."""
        if not code or not redirect_uri:
            raise InvalidParamsError("code and redirect_uri are required")
        client_id, client_secret = self.credentials()
        fields = {
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        if code_verifier:
            fields["code_verifier"] = code_verifier
        body = urllib.parse.urlencode(fields).encode("utf-8")
        endpoints = effective_endpoints()
        resp = http_json_call(
            endpoints["token"], "POST", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"})
        if resp["status"] != 200:
            payload = resp["json"]
            detail = (payload.get("error_description")
                      or payload.get("error") or "token exchange failed")
            raise EngineError(f"Token exchange failed ({resp['status']}): {detail}",
                              code="YT_TOKEN_EXCHANGE_FAILED")
        payload = resp["json"]
        refresh_token = payload.get("refresh_token")
        if not refresh_token:
            raise EngineError(
                "No refresh_token in token response — re-run with "
                "prompt=consent, access_type=offline",
                code="YT_TOKEN_EXCHANGE_FAILED")
        self._persist_grant(payload, refresh_token)
        return self.status()

    # -------------------------------------------------------------- helpers
    def _fetch_account_email(self) -> Optional[str]:
        """Fetch the account email via userinfo; None on any failure.

        This is a nice-to-have on connect: a failure must never abort a
        successful token exchange, so every error path returns None.
        """
        url = effective_endpoints()["userinfo"]
        try:
            token = self._refresh_access_token()["access_token"]
        except EngineError as exc:
            LOGGER.warning("userinfo skipped (token refresh failed): %s", exc)
            return None
        resp = http_json_call(url, headers={"Authorization": f"Bearer {token}"},
                              timeout=10.0)
        if resp["status"] == 200:
            email = resp["json"].get("email")
            return cap_string(str(email), 120) if email else None
        LOGGER.warning("userinfo HTTP %s", resp["status"])
        return None

    def _fetch_channel(self) -> Optional[Dict[str, str]]:
        """Resolve the publishing channel once, at connect time.

        ``channels?mine=true`` costs one quota unit; calling it per upload
        would waste quota for a value that never changes, so the result is
        cached in the vault with the grant. Any failure returns None: not
        knowing the channel name must never fail a successful connect.
        """
        try:
            token = self._refresh_access_token()["access_token"]
        except EngineError as exc:
            LOGGER.warning("channel lookup skipped (no token): %s", exc)
            return None
        params = urllib.parse.urlencode({"part": "snippet", "mine": "true"})
        try:
            resp = http_json_call(
                f"{effective_endpoints()['channel']}?{params}",
                headers={"Authorization": f"Bearer {token}"}, timeout=10.0)
        except EngineError as exc:
            LOGGER.warning("channel lookup failed: %s", exc)
            return None
        if resp["status"] != 200:
            LOGGER.warning("channel lookup HTTP %s", resp["status"])
            return None
        items = resp["json"].get("items") or []
        if not items:
            return None
        snippet = items[0].get("snippet") or {}
        return {"id": cap_string(str(items[0].get("id") or ""), 64),
                "title": cap_string(str(snippet.get("title") or ""), 120)}

    def _refresh_access_token(self) -> Dict[str, Any]:
        """Exchange the stored refresh token for a fresh access token."""
        protected = self._secrets.load()
        refresh_token = protected.get("refresh_token")
        if not refresh_token:
            raise EngineError("Stored grant has no refresh token",
                              code="YT_NOT_CONNECTED")
        client_id, client_secret = self.credentials()
        body = urllib.parse.urlencode({
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }).encode("utf-8")
        resp = http_json_call(
            effective_endpoints()["token"], "POST", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"})
        if resp["status"] != 200:
            payload = resp["json"]
            detail = (payload.get("error_description")
                      or payload.get("error") or f"HTTP {resp['status']}")
            code = "YT_REFRESH_FAILED"
            if detail == "invalid_grant":
                code = "YT_GRANT_REVOKED"
            raise EngineError(f"Token refresh failed: {detail}", code=code)
        payload = resp["json"]
        access = payload.get("access_token")
        if not access:
            raise EngineError("Token refresh returned no access_token",
                              code="YT_REFRESH_FAILED")
        # Store the long-lived grant; never persist access tokens. Everything
        # else in the vault (the OAuth client, channel identity, account email)
        # is carried over: re-saving only the refresh token used to erase the
        # client and force a bogus "not configured" state after every refresh.
        preserved = {key: value for key, value in protected.items()
                     if key not in ("last_access_token", "expires_in")}
        preserved["refresh_token"] = refresh_token
        self._secrets.save(preserved)
        return {"access_token": access,
                "expires_in": int(payload.get("expires_in") or 3600)}

    # --------------------------------------------------------------- status
    def access_token_for_read(self) -> str:
        """Refresh and return a short-lived access token for read APIs.

        Analytics must not construct its own OAuth authority and must never
        persist access tokens. This reuses the vault's refresh grant without
        rewriting it on every read sync.
        """
        protected = self._secrets.load()
        refresh_token = protected.get("refresh_token")
        if not refresh_token:
            raise EngineError("Stored grant has no refresh token",
                              code="YT_NOT_CONNECTED")
        client_id, client_secret = self.credentials()
        body = urllib.parse.urlencode({
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }).encode("utf-8")
        resp = http_json_call(
            effective_endpoints()["token"], "POST", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"})
        if resp["status"] != 200:
            payload = resp["json"]
            detail = (payload.get("error_description")
                      or payload.get("error") or f"HTTP {resp['status']}")
            raise EngineError(
                f"Token refresh failed: {detail}",
                code=("YT_GRANT_REVOKED" if detail == "invalid_grant"
                      else "YT_REFRESH_FAILED"))
        access = resp["json"].get("access_token")
        if not access:
            raise EngineError("Token refresh returned no access_token",
                              code="YT_REFRESH_FAILED")
        return str(access)

    def status(self) -> Dict[str, Any]:
        """Connect status; `connected` only after a REAL successful refresh.

        Always carries `configured`, the connected channel and the account
        email, so the UI can say "add a client first" instead of showing a
        Connect button that cannot possibly succeed.
        """
        if not self.configured():
            # The vault state stays exactly as stored (`none`, `stale`, ...);
            # `configured` is the separate fact that says whether connecting
            # and publishing are even possible on this machine.
            base = dict(self._secrets.status(refresher=None) or {})
            base.update({
                "configured": False,
                "channel_id": None,
                "channel_title": None,
                "account_email": None,
                "detail": "No YouTube OAuth client is configured yet. Add your "
                          "Google desktop client ID and secret in Settings.",
            })
            return base
        base = dict(self._secrets.status(
            refresher=lambda protected: self._refresh_with(protected)) or {})
        stored = self._stored()
        base["configured"] = True
        base["channel_id"] = stored.get("channel_id")
        base["channel_title"] = stored.get("channel_title")
        base["account_email"] = stored.get("account_email")
        return base

    def channel(self) -> Dict[str, Optional[str]]:
        """The channel this grant publishes to, resolved once and cached.

        Normally filled at connect time. A grant stored before channel
        discovery existed (or one whose lookup failed then) is resolved on
        first use and written back, so the publication ledger can always name
        the channel that received a video. The lookup costs one quota unit
        and happens at most once per stored identity.
        """
        stored = self._stored()
        if stored.get("channel_id"):
            return {"id": stored.get("channel_id"),
                    "title": stored.get("channel_title")}
        if not stored.get("refresh_token") or not self.configured():
            return {"id": None, "title": None}
        found = self._fetch_channel()
        if not found or not found.get("id"):
            return {"id": None, "title": None}
        updated = dict(stored)
        updated.pop("last_access_token", None)
        updated.pop("expires_in", None)
        updated["channel_id"] = found["id"]
        updated["channel_title"] = found.get("title") or ""
        try:
            self._secrets.save(updated)
        except EngineError as exc:  # publishing must not fail over a label
            LOGGER.warning("Could not cache the channel identity: %s", exc)
        return {"id": found["id"], "title": found.get("title")}

    def _refresh_with(self, protected: Dict[str, Any]) -> None:
        """Attempt a token refresh for status(); raises on failure.

        Kept separate so status() only decides, never swallows: whatever this
        raises lands in the status detail verbatim.
        """
        client_id, client_secret = self.credentials()
        body = urllib.parse.urlencode({
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": protected.get("refresh_token") or "",
            "grant_type": "refresh_token",
        }).encode("utf-8")
        resp = http_json_call(
            effective_endpoints()["token"], "POST", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"}, timeout=10.0)
        if resp["status"] != 200:
            payload = resp["json"]
            detail = (payload.get("error_description")
                      or payload.get("error") or f"HTTP {resp['status']}")
            raise EngineError(f"Token refresh failed: {detail}",
                              code=("YT_GRANT_REVOKED" if detail == "invalid_grant"
                                    else "YT_REFRESH_FAILED"))
        if not resp["json"].get("access_token"):
            raise EngineError("Token refresh returned no access_token",
                              code="YT_REFRESH_FAILED")

    # -------------------------------------------------------- upload config
    @staticmethod
    def _validate_metadata(meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Validate/normalize the `snippet` and `status` YouTube expects.

        Platform limits are enforced here, before any byte is sent: title 100
        chars, description 5000, tags 30 items / 500 characters total
        (commas and shell-quoted spaces count, per the Data API), a numeric
        category id, the three privacy values, a BCP-47 language, and a
        schedule that is a real future instant with privacy forced private.

        The result also carries the non-API fields (`publish_at`,
        `playlist_id`, `warnings`, `unsupported`) so the ledger and the UI can
        be honest about what was and was not sent. Nothing is dropped
        silently: an unsupported field is reported by name.
        """
        meta = dict(meta or {})
        warnings: List[str] = []
        title = cap_string(str(meta.get("title") or ""), 100).strip()
        if not title:
            raise InvalidParamsError("title is required (YouTube rejects empty)")
        if _ANGLE_RE.search(title):
            raise InvalidParamsError(
                "title cannot contain < or >; YouTube rejects those characters")
        description = cap_string(str(meta.get("description") or ""), 5000)
        if _ANGLE_RE.search(description):
            raise InvalidParamsError(
                "description cannot contain < or >; YouTube rejects those "
                "characters")
        tags = meta.get("tags") or []
        if not isinstance(tags, list):
            raise InvalidParamsError("tags must be a list of strings")
        clean_tags = [cap_string(str(t).strip(), 100)
                      for t in tags[:30] if str(t).strip()]
        if len(tags) > 30:
            warnings.append("Only the first 30 tags are sent.")
        # The Data API counts commas between tags and the quotes around tags
        # containing spaces, so the check uses the same representation.
        counted = ",".join(f'"{t}"' if " " in t else t for t in clean_tags)
        if len(counted) > 500:
            raise InvalidParamsError(
                "Combined tags exceed YouTube's 500-character limit "
                f"({len(counted)} characters including separators)")
        category_id = str(meta.get("categoryId") or "").strip()
        if category_id and not category_id.isdigit():
            raise InvalidParamsError("categoryId must be a numeric string")
        snippet: Dict[str, Any] = {
            "title": title,
            "description": description,
            "tags": clean_tags,
        }
        # The Data API marks categoryId as required on insert. Older NoClip
        # records may not have one, so it is a warning (the UI preselects it
        # and will not upload without it) rather than a hard failure that
        # would strand existing autopost enrollments.
        if category_id:
            snippet["categoryId"] = category_id
        else:
            warnings.append(
                "No category chosen. YouTube marks snippet.categoryId as "
                "required on insert; pick one before publishing.")
        language = str(meta.get("defaultLanguage") or "").strip()
        if language:
            if not LANGUAGE_RE.match(language):
                raise InvalidParamsError(
                    "defaultLanguage must be a BCP-47 tag such as en or en-US")
            snippet["defaultLanguage"] = language
        audio_language = str(meta.get("defaultAudioLanguage") or "").strip()
        if audio_language:
            if not LANGUAGE_RE.match(audio_language):
                raise InvalidParamsError(
                    "defaultAudioLanguage must be a BCP-47 tag such as en")
            snippet["defaultAudioLanguage"] = audio_language
        status: Dict[str, Any] = {
            "privacyStatus": "private", "selfDeclaredMadeForKids": False}
        privacy = str(meta.get("privacyStatus") or "private").strip().lower()
        if privacy not in VIDEO_STATUSES:
            raise InvalidParamsError(
                f"privacyStatus must be one of {VIDEO_STATUSES}")
        status["privacyStatus"] = privacy
        if meta.get("selfDeclaredMadeForKids") is True:
            status["selfDeclaredMadeForKids"] = True
        publish_at = str(meta.get("publishAt") or "").strip()
        normalized_publish_at: Optional[str] = None
        if publish_at:
            normalized_publish_at = _normalize_publish_at(publish_at)
            # Documented rule: publishAt is only valid while private and
            # never-published; it also implies private until that instant.
            if status["privacyStatus"] != "private":
                warnings.append(
                    "A scheduled video must be private; privacy was set to "
                    "private for the schedule.")
            status["privacyStatus"] = "private"
            status["publishAt"] = normalized_publish_at
        playlist_id = str(meta.get("playlistId") or "").strip()
        unsupported: List[str] = []
        if playlist_id:
            # playlistItems.insert needs a broader OAuth scope than the
            # upload-only grant this build requests. Recorded, never applied.
            unsupported.append(
                "playlistId is stored but not applied: playlist assignment "
                "needs the youtube scope, which this build does not request.")
        return {
            "snippet": snippet,
            "status": status,
            "publish_at": normalized_publish_at,
            "playlist_id": playlist_id or None,
            "warnings": warnings,
            "unsupported": unsupported,
        }

    @staticmethod
    def validate_thumbnail(path: str) -> Dict[str, Any]:
        """Check a thumbnail file against the Data API's constraints.

        Returns {ok, width, height, size, mime, warnings}; raises
        InvalidParamsError for anything YouTube would refuse, so the UI can
        say exactly why before an upload is attempted.
        """
        if not path or not os.path.isfile(path):
            raise InvalidParamsError("thumbnail file not found")
        size = os.path.getsize(path)
        if size <= 0:
            raise InvalidParamsError("thumbnail file is empty")
        if size > THUMB_MAX_BYTES:
            raise InvalidParamsError(
                f"thumbnail is {size / (1024 * 1024):.1f} MB; YouTube's "
                "limit is 50 MB")
        with open(path, "rb") as handle:
            head = handle.read(4 * 1024 * 1024)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            mime = "image/png"
        elif head[:2] == b"\xff\xd8":
            mime = "image/jpeg"
        else:
            raise InvalidParamsError(
                "thumbnail must be a JPEG or PNG image")
        dimensions = image_dimensions(head)
        if not dimensions:
            raise InvalidParamsError(
                "thumbnail dimensions could not be read; the file may be "
                "truncated")
        width, height = dimensions
        if width < THUMB_MIN_WIDTH or height < THUMB_MIN_HEIGHT:
            raise InvalidParamsError(
                f"thumbnail is {width}x{height}; YouTube needs at least "
                f"{THUMB_MIN_WIDTH}x{THUMB_MIN_HEIGHT}")
        warnings: List[str] = []
        if (width, height) != THUMB_RECOMMENDED:
            warnings.append(
                f"{width}x{height} will be resized; YouTube recommends "
                "1280x720 (16:9).")
        return {"ok": True, "width": width, "height": height,
                "size": size, "mime": mime, "warnings": warnings}

    def set_thumbnail(self, video_id: str, path: str) -> Dict[str, Any]:
        """Upload a custom thumbnail with thumbnails.set (scope: upload).

        Success is only reported when YouTube answered 2xx; any other answer
        raises with its HTTP status, so the ledger never says "uploaded" on a
        guess. Thumbnail failure is independent of the video upload and can be
        retried by itself.
        """
        video = str(video_id or "").strip()
        if not video:
            raise InvalidParamsError("video_id is required for a thumbnail")
        check = self.validate_thumbnail(path)
        with open(path, "rb") as handle:
            data = handle.read()
        token = self._fresh_access_token()
        url = (f"{effective_endpoints()['thumb']}?"
               + urllib.parse.urlencode({"videoId": video,
                                          "uploadType": "media"}))
        resp = http_json_call(
            url, "POST", body=data,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": check["mime"],
                     "Content-Length": str(len(data))},
            timeout=60.0)
        if resp["status"] not in (200, 201):
            detail = ""
            payload = resp["json"]
            if isinstance(payload, dict):
                error = payload.get("error") or {}
                detail = (error.get("message") if isinstance(error, dict) else "") or ""
            raise EngineError(
                f"YouTube refused the thumbnail (HTTP {resp['status']})"
                + (f": {detail}" if detail else ""),
                code="YT_THUMBNAIL_FAILED")
        return {"video_id": video, "uploaded": True,
                "width": check["width"], "height": check["height"],
                "size": check["size"], "mime": check["mime"],
                "warnings": check["warnings"]}

    @staticmethod
    def _downscale_init(req_body: bytes, meta: Dict[str, Any]) -> bytes:
        """Build the resumable-session `uploadIndexPath` JSON header.

        Kept tiny: session init JSON is sent as the request body, file bytes
        stream separately. `_downscale_init` is the seam the size accounting
        uses for logging — it exists so the body is built in exactly one
        place.
        """
        return json.dumps({
            "snippet": meta["snippet"],
            "status": meta["status"],
        }, ensure_ascii=False).encode("utf-8")

    # ------------------------------------------------------- resumable upload
    def _resume_offset_or_raise(self, session_url: str, access_token: str,
                                file_size: int) -> int:
        """On retry: ask the server exactly which byte it holds.

        A session that has silently vanished (common with long-lived sessions
        subject to server-side garbage collection) surfaces as
        YT_SESSION_EXPIRED, which is in the non-retryable set — a vanished
        session needs a NEW session, and this attempt loop performs retries
        within one session lifetime only.
        """
        try:
            kind, value = self._check_resumable(session_url, access_token,
                                                file_size)
        except EngineError as exc:
            if exc.code == "YT_UPLOAD_FAILED":
                # Retryable server hiccup on the status call itself.
                raise EngineError(str(exc), code="YT_NETWORK_ERROR") from exc
            raise
        if kind == "done":
            raise EngineError(
                "Session reports completed but no video id was recorded",
                code="YT_UPLOAD_FAILED")
        return int(value or 0)
    def _initiate_session(self, file_size: int, meta: Dict[str, Any],
                          access_token: str) -> str:
        """Create a resumable upload session; returns the Location URL."""
        body = self._downscale_init(UPLOAD_CHUNK_BYTES, meta)
        req = urllib.request.Request(
            effective_endpoints()["upload"],
            data=body,
            method="POST")
        req.add_header("Authorization", f"Bearer {access_token}")
        req.add_header("Content-Type", "application/json; charset=UTF-8")
        req.add_header("Content-Length", str(len(body)))
        req.add_header("X-Upload-Content-Length", str(file_size))
        req.add_header("X-Upload-Content-Type", "video/mp4")
        req.add_header("Accept", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                location = resp.headers.get("Location") or resp.headers.get("location")
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            detail = raw.decode("utf-8", "replace")[:300]
            # 4xx will not improve by retrying (auth, quota, metadata);
            # only 5xx gets a fresh attempt from the retry loop.
            code = ("YT_UPLOAD_INIT_FAILED" if exc.code < 500
                    else "YT_UPLOAD_SERVER_ERROR")
            raise EngineError(
                f"Upload session init failed ({exc.code}): {detail}",
                code=code)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise EngineError(f"Upload session init: network error: {exc}",
                              code="YT_NETWORK_ERROR")
        if status != 200 or not location:
            raise EngineError(
                f"Upload session init returned {status} without a Location",
                code="YT_UPLOAD_INIT_FAILED")
        return location

    def _check_resumable(self, session_url: str, access_token: str,
                         file_size: int) -> Tuple[str, Optional[int]]:
        """PUT with Content-Range: bytes */<size> to ask 'where were we?' shot.

        Returns ('done', video_id) when the server has everything, or
        ('resume', next_byte) when it wants more. A 404 here would mean the
        session was abandoned - surfaced as YT_SESSION_EXPIRED.
        """
        req = urllib.request.Request(session_url, data=b"", method="PUT")
        req.add_header("Authorization", f"Bearer {access_token}")
        req.add_header("Content-Range", f"bytes */{file_size}")
        req.add_header("Content-Length", "0")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                return "done", payload.get("id")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise EngineError(
                    "Resumable session gone (404) — must restart from scratch",
                    code="YT_SESSION_EXPIRED")
            if exc.code == 308:
                # Expected live-resume answer, not an error response.
                rng = exc.headers.get("Range") or ""
                try:
                    next_byte = int(rng.rsplit("=", 1)[-1].split("-")[-1]) + 1
                except (ValueError, IndexError):
                    next_byte = 0
                return "resume", next_byte
            raw = exc.read()
            detail = raw.decode("utf-8", "replace")[:300]
            raise EngineError(
                f"Session status check failed ({exc.code}): {detail}",
                code="YT_UPLOAD_FAILED")
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise EngineError(f"Session status check: network error: {exc}",
                              code="YT_NETWORK_ERROR")

    def _put_chunk(self, session_url: str, access_token: str, chunk: bytes,
                   offset: int, file_size: int) -> Tuple[str, Any]:
        """Send one chunk. Returns ('resume', next_byte) | ('done', video_id).

        HTTP 308 + Range: bytes=0-<end> is the expected answer while the
        server still wants more; 200/201 with a video resource body means
        the upload completed.
        """
        req = urllib.request.Request(session_url, data=chunk, method="PUT")
        req.add_header("Authorization", f"Bearer {access_token}")
        req.add_header("Content-Type", "video/mp4")
        last = offset + len(chunk)
        if last >= file_size:
            req.add_header("Content-Range",
                           f"bytes {offset}-{last - 1}/{file_size}")
        else:
            req.add_header("Content-Range",
                           f"bytes {offset}-{last - 1}/*")
        req.add_header("Content-Length", str(len(chunk)))
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                return "done", payload.get("id")
        except urllib.error.HTTPError as exc:
            if exc.code == 308:
                rng = exc.headers.get("Range") or ""
                try:
                    next_byte = int(rng.rsplit("=", 1)[-1].split("-")[-1]) + 1
                except (ValueError, IndexError):
                    raise EngineError(
                        "308 without a usable Range header",
                        code="YT_UPLOAD_FAILED") from None
                return "resume", next_byte
            raw = exc.read()
            detail = raw.decode("utf-8", "replace")[:300]
            raise EngineError(
                f"Chunk upload failed ({exc.code}): {detail}",
                code="YT_UPLOAD_FAILED")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise EngineError(f"Chunk upload: network error: {exc}",
                              code="YT_NETWORK_ERROR")
        except json.JSONDecodeError as exc:
            raise EngineError(f"Chunk response was not JSON: {exc}",
                              code="YT_UPLOAD_FAILED")

    def upload_render(self, job: Any, path: str,
                      metadata: Optional[Dict[str, Any]] = None,
                      on_session: Optional[Callable[[str], None]] = None
                      ) -> Dict[str, Any]:
        """Resumable upload with progress, cooperative cancel, retry.

        One access token per attempt (re-fetched on retry). Chunk offsets
        always come from the SERVER (308 Range), so a mid-run failure
        resumes from exactly what YouTube holds, never a local guess.

        `on_session` is told the resumable session URL as soon as it exists,
        so the ledger can later ask the SERVER whether that session was
        accepted — the only safe way to decide whether a retry is allowed.
        """
        meta = self._validate_metadata(metadata)
        if not os.path.isfile(path):
            raise InvalidParamsError(f"Render file not found: {path}")
        file_size = os.path.getsize(path)
        if file_size <= 0:
            raise InvalidParamsError("Render file is empty")
        attempt = 0
        while True:
            try:
                return self._upload_once(job, path, file_size, meta, attempt,
                                         on_session=on_session)
            except EngineError as exc:
                if attempt >= len(RETRY_DELAYS_S):
                    raise
                if exc.code in NON_RETRYABLE_CODES:
                    raise
                delay = RETRY_DELAYS_S[attempt]
                attempt += 1
                LOGGER.warning(
                    "Upload attempt %d failed (%s); retrying in %.0fs: %s",
                    attempt, exc.code, delay, exc)
                self._sleep_with_cancel(job, delay)

    def _upload_once(self, job: Any, path: str, file_size: int,
                     meta: Dict[str, Any], attempt: int,
                     on_session: Optional[Callable[[str], None]] = None
                     ) -> Dict[str, Any]:
        access_token = self._fresh_access_token()
        session_url = self._initiate_session(file_size, meta, access_token)
        if on_session is not None:
            try:
                on_session(session_url)
            except Exception:  # a ledger write must not stop the upload
                LOGGER.exception("Could not record the upload session")
        try:
            sent = 0 if attempt == 0 else self._resume_offset_or_raise(
                session_url, access_token, file_size)
            job.update(progress=(sent / file_size) * 100.0,
                       message=f"Uploading to YouTube (attempt {attempt + 1})")
            with open(path, "rb") as handle:
                handle.seek(sent)
                while True:
                    job.check_cancel()
                    chunk = handle.read(UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break  # EOF: server already signalled done via _put_chunk
                    kind, value = self._put_chunk(
                        session_url, access_token, chunk, sent, file_size)
                    if kind == "done":
                        job.update(progress=100.0,
                                   message="Upload accepted by YouTube")
                        return {"video_id": value, "session_url": session_url,
                                "bytes_sent": file_size}
                    sent = value
                    if sent > 0 and file_size > 0:
                        job.update(progress=min(99.0, 100.0 * sent / file_size),
                                   message=f"Uploaded {sent / (1024 * 1024):.1f} MB")
                raise EngineError(
                    "Upload stream ended without a completion answer",
                    code="YT_UPLOAD_FAILED")
        except EngineError as exc:
            # The session URL is what makes an uncertain timeout recoverable:
            # the ledger stores it and asks the server before any retry.
            exc.details = dict(exc.details or {})
            exc.details.setdefault("session_url", session_url)
            exc.details.setdefault("file_size", file_size)
            raise

    def session_status(self, session_url: str, file_size: int) -> Dict[str, Any]:
        """Ask a resumable session whether it already holds a whole video.

        This is the reconciliation step that prevents duplicate uploads after
        an uncertain network failure. A 200/201 means YouTube ACCEPTED the
        file (its body carries the video id); 308 means the session is still
        alive at a known offset and is safe to resume; 404/410 means the
        session is gone and nothing was published, so a fresh upload is safe.
        """
        if not session_url:
            return {"state": "gone", "detail": "No upload session recorded"}
        token = self._fresh_access_token()
        req = urllib.request.Request(session_url, data=b"", method="PUT")
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Content-Length", "0")
        req.add_header("Content-Range", f"bytes */{int(file_size)}")
        response_range = ""
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                status = resp.status
                raw = resp.read()
                response_range = resp.headers.get("Range") or ""
        except urllib.error.HTTPError as exc:
            status = exc.code
            response_range = exc.headers.get("Range") or "" if exc.headers else ""
            try:
                raw = exc.read()
            except Exception:
                raw = b""
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise EngineError(
                f"Could not reconcile the upload session: {exc}",
                code="YT_NETWORK_ERROR") from exc
        if status in (200, 201):
            try:
                payload = json.loads(raw.decode("utf-8", "replace") or "{}")
            except json.JSONDecodeError:
                payload = {}
            return {"state": "done", "video_id": str(payload.get("id") or "")}
        if status == 308:
            held = 0
            match = re.search(r"bytes=(\d+)-(\d+)/", response_range)
            if match:
                held = int(match.group(2)) + 1
            return {"state": "active", "offset": held,
                    "detail": "The session is alive but incomplete"}
        if status in (404, 410):
            return {"state": "gone",
                    "detail": "YouTube no longer holds this upload session"}
        raise EngineError(
            f"Session status check failed (HTTP {status})",
            code="YT_UPLOAD_FAILED")

    def _fresh_access_token(self) -> str:
        """One access token for one upload attempt."""
        return self._refresh_access_token()["access_token"]

    @staticmethod
    def _sleep_with_cancel(job: Any, seconds: float) -> None:
        """Retry backoff that wakes up early when a cancel arrives."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            job.check_cancel()
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
    def _persist_grant(self, token_payload: Dict[str, Any],
                       refresh_token: str) -> None:
        protected: Dict[str, Any] = {"refresh_token": refresh_token}
        if token_payload.get("access_token"):
            protected["last_access_token"] = token_payload["access_token"]
        if token_payload.get("expires_in"):
            protected["expires_in"] = token_payload["expires_in"]
        email = self._fetch_account_email()
        if email:
            protected["account_email"] = cap_string(email, 120)
        channel = self._fetch_channel()
        if channel and channel.get("id"):
            protected["channel_id"] = channel["id"]
            protected["channel_title"] = channel.get("title") or ""
        self._secrets.save(protected)

    # --------------------------------------------------------------- publish
    def publish(self, path: str, metadata: Optional[Dict[str, Any]] = None,
                job: Any = None, wait_s: float = 0.75) -> Dict[str, Any]:
        """Upload + start polling; the complete, honest publish flow.

        GATE: refuses to run unless status()=='connected', i.e. a real token
        refresh has just succeeded — never publishes on a guess.
        """
        gate = self.status()
        if not gate.get("configured"):
            raise EngineError(
                "Publish needs a YouTube OAuth client first; add one in "
                "Settings and connect your channel.", code="YT_NOT_CONFIGURED")
        if gate["status"] != "connected":
            raise EngineError(
                "Publish requires a verified connection (real token refresh); "
                f"current status is {gate['status']}. {gate.get('detail', '')}",
                code="YT_NOT_CONNECTED")
        return self.upload_render(job or FakeMinimalJob(), path, metadata)

    # ------------------------------------------------- processing-status poll
    def poll_processing_status(self, video_id: str,
                               timeout_s: float = 180.0,
                               interval_s: float = 5.0) -> Dict[str, Any]:
        """Poll videos?part=processingDetails,status until processed/failed.

        Returns the honest terminal state; NEVER confuses 'poll timed out'
        with 'succeeded' — timing out is its own returned state ('timeout'),
        and failed uploadStatus surfaces immediately.
        """
        deadline = time.monotonic() + timeout_s
        last_detail = ""
        # Every probe is a quota-costing videos.list call, and transcoding can
        # take minutes: poll eagerly at first, then back off so a long wait
        # costs a handful of units instead of a fixed-interval stream.
        sleep_s = max(1.0, float(interval_s))
        while True:
            state = self._processing_probe(video_id)
            last_detail = state.get("detail") or ""
            if state["state"] != "processing":
                return state
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "state": "timeout",
                    "uploadStatus": state.get("uploadStatus") or "",
                    "privacyStatus": state.get("privacyStatus"),
                    "publishAt": state.get("publishAt"),
                    "detail": last_detail or "Processing still ongoing",
                }
            time.sleep(min(sleep_s, remaining))
            sleep_s = min(sleep_s * 1.6, 30.0)

    def _processing_probe(self, video_id: str) -> Dict[str, Any]:
        endpoints = effective_endpoints()["video"]
        params = urllib.parse.urlencode({
            "part": "processingDetails,status",
            "id": video_id,
        })
        token = self._fresh_access_token()
        resp = http_json_call(
            f"{endpoints}?{params}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0)
        if resp["status"] == 403:
            raise EngineError(
                "YouTube API refused the processing-status request (403; "
                "quota or permissions)", code="YT_FORBIDDEN")
        if resp["status"] == 404:
            raise EngineError(f"Unknown video id: {video_id}",
                              code="YT_VIDEO_NOT_READY")
        if resp["status"] != 200:
            raise EngineError(
                f"Processing-status probe failed (HTTP {resp['status']})",
                code="YT_UPLOAD_FAILED")
        items = resp["json"].get("items") or []
        if not items:
            # New uploads can take a moment to appear in the API: treat as
            # processing until it shows up (the poll loop decides timeout).
            return {"state": "processing", "uploadStatus": "",
                    "detail": "Video not visible to the API yet"}
        item = items[0]
        raw_status = item.get("status") or {}
        upload_status = raw_status.get("uploadStatus") or ""
        privacy_status = raw_status.get("privacyStatus") or ""
        publish_at = raw_status.get("publishAt") or ""
        processing = (item.get("processingDetails") or {}).get("processingStatus") or ""
        if upload_status in ("rejected", "failed"):
            reasons = [e.get("reason") or e.get("message") or "unknown"
                       for e in ((item.get("status") or {}).get("failureReason")
                                 and [{"reason": item["status"].get("failureReason")}]
                                 or [])]
            return {
                "state": "failed",
                "uploadStatus": upload_status,
                "privacyStatus": privacy_status,
                "publishAt": publish_at,
                "detail": ", ".join(reasons) or f"Upload {upload_status}",
            }
        if processing == "succeeded" and upload_status == "processed":
            return {"state": "processed", "uploadStatus": upload_status,
                    "privacyStatus": privacy_status, "publishAt": publish_at,
                    "detail": "Processing complete"}
        if upload_status == "processed":
            return {"state": "processed", "uploadStatus": upload_status,
                    "privacyStatus": privacy_status, "publishAt": publish_at,
                    "detail": "Processing complete"}
        return {
            "state": "processing",
            "uploadStatus": upload_status,
            "privacyStatus": privacy_status,
            "publishAt": publish_at,
            "detail": f"processingStatus={processing or '?'} uploadStatus={upload_status or '?'}",
        }
