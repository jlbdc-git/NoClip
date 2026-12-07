"""Filesystem helpers that survive real Windows behaviour.

`os.replace` is atomic on NTFS, but it fails with ERROR_ACCESS_DENIED while
another thread or process has the DESTINATION open for reading (Python opens
files without FILE_SHARE_DELETE). The engine writes project/clip/render JSON
from queue worker threads while RPC threads read the same files for the UI, so
that race is routine, not exotic: without a retry a single read during a write
kills the whole pipeline job.
"""
from __future__ import annotations

import os
import shutil
import time
from typing import Optional

from core.errors import StorageError

#: WinError codes worth retrying: 5 ACCESS_DENIED, 32 SHARING_VIOLATION,
#: 33 LOCK_VIOLATION. Anything else is a real failure and must surface.
_RETRY_WINERRORS = (5, 32, 33)

#: A render is encoded at roughly 12 Mbit/s video plus 128 kbit/s audio.
#: Disk estimates deliberately round up; a failed render must not be rejected
#: because the estimate was a few megabytes optimistic.
_RENDER_BYTES_PER_SECOND = 2_000_000
_DISK_MARGIN_BYTES = 64 * 1024 * 1024


def free_bytes(path: str) -> Optional[int]:
    """Free space on the volume that contains `path` (or its nearest parent)."""
    candidate = os.path.abspath(path or ".")
    while candidate and not os.path.exists(candidate):
        parent = os.path.dirname(candidate)
        if parent == candidate:
            break
        candidate = parent
    try:
        return int(shutil.disk_usage(candidate).free)
    except OSError:
        return None


def require_free_space(path: str, required_bytes: int, operation: str) -> int:
    """Refuse an operation that cannot possibly fit on the target volume.

    The check is deliberately conservative and happens before any output file
    is created. It does not reserve space; another program can still take it,
    so writers must continue to handle a mid-write failure and clean up only
    their own temporary files.
    """
    required = max(0, int(required_bytes)) + _DISK_MARGIN_BYTES
    available = free_bytes(path)
    if available is None:
        return 0  # unknown capacity is not evidence that the operation fails
    if available < required:
        raise StorageError(
            f"Not enough disk space to {operation}: "
            f"need about {required / (1024 ** 3):.1f} GB, "
            f"{available / (1024 ** 3):.1f} GB free.",
            code="INSUFFICIENT_DISK_SPACE",
            details={"required_bytes": required, "free_bytes": available,
                     "operation": operation},
        )
    return available


def render_disk_estimate(duration_s: float) -> int:
    """Upper-bound bytes for a rendered clip plus its working files."""
    seconds = max(0.0, float(duration_s or 0.0))
    return int(seconds * _RENDER_BYTES_PER_SECOND) + _DISK_MARGIN_BYTES


def unique_file_path(path: str) -> str:
    """Return `path`, or `name (2).ext` and so on when it already exists."""
    if not os.path.exists(path):
        return path
    base, extension = os.path.splitext(path)
    for index in range(2, 10_000):
        candidate = f"{base} ({index}){extension}"
        if not os.path.exists(candidate):
            return candidate
    raise StorageError("Could not choose a unique output filename")


def atomic_replace(src: str, dst: str, attempts: int = 12,
                   delay_s: float = 0.05) -> None:
    """`os.replace` with a bounded retry while a reader holds `dst` open.

    Raises the last OSError when every attempt is blocked, so a genuinely
    undeliverable write is never reported as success.
    """
    last: Optional[OSError] = None
    for attempt in range(max(1, int(attempts))):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if isinstance(exc, PermissionError) or winerror in _RETRY_WINERRORS:
                last = exc
                time.sleep(delay_s * (attempt + 1))
                continue
            raise
    assert last is not None
    raise last


def read_text_retry(path: str, attempts: int = 6,
                    delay_s: float = 0.02) -> str:
    """Read a text file, tolerating a concurrent replace of the same path."""
    last: Optional[OSError] = None
    for attempt in range(max(1, int(attempts))):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return handle.read()
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if isinstance(exc, (PermissionError, FileNotFoundError)) or \
                    winerror in _RETRY_WINERRORS:
                last = exc
                time.sleep(delay_s * (attempt + 1))
                continue
            raise
    assert last is not None
    raise last
