"""Engine error types shared across services."""
from __future__ import annotations

from typing import Any, Dict, Optional


class EngineError(Exception):
    """Base class for user-facing engine errors.

    `code` is a stable machine-readable identifier sent to the Flutter client.
    `details` carries optional structured context (never secrets / huge blobs).
    """

    default_code = "ENGINE_ERROR"

    def __init__(self, message: str, code: Optional[str] = None, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code or self.default_code
        self.details = details or {}


class InvalidParamsError(EngineError):
    default_code = "INVALID_PARAMS"


class NotFoundError(EngineError):
    default_code = "NOT_FOUND"


class ExternalToolError(EngineError):
    """A spawned external tool (ffmpeg, nvidia-smi, ...) failed."""

    default_code = "EXTERNAL_TOOL"


class SettingsError(EngineError):
    default_code = "SETTINGS"


class StorageError(EngineError):
    default_code = "STORAGE"
