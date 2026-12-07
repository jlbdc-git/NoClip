"""Phase 6 persistent batch queue (SQLite).

Why a queue at all: until now a job was "whatever is running right now". One
project, one job, and the state vanished with the process. Batch processing
needs many units of work, in a chosen order, that survive a crash or a
restart of the engine.

Design decisions (all deliberate, none cosmetic):
- **SQLite** at `<data_root>/queue/queue.db`. One file, transactional, no
  server, and the queue is readable after the engine dies.
- **One worker thread.** Models are loaded sequentially (4 GB VRAM), so a
  single worker is what the machine can actually do; parallelism here would
  only thrash.
- **Pause is cooperative, not magic.** `job.check_cancel()` (called by every
  runner between units of work) also raises `JobPaused`. FFmpeg has no resume
  point, so a paused *render* restarts its encode when resumed - what survives
  is the queue position, the attempt count and the measured work time.
- **Isolation:** a job that fails (bad clip id, missing transcript, FFmpeg
  error) is recorded and skipped. The worker always moves on.
- **Measurements are real.** `work_s` is wall-clock time spent running and
  `media_s` is the source duration actually processed, so `speed_x =
  media_s / work_s` is a measurement, never an extrapolation from a progress
  percentage.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from core import paths
from core.errors import EngineError, InvalidParamsError
from services.jobs_service import (
    Job,
    JobCancelled,
    JobPaused,
    PENDING_STATUSES,
    TERMINAL_STATUSES,
)

LOGGER = logging.getLogger("engine.queue")

QUEUE_SCHEMA_VERSION = 1
QUEUE_DIR_NAME = "queue"
QUEUE_DB_NAME = "queue.db"

#: Job types a batch may contain. Each is resolved into a real runner at
#: dispatch time by the engine (never by the client).
QUEUEABLE_TYPES = (
    "transcribe", "discover", "render", "edit_render",
    "autoproduce",  # UX layer: the one-click pipeline, run through the queue
    "ranking_render",  # workflow/ranking production, still one heavy slot
)

#: Display grouping for jobs. The category never changes which runner is used;
#: it lets the UI and the history answer "what kind of work was this?".
JOB_CATEGORIES = {
    "transcribe": "transcription",
    "discover": "discovery",
    "render": "rendering",
    "edit_render": "rendering",
    "autoproduce": "production",
    "ranking_render": "rendering",
}

#: `(job_type, project_id, params) -> (runner, media_seconds)`; raises
#: EngineError/InvalidParamsError for a job that cannot run, which fails only
#: that job.
RunnerFactory = Callable[[str, str, Dict[str, Any]], Tuple[Callable[[Job], Dict[str, Any]], float]]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id               TEXT PRIMARY KEY,
    seq              INTEGER NOT NULL,
    project_id       TEXT NOT NULL,
    type             TEXT NOT NULL,
    category         TEXT NOT NULL DEFAULT '',
    params           TEXT NOT NULL DEFAULT '{}',
    status           TEXT NOT NULL,
    progress_pct     REAL NOT NULL DEFAULT 0,
    message          TEXT NOT NULL DEFAULT '',
    error            TEXT,
    error_code       TEXT,
    result           TEXT NOT NULL DEFAULT '{}',
    created_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT,
    attempts         INTEGER NOT NULL DEFAULT 0,
    work_s           REAL NOT NULL DEFAULT 0,
    media_s          REAL NOT NULL DEFAULT 0,
    estimate_s       REAL NOT NULL DEFAULT 0,
    priority         INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# --------------------------------------------------------------------- store
class QueueStore:
    """Thin, thread-safe SQLite persistence for queue jobs."""

    def __init__(self, data_root: str):
        queue_dir = paths.ensure_dir(paths.safe_join(data_root, QUEUE_DIR_NAME))
        self.path = os.path.join(queue_dir, QUEUE_DB_NAME)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False,
                                     isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
            self._migrate_columns()
            self._conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
                (str(QUEUE_SCHEMA_VERSION),),
            )
        self.recover_interrupted()

    # ------------------------------------------------------------- internals
    def _migrate_columns(self) -> None:
        """Add columns that later versions introduced, preserving every row.

        `CREATE TABLE IF NOT EXISTS` never alters an existing table, so a queue
        database written by an older build would otherwise raise on the next
        INSERT. Adding a column is additive and idempotent.
        """
        with self._lock:
            columns = {row["name"] for row in
                       self._conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "category" not in columns:
                self._conn.execute(
                    "ALTER TABLE jobs ADD COLUMN category TEXT NOT NULL DEFAULT ''")
                # Existing rows get the category their type always implied.
                for job_type, category in JOB_CATEGORIES.items():
                    self._conn.execute(
                        "UPDATE jobs SET category = ? WHERE type = ? AND category = ''",
                        (category, job_type))

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:  # pragma: no cover
                pass

    def _execute(self, sql: str, args: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(args))

    # ---------------------------------------------------------------- flags
    def get_flag(self, key: str) -> Optional[str]:
        row = self._execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_flag(self, key: str, value: str) -> None:
        self._execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                      (key, value))

    # ----------------------------------------------------------------- jobs
    def next_seq(self) -> int:
        row = self._execute("SELECT COALESCE(MAX(seq), 0) AS m FROM jobs").fetchone()
        return int(row["m"]) + 1

    def insert(self, job: Job, seq: int) -> None:
        self._execute(
            "INSERT INTO jobs (id, seq, project_id, type, category, params, status,"
            " progress_pct, message, error, error_code, result, created_at, started_at,"
            " finished_at, attempts, work_s, media_s, estimate_s, priority)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job.id, seq, job.project_id, job.type, job.category,
             json.dumps(job.params, ensure_ascii=False), job.status, job.progress_pct,
             job.message, job.error, job.error_code,
             json.dumps(job.result, ensure_ascii=False), job.created_at, job.started_at,
             job.finished_at, job.attempts, job.work_s, job.media_s, job.estimate_s,
             job.priority),
        )

    def save(self, job: Job) -> None:
        self._execute(
            "UPDATE jobs SET category = ?, params = ?, status = ?, progress_pct = ?,"
            " message = ?, error = ?, error_code = ?, result = ?, started_at = ?,"
            " finished_at = ?, attempts = ?, work_s = ?, media_s = ?, estimate_s = ?,"
            " priority = ? WHERE id = ?",
            (job.category, json.dumps(job.params, ensure_ascii=False), job.status,
             job.progress_pct,
             job.message, job.error, job.error_code,
             json.dumps(job.result, ensure_ascii=False), job.started_at, job.finished_at,
             job.attempts, job.work_s, job.media_s, job.estimate_s, job.priority,
             job.id),
        )

    def delete(self, job_ids: List[str]) -> int:
        if not job_ids:
            return 0
        marks = ",".join("?" for _ in job_ids)
        cursor = self._execute(f"DELETE FROM jobs WHERE id IN ({marks})", job_ids)
        return cursor.rowcount or 0

    def all_jobs(self) -> List[Job]:
        rows = self._execute("SELECT * FROM jobs ORDER BY seq ASC").fetchall()
        return [self._row_to_job(row) for row in rows]

    def recover_interrupted(self) -> int:
        """Re-queue jobs left `running` by a crash or an engine restart.

        Their work was interrupted mid-flight, so they are queued again from
        the start (attempts are kept) rather than silently marked failed.
        """
        cursor = self._execute(
            "UPDATE jobs SET status = 'queued', message = ?, finished_at = NULL,"
            " progress_pct = 0 WHERE status = 'running'",
            ("Requeued after engine restart",),
        )
        return cursor.rowcount or 0

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> Job:
        job = Job(row["id"], row["type"], row["project_id"], row["message"],
                  origin="queue",
                  category=row["category"]
                  if "category" in row.keys() else "")
        job.status = row["status"]
        job.progress_pct = float(row["progress_pct"] or 0.0)
        job.error = row["error"]
        job.error_code = row["error_code"]
        job.created_at = row["created_at"]
        job.started_at = row["started_at"]
        job.finished_at = row["finished_at"]
        job.attempts = int(row["attempts"] or 0)
        job.work_s = float(row["work_s"] or 0.0)
        job.media_s = float(row["media_s"] or 0.0)
        job.estimate_s = float(row["estimate_s"] or 0.0)
        job.priority = int(row["priority"] or 0)
        try:
            job.params = json.loads(row["params"] or "{}")
        except json.JSONDecodeError:  # pragma: no cover - defensive
            job.params = {}
        try:
            job.result = json.loads(row["result"] or "{}")
        except json.JSONDecodeError:  # pragma: no cover - defensive
            job.result = {}
        if not isinstance(job.params, dict):
            job.params = {}
        if not isinstance(job.result, dict):
            job.result = {}
        return job


# -------------------------------------------------------------------- service
class QueueService:
    """Single-worker batch queue with pause / resume / cancel / retry / reorder."""

    def __init__(self, store: QueueStore, runner_factory: RunnerFactory,
                 busy_check: Optional[Callable[[], bool]] = None,
                 project_validator: Optional[Callable[[str], Any]] = None):
        self._store = store
        self._runner_factory = runner_factory
        self._busy_check = busy_check or (lambda: False)
        self._project_validator = project_validator
        self._lock = threading.RLock()
        self._jobs: Dict[str, Job] = {}
        self._seq: Dict[str, int] = {}
        self._queue_paused = store.get_flag("queue_paused") == "1"
        self._event_sink: Optional[Callable[[str, Dict[str, Any]], None]] = None
        # Round-robin bookkeeping: the last dispatch sequence number per
        # project. A project that has never run is served first, so one
        # project's large batch cannot starve the others.
        self._served: Dict[str, int] = {}
        self._serve_counter = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        for job in store.all_jobs():
            self._jobs[job.id] = job
        # Fresh jobs continue the priority numbering of the loaded queue.
        self._priority_counter = max(
            [j.priority for j in self._jobs.values()] or [0]) + 1

    # ---------------------------------------------------------------- wiring
    def set_event_sink(self, sink: Callable[[str, Dict[str, Any]], None]) -> None:
        self._event_sink = sink

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._worker_loop, name="queue",
                                        daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        self._store.close()

    def wake(self) -> None:
        self._wake.set()

    # ----------------------------------------------------------------- reads
    def get(self, job_id: str) -> Dict[str, Any]:
        return self._job(job_id).to_dict()

    def is_busy(self) -> bool:
        """True while the queue worker is running something."""
        with self._lock:
            return any(job.status == "running" for job in self._jobs.values())

    def running_id(self) -> Optional[str]:
        with self._lock:
            for job in self._ordered():
                if job.status == "running":
                    return job.id
        return None

    def list(self, project_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            ordered = self._ordered()
            if project_id:
                ordered = [job for job in ordered
                           if job.project_id == project_id]
            jobs = [job.to_dict() for job in ordered]
        return {
            "jobs": jobs,
            "queue_paused": self._queue_paused,
            "running_id": self.running_id(),
            "db_path": self._store.path,
            "stats": self.stats(project_id),
            "project_id": project_id,
        }

    def history(self, project_id: Optional[str] = None,
                statuses: Optional[List[str]] = None,
                category: Optional[str] = None,
                limit: int = 50) -> Dict[str, Any]:
        """Finished jobs, newest first, optionally narrowed to one project.

        History is the durable queue rows themselves - nothing is duplicated
        into a second log, so it survives restarts exactly like the queue.
        """
        if statuses is not None and not isinstance(statuses, list):
            raise InvalidParamsError("statuses must be a list")
        wanted = set(statuses or TERMINAL_STATUSES)
        with self._lock:
            jobs = [job for job in self._jobs.values()
                    if job.status in wanted
                    and (project_id is None or job.project_id == project_id)
                    and (category is None or job.category == category)]
        jobs.sort(key=lambda job: (job.finished_at or job.created_at or ""),
                  reverse=True)
        total = len(jobs)
        capped = jobs[:max(1, int(limit))]
        return {"jobs": [job.to_dict() for job in capped],
                "total": total, "project_id": project_id}

    def stats(self, project_id: Optional[str] = None) -> Dict[str, Any]:
        """Counts plus speed figures derived only from measured timings.

        `project_id` narrows every figure to one project, so project pages can
        show their own measured throughput instead of the global number.
        """
        with self._lock:
            jobs = [job for job in self._jobs.values()
                    if project_id is None or job.project_id == project_id]
        counts = {status: 0 for status in
                  ("queued", "running", "paused", "completed", "failed", "cancelled")}
        completed_media = 0.0
        completed_work = 0.0
        total_media = 0.0
        total_work = 0.0
        pending_estimate = 0.0
        speeds: List[float] = []
        for job in jobs:
            counts[job.status] = counts.get(job.status, 0) + 1
            total_media += job.media_s
            total_work += job.work_s
            if job.status in PENDING_STATUSES:
                pending_estimate += job.estimate_s
            if job.status == "completed":
                completed_media += job.media_s
                completed_work += job.work_s
                if job.speed_x:
                    speeds.append(job.speed_x)
        speed_x = round(completed_media / completed_work, 2) if completed_work > 0.05 else None
        eta_s = None
        if speed_x and speed_x > 0 and pending_estimate > 0:
            eta_s = round(pending_estimate / speed_x, 1)
        return {
            "counts": counts,
            "total": len(jobs),
            "pending": counts.get("queued", 0) + counts.get("paused", 0),
            "completed_media_s": round(completed_media, 2),
            "completed_work_s": round(completed_work, 2),
            "total_media_s": round(total_media, 2),
            "total_work_s": round(total_work, 2),
            # Measured: source seconds per wall-clock second for *completed*
            # work only. None until a job has really finished some media.
            "speed_x": speed_x,
            "speed_samples": len(speeds),
            "fastest_x": max(speeds) if speeds else None,
            "slowest_x": min(speeds) if speeds else None,
            # Estimate, and labelled as one: pending source seconds divided by
            # the measured speed above. Never used as a "result".
            "pending_media_s": round(pending_estimate, 2),
            "eta_s": eta_s,
        }

    # --------------------------------------------------------------- enqueue
    def enqueue(self, job_type: str, project_id: str,
                params: Optional[Dict[str, Any]] = None,
                message: str = "Queued",
                category: Optional[str] = None,
                priority: Optional[int] = None) -> Dict[str, Any]:
        if job_type not in QUEUEABLE_TYPES:
            raise InvalidParamsError(
                f"type must be one of {sorted(QUEUEABLE_TYPES)}")
        if not project_id:
            raise InvalidParamsError("project_id is required")
        if params is not None and not isinstance(params, dict):
            raise InvalidParamsError("params must be an object")
        if self._project_validator is not None:
            # Rejects unknown projects now rather than failing every dispatch.
            self._project_validator(project_id)
        with self._lock:
            job = Job(
                f"q-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}",
                job_type, project_id, message, origin="queue",
                category=str(category or JOB_CATEGORIES.get(job_type) or ""))
            job.params = dict(params or {})
            job.estimate_s = max(0.0, float(job.params.get("media_seconds") or 0.0))
            if priority is None:
                job.priority = self._priority_counter
                self._priority_counter += 1
            else:
                # Explicit priority is honoured, but never below anything that
                # is already queued unless the caller really asked for it.
                job.priority = int(priority)
            job._emit_cb = lambda: self._on_job_update(job)
            self._jobs[job.id] = job
            self._seq[job.id] = self._store.next_seq()
            try:
                self._store.insert(job, self._seq[job.id])
            except Exception as exc:  # pragma: no cover - disk failure
                self._jobs.pop(job.id, None)
                raise EngineError(f"Could not persist queue job: {exc}",
                                  code="STORAGE_ERROR") from exc
        self._wake.set()
        self._emit_job(job)
        self._emit_queue()
        return job.to_dict()

    # ---------------------------------------------------------------- control
    def pause(self, job_id: str) -> Dict[str, Any]:
        job = self._job(job_id)
        with self._lock:
            if job.status == "queued":
                job.update(status="paused", message="Paused")
            elif job.status == "running":
                # The runner stops at its next cooperative check point.
                job.request_pause()
                job.update(message="Pausing…")
            else:
                raise EngineError(
                    f"A {job.status} job cannot be paused", code="JOB_NOT_PAUSABLE")
            self._save(job)
        self._emit_queue()
        return job.to_dict()

    def resume(self, job_id: str) -> Dict[str, Any]:
        job = self._job(job_id)
        with self._lock:
            if job.status != "paused":
                raise EngineError(
                    f"A {job.status} job is not paused", code="JOB_NOT_PAUSED")
            job.clear_pause()
            job.cancel_event.clear()
            job.update(status="queued", message="Queued")
            self._save(job)
        self._wake.set()
        self._emit_job(job)
        self._emit_queue()
        return job.to_dict()

    def cancel(self, job_id: str) -> Dict[str, Any]:
        job = self._job(job_id)
        with self._lock:
            if job.status == "running":
                job.cancel_event.set()
                job.update(message="Cancelling…")
            elif job.status in PENDING_STATUSES:
                job.cancel_event.set()
                job.update(status="cancelled", message="Cancelled before start")
                job.finished_at = _now_iso()
            else:
                raise EngineError(
                    f"A {job.status} job cannot be cancelled",
                    code="JOB_NOT_CANCELLABLE")
            self._save(job)
        self._emit_job(job)
        self._emit_queue()
        return job.to_dict()

    def retry(self, job_id: str) -> Dict[str, Any]:
        """Re-queue a failed or cancelled job; attempts and timings are kept."""
        job = self._job(job_id)
        with self._lock:
            if job.status not in ("failed", "cancelled"):
                raise EngineError(
                    f"A {job.status} job cannot be retried",
                    code="JOB_NOT_RETRYABLE")
            job.cancel_event.clear()
            job.clear_pause()
            job.error = None
            job.error_code = None
            job.result = {}
            job.progress_pct = 0.0
            job.finished_at = None
            job.update(status="queued", message="Queued for retry")
            self._save(job)
        self._wake.set()
        self._emit_job(job)
        self._emit_queue()
        return job.to_dict()

    def reorder(self, job_id: str, position: int) -> List[Dict[str, Any]]:
        """Move a pending job to `position` (0 = next to run)."""
        job = self._job(job_id)
        with self._lock:
            pending = self._pending()
            if job not in pending:
                raise EngineError(
                    f"A {job.status} job cannot be reordered",
                    code="JOB_NOT_REORDERABLE")
            pending.remove(job)
            target = max(0, min(int(position), len(pending)))
            pending.insert(target, job)
            for index, item in enumerate(pending):
                item.priority = index
                self._store.save(item)
            if pending:
                # The user asked for this project's work next; make it the
                # least-recently-served project without breaking fairness for
                # everyone else.
                floor = min(self._served.values() or [0])
                self._served[job.project_id] = floor - 1
        self._wake.set()
        self._emit_queue()
        return [item.to_dict() for item in pending]

    def set_paused(self, paused: bool) -> Dict[str, Any]:
        """Pause/resume the whole queue: no further job is dispatched.

        A job that is already running is left to finish; pausing the queue is
        about not starting the *next* unit of work.
        """
        self._queue_paused = bool(paused)
        self._store.set_flag("queue_paused", "1" if paused else "0")
        if not paused:
            self._wake.set()
        self._emit_queue()
        return {"queue_paused": self._queue_paused, "running_id": self.running_id()}

    def clear(self, statuses: Optional[List[str]] = None) -> Dict[str, Any]:
        """Delete finished jobs. Pending and running jobs are never removed."""
        targets = list(statuses or TERMINAL_STATUSES)
        for status in targets:
            if status not in TERMINAL_STATUSES:
                raise InvalidParamsError(
                    f"statuses must be a subset of {sorted(TERMINAL_STATUSES)}")
        with self._lock:
            removable = [job.id for job in self._jobs.values()
                         if job.status in targets]
            removed = self._store.delete(removable)
            for job_id in removable:
                self._jobs.pop(job_id, None)
                self._seq.pop(job_id, None)
        self._emit_queue()
        return {"removed": removed, "statuses": targets}

    # ----------------------------------------------------------------- worker
    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            job = None
            try:
                job = self._claim()
            except Exception:  # pragma: no cover - defensive
                LOGGER.exception("Queue worker failed to claim a job")
            if job is None:
                self._wake.wait(0.25)
                self._wake.clear()
                continue
            try:
                self._run_job(job)
            except Exception:  # pragma: no cover - _run_job handles its own
                LOGGER.exception("Queue worker crashed outside job handling")

    def _claim(self) -> Optional[Job]:
        """Take the next queued job, unless the queue or the machine is busy."""
        if self._queue_paused or self._stop.is_set():
            return None
        try:
            if self._busy_check():
                return None  # an interactive job owns the machine
        except Exception:  # pragma: no cover - defensive
            LOGGER.exception("Queue busy check failed")
            return None
        with self._lock:
            job = self._next_queued()
            if job is None:
                return None
            job.status = "running"
            job.attempts += 1
            job.started_at = _now_iso()
            job.finished_at = None
            job.progress_pct = 0.0
            self._serve_counter += 1
            self._served[job.project_id] = self._serve_counter
            job.update(message=job.message if job.attempts > 1 else "Starting…")
            self._store.save(job)
            self._emit_job(job)
            self._emit_queue()
            return job
        return None

    def _next_queued(self) -> Optional[Job]:
        """Pick the next queued job with fair, project-aware scheduling.

        Jobs stay ordered by priority inside a project, but projects take
        turns: the project that was served least recently dispatches next. A
        batch of twenty renders for project A can no longer run ahead of a
        single job for project B. The heavy-job guard is untouched - this only
        decides *which* job runs, never how many run at once.
        """
        pending = [job for job in self._pending() if job.status == "queued"]
        if not pending:
            return None
        groups: Dict[str, List[Job]] = {}
        for job in pending:
            groups.setdefault(job.project_id, []).append(job)
        ordered = sorted(
            groups.items(),
            key=lambda item: (self._served.get(item[0], -1),
                              item[1][0].priority))
        return ordered[0][1][0]

    def _run_job(self, job: Job) -> None:
        started = time.perf_counter()
        try:
            # Resolution happens here, at dispatch: a project/clip that no
            # longer exists fails THIS job only.
            try:
                runner, media_s = self._runner_factory(
                    job.type, job.project_id, job.params)
            except EngineError as exc:
                LOGGER.warning("Queued job %s could not be resolved: %s", job.id, exc)
                self._fail(job, exc)
                return
            except Exception as exc:  # unexpected: isolate it, keep the queue alive
                LOGGER.exception("Queued job %s crashed while resolving", job.id)
                self._fail(job, EngineError(f"{exc.__class__.__name__}: {exc}",
                                            code="INTERNAL_ERROR"))
                return

            try:
                result = runner(job) or {}
                if job.cancel_event.is_set():
                    self._finish(job, "cancelled", "Cancelled")
                elif job.pause_event.is_set():
                    job.clear_pause()
                    self._finish(job, "paused", "Paused")
                else:
                    self._complete(job, result, media_s)
            except JobPaused:
                job.clear_pause()
                self._finish(job, "paused", "Paused")
            except JobCancelled:
                self._finish(job, "cancelled", "Cancelled")
            except EngineError as exc:
                LOGGER.warning("Queued job %s failed: %s", job.id, exc)
                self._fail(job, exc)
            except Exception as exc:  # unexpected: isolate it, keep the queue alive
                LOGGER.exception("Queued job %s crashed", job.id)
                self._fail(job, EngineError(f"{exc.__class__.__name__}: {exc}",
                                            code="INTERNAL_ERROR"))
        finally:
            # The terminal state is published ONCE, after the measured work
            # time is on the job - so a client that sees "completed" also sees
            # the real throughput of that job.
            job.work_s += time.perf_counter() - started
            self._save(job)
            self._emit_job(job)
            self._emit_queue()

    # ----------------------------------------------------- outcome recording
    def _complete(self, job: Job, result: Dict[str, Any], media_s: float) -> None:
        job.media_s = float(result.get("media_seconds") or media_s or 0.0)
        job.result = result
        job.finished_at = _now_iso()
        job.status = "completed"
        job.progress_pct = 100.0
        job.message = str(result.get("message") or "Completed")

    def _finish(self, job: Job, status: str, message: str,
                progress: Optional[float] = None) -> None:
        job.finished_at = _now_iso()
        job.status = status
        job.message = message
        if progress is not None:
            job.progress_pct = max(0.0, min(100.0, float(progress)))

    def _fail(self, job: Job, exc: EngineError) -> None:
        job.finished_at = _now_iso()
        job.error = str(exc)
        job.error_code = getattr(exc, "code", "INTERNAL_ERROR")
        job.status = "failed"
        job.message = str(exc)

    # --------------------------------------------------------------- internals
    def _pending(self) -> List[Job]:
        """Pending jobs in run order."""
        return sorted((job for job in self._jobs.values()
                       if job.status in PENDING_STATUSES),
                      key=lambda j: (j.priority, self._seq.get(j.id, 0)))

    def _ordered(self) -> List[Job]:
        """Running first, then pending in run order, then finished newest first."""
        running = sorted((j for j in self._jobs.values() if j.status == "running"),
                         key=lambda j: self._seq.get(j.id, 0))
        finished = sorted((j for j in self._jobs.values()
                           if j.status in TERMINAL_STATUSES),
                          key=lambda j: (j.finished_at or j.created_at or ""),
                          reverse=True)
        return running + self._pending() + finished

    def _job(self, job_id: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None:
            raise EngineError(f"Unknown queue job: {job_id}", code="NOT_FOUND")
        return job

    def _save(self, job: Job) -> None:
        try:
            self._store.save(job)
        except Exception:  # pragma: no cover - disk failure must not kill a job
            LOGGER.exception("Could not persist queue job %s", job.id)

    def _on_job_update(self, job: Job) -> None:
        """Progress callback installed on every queued Job."""
        self._save(job)
        self._emit_job(job)

    def _emit_job(self, job: Job) -> None:
        self._emit("job.update", job.to_dict())

    def _emit_queue(self) -> None:
        self._emit("queue.update", {
            "queue_paused": self._queue_paused,
            "running_id": self.running_id(),
            "stats": self.stats(),
        })

    def _emit(self, name: str, data: Dict[str, Any]) -> None:
        sink = self._event_sink
        if sink is not None:
            try:
                sink(name, data)
            except Exception:  # pragma: no cover - event failure must not kill jobs
                LOGGER.exception("Failed to emit %s", name)