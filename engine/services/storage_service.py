"""Workspace storage: directory structure, sizes, safe folder access."""
from __future__ import annotations

import logging
import os
import shutil
import uuid
from typing import Any, Dict, List

from core import paths
from core.errors import NotFoundError, StorageError

LOGGER = logging.getLogger("engine.storage")

OPENABLE_DIRS = ("",) + paths.DATA_SUBDIRS


class StorageService:
    """Owns everything related to the workspace data root."""

    def __init__(self, settings_service):
        self._settings = settings_service

    @property
    def data_root(self) -> str:
        return self._settings.data_root

    def subdir(self, name: str) -> str:
        if name not in paths.DATA_SUBDIRS:
            raise NotFoundError(f"Unknown workspace folder: {name}")
        return paths.safe_join(self.data_root, name)

    def trash_dir(self) -> str:
        return paths.safe_join(self.data_root, ".trash")

    # ---------------------------------------------------------------- ensure
    def ensure_structure(self) -> Dict[str, Any]:
        dirs: List[str] = []
        try:
            paths.ensure_dir(self.data_root)
            for name in paths.DATA_SUBDIRS:
                dirs.append(paths.ensure_dir(os.path.join(self.data_root, name)))
        except OSError as exc:
            raise StorageError(f"Could not create workspace structure: {exc}") from exc
        return {"data_root": self.data_root, "dirs": dirs}

    # ----------------------------------------------------------------- stats
    def stats(self) -> Dict[str, Any]:
        per_dir: List[Dict[str, Any]] = []
        total = 0
        for name in paths.DATA_SUBDIRS:
            path = os.path.join(self.data_root, name)
            try:
                size = paths.dir_size_bytes(path) if os.path.isdir(path) else 0
                files = paths.file_count(path) if os.path.isdir(path) else 0
            except OSError as exc:
                LOGGER.warning("stats failed for %s: %s", path, exc)
                size, files = 0, 0
            total += size
            per_dir.append({"name": name, "bytes": size, "files": files})
        try:
            usage = shutil.disk_usage(self.data_root)
            disk = {"total_bytes": usage.total, "free_bytes": usage.free}
        except OSError:
            disk = {"total_bytes": None, "free_bytes": None}
        return {"data_root": self.data_root, "per_dir": per_dir, "total_bytes": total, "disk": disk}

    # ------------------------------------------------------------------ open
    def open_in_explorer(self, subdir: str = "") -> Dict[str, str]:
        """Open a whitelisted workspace folder in Windows Explorer."""
        if subdir not in OPENABLE_DIRS:
            raise NotFoundError(f"Folder not openable: {subdir}")
        target = self.data_root if subdir == "" else os.path.join(self.data_root, subdir)
        if not os.path.isdir(target):
            raise NotFoundError(f"Folder does not exist yet: {target}")
        try:
            os.startfile(target)  # noqa: S606 - Windows shell open on a validated path
        except OSError as exc:
            raise StorageError(f"Could not open folder: {exc}") from exc
        return {"opened": target}

    # ------------------------------------------------------- open (artifact)
    def open_path_folder(self, artifact_path: str) -> Dict[str, str]:
        """Open the folder CONTAINING an artifact (e.g. a rendered clip), but
        only when that artifact lives inside the workspace data root. Refuses
        anything outside so this stays an app-folder opener, never an
        arbitrary file explorer."""
        root = os.path.abspath(self.data_root)
        target = os.path.abspath(artifact_path)
        if not target.startswith(root + os.sep):
            raise StorageError(f"Refusing to open outside the workspace: {target}")
        folder = os.path.dirname(target)
        if not os.path.isdir(folder):
            raise NotFoundError(f"Folder does not exist: {folder}")
        try:
            os.startfile(folder)  # noqa: S606 - Windows shell open on a validated path
        except OSError as exc:
            raise StorageError(f"Could not open folder: {exc}") from exc
        return {"opened": folder}

    # ------------------------------------------------------- probe (diagnostics)
    def write_probe(self) -> str:
        """Write/read/delete a probe file in cache/ to prove writability."""
        cache_dir = os.path.join(self.data_root, "cache")
        paths.ensure_dir(cache_dir)
        probe_path = os.path.join(cache_dir, f"probe-{uuid.uuid4().hex[:8]}.tmp")
        payload = b"ai-clipper storage probe"
        try:
            with open(probe_path, "wb") as handle:
                handle.write(payload)
            with open(probe_path, "rb") as handle:
                if handle.read() != payload:
                    raise StorageError("Probe file content mismatch")
        finally:
            try:
                if os.path.isfile(probe_path):
                    os.unlink(probe_path)
            except OSError:
                pass
        return cache_dir

    def move_to_trash(self, source_path: str, label: str) -> str:
        """Move a directory/file into <data_root>/.trash; returns destination."""
        trash_root = paths.safe_join(self.trash_dir(), label)
        paths.ensure_dir(trash_root)
        base = os.path.basename(source_path.rstrip("\\/")) or "item"
        destination = os.path.join(trash_root, f"{base}-{uuid.uuid4().hex[:8]}")
        os.rename(source_path, destination)
        return destination
