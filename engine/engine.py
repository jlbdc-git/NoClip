#!/usr/bin/env python3
"""NoClip local processing engine (clipper-rpc v1).

Newline-delimited JSON over stdin/stdout. Flutter spawns this process
automatically; the user never starts it by hand.

stdout: protocol messages ONLY (see rpc.py).
stderr + <data_root>/logs/engine.log: human-readable logs.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from core.errors import EngineError, InvalidParamsError, NotFoundError  # noqa: E402
from rpc import (  # noqa: E402
    PROTOCOL_VERSION,
    Dispatcher,
    ascii_safe_line,
    encode_message,
    parse_line,
)

from services.assets_service import AssetsService  # noqa: E402
from services.campaign_service import CampaignService  # noqa: E402
from services.clips_service import ClipsService  # noqa: E402
from services.compliance_service import ComplianceService  # noqa: E402
from services.diagnostics_service import DiagnosticsService  # noqa: E402
from services.editor_service import EditorService  # noqa: E402
from services.ffmpeg_service import FfmpegService  # noqa: E402
from services.jobs_service import JobsService  # noqa: E402
from services.llm_service import LlamaService, warm_up_llm_imports  # noqa: E402
from services.media_service import MediaService  # noqa: E402
from services.oneclick_service import OneClickService  # noqa: E402
from services.projects_service import ProjectsService  # noqa: E402
from services.research_engine import ResearchEngine  # noqa: E402
from services.research_providers import ProviderRegistry  # noqa: E402
from services.research_secrets import ResearchSecrets  # noqa: E402
from services.research_service import RESEARCH_KINDS, ResearchService  # noqa: E402
from services.review_service import ReviewService  # noqa: E402
from services import publish_service  # noqa: E402
from services.publication_service import PublicationService  # noqa: E402
from services.queue_service import QueueService, QueueStore  # noqa: E402
from services.ranking_service import RankingService  # noqa: E402
from services.render_service import RenderService  # noqa: E402
from services.secrets_service import SecretsService  # noqa: E402
from services.settings_service import SettingsService  # noqa: E402
from services.storage_service import StorageService  # noqa: E402
from services.system_info import SystemInfoService  # noqa: E402
from services.transcription_service import (  # noqa: E402
    TranscriptionService,
    warm_up_stt_imports,
)
from services.vision_service import (  # noqa: E402
    VisionService,
    warm_up_vision_imports,
)
from services.youtube_service import YoutubeService  # noqa: E402

LOGGER = logging.getLogger("engine")

ENGINE_VERSION = "0.1.0"
SOURCE_SCHEMA_VERSION = 1

WRITE_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def send(lock: Any, message: Dict[str, Any]) -> None:
    """Write one protocol message, retrying ASCII-only if the first fails.

    A response that cannot be written leaves the caller waiting forever, so a
    value that breaks the encoding must not swallow the reply. If the stream
    itself is gone the failure is logged instead of raised into the RPC worker.
    """
    try:
        line = encode_message(message)
    except Exception:  # pragma: no cover - encode_message is already safe
        line = ascii_safe_line(message)
    try:
        with lock:
            sys.stdout.write(line)
            sys.stdout.flush()
        return
    except Exception as exc:  # transient write: retry once, ASCII-safe
        LOGGER.error("protocol write failed (%s); retrying ASCII-safe", exc)
    try:
        safe = ascii_safe_line(message)
        with lock:
            sys.stdout.write(safe)
            sys.stdout.flush()
    except Exception as exc:
        # A dead stream must never raise into the RPC worker: the request would
        # hang with no trace instead of failing visibly.
        LOGGER.error("protocol write failed twice (%s); dropping message", exc)


def emit(message: Dict[str, Any]) -> None:
    """Write one protocol message to stdout (never interleaved)."""
    send(WRITE_LOCK, message)


def emit_event(name: str, data: Dict[str, Any]) -> None:
    emit({"v": PROTOCOL_VERSION, "event": name, "data": data})


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

class EngineContext:
    """Owns every service the handlers use (one instance per engine run)."""

    def __init__(self, data_root: Optional[str] = None):
        self.started_at = time.time()
        self.started_iso = _now_iso()
        self.settings = SettingsService(data_root)
        self.storage = StorageService(self.settings)
        self.storage.ensure_structure()
        self.data_root = self.settings.data_root
        self.projects_dir = os.path.join(self.data_root, "projects")

        self.system = SystemInfoService(self.settings)
        self.ffmpeg = FfmpegService(self.settings)
        self.projects = ProjectsService(self.storage)
        try:
            self.import_recovery = self.projects.recover_imports()
        except Exception:  # a damaged staging folder must not block startup
            LOGGER.exception("Project import recovery failed")
            self.import_recovery = {"recovered": []}
        self.media = MediaService(self.settings, self.storage, self.projects, self.ffmpeg)
        self.transcription = TranscriptionService(
            self.settings, self.storage, self.projects, self.media, self.system)
        self.llm = LlamaService(self.settings, self.storage)
        self.vision = VisionService(self.settings, self.storage)
        self.clips = ClipsService(self.settings, self.projects, self.transcription, self.llm)
        self.render = RenderService(
            self.settings, self.storage, self.projects, self.ffmpeg,
            self.transcription, self.vision)
        # Milestone A2: one decision store, one asset inventory, one research
        # model. The editor projects the canonical review into its EDL block.
        self.reviews = ReviewService(self.storage, self.projects)
        self.assets = AssetsService(self.storage, self.projects, self.render)
        self.research = ResearchService(self.storage, self.projects)
        try:
            self.research_migration = self.research.migrate_all()
        except Exception:  # a bad legacy file must not stop the engine
            LOGGER.exception("Research migration failed")
            self.research_migration = {"error": "migration failed"}
        try:
            self.review_migration = self.reviews.migrate_all()
        except Exception:  # a bad legacy file must not stop the engine
            LOGGER.exception("Review migration failed")
            self.review_migration = {"error": "migration failed"}
        try:
            self.asset_migration = self.assets.migrate_all()
        except Exception:
            LOGGER.exception("Asset migration failed")
            self.asset_migration = {"error": "migration failed"}
        self.editor = EditorService(
            self.settings, self.storage, self.projects, self.clips,
            self.render, self.ffmpeg, review_service=self.reviews)
        # Milestone D: Ranking Studio is a planning layer over the existing
        # research store, editor/render pipeline, review store and assets.
        self.rankings = RankingService(
            self.storage, self.projects, self.research,
            assets_service=self.assets, reviews_service=self.reviews,
            editor_service=self.editor, render_service=self.render,
            ffmpeg_service=self.ffmpeg)
        self.campaigns = CampaignService(self.storage, self.projects)
        self.compliance = ComplianceService(
            self.settings, self.projects, self.campaigns, self.render,
            self.ffmpeg, self.editor)
        self.secrets = SecretsService(self.settings)
        self.youtube = YoutubeService(self.settings, self.secrets)
        self.publications = PublicationService(self.settings)
        # A previous run may have died mid-upload: re-queue what never reached
        # YouTube and report what still needs a processing poll. Without this
        # the UI would keep showing "Uploading 43%" for a dead process.
        try:
            self.publication_recovery = self.publications.recover_interrupted()
        except Exception:  # never block startup on a bad ledger
            LOGGER.exception("Publication recovery failed")
            self.publication_recovery = {"recovered": [], "needs_poll": []}
        from services.autopost_service import AutopostService
        self.autopost = AutopostService(self.settings)

        self.jobs = JobsService()
        # Milestone C: provider tooling is created here, after the job runner,
        # so network-only research jobs never occupy the heavy-job slot.
        self.research_secrets = ResearchSecrets(self.settings)
        self.research_providers = ProviderRegistry(self.research_secrets)
        self.research_engine = ResearchEngine(
            self.settings, self.research, self.research_providers,
            self.jobs, self.assets)
        self.oneclick = OneClickService(
            self.settings, self.projects, self.media, self.transcription,
            self.clips, self.render, self.compliance, self.campaigns)

        # Milestone E: creator analytics reads the existing publication ledger
        # and OAuth vault; it never replaces those authorities.
        from services.creator_analytics_service import CreatorAnalyticsService
        self.analytics = CreatorAnalyticsService(
            self.settings, self.youtube, self.jobs, self.publications,
            self.projects, self.research, self.assets)

        self.queue_store = QueueStore(self.data_root)
        self.queue = QueueService(
            self.queue_store,
            self._runner_factory,
            busy_check=lambda: self.jobs.has_active() or self.queue.is_busy(),
            project_validator=self._require_project,
        )
        self.queue.set_event_sink(lambda name, data: emit_event(name, data))
        self.jobs.set_event_sink(lambda name, data: emit_event(name, data))

        # Milestone F: workflow orchestration reads/writes the existing stores
        # through their services. The queue and job lanes remain the only
        # executors of heavy/network work.
        from services.workflow_service import WorkflowService

        def _workflow_publish_start(project_id, render_id, metadata,
                                    workflow_id, thumbnail_asset_id):
            return publish_service.start_publication(
                self, project_id, render_id, metadata,
                thumbnail_asset_id=thumbnail_asset_id or None,
                origin="workflow", workflow_id=workflow_id)

        self.workflows = WorkflowService(
            self.settings, self.projects, self.research,
            self.research_engine, self.rankings, self.reviews,
            self.publications, self.youtube, self.analytics, self.jobs,
            self.queue,
            publish_start=_workflow_publish_start,
            publish_validate=lambda project_id, render_id, metadata, thumb:
                publish_service.validate_publication(
                    self, project_id, render_id, metadata, thumb or None),
            publish_poll=lambda project_id, publication_id:
                publish_service.poll_publication(
                    self, project_id, publication_id),
            assets=self.assets,
        )
        self.workflows.set_event_sink(lambda name, data: emit_event(name, data))

        # Milestone G: goals, opportunity planning, policy limits and activity
        # live above the workflow engine. Execution and every durable record
        # below remain owned by the services created above.
        from services.autonomous_service import AutonomousService

        self.autonomy = AutonomousService(
            self.settings, self.projects, self.workflows, self.research,
            self.research_engine, self.rankings, self.reviews,
            self.publications, self.analytics, self.assets, self.jobs)
        LOGGER.info("Engine context ready (data_root=%s)", self.data_root)

    def start_workers(self) -> None:
        """Start the single queue worker (main() does this, tests need not)."""
        self.queue.start()
        self.analytics.start_scheduler()
        self.workflows.start_scheduler()

    # ------------------------------------------------------------------ misc
    def close(self) -> None:
        try:
            self.autonomy.close()
        except Exception:  # pragma: no cover - shutdown must not raise
            LOGGER.exception("autonomy shutdown failed")
        try:
            self.workflows.stop_scheduler()
        except Exception:  # pragma: no cover
            pass
        try:
            self.analytics.stop_scheduler()
        except Exception:  # pragma: no cover
            pass
        try:
            self.queue.shutdown()
        except Exception:  # pragma: no cover - shutdown must not raise
            LOGGER.exception("queue shutdown failed")
        try:
            self.jobs._executor.shutdown(wait=False)  # noqa: SLF001
        except Exception:  # pragma: no cover
            pass
        try:
            self.jobs._io_executor.shutdown(wait=False)  # noqa: SLF001
        except Exception:  # pragma: no cover
            pass

    def uptime_s(self) -> float:
        return round(time.time() - self.started_at, 1)

    def _require_project(self, project_id: str) -> Dict[str, Any]:
        if not project_id:
            raise InvalidParamsError("project_id is required")
        return self.projects.get(project_id)

    def source_duration(self, project: Dict[str, Any]) -> float:
        media = project.get("source_media") or {}
        try:
            return float(media.get("duration_s") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    # ------------------------------------------------------- queue runners
    def _runner_factory(self, job_type: str, project_id: str,
                        params: Dict[str, Any]):
        """Resolve a queued job type into a real runner + media estimate."""
        project = self._require_project(project_id)
        media_s = self.source_duration(project)
        params = params or {}

        if job_type == "transcribe":
            options = dict(params.get("options") or params)
            return (lambda job: self.transcription.run(job, project, options)), media_s

        if job_type == "discover":
            options = dict(params.get("options") or params)
            return (lambda job: self.clips.discover(job, project, options)), media_s

        if job_type == "render":
            clip = self._resolve_clip(project_id, str(params.get("clip_id") or ""))
            options = dict(params.get("options") or {})
            return (lambda job: self.render.render(job, project, clip, options)), media_s

        if job_type == "edit_render":
            return (lambda job: self.editor.render_edl(job, project)), media_s

        if job_type == "autoproduce":
            pipeline = dict(params.get("pipeline") or params)
            return (lambda job: self.oneclick.produce(job, project)), media_s

        if job_type == "ranking_render":
            ranking_id = str(params.get("ranking_id") or "")
            options = dict(params.get("options") or {})
            if not ranking_id:
                raise InvalidParamsError("ranking_id is required")
            self.rankings.get(project_id, ranking_id)
            return (lambda job: self.rankings.render(
                job, project, ranking_id, options)), media_s

        raise InvalidParamsError(f"Unknown queue job type: {job_type}")

    def _resolve_clip(self, project_id: str, clip_id: str) -> Dict[str, Any]:
        if not clip_id:
            raise InvalidParamsError("clip_id is required")
        try:
            document = self.clips.get_clips(project_id)
        except EngineError as exc:
            if exc.code == "NOT_FOUND":
                raise NotFoundError(
                    "No clip discovery result for this project yet") from exc
            raise
        for candidate in document.get("candidates") or []:
            if candidate.get("id") == clip_id:
                return candidate
        raise NotFoundError(f"Unknown clip: {clip_id}")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _require(params: Dict[str, Any], key: str) -> Any:
    value = (params or {}).get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise InvalidParamsError(f"{key} is required")
    return value


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def h_ping(_params, ctx) -> Dict[str, Any]:
    return {"pong": time.time(), "engine_version": ENGINE_VERSION,
            "uptime_s": ctx.uptime_s()}


def h_engine_info(_params, ctx) -> Dict[str, Any]:
    return {
        "engine_version": ENGINE_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "python_version": sys.version.split()[0],
        "python_executable": sys.executable,
        "pid": os.getpid(),
        "started_at": ctx.started_iso,
        "uptime_s": ctx.uptime_s(),
        "data_root": ctx.data_root,
        "bootstrap_root": ctx.settings.bootstrap_root,
        "psutil_available": bool(ctx.system.snapshot().get("psutil_available")),
        "methods": ctx_dispatcher.method_names() if ctx_dispatcher else [],
    }


def h_system_info(_params, ctx) -> Dict[str, Any]:
    return ctx.system.snapshot()


def h_settings_get(_params, ctx) -> Dict[str, Any]:
    return {
        "settings": ctx.settings.all(),
        "bootstrap_root": ctx.settings.bootstrap_root,
        "settings_path": ctx.settings.settings_path,
    }


def h_settings_update(params, ctx) -> Dict[str, Any]:
    ctx.settings.update(params.get("updates") or {})
    # A new data_root must exist immediately: every later call resolves paths
    # through the same settings object.
    ctx.storage.ensure_structure()
    return h_settings_get({}, ctx)


def h_storage_ensure(_params, ctx) -> Dict[str, Any]:
    return ctx.storage.ensure_structure()


def h_storage_stats(_params, ctx) -> Dict[str, Any]:
    return ctx.storage.stats()


def h_storage_open(params, ctx) -> Dict[str, Any]:
    path = params.get("path")
    if path:
        return ctx.storage.open_path_folder(str(path))
    return ctx.storage.open_in_explorer(str(params.get("dir") or ""))


def h_projects_list(_params, ctx) -> Dict[str, Any]:
    return {"projects": ctx.projects.list_projects()}


def h_projects_create(params, ctx) -> Dict[str, Any]:
    name = str(_require(params, "name")).strip()
    return {"project": ctx.projects.create(name, str(params.get("notes") or ""))}


def h_projects_get(params, ctx) -> Dict[str, Any]:
    return {"project": ctx.projects.get(str(_require(params, "id")))}


def h_projects_update(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "id"))
    updates = params.get("updates") or {}
    if not isinstance(updates, dict):
        raise InvalidParamsError("updates must be an object")
    return {"project": ctx.projects.update(project_id, updates)}


def h_projects_delete(params, ctx) -> Dict[str, Any]:
    return ctx.projects.delete(str(_require(params, "id")))


def h_projects_archive(params, ctx) -> Dict[str, Any]:
    """Archive hides a project from the active list; nothing is deleted."""
    return {"project": ctx.projects.archive(str(_require(params, "id")))}


def h_projects_restore(params, ctx) -> Dict[str, Any]:
    return {"project": ctx.projects.restore(str(_require(params, "id")))}


def h_projects_locate(params, ctx) -> Dict[str, Any]:
    """Where the project lives on disk, and how much space it uses."""
    return ctx.projects.locate(str(_require(params, "id")))


def h_projects_export(params, ctx) -> Dict[str, Any]:
    """Write a restorable project zip into a folder chosen by the user."""
    return ctx.projects.export(
        str(_require(params, "id")),
        str(_require(params, "destination")),
    )


def h_projects_import(params, ctx) -> Dict[str, Any]:
    """Restore a project archive selected by the user; never overwrite one."""
    return ctx.projects.import_archive(str(_require(params, "path")))


def h_projects_reveal(params, ctx) -> Dict[str, Any]:
    """Open the project folder in the OS file manager.

    Refuses to open anything outside the projects root: a corrupted id must
    never become a way to launch a shell/browser at an arbitrary path.
    """
    found = ctx.projects.locate(str(_require(params, "id")))
    if not found["exists"]:
        raise NotFoundError(f"Project folder is missing: {found['path']}")
    if not found["inside_projects_root"]:
        raise EngineError("Refusing to open a path outside the projects root",
                          code="PROJECT_PATH_UNSAFE")
    if sys.platform.startswith("win"):
        os.startfile(found["path"])  # noqa: S606 - fixed folder, validated
    else:
        raise EngineError("Revealing a folder is only supported on Windows",
                          code="UNSUPPORTED_PLATFORM")
    return {"revealed": True, "path": found["path"]}


def h_ffmpeg_check(_params, ctx) -> Dict[str, Any]:
    return ctx.ffmpeg.check()


def h_diag_run(params, ctx) -> Dict[str, Any]:
    names = params.get("names")
    return DiagnosticsService(ctx).run(names)


def h_media_probe(params, ctx) -> Dict[str, Any]:
    return ctx.ffmpeg.probe(str(_require(params, "path")))


def h_media_import(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    source = str(_require(params, "source_path"))
    return ctx.media.import_media(project_id, source,
                                  copy=params.get("copy", True) is not False)


def h_media_library(_params, ctx) -> Dict[str, Any]:
    return ctx.media.library()


def h_media_thumbnail(params, ctx) -> Dict[str, Any]:
    path = str(_require(params, "path"))
    try:
        at_s = float(params.get("at_s") or 0.0)
        width = int(params.get("width") or 540)
    except (TypeError, ValueError):
        raise InvalidParamsError("at_s and width must be numbers") from None
    if width <= 0:
        raise InvalidParamsError("width must be positive")
    return {"thumbnail": ctx.media.thumbnail(path, at_s, width)}


def h_media_extract_audio(params, ctx) -> Dict[str, Any]:
    return ctx.media.extract_audio(str(_require(params, "project_id")))


def h_media_remove(params, ctx) -> Dict[str, Any]:
    return ctx.media.remove_media(str(_require(params, "project_id")))


def h_transcript_get(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    return {"transcript": ctx.transcription.get_transcript(project_id)}


def h_stt_info(_params, ctx) -> Dict[str, Any]:
    return ctx.transcription.info()


def h_llm_info(_params, ctx) -> Dict[str, Any]:
    return ctx.llm.info()


def h_vision_info(_params, ctx) -> Dict[str, Any]:
    return ctx.vision.info()


def h_jobs_start(params, ctx) -> Dict[str, Any]:
    job_type = str(_require(params, "type"))
    project_id = str(params.get("project_id") or "")
    options = params.get("options") or {}

    if job_type == "transcribe":
        project = ctx._require_project(project_id)
        runner = lambda job: ctx.transcription.run(job, project, options)  # noqa: E731
    elif job_type == "discover":
        project = ctx._require_project(project_id)
        runner = lambda job: ctx.clips.discover(job, project, options)  # noqa: E731
    elif job_type == "render":
        project = ctx._require_project(project_id)
        clip = ctx._resolve_clip(project_id, str(options.get("clip_id") or ""))
        runner = lambda job: ctx.render.render(job, project, clip, options)  # noqa: E731
    else:
        raise InvalidParamsError(f"Unknown job type: {job_type}")

    return {"job": ctx.jobs.start(job_type, project_id, runner)}


def h_jobs_get(params, ctx) -> Dict[str, Any]:
    job_id = str(_require(params, "id"))
    try:
        return {"job": ctx.jobs.get(job_id)}
    except EngineError:
        # Queue jobs live in the queue, not in the interactive job registry.
        return {"job": ctx.queue.get(job_id)}


def h_jobs_list(_params, ctx) -> Dict[str, Any]:
    return ctx.jobs.list()


def h_jobs_cancel(params, ctx) -> Dict[str, Any]:
    job_id = str(_require(params, "id"))
    try:
        return {"job": ctx.jobs.cancel(job_id)}
    except EngineError as exc:
        if exc.code != "NOT_FOUND":
            raise
    # The one-click pipeline lives in the queue, so Cancel must reach it.
    try:
        job = ctx.queue.cancel(job_id)
    except EngineError:
        raise NotFoundError(f"Unknown job: {job_id}") from None
    return {"job": job, "origin": "queue"}


def h_clips_get(params, ctx) -> Dict[str, Any]:
    return {"clips": ctx.clips.get_clips(str(_require(params, "project_id")))}


def h_clips_update(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    updates = params.get("updates") or []
    if not isinstance(updates, list):
        raise InvalidParamsError("updates must be a list")
    return {"clips": ctx.clips.update_overrides(project_id, updates)}


def h_renders_list(params, ctx) -> Dict[str, Any]:
    return {"renders": ctx.render.list_renders(str(_require(params, "project_id")))}


def h_render_get(params, ctx) -> Dict[str, Any]:
    return {"render": ctx.render.get_render(
        str(_require(params, "project_id")), str(_require(params, "render_id")))}


def h_render_start(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    clip_id = str(_require(params, "clip_id"))
    project = ctx._require_project(project_id)
    clip = ctx._resolve_clip(project_id, clip_id)
    options = dict(params.get("options") or {})
    # A per-clip override beats the project default, which in turn beats
    # Smart Auto. Only fill in what the caller did not send.
    override = str(clip.get("framing_style") or "")
    if override and not options.get("reframe"):
        options["reframe"] = override
    return {"job": ctx.jobs.start(
        "render", project_id,
        lambda job: ctx.render.render(job, project, clip, options))}


def h_edit_get(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    return {"edl": ctx.editor.public_view(ctx.editor.get_edl(project_id))}


def h_edit_apply(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    operations = params.get("operations") or []
    if not isinstance(operations, list):
        raise InvalidParamsError("operations must be a list")
    return {"edl": ctx.editor.apply(project_id, operations)}


def h_edit_undo(params, ctx) -> Dict[str, Any]:
    return {"edl": ctx.editor.undo(str(_require(params, "project_id")))}


def h_edit_redo(params, ctx) -> Dict[str, Any]:
    return {"edl": ctx.editor.redo(str(_require(params, "project_id")))}


def h_edit_render_start(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    project = ctx._require_project(project_id)
    return {"job": ctx.jobs.start(
        "edit_render", project_id,
        lambda job: ctx.editor.render_edl(job, project))}


def h_review_get(params, ctx) -> Dict[str, Any]:
    return {"review": ctx.editor.get_review(str(_require(params, "project_id")))}


def h_review_decide(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    decision = str(_require(params, "decision"))
    reviewer = str(_require(params, "reviewer"))
    expected = params.get("expected_revision")
    if expected is not None and not isinstance(expected, int):
        raise InvalidParamsError("expected_revision must be an integer")
    return {"edl": ctx.editor.decide(
        project_id, decision, reviewer, str(params.get("note") or ""),
        expected_revision=expected)}


# ------------------------------------------------------------------ reviewhub

def h_reviewhub_list(params, ctx) -> Dict[str, Any]:
    project_filter = str(params.get("project_id") or "") or None
    items: List[Dict[str, Any]] = []
    for project in ctx.projects.list_projects():
        project_id = project.get("id") or ""
        if not project_id:
            continue
        if project_filter and project_id != project_filter:
            continue
        try:
            renders = ctx.render.list_renders(project_id)
        except Exception:  # a broken project must not break the hub
            LOGGER.exception("renders.list failed for %s", project_id)
            continue
        try:
            review = ctx.editor.get_review(project_id)
        except Exception:
            review = {"status": "not_reviewed"}
        try:
            compliance = ctx.compliance.get(project_id)
        except Exception:
            compliance = {"verdict": "not_evaluated", "publish_ready": False}
        project_decision = ctx.reviews.project_record(project_id)
        project_status = str((project_decision or {}).get("status") or "pending")
        for render in renders:
            render_id = render.get("id") or ""
            origin = render.get("origin") or "clip"
            decision = ctx.reviews.get(project_id, "clip", render_id)
            canonical = str((decision or {}).get("status") or "")
            hub_status = "ready_review"
            if render.get("status") != "completed":
                hub_status = "failed"
            elif canonical in ("approved", "rejected", "needs_revision"):
                hub_status = canonical
            elif canonical == "pending":
                hub_status = "ready_review"
            elif origin == "editor" and project_status in (
                    "approved", "rejected", "needs_revision"):
                # A joined edit render IS the project cut, so the project
                # verdict describes it exactly. A standalone clip render is a
                # different item and must not inherit that verdict.
                hub_status = project_status
            clip = render.get("clip") or {}
            effective_status = canonical or (
                project_status if origin == "editor" else "") or "pending"
            items.append({
                "id": render_id,
                "project_id": project_id,
                "project_name": project.get("name") or "",
                "origin": render.get("origin") or "clip",
                "clip_id": render.get("clip_id"),
                "output": render.get("output") or {},
                "created_at": render.get("created_at") or "",
                "elapsed_s": render.get("elapsed_s"),
                "qc": render.get("qc") or {},
                "plan": render.get("plan") or {},
                # The project's saved framing choice, so review can show which
                # mode produced this clip even for older renders.
                "framing": project.get("framing") or {
                    "style": "smart", "content_preset": "general"},
                "clip": clip,
                "clip_info": {
                    "score": clip.get("score"),
                    "components": clip.get("components") or {},
                    "reason": clip.get("reason") or "",
                    "text_preview": clip.get("text_preview") or "",
                },
                "review_verdict": review.get("status"),
                "review_status": effective_status,
                "project_review_status": project_status,
                "review_revision": int((decision or {}).get("revision") or 0),
                "decided_by": (decision or {}).get("decided_by"),
                "decided_at": (decision or {}).get("decided_at"),
                "review_note": (decision or {}).get("note") or "",
                "compliance": {
                    "verdict": compliance.get("verdict"),
                    "publish_ready": compliance.get("publish_ready") is True,
                },
                "hub_status": hub_status,
                "published": ctx.publications.summary_for_render(
                    project_id, render_id),
            })
    items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return {"items": items}


def h_reviewhub_decide(params, ctx) -> Dict[str, Any]:
    render_id = str(_require(params, "render_id"))
    decision = str(_require(params, "decision"))
    project_id = str(params.get("project_id") or "") or \
        ctx.reviews.project_for_render(render_id) or ""
    if not project_id:
        raise NotFoundError(
            f"No project owns render {render_id}; it may have been deleted")
    reviewer = str(params.get("reviewer") or "user")
    expected = params.get("expected_revision")
    if expected is not None and not isinstance(expected, int):
        raise InvalidParamsError("expected_revision must be an integer")
    # A joined edit render IS the project's cut: deciding it must write the
    # project record, or the same decision would exist twice and could drift.
    try:
        render = ctx.render.get_render(project_id, render_id)
    except Exception:
        render = {}
    is_edit_cut = (render.get("origin") or "clip") == "editor"
    if is_edit_cut:
        record = ctx.reviews.decide(
            project_id, "project", project_id, decision, reviewer,
            str(params.get("note") or ""), expected_revision=expected,
            source="reviewhub")
        try:
            edl = ctx.editor.get_edl(project_id)
            ctx.editor._set_review_block(  # noqa: SLF001 - same-engine projection
                edl, record)
            ctx.editor._save(edl)  # noqa: SLF001
        except Exception:
            LOGGER.debug("No EDL projection for render %s", render_id)
    else:
        record = ctx.reviews.decide(
            project_id, "clip", render_id, decision, reviewer,
            str(params.get("note") or ""), expected_revision=expected)
    return {"render_id": render_id, "project_id": project_id,
            "target": "project" if is_edit_cut else "clip",
            "status": record.get("status"), "revision": record.get("revision")}


def h_storage_remove_render(params, ctx) -> Dict[str, Any]:
    """Delete one render's files (used by Reject/Regenerate in Review)."""
    render_id = str(_require(params, "render_id"))
    project_id = str(_require(params, "project_id"))
    record = ctx.render.get_render(project_id, render_id)
    removed: List[str] = []
    output = (record.get("output") or {}).get("path")
    for candidate in (output, ctx.render._meta_path(project_id, render_id)):  # noqa: SLF001
        if candidate and os.path.isfile(candidate):
            try:
                os.unlink(candidate)
                removed.append(candidate)
            except OSError:
                LOGGER.warning("could not remove %s", candidate)
    return {"removed": removed}


