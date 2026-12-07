"""Phase 11 UX layer: ONE-CLICK AI PRODUCTION ("AI Auto Clipper").

This is NOT a second transcription/discovery/render engine. It is a thin
orchestrator that drives the EXISTING services in sequence inside one
persistent batch job, so the queue's proven pause/cancel/isolation rules
apply and the work survives an engine restart:

    transcribe (reuse transcription_service)
    → discover (reuse clips_service: natural boundaries + scoring + dedup)
    → auto-select the top N by score (reuse clips_store overrides)
    → render each selected clip (reuse render_service: 9:16 + captions + QC)
    → compliance.evaluate (reuse compliance_service)

Honesty rules carried over: real progress only (the stage wrapper maps each
service's own sub-progress into the overall range; nothing is extrapolated),
a failed clip render fails ALONE, and the result reports every stage outcome.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from core.errors import EngineError

LOGGER = logging.getLogger("engine.oneclick")

#: Overall progress ranges per stage (percent). Kept in one place so the UI's
#: stage checklist and the numbers agree.
STAGE_RANGES = {
    "transcribe": (0.0, 40.0),
    "discover": (40.0, 55.0),
    "select": (55.0, 56.0),
    "render": (56.0, 95.0),
    "compliance": (95.0, 100.0),
}

MAX_CLIPS_LIMIT = 50
MIN_DURATION_S = 2.0
MAX_DURATION_S = 300.0


class _StageJob:
    """Progress-mapping wrapper passed to an underlying service.

    The wrapped service sees/job: the same interface it always has
    (update / check_cancel / request_pause...), but progress 0-100 is scaled
    into the stage's slice of the pipeline so the parent job's bar moves
    forward monotonically. All reads (attributes, counters) fall through to
    the real job; only update(progress=...) is remapped.
    """

    def __init__(self, base: Any, low: float, high: float, message_prefix: str = ""):
        self._base = base
        self._low = float(low)
        self._high = float(high)
        self._prefix = message_prefix

    def update(self, *, status: str | None = None, progress: float | None = None,
               message: str | None = None) -> None:
        remapped: float | None = None
        if progress is not None:
            try:
                p = float(progress)
            except (TypeError, ValueError):
                p = 0.0
            remapped = self._low + (max(0.0, min(100.0, p)) / 100.0) * (self._high - self._low)
        prefix = self._prefix
        if prefix and message:
            prefix = prefix if prefix.endswith((" ", "\u2026 ")) else prefix + " "
        self._base.update(
            status=status,
            progress=remapped,
            message=f"{prefix}{message}" if (message or prefix) else None,
        )

    def check_cancel(self) -> None:
        self._base.check_cancel()

    def __getattr__(self, name: str) -> Any:
        # Counters (work_s, media_s, estimate_s, params, result...) live on
        # the real job; sub-services that touch them get the real values.
        return getattr(self._base, name)


class OneClickService:
    """Starts and runs the one-click production pipeline."""

    def __init__(self, settings_service, projects_service, media_service,
                 transcription_service, clips_service, render_service,
                 compliance_service, campaign_service):
        self._settings = settings_service
        self._projects = projects_service
        self._media = media_service
        self._transcription = transcription_service
        self._clips = clips_service
        self._render = render_service
        self._compliance = compliance_service
        self._campaigns = campaign_service

    # ------------------------------------------------------------------ start
    def start(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Create a project, import the video and hand the rest to the queue.

        Returns {"project": ..., "pipeline": {...}}. The caller (engine
        handler) enqueues the persistent `autoproduce` job, so cancel/pause
        and restart recovery come from the existing queue for free.
        """
        name = str(params.get("name") or "").strip()
        if not name:
            raise EngineError("A project name is required", code="INVALID_PARAMS")
        source_path = str(params.get("source_path") or "").strip()
        if not source_path:
            raise EngineError("source_path is required", code="INVALID_PARAMS")
        normalized = self._normalize_options(params)

        project = self._projects.create(name)
        # The framing choice belongs to the VIDEO, so it is saved on the
        # project (not just used for this run): reopening the project or
        # rendering a clip later keeps the style the user picked.
        project = self._projects.update(project["id"], {
            "framing": {"style": normalized["framing_style"],
                        "content_preset": normalized["content_preset"]},
        })
        try:
            self._media.import_media(project["id"], source_path, copy=True)
        except FileNotFoundError as exc:
            raise EngineError(
                f"The selected video does not exist: {exc}", code="INVALID_SOURCE") from exc
        except Exception:
            # Import failed: keep the (empty) project visible rather than
            # pretending it does not exist, and let the error surface.
            LOGGER.exception("One-click import failed for %s", project["id"])
            raise

        campaign_id = normalized.get("campaign_id")
        if campaign_id:
            self._campaigns.attach(campaign_id, project["id"])

        return {
            "project": project,
            "pipeline": {
                "project_id": project["id"],
                "queued": True,
                "options": normalized,
            },
        }

    def _normalize_options(self, params: Dict[str, Any]) -> Dict[str, Any]:
        def _bad(message: str) -> EngineError:
            return EngineError(message, code="INVALID_PARAMS")

        max_clips = params.get("max_clips")
        try:
            max_clips = int(max_clips)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise _bad("max_clips must be a number") from None
        if not 1 <= max_clips <= MAX_CLIPS_LIMIT:
            raise _bad(f"max_clips must be 1..{MAX_CLIPS_LIMIT}")

        clip_min = params.get("min_duration_s", 12.0)
        clip_max = params.get("max_duration_s", 60.0)
        try:
            clip_min = float(clip_min)  # type: ignore[arg-type]
            clip_max = float(clip_max)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise _bad("duration bounds must be numbers") from None
        if not MIN_DURATION_S <= clip_min <= clip_max <= MAX_DURATION_S:
            raise _bad(
                f"durations must satisfy {MIN_DURATION_S:.0f}s <= min <= max "
                f"<= {MAX_DURATION_S:.0f}s")

        captions = bool(params.get("captions", True))
        caption_preset = str(params.get("caption_preset") or "clean")
        from services.render_service import CAPTION_PRESETS, REFRAME_MODES
        from services.crop_planner import CONTENT_PRESETS, FRAMING_STYLES
        if caption_preset not in CAPTION_PRESETS:
            raise _bad(f"caption_preset must be one of {sorted(CAPTION_PRESETS)}")
        # framing_style is the user-facing choice. `reframe` stays accepted for
        # older callers: "auto" is Smart Auto, and the legacy literal modes
        # (face / center / manual) keep their explicit meaning.
        framing_style = str(params.get("framing_style") or "").strip()
        reframe = str(params.get("reframe") or "").strip()
        if not framing_style:
            framing_style = "smart" if reframe in ("", "auto", "smart") else reframe
        if framing_style not in FRAMING_STYLES and framing_style not in (
                "face", "center", "manual"):
            raise _bad(f"framing_style must be one of {list(FRAMING_STYLES)}")
        if reframe and reframe not in REFRAME_MODES:
            raise _bad(f"reframe must be one of {sorted(REFRAME_MODES)}")
        content_preset = str(params.get("content_preset") or "general")
        if content_preset not in CONTENT_PRESETS:
            raise _bad(f"content_preset must be one of {list(CONTENT_PRESETS)}")
        scorer = str(params.get("scorer") or "heuristic")
        if scorer not in ("heuristic", "llm"):
            raise _bad("scorer must be heuristic or llm")
        model = str(params.get("stt_model") or "small")
        # "auto" (UI wording) means auto-detect: the transcription service
        # stores an empty string for that and validates 2-3 letter codes only.
        language = str(params.get("language") or "").strip().lower()
        if language in ("", "auto"):
            language = ""
        elif not (2 <= len(language) <= 3 and language.isalpha()):
            raise _bad(f"language must be 'auto' or an ISO code, got {language!r}")

        return {
            "max_clips": max_clips,
            "min_duration_s": clip_min,
            "max_duration_s": clip_max,
            "captions": captions,
            "caption_preset": caption_preset,
            # `reframe` keeps the legacy spelling so existing callers and
            # records read the same value; `framing_style` is the real choice.
            "reframe": reframe or "auto",
            "framing_style": framing_style,
            "content_preset": content_preset,
            "scorer": scorer,
            "stt_model": model,
            "language": language,
            "campaign_id": str(params.get("campaign_id") or ""),
        }

    # ------------------------------------------------------------------- run
    def produce(self, job: Any, project: Dict[str, Any]) -> Dict[str, Any]:
        """The queue runner body for the `autoproduce` job type."""
        project_id = project["id"]
        options = dict(job.params.get("pipeline") or job.params or {})
        result: Dict[str, Any] = {
            "project_id": project_id,
            "project_name": project.get("name", ""),
            "stages": {},
            "rendered": [],
            "failed": [],
        }

        # 1. transcription ----------------------------------------------------
        job.update(progress=0.5, message="Transcribing audio (local Whisper model)…")
        self._transcription.run(
            _StageJob(job, *STAGE_RANGES["transcribe"]),
            project,
            {"model": options.get("stt_model", "small"),
             "language": options.get("language", "auto")},
        )
        result["stages"]["transcribe"] = "completed"

        # 2. clip discovery ---------------------------------------------------
        fresh = self._projects.get(project_id)
        job.update(progress=40.5, message="Finding potential clips (AI scoring)…")
        self._clips.discover(
            _StageJob(job, *STAGE_RANGES["discover"]),
            fresh,
            {"scorer": options.get("scorer", "heuristic"),
             "min_duration_s": options.get("min_duration_s", 12.0),
             "max_duration_s": options.get("max_duration_s", 60.0)},
        )
        result["stages"]["discover"] = "completed"

        # 3. auto-select the best N ------------------------------------------
        job.update(progress=56.0, message="Selecting the best clips…")
        document = self._clips.get_clips(project_id)
        candidates = document.get("candidates") or []
        result["clips_found"] = len(candidates)
        if not candidates:
            job.update(progress=100.0,
                       message="No usable clips found in this video.")
            result["selected_count"] = 0
            return result

        # Only clips that survived dedup AND the editorial quality gate are
        # eligible: an obviously broken window must never be rendered just
        # because its content score was high.
        usable = [
            c for c in candidates
            if c.get("kept", True) is not False
            and (c.get("quality") or {}).get("passed", True) is not False
        ]
        rejected = len(candidates) - len(usable)
        result["rejected_candidates"] = rejected
        result["overlap_filtered"] = int(
            (self._clips.get_clips(project_id).get("stats") or {}).get("filtered_out") or 0)
        if not usable:
            job.update(progress=100.0,
                       message="No coherent clips found - the source did not "
                               "contain a complete thought of usable length.")
            result["selected_count"] = 0
            result["stages"]["select"] = "empty"
            return result
        preferred = sorted(usable, key=lambda c: (-float(c.get("score") or 0.0),
                                                 c.get("start") or 0.0))
        top = preferred[: int(options.get("max_clips", 10))]
        self._clips.update_overrides(
            project_id, [{"id": clip["id"], "selected": True} for clip in top])
        # Pre-existing manual selections the user made for this project stay
        # whatever they chose; only fresh candidates get auto-selected here.
        # Fewer candidates than max_clips means there is nothing to unselect.
        previously = [c for c in candidates if c["id"] not in {t["id"] for t in top}]
        if previously:
            self._clips.update_overrides(
                project_id,
                [{"id": c["id"], "selected": bool(c.get("selected"))} for c in previously],
            )
        fresh = self._projects.get(project_id)  # re-read after overrides
        document = self._clips.get_clips(project_id)
        selected = [c for c in document["candidates"] if c.get("selected")]
        result["selected_count"] = len(selected)
        result["stages"]["select"] = "completed"
        result["editorial"] = {
            "boundaries": "sentence",
            "rejected": rejected,
            "overlap_filtered": result["overlap_filtered"],
            "clips": [
                {
                    "clip_id": clip.get("id"),
                    "start": clip.get("start"),
                    "end": clip.get("end"),
                    "score": clip.get("score"),
                    "quality": (clip.get("quality") or {}).get("passed"),
                    "edit": (clip.get("edit_plan") or {}),
                    "editorial": clip.get("editorial"),
                }
                for clip in selected
            ],
        }

        # 4. render each selected clip (one failed clip fails alone) ----------
        n = max(1, len(selected))
        lo, hi = STAGE_RANGES["render"]
        span = (hi - lo) / n
        clip_options = {
            "captions": options.get("captions", True),
            "caption_preset": options.get("caption_preset", "clean"),
            "reframe": options.get("framing_style") or options.get("reframe", "auto"),
            "content_preset": options.get("content_preset", "general"),
        }
        for index, clip in enumerate(selected):
            stage = _StageJob(
                job, lo + span * index, lo + span * (index + 1),
                message_prefix=f"Rendering clip {index + 1} of {n} (9:16 + captions)… ",
            )
            try:
                record = self._render.render(stage, fresh, clip, clip_options)  # type: ignore[assignment]
                result["rendered"].append({
                    "render_id": record.get("render_id"),
                    "clip_id": clip.get("id"),
                    "output_path": record.get("path"),
                    "status": record.get("status"),
                    "qc_summary": (record.get("qc") or {}).get("summary"),
                    "qc_passed": bool((record.get("qc") or {}).get("passed")),
                    "duration_s": clip.get("duration_s"),
                    "output_duration_s": (record.get("qc") or {}).get("duration_s"),
                    "edit": (record.get("plan") or {}).get("edit"),
                    "reframe_mode": (record.get("plan") or {}).get("reframe_mode"),
                    "framing_style": (record.get("plan") or {}).get("framing_style"),
                    "content_preset": (record.get("plan") or {}).get("content_preset"),
                    "caption_events": ((record.get("plan") or {}).get("captions") or {}).get("events"),
                })
            except Exception as exc:  # isolation, never a whole-batch failure
                LOGGER.exception("Render failed for clip %s", clip.get("id"))
                result["failed"].append({
                    "clip_id": clip.get("id"),
                    "error": str(exc),
                })
        result["stages"]["render"] = (
            "completed" if not result["failed"] else "partial")

        # 5. compliance on the project's newest render ------------------------
        job.update(progress=95.5, message="Running compliance checks…")
        report = self._compliance.evaluate(project_id)
        result["compliance_verdict"] = report.get("verdict")
        result["publish_ready"] = bool(report.get("publish_ready"))
        result["stages"]["compliance"] = "completed"

        job.update(progress=100.0, message="Ready for review.")
        return result
