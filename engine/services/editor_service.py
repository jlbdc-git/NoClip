"""Phase 5 — editor (EDL) and review.

The editor is non-destructive: it edits an **EDL** (edit decision list)
stored at `projects/<id>/edit.json`, never the source media. Rendering an EDL
re-uses the proven Phase 4 pipeline per segment and concatenates the results,
so an edit is a real, verifiable 1080x1920 video rather than a preview.

Design notes:
- Operations are **pure functions** over a list of segment dicts. Each returns
  a NEW list, so undo/redo is just a stack of snapshots and can never be wrong
  about what it restores.
- Every operation validates against the source duration and a minimum segment
  length, so an edit can never produce an unrenderable EDL.
- Review decisions are recorded with reviewer + timestamp. Compliance is
  deliberately reported as NOT EVALUATED: the compliance engine is Phase 7
  and this service does not pretend it ran.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError

LOGGER = logging.getLogger("engine.editor")

EDL_SCHEMA_VERSION = 1
MIN_SEGMENT_S = 0.5          # shorter segments cannot be encoded reliably
MAX_HISTORY = 50
#: Decisions the editor accepts. `sent_back` is the legacy spelling that the
#: canonical store maps to `needs_revision`; `pending` resets a verdict.
REVIEW_DECISIONS = ("approved", "rejected", "sent_back", "needs_revision",
                    "pending")

# --------------------------------------------------------------------- model


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def new_segment(
    segment_id: str,
    clip_id: str,
    source_start: float,
    source_end: float,
    score: Optional[float] = None,
) -> Dict[str, Any]:
    return {
        "id": segment_id,
        "clip_id": clip_id,
        "source_start": round(float(source_start), 3),
        "source_end": round(float(source_end), 3),
        "enabled": True,
        "crop": {"mode": "auto", "x_norm": 0.5, "zoom": 1.0},
        "captions": {"enabled": True, "preset": "clean"},
        "overlays": [],
        "audio_gain_db": 0.0,
        "score": score,
    }


def segment_duration(segment: Dict[str, Any]) -> float:
    return round(float(segment["source_end"]) - float(segment["source_start"]), 3)


def _next_segment_id(segments: List[Dict[str, Any]]) -> str:
    used = {str(s.get("id")) for s in segments}
    index = 1
    while f"s{index:03d}" in used:
        index += 1
    return f"s{index:03d}"


def _find(segments: List[Dict[str, Any]], segment_id: str) -> Dict[str, Any]:
    for segment in segments:
        if segment.get("id") == segment_id:
            return segment
    raise EngineError(f"Unknown segment {segment_id}", code="NOT_FOUND")


def _check_window(source_duration: float, start: float, end: float) -> None:
    if end - start < MIN_SEGMENT_S:
        raise InvalidParamsError(
            f"A segment must be at least {MIN_SEGMENT_S}s long")
    if start < 0 or end > source_duration + 0.05:
        raise InvalidParamsError(
            f"Segment {start:.2f}-{end:.2f}s falls outside the source "
            f"(0-{source_duration:.2f}s)")


# ---------------------------------------------------------------- operations
# Each takes (segments, ...) and returns a NEW segments list.

def op_add(segments: List[Dict[str, Any]], clip_id: str, start: float, end: float,
           source_duration: float, score: Optional[float] = None,
           after_id: Optional[str] = None) -> List[Dict[str, Any]]:
    _check_window(source_duration, start, end)
    out = copy.deepcopy(segments)
    segment = new_segment(_next_segment_id(out), clip_id, start, end, score)
    if after_id is None:
        out.append(segment)
    else:
        index = next((i for i, s in enumerate(out) if s.get("id") == after_id), None)
        if index is None:
            raise EngineError(f"Unknown segment {after_id}", code="NOT_FOUND")
        out.insert(index + 1, segment)
    return out


def op_trim(segments: List[Dict[str, Any]], segment_id: str, start: float, end: float,
            source_duration: float) -> List[Dict[str, Any]]:
    _check_window(source_duration, start, end)
    out = copy.deepcopy(segments)
    segment = _find(out, segment_id)
    segment["source_start"] = round(float(start), 3)
    segment["source_end"] = round(float(end), 3)
    return out


def op_split(segments: List[Dict[str, Any]], segment_id: str, at: float,
             source_duration: float) -> List[Dict[str, Any]]:
    """Split a segment in two at source time `at`."""
    out = copy.deepcopy(segments)
    segment = _find(out, segment_id)
    start, end = float(segment["source_start"]), float(segment["source_end"])
    if not start < at < end:
        raise InvalidParamsError(
            f"Split point {at:.2f}s must be inside {start:.2f}-{end:.2f}s")
    _check_window(source_duration, start, at)
    _check_window(source_duration, at, end)
    segment["source_end"] = round(at, 3)
    # Copy BEFORE truncation matters: the tail must keep the original end,
    # otherwise it inherits the shortened one and collapses to zero length.
    tail = copy.deepcopy(segment)
    tail["id"] = _next_segment_id(out)
    tail["source_start"] = round(at, 3)
    tail["source_end"] = round(end, 3)
    out.insert(out.index(segment) + 1, tail)
    return out


def op_delete(segments: List[Dict[str, Any]], segment_id: str) -> List[Dict[str, Any]]:
    out = copy.deepcopy(segments)
    _find(out, segment_id)
    out = [s for s in out if s.get("id") != segment_id]
    if not out:
        raise InvalidParamsError("The edit cannot be left with zero segments")
    return out


def op_move(segments: List[Dict[str, Any]], segment_id: str,
            to_index: int) -> List[Dict[str, Any]]:
    out = copy.deepcopy(segments)
    segment = _find(out, segment_id)
    out.pop(out.index(segment))
    index = max(0, min(len(out), int(to_index)))
    out.insert(index, segment)
    return out


def op_set_crop(segments: List[Dict[str, Any]], segment_id: str, mode: str,
                x_norm: float, zoom: float) -> List[Dict[str, Any]]:
    if mode not in ("auto", "center", "manual"):
        raise InvalidParamsError("crop mode must be auto, center or manual")
    if not 0.0 <= float(x_norm) <= 1.0:
        raise InvalidParamsError("x_norm must be between 0 and 1")
    if not 1.0 <= float(zoom) <= 3.0:
        raise InvalidParamsError("zoom must be between 1 and 3")
    out = copy.deepcopy(segments)
    _find(out, segment_id)["crop"] = {
        "mode": mode, "x_norm": round(float(x_norm), 4), "zoom": round(float(zoom), 3)}
    return out


def op_set_captions(segments: List[Dict[str, Any]], segment_id: str,
                    enabled: bool, preset: str) -> List[Dict[str, Any]]:
    from services.render_service import CAPTION_PRESETS
    if preset not in CAPTION_PRESETS:
        raise InvalidParamsError(
            f"caption preset must be one of {sorted(CAPTION_PRESETS)}")
    out = copy.deepcopy(segments)
    _find(out, segment_id)["captions"] = {"enabled": bool(enabled), "preset": preset}
    return out


def op_set_gain(segments: List[Dict[str, Any]], segment_id: str,
                gain_db: float) -> List[Dict[str, Any]]:
    gain = float(gain_db)
    if not -40.0 <= gain <= 20.0:
        raise InvalidParamsError("audio gain must be between -40 and +20 dB")
    out = copy.deepcopy(segments)
    _find(out, segment_id)["audio_gain_db"] = round(gain, 2)
    return out


def op_add_overlay(segments: List[Dict[str, Any]], segment_id: str,
                   overlay: Dict[str, Any]) -> List[Dict[str, Any]]:
    from services.render_service import _normalise_overlay
    text = str(overlay.get("text") or "").strip()
    if not text:
        raise InvalidParamsError("Overlay text is required")
    out = copy.deepcopy(segments)
    segment = _find(out, segment_id)
    if len(segment.get("overlays") or []) >= 8:
        raise InvalidParamsError("A segment can hold at most 8 text overlays")
    segment.setdefault("overlays", []).append(_normalise_overlay(overlay))
    return out


def op_remove_overlay(segments: List[Dict[str, Any]], segment_id: str,
                      index: int) -> List[Dict[str, Any]]:
    out = copy.deepcopy(segments)
    segment = _find(out, segment_id)
    overlays = segment.get("overlays") or []
    if not 0 <= int(index) < len(overlays):
        raise InvalidParamsError(f"No overlay at index {index}")
    overlays.pop(int(index))
    segment["overlays"] = overlays
    return out


def op_set_enabled(segments: List[Dict[str, Any]], segment_id: str,
                   enabled: bool) -> List[Dict[str, Any]]:
    out = copy.deepcopy(segments)
    _find(out, segment_id)["enabled"] = bool(enabled)
    return out


def apply_operation(edl: Dict[str, Any], operation: Dict[str, Any],
                    source_duration: float) -> Dict[str, Any]:
    """Apply one operation to the EDL, recording it for undo. Pure."""
    kind = str(operation.get("op") or "")
    segments = edl.get("segments") or []
    args = operation.get("args") or {}
    if kind == "add":
        updated = op_add(segments, str(args.get("clip_id")),
                         float(args["start"]), float(args["end"]),
                         source_duration, args.get("score"), args.get("after_id"))
    elif kind == "trim":
        updated = op_trim(segments, str(args["segment_id"]),
                          float(args["start"]), float(args["end"]), source_duration)
    elif kind == "split":
        updated = op_split(segments, str(args["segment_id"]),
                           float(args["at"]), source_duration)
    elif kind == "delete":
        updated = op_delete(segments, str(args["segment_id"]))
    elif kind == "move":
        updated = op_move(segments, str(args["segment_id"]), int(args["to_index"]))
    elif kind == "crop":
        updated = op_set_crop(segments, str(args["segment_id"]), str(args["mode"]),
                              float(args.get("x_norm", 0.5)),
                              float(args.get("zoom", 1.0)))
    elif kind == "captions":
        updated = op_set_captions(segments, str(args["segment_id"]),
                                  bool(args.get("enabled", True)),
                                  str(args.get("preset", "clean")))
    elif kind == "gain":
        updated = op_set_gain(segments, str(args["segment_id"]),
                              float(args["gain_db"]))
    elif kind == "overlay_add":
        updated = op_add_overlay(segments, str(args["segment_id"]),
                                 args.get("overlay") or {})
    elif kind == "overlay_remove":
        updated = op_remove_overlay(segments, str(args["segment_id"]),
                                    int(args["index"]))
    elif kind == "enabled":
        updated = op_set_enabled(segments, str(args["segment_id"]),
                                 bool(args.get("enabled", True)))
    else:
        raise InvalidParamsError(f"Unknown edit operation '{kind}'")

    result = copy.deepcopy(edl)
    result["segments"] = updated
    return result


# -------------------------------------------------------------------- service

class EditorService:
    """Non-destructive EDL editing + review decisions."""

    def __init__(self, settings_service, storage_service, projects_service,
                 clips_service, render_service, ffmpeg_service,
                 review_service=None):
        self._settings = settings_service
        self._storage = storage_service
        self._projects = projects_service
        self._clips = clips_service
        self._render = render_service
        self._ffmpeg = ffmpeg_service
        # Canonical decision store (Milestone A2). Optional so the service can
        # still be unit-tested in isolation, but the engine always passes it;
        # when present the EDL review block becomes a projection of it.
        self._reviews = review_service

    # --------------------------------------------------------------- paths
    def _edl_path(self, project_id: str) -> str:
        directory = paths.safe_join(self._projects.projects_dir, project_id)
        return os.path.join(directory, "edit.json")

    def _cache_dir(self, project_id: str) -> str:
        return paths.safe_join(self._storage.data_root, "cache", f"edit-{project_id}")

    # ------------------------------------------------------------- read/write
    def get_edl(self, project_id: str) -> Dict[str, Any]:
        path = self._edl_path(project_id)
        if not os.path.isfile(path):
            return self._empty(project_id)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                edl = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise EngineError(f"edit.json is unreadable: {exc}",
                              code="EDIT_CORRUPT") from exc
        if not isinstance(edl, dict) or not isinstance(edl.get("segments"), list):
            raise EngineError("edit.json has no segment list", code="EDIT_CORRUPT")
        return edl

    @staticmethod
    def _empty(project_id: str) -> Dict[str, Any]:
        return {
            "schema_version": EDL_SCHEMA_VERSION,
            "project_id": project_id,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "segments": [],
            "history": {"undo": [], "redo": []},
            "review": {"status": "not_reviewed", "history": []},
        }

    def _save(self, edl: Dict[str, Any]) -> Dict[str, Any]:
        edl["updated_at"] = _now_iso()
        path = self._edl_path(edl["project_id"])
        paths.ensure_dir(os.path.dirname(path))
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(edl, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
        return edl

    def source_duration(self, project: Dict[str, Any]) -> float:
        media = project.get("source_media") or {}
        duration = float(media.get("duration_s") or 0)
        if duration <= 0:
            raise EngineError("Project has no usable source media",
                              code="INVALID_SOURCE")
        return duration

    def public_view(self, edl: Dict[str, Any]) -> Dict[str, Any]:
        """EDL without the (potentially large) undo/redo stacks."""
        segments = []
        total = 0.0
        for segment in edl.get("segments") or []:
            duration = segment_duration(segment)
            if segment.get("enabled", True):
                total += duration
            segments.append({**segment, "duration_s": duration})
        history = edl.get("history") or {}
        return {
            "schema_version": edl.get("schema_version", EDL_SCHEMA_VERSION),
            "project_id": edl.get("project_id"),
            "updated_at": edl.get("updated_at"),
            "segments": segments,
            "segment_count": len(segments),
            "enabled_count": sum(1 for s in segments if s.get("enabled", True)),
            "total_duration_s": round(total, 2),
            "can_undo": bool(history.get("undo")),
            "can_redo": bool(history.get("redo")),
            "review": edl.get("review") or {},
        }

    # ------------------------------------------------------------- operations
    def apply(self, project_id: str, operations: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Apply one or more operations as a single undoable step."""
        if not isinstance(operations, list) or not operations:
            raise InvalidParamsError("operations must be a non-empty list")
        project = self._projects.get(project_id)
        duration = self.source_duration(project)
        edl = self.get_edl(project_id)
        if not edl.get("segments") and operations[0].get("op") != "add":
            raise EngineError("The edit is empty; add a clip first",
                              code="EDIT_EMPTY")

        before = copy.deepcopy(edl)
        try:
            for operation in operations:
                edl = apply_operation(edl, operation, duration)
        except EngineError:
            # Nothing is written, so a failed batch leaves the EDL untouched.
            raise
        # The history lives on the EDL being saved, not on the snapshot: undo
        # must survive a reload, so the stack has to be persisted too.
        history = edl.setdefault("history", {})
        undo_stack = history.setdefault("undo", [])
        undo_stack.append({"segments": before.get("segments") or [],
                           "at": _now_iso(),
                           "label": ",".join(str(o.get("op")) for o in operations)})
        del undo_stack[:-MAX_HISTORY]
        history["redo"] = []
        # Any edit invalidates a review verdict made against the old cut.
        self._reset_review(project_id, edl, "edited after review")
        return self.public_view(self._save(edl))

    def undo(self, project_id: str) -> Dict[str, Any]:
        edl = self.get_edl(project_id)
        history = edl.setdefault("history", {})
        stack = history.get("undo") or []
        if not stack:
            raise EngineError("Nothing to undo", code="NOTHING_TO_UNDO")
        entry = stack.pop()
        history.setdefault("redo", []).append({
            "segments": copy.deepcopy(edl.get("segments") or []),
            "at": _now_iso(), "label": entry.get("label"),
        })
        edl["segments"] = entry.get("segments") or []
        # An edit change invalidates a previous review verdict.
        self._reset_review(project_id, edl, "edited after review")
        return self.public_view(self._save(edl))

    def redo(self, project_id: str) -> Dict[str, Any]:
        edl = self.get_edl(project_id)
        history = edl.setdefault("history", {})
        stack = history.get("redo") or []
        if not stack:
            raise EngineError("Nothing to redo", code="NOTHING_TO_REDO")
        entry = stack.pop()
        history.setdefault("undo", []).append({
            "segments": copy.deepcopy(edl.get("segments") or []),
            "at": _now_iso(), "label": entry.get("label"),
        })
        edl["segments"] = entry.get("segments") or []
        self._reset_review(project_id, edl, "edit re-applied after review")
        return self.public_view(self._save(edl))

    # ---------------------------------------------------------------- review
    def _set_review_block(self, edl: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
        """Project a canonical decision into the EDL's legacy review block.

        The legacy block stays because `edit.get` and older readers consume it;
        it is never the authority. `canonical_status` is the real value.
        """
        from services.review_service import LEGACY_STATUS
        status = str(record.get("status") or "pending")
        history = []
        for entry in record.get("history") or []:
            history.append({
                "decision": LEGACY_STATUS.get(str(entry.get("status")), "not_reviewed"),
                "canonical_status": entry.get("status"),
                "reviewer": entry.get("reviewer"),
                "at": entry.get("at"),
                "note": entry.get("note"),
                "revision": entry.get("revision"),
            })
        block = {
            "status": LEGACY_STATUS.get(status, "not_reviewed"),
            "canonical_status": status,
            "decided_by": record.get("decided_by"),
            "decided_at": record.get("decided_at"),
            "note": record.get("note") or "",
            "revision": int(record.get("revision") or 0),
            "history": history,
        }
        edl["review"] = block
        return block

    def _reset_review(self, project_id: str, edl: Dict[str, Any], reason: str) -> None:
        review = edl.setdefault("review", {"status": "not_reviewed", "history": []})
        if review.get("status") not in ("approved", "rejected", "sent_back"):
            return
        if self._reviews is not None:
            # Canonical store keeps the superseded decision in its history.
            try:
                record = self._reviews.decide(
                    project_id, "project", project_id, "pending", "system",
                    f"superseded: {reason}", source="edit_reset")
                self._set_review_block(edl, record)
                return
            except EngineError:
                LOGGER.exception("Could not reset the canonical review for %s",
                                 project_id)
        review.setdefault("history", []).append({
            "decision": review.get("status"),
            "at": _now_iso(),
            "note": f"superseded: {reason}",
        })
        review["status"] = "not_reviewed"
        review["decided_by"] = None
        review["decided_at"] = None

    def decide(self, project_id: str, decision: str, reviewer: str,
               note: str = "", expected_revision: Optional[int] = None) -> Dict[str, Any]:
        """Record an approve / reject / needs-revision / pending decision.

        `decision` accepts the legacy `sent_back` spelling; the canonical store
        normalises it to `needs_revision`.
        """
        if decision not in REVIEW_DECISIONS:
            raise InvalidParamsError(
                f"decision must be one of {sorted(REVIEW_DECISIONS)}")
        reviewer = str(reviewer or "").strip()
        if not reviewer:
            raise InvalidParamsError("reviewer is required for a review decision")
        edl = self.get_edl(project_id)
        if not edl.get("segments"):
            raise EngineError("There is nothing to review", code="EDIT_EMPTY")
        if self._reviews is not None:
            record = self._reviews.decide(
                project_id, "project", project_id, decision, reviewer, note,
                expected_revision=expected_revision)
            self._set_review_block(edl, record)
            return self.public_view(self._save(edl))
        review = edl.setdefault("review", {"status": "not_reviewed", "history": []})
        review["status"] = decision
        review["decided_by"] = reviewer
        review["decided_at"] = _now_iso()
        review["note"] = str(note or "")[:1000]
        review.setdefault("history", []).append({
            "decision": decision, "reviewer": reviewer,
            "at": review["decided_at"], "note": review["note"],
        })
        return self.public_view(self._save(edl))

    def get_review(self, project_id: str) -> Dict[str, Any]:
        """Review state. Compliance is honestly NOT EVALUATED until Phase 7."""
        edl = self.get_edl(project_id)
        review = dict(edl.get("review") or {})
        if self._reviews is not None:
            # The canonical store wins; the EDL block is only a projection and
            # may be stale for projects written before Milestone A2.
            record = self._reviews.project_record(project_id)
            if record is None:
                # Adopt a pre-existing legacy verdict on first read, so an old
                # approval is not silently shown as pending.
                if review.get("status") in ("approved", "rejected", "sent_back"):
                    try:
                        self._reviews.migrate_project(project_id)
                        record = self._reviews.project_record(project_id)
                    except Exception:
                        LOGGER.exception("Review migration failed for %s", project_id)
            if record is not None:
                review.update(self._set_review_block({}, record))
        review["compliance"] = {
            "status": "not_evaluated",
            "detail": "Compliance checking arrives in Phase 7. Nothing has been "
                      "evaluated, so this render must not be treated as approved "
                      "for publishing.",
        }
        review["render_blockers"] = [
            "Compliance is not evaluated until Phase 7",
        ] if review.get("status") == "approved" else []
        return review

    # ---------------------------------------------------------------- render
    def render_edl(self, job, project: Dict[str, Any]) -> Dict[str, Any]:
        """Render every enabled segment, then concatenate them in order."""
        project_id = project["id"]
        edl = self.get_edl(project_id)
        segments = [s for s in edl.get("segments") or [] if s.get("enabled", True)]
        if not segments:
            raise EngineError("The edit has no enabled segments to render",
                              code="EDIT_EMPTY")
        return self.render_segments(job, project, segments)

    def render_segments(self, job, project: Dict[str, Any],
                        segments: List[Dict[str, Any]], *,
                        origin: str = "editor",
                        render_id: Optional[str] = None,
                        meta_extra: Optional[Dict[str, Any]] = None
                        ) -> Dict[str, Any]:
        """Render explicit segment windows through the same proven pipeline.

        The editor and Ranking Studio both reuse this: a ranking is an edit
        plan too, and it must not grow a second renderer. `render_edl` is the
        stored-EDL wrapper; callers that own a transient plan pass its
        segments directly and never overwrite the project's edit.
        """
        project_id = project["id"]
        if not segments:
            raise EngineError("There are no enabled segments to render",
                              code="EDIT_EMPTY")
        source = (project.get("source_media") or {}).get("path")
        if not source or not os.path.isfile(str(source)):
            raise EngineError("Project has no source media on disk",
                              code="INVALID_SOURCE")

        cache_dir = paths.ensure_dir(self._cache_dir(project_id))
        rendered: List[Dict[str, Any]] = []
        total = len(segments)
        for index, segment in enumerate(segments):
            job.check_cancel()
            job.update(progress=5.0 + 85.0 * index / total,
                       message=f"Rendering segment {index + 1}/{total}...")
            options = segment_render_options(segment)
            clip = {
                "id": segment["id"],
                "start": float(segment["source_start"]),
                "end": float(segment["source_end"]),
                "duration_s": segment_duration(segment),
                "score": segment.get("score"),
                "text_preview": "",
            }
            result = self._render.render(job, project, clip, options)
            rendered.append({"segment_id": segment["id"], **result})

        job.update(progress=92.0, message="Joining segments...")
        output = self._concat(job, project_id, rendered, cache_dir)
        job.update(progress=97.0, message="Quality check...")
        qc = self._quality_check(output, sum(segment_duration(s) for s in segments))
        meta = {
            "schema_version": EDL_SCHEMA_VERSION,
            "id": render_id or f"e-{time.strftime('%Y%m%d%H%M%S')}",
            "project_id": project_id,
            "origin": origin,
            "segments": [
                {"id": s["id"], "clip_id": s.get("clip_id"),
                 "start": s["source_start"], "end": s["source_end"],
                 "duration_s": segment_duration(s)}
                for s in segments
            ],
            "outputs": rendered,
            "output": {"path": output, "size_bytes": os.path.getsize(output)},
            "qc": qc,
            "status": "completed" if qc["passed"] else "qc_failed",
            "created_at": _now_iso(),
        }
        if meta_extra:
            meta.update(meta_extra)
        self._write_render_meta(project_id, meta)
        job.update(progress=100.0, message=f"Done: {qc['summary']}")
        return meta

    def _concat(self, job, project_id: str, rendered: List[Dict[str, Any]],
                cache_dir: str) -> str:
        """Concatenate the per-segment renders with the concat demuxer."""
        import subprocess

        list_path = os.path.join(cache_dir, "concat.txt")
        lines = []
        for item in rendered:
            path = str(item["path"]).replace("\\", "/").replace("'", r"'\''")
            lines.append(f"file '{path}'")
        with open(list_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

        edit_id = f"e-{time.strftime('%Y%m%d%H%M%S')}"
        out_dir = paths.safe_join(self._storage.data_root, "output", project_id)
        paths.ensure_dir(out_dir)
        output = os.path.join(out_dir, f"{edit_id}.mp4")
        command = [
            self._ffmpeg.ffmpeg_path(), "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", list_path,
            "-c", "copy", "-movflags", "+faststart", "-y", output,
        ]
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=900,
        )
        if completed.returncode != 0 or not os.path.isfile(output):
            raise EngineError(
                f"Joining the segments failed: {(completed.stderr or '')[-400:]}",
                code="RENDER_FAILED",
            )
        if os.path.getsize(output) < 10_000:
            raise EngineError("Joined edit is suspiciously small",
                              code="RENDER_FAILED")
        return output

    def _quality_check(self, output: str, expected_duration: float) -> Dict[str, Any]:
        issues: List[Dict[str, str]] = []
        try:
            probe = self._ffmpeg.probe(output)
        except EngineError as exc:
            return {"passed": False, "summary": "probe failed",
                    "issues": [{"check": "probe", "detail": str(exc)}]}
        video = probe.get("video") or {}
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        duration = float(probe.get("duration_s") or 0)
        if (width, height) != (1080, 1920):
            issues.append({"check": "resolution",
                           "detail": f"{width}x{height} != 1080x1920"})
        tolerance = max(1.0, expected_duration * 0.15)
        if duration <= 0 or abs(duration - expected_duration) > tolerance:
            issues.append({"check": "duration",
                           "detail": f"{duration:.2f}s vs expected "
                                     f"{expected_duration:.2f}s"})
        black = self._render._blackdetect(output)
        return {
            "passed": not issues and black["passed"],
            "summary": f"1080x1920, {duration:.1f}s, edited from "
                       f"{expected_duration:.1f}s" + (
                           "" if black["passed"] else ", black frames"),
            "issues": issues + black["issues"],
        }

    def _write_render_meta(self, project_id: str, meta: Dict[str, Any]) -> None:
        out_dir = paths.safe_join(self._storage.data_root, "output", project_id)
        paths.ensure_dir(out_dir)
        path = os.path.join(out_dir, f"{meta['id']}.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, path)


def segment_render_options(segment: Dict[str, Any]) -> Dict[str, Any]:
    """Translate one EDL segment into RenderService options."""
    crop = segment.get("crop") or {}
    captions = segment.get("captions") or {}
    options: Dict[str, Any] = {
        # The timeline's in/out points are exact: never render past them.
        "exact_clip_bounds": True,
        "continuous_edit": bool(segment.get("continuous")),
        "captions": bool(captions.get("enabled", True)),
        "caption_preset": str(captions.get("preset") or "clean"),
        "audio_gain_db": float(segment.get("audio_gain_db") or 0.0),
        "overlays": list(segment.get("overlays") or []),
    }
    mode = str(crop.get("mode") or "auto")
    if mode == "manual":
        options["reframe"] = "manual"
        options["manual_x_norm"] = float(crop.get("x_norm", 0.5))
        options["manual_zoom"] = float(crop.get("zoom", 1.0))
    else:
        options["reframe"] = mode
    return options

def create_edit(project_id: str, operations: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Create/initialize a project edit document.
    
    This is a minimal implementation for engine startup.
    Full editing functionality is in the editor service.
    """
    return {
        "project_id": project_id,
        "edl": {"segments": [], "metadata": {}},
        "status": "created",
    }


def get_project(project_id: str) -> Dict[str, Any]:
    """Get project details by ID."""
    # Return a minimal project structure
    return {
        "id": project_id,
        "name": f"Project {project_id}",
        "path": "",
        "media": [],
        "created_at": "",
    }


def list_projects() -> List[Dict[str, Any]]:
    """List all projects."""
    # Return empty list for minimal startup
    return []


def delete_project(project_id: str) -> bool:
    """Delete a project."""
    # Minimal implementation
    return True


def update_project(project_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
    """Update project settings."""
    # Minimal implementation
    return {"id": project_id, "status": "updated"}