# ------------------------------------------------------------------- reviews

def h_review_list(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    return ctx.reviews.list_for_project(project_id)


def h_review_migrate(_params, ctx) -> Dict[str, Any]:
    """Re-run the (idempotent) review migration on demand."""
    return {"migration": ctx.reviews.migrate_all()}


# -------------------------------------------------------------------- assets

def h_assets_list(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    reconcile = params.get("reconcile")
    asset_type = params.get("type")
    return ctx.assets.list(
        project_id, reconcile=reconcile is not False,
        asset_type=str(asset_type) if asset_type else None)


def h_assets_reconcile(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    return {"reconcile": ctx.assets.reconcile(project_id),
            "summary": ctx.assets.summary(project_id)}


def h_assets_delete(params, ctx) -> Dict[str, Any]:
    return {"deleted": ctx.assets.delete(
        str(_require(params, "project_id")),
        str(_require(params, "asset_id")))}


def h_assets_prune(params, ctx) -> Dict[str, Any]:
    return {"pruned": ctx.assets.prune_missing(
        str(_require(params, "project_id")))}


# ------------------------------------------------------------------ research

def h_rankings_list(params, ctx) -> Dict[str, Any]:
    return ctx.rankings.list(str(_require(params, "project_id")))


def h_ranking_get(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.get(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")))}


def h_ranking_create(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    return {"ranking": ctx.rankings.create(project_id, params)}


def h_ranking_update(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.update(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")), params)}


def h_ranking_delete(params, ctx) -> Dict[str, Any]:
    return {"deleted": ctx.rankings.delete(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")))}


def h_ranking_candidate_add(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.add_candidate(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")), params)}


def h_ranking_candidate_update(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.update_candidate(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")),
        str(_require(params, "candidate_id")), params)}


def h_ranking_candidate_delete(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.delete_candidate(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")),
        str(_require(params, "candidate_id")))}


def h_ranking_discover(params, ctx) -> Dict[str, Any]:
    limit = params.get("limit", 20)
    if not isinstance(limit, int):
        raise InvalidParamsError("limit must be an integer")
    return ctx.rankings.discover(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")),
        str(params.get("search_id") or "") or None, limit)


def h_ranking_order(params, ctx) -> Dict[str, Any]:
    order = params.get("order")
    if not isinstance(order, list):
        raise InvalidParamsError("order must be a list")
    return {"ranking": ctx.rankings.set_order(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")), order)}


def h_ranking_suggest(params, ctx) -> Dict[str, Any]:
    return ctx.rankings.suggest_order(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")),
        apply=bool(params.get("apply")))


def h_ranking_script(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.generate_script(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")))}


def h_ranking_script_update(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.update_script_section(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")),
        str(_require(params, "section_id")), params)}


def h_ranking_plan(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.generate_plan(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")))}


def h_ranking_plan_update(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.update_plan_segment(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")),
        str(_require(params, "segment_id")), params)}


def h_ranking_review(params, ctx) -> Dict[str, Any]:
    return {"ranking": ctx.rankings.review(
        str(_require(params, "project_id")),
        str(_require(params, "ranking_id")),
        str(_require(params, "decision")),
        str(_require(params, "reviewer")),
        str(params.get("note") or ""),
        expected_revision=params.get("expected_revision"))}


def h_ranking_render_start(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    ranking_id = str(_require(params, "ranking_id"))
    project = ctx._require_project(project_id)
    # Validate before starting a job so the UI gets a real reason, not a
    # failed job it has to poll for.
    ctx.rankings.get(project_id, ranking_id)
    return {"job": ctx.jobs.start(
        "ranking_render", project_id,
        lambda job: ctx.rankings.render(job, project, ranking_id))}


def h_ranking_validate(params, ctx) -> Dict[str, Any]:
    ranking = ctx.rankings.get(str(_require(params, "project_id")),
                               str(_require(params, "ranking_id")))
    return {"validation": ranking["validation"],
            "ranking_id": ranking["id"],
            "stage": ranking.get("stage")}


def h_research_get(params, ctx) -> Dict[str, Any]:
    return {"research": ctx.research.get(str(_require(params, "project_id")))}


def h_research_add(params, ctx) -> Dict[str, Any]:
    kind = str(_require(params, "kind"))
    if kind not in RESEARCH_KINDS:
        raise InvalidParamsError(f"kind must be one of {list(RESEARCH_KINDS)}")
    item = params.get("item")
    if not isinstance(item, dict):
        item = {key: value for key, value in params.items()
                if key not in ("project_id", "kind")}
    return {"item": ctx.research.add(
        str(_require(params, "project_id")), kind, item)}


def h_research_update(params, ctx) -> Dict[str, Any]:
    kind = str(_require(params, "kind"))
    if kind not in RESEARCH_KINDS:
        raise InvalidParamsError(f"kind must be one of {list(RESEARCH_KINDS)}")
    item = params.get("item")
    if not isinstance(item, dict):
        item = {key: value for key, value in params.items()
                if key not in ("project_id", "kind", "id")}
    return {"item": ctx.research.update(
        str(_require(params, "project_id")), kind,
        str(_require(params, "id")), item)}


def h_research_delete(params, ctx) -> Dict[str, Any]:
    return {"deleted": ctx.research.delete(
        str(_require(params, "project_id")),
        str(_require(params, "kind")),
        str(_require(params, "id")))}


def h_research_source_add(params, ctx) -> Dict[str, Any]:
    project_id = str(_require(params, "project_id"))
    item = params.get("item")
    if not isinstance(item, dict):
        item = {key: value for key, value in params.items()
                if key not in ("project_id", "dedupe")}
    record = ctx.research.add_source(
        project_id, item, dedupe=bool(params.get("dedupe", True)))
    return {"item": record,
            "deduplicated": bool(record.get("deduplicated"))}


def h_research_providers(_params, ctx) -> Dict[str, Any]:
    return {"research": ctx.research_engine.provider_status(),
            "keys": ctx.research_secrets.status()}


def h_research_provider_key_set(params, ctx) -> Dict[str, Any]:
    provider = str(_require(params, "provider"))
    key = str(_require(params, "key"))
    ctx.research_secrets.save(provider, key)
    return {"research": ctx.research_engine.provider_status(),
            "keys": ctx.research_secrets.status()}


def h_research_provider_key_clear(params, ctx) -> Dict[str, Any]:
    provider = str(_require(params, "provider"))
    ctx.research_secrets.clear(provider)
    return {"research": ctx.research_engine.provider_status(),
            "keys": ctx.research_secrets.status()}


def h_research_search(params, ctx) -> Dict[str, Any]:
    return ctx.research_engine.start_search(params)


def h_research_fetch(params, ctx) -> Dict[str, Any]:
    return ctx.research_engine.start_fetch(params)


def h_research_claims(params, ctx) -> Dict[str, Any]:
    return ctx.research_engine.extract_claims(params)


def h_research_report(params, ctx) -> Dict[str, Any]:
    return ctx.research_engine.generate_report(params)


def h_research_ideas(params, ctx) -> Dict[str, Any]:
    return ctx.research_engine.suggest_ideas(params)


def h_projects_overview(_params, ctx) -> Dict[str, Any]:
    """Per-project counts for the dashboard, from the canonical stores only."""
    overview: List[Dict[str, Any]] = []
    queue_jobs = ctx.queue.list().get("jobs") or []
    for project in ctx.projects.list_projects():
        project_id = project.get("id") or ""
        if not project_id:
            continue
        if project.get("status") == "corrupt":
            overview.append({"project_id": project_id,
                             "name": project.get("name") or project_id,
                             "status": "corrupt", "corrupt": True})
            continue
        jobs = [job for job in queue_jobs if job.get("project_id") == project_id]
        review_counts = ctx.reviews.summary(project_id)
        asset_counts = ctx.assets.summary(project_id)
        try:
            publications = ctx.publications.list_for_project(project_id).get("items") or []
        except Exception:
            publications = []
        published = [p for p in publications
                     if str(p.get("state") or "").upper() in ("PUBLISHED", "PUBLIC")]
        overview.append({
            "project_id": project_id,
            "name": project.get("name") or "",
            "status": project.get("status") or "unknown",
            "framing": project.get("framing") or {},
            "updated_at": project.get("updated_at"),
            "jobs": {
                "active": sum(1 for job in jobs
                              if job.get("status") in ("queued", "running", "paused")),
                "failed": sum(1 for job in jobs if job.get("status") == "failed"),
                "completed": sum(1 for job in jobs if job.get("status") == "completed"),
            },
            "review": review_counts,
            "assets": asset_counts,
            "publications": len(publications),
            "published": len(published),
            "scheduled": sum(1 for p in publications
                             if str(p.get("state") or "").upper() == "SCHEDULED"),
        })
    return {"projects": overview}


# ------------------------------------------------------------------- oneclick

def h_oneclick_start(params, ctx) -> Dict[str, Any]:
    started = ctx.oneclick.start(params)
    project = started["project"]
    pipeline = started.get("pipeline") or {}
    queued = ctx.queue.enqueue(
        "autoproduce", project["id"],
        {"pipeline": pipeline.get("options") or {}},
        message="AI processing queued")
    ctx.queue.wake()
    return {"project": project, "pipeline": pipeline, "jobs": [queued]}


# ----------------------------------------------------------------------- queue

def h_queue_list(params, ctx) -> Dict[str, Any]:
    project_id = str(params.get("project_id") or "") or None
    return ctx.queue.list(project_id)


def h_queue_history(params, ctx) -> Dict[str, Any]:
    statuses = params.get("statuses")
    if statuses is not None and not isinstance(statuses, list):
        raise InvalidParamsError("statuses must be a list")
    limit = params.get("limit", 50)
    if not isinstance(limit, int):
        raise InvalidParamsError("limit must be an integer")
    return ctx.queue.history(
        project_id=str(params.get("project_id") or "") or None,
        statuses=statuses,
        category=str(params.get("category") or "") or None,
        limit=limit)


def h_queue_get(params, ctx) -> Dict[str, Any]:
    return {"job": ctx.queue.get(str(_require(params, "id")))}


def h_queue_enqueue(params, ctx) -> Dict[str, Any]:
    items = params.get("items")
    if items is None:
        items = [{
            "type": params.get("type"),
            "project_id": params.get("project_id"),
            "params": params.get("params") or {},
        }]
    if not isinstance(items, list) or not items:
        raise InvalidParamsError("items must be a non-empty list")
    jobs = []
    for item in items:
        if not isinstance(item, dict):
            raise InvalidParamsError("each item must be an object")
        category = item.get("category")
        priority = item.get("priority")
        if category is not None and not isinstance(category, str):
            raise InvalidParamsError("category must be a string")
        if priority is not None and not isinstance(priority, int):
            raise InvalidParamsError("priority must be an integer")
        jobs.append(ctx.queue.enqueue(
            str(item.get("type") or ""),
            str(item.get("project_id") or ""),
            item.get("params") or {},
            category=category, priority=priority))
    ctx.queue.wake()
    return {"jobs": jobs}


def h_queue_pause(params, ctx) -> Dict[str, Any]:
    return {"job": ctx.queue.pause(str(_require(params, "id")))}


def h_queue_resume(params, ctx) -> Dict[str, Any]:
    return {"job": ctx.queue.resume(str(_require(params, "id")))}


def h_queue_cancel(params, ctx) -> Dict[str, Any]:
    return {"job": ctx.queue.cancel(str(_require(params, "id")))}


def h_queue_retry(params, ctx) -> Dict[str, Any]:
    return {"job": ctx.queue.retry(str(_require(params, "id")))}


def h_queue_reorder(params, ctx) -> Dict[str, Any]:
    position = params.get("position")
    if not isinstance(position, int):
        raise InvalidParamsError("position must be an integer")
    jobs = ctx.queue.reorder(str(_require(params, "id")), position)
    return {"jobs": jobs}


def h_queue_set_paused(params, ctx) -> Dict[str, Any]:
    paused = params.get("paused")
    if not isinstance(paused, bool):
        raise InvalidParamsError("paused must be true/false")
    return ctx.queue.set_paused(paused)


def h_queue_clear(params, ctx) -> Dict[str, Any]:
    statuses = params.get("statuses")
    if statuses is not None and not isinstance(statuses, list):
        raise InvalidParamsError("statuses must be a list")
    return ctx.queue.clear(statuses)


def h_queue_stats(params, ctx) -> Dict[str, Any]:
    project_id = str(params.get("project_id") or "") or None
    overview = ctx.queue.list(project_id)
    return {
        "stats": overview.get("stats") or {},
        "system": ctx.system.snapshot(),
        "queue_paused": overview.get("queue_paused"),
        "running_id": overview.get("running_id"),
        "db_path": overview.get("db_path"),
    }


# -------------------------------------------------------------------- campaigns

def h_campaign_list(_params, ctx) -> Dict[str, Any]:
    return {"campaigns": ctx.campaigns.list_campaigns()}


def h_campaign_get(params, ctx) -> Dict[str, Any]:
    return {"campaign": ctx.campaigns.get(str(_require(params, "id")))}


def h_campaign_create(params, ctx) -> Dict[str, Any]:
    return {"campaign": ctx.campaigns.create(
        str(_require(params, "name")),
        str(params.get("platform") or "generic"),
        params.get("durations"),
        params.get("hashtags"),
        str(params.get("disclosure") or ""),
        params.get("branding"),
        str(params.get("authorization") or "unknown"),
        str(params.get("notes") or ""),
        bool(params.get("captions_required") or False),
    )}


def h_campaign_update(params, ctx) -> Dict[str, Any]:
    return {"campaign": ctx.campaigns.update(
        str(_require(params, "id")), params.get("updates") or {})}


def h_campaign_delete(params, ctx) -> Dict[str, Any]:
    return ctx.campaigns.delete(str(_require(params, "id")))


def h_campaign_attach(params, ctx) -> Dict[str, Any]:
    return ctx.campaigns.attach(str(_require(params, "id")),
                                str(_require(params, "project_id")))


def h_campaign_detach(params, ctx) -> Dict[str, Any]:
    return ctx.campaigns.detach(str(_require(params, "id")),
                                str(_require(params, "project_id")))


# ------------------------------------------------------------------- compliance

def h_compliance_get(params, ctx) -> Dict[str, Any]:
    return {"compliance": ctx.compliance.get(str(_require(params, "project_id")))}


def h_compliance_run(params, ctx) -> Dict[str, Any]:
    return {"compliance": ctx.compliance.evaluate(
        str(_require(params, "project_id")))}


def h_compliance_override(params, ctx) -> Dict[str, Any]:
    return {"compliance": ctx.compliance.override(
        str(_require(params, "project_id")),
        str(_require(params, "decision")),
        str(_require(params, "author")),
        str(_require(params, "reason")),
    )}


# ---------------------------------------------------------------------- youtube

def h_youtube_status(_params, ctx) -> Dict[str, Any]:
    status = dict(ctx.youtube.status() or {})
    # `scope` is always present so the UI can show what connecting grants, even
    # when nothing is stored yet.
    if not status.get("scope"):
        status["scope"] = "https://www.googleapis.com/auth/youtube.upload"
    return status


def h_youtube_connect_start(params, ctx) -> Dict[str, Any]:
    port = params.get("port")
    try:
        port = int(port) if port is not None else 0
    except (TypeError, ValueError):
        raise InvalidParamsError("port must be a number") from None
    if port and not 1024 <= port <= 65535:
        raise InvalidParamsError("port must be 1024..65535")
    return ctx.youtube.authorize(port)


def h_youtube_disconnect(_params, ctx) -> Dict[str, Any]:
    return ctx.secrets.clear()


def h_youtube_poll(params, ctx) -> Dict[str, Any]:
    return ctx.youtube.poll_processing_status(
        str(_require(params, "video_id")),
        float(params.get("timeout_s") or 180.0),
        float(params.get("interval_s") or 5.0),
    )


def h_youtube_publish_start(params, ctx) -> Dict[str, Any]:
    """Validate, approve, record and upload one render.

    The record is created before the first byte moves, so an upload that dies
    half way still leaves evidence of what was attempted. UPLOADED only
    exists once YouTube returned a video id; the approval gate is enforced
    here, not only in the UI.
    """
    project_id = str(_require(params, "project_id"))
    render_id = str(_require(params, "render_id"))
    metadata = params.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise InvalidParamsError("metadata must be an object")
    return publish_service.start_publication(
        ctx, project_id, render_id, metadata,
        confirm_unapproved=bool(params.get("confirm_unapproved")),
        thumbnail_asset_id=(str(params.get("thumbnail_asset_id"))
                            if params.get("thumbnail_asset_id") else None),
        origin=str(params.get("origin") or "manual"))


def h_publish_list(params, ctx) -> Dict[str, Any]:
    """Every publication record for one project (newest first)."""
    return ctx.publications.list_for_project(str(_require(params, "project_id")))


def h_publish_get(params, ctx) -> Dict[str, Any]:
    return ctx.publications.get(str(_require(params, "project_id")),
                               str(_require(params, "publication_id")))


def h_publish_poll(params, ctx) -> Dict[str, Any]:
    """Ask YouTube about a real uploaded video and fold the answer in."""
    return publish_service.poll_publication(
        ctx, str(_require(params, "project_id")),
        str(_require(params, "publication_id")),
        float(params.get("timeout_s") or 60.0),
        float(params.get("interval_s") or 5.0))


def h_publish_retry(params, ctx) -> Dict[str, Any]:
    """Reconcile, then actually re-run an interrupted publication."""
    return publish_service.retry_publication(
        ctx, str(_require(params, "project_id")),
        str(_require(params, "publication_id")),
        confirm_unapproved=bool(params.get("confirm_unapproved")))


def h_publish_cancel(params, ctx) -> Dict[str, Any]:
    return publish_service.cancel_publication(
        ctx, str(_require(params, "project_id")),
        str(_require(params, "publication_id")))


def h_publish_validate(params, ctx) -> Dict[str, Any]:
    """Dry run: every reason an upload would be refused, before any upload."""
    return publish_service.validate_publication(
        ctx, str(_require(params, "project_id")),
        str(_require(params, "render_id")), params.get("metadata") or {},
        (str(params.get("thumbnail_asset_id"))
         if params.get("thumbnail_asset_id") else None))


def h_publish_thumbnail(params, ctx) -> Dict[str, Any]:
    """Upload/retry just the thumbnail for an already-accepted video."""
    return publish_service.upload_thumbnail(
        ctx, str(_require(params, "project_id")),
        str(_require(params, "publication_id")),
        (str(params.get("asset_id")) if params.get("asset_id") else None))


def h_youtube_set_client(params, ctx) -> Dict[str, Any]:
    """Store the app's own OAuth client in the DPAPI vault."""
    return ctx.youtube.set_client(str(_require(params, "client_id")),
                                  str(_require(params, "client_secret")))


# --------------------------------------------------------------------- autopost

def h_autopost_status(_params, ctx) -> Dict[str, Any]:
    return {"autopost": ctx.autopost.evaluate(ctx)}


def h_autopost_configure(params, ctx) -> Dict[str, Any]:
    updates = params.get("updates")
    if not isinstance(updates, dict) or not updates:
        raise InvalidParamsError("updates must be a non-empty object")
    try:
        config = ctx.autopost.configure(updates)
    except EngineError:
        raise
    except Exception as exc:
        raise InvalidParamsError(str(exc)) from exc
    return {"autopost": config}


def h_autopost_enroll(params, ctx) -> Dict[str, Any]:
    return {"autopost": ctx.autopost.enroll(
        str(_require(params, "project_id")),
        str(_require(params, "render_id")),
        params.get("metadata") or {})}


def h_autopost_unenroll(params, ctx) -> Dict[str, Any]:
    return {"autopost": ctx.autopost.unenroll(
        str(_require(params, "project_id")))}


def h_autopost_run(_params, ctx) -> Dict[str, Any]:
    return {"autopost": ctx.autopost.run(ctx)}


def h_autopost_confirm(params, ctx) -> Dict[str, Any]:
    return ctx.autopost.confirm(ctx, str(_require(params, "project_id")))


# -------------------------------------------------------------------- analytics

def h_analytics_get(_params, ctx) -> Dict[str, Any]:
    from services.analytics_service import AnalyticsService
    service = AnalyticsService(ctx.settings, ctx.storage, ctx.projects,
                               ctx.campaigns, ctx.queue_store)
    return {"analytics": service.report(),
            "creator_status": ctx.analytics.status()}


def h_analytics_dashboard(params, ctx) -> Dict[str, Any]:
    return {"dashboard": ctx.analytics.dashboard(
        int(params.get("days") or 28),
        str(params.get("start") or ""),
        str(params.get("end") or ""))}


def h_analytics_sync_start(_params, ctx) -> Dict[str, Any]:
    return ctx.analytics.start_sync()


def h_analytics_sync_status(_params, ctx) -> Dict[str, Any]:
    return ctx.analytics.status()


def h_analytics_retention(params, ctx) -> Dict[str, Any]:
    return {"retention": ctx.analytics.retention(
        str(_require(params, "video_id")),
        int(params.get("days") or 28),
        bool(params.get("refresh")))} 


# ---------------------------------------------------------------- workflows
def h_workflow_templates(_params, ctx) -> Dict[str, Any]:
    return ctx.workflows.list_templates()


def h_workflow_template_save(params, ctx) -> Dict[str, Any]:
    payload = params.get("template")
    return ctx.workflows.save_template(payload if isinstance(payload, dict)
                                       else params)


def h_workflow_template_duplicate(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.duplicate_template(
        str(_require(params, "template_id")),
        str(params.get("name") or ""))


def h_workflow_template_delete(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.delete_template(str(_require(params, "template_id")))


def h_workflow_list(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.list(str(params.get("project_id") or ""))


def h_workflow_summary(_params, ctx) -> Dict[str, Any]:
    return ctx.workflows.summary()


def h_workflow_get(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.get(str(_require(params, "project_id")),
                             str(_require(params, "workflow_id")))


def h_workflow_create(params, ctx) -> Dict[str, Any]:
    config = params.get("config")
    if config is not None and not isinstance(config, dict):
        raise InvalidParamsError("config must be an object")
    return ctx.workflows.create(
        str(_require(params, "project_id")),
        str(params.get("name") or ""),
        str(params.get("template_id") or ""), config)


def h_workflow_update(params, ctx) -> Dict[str, Any]:
    payload = params.get("updates")
    if not isinstance(payload, dict):
        raise InvalidParamsError("updates must be an object")
    return ctx.workflows.update(
        str(_require(params, "project_id")),
        str(_require(params, "workflow_id")), payload)


def h_workflow_delete(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.delete(str(_require(params, "project_id")),
                                str(_require(params, "workflow_id")))


def h_workflow_start(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.start(str(_require(params, "project_id")),
                               str(_require(params, "workflow_id")))


def h_workflow_pause(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.pause(str(_require(params, "project_id")),
                               str(_require(params, "workflow_id")))


def h_workflow_resume(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.resume(str(_require(params, "project_id")),
                                str(_require(params, "workflow_id")))


def h_workflow_cancel(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.cancel(str(_require(params, "project_id")),
                                str(_require(params, "workflow_id")))


def h_workflow_retry(params, ctx) -> Dict[str, Any]:
    return ctx.workflows.retry(
        str(_require(params, "project_id")),
        str(_require(params, "workflow_id")),
        str(params.get("stage_id") or ""))


# ---------------------------------------------------------- autonomous creator
def h_autonomy_dashboard(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.dashboard(str(params.get("project_id") or ""))


def h_autonomy_goals(_params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.goals()


def h_autonomy_goals_save(params, ctx) -> Dict[str, Any]:
    payload = params.get("goals")
    return ctx.autonomy.save_goals(
        payload if isinstance(payload, dict) else params)


def h_autonomy_plan_list(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.list_plans(str(params.get("project_id") or ""))


def h_autonomy_plan_get(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.get_plan(str(_require(params, "plan_id")))


def h_autonomy_plan_create(params, ctx) -> Dict[str, Any]:
    auto_run = params.get("auto_run")
    return ctx.autonomy.create_plan(
        str(_require(params, "project_id")),
        str(params.get("query") or ""),
        str(params.get("provider") or ""),
        None if auto_run is None else bool(auto_run),
        str(params.get("name") or ""))


def h_autonomy_plan_run(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.run_plan(str(_require(params, "plan_id")))


def h_autonomy_plan_approve(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.approve_plan(
        str(_require(params, "plan_id")),
        str(params.get("reviewer") or "user"))


def h_autonomy_plan_pause(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.pause_plan(str(_require(params, "plan_id")))


def h_autonomy_plan_resume(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.resume_plan(str(_require(params, "plan_id")))


def h_autonomy_plan_cancel(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.cancel_plan(str(_require(params, "plan_id")))


def h_autonomy_plan_review(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.review_plan(
        str(_require(params, "plan_id")),
        str(_require(params, "decision")),
        str(params.get("reviewer") or "user"),
        str(params.get("note") or ""))


def h_autonomy_activity(params, ctx) -> Dict[str, Any]:
    return ctx.autonomy.activity(int(params.get("limit") or 100))


def h_autonomy_learning(_params, ctx) -> Dict[str, Any]:
    return {"learning": ctx.autonomy.learning()}


def h_shutdown(_params, ctx) -> Dict[str, Any]:
    threading.Thread(target=_shutdown_later, args=(ctx,), daemon=True).start()
    return {"stopping": True}


def _shutdown_later(ctx) -> None:
    time.sleep(0.15)
    try:
        ctx.close()
    finally:
        os._exit(0)


# ---------------------------------------------------------------------------
# Dispatcher / loop
# ---------------------------------------------------------------------------

ctx_dispatcher: Optional[Dispatcher] = None


def build_dispatcher() -> Dispatcher:
    dispatcher = Dispatcher()
    handlers = {
        "ping": h_ping,
        "engine.info": h_engine_info,
        "system.info": h_system_info,
        "settings.get": h_settings_get,
        "settings.update": h_settings_update,
        "storage.ensure": h_storage_ensure,
        "storage.stats": h_storage_stats,
        "storage.open": h_storage_open,
        "projects.list": h_projects_list,
        "projects.create": h_projects_create,
        "projects.get": h_projects_get,
        "projects.update": h_projects_update,
        "projects.delete": h_projects_delete,
        "projects.archive": h_projects_archive,
        "projects.restore": h_projects_restore,
        "projects.locate": h_projects_locate,
        "projects.export": h_projects_export,
        "projects.import": h_projects_import,
        "projects.reveal": h_projects_reveal,
        "ffmpeg.check": h_ffmpeg_check,
        "diag.run": h_diag_run,
        "media.probe": h_media_probe,
        "media.import": h_media_import,
        "media.library": h_media_library,
        "media.thumbnail": h_media_thumbnail,
        "media.extract_audio": h_media_extract_audio,
        "media.remove": h_media_remove,
        "transcript.get": h_transcript_get,
        "stt.info": h_stt_info,
        "llm.info": h_llm_info,
        "vision.info": h_vision_info,
        "jobs.start": h_jobs_start,
        "jobs.get": h_jobs_get,
        "jobs.list": h_jobs_list,
        "jobs.cancel": h_jobs_cancel,
        "clips.get": h_clips_get,
        "clips.update": h_clips_update,
        "renders.list": h_renders_list,
        "render.get": h_render_get,
        "render.start": h_render_start,
        "renders.remove": h_storage_remove_render,
        "edit.get": h_edit_get,
        "edit.apply": h_edit_apply,
        "edit.undo": h_edit_undo,
        "edit.redo": h_edit_redo,
        "edit.render.start": h_edit_render_start,
        "review.get": h_review_get,
        "review.decide": h_review_decide,
        "review.list": h_review_list,
        "review.migrate": h_review_migrate,
        "assets.list": h_assets_list,
        "assets.reconcile": h_assets_reconcile,
        "assets.delete": h_assets_delete,
        "assets.prune": h_assets_prune,
        "rankings.list": h_rankings_list,
        "rankings.get": h_ranking_get,
        "rankings.create": h_ranking_create,
        "rankings.update": h_ranking_update,
        "rankings.delete": h_ranking_delete,
        "rankings.candidate.add": h_ranking_candidate_add,
        "rankings.candidate.update": h_ranking_candidate_update,
        "rankings.candidate.delete": h_ranking_candidate_delete,
        "rankings.discover": h_ranking_discover,
        "rankings.order": h_ranking_order,
        "rankings.suggest": h_ranking_suggest,
        "rankings.script": h_ranking_script,
        "rankings.script.update": h_ranking_script_update,
        "rankings.plan": h_ranking_plan,
        "rankings.plan.update": h_ranking_plan_update,
        "rankings.review": h_ranking_review,
        "rankings.render.start": h_ranking_render_start,
        "rankings.validate": h_ranking_validate,
        "research.get": h_research_get,
        "research.add": h_research_add,
        "research.update": h_research_update,
        "research.delete": h_research_delete,
        "research.source.add": h_research_source_add,
        "research.providers": h_research_providers,
        "research.provider.key.set": h_research_provider_key_set,
        "research.provider.key.clear": h_research_provider_key_clear,
        "research.search": h_research_search,
        "research.fetch": h_research_fetch,
        "research.claims": h_research_claims,
        "research.report": h_research_report,
        "research.ideas": h_research_ideas,
        "projects.overview": h_projects_overview,
        "reviewhub.list": h_reviewhub_list,
        "reviewhub.decide": h_reviewhub_decide,
        "oneclick.start": h_oneclick_start,
        "queue.list": h_queue_list,
        "queue.get": h_queue_get,
        "queue.enqueue": h_queue_enqueue,
        "queue.pause": h_queue_pause,
        "queue.resume": h_queue_resume,
        "queue.cancel": h_queue_cancel,
        "queue.retry": h_queue_retry,
        "queue.reorder": h_queue_reorder,
        "queue.set_paused": h_queue_set_paused,
        "queue.clear": h_queue_clear,
        "queue.stats": h_queue_stats,
        "queue.history": h_queue_history,
        "campaign.list": h_campaign_list,
        "campaign.get": h_campaign_get,
        "campaign.create": h_campaign_create,
        "campaign.update": h_campaign_update,
        "campaign.delete": h_campaign_delete,
        "campaign.attach": h_campaign_attach,
        "campaign.detach": h_campaign_detach,
        "compliance.get": h_compliance_get,
        "compliance.run": h_compliance_run,
        "compliance.override": h_compliance_override,
        "youtube.status": h_youtube_status,
        "youtube.connect.start": h_youtube_connect_start,
        "youtube.disconnect": h_youtube_disconnect,
        "youtube.poll": h_youtube_poll,
        "youtube.client.set": h_youtube_set_client,
        "publish.start": h_youtube_publish_start,
        "publish.list": h_publish_list,
        "publish.get": h_publish_get,
        "publish.poll": h_publish_poll,
        "publish.retry": h_publish_retry,
        "publish.cancel": h_publish_cancel,
        "publish.thumbnail": h_publish_thumbnail,
        "publish.validate": h_publish_validate,
        "autopost.status": h_autopost_status,
        "autopost.configure": h_autopost_configure,
        "autopost.enroll": h_autopost_enroll,
        "autopost.unenroll": h_autopost_unenroll,
        "autopost.run": h_autopost_run,
        "autopost.confirm": h_autopost_confirm,
        "analytics.get": h_analytics_get,
        "analytics.dashboard": h_analytics_dashboard,
        "analytics.sync.start": h_analytics_sync_start,
        "analytics.sync.status": h_analytics_sync_status,
        "analytics.retention": h_analytics_retention,
        "workflow.templates.list": h_workflow_templates,
        "workflow.templates.save": h_workflow_template_save,
        "workflow.templates.duplicate": h_workflow_template_duplicate,
        "workflow.templates.delete": h_workflow_template_delete,
        "workflow.list": h_workflow_list,
        "workflow.summary": h_workflow_summary,
        "workflow.get": h_workflow_get,
        "workflow.create": h_workflow_create,
        "workflow.update": h_workflow_update,
        "workflow.delete": h_workflow_delete,
        "workflow.start": h_workflow_start,
        "workflow.pause": h_workflow_pause,
        "workflow.resume": h_workflow_resume,
        "workflow.cancel": h_workflow_cancel,
        "workflow.retry": h_workflow_retry,
        "autonomy.dashboard": h_autonomy_dashboard,
        "autonomy.goals": h_autonomy_goals,
        "autonomy.goals.save": h_autonomy_goals_save,
        "autonomy.plans": h_autonomy_plan_list,
        "autonomy.plan.get": h_autonomy_plan_get,
        "autonomy.plan.create": h_autonomy_plan_create,
        "autonomy.plan.run": h_autonomy_plan_run,
        "autonomy.plan.approve": h_autonomy_plan_approve,
        "autonomy.plan.pause": h_autonomy_plan_pause,
        "autonomy.plan.resume": h_autonomy_plan_resume,
        "autonomy.plan.cancel": h_autonomy_plan_cancel,
        "autonomy.plan.review": h_autonomy_plan_review,
        "autonomy.activity": h_autonomy_activity,
        "autonomy.learning": h_autonomy_learning,
        "shutdown": h_shutdown,
    }
    for name, handler in handlers.items():
        dispatcher.register(name, handler)
    return dispatcher


def _handle_request(dispatcher: Dispatcher, ctx: EngineContext, message: Dict[str, Any]) -> None:
    request_id = message.get("id")
    method = message.get("method") or ""
    params = message.get("params") or {}
    try:
        result = dispatcher.dispatch(method, params, ctx)
        emit({"v": PROTOCOL_VERSION, "id": request_id, "ok": True,
              "result": result if isinstance(result, dict) else {"value": result}})
    except EngineError as exc:
        emit({"v": PROTOCOL_VERSION, "id": request_id, "ok": False,
              "error": {"code": exc.code, "message": str(exc),
                        "details": exc.details}})
    except Exception as exc:  # never kill the engine for one bad request
        LOGGER.error("handler %s crashed: %s\n%s", method, exc,
                     traceback.format_exc())
        emit({"v": PROTOCOL_VERSION, "id": request_id, "ok": False,
              "error": {"code": "INTERNAL_ERROR",
                        "message": f"{exc.__class__.__name__}: {exc}"}})


def _warm_up_subsystems() -> None:
    """Import the native ML stacks once, on the main thread, before ready.

    Costs ~1-2 s at startup and is the difference between a working Clip
    Workflow and STT_UNAVAILABLE: every service reads its module from this
    cached state, so skipping it disables transcription and face detection for
    the whole run. Failures are logged, never raised - a missing optional stack
    must not stop the engine from serving the rest of the app.
    """
    for name, warm_up in (
        ("stt", warm_up_stt_imports),
        ("vision", warm_up_vision_imports),
        ("llm", warm_up_llm_imports),
    ):
        started = time.perf_counter()
        try:
            warm_up()
        except Exception:  # pragma: no cover - warm-ups already swallow errors
            LOGGER.exception("%s warm-up raised", name)
        LOGGER.info("%s warm-up finished in %.2fs", name,
                    time.perf_counter() - started)


def main() -> None:
    global ctx_dispatcher

    parser = argparse.ArgumentParser(description="NoClip local engine")
    parser.add_argument("--data-root", default=None,
                        help="Workspace root (defaults to the NoClip project root)")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    # stdout is the protocol channel: all logs go to stderr + a file.
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    ctx = EngineContext(args.data_root)
    # Native subsystem warm-up ON THE MAIN THREAD, before `engine.ready`.
    # ctranslate2 / cv2 / llama.cpp load native DLLs and must not be imported
    # lazily inside an RPC worker. Emitting ready only after these probes means
    # stt.info/vision.info report the truth instead of "not installed".
    _warm_up_subsystems()
    log_path = os.path.join(ctx.data_root, "logs", "engine.log")
    try:
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s %(name)s %(levelname)s %(message)s"))
        logging.getLogger().addHandler(file_handler)
    except OSError:
        LOGGER.warning("could not open %s for logging", log_path)

    ctx_dispatcher = build_dispatcher()
    ctx.start_workers()
    LOGGER.info("Engine %s ready (pid=%s, %d methods)",
                ENGINE_VERSION, os.getpid(), len(ctx_dispatcher.method_names()))

    emit_event("engine.ready", {
        "engine_version": ENGINE_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "pid": os.getpid(),
        "data_root": ctx.data_root,
    })

    pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="rpc")
    stopping = threading.Event()
    try:
        while not stopping.is_set():
            line = sys.stdin.readline()
            if not line:
                break
            try:
                message = parse_line(line)
            except Exception as exc:
                emit({"v": PROTOCOL_VERSION, "id": None, "ok": False,
                      "error": {"code": "PARSE_ERROR", "message": str(exc)}})
                continue
            if message is None:
                continue
            if message.get("method") == "shutdown":
                h_shutdown(message.get("params") or {}, ctx)
                stopping.set()
                break
            pool.submit(_handle_request, ctx_dispatcher, ctx, message)
    except KeyboardInterrupt:
        LOGGER.info("engine interrupted")
    finally:
        stopping.set()
        pool.shutdown(wait=False)
        try:
            ctx.close()
        except Exception:
            pass
        LOGGER.info("engine exited")


if __name__ == "__main__":
    main()
