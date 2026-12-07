"""Project CRUD. Each project is a folder under <data_root>/projects/<id>
containing project.json. Phase 1 covers creation/listing/inspection,
renaming and deletion (the project folder plus every per-project artifact
NoClip generated for it: imported media, audio, renders and edit scratch).
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional

from core import paths
from core.fs import (
    atomic_replace,
    read_text_retry,
    require_free_space,
    unique_file_path,
)
from core.errors import EngineError, InvalidParamsError, NotFoundError, StorageError
from services.crop_planner import CONTENT_PRESETS, FRAMING_STYLES

LOGGER = logging.getLogger("engine.projects")

PROJECT_SCHEMA_VERSION = 1
#: Framing a project uses when it has never been chosen. Projects created
#: before the setting existed have no `framing` block at all, so every reader
#: treats a missing block as these values (Smart Auto) - nothing is rewritten
#: behind the user's back just because they opened an old project.
DEFAULT_FRAMING = {"style": "smart", "content_preset": "general"}


def normalize_framing(value: Any) -> Dict[str, Any]:
    """Validate a project's framing preference, filling in defaults."""
    if value is None:
        return dict(DEFAULT_FRAMING)
    if not isinstance(value, dict):
        raise InvalidParamsError("framing must be an object")
    style = str(value.get("style") or DEFAULT_FRAMING["style"])
    preset = str(value.get("content_preset") or DEFAULT_FRAMING["content_preset"])
    if style not in FRAMING_STYLES:
        raise InvalidParamsError(
            f"framing.style must be one of {list(FRAMING_STYLES)}")
    if preset not in CONTENT_PRESETS:
        raise InvalidParamsError(
            f"framing.content_preset must be one of {list(CONTENT_PRESETS)}")
    return {"style": style, "content_preset": preset}
PROJECT_STATUSES = ("created", "importing", "processing", "ready", "error",
                    "archived")

#: Statuses an archived project may restore to. "archived" is excluded, so a
#: double restore can never invent a state.
RESTORABLE_STATUSES = ("created", "importing", "processing", "ready", "error")

IMPORT_MANIFEST = "noclip-project-export.json"
IMPORT_MAX_FILES = 100_000
IMPORT_MAX_BYTES = 200 * 1024 ** 3
IMPORT_STAGING_PREFIX = ".noclip-import-"


