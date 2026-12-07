"""Asynchronous job runner: one heavy job at a time, cooperative control.

Phase 2 needs exactly one thing: transcription runs for minutes, must not
block the RPC loop, must emit progress and must be cancellable. Rules:
- One heavy job at a time (models are loaded sequentially due to 4 GB VRAM).
- Every state change is pushed to the client as a `job.update` event.
- Interactive jobs (started via `jobs.start` / `render.start`) live in memory;
  the Phase 6 queue persists its own jobs in SQLite but reuses this class.
- Cancellation and pausing are cooperative: runners call
  `job.check_cancel()` between units of work, and it raises when either a
  cancel or a pause was requested.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

from core.errors import EngineError, InvalidParamsError

LOGGER = logging.getLogger("engine.jobs")

ACTIVE_STATUSES = ("queued", "running")
JOB_STATUSES = ("queued", "running", "paused", "completed", "failed", "cancelled")
TERMINAL_STATUSES = ("completed", "failed", "cancelled")
PENDING_STATUSES = ("queued", "paused")


class JobCancelled(Exception):
    """Raised by runners when a cancellation was requested."""


class JobPaused(JobCancelled):
    """Raised by runners when a pause was requested.

    Subclasses `JobCancelled` on purpose: runners already stop their work and
    clean up (killing FFmpeg) on that exception, and the queue then
    distinguishes the two outcomes.
    """


class Job:
    def __init__(self, job_id: str, job_type: str, project_id: str, message: str = "",
                 origin: str = "interactive", category: str = ""):
        self.id = job_id
        self.type = job_type
        self.project_id = project_id
        # UX grouping (transcription / discovery / rendering / production).
        # Never used for dispatch decisions; the type is what runs the job.
        self.category = category
        self.status = "queued"
        self.progress_pct = 0.0
        self.message = message
        self.error: Optional[str] = None
        self.error_code: Optional[str] = None
        self.result: Dict[str, Any] = {}
        self.created_at = _now_iso()
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None
        # Phase 6 queue bookkeeping (also reported for interactive jobs).
        self.origin = origin
        self.params: Dict[str, Any] = {}
        self.priority = 0
        self.attempts = 0
        #: True for network-only work that may overlap the heavy slot.
        self.parallel_safe = False
        self.work_s = 0.0            # measured wall-clock seconds spent working
        self.media_s = 0.0           # measured source seconds processed
        self.estimate_s = 0.0        # enqueue-time estimate (never "measured")
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()
        self._emit_cb: Optional[Callable[[], None]] = None

    @property
    def speed_x(self) -> Optional[float]:
        """Measured speed in source-seconds per wall-clock second.

        None until a job has actually processed media for a measurable amount
        of time - never estimated from progress percentages.
        """
        if self.work_s <= 0.05 or self.media_s <= 0.0:
            return None
        return round(self.media_s / self.work_s, 2)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "project_id": self.project_id,
            "category": self.category,
            "status": self.status,
            "progress_pct": round(self.progress_pct, 1),
            "message": self.message,
            "error": self.error,
            "error_code": self.error_code,
            "result": self.result,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "cancel_requested": self.cancel_event.is_set(),
            "origin": self.origin,
            "params": self.params,
            "priority": self.priority,
            "attempts": self.attempts,
            "work_s": round(self.work_s, 3),
            "media_s": round(self.media_s, 2),
            "estimate_s": round(self.estimate_s, 2),
            "speed_x": self.speed_x,
            "paused": self.status == "paused" or self.pause_event.is_set(),
        }

    def update(self, *, status: Optional[str] = None, progress: Optional[float] = None,
               message: Optional[str] = None) -> None:
        if status is not None:
            if status not in JOB_STATUSES:
                raise ValueError(f"bad job status: {status}")
            self.status = status
        if progress is not None:
            self.progress_pct = max(0.0, min(100.0, float(progress)))
        if message is not None:
            self.message = message
        if self._emit_cb is not None:
            try:
                self._emit_cb()
            except Exception:  # pragma: no cover
                pass

    def check_cancel(self) -> None:
        """Cooperative stop point: raise when a pause or cancel was requested.

        Pause wins over cancel so a paused job lands in `paused`, not
        `cancelled`; a cancel requested while paused is reported as a pause.
        """
        if self.pause_event.is_set():
            raise JobPaused("paused by user")
        if self.cancel_event.is_set():
            raise JobCancelled("cancelled by user")

    def request_pause(self) -> None:
        self.pause_event.set()

    def clear_pause(self) -> None:
        self.pause_event.clear()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class JobsService:
    def __init__(self):
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="job")
        # Network-bound research jobs never load models or touch VRAM, so
        # they run here instead of behind the single heavy-job slot. This is
        # what keeps a slow search from blocking a render.
        self._io_executor = ThreadPoolExecutor(max_workers=2,
                                               thread_name_prefix="job-io")
        self._event_sink: Optional[Callable[[str, Dict[str, Any]], None]] = None

    def set_event_sink(self, sink: Callable[[str, Dict[str, Any]], None]) -> None:
        """Wire job events into the engine's protocol stream."""
        self._event_sink = sink

    # ------------------------------------------------------------------ start
    def start(self, job_type: str, project_id: str, runner: Callable[[Job], Dict[str, Any]],
              message: str = "") -> Dict[str, Any]:
        if not job_type or not isinstance(job_type, str):
            raise InvalidParamsError("job type is required")
        with self._lock:
            for job in self._jobs.values():
                if job.status in ACTIVE_STATUSES and not job.parallel_safe:
                    raise EngineError(
                        f"Another job is active ({job.type} for {job.project_id}, {job.status}). "
                        "Wait, or cancel it first.",
                        code="JOB_ALREADY_RUNNING",
                    )
            job = Job(f"j-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}",
                      job_type, project_id, message)
            job._emit_cb = lambda: self._emit(job)
            self._jobs[job.id] = job
        self._executor.submit(self._run, job, runner)
        self._emit(job)
        return job.to_dict()

    def start_background(self, job_type: str, project_id: str,
                         runner: Callable[[Job], Dict[str, Any]],
                         message: str = "", category: str = "research"
                         ) -> Dict[str, Any]:
        """Start a network-bound job outside the single heavy-job slot.

        One instance of a given type per project may run at a time; different
        projects (or search vs page fetch) may overlap. Cancellation, retry
        and progress use exactly the same Job protocol as any other job.
        """
        if not job_type or not isinstance(job_type, str):
            raise InvalidParamsError("job type is required")
        with self._lock:
            for job in self._jobs.values():
                if (job.project_id == project_id and job.type == job_type
                        and job.status in ACTIVE_STATUSES):
                    raise EngineError(
                        f"{job_type} is already running for this project",
                        code="JOB_ALREADY_RUNNING",
                        details={"job_id": job.id})
            job = Job(f"j-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}",
                      job_type, project_id, message, category=category)
            job.parallel_safe = True
            job._emit_cb = lambda: self._emit(job)
            self._jobs[job.id] = job
        self._io_executor.submit(self._run, job, runner)
        self._emit(job)
        return job.to_dict()

    def _run(self, job: Job, runner: Callable[[Job], Dict[str, Any]]) -> None:
        job.update(status="running", message=job.message or "Starting…")
        job.started_at = _now_iso()
        self._emit(job)
        try:
            result = runner(job) or {}
            if job.cancel_event.is_set():
                job.update(status="cancelled", message="Cancelled")
            else:
                # Attach the result BEFORE the completion event is emitted so a
                # client that only listens to job.update still sees the outputs.
                job.result = result
                job.update(status="completed", progress=100.0, message="Completed")
        except JobPaused:  # not used by interactive jobs, handled for safety
            job.update(status="paused", message="Paused")
        except JobCancelled:
            job.update(status="cancelled", message="Cancelled")
        except EngineError as exc:
            job.update(status="failed", message=str(exc))
            job.error = str(exc)
            job.error_code = exc.code
            LOGGER.warning("Job %s failed: %s", job.id, exc)
        except Exception as exc:  # unexpected: log trace, mark failed, keep serving
            LOGGER.exception("Job %s crashed", job.id)
            job.update(status="failed", message=f"{exc.__class__.__name__}: {exc}")
            job.error = f"{exc.__class__.__name__}: {exc}"
            job.error_code = "INTERNAL_ERROR"
        finally:
            job.finished_at = _now_iso()
            self._emit(job)

    # ------------------------------------------------------------ cancel/read
    def cancel(self, job_id: str) -> Dict[str, Any]:
        job = self._get(job_id)
        if job.status in ACTIVE_STATUSES:
            job.cancel_event.set()
            if job.status == "queued":
                job.update(status="cancelled", message="Cancelled before start")
                job.finished_at = _now_iso()
            self._emit(job)
        return job.to_dict()

    def get(self, job_id: str) -> Dict[str, Any]:
        return self._get(job_id).to_dict()

    def list(self) -> Dict[str, Any]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)
        return {"jobs": [job.to_dict() for job in jobs]}

    def has_active(self, include_background: bool = False) -> bool:
        """True when a queued/running job holds the heavy slot.

        Background network jobs are excluded by default: a running search must
        not block queued renders.
        """
        with self._lock:
            return any(job.status in ACTIVE_STATUSES
                       and (include_background or not job.parallel_safe)
                       for job in self._jobs.values())

    def active_for_project(self, project_id: str, job_type: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            for job in self._jobs.values():
                if job.project_id == project_id and job.status in ACTIVE_STATUSES:
                    if job_type is None or job.type == job_type:
                        return job.to_dict()
        return None

    def _get(self, job_id: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None:
            raise EngineError(f"Unknown job: {job_id}", code="NOT_FOUND")
        return job

    def _emit(self, job: Job) -> None:
        sink = self._event_sink
        if sink is not None:
            try:
                sink("job.update", job.to_dict())
            except Exception:  # pragma: no cover - event failure must not kill jobs
                LOGGER.exception("Failed to emit job.update")
