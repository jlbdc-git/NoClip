"""Phase 10 analytics tests — derived metrics are real, fresh and churn-free."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from services.analytics_service import AnalyticsService
from services.campaign_service import CampaignService
from services.projects_service import ProjectsService
from services.settings_service import SettingsService
from services.storage_service import StorageService


class _FakeQueue:
    """Stand-in for QueueService: only .list() is consumed."""

    def __init__(self, jobs):
        self._jobs = jobs

    def list(self):
        return {"jobs": self._jobs}


def _job(job_id, job_type, status, media_s=0.0, work_s=0.0, speed_x=None):
    return {
        "id": job_id, "type": job_type, "status": status,
        "media_s": media_s, "work_s": work_s, "speed_x": speed_x,
    }


class AnalyticsServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = SettingsService(self.tmp.name)
        self.storage = StorageService(self.settings)
        self.projects = ProjectsService(self.storage)
        self.campaigns = CampaignService(self.storage, self.projects)
        self.service = AnalyticsService(
            self.settings, self.storage, self.projects, self.campaigns, _FakeQueue([]),
        )

    def _path(self):
        return os.path.join(self.tmp.name, "analytics", "summary.json")

    # ------------------------------------------------------------ derivation
    def test_report_derives_counts_from_real_stores(self):
        self.projects.create("Alpha Probe")
        project = self.projects.create("Beta Probe")
        report = self.service.report()
        self.assertEqual(report["processing"]["projects"], 2)

        pid = project["id"]
        self.projects.set_source_media(pid, {
            "path": os.path.join(self.tmp.name, "a.mp4"),
            "duration_s": 12.5,
            "audio_available": True,
            "analysis": {"video": {"width": 640}},
        })
        report2 = self.service.report()
        self.assertEqual(report2["processing"]["sources_imported"], 2)
        self.assertEqual(report2["processing"]["media_analysed"], 1)
        self.assertEqual(report2["processing"]["audio_available"], 1)
        self.assertEqual(report2["processing"]["transcripts_pending"], 2)

    def test_queue_metrics_measured_only(self):
        jobs = [
            _job("j1", "render", "completed", media_s=120.0, work_s=34.6, speed_x=3.47),
            _job("j2", "transcribe", "failed"),
            _job("j3", "edit_render", "queued"),
        ]
        service = AnalyticsService(
            self.settings, self.storage, self.projects, self.campaigns, _FakeQueue(jobs),
        )
        report = service.report()
        self.assertEqual(report["queue"]["jobs_by_status"],
                         {"completed": 1, "failed": 1, "queued": 1})
        # 120 source seconds / 34.6 s of work — a measurement, not an estimate.
        self.assertEqual(report["queue"]["throughput_x"], 3.47)
        self.assertEqual(report["queue"]["fastest_job_x"], 3.47)

    def test_no_throughput_without_measured_time(self):
        jobs = [_job("j1", "render", "completed", media_s=10.0, work_s=0.0)]
        service = AnalyticsService(
            self.settings, self.storage, self.projects, self.campaigns, _FakeQueue(jobs),
        )
        self.assertIsNone(service.report()["queue"]["throughput_x"])

    def test_publishing_counts_completed_and_failed_upload_jobs(self):
        jobs = [
            _job("u1", "youtube_publish", "completed"),
            _job("u2", "youtube_publish", "failed"),
            _job("u3", "youtube_publish", "running"),
            _job("r1", "render", "completed"),
        ]
        service = AnalyticsService(
            self.settings, self.storage, self.projects, self.campaigns, _FakeQueue(jobs),
        )
        publishing = service.report()["publishing"]
        self.assertEqual(publishing["published_total"], 1)
        self.assertEqual(publishing["publish_failed"], 1)

    def test_campaigns_countattaches_real_profiles(self):
        campaign = self.campaigns.create(
            "Summer Reels", platform="tiktok",
        )
        project = self.projects.create("Campaign Probe")
        self.campaigns.attach(campaign["id"], project["id"])
        report = self.service.report()
        self.assertEqual(report["campaigns"]["profiles"], 1)
        self.assertEqual(report["campaigns"]["attached_projects"], 1)

    # -------------------------------------------------------------- snapshot
    def test_snapshot_written_once_and_not_churned_by_reads(self):
        self.projects.create("Snapshot Probe")
        self.service.report()
        path = self._path()
        self.assertTrue(os.path.isfile(path))
        first = os.path.getmtime(path)
        for _ in range(3):
            self.service.report()
        self.assertEqual(os.path.getmtime(path), first,
                         "re-reads must not rewrite the snapshot")

    def test_material_change_persists_and_generated_at_differs_from_view(self):
        self.service.report()
        path = self._path()
        before = os.path.getmtime(path)
        self.projects.create("Second Snapshot Probe")
        self.service.report()
        self.assertNotEqual(os.path.getmtime(path), before)
        stored = json.load(open(path, encoding="utf-8"))
        self.assertEqual(stored["processing"]["projects"], 1)
        self.assertIn("generated_at", stored)

    def test_snapshot_excludes_the_analytics_directory_itself(self):
        self.service.report()
        per_dir = json.load(open(self._path(), encoding="utf-8"))["storage"]["per_dir"]
        self.assertNotIn("analytics", [entry["name"] for entry in per_dir],
                         "the snapshot must not count its own writes")

    def test_snapshot_survives_restart(self):
        self.projects.create("Restart Probe")
        self.service.report()
        reloaded = AnalyticsService(
            self.settings, self.storage, self.projects, self.campaigns, _FakeQueue([]),
        )
        self.assertEqual(reloaded.snapshot()["processing"]["projects"], 1)

    # ------------------------------------------------------------ robustness
    def test_broken_queue_store_reports_empty_queue_not_crash(self):
        class _Bad:
            def list(self):  # noqa: D102
                raise RuntimeError("boom")
        service = AnalyticsService(
            self.settings, self.storage, self.projects, self.campaigns, _Bad(),
        )
        report = service.report()
        self.assertEqual(report["queue"]["jobs_by_status"], {})


if __name__ == "__main__":
    unittest.main()
