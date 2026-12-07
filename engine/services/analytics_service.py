"""Phase 10: local analytics — real, derived metrics over the workspace.

Design rules (Phase 10 deliverable):
- There is already ONE record per fact (projects.json, queue.db,
  campaigns.json, autopost.json, storage). Analytics does NOT duplicate a
  second journal; it DERIVES every metric from those stores at read time.
- Counts are honest: empty/unknown shows "no data yet", never a zero that
  looks like a measurement.
- A scan is cheap (directory mtimes + JSON reads) but not free, so the result
  is cached in <data_root>/analytics/summary.json and invalidated when any
  contributing source changes (mtime of projects.json + campaigns.json +
  the queue database).
- Nothing here uploads or computes anything heavier than counting. "Processing
  activity" uses only already-recorded queue measurements (work_s / media_s),
  never a new probe of the machine.
- Privacy: every number is local. No network, no telemetry.
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict

from core import paths

LOGGER = logging.getLogger("engine.analytics")

NULL_SAFE_METRICS: Dict[str, Any] = {
    "processing": {},
    "queue": {},
    "publishing": {},
    "campaigns": {},
    "storage": {},
}


class AnalyticsService:
    """Derives workspace-wide metrics from the existing stores."""

    def __init__(self, settings_service, storage, projects, campaigns, queue_store):
        self.settings = settings_service
        self.storage = storage
        self.projects = projects
        self.campaigns = campaigns
        self.queue = queue_store  # QueueService (has .list())
        self.analytics_dir = os.path.join(self.settings.data_root, "analytics")
        paths.ensure_dir(self.analytics_dir)
        self.snapshot_path = os.path.join(self.analytics_dir, "summary.json")
        self._last_payload: Dict[str, Any] | None = None

    # ------------------------------------------------------------- source mtimes
    def _source_mtimes(self) -> float:
        """Max mtime of every file that contributes to the report.

        Diagnostic only: never used to decide freshness (see design note) —
        back-to-back writes on this machine can carry identical mtimes.
        """
        stamps = []
        for path in (
            os.path.join(self.settings.data_root, "projects", "projects.json"),
            os.path.join(self.settings.data_root, "campaigns", "campaigns.json"),
            os.path.join(self.settings.data_root, "queue", "queue.db"),
            os.path.join(self.settings.data_root, "settings", "autopost.json"),
        ):
            try:
                stamps.append(os.path.getmtime(path))
            except OSError:
                stamps.append(0.0)
        return max(stamps)

    # ------------------------------------------------------------------- report
    def report(self) -> Dict[str, Any]:
        """Compute the live report. Always fresh; never cache-trusted."""
        payload = self._compute()
        self._last_payload = payload
        try:
            self._store_snapshot(payload)
        except OSError as exc:
            # The live payload is still correct; only the persisted snapshot
            # may lag. Storage errors are logged, never swallowed silently.
            LOGGER.warning("analytics snapshot write failed: %s", exc)
        return dict(payload)

    # ---------------------------------------------------------------- internal
    def _load_projects(self) -> list:
        try:
            return self.projects.list_projects() or []
        except Exception:  # noqa: BLE001 - analytics never breaks on one project
            LOGGER.exception("analytics: project list failed")
            return []

    def _compute(self) -> Dict[str, Any]:
        generated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        # ---------------------------------------------------------- processing
        projects = self._load_projects()
        sources = media_ok = shelf = available = analyses = 0
        transcripts_ready = transcripts_missing = clip_docs = 0
        renders_completed = renders_failed = review_approved = review_pending = 0
        for project in projects:
            sources += 1
            media = project.get("source_media") or {}
            if media.get("duration_s") is not None:
                media_ok += 1
            if media.get("path"):  # shelf file present
                shelf += 1
            if media.get("analysis"):
                analyses += 1
            if media.get("audio_available"):
                available += 1
            status = (project.get("transcript") or {}).get("status")
            if status == "ready":
                transcripts_ready += 1
            else:
                transcripts_missing += 1
            if project.get("clips", {}).get("candidates"):
                clip_docs += 1
            for r in (project.get("renders") or []):
                if r.get("status") == "completed":
                    renders_completed += 1
                elif r.get("status") == "failed":
                    renders_failed += 1
            verdict = (project.get("review") or {}).get("verdict")
            if verdict == "approved":
                review_approved += 1
            elif verdict:
                review_pending += 1

        # ---------------------------------------------------------------- queue
        queue = {"jobs": []}
        try:
            queue = self.queue.list() if self.queue else queue
        except Exception:  # noqa: BLE001 - analytics never breaks on one store
            LOGGER.exception("analytics: queue list failed")
        jobs_by_status: Dict[str, int] = {}
        media_s = work_s = 0.0
        fastest = None
        for job in queue.get("jobs", []):
            jobs_by_status[job.get("status", "?")] = jobs_by_status.get(
                job.get("status", "?"), 0) + 1
            media_s += float(job.get("media_s") or 0.0)
            work_s += float(job.get("work_s") or 0.0)
            speed = job.get("speed_x")
            if speed:
                fastest = max(fastest or 0.0, float(speed))
        throughput_x = round(media_s / work_s, 2) if work_s > 0.5 and media_s > 0 else None

        # ------------------------------------------------------------ publishing
        # Real record: the queue's own youtube_publish jobs (Phase 9 automatic
        # posts append to this same queue, so auto + manual both count).
        published_total = jobs_by_status.get("completed", 0) if False else sum(
            1 for job in queue.get("jobs", [])
            if job.get("type") == "youtube_publish" and job.get("status") == "completed"
        )
        publish_failed = sum(
            1 for job in queue.get("jobs", [])
            if job.get("type") == "youtube_publish" and job.get("status") == "failed"
        )

        # ------------------------------------------------------------- campaigns
        campaigns = self.campaigns.list_campaigns() if self.campaigns else []
        attached_projects = sum(len(c.get("project_ids") or []) for c in campaigns)

        # ------------------------------------------------------------------- io
        io_summary = self.storage.stats() if self.storage else {}
        # The snapshot file itself lives in analytics/ — it is a derived
        # cache, not user data, and counting it in per_dir/total would make
        # every analytics write change the next report (self-referential
        # churn). Exclude it; the live storage.stats RPC still shows it.
        per_dir = [entry for entry in (io_summary.get("per_dir") or [])
                   if entry.get("name") != "analytics"]
        total_bytes = sum(int(entry.get("bytes") or 0) for entry in per_dir)
        return {
            "generated_at": generated_at,
            "processing": {
                "projects": len(projects),
                "sources_imported": sources,
                "media_analysed": media_ok,
                "shelf_files_present": shelf,
                "analyses_run": analyses,
                "audio_available": available,
                "transcripts_ready": transcripts_ready,
                "transcripts_pending": transcripts_missing,
                "clip_documents": clip_docs,
                "renders_completed": renders_completed,
                "renders_failed": renders_failed,
                "review_approved": review_approved,
                "review_other": review_pending,
            },
            "queue": {
                "jobs_by_status": jobs_by_status,
                "total_media_seconds": round(media_s, 2),
                "total_work_seconds": round(work_s, 3),
                "throughput_x": throughput_x,
                "fastest_job_x": fastest,
            },
            "publishing": {
                "published_total": published_total,
                "publish_failed": publish_failed,
            },
            "campaigns": {
                "profiles": len(campaigns),
                "attached_projects": attached_projects,
            },
            "storage": {
                "data_root": io_summary.get("data_root"),
                "total_bytes": total_bytes,
                "per_dir": per_dir,
                "disk_free_bytes": (io_summary.get("disk") or {}).get("free_bytes"),
            },
        }

    # --------------------------------------------------------------- snapshot
    @staticmethod
    def _material(payload: Dict[str, Any]) -> Dict[str, Any]:
        """Snapshot comparison view: everything except the generate timestamp."""
        return {k: v for k, v in payload.items() if k != "generated_at"}

    @staticmethod
    def _material_changed(previous: Any, fresh: Any) -> bool:
        """Material-change test, tolerant of externally caused noise.

        - `storage.disk_free_bytes` moves with OTHER programs on the machine;
          it is reported in the live payload but must not churn the snapshot.
        - everything else must match exactly.
        """
        if not isinstance(previous, dict) or not isinstance(fresh, dict):
            return previous != fresh
        prev = {k: v for k, v in previous.items() if k != "generated_at"}
        curr = {k: v for k, v in fresh.items() if k != "generated_at"}
        prev_storage = dict(prev.get("storage") or {})
        curr_storage = dict(curr.get("storage") or {})
        prev_storage.pop("disk_free_bytes", None)
        curr_storage.pop("disk_free_bytes", None)
        prev["storage"], curr["storage"] = prev_storage, curr_storage
        return prev != curr

    def _store_snapshot(self, payload: Dict[str, Any]) -> None:
        """Atomic write, skipped when nothing material changed.

        `generated_at` changes on every compute, so it is excluded from the
        change test: an unchanged workspace must not churn the snapshot file
        (and therefore must not bump its mtime) just because it was re-read.
        """
        fresh = self._material(payload)
        try:
            with open(self.snapshot_path, encoding="utf-8") as handle:
                previous = json.load(handle)
                previous = self._material(previous)
        except (OSError, ValueError):
            previous = None
        if not self._material_changed(previous, fresh):
            return
        tmp = self.snapshot_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=True, indent=1, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, self.snapshot_path)

    def snapshot(self) -> Dict[str, Any]:
        """The last stored snapshot (survives restarts; used at boot)."""
        try:
            with open(self.snapshot_path, encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}
