"""DPAPI-backed API keys for research providers (Milestone C).

Same Windows mechanism as the YouTube grant (`CryptProtectData`, CurrentUser,
no pywin32), but a separate vault so disconnecting one never touches the
other:

    <data_root>/secrets/research_providers.json   metadata (names only)
    <data_root>/secrets/research_providers.blob   DPAPI envelope

Metadata lists which provider names have a key and when they were stored. The
VALUES are only ever inside the encrypted envelope and are never returned to
the UI, logged, or written to project files. A status call reports
`configured: true/false` and a masked hint (last 4 characters) that is
deliberately not enough to reconstruct the key.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError
from services.secrets_service import _dpapi_protect, _dpapi_unprotect

LOGGER = logging.getLogger("engine.research.secrets")

VAULT_VERSION = 1
SCOPE = "research-providers-v1"
MAX_KEY_LENGTH = 512

_ALLOWED = ("exa",)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class ResearchSecrets:
    """Provider key vault. `get()` returns None when nothing is stored."""

    def __init__(self, settings_service):
        self._settings = settings_service

    @property
    def secrets_dir(self) -> str:
        return paths.safe_join(self._settings.data_root, "secrets")

    @property
    def meta_path(self) -> str:
        return os.path.join(self.secrets_dir, "research_providers.json")

    @property
    def blob_path(self) -> str:
        return os.path.join(self.secrets_dir, "research_providers.blob")

    # ------------------------------------------------------------------ read
    def _meta(self) -> Dict[str, Any]:
        try:
            with open(self.meta_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            pass
        except (OSError, json.JSONDecodeError):
            LOGGER.warning("research_providers.json unreadable")
        return {"schema_version": VAULT_VERSION, "providers": {}}

    def _open(self) -> Dict[str, str]:
        try:
            with open(self.blob_path, "rb") as handle:
                blob = handle.read()
        except FileNotFoundError:
            return {}
        if not blob.startswith(b"DP-API-v1|"):
            raise EngineError("Unknown secret blob format",
                              code="SECRET_BLOB_INVALID")
        try:
            envelope = json.loads(_dpapi_unprotect(blob[len(b"DP-API-v1|"):]))
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError(f"Secret envelope unreadable: {exc}",
                              code="SECRET_BLOB_INVALID") from exc
        if not isinstance(envelope, dict) or envelope.get("scope") != SCOPE:
            raise EngineError("Stored research keys are for another scope",
                              code="SECRET_SCOPE_MISMATCH")
        keys = envelope.get("keys")
        return keys if isinstance(keys, dict) else {}

    def get(self, provider: str) -> Optional[str]:
        if provider not in _ALLOWED:
            return None
        try:
            value = self._open().get(provider)
        except EngineError as exc:
            LOGGER.warning("Research key vault unreadable: %s", exc)
            return None
        return value or None

    def status(self) -> Dict[str, Any]:
        meta = self._meta()
        stored = meta.get("providers") or {}
        result: Dict[str, Any] = {}
        for name in _ALLOWED:
            entry = stored.get(name) or {}
            result[name] = {
                "configured": bool(entry),
                "stored_at": entry.get("stored_at"),
                "hint": entry.get("hint"),
            }
        return {"schema_version": VAULT_VERSION, "providers": result}

    # ----------------------------------------------------------------- write
    def save(self, provider: str, value: str) -> Dict[str, Any]:
        provider = (provider or "").strip().lower()
        if provider not in _ALLOWED:
            raise InvalidParamsError(
                f"Unknown research provider: {provider or '(none)'}")
        value = (value or "").strip()
        if len(value) < 8:
            raise InvalidParamsError("That API key looks too short")
        if len(value) > MAX_KEY_LENGTH:
            raise InvalidParamsError("That API key is too long")
        if any(ch.isspace() for ch in value):
            raise InvalidParamsError("API keys must not contain whitespace")
        current = {}
        try:
            current = self._open()
        except EngineError:
            current = {}
        current[provider] = value
        paths.ensure_dir(self.secrets_dir)
        payload = json.dumps({
            "schema_version": VAULT_VERSION,
            "scope": SCOPE,
            "created_at": _now_iso(),
            "nonce": f"{time.time_ns():020d}-{secrets.token_hex(8)}",
            "keys": current,
        }, sort_keys=True).encode("utf-8")
        blob = b"DP-API-v1|" + _dpapi_protect(payload)
        tmp = self.blob_path + ".tmp"
        with open(tmp, "wb") as handle:
            handle.write(blob)
        os.replace(tmp, self.blob_path)

        meta = self._meta()
        providers = meta.get("providers") if isinstance(
            meta.get("providers"), dict) else {}
        providers[provider] = {
            "stored_at": _now_iso(),
            "hint": f"…{value[-4:]}",
        }
        meta = {"schema_version": VAULT_VERSION, "providers": providers}
        tmp_meta = self.meta_path + ".tmp"
        with open(tmp_meta, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, indent=2)
        os.replace(tmp_meta, self.meta_path)
        LOGGER.info("Stored research provider key for %s", provider)
        return self.status()

    def clear(self, provider: str) -> Dict[str, Any]:
        provider = (provider or "").strip().lower()
        if provider not in _ALLOWED:
            raise InvalidParamsError("Unknown research provider")
        current = {}
        try:
            current = self._open()
        except EngineError:
            current = {}
        if provider in current:
            current.pop(provider, None)
            if current:
                paths.ensure_dir(self.secrets_dir)
                payload = json.dumps({
                    "schema_version": VAULT_VERSION,
                    "scope": SCOPE,
                    "created_at": _now_iso(),
                    "nonce": f"{time.time_ns():020d}-{secrets.token_hex(8)}",
                    "keys": current,
                }, sort_keys=True).encode("utf-8")
                tmp = self.blob_path + ".tmp"
                with open(tmp, "wb") as handle:
                    handle.write(b"DP-API-v1|" + _dpapi_protect(payload))
                os.replace(tmp, self.blob_path)
            else:
                try:
                    os.remove(self.blob_path)
                except FileNotFoundError:
                    pass
        meta = self._meta()
        providers = meta.get("providers") if isinstance(
            meta.get("providers"), dict) else {}
        providers.pop(provider, None)
        meta = {"schema_version": VAULT_VERSION, "providers": providers}
        tmp_meta = self.meta_path + ".tmp"
        with open(tmp_meta, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, indent=2)
        os.replace(tmp_meta, self.meta_path)
        return self.status()
