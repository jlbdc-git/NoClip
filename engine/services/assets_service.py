"""Project asset registry (Milestone A2).

NoClip already wrote every artifact it produced into a predictable place
(`sources/<id>/`, `output/<id>/`, `projects/<id>/`), but nothing described them
as a set: the UI had to know the layout, deletion had to guess, and a missing
file was invisible until a render failed.

`projects/<id>/assets.json` is now the canonical inventory. It never copies,
moves or rewrites a media file - it registers the files that already exist,
with a stable id derived from the project and the workspace-relative path, so
running reconciliation twice cannot duplicate a record.

Rules enforced here:
- an asset always belongs to exactly one project; paths outside that project's
  workspace roots are refused, anywhere.
- `missing` is a real status: the record stays so the user sees the problem,
  and reconciliation flips it back when the file reappears.
- deletion resolves the record's path again, re-validates it, deletes only
  project-owned files, and then removes the record. Registry files themselves
  (`project.json`, `assets.json`, `reviews.json`, `research.json`) are never
  deletable through this API.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError, NotFoundError

LOGGER = logging.getLogger("engine.assets")

ASSET_SCHEMA_VERSION = 1

ASSET_TYPES = (
    "original_video",
    "imported_media",
    "audio",
    "transcript",
    "research_document",
    "image",
    "thumbnail",
    "caption",
    "generated_video",
    "render_output",
    "supporting_file",
)

#: Files that describe the project rather than media it owns. They are not
#: assets and can never be deleted through the asset API.
REGISTRY_FILES = ("project.json", "assets.json", "reviews.json", "research.json")

ASSET_STATUSES = ("ready", "missing", "processing", "failed")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _write_json(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
        from core.fs import atomic_replace
        atomic_replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


class AssetsService:
    """Canonical asset inventory for every project."""

    def __init__(self, storage_service, projects_service, render_service=None):
        self._storage = storage_service
        self._projects = projects_service
        self._renders = render_service

    # ------------------------------------------------------------------ paths
    @property
    def projects_dir(self) -> str:
        return os.path.join(self._storage.data_root, "projects")

    def _project_dir(self, project_id: str) -> str:
        if not paths.valid_project_id(project_id):
            raise InvalidParamsError("Invalid project id")
        directory = paths.safe_join(self.projects_dir, project_id)
        if not os.path.isdir(directory):
            raise NotFoundError(f"Project not found: {project_id}")
        return directory

    def _registry_path(self, project_id: str) -> str:
        return os.path.join(self._project_dir(project_id), "assets.json")

    def _load(self, project_id: str) -> Dict[str, Any]:
        path = self._registry_path(project_id)
        document: Dict[str, Any] = {}
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    document = json.load(handle)
            except (OSError, json.JSONDecodeError):
                LOGGER.exception("assets.json unreadable for %s", project_id)
                document = {}
        if not isinstance(document, dict):
            document = {}
        if not isinstance(document.get("assets"), dict):
            legacy = document.get("items")
            assets = {}
            if isinstance(legacy, list):
                for item in legacy:
                    if isinstance(item, dict) and item.get("id"):
                        assets[str(item["id"])] = item
            document = {"schema_version": ASSET_SCHEMA_VERSION, "assets": assets}
        document.setdefault("schema_version", ASSET_SCHEMA_VERSION)
        return document

    def _save(self, project_id: str, document: Dict[str, Any]) -> None:
        document["schema_version"] = ASSET_SCHEMA_VERSION
        document["updated_at"] = _now_iso()
        _write_json(self._registry_path(project_id), document)

    # ------------------------------------------------------------- ownership
    def owned_roots(self, project_id: str) -> List[str]:
        """Workspace folders this project is allowed to own files in."""
        root = self._storage.data_root
        return [
            paths.safe_join(root, "projects", project_id),
            paths.safe_join(root, "sources", project_id),
            paths.safe_join(root, "output", project_id),
            paths.safe_join(root, "published", project_id),
            paths.safe_join(root, "cache", f"edit-{project_id}"),
        ]

    def owns_path(self, project_id: str, path: str) -> bool:
        if not path:
            return False
        try:
            real = os.path.realpath(path)
        except OSError:
            return False
        for root in self.owned_roots(project_id):
            if paths.is_within(real, root):
                return True
        return False

    def _relpath(self, project_id: str, path: str) -> str:
        try:
            return os.path.relpath(os.path.realpath(path),
                                   os.path.realpath(self._storage.data_root))
        except (OSError, ValueError):
            return os.path.basename(path)

    def _asset_id(self, project_id: str, relpath: str) -> str:
        digest = hashlib.sha1(f"{project_id}|{relpath}".encode("utf-8")).hexdigest()
        return f"a-{digest[:12]}"

    # -------------------------------------------------------------- register
    def register(self, project_id: str, path: str, asset_type: str,
                 *, origin: str = "workspace", filename: Optional[str] = None,
                 status: Optional[str] = None,
                 related_to: Optional[str] = None,
                 metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Register (or refresh) one file. Idempotent by relative path."""
        if asset_type not in ASSET_TYPES:
            raise InvalidParamsError(f"asset type must be one of {list(ASSET_TYPES)}")
        if not self.owns_path(project_id, path):
            raise EngineError(
                f"Refusing to register a file outside project {project_id}: {path}",
                code="ASSET_OUTSIDE_PROJECT")
        relpath = self._relpath(project_id, path)
        asset_id = self._asset_id(project_id, relpath)
        document = self._load(project_id)
        existing = document["assets"].get(asset_id) or {}
        file_exists = os.path.isfile(path)
        resolved_status = status or ("ready" if file_exists else "missing")
        record = {
            "id": asset_id,
            "project_id": project_id,
            "type": asset_type,
            "original_filename": filename or existing.get("original_filename")
            or os.path.basename(path),
            "path": path,
            "relpath": relpath,
            "created_at": existing.get("created_at") or _now_iso(),
            "origin": origin,
            "status": resolved_status,
            "size_bytes": os.path.getsize(path) if file_exists else 0,
            "related_to": related_to if related_to is not None
            else existing.get("related_to"),
            "metadata": {**(existing.get("metadata") or {}), **(metadata or {})},
            "updated_at": _now_iso(),
        }
        if file_exists and resolved_status == "missing":
            record["status"] = "ready"
        document["assets"][asset_id] = record
        self._save(project_id, document)
        return record

    # ------------------------------------------------------------ reconcile
    def reconcile(self, project_id: str) -> Dict[str, Any]:
        """Synchronise the registry with what is actually on disk.

        Adds files that exist and were never registered, marks registered files
        that disappeared as `missing` (never silently drops the record), and
        removes duplicate records that point at the same file. Idempotent.
        """
        project = self._projects.get(project_id)
        document = self._load(project_id)
        before = len(document["assets"])
        candidates: List[Dict[str, Any]] = []

        source = project.get("source_media") or {}
        source_path = str(source.get("path") or "")
        if source_path:
            candidates.append({
                "path": source_path,
                "type": "imported_media" if source.get("copied") else "original_video",
                "origin": "import",
                "filename": source.get("filename"),
                "metadata": {"duration_s": source.get("duration_s")},
            })

        audio_path = paths.safe_join(self._storage.data_root, "sources",
                                     project_id, "audio", "source-16k.wav")
        if os.path.isfile(audio_path):
            candidates.append({"path": audio_path, "type": "audio",
                               "origin": "audio_extract"})

        transcript_path = os.path.join(self._project_dir(project_id),
                                       "transcript.json")
        if os.path.isfile(transcript_path):
            candidates.append({"path": transcript_path, "type": "transcript",
                               "origin": "transcription"})

        for name, asset_type in (("edit.json", "supporting_file"),
                                 ("clips.json", "supporting_file"),
                                 ("research.json", "research_document")):
            candidate = os.path.join(self._project_dir(project_id), name)
            if os.path.isfile(candidate):
                candidates.append({"path": candidate, "type": asset_type,
                                   "origin": "engine"})

        renders = []
        if self._renders is not None:
            try:
                renders = self._renders.list_renders(project_id)
            except Exception:
                LOGGER.exception("Could not list renders for %s", project_id)
        source_asset_id = None
        if source_path and os.path.isfile(source_path):
            source_asset_id = self._asset_id(
                project_id, self._relpath(project_id, source_path))
        for render in renders:
            output = render.get("output") or {}
            output_path = str(output.get("path") or "")
            if not output_path:
                continue
            candidates.append({
                "path": output_path,
                "type": "render_output",
                "origin": "render" if render.get("origin") != "editor" else "edit_render",
                "related_to": source_asset_id,
                "metadata": {"render_id": render.get("id"),
                             "render_status": render.get("status"),
                             "clip_id": render.get("clip_id")},
                "filename": os.path.basename(output_path),
            })

        seen_paths = set()
        for candidate in candidates:
            path = candidate["path"]
            if not path or not os.path.isfile(path):
                continue
            real = os.path.realpath(path)
            if real in seen_paths:
                continue
            seen_paths.add(real)
            try:
                self.register(project_id, path, candidate["type"],
                              origin=candidate.get("origin") or "workspace",
                              filename=candidate.get("filename"),
                              related_to=candidate.get("related_to"),
                              metadata=candidate.get("metadata"))
            except EngineError:
                LOGGER.warning("Skipped asset outside project: %s", path)

        document = self._load(project_id)
        # Duplicate safety: two ids pointing at the same real file keep newest.
        by_real: Dict[str, str] = {}
        removed_duplicates = 0
        for asset_id in sorted(document["assets"],
                               key=lambda k: document["assets"][k].get("updated_at")
                               or ""):
            record = document["assets"][asset_id]
            real = os.path.realpath(str(record.get("path") or ""))
            if real in by_real:
                document["assets"].pop(asset_id, None)
                removed_duplicates += 1
            else:
                by_real[real] = asset_id
        missing = 0
        for record in document["assets"].values():
            exists = os.path.isfile(str(record.get("path") or ""))
            if not exists:
                if record.get("status") != "missing":
                    record["status"] = "missing"
                    missing += 1
                record["size_bytes"] = 0
            elif record.get("status") == "missing":
                record["status"] = "ready"
                try:
                    record["size_bytes"] = os.path.getsize(record["path"])
                except OSError:
                    record["size_bytes"] = 0
        if removed_duplicates:
            self._save(project_id, document)
        elif missing or len(document["assets"]) != before:
            self._save(project_id, document)
        return {
            "project_id": project_id,
            "assets": len(document["assets"]),
            "added": len(document["assets"]) - before + removed_duplicates,
            "missing": sum(1 for record in document["assets"].values()
                           if record.get("status") == "missing"),
            "duplicates_removed": removed_duplicates,
        }

    def migrate_all(self) -> Dict[str, Any]:
        """Register the assets of every existing project (idempotent)."""
        report: Dict[str, Any] = {"projects": 0, "assets": 0, "missing": 0}
        if not os.path.isdir(self.projects_dir):
            return report
        for entry in sorted(os.listdir(self.projects_dir)):
            if not paths.valid_project_id(entry):
                continue
            if not os.path.isdir(os.path.join(self.projects_dir, entry)):
                continue
            try:
                result = self.reconcile(entry)
                report["projects"] += 1
                report["assets"] += result["assets"]
                report["missing"] += result["missing"]
            except Exception:
                LOGGER.exception("Asset migration failed for %s", entry)
        return report

    # ------------------------------------------------------------------ reads
    def list(self, project_id: str, *, reconcile: bool = True,
             asset_type: Optional[str] = None) -> Dict[str, Any]:
        if reconcile:
            self.reconcile(project_id)
        document = self._load(project_id)
        records = sorted(document["assets"].values(),
                         key=lambda item: (item.get("type") or "",
                                           item.get("created_at") or ""))
        if asset_type:
            if asset_type not in ASSET_TYPES:
                raise InvalidParamsError(
                    f"asset type must be one of {list(ASSET_TYPES)}")
            records = [r for r in records if r.get("type") == asset_type]
        counts: Dict[str, int] = {name: 0 for name in ASSET_TYPES}
        for record in records:
            counts[record.get("type", "supporting_file")] = \
                counts.get(record.get("type", "supporting_file"), 0) + 1
        return {"project_id": project_id, "assets": records, "counts": counts,
                "missing": sum(1 for r in records if r.get("status") == "missing")}

    def summary(self, project_id: str) -> Dict[str, int]:
        """Counts without reconciling (dashboard fast path)."""
        try:
            document = self._load(project_id)
        except Exception:
            return {"total": 0, "missing": 0}
        assets = document["assets"].values()
        return {"total": len(list(assets)),
                "missing": sum(1 for r in document["assets"].values()
                               if r.get("status") == "missing")}

    def get(self, project_id: str, asset_id: str) -> Dict[str, Any]:
        document = self._load(project_id)
        record = document["assets"].get(asset_id)
        if not record:
            raise NotFoundError(f"Unknown asset: {asset_id}")
        return record

    # ---------------------------------------------------------------- delete
    def delete(self, project_id: str, asset_id: str) -> Dict[str, Any]:
        """Remove one asset's file and record, with ownership re-validation."""
        record = self.get(project_id, asset_id)
        path = str(record.get("path") or "")
        filename = os.path.basename(path)
        if filename in REGISTRY_FILES:
            raise EngineError(
                "Project registry files cannot be deleted as assets",
                code="ASSET_PROTECTED")
        if not self.owns_path(project_id, path):
            raise EngineError(
                "Refusing to delete a file outside this project's workspace",
                code="ASSET_OUTSIDE_PROJECT")
        removed = False
        if os.path.isfile(path):
            try:
                os.unlink(path)
                removed = True
            except OSError as exc:
                raise EngineError(f"Could not delete asset: {exc}",
                                  code="ASSET_DELETE_FAILED") from exc
        document = self._load(project_id)
        document["assets"].pop(asset_id, None)
        # Anything that pointed at the deleted file is now detached, not lost.
        for other in document["assets"].values():
            if other.get("related_to") == asset_id:
                other["related_to"] = None
        self._save(project_id, document)
        return {"project_id": project_id, "asset_id": asset_id,
                "path": path, "deleted": removed, "record_removed": True}

    def prune_missing(self, project_id: str) -> Dict[str, Any]:
        """Drop records whose files are gone (explicit user action only)."""
        document = self._load(project_id)
        doomed = [asset_id for asset_id, record in document["assets"].items()
                  if not os.path.isfile(str(record.get("path") or ""))]
        for asset_id in doomed:
            document["assets"].pop(asset_id, None)
        if doomed:
            self._save(project_id, document)
        return {"project_id": project_id, "removed": len(doomed)}
