"""Path helpers: default locations, filename sanitisation, traversal protection."""
from __future__ import annotations

import os
import re

APP_DIR_NAME = "NoClip"

#: Marker that identifies the installed project root (see `app_root`).
ROOT_MARKERS = ("pubspec.yaml", "engine")

#: Workspace folders created under the data root (spec: project storage layout).
#: The data root IS the project root, so only NoClip-owned workspace folders are
#: listed here - never "engine", which is source code.
DATA_SUBDIRS = (
    "models",
    "projects",
    "sources",
    "output",
    "published",
    "analytics",
    "cache",
    # Phase 6: the persistent batch queue database lives here.
    "queue",
    # Phase 7: campaign profiles (campaigns.json) live here.
    "campaigns",
    "logs",
    "settings",
    "secrets",
)

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9 _.\-()\[\]]")
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def app_root() -> str:
    """The one authoritative NoClip root that owns source, models and workspace.

    Resolution order:
      1. NOCLIP_ROOT (explicit override, e.g. for tests or a relocated install)
      2. walk up from this file until a folder contains `pubspec.yaml`/`engine`
         (matches both the source tree and `<root>/LATEST_APPLICATION/engine`)
      3. the folder containing the `engine` directory of this copy
    """
    override = os.environ.get("NOCLIP_ROOT", "").strip()
    if override:
        candidate = expand_path(override)
        if os.path.isdir(candidate):
            return candidate

    here = os.path.dirname(os.path.abspath(__file__))  # <root>/engine/core
    install = os.path.dirname(os.path.dirname(here))   # <root> (or LATEST_APPLICATION)
    if os.path.isfile(os.path.join(install, "runtime", "python", "python.exe")):
        return install

    candidate = install
    for _ in range(8):
        if (os.path.isfile(os.path.join(candidate, "pubspec.yaml"))
                and os.path.isdir(os.path.join(candidate, "engine"))):
            return candidate
        parent = os.path.dirname(candidate)
        if parent == candidate:
            break
        candidate = parent
    return install


def default_data_root() -> str:
    """Default workspace root: the NoClip project root itself.

    One authoritative location for models, projects, output, cache, logs and
    settings - the packaged app and a development run use the same workspace.
    """
    override = os.environ.get("NOCLIP_DATA_ROOT", "").strip()
    if override:
        return expand_path(override)
    return app_root()


def expand_path(raw: str) -> str:
    """Expand ~ and environment variables and return an absolute path."""
    expanded = os.path.expandvars(os.path.expanduser(raw or "").strip())
    return os.path.abspath(expanded)


def sanitize_filename(name: str, *, max_length: int = 80) -> str:
    """Turn arbitrary user text into a safe single path component.

    Keeps readability (spaces, dashes, parentheses) and blocks:
    path separators, drive letters, hidden/control characters and
    Windows reserved device names.
    """
    cleaned = _SAFE_FILENAME_RE.sub("", (name or "")).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        raise ValueError("name is empty after sanitisation")
    if cleaned.split(".")[0].upper() in _WIN_RESERVED:
        cleaned = "_" + cleaned
    return cleaned[:max_length]


def is_within(path: str, root: str) -> bool:
    """True if `path` is `root` or located inside `root` (both resolved)."""
    root_real = os.path.realpath(root)
    path_real = os.path.realpath(path)
    try:
        return os.path.commonpath([path_real, root_real]) == root_real
    except ValueError:  # different drives on Windows
        return False


def safe_join(root: str, *parts: str) -> str:
    """Join `parts` onto `root`, refusing any result that escapes `root`."""
    candidate = os.path.join(os.path.realpath(root), *parts)
    if not is_within(candidate, root):
        raise ValueError("path escapes the allowed root")
    return candidate


def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def dir_size_bytes(path: str) -> int:
    """Recursive size of a directory; missing dirs count as 0."""
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for filename in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, filename))
            except OSError:
                continue
    return total


def file_count(path: str) -> int:
    count = 0
    for _dirpath, _dirnames, filenames in os.walk(path):
        count += len(filenames)
    return count


def valid_project_id(project_id: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", project_id or ""))