def _now_iso() -> str:
    """UTC timestamp with microsecond precision (stable list ordering)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_project_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"p{stamp}-{secrets.token_hex(3)}"


def _write_project_json(path: str, project: Dict[str, Any]) -> None:
    """Write project.json atomically using a temp file + rename."""
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=d, suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(project, f, indent=2)
        atomic_replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


class ProjectsService:
    def __init__(self, storage_service):
        self._storage = storage_service

    @property
    def projects_dir(self) -> str:
        return os.path.join(self._storage.data_root, "projects")

    def _project_dir(self, project_id: str, *, must_exist: bool = True) -> str:
        if not paths.valid_project_id(project_id):
            raise InvalidParamsError("Invalid project id")
        directory = paths.safe_join(self.projects_dir, project_id)
        if must_exist and not os.path.isdir(directory):
            raise NotFoundError(f"Project not found: {project_id}")
        return directory

    # ---------------------------------------------------------------- create
    def create(self, name: str, notes: str = "") -> Dict[str, Any]:
        try:
            safe_name = paths.sanitize_filename(name)
        except ValueError as exc:
            raise InvalidParamsError(f"Invalid project name: {exc}") from exc
        if not notes or isinstance(notes, str) and len(notes) > 2000:
            notes = (notes or "")[:2000]

        project_id = _new_project_id()
        directory = paths.safe_join(self.projects_dir, project_id)
        if os.path.exists(directory):  # practically impossible with unique suffix
            raise InvalidParamsError("Project id collision; retry")

        now = _now_iso()
        project = {
            "schema_version": PROJECT_SCHEMA_VERSION,
            "id": project_id,
            "name": safe_name,
            "status": "created",
            "notes": notes,
            "created_at": now,
            "updated_at": now,
            "source_media": None,
            "stats": {},
            # Smart Auto is the default; the user can change it per project
            # and the renderer reads it back from here.
            "framing": dict(DEFAULT_FRAMING),
        }
        try:
            paths.ensure_dir(directory)
            _write_project_json(os.path.join(directory, "project.json"), project)
        except OSError as exc:
            raise InvalidParamsError(f"Could not create project: {exc}") from exc
        LOGGER.info("Created project %s (%s)", project_id, safe_name)
        return project

    # ------------------------------------------------------------------ read
    def get(self, project_id: str) -> Dict[str, Any]:
        directory = self._project_dir(project_id)
        return self._load_project(directory, project_id)

    def list_projects(self) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        if not os.path.isdir(self.projects_dir):
            return results
        for entry in sorted(os.listdir(self.projects_dir)):
            directory = os.path.join(self.projects_dir, entry)
            if not os.path.isdir(directory) or entry.startswith("."):
                continue
            try:
                results.append(self._load_project(directory, entry))
            except Exception as exc:  # keep the batch alive; surface corruption honestly
                LOGGER.warning("Project %s unreadable: %s", entry, exc)
                results.append({
                    "id": entry,
                    "name": entry,
                    "status": "corrupt",
                    "error": str(exc),
                })
        results.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        return results

    @staticmethod
    def _load_project(directory: str, project_id: str) -> Dict[str, Any]:
        path = os.path.join(directory, "project.json")
        # A concurrent atomic_replace briefly blocks readers on Windows; retry
        # instead of reporting a healthy project as unreadable.
        project = json.loads(read_text_retry(path))
        if not isinstance(project, dict):
            raise ValueError("project.json is not an object")
        if project.get("id") != project_id:
            project["id"] = project_id  # directory name is the source of truth
        return project

    # ---------------------------------------------------------------- update
    def update(self, project_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)

        allowed = {"name", "notes", "status", "framing"}
        unknown = sorted(set(updates) - allowed)
        if unknown:
            raise InvalidParamsError(f"Cannot update field(s): {', '.join(unknown)}")
        if "framing" in updates:
            project["framing"] = normalize_framing(updates["framing"])
        if "name" in updates:
            try:
                project["name"] = paths.sanitize_filename(str(updates["name"]))
            except ValueError as exc:
                raise InvalidParamsError(f"Invalid project name: {exc}") from exc
        if "notes" in updates:
            project["notes"] = str(updates["notes"] or "")[:2000]
        if "status" in updates:
            status = str(updates["status"])
            if status not in PROJECT_STATUSES:
                raise InvalidParamsError(f"status must be one of {PROJECT_STATUSES}")
            project["status"] = status
        project["updated_at"] = _now_iso()
        _write_project_json(os.path.join(directory, "project.json"), project)
        return project

    # ------------------------------------------------------- archive / locate
    def archive(self, project_id: str) -> Dict[str, Any]:
        """Hide a project from the active list without deleting a byte.

        Archive is explicitly reversible: the files stay exactly where they
        are, and the status the project had is remembered so restore returns
        it to that state rather than guessing.
        """
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        if project.get("status") == "archived":
            return project  # idempotent: archiving twice is not an error
        project["previous_status"] = project.get("status") or "ready"
        project["status"] = "archived"
        project["archived_at"] = _now_iso()
        project["updated_at"] = project["archived_at"]
        _write_project_json(os.path.join(directory, "project.json"), project)
        return project

    def restore(self, project_id: str) -> Dict[str, Any]:
        """Bring an archived project back to the status it had before."""
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        if project.get("status") != "archived":
            return project  # idempotent: restoring a live project changes nothing
        previous = project.get("previous_status")
        project["status"] = previous if previous in RESTORABLE_STATUSES else "ready"
        project.pop("previous_status", None)
        project.pop("archived_at", None)
        project["updated_at"] = _now_iso()
        _write_project_json(os.path.join(directory, "project.json"), project)
        return project

    def locate(self, project_id: str) -> Dict[str, Any]:
        """Report where a project lives and how much disk it occupies.

        Read-only: the answer comes from the filesystem, so it is true even
        when project.json is unreadable or the folder was moved by hand.
        """
        directory = self._project_dir(project_id, must_exist=False)
        root = os.path.realpath(self.projects_dir)
        real = os.path.realpath(directory)
        inside = real == root or real.startswith(root + os.sep)
        files = 0
        size = 0
        if inside and os.path.isdir(real):
            for base, _dirs, names in os.walk(real):
                for name in names:
                    try:
                        size += os.path.getsize(os.path.join(base, name))
                        files += 1
                    except OSError:
                        continue
        return {"project_id": project_id, "path": real,
                "exists": os.path.isdir(real), "inside_projects_root": inside,
                "file_count": files, "size_bytes": size}

    # -------------------------------------------------- service-level metadata
    def set_source_media(self, project_id: str, media: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Internal API for MediaService: attach/detach the source media record."""
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        project["source_media"] = media
        if media:
            project["status"] = "importing" if project.get("status") == "created" else project.get("status")
        project["updated_at"] = _now_iso()
        _write_project_json(os.path.join(directory, "project.json"), project)
        return project

    def set_transcript_meta(self, project_id: str, meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Internal API for TranscriptionService: attach/update transcript state."""
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        project["transcript"] = meta
        project["updated_at"] = _now_iso()
        _write_project_json(os.path.join(directory, "project.json"), project)
        return project

    def set_clips_meta(self, project_id: str, meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Internal API for ClipsService: attach/update clip-discovery state."""
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        project["clips"] = meta
        project["updated_at"] = _now_iso()
        _write_project_json(os.path.join(directory, "project.json"), project)
        return project

    def invalidate_clips_cache(self, project_id: str) -> Dict[str, Any]:
        """Drop the project's clip-discovery output so the next discover re-runs

        on the (possibly corrected) transcript. This is the contract for §10:
        when the transcript changes (e.g. gap recovery), clips must not reuse a
        stale discovery result.
        """
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        clips_path = paths.safe_join(directory, "clips.json")
        removed = False
        if os.path.isfile(clips_path):
            try:
                os.unlink(clips_path)
                removed = True
            except OSError:
                LOGGER.warning("Could not remove clips cache for %s", project_id,
                               exc_info=True)
        project["clips"] = None
        project["updated_at"] = _now_iso()
        _write_project_json(os.path.join(directory, "project.json"), project)
        return {"removed_clips_cache": removed}

    def set_renders_meta(self, project_id: str, meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Internal API for RenderService: attach/update render state."""
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        project["render"] = meta
        project["updated_at"] = _now_iso()
        _write_project_json(os.path.join(directory, "project.json"), project)
        return project

    def set_campaign_meta(self, project_id: str, campaign_id: Optional[str]) -> None:
        """Internal API for CampaignService: attach/detach the campaign link."""
        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        if campaign_id:
            project["campaign_id"] = campaign_id
        else:
            project.pop("campaign_id", None)
        project["updated_at"] = _now_iso()
        _write_project_json(os.path.join(directory, "project.json"), project)

    # ---------------------------------------------------------------- export
    def export(self, project_id: str, destination_dir: str) -> Dict[str, Any]:
        """Write a self-contained, restorable project backup zip.

        The archive keeps paths relative to the workspace root, so extracting it
        over a workspace restores the project registry entry plus the media,
        transcript, renders, edit cache and publication ledger it references.
        The write is atomic: an interrupted export never leaves a half zip at
        the requested path.
        """
        import zipfile  # noqa: PLC0415

        directory = self._project_dir(project_id)
        project = self._load_project(directory, project_id)
        raw_destination = str(destination_dir or "").strip()
        if not raw_destination:
            raise InvalidParamsError("Choose a folder for the project backup")
        destination = os.path.abspath(os.path.expanduser(raw_destination))
        if os.path.isfile(destination):
            raise InvalidParamsError("Backup destination must be a folder")
        os.makedirs(destination, exist_ok=True)
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-",
                           str(project.get("name") or "project")).strip("-") or "project"
        # Never overwrite an earlier backup. Re-exporting the same project is
        # routine, and silently replacing yesterday's archive was a data-loss
        # bug: choose the next free name instead.
        target = unique_file_path(os.path.join(
            destination, f"{safe_name}-{project_id}.noclip.zip"))
        temp_path = os.path.join(
            destination, f".{project_id}.noclip-{secrets.token_hex(4)}.partial")
        data_root = os.path.realpath(self._storage.data_root)

        roots = [os.path.join("projects", project_id),
                 os.path.join("sources", project_id),
                 os.path.join("output", project_id),
                 os.path.join("published", project_id),
                 os.path.join("cache", f"edit-{project_id}")]
        # Publication archives outlive a deleted project; include entries that
        # belong to this project so a backup preserves that history too.
        archive_root = os.path.join(data_root, "published", "_archive")
        archive_entries = []
        if os.path.isdir(archive_root):
            archive_entries = [
                os.path.join("published", "_archive", name)
                for name in sorted(os.listdir(archive_root))
                if name.startswith(f"{project_id}-") and name.endswith(".json")
            ]

        file_count = 0
        total_bytes = 0
        exported_at = _now_iso()
        estimated_bytes = 0
        for relative in roots + archive_entries:
            absolute = paths.safe_join(data_root, *relative.split(os.sep))
            if os.path.isfile(absolute):
                try:
                    estimated_bytes += os.path.getsize(absolute)
                except OSError:
                    pass
            elif os.path.isdir(absolute):
                for base, _dirs, names in os.walk(absolute):
                    for name in names:
                        try:
                            estimated_bytes += os.path.getsize(os.path.join(base, name))
                        except OSError:
                            pass
        # Compression makes this an upper bound. Refusing a doomed export here
        # is better than filling the disk and leaving a partial temporary file.
        require_free_space(destination, estimated_bytes, "export this project")
        try:
            with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED,
                                 allowZip64=True) as archive:
                manifest = {
                    "schema_version": 1,
                    "format": "noclip-project-export",
                    "project_id": project_id,
                    "project_name": project.get("name"),
                    "exported_at": exported_at,
                    "restore": "Extract into the NoClip workspace root.",
                }
                archive.writestr("noclip-project-export.json",
                                 json.dumps(manifest, indent=2))
                def add_file(full: str) -> None:
                    nonlocal file_count, total_bytes
                    if os.path.islink(full):
                        return
                    real = os.path.realpath(full)
                    if not paths.is_within(real, data_root):
                        return
                    if os.path.abspath(full) in (target, temp_path):
                        return
                    arcname = os.path.relpath(real, data_root).replace(
                        os.sep, "/")
                    archive.write(full, arcname)
                    file_count += 1
                    total_bytes += os.path.getsize(full)

                for relative in roots + archive_entries:
                    absolute = paths.safe_join(data_root, *relative.split(os.sep))
                    if os.path.isfile(absolute):
                        add_file(absolute)
                        continue
                    if not os.path.isdir(absolute):
                        continue
                    for base, dirs, names in os.walk(absolute):
                        dirs[:] = [d for d in dirs if not os.path.islink(
                            os.path.join(base, d))]
                        for name in names:
                            add_file(os.path.join(base, name))
            if file_count == 0:
                raise InvalidParamsError("Project has no files to export")
            # Verify the archive before it becomes visible under its final name.
            try:
                with zipfile.ZipFile(temp_path, "r") as check:
                    corrupt = check.testzip()
                    if corrupt:
                        raise StorageError(
                            f"Export verification failed at {corrupt}",
                            code="EXPORT_VERIFY_FAILED")
                    manifest_bytes = check.read(IMPORT_MANIFEST)
                if not isinstance(json.loads(manifest_bytes.decode("utf-8")), dict):
                    raise StorageError("Export manifest is invalid",
                                       code="EXPORT_VERIFY_FAILED")
            except (zipfile.BadZipFile, KeyError, ValueError, UnicodeDecodeError) as exc:
                raise StorageError(
                    f"Export verification failed: {exc}",
                    code="EXPORT_VERIFY_FAILED") from exc
            atomic_replace(temp_path, target)
        except BaseException:
            try:
                if os.path.isfile(temp_path):
                    os.unlink(temp_path)
            except OSError:
                pass
            raise
        LOGGER.info("Exported project %s to %s (%d files)",
                    project_id, target, file_count)
        return {"project_id": project_id, "path": target,
                "file_count": file_count, "size_bytes": total_bytes,
                "archive_bytes": os.path.getsize(target),
                "exported_at": exported_at, "overwrote": False}

    # ---------------------------------------------------------------- import
    def recover_imports(self) -> Dict[str, Any]:
        """Finish or roll back imports interrupted by a crash/exit.

        A staging folder is written inside the data root, so the commit is a
        same-volume rename. A journal records every destination before it is
        touched. On restart, a prepared import is discarded, a committing one
        has its owned destinations removed, and no pre-existing project is
        ever deleted because every destination was proven absent first.
        """
        data_root = os.path.realpath(self._storage.data_root)
        recovered: List[Dict[str, Any]] = []
        if not os.path.isdir(data_root):
            return {"recovered": recovered}
        for name in sorted(os.listdir(data_root)):
            if not name.startswith(IMPORT_STAGING_PREFIX):
                continue
            staging = os.path.join(data_root, name)
            if not os.path.isdir(staging):
                continue
            journal_path = os.path.join(staging, "journal.json")
            project_id = ""
            status = "prepared"
            entries: List[Dict[str, Any]] = []
            try:
                with open(journal_path, "r", encoding="utf-8") as handle:
                    journal = json.load(handle)
                project_id = str(journal.get("project_id") or "")
                status = str(journal.get("status") or "prepared")
                entries = list(journal.get("entries") or [])
            except (OSError, ValueError, TypeError):
                journal = {}
            removed = 0
            if status == "committing" and paths.valid_project_id(project_id):
                for entry in reversed(entries):
                    if not isinstance(entry, dict):
                        continue
                    relative = str(entry.get("dest") or "")
                    if not self._valid_import_destination(relative, project_id):
                        continue
                    try:
                        destination = paths.safe_join(
                            data_root, *relative.split("/"))
                    except (ValueError, OSError):
                        continue
                    if os.path.isdir(destination):
                        shutil.rmtree(destination, ignore_errors=True)
                        removed += 1
                    elif os.path.isfile(destination):
                        try:
                            os.unlink(destination)
                            removed += 1
                        except OSError:
                            pass
            shutil.rmtree(staging, ignore_errors=True)
            recovered.append({"staging": staging, "project_id": project_id,
                              "status": status, "removed_paths": removed})
        return {"recovered": recovered}

    @staticmethod
    def _valid_import_destination(relative: str, project_id: str) -> bool:
        """Only paths this importer may create for this project are removable."""
        if not paths.valid_project_id(project_id):
            return False
        parts = relative.replace("\\", "/").split("/")
        if any(part in ("", ".", "..") or ":" in part for part in parts):
            return False
        if parts == ["projects", project_id] or \
                parts[:2] == ["projects", project_id]:
            return True
        if parts[:2] in (["sources", project_id], ["output", project_id],
                         ["published", project_id]):
            return True
        if parts[:2] == ["cache", f"edit-{project_id}"]:
            return True
        if len(parts) == 3 and parts[:2] == ["published", "_archive"] and \
                parts[2].startswith(f"{project_id}-") and \
                parts[2].endswith(".json"):
            return True
        return False

    @classmethod
    def _import_relative(cls, member: str, project_id: str) -> Optional[str]:
        """Normalise one archive member, rejecting paths outside this project."""
        name = str(member or "").replace("\\", "/")
        if not name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise StorageError(
                f"Archive contains an unsafe path: {member}",
                code="IMPORT_UNSAFE_PATH")
        parts = name.split("/")
        if any(part in ("", ".", "..") or ":" in part or "\x00" in part
               for part in parts):
            raise StorageError(
                f"Archive contains an unsafe path: {member}",
                code="IMPORT_UNSAFE_PATH")
        normalized = PurePosixPath(*parts).as_posix()
        if normalized == IMPORT_MANIFEST:
            return normalized
        allowed = (
            ["projects", project_id],
            ["sources", project_id],
            ["output", project_id],
            ["published", project_id],
            ["cache", f"edit-{project_id}"],
        )
        if any(normalized == "/".join(root) or
               normalized.startswith("/".join(root) + "/") for root in allowed):
            return normalized
        archive_parts = normalized.split("/")
        if len(archive_parts) == 3 and archive_parts[:2] == ["published", "_archive"] \
                and archive_parts[2].startswith(f"{project_id}-") \
                and archive_parts[2].endswith(".json"):
            return normalized
        raise StorageError(
            f"Archive file does not belong to project {project_id}: {member}",
            code="IMPORT_UNSUPPORTED_PATH")

    def _extract_import(self, archive: zipfile.ZipFile, staging: str,
                        members: List[zipfile.ZipInfo], project_id: str) -> int:
        root = os.path.realpath(staging)
        written = 0
        for info in members:
            relative = self._import_relative(info.filename, project_id)
            if info.is_dir():
                continue
            destination = paths.safe_join(root, *relative.split("/"))
            real_destination = os.path.realpath(destination)
            if not paths.is_within(real_destination, root):
                raise StorageError(
                    f"Archive path escapes staging: {info.filename}",
                    code="IMPORT_UNSAFE_PATH")
            paths.ensure_dir(os.path.dirname(destination))
            try:
                with archive.open(info, "r") as source, \
                        open(destination, "wb") as target:
                    copied = 0
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        target.write(chunk)
                        copied += len(chunk)
                if copied != info.file_size:
                    raise StorageError(
                        f"Archive file is incomplete: {info.filename}",
                        code="IMPORT_CORRUPT")
            except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                raise StorageError(
                    f"Could not extract {info.filename}: {exc}",
                    code="IMPORT_CORRUPT") from exc
            written += 1
        return written

    def import_archive(self, archive_path: str) -> Dict[str, Any]:
        """Validate and restore one NoClip project export without overwriting."""
        source = os.path.abspath(os.path.expanduser(str(archive_path or "").strip()))
        if not source or not os.path.isfile(source):
            raise NotFoundError(f"Project backup not found: {source or '(empty)'}")
        if os.path.getsize(source) <= 0:
            raise StorageError("The project backup is empty", code="IMPORT_CORRUPT")
        self.recover_imports()
        data_root = paths.ensure_dir(os.path.realpath(self._storage.data_root))
        staging = tempfile.mkdtemp(prefix=IMPORT_STAGING_PREFIX, dir=data_root)
        moved: List[Dict[str, Any]] = []
        try:
            try:
                archive = zipfile.ZipFile(source, "r")
            except (zipfile.BadZipFile, OSError) as exc:
                raise StorageError(
                    f"This is not a readable NoClip backup: {exc}",
                    code="IMPORT_CORRUPT") from exc
            with archive:
                members = archive.infolist()
                if not members:
                    raise StorageError("The project backup is empty",
                                       code="IMPORT_CORRUPT")
                if len(members) > IMPORT_MAX_FILES:
                    raise StorageError(
                        f"Backup has too many files ({len(members)})",
                        code="IMPORT_TOO_LARGE")
                names = set()
                total_bytes = 0
                for info in members:
                    if info.flag_bits & 0x1:
                        raise StorageError("Encrypted backups are not supported",
                                           code="IMPORT_UNSUPPORTED")
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == 0o120000:
                        raise StorageError(
                            f"Archive contains a symbolic link: {info.filename}",
                            code="IMPORT_UNSAFE_PATH")
                    # The project id is inside the manifest, so paths are
                    # checked after it is read; unsafe syntactic paths are
                    # rejected now, before any extraction.
                    raw = str(info.filename or "").replace("\\", "/")
                    raw_parts = raw.rstrip("/").split("/")
                    if (not raw or raw.startswith("/") or
                            re.match(r"^[A-Za-z]:", raw) or
                            any(part in ("", ".", "..") or ":" in part
                                or "\x00" in part for part in raw_parts)):
                        raise StorageError(
                            f"Archive contains an unsafe path: {info.filename}",
                            code="IMPORT_UNSAFE_PATH")
                    key = raw.lower()
                    if key in names:
                        raise StorageError(
                            f"Archive has duplicate paths: {info.filename}",
                            code="IMPORT_COLLISION")
                    names.add(key)
                    total_bytes += max(0, int(info.file_size))
                if total_bytes > IMPORT_MAX_BYTES:
                    raise StorageError(
                        "Backup expands beyond the 200 GB import limit",
                        code="IMPORT_TOO_LARGE")
                bad = archive.testzip()
                if bad:
                    raise StorageError(
                        f"The project backup is corrupted at {bad}",
                        code="IMPORT_CORRUPT")
                try:
                    manifest = json.loads(
                        archive.read(IMPORT_MANIFEST).decode("utf-8"))
                except KeyError as exc:
                    raise StorageError(
                        "Not a NoClip project backup: manifest is missing",
                        code="IMPORT_INVALID") from exc
                except (ValueError, UnicodeDecodeError) as exc:
                    raise StorageError(
                        f"Project backup manifest is invalid: {exc}",
                        code="IMPORT_INVALID") from exc
                if not isinstance(manifest, dict) or \
                        manifest.get("format") != "noclip-project-export" or \
                        manifest.get("schema_version") != 1:
                    raise StorageError("Unsupported project backup format",
                                       code="IMPORT_INVALID")
                project_id = str(manifest.get("project_id") or "")
                if not paths.valid_project_id(project_id):
                    raise StorageError("Project backup has an invalid project id",
                                       code="IMPORT_INVALID")
                # Re-validate every member now that the project id is known.
                for info in members:
                    self._import_relative(info.filename, project_id)
                project_member = f"projects/{project_id}/project.json"
                if project_member.lower() not in names:
                    raise StorageError(
                        "Project backup is incomplete: project.json is missing",
                        code="IMPORT_INCOMPLETE")
                if os.path.exists(os.path.join(self.projects_dir, project_id)):
                    raise StorageError(
                        "A project with this id already exists; nothing was changed",
                        code="PROJECT_EXISTS")
                require_free_space(data_root, total_bytes, "import this project")
                written = self._extract_import(
                    archive, staging, members, project_id)
                if written == 0:
                    raise StorageError("Project backup contains no files",
                                       code="IMPORT_INCOMPLETE")

            staged_project_json = os.path.join(
                staging, "projects", project_id, "project.json")
            try:
                with open(staged_project_json, "r", encoding="utf-8") as handle:
                    project = json.load(handle)
            except (OSError, ValueError) as exc:
                raise StorageError(
                    f"Restored project.json is unreadable: {exc}",
                    code="IMPORT_CORRUPT") from exc
            if not isinstance(project, dict):
                raise StorageError("Restored project.json is not an object",
                                   code="IMPORT_INVALID")
            if project.get("id") != project_id:
                raise StorageError(
                    "Project backup id does not match its project.json",
                    code="IMPORT_INVALID")
            if not str(project.get("name") or "").strip():
                raise StorageError("Restored project has no name",
                                   code="IMPORT_INVALID")
            if project.get("status") not in PROJECT_STATUSES:
                project["status"] = "ready"
                _write_project_json(staged_project_json, project)

            # Commit only paths owned by this project. The projects/<id> folder
            # goes last so the UI never lists a half-restored project.
            units: List[tuple[str, str]] = []
            for relative in ("sources", "output", "published", "projects"):
                candidate = f"{relative}/{project_id}"
                if os.path.isdir(os.path.join(staging, *candidate.split("/"))):
                    units.append((candidate, "dir"))
            cache_unit = f"cache/edit-{project_id}"
            if os.path.isdir(os.path.join(staging, *cache_unit.split("/"))):
                units.append((cache_unit, "dir"))
            archive_dir = os.path.join(staging, "published", "_archive")
            if os.path.isdir(archive_dir):
                for name in sorted(os.listdir(archive_dir)):
                    candidate = f"published/_archive/{name}"
                    if os.path.isfile(os.path.join(
                            staging, *candidate.split("/"))):
                        units.append((candidate, "file"))
            units.sort(key=lambda unit: unit[0].startswith("projects/"))

            entries: List[Dict[str, Any]] = []
            for relative, kind in units:
                if kind == "file":
                    destination = unique_file_path(os.path.join(
                        data_root, *relative.split("/")))
                    destination_relative = os.path.relpath(
                        destination, data_root).replace(os.sep, "/")
                else:
                    destination = os.path.join(
                        data_root, *relative.split("/"))
                    destination_relative = relative
                    if os.path.exists(destination):
                        raise StorageError(
                            f"Restore would overwrite existing data: {relative}",
                            code="PROJECT_EXISTS")
                entries.append({
                    "src": relative,
                    "dest": destination_relative,
                    "kind": kind,
                    "moved": False,
                })

            journal = {"schema_version": 1, "project_id": project_id,
                       "status": "prepared", "entries": entries}
            self._write_import_journal(staging, journal)
            journal["status"] = "committing"
            self._write_import_journal(staging, journal)
            for entry in entries:
                src = os.path.join(staging, *entry["src"].split("/"))
                dest = os.path.join(data_root, *entry["dest"].split("/"))
                paths.ensure_dir(os.path.dirname(dest))
                if os.path.exists(dest):
                    raise StorageError(
                        f"Restore destination appeared during import: {entry['dest']}",
                        code="PROJECT_EXISTS")
                os.replace(src, dest)
                entry["moved"] = True
                moved.append(entry)
                self._write_import_journal(staging, journal)
            journal["status"] = "committed"
            self._write_import_journal(staging, journal)
            shutil.rmtree(staging, ignore_errors=True)
            restored = self.get(project_id)
            LOGGER.info("Imported project %s from %s", project_id, source)
            return {"project": restored, "project_id": project_id,
                    "path": source, "file_count": written,
                    "published_history_restored": any(
                        unit[0].startswith("published/") for unit in units)}
        except BaseException as exc:
            for entry in reversed(moved):
                destination = os.path.join(data_root, *entry["dest"].split("/"))
                try:
                    if entry.get("kind") == "dir" and os.path.isdir(destination):
                        shutil.rmtree(destination, ignore_errors=True)
                    elif os.path.isfile(destination):
                        os.unlink(destination)
                except OSError:
                    LOGGER.warning("Could not roll back %s", destination)
            shutil.rmtree(staging, ignore_errors=True)
            if isinstance(exc, EngineError):
                raise
            raise StorageError(
                f"Project import failed: {exc}",
                code="IMPORT_FAILED") from exc

    @staticmethod
    def _write_import_journal(staging: str, journal: Dict[str, Any]) -> None:
        path = os.path.join(staging, "journal.json")
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(journal, handle, indent=2)
        os.replace(temp, path)

    # ---------------------------------------------------------------- delete
    def delete(self, project_id: str) -> Dict[str, Any]:
        """Delete a project and all its associated files.

        This removes:
        - The project directory and all subdirectories
        - Project metadata (project.json)
        - Imported/cached media belonging to the project
        - Transcripts belonging to the project
        - Generated clips belonging to the project
        - Rendered videos belonging to the project
        - Temporary processing files belonging to the project

        Safety: Only deletes within the project's known root directory.
        Never deletes global/shared application directories.

        If project metadata removal succeeds but filesystem cleanup fails:
          - report the failure clearly
          - identify which files remain
          - do not silently claim deletion succeeded

        If filesystem deletion succeeds but registry cleanup fails:
          - recover/reconcile the project registry on the next startup
        """
        from core import paths

        # Step 1: Resolve and validate the project directory
        directory = self._project_dir(project_id, must_exist=True)

        # Step 2: Verify the directory is inside the projects root
        projects_root = self.projects_dir
        directory_real = os.path.realpath(directory)
        projects_root_real = os.path.realpath(projects_root)

        # Safety: reject paths that escape the project root
        if not paths.is_within(directory_real, projects_root_real):
            raise ValueError(
                'Refusing to delete project outside root: ' + directory
            )

        # Safety: verify directory is inside the projects root
        # (the project must be a subdirectory of projects_root, not the root itself)
        if directory_real == projects_root_real:
            raise ValueError('Refusing to delete the projects root directory')
        # Also reject any path that resolves outside the projects root
        if not paths.is_within(directory_real, projects_root_real):
            raise ValueError(
                'Refusing to delete project outside root: ' + directory
            )

        # Step 3: Recursively delete all files and subdirectories
        deleted_items: List[str] = []
        error_items: List[str] = []

        if os.path.isdir(directory):
            for dirpath, dirnames, filenames in os.walk(directory, topdown=False):
                # Delete all files in this directory
                for filename in filenames:
                    filepath = os.path.join(dirpath, filename)
                    try:
                        os.unlink(filepath)
                        deleted_items.append(filepath)
                    except OSError as e:
                        error_items.append(filepath + ': ' + e)

                # Delete this directory (empty now)
                for dirname in dirnames:
                    subdirpath = os.path.join(dirpath, dirname)
                    try:
                        os.rmdir(subdirpath)
                        deleted_items.append(subdirpath)
                    except OSError as e:
                        # Directory not empty; try shutil.rmtree
                        import shutil
                        try:
                            shutil.rmtree(subdirpath)
                            deleted_items.append(subdirpath)
                        except OSError as e2:
                            error_items.append(subdirpath + ': ' + e2)

        # Finally remove the project root directory itself
        try:
            os.rmdir(directory)
            deleted_items.append(directory)
        except OSError as e:
            error_items.append(directory + ': ' + e)

        # Step 4: Remove project.json metadata file
        project_json = os.path.join(directory, 'project.json')
        try:
            if os.path.isfile(project_json):
                os.unlink(project_json)
                deleted_items.append(project_json)
        except OSError as e:
            error_items.append(project_json + ': ' + e)

        # Step 4b: Remove the per-project artifacts that live OUTSIDE the
        # project folder. Deleting only projects/<id> used to leave the
        # imported copy, its extracted audio, every render and the editor
        # scratch on disk forever - the user saw the project disappear while
        # gigabytes stayed behind. Each candidate is rebuilt with safe_join and
        # re-checked against the data root, so a malformed id can never point
        # the deletion at a shared folder.
        data_root = self._storage.data_root
        artifacts = (
            ("sources", project_id),
            ("output", project_id),
            ("published", project_id),
            ("cache", f"edit-{project_id}"),
        )
        for parts in artifacts:
            try:
                target = paths.safe_join(data_root, *parts)
            except ValueError:
                continue
            if not os.path.isdir(target):
                continue
            if not paths.is_within(os.path.realpath(target), os.path.realpath(data_root)):
                error_items.append(target + ": outside the data root")
                continue
            import shutil  # noqa: PLC0415 - only needed on this path
            # Publication history outlives the project: a published video is
            # still on YouTube after the local project is gone, so the ledger
            # is copied into an archive instead of vanishing with the folder.
            ledger = os.path.join(target, "publications.json")
            if os.path.isfile(ledger):
                archive_dir = paths.safe_join(data_root, "published", "_archive")
                try:
                    os.makedirs(archive_dir, exist_ok=True)
                    stamp = __import__("time").strftime("%Y%m%d%H%M%S")
                    shutil.copy2(ledger, os.path.join(
                        archive_dir, f"{project_id}-{stamp}.json"))
                except OSError as exc:
                    error_items.append(f"publication archive: {exc}")
            try:
                shutil.rmtree(target)
                deleted_items.append(target)
            except OSError as exc:
                error_items.append(target + ": " + str(exc))

        # Step 5: Report results
        result: Dict[str, Any] = {
            'project_id': project_id,
            'deleted_items': deleted_items,
            'error_items': error_items,
            'deletion_successful': len(error_items) == 0,
        }

        if error_items:
            result['errors'] = error_items

        LOGGER.info(
            'Deleted project %s: %d items deleted, %d errors',
            project_id,
            len(deleted_items),
            len(error_items),
        )

        return result