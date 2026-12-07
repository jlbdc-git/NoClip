"""Minimal newline-delimited JSON RPC used between Flutter and the engine.

Envelope (one JSON object per line on stdout/stdin):

  Request  -> {"v": 1, "id": "42", "method": "system.info", "params": {...}}
  Response -> {"v": 1, "id": "42", "ok": true,  "result": {...}}
  Error    -> {"v": 1, "id": "42", "ok": false, "error": {"code": "...", "message": "...", "details": {...}}}
  Event    -> {"v": 1, "event": "engine.ready", "data": {...}}

This is intentionally NOT full JSON-RPC 2.0: we only need what a single
desktop client over stdio requires, and keeping the envelope simple makes
both implementations easy to verify.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, Optional

from core.errors import EngineError, InvalidParamsError

PROTOCOL_VERSION = 1
MAX_LINE_CHARS = 8 * 1024 * 1024  # 8 MB guard against runaway lines

Handler = Callable[[Dict[str, Any], Any], Any]


def encode_message(message: Dict[str, Any]) -> str:
    """Serialise one protocol message as a single JSON line.

    `ensure_ascii=True` is deliberate: the wire format is then pure ASCII, so
    no string value can ever fail to encode on stdout. Real text that breaks
    the protocol is real text from an untrusted source - a tokeniser can emit
    a lone surrogate when a multi-byte character is split across two tokens -
    and a value that cannot be written must never strand the caller waiting
    for a response. Escapes are decoded identically by any JSON parser.
    """
    return json.dumps(message, ensure_ascii=True, default=_json_fallback) + "\n"


def ascii_safe_line(message: Dict[str, Any]) -> str:
    """Last-resort encoding for a message whose first write attempt failed."""
    return json.dumps(message, ensure_ascii=True, default=repr) + "\n"


def sanitize_text(value: Any, limit: int = 200) -> str:
    """Trim untrusted text to something that is always safe to store/emit.

    Drops unpaired surrogates (which cannot be UTF-8 encoded) and control
    characters, then truncates. Model output passes through here before it
    reaches a document or a protocol message.
    """
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    cleaned = "".join(
        char for char in text
        if not (0xD800 <= ord(char) <= 0xDFFF)  # lone surrogate
        and (char in "\n\t" or 0x20 <= ord(char) != 0x7F)
    )
    return cleaned[:limit]


def _json_fallback(obj: Any) -> str:
    return repr(obj)


def parse_line(line: str) -> Optional[Dict[str, Any]]:
    """Parse one protocol line. Returns None for blank lines.

    Raises ValueError on malformed JSON and InvalidParamsError on a
    structurally invalid envelope.
    """
    stripped = line.strip()
    if not stripped:
        return None
    if len(stripped) > MAX_LINE_CHARS:
        raise InvalidParamsError("protocol line exceeds maximum size")
    message = json.loads(stripped)
    if not isinstance(message, dict):
        raise InvalidParamsError("protocol message must be a JSON object")
    return message


class Dispatcher:
    """Maps method names to handler callables."""

    def __init__(self) -> None:
        self._handlers: Dict[str, Handler] = {}

    def register(self, name: str, handler: Handler) -> None:
        self._handlers[name] = handler

    def method_names(self) -> list:
        return sorted(self._handlers)

    def dispatch(self, method: str, params: Dict[str, Any], ctx: Any) -> Any:
        handler = self._handlers.get(method)
        if handler is None:
            raise EngineError(f"Unknown method: {method}", code="METHOD_NOT_FOUND")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise InvalidParamsError("params must be a JSON object")
        return handler(params, ctx)


def error_payload(code: str, message: str, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    error: Dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    return error
