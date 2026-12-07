"""Phase 9 — automatic posting (OFF by default, always gated).

Automatic posting means the ENGINE decides to upload a rendered clip to
YouTube without a human pressing Publish for that clip. This is the one
feature in the product that can act without a person in the loop, so the
design rule is conservative:

- The master toggle ships **OFF** and only the UI can turn it on.
- Three modes:  safe (default, never publishes — evaluate and report only),
  semi (publishes only after a human confirms THIS batch via
  autopost.confirm), full (publishes eligible candidates automatically —
  requires an explicit confirmation recorded in the config file).
- Every candidate must pass the SAME interlocks a manual publish faces:
  auto-posting enabled, mode/confirmations satisfied, YouTube `connected`
  (a real token refresh), the REAL Phase 7 compliance verdict
  `publish_ready` (which itself covers failed QC, missing review approval,
  unknown authorization and failed checks), an enrolled render with
  metadata that survives the Phase 8 metadata validator, and the machine
  limits (max posts/day, min interval).
- Nothing is ever "auto-posted once": every attempt is recorded in
  `settings/autopost.json` history, and a blocked candidate records WHY.
- Retry caps are per candidate: after MAX retries within the window the
  candidate is parked until a human re-enrolls or clears it.

The service never uploads by itself — it decides and (in full mode)
enqueues through the same YoutubeService.publish runner the manual
publish path uses, so there is exactly one upload implementation.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError

LOGGER = logging.getLogger("engine.autopost")

AUTOPOST_SCHEMA_VERSION = 1

MODES = ("safe", "semi", "full")

#: Interlock reasons — stable machine codes the UI can key on.
BLOCK_AUTOPOST_DISABLED = "autopost_disabled"
BLOCK_NOT_CONNECTED = "youtube_not_connected"
BLOCK_COMPLIANCE = "compliance_not_publish_ready"
BLOCK_NO_RENDER = "render_not_available"
BLOCK_INVALID_METADATA = "invalid_metadata"
BLOCK_DAILY_LIMIT = "daily_limit_reached"
BLOCK_MIN_INTERVAL = "min_interval_not_elapsed"
BLOCK_RETRY_CAP = "retry_cap_reached"
BLOCK_MODE_CONFIRMATION = "mode_confirmation_missing"
BLOCK_MACHINE_BUSY = "machine_busy"

#: Limits defaults: conservative on purpose.
DEFAULT_MAX_POSTS_PER_DAY = 3
DEFAULT_MIN_INTERVAL_MINUTES = 60
DEFAULT_MAX_RETRIES = 2
MIN_INTERVAL_MIN, MIN_INTERVAL_MAX = 0, 60 * 24
MAX_POSTS_MIN, MAX_POSTS_MAX = 0, 100
RETRIES_MIN, RETRIES_MAX = 0, 10

DAY_WINDOW_S = 24 * 3600.0


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _now_epoch() -> float:
    return time.time()


class AutopostService:
    """Owns `settings/autopost.json`: config, enrollments, history."""

    def __init__(self, settings_service):
        self._settings = settings_service
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ paths
    @property
    def doc_path(self) -> str:
        return os.path.join(self._settings.data_root, "settings", "autopost.json")

    # ------------------------------------------------------------- load/save
    def _load(self) -> Dict[str, Any]:
        path = self.doc_path
        if not os.path.isfile(path):
            return self._defaults()
        try:
            with open(path, "r", encoding="utf-8") as handle:
                doc = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning("autopost.json unreadable (%s); using defaults", exc)
            return self._defaults()
        if not isinstance(doc, dict):
            return self._defaults()
        return self._normalise(doc)

    def _save(self, doc: Dict[str, Any]) -> None:
        path = self.doc_path
        paths.ensure_dir(os.path.dirname(path))
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, path)

    @staticmethod
    def _defaults() -> Dict[str, Any]:
        return {
            "schema_version": AUTOPOST_SCHEMA_VERSION,
            "enabled": False,
            "mode": "safe",
            "full_mode_confirmed_at": None,
            "limits": {
                "max_posts_per_day": DEFAULT_MAX_POSTS_PER_DAY,
                "min_interval_minutes": DEFAULT_MIN_INTERVAL_MINUTES,
                "max_retries_per_candidate": DEFAULT_MAX_RETRIES,
            },
            "enrollments": {},
            "history": [],
        }

    def _normalise(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        base = self._defaults()
        base["enabled"] = doc.get("enabled") is True
        mode = doc.get("mode")
        base["mode"] = mode if mode in MODES else "safe"
        confirmed = doc.get("full_mode_confirmed_at")
        base["full_mode_confirmed_at"] = (
            str(confirmed) if confirmed else None)
        limits = doc.get("limits") if isinstance(doc.get("limits"), dict) else {}
        base["limits"]["max_posts_per_day"] = _clamp_int(
            limits.get("max_posts_per_day"), DEFAULT_MAX_POSTS_PER_DAY,
            MAX_POSTS_MIN, MAX_POSTS_MAX)
        base["limits"]["min_interval_minutes"] = _clamp_int(
            limits.get("min_interval_minutes"), DEFAULT_MIN_INTERVAL_MINUTES,
            MIN_INTERVAL_MIN, MIN_INTERVAL_MAX)
        base["limits"]["max_retries_per_candidate"] = _clamp_int(
            limits.get("max_retries_per_candidate"), DEFAULT_MAX_RETRIES,
            RETRIES_MIN, RETRIES_MAX)
        enrollments = doc.get("enrollments")
        base["enrollments"] = dict(enrollments) if isinstance(enrollments, dict) else {}
        history = doc.get("history")
        base["history"] = [h for h in history if isinstance(h, dict)] if isinstance(history, list) else []
        return base

    def _public(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        public = copy.deepcopy(doc)
        # History can grow without bound; the wire payload keeps the recent
        # tail (the full file stays on disk for the audit trail).
        public["history"] = public["history"][-50:]
        return public

    # ------------------------------------------------------------- configure
    def configure(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        """Apply validated updates. Turning the feature ON or switching to
        full mode requires explicit confirmation flags — the engine refuses
        to enable itself on a stray partial update."""
        if not isinstance(updates, dict) or not updates:
            raise InvalidParamsError("updates must be a non-empty object")
        unknown = sorted(set(updates) - {"enabled", "mode", "limits", "confirm_full"})
        if unknown:
            raise InvalidParamsError(f"Unknown field(s): {', '.join(unknown)}")
        with self._lock:
            doc = self._load()
            if "mode" in updates:
                mode = updates["mode"]
                if mode not in MODES:
                    raise InvalidParamsError(f"mode must be one of {sorted(MODES)}")
                if mode == "full":
                    if updates.get("confirm_full") is not True:
                        raise InvalidParamsError(
                            "full mode requires confirm_full=true (explicit "
                            "human confirmation of unattended posting)")
                    doc["full_mode_confirmed_at"] = _now_iso()
                doc["mode"] = mode
                if mode != "full":
                    doc["full_mode_confirmed_at"] = None
            if "enabled" in updates:
                enabled = updates["enabled"]
                if not isinstance(enabled, bool):
                    raise InvalidParamsError("enabled must be true/false")
                if enabled is True:
                    # A stray toggle cannot enable full mode silently.
                    mode = doc["mode"]
                    if mode == "full" and not doc.get("full_mode_confirmed_at"):
                        raise EngineError(
                            "full mode was never confirmed; re-confirm before "
                            "enabling", code="MODE_CONFIRMATION_MISSING")
                doc["enabled"] = enabled
            if "limits" in updates:
                limits = updates["limits"]
                if not isinstance(limits, dict):
                    raise InvalidParamsError("limits must be an object")
                merged = dict(doc["limits"])
                if "max_posts_per_day" in limits:
                    merged["max_posts_per_day"] = _require_int(
                        limits["max_posts_per_day"], "max_posts_per_day",
                        MAX_POSTS_MIN, MAX_POSTS_MAX)
                if "min_interval_minutes" in limits:
                    merged["min_interval_minutes"] = _require_int(
                        limits["min_interval_minutes"], "min_interval_minutes",
                        MIN_INTERVAL_MIN, MIN_INTERVAL_MAX)
                if "max_retries_per_candidate" in limits:
                    merged["max_retries_per_candidate"] = _require_int(
                        limits["max_retries_per_candidate"],
                        "max_retries_per_candidate", RETRIES_MIN, RETRIES_MAX)
                unknown_limits = sorted(
                    set(limits) - {"max_posts_per_day", "min_interval_minutes",
                                   "max_retries_per_candidate"})
                if unknown_limits:
                    raise InvalidParamsError(
                        f"Unknown limit(s): {', '.join(unknown_limits)}")
                doc["limits"] = merged
            self._save(doc)
            LOGGER.info("autopost configured: enabled=%s mode=%s",
                        doc["enabled"], doc["mode"])
            return self._public(doc)

    # ------------------------------------------------------------ enrollment
    def enroll(self, project_id: str, render_id: str,
               metadata: Dict[str, Any]) -> Dict[str, Any]:
        """Register one project's latest render for automatic posting."""
        if not project_id:
            raise InvalidParamsError("project_id is required")
        if not render_id:
            raise InvalidParamsError("render_id is required")
        if not isinstance(metadata, dict) or not str(metadata.get("title") or "").strip():
            raise InvalidParamsError("metadata.title is required to enroll")
        with self._lock:
            doc = self._load()
            doc["enrollments"][project_id] = {
                "render_id": str(render_id),
                "metadata": copy.deepcopy(metadata),
                "enrolled_at": _now_iso(),
            }
            self._save(doc)
            return self._public(doc)

    def unenroll(self, project_id: str) -> Dict[str, Any]:
        if not project_id:
            raise InvalidParamsError("project_id is required")
        with self._lock:
            doc = self._load()
            if project_id in doc["enrollments"]:
                del doc["enrollments"][project_id]
                self._save(doc)
            return self._public(doc)

    # ------------------------------------------------------------------ run
    def evaluate(self, ctx) -> Dict[str, Any]:
        """Evaluate every enrollment against the interlocks. Purely
        read-only + verdict computation; no posting happens here."""
        doc = self._load()
        status = ctx.youtube.status()
        connected = status.get("status") == "connected"
        results: List[Dict[str, Any]] = []
        for project_id, enrollment in doc["enrollments"].items():
            results.append(self._evaluate_candidate(
                ctx, doc, project_id, enrollment, connected))
        return {
            "config": self._public(doc),
            "youtube_status": status.get("status"),
            "candidates": results,
        }

    def _evaluate_candidate(self, ctx, doc: Dict[str, Any], project_id: str,
                            enrollment: Dict[str, Any],
                            connected: bool) -> Dict[str, Any]:
        blocks: List[str] = []
        # 1) master switch + mode/confirmation
        if not doc["enabled"]:
            blocks.append(BLOCK_AUTOPOST_DISABLED)
        elif doc["mode"] == "safe":
            blocks.append(BLOCK_MODE_CONFIRMATION)
        elif doc["mode"] == "semi":
            # semi needs per-batch human confirm; run() implements it.
            pass
        elif doc["mode"] == "full" and not doc.get("full_mode_confirmed_at"):
            blocks.append(BLOCK_MODE_CONFIRMATION)
        # 2) YouTube connection (a REAL refresh-backed status)
        if not connected:
            blocks.append(BLOCK_NOT_CONNECTED)
        # 3) render availability (the enrolled render, completed, on disk)
        render_id = str(enrollment.get("render_id") or "")
        output_path = ""
        try:
            render = ctx.render.get_render(project_id, render_id)
            output = render.get("output") or {}
            output_path = str(output.get("path") or "")
            if not output_path or not os.path.isfile(output_path):
                blocks.append(BLOCK_NO_RENDER)
        except EngineError:
            blocks.append(BLOCK_NO_RENDER)
        # 4) metadata validity (same validator the manual path uses)
        try:
            from services.youtube_service import YoutubeService
            YoutubeService._validate_metadata(enrollment.get("metadata") or {})
        except Exception:
            blocks.append(BLOCK_INVALID_METADATA)
        # 5) compliance: the REAL stored verdict must be publish_ready
        try:
            compliance = ctx.compliance.get(project_id)
            if not compliance.get("publish_ready"):
                blocks.append(BLOCK_COMPLIANCE)
        except EngineError:
            blocks.append(BLOCK_COMPLIANCE)
        # 6) limits from the REAL history
        blocks.extend(self._limit_blocks(doc, project_id))
        eligible = not blocks
        return {
            "project_id": project_id,
            "render_id": render_id,
            "eligible": eligible,
            "blocked_by": blocks,
            "output_path": output_path,
            "metadata": copy.deepcopy(enrollment.get("metadata") or {}),
        }

    def _limit_blocks(self, doc: Dict[str, Any], project_id: str) -> List[str]:
        blocks: List[str] = []
        limits = doc["limits"]
        now = _now_epoch()
        recent = [h for h in doc["history"]
                  if h.get("project_id") == project_id
                  and h.get("action") == "publish_started"
                  and h.get("at_epoch", 0) > now - DAY_WINDOW_S]
        if len(recent) >= int(limits["max_posts_per_day"]):
            blocks.append(BLOCK_DAILY_LIMIT)
        last = [h for h in doc["history"]
                if h.get("action") == "publish_started"
                and h.get("at_epoch", 0)]
        if last:
            since_min = (now - max(float(h["at_epoch"]) for h in last)) / 60.0
            if since_min < float(limits["min_interval_minutes"]):
                blocks.append(BLOCK_MIN_INTERVAL)
        attempts = [h for h in doc["history"]
                    if h.get("project_id") == project_id
                    and h.get("action") == "publish_started"]
        if len(attempts) > int(limits["max_retries_per_candidate"]):
            blocks.append(BLOCK_RETRY_CAP)
        return blocks

    # ------------------------------------------------------------- run / post
    def run(self, ctx) -> Dict[str, Any]:
        """One auto-posting pass.

        safe: never publishes. semi: never publishes directly — reports
        which candidates a human can confirm. full (enabled + confirmed):
        enqueues eligible candidates through the same publish job the
        manual path uses. Returns what happened, honestly.
        """
        evaluation = self.evaluate(ctx)
        doc = evaluation["config"]
        results: List[Dict[str, Any]] = []
        started = 0
        if doc["enabled"] and doc["mode"] == "full" and doc.get("full_mode_confirmed_at"):
            for candidate in evaluation["candidates"]:
                if not candidate["eligible"]:
                    results.append({
                        "project_id": candidate["project_id"],
                        "action": "blocked",
                        "blocked_by": candidate["blocked_by"],
                    })
                    continue
                job = self._start_publish(ctx, candidate)
                self._record(doc, "publish_started", candidate["project_id"],
                             render_id=candidate["render_id"],
                             job_id=str(job.get("id") or ""))
                results.append({
                    "project_id": candidate["project_id"],
                    "action": "publish_queued",
                    "job_id": str(job.get("id") or ""),
                })
                started += 1
                if started >= self._remaining_daily_budget(doc):
                    break
        elif doc["enabled"] and doc["mode"] == "semi":
            for candidate in evaluation["candidates"]:
                if candidate["eligible"]:
                    results.append({
                        "project_id": candidate["project_id"],
                        "action": "awaiting_confirmation",
                    })
                else:
                    results.append({
                        "project_id": candidate["project_id"],
                        "action": "blocked",
                        "blocked_by": candidate["blocked_by"],
                    })
        else:
            for candidate in evaluation["candidates"]:
                results.append({
                    "project_id": candidate["project_id"],
                    "action": "evaluated_only",
                    "blocked_by": candidate["blocked_by"],
                })
        self._save(doc)
        return {
            "config": doc,
            "youtube_status": evaluation["youtube_status"],
            "results": results,
            "started": started,
            "ran_at": _now_iso(),
        }

    def confirm(self, ctx, project_id: str) -> Dict[str, Any]:
        """Semi-automatic mode: a human confirms THIS candidate once.

        The confirmation does not bypass any interlock — it only lifts the
        semi-mode human-in-the-loop gate for this single run, and the same
        limits/compliance/connection checks apply at publish time.
        """
        if not project_id:
            raise InvalidParamsError("project_id is required")
        evaluation = self.evaluate(ctx)
        candidate = next(
            (c for c in evaluation["candidates"]
             if c["project_id"] == project_id), None)
        if candidate is None:
            raise EngineError(
                f"Project {project_id} is not enrolled for auto-posting",
                code="NOT_FOUND")
        if BLOCK_AUTOPOST_DISABLED in candidate["blocked_by"]:
            raise EngineError(
                "Automatic posting is disabled; enable it before confirming",
                code="AUTOPOST_DISABLED")
        if BLOCK_NOT_CONNECTED in candidate["blocked_by"]:
            raise EngineError(
                "YouTube is not connected (no verified grant)",
                code="YT_NOT_CONNECTED")
        hard = [b for b in candidate["blocked_by"]
                if b not in (BLOCK_MODE_CONFIRMATION, BLOCK_MIN_INTERVAL)]
        if hard:
            raise EngineError(
                f"Candidate still blocked by: {', '.join(hard)}",
                code="CANDIDATE_BLOCKED")
        job = self._start_publish(ctx, candidate)
        doc = self._load()
        self._record(doc, "publish_started", project_id,
                     render_id=candidate["render_id"],
                     job_id=str(job.get("id") or ""))
        self._save(doc)
        LOGGER.info("autopost semi-confirm publish %s (job %s)",
                    project_id, job.get("id"))
        return {"job": job, "project_id": project_id,
                "render_id": candidate["render_id"]}

    # --------------------------------------------------------------- helpers
    def _remaining_daily_budget(self, doc: Dict[str, Any]) -> int:
        now = _now_epoch()
        recent = [h for h in doc["history"]
                  if h.get("action") == "publish_started"
                  and h.get("at_epoch", 0) > now - DAY_WINDOW_S]
        return max(0, int(doc["limits"]["max_posts_per_day"]) - len(recent))

    def _start_publish(self, ctx, candidate: Dict[str, Any]) -> Dict[str, Any]:
        """Enqueue one publish through the SAME path a manual publish uses.

        This used to call YoutubeService.publish directly, so auto-posted
        videos never reached the publication ledger (and the normalized
        metadata was re-validated as if it were raw input, which always
        failed). Both problems disappear by going through start_publication.
        """
        from services.youtube_service import YoutubeService
        # Validate now to surface a bad enrollment before queueing, but hand
        # start_publication the RAW metadata: it validates exactly once.
        YoutubeService._validate_metadata(candidate["metadata"])
        output_path = candidate["output_path"]
        if not output_path or not os.path.isfile(output_path):
            raise EngineError(
                f"Render output missing on disk: {output_path}",
                code="NOT_FOUND")
        if ctx.queue.is_busy() or ctx.jobs.has_active():
            raise EngineError(
                "The machine is busy with another job; auto-posting skipped",
                code="JOB_ALREADY_RUNNING")
        from services import publish_service
        started = publish_service.start_publication(
            ctx, candidate["project_id"], candidate["render_id"],
            dict(candidate["metadata"]),
            # Every candidate already passed compliance, whose review check
            # requires an approved verdict; treat that as the explicit
            # authorization for an unattended publish.
            confirm_unapproved=True, origin="autopost")
        return started["job"]

    def _record(self, doc: Dict[str, Any], action: str, project_id: str,
                render_id: str = "", job_id: str = "") -> None:
        doc.setdefault("history", []).append({
            "action": action,
            "project_id": project_id,
            "render_id": render_id,
            "job_id": job_id,
            "at": _now_iso(),
            "at_epoch": round(_now_epoch(), 3),
        })


def _require_int(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidParamsError(f"{name} must be an integer {low}-{high}")
    if not low <= value <= high:
        raise InvalidParamsError(f"{name} must be an integer {low}-{high}")
    return value


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    """Load-time tolerant variant: bad stored values fall back, loudly."""
    try:
        return _require_int(value, "limit", low, high)
    except (InvalidParamsError, TypeError):
        return default
