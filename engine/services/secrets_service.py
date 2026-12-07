"""Phase 8 — DPAPI-protected YouTube OAuth credentials.

This service owns NOTHING that already works. Storage, projects, campaigns
and compliance are untouched; publishing needs a secret vault, and Windows
DPAPI (CurrentUser scope) is the honest local-first mechanism: encryption
keys belong to the Windows user, so a copied blob is opaque on any other
account or machine.

The blob is a versioned envelope:
    DP-API-v1 | json({scope, protected:{k:v}, nonce, created_at})
`nonce` is timestamp + os.urandom(8).hex(); it makes a re-encrypt produce a
new envelope (never byte-identical) without pretending to be dedicated key
material. The misnamed `encoded` field is NOT a token — DPAPI refuses to
decrypt tampered blobs (typical err 13/winerror -2146893813), so there is no
offline way to mint a value that passes; only the same Windows user, via
CryptUnprotectData, gets the real envelope.

The scope (youtube.upload + openid/email/profile) is stored inside the
encrypted envelope. When the code's OAuth scope changes, a stale envelope
must NOT be trusted: scope mismatch → the stored grant is considered dead
and reports `stale`, forcing a reconnect. `connected` is only reported when
a refresh token actually decrypts, the scope matches, and the token is
refreshed OK.
"""
from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import time
from ctypes import wintypes
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError

LOGGER = logging.getLogger("engine.secrets")

SERVICE_SCHEMA_VERSION = 1

#: Port chosen for the Phase 8 loopback OAuth redirect... (see YoutubeService).
OAUTH_PORT_ENV = "NCLIP_YT_OAUTH_PORT"

# ---------------------------------------------------------------------------
# DPAPI helpers (ctypes, crypt32). pywin32 is NOT assumed.
# ---------------------------------------------------------------------------

_CRYPT_PROTECT = None
_CRYPT_UNPROTECT = None

#: Entropy description only — optional salt the caller can supply. NOT used
#: to transform the plaintext header, so a scope change doesn't leave the
#: header unreadable. Never logged.
_ENTROPY = b"NoClip-YT-OAuth-v1"


def _dpapi_protect(plaintext: bytes) -> bytes:
    """CryptProtectData CurrentUser; raises EngineError(SECRET_OP) on failure."""
    global _CRYPT_PROTECT
    if _CRYPT_PROTECT is None:
        _CRYPT_PROTECT = ctypes.WinDLL("crypt32")

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _pack(buf: bytes) -> _BLOB:
        return _BLOB(
            len(buf),
            ctypes.cast(ctypes.create_string_buffer(buf, len(buf)),
                        ctypes.POINTER(ctypes.c_char)))

    bin_ = _pack(plaintext)
    out = _BLOB()
    ok = _CRYPT_PROTECT.CryptProtectData(
        ctypes.byref(bin_),       # pDataIn
        _ENTROPY,                 # szDataDescr (description string, optional)
        None,                     # optional entropy: None (this build)
        None,                     # reserved
        None,                     # prompt struct
        0,                        # dwFlags: CurrentUser, no UI
        ctypes.byref(out))
    if not ok:
        raise EngineError(
            "Windows DPAPI CryptProtectData failed",
            code="SECRET_OP_FAILED")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.WinDLL("kernel32").LocalFree(out.pbData)


def _dpapi_unprotect(blob: bytes) -> bytes:
    """Inverse of protect; raises EngineError(SECRET_OP_FAILED) on failure."""
    global _CRYPT_UNPROTECT
    if _CRYPT_UNPROTECT is None:
        _CRYPT_UNPROTECT = ctypes.WinDLL("crypt32")

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    blob_in = _BLOB(
        len(blob),
        ctypes.cast(ctypes.create_string_buffer(blob, len(blob)),
                    ctypes.POINTER(ctypes.c_char)))
    out = _BLOB()
    ok = _CRYPT_UNPROTECT.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,                    # ppszDataDescr (out)
        None,                    # optional entropy
        None,                    # reserved
        None,                    # prompt struct
        0,
        ctypes.byref(out))
    if not ok:
        # Tampered or wrong Windows user: winerror -2146893813 (NTE_BAD...).
        raise EngineError(
            "Windows DPAPI refused this blob (wrong user or corrupted)",
            code="SECRET_WRONG_USER")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.WinDLL("kernel32").LocalFree(out.pbData)


