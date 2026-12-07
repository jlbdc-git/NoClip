"""Milestone E tests: real-shaped API parsing, snapshots, idempotency, insights."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.parse
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from services.creator_analytics_service import CreatorAnalyticsService
from services.projects_service import ProjectsService
from services.research_service import ResearchService
from services.secrets_service import SecretsService
from services.settings_service import SettingsService
from services.storage_service import StorageService
from services.youtube_service import YoutubeService


class FakeJob:
    def __init__(self):
        self.id = "job-analytics"
        self.updates = []

    def update(self, **kwargs):
        self.updates.append(kwargs)


class FakeJobs:
    def __init__(self):
        self.calls = []

    def start_background(self, job_type, project_id, runner, message="",
                         category="research"):
        self.calls.append((job_type, project_id, message, category))
        return {"id": "bg-1", "type": job_type, "status": "queued"}


class _ApiHandler(BaseHTTPRequestHandler):
    server_version = "NoClipAnalyticsTest/1.0"

    def log_message(self, *_args):
        pass

    def _send(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if self.path.startswith("/token"):
            self._send(200, {"access_token": "read-at", "expires_in": 3600,
                             "token_type": "Bearer"})
            return
        self._send(404, {"error": "not found"})

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        test = self.server.test_case
        test.requests.append((parsed.path, query))
        if parsed.path == "/channels":
            if test.channel_status != 200:
                self._send(test.channel_status, {
                    "error": {"message": "quota", "errors": [
                        {"reason": "quotaExceeded"}]}})
                return
            self._send(200, {"items": [{
                "id": "UC-test",
                "snippet": {"title": "Test Channel",
                            "thumbnails": {"default": {
                                "url": "https://img.example/channel.jpg"}}},
                "statistics": {"viewCount": "9999", "subscriberCount": "321",
                               "videoCount": "7"},
            }]})
            return
        if parsed.path == "/videos":
            ids = (query.get("id") or [""])[0].split(",")
            items = []
            for video_id in ids:
                if video_id in test.missing_videos:
                    continue
                items.append({
                    "id": video_id,
                    "snippet": {"title": f"Video {video_id}",
                                "publishedAt": "2026-10-01T10:00:00Z",
                                "channelId": "UC-test",
                                "channelTitle": "Test Channel"},
                    "status": {"privacyStatus": "public",
                               "uploadStatus": "processed"},
                    "statistics": {"viewCount": "1200", "likeCount": "34",
                                   "commentCount": "5"},
                })
            self._send(200, {"items": items})
            return
        if parsed.path == "/analytics":
            metrics = (query.get("metrics") or [""])[0].split(",")
            dimensions = (query.get("dimensions") or [""])[0]
            start = date.fromisoformat(query["startDate"][0])
            end = date.fromisoformat(query["endDate"][0])
            test.analytics_requests.append({
                "metrics": metrics, "dimensions": dimensions,
                "start": start.isoformat(), "end": end.isoformat(),
                "filters": (query.get("filters") or [""])[0],
            })
            if any(metric in test.rejected_metrics for metric in metrics):
                self._send(400, {"error": {"message": "Unknown metric",
                                           "errors": [{"reason": "badRequest"}]}})
                return
            headers = [{"name": "day", "dataType": "STRING"}]
            if dimensions == "day,video":
                headers.append({"name": "video", "dataType": "STRING"})
            if dimensions == "elapsedVideoTimeRatio":
                headers = [{"name": "elapsedVideoTimeRatio",
                            "dataType": "FLOAT"}]
            headers.extend({"name": metric, "dataType": "INTEGER"}
                           for metric in metrics)
            rows = []
            if dimensions == "elapsedVideoTimeRatio":
                for ratio in (0.1, 0.5, 0.9):
                    rows.append([ratio, 1.1 if ratio == 0.1 else 0.7,
                                 1.2 if ratio == 0.1 else 0.6])
                self._send(200, {"columnHeaders": headers, "rows": rows})
                return
            day = start
            index = 0
            while day <= end:
                if dimensions == "day":
                    rows.append([day.isoformat()] + [
                        10 + index if metric == "views" else 2
                        for metric in metrics])
                else:
                    for video_id in test.videos:
                        rows.append([day.isoformat(), video_id] + [
                            5 + index if metric == "views" else 1
                            for metric in metrics])
                day += timedelta(days=1)
                index += 1
            self._send(200, {"columnHeaders": headers, "rows": rows})
            return
        self._send(404, {"error": {"message": "not found"}})


class CreatorAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = SettingsService(self.tmp.name)
        self.storage = StorageService(self.settings)
        self.projects = ProjectsService(self.storage)
        self.research = ResearchService(self.storage, self.projects)
        self.secrets = SecretsService(self.settings)
        self.secrets.save({
            "client_id": "cid.apps.googleusercontent.com",
            "client_secret": "real-secret",
            "refresh_token": "rt",
            "channel_id": "UC-test",
            "channel_title": "Test Channel",
        }, scope=SecretsService.OAUTH_SCOPE)
        self.youtube = YoutubeService(self.settings, self.secrets)
        self.jobs = FakeJobs()
        self.service = CreatorAnalyticsService(
            self.settings, self.youtube, self.jobs, None, self.projects,
            self.research, None)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _ApiHandler)
        self.server.test_case = self
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._env = {}
        for key, value in {
            "NCLIP_TEST_YT_TOKEN_URL": base + "/token",
            "NCLIP_TEST_YT_CHANNEL_URL": base + "/channels",
            "NCLIP_TEST_YT_VIDEO_URL": base + "/videos",
            "NCLIP_TEST_YT_ANALYTICS_URL": base + "/analytics",
        }.items():
            self._env[key] = os.environ.get(key)
            os.environ[key] = value
        self.addCleanup(self._restore_env)
        self.videos = ["v1", "v2"]
        self.missing_videos = set()
        self.rejected_metrics = set()
        self.channel_status = 200
        self.requests = []
        self.analytics_requests = []
        project = self.projects.create("Analytics Project")
        self.project_id = project["id"]
        self._write_ledger()

    def _restore_env(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _write_ledger(self, states=None):
        states = states or {}
        directory = os.path.join(self.settings.data_root, "published",
                                 self.project_id)
        os.makedirs(directory, exist_ok=True)
        items = []
        for index, video_id in enumerate(self.videos):
            items.append({
                "id": f"pub-{index}", "video_id": video_id,
                "render_id": f"r-{index}", "channel_id": "UC-test",
                "channel_title": "Test Channel",
                "title": f"Video {video_id}",
                "state": states.get(video_id, "PUBLISHED"),
                "published_at": "2026-10-01T10:00:00Z",
                "url": f"https://youtu.be/{video_id}",
            })
        with open(os.path.join(directory, "publications.json"), "w",
                  encoding="utf-8") as handle:
            json.dump({"items": items}, handle)

    def test_sync_parses_real_shapes_and_is_idempotent(self):
        job = FakeJob()
        result = self.service.sync(job, days=30)
        self.assertEqual(result["sync"]["state"], "success")
        self.assertTrue(job.updates)
        self.assertEqual(job.updates[-1]["progress"], 100.0)
        store_path = os.path.join(self.settings.data_root, "analytics",
                                  "youtube", "analytics.json")
        with open(store_path, encoding="utf-8") as handle:
            document = json.load(handle)
        self.assertEqual(document["channel"]["id"], "UC-test")
        self.assertEqual(document["videos"]["v1"]["title"], "Video v1")
        first_count = len(document["snapshots"])
        self.assertGreaterEqual(first_count, 30)
        channel_days = [s for s in document["snapshots"].values()
                        if s["kind"] == "channel_day"]
        video_days = [s for s in document["snapshots"].values()
                      if s["kind"] == "video_day"]
        self.assertEqual(len(channel_days), 30)
        self.assertEqual(len(video_days), 60)
        self.assertTrue(any(day["metrics"].get("views", 0) >= 5
                            for day in video_days))
        self.assertIn("estimatedMinutesWatched",
                      video_days[0]["availability"])
        # A second identical collection updates the same logical snapshots.
        self.service.sync(days=30)
        with open(store_path, encoding="utf-8") as handle:
            document = json.load(handle)
        self.assertEqual(len(document["snapshots"]), first_count)

    def test_missing_video_is_marked_unavailable_and_history_kept(self):
        self.service.sync(days=7)
        store_path = os.path.join(self.settings.data_root, "analytics",
                                  "youtube", "analytics.json")
        with open(store_path, encoding="utf-8") as handle:
            before = json.load(handle)["snapshots"]
        self.missing_videos.add("v1")
        self.service.sync(days=7)
        with open(store_path, encoding="utf-8") as handle:
            document = json.load(handle)
        self.assertEqual(document["videos"]["v1"]["availability"], "unavailable")
        self.assertEqual(len([s for s in document["snapshots"].values()
                              if s.get("video_id") == "v1"
                              and s["kind"] == "video_day"]),
                         len([s for s in before.values()
                              if s.get("video_id") == "v1"
                              and s["kind"] == "video_day"]))

    def test_unsupported_metric_group_does_not_discard_views(self):
        self.rejected_metrics = {"estimatedMinutesWatched"}
        self.service.sync(days=7)
        dashboard = self.service.dashboard(7)
        overview = dashboard["overview"]
        self.assertIsNotNone(overview["channel_total"]["views"])
        self.assertIsNone(overview["channel_total"]["estimatedMinutesWatched"])
        self.assertEqual(overview["availability"]["estimatedMinutesWatched"],
                         "unsupported")

    def test_dashboard_periods_comparisons_and_insights(self):
        self.service.sync(days=60)
        dashboard = self.service.dashboard(7)
        self.assertEqual(dashboard["period"]["start"],
                         (date.today() - timedelta(days=6)).isoformat())
        self.assertEqual(dashboard["overview"]["published_videos"], 2)
        self.assertGreater(dashboard["overview"]["channel_total"]["views"], 0)
        self.assertEqual(len(dashboard["videos"]), 2)
        self.assertTrue(dashboard["videos"][0]["engagement_rate"] is not None)
        self.assertTrue(any(i["id"] == "top-views"
                            for i in dashboard["insights"]))
        self.assertTrue(dashboard["trends"])
        self.assertTrue(dashboard["projects"])
        video_views = sum(v["metrics"].get("views", 0)
                          for v in dashboard["videos"])
        project_views = sum(p["views"] for p in dashboard["projects"])
        self.assertEqual(video_views, project_views)
        # Channel aggregation comes from the separate channel-day report and
        # is not silently replaced by the linked-video total.
        self.assertEqual(dashboard["overview"]["channel_total"]["views"], 462)
        self.assertEqual(dashboard["period"]["previous_start"],
                         (date.today() - timedelta(days=13)).isoformat())

    def test_custom_range_validation(self):
        self.service.sync(days=7)
        dashboard = self.service.dashboard(
            28, (date.today() - timedelta(days=10)).isoformat(),
            date.today().isoformat())
        self.assertEqual(dashboard["period"]["label"].split(" to ")[0],
                         (date.today() - timedelta(days=10)).isoformat())
        from core.errors import InvalidParamsError
        with self.assertRaises(InvalidParamsError):
            self.service.dashboard(28, "2026-10-10", "2026-10-01")

    def test_quota_and_credential_errors_are_classified(self):
        from core.errors import EngineError
        self.channel_status = 403
        with self.assertRaises(EngineError) as raised:
            self.service.sync(days=7)
        self.assertEqual(raised.exception.code, "ANALYTICS_RATE_LIMITED")
        status = self.service.status()
        self.assertEqual(status["sync"]["state"], "failed")
        self.assertEqual(status["sync"]["last_error"]["code"],
                         "ANALYTICS_RATE_LIMITED")
        self.assertTrue(status["sync"]["next_retry_at"])

    def test_old_upload_only_scope_requires_reconnect(self):
        from core.errors import EngineError
        self.secrets.clear()
        self.secrets.save({
            "client_id": "cid.apps.googleusercontent.com",
            "client_secret": "real-secret",
            "refresh_token": "old-rt",
        }, scope="https://www.googleapis.com/auth/youtube.upload openid "
                  "email profile")
        with self.assertRaises(EngineError) as raised:
            self.service.sync(days=7)
        self.assertEqual(raised.exception.code, "ANALYTICS_AUTH_REQUIRED")
        self.assertEqual(self.service.status()["sync"]["state"],
                         "auth_required")

    def test_retention_cli_snapshot_and_unsupported(self):
        self.service.sync(days=7)
        snapshot = self.service.retention("v1", days=7, refresh=True)
        self.assertEqual(snapshot["availability"], "available")
        self.assertEqual(len(snapshot["points"]), 3)
        self.rejected_metrics = {"audienceWatchRatio"}
        unsupported = self.service.retention("v2", days=7, refresh=True)
        self.assertEqual(unsupported["availability"], "unsupported")

    def test_background_start_never_uses_heavy_job_start(self):
        result = self.service.start_sync()
        self.assertTrue(result["started"])
        self.assertEqual(self.jobs.calls[0][0], "analytics_sync")
        self.assertEqual(self.jobs.calls[0][3], "analytics")

    def test_concurrent_sync_is_rejected(self):
        from core.errors import EngineError
        self.service._sync_lock.acquire()
        self.addCleanup(self.service._sync_lock.release)
        with self.assertRaises(EngineError) as raised:
            self.service.sync(days=7)
        self.assertEqual(raised.exception.code, "ANALYTICS_ALREADY_RUNNING")

    def test_restart_marks_running_sync_interrupted_and_retryable(self):
        document = self.service._load()
        document["sync"] = {"state": "running",
                            "last_started_at": "2026-11-10T00:00:00Z"}
        self.service._save(document)
        restarted = CreatorAnalyticsService(
            self.settings, self.youtube, self.jobs, None, self.projects,
            self.research, None)
        status = restarted.status()
        self.assertEqual(status["sync"]["state"], "failed")
        self.assertEqual(status["sync"]["last_error"]["code"], "INTERRUPTED")
        self.assertTrue(status["sync"]["next_retry_at"])

    def test_archived_ledger_survives_project_deletion(self):
        live = os.path.join(self.settings.data_root, "published",
                            self.project_id)
        archive = os.path.join(self.settings.data_root, "published",
                               "_archive")
        os.makedirs(archive, exist_ok=True)
        target = os.path.join(archive, f"{self.project_id}-20261111000000.json")
        shutil.copy2(os.path.join(live, "publications.json"), target)
        with open(target, encoding="utf-8") as handle:
            document = json.load(handle)
        document["project_id"] = self.project_id
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(document, handle)
        shutil.rmtree(live)

        videos = self.service._ledger_videos()
        self.assertEqual({item["video_id"] for item in videos}, {"v1", "v2"})
        self.assertTrue(all(item["project_id"] == self.project_id
                            for item in videos))

    def test_malformed_api_numbers_are_unavailable_not_zero(self):
        # Direct parser unit test: empty strings/None are not 0.
        from services.creator_analytics_service import _num
        self.assertIsNone(_num(""))
        self.assertIsNone(_num(None))
        self.assertEqual(_num("0"), 0.0)
        self.assertIsNone(_num("not-a-number"))


if __name__ == "__main__":
    unittest.main()
