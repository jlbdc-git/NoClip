"""Media import/analysis service.

Rules:
- Originals are NEVER modified: importing either registers the original path
  or copies it into <data_root>/sources/<project_id>/ (copy is the default).
- Every import is validated with a real ffprobe: video stream required,
  audio optional (transcription requires audio and will refuse without it).
"""
from __future__ import annotations

import logging
import hashlib
import os
import shutil
import time
from typing import Any, Dict, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError, NotFoundError

LOGGER = logging.getLogger("engine.media")

AUDIO_SAMPLE_RATE = 16000
AUDIO_DIR = "audio"

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".mpg", ".mpeg",
    ".ts", ".flv", ".wmv", ".3gp",
}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


#: Bytes sampled from the head/middle/tail of a source to identify it. A full
#: hash of a multi-gigabyte recording wastes seconds on every import; the
#: sampled digest plus the exact size is stable for real media edits.
FINGERPRINT_CHUNK_BYTES = 4 * 1024 * 1024


def content_key(path: str, size: Optional[int] = None) -> str:
    """Stable content fingerprint for a media file (cache identity)."""
    try:
        size = int(size if size is not None else os.path.getsize(path))
    except OSError:
        return ""
    digest = hashlib.sha256()
    digest.update(f"{size}".encode("ascii"))
    try:
        with open(path, "rb") as handle:
            digest.update(handle.read(FINGERPRINT_CHUNK_BYTES))
            if size > 2 * FINGERPRINT_CHUNK_BYTES:
                handle.seek(max(0, size // 2))
                digest.update(handle.read(FINGERPRINT_CHUNK_BYTES))
                handle.seek(max(0, size - FINGERPRINT_CHUNK_BYTES))
                digest.update(handle.read(FINGERPRINT_CHUNK_BYTES))
    except OSError:
        return ""
    return digest.hexdigest()


class MediaService:
    def __init__(self, settings_service, storage_service, projects_service, ffmpeg_service):
        self._settings = settings_service
        self._storage = storage_service
        self._projects = projects_service
        self._ffmpeg = ffmpeg_service

    # ------------------------------------------------------------------ import
    def import_media(self, project_id: str, source_path: str, copy: bool = True) -> Dict[str, Any]:
        """Validate, (optionally) copy and register a source video on a project."""
        project = self._projects.get(project_id)
        if (project.get("source_media") or {}).get("path"):
            raise InvalidParamsError(
                "Project already has a source. Create a new project or remove it first."
            )

        expanded = paths.expand_path(source_path)
        if not os.path.isfile(expanded):
            raise NotFoundError(f"File not found: {expanded}")
        size = os.path.getsize(expanded)
        if size == 0:
            raise InvalidParamsError("File is empty")
        if os.path.splitext(expanded)[1].lower() not in VIDEO_EXTENSIONS:
            raise InvalidParamsError(
                f"Unsupported file type '{os.path.splitext(expanded)[1]}'. "
                f"Supported: {', '.join(sorted(VIDEO_EXTENSIONS))}"
            )

        probe = self._ffmpeg.probe(expanded)
        if not probe.get("video"):
            raise InvalidParamsError("No video stream found in file")
        if not probe.get("duration_s"):
            raise InvalidParamsError("Could not determine duration")

        used_path = expanded
        copied = False
        if copy and not self._is_project_source(project_id, expanded):
            used_path = self._copy_into_sources(project_id, expanded)
            copied = True
        elif copy:
            used_path = expanded  # already inside this project's sources folder

        media = {
            "original_path": expanded,
            "path": used_path,
            "copied": copied,
            # Content identity, used by the transcript cache: the same file
            # processed again (a re-run, a retry, a second project) must not
            # pay for Whisper a second time.
            "content_key": content_key(used_path, size),
            "filename": os.path.basename(used_path),
            "size_bytes": size,
            "container": probe.get("container"),
            "duration_s": probe.get("duration_s"),
            "bitrate_bps": probe.get("bitrate_bps"),
            "video": probe.get("video"),
            "audio": probe.get("audio"),
            "has_audio": bool(probe.get("audio")),
            "imported_at": _now_iso(),
        }
        self._projects.set_source_media(project_id, media)
        LOGGER.info("Imported media for %s: %s (copy=%s)", project_id, used_path, copied)
        return media

    @staticmethod
    def _is_project_source(project_id: str, path: str) -> bool:
        sources_root = os.path.join("sources", project_id)
        return sources_root.replace("\\", "/").lower() in path.replace("\\", "/").lower()

    def _copy_into_sources(self, project_id: str, source: str) -> str:
        target_dir = paths.safe_join(self._storage.data_root, "sources", project_id)
        paths.ensure_dir(target_dir)
        base = paths.sanitize_filename(os.path.splitext(os.path.basename(source))[0])
        ext = os.path.splitext(source)[1].lower()
        candidate = os.path.join(target_dir, base + ext)
        counter = 1
        while os.path.exists(candidate):
            candidate = os.path.join(target_dir, f"{base} ({counter}){ext}")
            counter += 1
        shutil.copy2(source, candidate)
        return candidate

    def remove_media(self, project_id: str) -> Dict[str, Any]:
        """Detach the registered source; a copied file is moved to trash."""
        project = self._projects.get(project_id)
        source = project.get("source_media") or {}
        if not source.get("path"):
            raise NotFoundError("Project has no source media")
        removed_path: Optional[str] = None
        if source.get("copied") and os.path.isfile(source["path"]):
            removed_path = self._storage.move_to_trash(source["path"], "sources")
        self._projects.set_source_media(project_id, None)
        return {"removed": True, "trash_path": removed_path}

    # ----------------------------------------------------------- audio extraction
    def project_audio_path(self, project_id: str) -> str:
        return paths.safe_join(
            self._storage.data_root, "sources", project_id, AUDIO_DIR, "source-16k.wav"
        )

    def extract_audio(self, project_id: str, *, overwrite: bool = False) -> Dict[str, Any]:
        """Extract 16 kHz mono PCM WAV - the format Whisper models prefer."""
        project = self._projects.get(project_id)
        source = project.get("source_media") or {}
        if not source.get("path"):
            raise InvalidParamsError("Project has no imported media")
        if not source.get("has_audio"):
            raise InvalidParamsError("Source has no audio stream; cannot transcribe")
        if not os.path.isfile(source["path"]):
            raise NotFoundError(f"Source file is missing: {source['path']}")

        out_path = self.project_audio_path(project_id)
        if os.path.isfile(out_path) and not overwrite:
            return {"audio_path": out_path, "size_bytes": os.path.getsize(out_path), "reused": True}
        paths.ensure_dir(os.path.dirname(out_path))

        self._ffmpeg.extract_audio_wav(source["path"], out_path, sample_rate=AUDIO_SAMPLE_RATE)
        return {"audio_path": out_path, "size_bytes": os.path.getsize(out_path), "reused": False}

    # --------------------------------------------------------------- thumbnails
    def thumbnail(self, source_path: str, at_s: float = 0.0,
                  width: int = 540) -> Dict[str, Any]:
        """Extract ONE real frame from a file inside the workspace.

        Used by the Phase 5 review screen for a genuine preview still. Only
        files under the workspace data root are allowed, so this cannot be
        pointed at arbitrary paths on the machine.
        """
        resolved = paths.expand_path(str(source_path or ""))
        root = os.path.realpath(self._storage.data_root)
        if not os.path.realpath(resolved).startswith(root + os.sep):
            raise InvalidParamsError(
                "Thumbnails can only be taken from files inside the AI Clipper "
                "workspace (renders, sources and cache)")
        if not os.path.isfile(resolved):
            raise NotFoundError(f"File not found: {resolved}")
        at_s = max(0.0, float(at_s or 0.0))
        width = max(160, min(1080, int(width or 540)))

        digest = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:12]
        thumb_dir = paths.safe_join(self._storage.data_root, "cache", "thumbs")
        paths.ensure_dir(thumb_dir)
        out_path = os.path.join(thumb_dir, f"{digest}-{int(round(at_s * 1000))}.jpg")
        if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
            return {"path": out_path, "at_s": at_s, "width": width,
                    "reused": True}
        self._ffmpeg.extract_frame(resolved, out_path, at_s=at_s, width=width)
        if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            raise EngineError("Could not extract a preview frame",
                              code="EXTERNAL_TOOL")
        return {"path": out_path, "at_s": at_s, "width": width,
                "size_bytes": os.path.getsize(out_path), "reused": False}

    # ------------------------------------------------------------------- library
    def library(self) -> Dict[str, Any]:
        items = []
        for project in self._projects.list_projects():
            source = project.get("source_media") or {}
            if not source:
                continue
            items.append({
                "project_id": project["id"],
                "project_name": project.get("name", project["id"]),
                "project_status": project.get("status"),
                "transcript_status": (project.get("transcript") or {}).get("status"),
                "source": {
                    "filename": source.get("filename"),
                    "path": source.get("path"),
                    "copied": source.get("copied"),
                    "size_bytes": source.get("size_bytes"),
                    "duration_s": source.get("duration_s"),
                    "video": source.get("video"),
                    "has_audio": source.get("has_audio"),
                },
            })
        return {"items": items}
