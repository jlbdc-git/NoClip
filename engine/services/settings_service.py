"""Settings persistence and validation.

The settings file always lives in the *bootstrap* root, which defaults to the
NoClip project root (`<root>/settings/settings.json`). The `data_root` setting
redirects the working workspace (projects, sources, output...), which keeps
bootstrap stable while allowing the workspace to move.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from typing import Any, Dict, Optional

from core import paths
from core.errors import SettingsError
from services.crop_planner import CONTENT_PRESETS, FRAMING_STYLES

LOGGER = logging.getLogger("engine.settings")

SETTING_DEFS: Dict[str, Dict[str, Any]] = {
    "data_root": {"type": str, "default": paths.default_data_root()},
    "log_level": {"type": str, "default": "INFO", "choices": ["DEBUG", "INFO", "WARNING", "ERROR"]},
    "allow_gpu": {"type": bool, "default": True},
    "python_path": {"type": str, "default": ""},
    "ffmpeg_path": {"type": str, "default": ""},
    "ffprobe_path": {"type": str, "default": ""},
    "theme": {"type": str, "default": "system", "choices": ["system", "light", "dark"]},
    "stt_model": {
        "type": str,
        "default": "small",
        "choices": ["tiny", "base", "small", "medium", "large-v3"],
    },
    "stt_language": {"type": str, "default": "", "pattern": r"^[a-z]{0,3}$"},
    "gap_recovery": {
        "type": bool,
        "default": True,
    },
    "clip_scorer": {
        "type": str,
        "default": "heuristic",
        "choices": ["heuristic", "llm"],
    },
    # The H.4 LGPL distribution has no libx264. Auto uses the first encoder
    # the bundled FFmpeg actually reports, so the same source works with the
    # legacy GPL build (libx264) and a redistributable LGPL build (h264_mf).
    "h264_encoder": {
        "type": str,
        "default": "auto",
        "choices": ["auto", "libx264", "h264_mf", "h264_nvenc",
                    "h264_amf", "h264_qsv"],
    },
    # Default for NEW projects. Existing projects carry their own framing in
    # project.json, so changing this never re-frames work already done.
    "framing_style": {
        "type": str,
        "default": "smart",
        "choices": list(FRAMING_STYLES),
    },
    "content_preset": {
        "type": str,
        "default": "general",
        "choices": list(CONTENT_PRESETS),
    },
}


class SettingsService:
    def __init__(self, bootstrap_root: Optional[str] = None):
        self.bootstrap_root = paths.expand_path(bootstrap_root) if bootstrap_root else paths.default_data_root()
        # A release package owns a relocatable workspace beside the executable.
        # Existing workspace data lives there; defaults never point to source.
        packaged_workspace = os.path.join(self.bootstrap_root, "workspace")
        packaged_runtime = os.path.join(
            self.bootstrap_root, "runtime", "python", "python.exe"
        )
        if bootstrap_root:
            # An explicit bootstrap root IS the workspace it owns. Falling back
            # to the installed app root here made every caller that passed its
            # own root (tests, hosts) read and write the live workspace: test
            # projects appeared in the real project list and per-run state was
            # not isolated.
            self.default_data_root = self.bootstrap_root
        elif os.environ.get("NOCLIP_DATA_ROOT"):
            self.default_data_root = paths.default_data_root()
        elif os.path.isfile(packaged_runtime):
            self.default_data_root = packaged_workspace
        else:
            self.default_data_root = paths.default_data_root()
        self.settings_dir = os.path.join(self.bootstrap_root, "settings")
        self.settings_path = os.path.join(self.settings_dir, "settings.json")
        self._settings: Dict[str, Any] = {}
        self.load()

    # ------------------------------------------------------------------ load
    def load(self) -> Dict[str, Any]:
        raw: Dict[str, Any] = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    raw = loaded
                else:
                    LOGGER.warning("Settings file %s is not a JSON object; using defaults", self.settings_path)
            except (OSError, json.JSONDecodeError) as exc:
                LOGGER.warning("Could not read settings (%s); using defaults", exc)

        merged: Dict[str, Any] = {}
        for key, definition in SETTING_DEFS.items():
            default = definition["default"]
            if key == "data_root":
                default = self.default_data_root
            value = raw.get(key, default)
            merged[key] = self._validated(key, value, fallback=default)
        self._settings = merged

        if not os.path.isfile(self.settings_path) or raw != merged:
            # Persist the normalised form so invalid values do not recur.
            self.save()
        return self.all()

    # ----------------------------------------------------------------- write
    def save(self) -> None:
        try:
            paths.ensure_dir(self.settings_dir)
            _atomic_write(self.settings_path, self._settings)
        except OSError as exc:
            raise SettingsError(f"Could not write settings file: {exc}") from exc

    # ---------------------------------------------------------------- update
    def update(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(updates, dict) or not updates:
            raise SettingsError("updates must be a non-empty object")
        unknown = sorted(set(updates) - set(SETTING_DEFS))
        if unknown:
            raise SettingsError(f"Unknown setting(s): {', '.join(unknown)}")
        validated: Dict[str, Any] = {}
        for key, value in updates.items():
            validated[key] = self._validated_strict(key, value)
        self._settings.update(validated)
        self.save()
        return self.all()

    # ----------------------------------------------------------------- read
    def all(self) -> Dict[str, Any]:
        return dict(self._settings)

    def get(self, key: str) -> Any:
        if key not in SETTING_DEFS:
            raise SettingsError(f"Unknown setting: {key}")
        return self._settings[key]

    @property
    def data_root(self) -> str:
        return str(self._settings["data_root"])

    # ------------------------------------------------------------- internals
    def _validated(self, key: str, value: Any, fallback: Any = None) -> Any:
        """Tolerant validation used at load time: bad values fall back."""
        try:
            return self._validated_strict(key, value)
        except SettingsError as exc:
            LOGGER.warning("Invalid stored value for setting %s (%s); using default", key, exc)
            return fallback if fallback is not None else SETTING_DEFS[key]["default"]

    def _validated_strict(self, key: str, value: Any) -> Any:
        definition = SETTING_DEFS[key]
        expected = definition["type"]
        if expected is bool:
            if not isinstance(value, bool):
                raise SettingsError(f"{key}: expected true/false", code="INVALID_SETTING")
        elif expected is str:
            if not isinstance(value, str):
                raise SettingsError(f"{key}: expected a string", code="INVALID_SETTING")
            if value != value.strip():
                raise SettingsError(f"{key}: no leading/trailing whitespace", code="INVALID_SETTING")
        else:  # pragma: no cover - all current settings are bool/str
            raise SettingsError(f"{key}: unsupported type", code="INVALID_SETTING")

        if "choices" in definition and value not in definition["choices"]:
            raise SettingsError(
                f"{key}: must be one of {definition['choices']}", code="INVALID_SETTING"
            )

        if "pattern" in definition and not re.fullmatch(definition["pattern"], str(value)):
            raise SettingsError(
                f"{key}: invalid format (expected {definition['pattern']})", code="INVALID_SETTING"
            )

        if key == "data_root":
            expanded = paths.expand_path(value)
            drive, _rest = os.path.splitdrive(expanded)
            if not drive or os.path.normpath(expanded) == os.path.normpath(drive + os.sep):
                raise SettingsError(
                    "data_root must be a folder path, not a drive root", code="INVALID_SETTING"
                )
            value = expanded
        return value


def _atomic_write(path: str, data: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    handle_fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".settings-", suffix=".tmp")
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, path)
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