def _now_iso() -> str:
    """UTC second-precision stamp: shells and UI only ever show this."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class SecretsService:
    """DPAPI-backed storage for the YouTube OAuth grant.

    Files:
        <data_root>/secrets/yt_oauth.json      metadata (plaintext, safe)
        <data_root>/secrets/yt_oauth.blob      DPAPI blob (CurrentUser)

    Connect statuses (honest, never guessed):
        none       no grant stored yet
        stale      grant stored, but its OAuth scope no longer matches this
                   build's scope; reconnect required
        unknown    grant stored + scope OK, but the latest refresh attempt
                   failed or has never run; publish gates on this
        connected  grant decrypts, scope matches, last refresh succeeded
    """

    #: Scope this build requests; stored INSIDE the encrypted envelope so a
    #: scope change makes stale envelopes detectable.
    OAUTH_SCOPE = ("https://www.googleapis.com/auth/youtube.upload "
                   "https://www.googleapis.com/auth/youtube.readonly "
                   "https://www.googleapis.com/auth/yt-analytics.readonly "
                   "openid email profile")

    CONNECT_STATUSES = ("none", "stale", "unknown", "connected")

    def __init__(self, settings_service):
        self._settings = settings_service

    # ---------------------------------------------------------------- paths
    @property
    def secrets_dir(self) -> str:
        return paths.safe_join(self._settings.data_root, "secrets")

    @property
    def meta_path(self) -> str:
        return os.path.join(self.secrets_dir, "yt_oauth.json")

    @property
    def blob_path(self) -> str:
        return os.path.join(self.secrets_dir, "yt_oauth.blob")

    # ------------------------------------------------------------------ core
    def _envelope_bytes(self, protected: Dict[str, Any]) -> bytes:
        header = {
            "schema_version": SERVICE_SCHEMA_VERSION,
            "nonce": f"{time.time_ns():020d}-{os.urandom(8).hex()}",
            "created_at": _now_iso(),
        }
        plaintext = json.dumps(
            {**header, "protected": protected},
            ensure_ascii=False, sort_keys=True).encode("utf-8")
        return b"DP-API-v1|" + _dpapi_protect(plaintext)

    def _open_envelope(self, blob: bytes) -> Dict[str, Any]:
        if not blob.startswith(b"DP-API-v1|"):
            raise EngineError("Unknown secret blob format",
                              code="SECRET_BLOB_INVALID")
        payload = blob[len(b"DP-API-v1|"):]
        try:
            envelope = json.loads(_dpapi_unprotect(payload))
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError(f"Secret envelope unreadable: {exc}",
                              code="SECRET_BLOB_INVALID")
        if not isinstance(envelope, dict) or "protected" not in envelope:
            raise EngineError("Secret envelope has no payload",
                              code="SECRET_BLOB_INVALID")
        return envelope

    # ------------------------------------------------------------- write API
    def save(self, protected: Dict[str, Any],
             scope: Optional[str] = None) -> Dict[str, Any]:
        """Encrypt + store a new grant (blob writes atomic via tmp+replace)."""
        if not isinstance(protected, dict) or not protected:
            raise InvalidParamsError("protected map is required")
        clean: Dict[str, str] = {}
        for key, value in protected.items():
            if not isinstance(key, str) or not isinstance(
                    value, (str, int, float, bool)):
                raise InvalidParamsError(
                    f"protected.{key}: value must be a string/number/bool")
            clean[key] = str(value)
        used_scope = scope or self.OAUTH_SCOPE
        paths.ensure_dir(self.secrets_dir)
        blob = self._envelope_bytes({"scope": used_scope, **clean})
        tmp = self.blob_path + ".tmp"
        with open(tmp, "wb") as handle:
            handle.write(blob)
        os.replace(tmp, self.blob_path)
        meta = self._write_meta(used_scope, sorted(clean))
        LOGGER.info("Stored YouTube OAuth grant (keys: %s)",
                    meta["protected_keys"])
        return meta

    def clear(self) -> Dict[str, Any]:
        """Disconnect: remove the blob + metadata. Idempotent.

        This is the end of the line for the stored refresh token: the file is
        deleted, not "revoked" — Google's token stays live (there is no
        standardized revocation endpoint), so the method name reflects what
        actually happens.
        """
        removed_blob = False
        try:
            os.remove(self.blob_path)
            removed_blob = True
        except FileNotFoundError:
            pass
        removed_meta = False
        try:
            os.remove(self.meta_path)
            removed_meta = True
        except FileNotFoundError:
            pass
        return {
            "cleared": True,
            "blob_removed": removed_blob,
            "meta_removed": removed_meta,
            "status": "none",
        }

    def load(self) -> Dict[str, Any]:
        """Decrypt + validate; returns the REAL protected map, never junk."""
        try:
            with open(self.blob_path, "rb") as handle:
                blob = handle.read()
        except FileNotFoundError:
            raise EngineError("No secret stored for this scope",
                              code="NOT_FOUND")
        envelope = self._open_envelope(blob)
        protected = envelope.get("protected") or {}
        # Current envelopes keep the scope inside the encrypted protected map;
        # older/forged envelopes may carry it at the top level. Check both so
        # a grant issued for an older scope can never be used silently.
        stored_scope = envelope.get(
            "scope", protected.get("scope", self.OAUTH_SCOPE))
        if stored_scope != self.OAUTH_SCOPE:
            raise EngineError(
                "Stored grant was issued for a different OAuth scope",
                code="SECRET_SCOPE_MISMATCH",
                details={"stored_scope": stored_scope})
        return protected

    def status(self, refresher=None) -> Dict[str, Any]:
        """Honest connect status; refresh attempt decides unknown/connected.

        `refresher(protected) -> None` runs a REAL token refresh and raises
        on failure. Contract: the service NEVER reports `connected` without
        running (or being handed) an attempt — without a refresher it stops
        at `unknown` with a clear detail string.
        """
        meta = self._read_meta()
        if not meta.get("has_blob"):
            return {"status": "none", "scope": None,
                    "detail": "No YouTube grant stored."}
        stored_scope = meta.get("scope")
        if stored_scope and stored_scope != self.OAUTH_SCOPE:
            return {
                "status": "stale",
                "scope": stored_scope,
                "detail": "Stored grant is for an older OAuth scope; reconnect.",
            }
        if refresher is None:
            return {
                "status": "unknown",
                "scope": stored_scope,
                "detail": "Grant decrypts under this Windows user; token "
                          "health unknown until a real refresh is run.",
            }
        try:
            protected = self.load()
        except EngineError as exc:
            return {
                "status": "unknown",
                "scope": stored_scope,
                "detail": f"Stored grant is unreadable: {exc}",
            }
        try:
            refresher(protected)
        except EngineError as exc:
            return {
                "status": "unknown",
                "scope": stored_scope,
                "detail": f"Latest refresh FAILED: {exc}",
            }
        return {
            "status": "connected",
            "scope": stored_scope,
            "detail": "Token refresh succeeded.",
        }

    # ------------------------------------------------------------------ meta
    def _meta_doc(self, scope: str, keys: list) -> Dict[str, Any]:
        return {
            "schema_version": SERVICE_SCHEMA_VERSION,
            "scope": scope,
            "protected_keys": keys,
            "has_blob": True,
            "created_at": _now_iso(),
        }

    def _write_meta(self, scope: str, keys: list) -> Dict[str, Any]:
        meta = self._meta_doc(scope, keys)
        tmp = self.meta_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, self.meta_path)
        return {k: v for k, v in meta.items() if k != "has_blob"}

    def _read_meta(self) -> Dict[str, Any]:
        if not os.path.isfile(self.meta_path):
            return {"has_blob": os.path.isfile(self.blob_path)}
        try:
            with open(self.meta_path, "r", encoding="utf-8") as handle:
                meta = json.load(handle)
            if isinstance(meta, dict):
                meta.setdefault("has_blob", os.path.isfile(self.blob_path))
                return meta
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning(
                "yt_oauth.json unreadable (%s); treating as no metadata", exc)
        return {"has_blob": os.path.isfile(self.blob_path)}
