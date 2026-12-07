"""Milestone B tests: metadata, thumbnails, scheduling, recovery, integration.

Sandbox only (127.0.0.1); no Google endpoint is contacted. Every test drives the
real services through the RPC handlers, so the wiring is what is under test.
"""
from __future__ import annotations

import http.server
import io
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone

from core.errors import EngineError, InvalidParamsError
from engine import (
    EngineContext,
    h_publish_cancel,
    h_publish_get,
    h_publish_list,
    h_publish_poll,
    h_publish_retry,
    h_publish_thumbnail,
    h_publish_validate,
    h_youtube_publish_start,
)
from services.youtube_service import YoutubeService

VIDEO_ID = "vid-milestone-b"
CHANNEL_ID = "chan-b"
CHANNEL_TITLE = "Test Channel"


def make_png(width: int = 1280, height: int = 720) -> bytes:
    """A header-only PNG: enough for format/dimension validation."""
    header = b"\x89PNG\r\n\x1a\n"
    ihdr = (width.to_bytes(4, "big") + height.to_bytes(4, "big")
            + b"\x08\x02\x00\x00\x00")
    return header + len(ihdr).to_bytes(4, "big") + b"IHDR" + ihdr + b"\x00" * 64


def make_jpeg(width: int = 640, height: int = 360) -> bytes:
    sof = (b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08"
           + height.to_bytes(2, "big") + width.to_bytes(2, "big")
           + b"\x03\x01\x11\x00\x02\x11\x01\x03\x11\x01")
    return b"\xff\xd8" + b"\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF\x00" + \
        b"\x00" * 9 + sof + b"\xff\xd9"


class Sandbox(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    uploaded = 0
    thumb_uploads = []
    thumb_status = 200
    privacy = "private"
    publish_at = ""
    session_completed = True

    def _json(self, status: int, payload: dict, extra=None):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = self.rfile.read(length)
        if "/token" in self.path:
            return self._json(200, {"access_token": "at", "expires_in": 3600,
                                    "refresh_token": "rt", "token_type": "Bearer"})
        if "/thumbnails" in self.path:
            Sandbox.thumb_uploads.append((self.path, payload))
            if Sandbox.thumb_status != 200:
                return self._json(Sandbox.thumb_status,
                                  {"error": {"message": "bad thumbnail"}})
            return self._json(200, {"items": []})
        if "/upload" in self.path:
            return self._json(200, {}, {
                "Location": f"http://127.0.0.1:{self.server.server_address[1]}/session/1"})
        return self._json(404, {"error": "unexpected POST"})

    def do_PUT(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        chunk = self.rfile.read(length)
        if "/session" in self.path:
            if not Sandbox.session_completed:
                return self._json(308, {}, {
                    "Range": f"bytes=0-{max(0, length - 1)}/{length}"})
            Sandbox.uploaded += len(chunk)
            return self._json(200, {"id": VIDEO_ID})
        return self._json(404, {"error": "unexpected PUT"})

    def do_GET(self):  # noqa: N802
        if "/channels" in self.path:
            return self._json(200, {"items": [{"id": CHANNEL_ID,
                                               "snippet": {"title": CHANNEL_TITLE}}]})
        if "/videos" in self.path:
            status = {"uploadStatus": "processed", "privacyStatus": Sandbox.privacy}
            if Sandbox.publish_at:
                status["publishAt"] = Sandbox.publish_at
            return self._json(200, {"items": [{
                "id": VIDEO_ID, "status": status,
                "processingDetails": {"processingStatus": "succeeded"},
            }]})
        return self._json(404, {"error": "unexpected GET"})

    def log_message(self, *args, **kwargs):
        pass


class PublishingMilestoneBTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Sandbox)
        Sandbox.uploaded = 0
        Sandbox.thumb_uploads = []
        Sandbox.thumb_status = 200
        Sandbox.privacy = "private"
        Sandbox.publish_at = ""
        Sandbox.session_completed = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self._stop)
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.env = {
            "NCLIP_TEST_YT_TOKEN_URL": f"{base}/token",
            "NCLIP_TEST_YT_UPLOAD_URL": f"{base}/upload",
            "NCLIP_TEST_YT_THUMB_URL": f"{base}/thumbnails/set",
            "NCLIP_TEST_YT_CHANNEL_URL": f"{base}/channels",
            "NCLIP_TEST_YT_VIDEO_URL": f"{base}/videos",
        }
        for key, value in self.env.items():
            self.addCleanup(self._restore_env, key, os.environ.get(key))
            os.environ[key] = value
        self.ctx = EngineContext(self.tmp.name)
        self.addCleanup(self.ctx.close)
        self.ctx.secrets.save({"refresh_token": "rt"})
        self.project = self.ctx.projects.create("Milestone B")["id"]
        self.render_id = "r-b-1"
        self.path = os.path.join(self.tmp.name, "output", self.project, "clip.mp4")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "wb") as handle:
            handle.write(b"\0" * (700 * 1024))
        self.render = {"id": self.render_id, "status": "completed",
                       "origin": "clip", "output": {"path": self.path},
                       "clip": {"id": self.render_id}}
        original_get = self.ctx.render.get_render
        original_list = self.ctx.render.list_renders
        self.ctx.render.get_render = lambda *a, **k: dict(self.render)
        self.ctx.render.list_renders = lambda *a, **k: [dict(self.render)]
        self.addCleanup(setattr, self.ctx.render, "get_render", original_get)
        self.addCleanup(setattr, self.ctx.render, "list_renders", original_list)

    def _restore_env(self, key, old):
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()

    def _approve(self):
        self.ctx.reviews.decide(self.project, "clip", self.render_id,
                                "approved", "tester")

    def _thumb(self, width=1280, height=720, name="thumb.png") -> str:
        directory = os.path.join(self.tmp.name, "sources", self.project)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, name)
        with open(path, "wb") as handle:
            handle.write(make_png(width, height))
        return path

    def _publish(self, **params):
        payload = {"project_id": self.project, "render_id": self.render_id,
                   "metadata": {"title": "T", "categoryId": "22"}}
        payload.update(params)
        return h_youtube_publish_start(payload, self.ctx)

    def _drain(self, job_id, timeout=20.0):
        import time
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.ctx.jobs.get(job_id)
            if job["status"] in ("completed", "failed", "cancelled"):
                return job
            time.sleep(0.05)
        self.fail("publish job never finished")

    # ------------------------------------------------------------ metadata
    def test_metadata_rejects_angle_brackets_and_long_tags(self):
        with self.assertRaises(InvalidParamsError):
            YoutubeService._validate_metadata({"title": "a < b"})
        with self.assertRaises(InvalidParamsError):
            YoutubeService._validate_metadata({
                "title": "t", "tags": ["x" * 100] * 30})

    def test_metadata_accepts_language_and_reports_missing_category(self):
        meta = YoutubeService._validate_metadata({
            "title": "T", "defaultLanguage": "en-US"})
        self.assertEqual(meta["snippet"]["defaultLanguage"], "en-US")
        self.assertTrue(any("category" in w for w in meta["warnings"]))
        with self.assertRaises(InvalidParamsError):
            YoutubeService._validate_metadata(
                {"title": "T", "defaultLanguage": "not a tag"})

    def test_schedule_requires_a_timezone_and_forces_private(self):
        future = (datetime.now(timezone.utc) + timedelta(hours=3))
        meta = YoutubeService._validate_metadata({
            "title": "T", "privacyStatus": "public",
            "publishAt": future.isoformat()})
        self.assertEqual(meta["status"]["privacyStatus"], "private")
        self.assertTrue(meta["publish_at"].endswith("Z"))
        with self.assertRaises(InvalidParamsError):
            YoutubeService._validate_metadata(
                {"title": "T", "publishAt": "2030-01-01T10:00:00"})
        with self.assertRaises(InvalidParamsError):
            YoutubeService._validate_metadata(
                {"title": "T", "publishAt": "2020-01-01T10:00:00Z"})

    def test_playlist_is_recorded_but_reported_unsupported(self):
        meta = YoutubeService._validate_metadata(
            {"title": "T", "playlistId": "PL123"})
        self.assertEqual(meta["playlist_id"], "PL123")
        self.assertTrue(meta["unsupported"])
        self.assertNotIn("playlistId", meta["snippet"])

    # ----------------------------------------------------------- thumbnails
    def test_thumbnail_validation_reads_real_dimensions(self):
        path = self._thumb(640, 360, "ok.png")
        info = YoutubeService.validate_thumbnail(path)
        self.assertEqual((info["width"], info["height"]), (640, 360))
        jpeg = os.path.join(self.tmp.name, "ok.jpg")
        with open(jpeg, "wb") as handle:
            handle.write(make_jpeg())
        self.assertEqual(YoutubeService.validate_thumbnail(jpeg)["mime"],
                         "image/jpeg")
        with self.assertRaises(InvalidParamsError):
            YoutubeService.validate_thumbnail(self._thumb(320, 180, "tiny.png"))
        bogus = os.path.join(self.tmp.name, "bogus.png")
        with open(bogus, "wb") as handle:
            handle.write(b"not an image")
        with self.assertRaises(InvalidParamsError):
            YoutubeService.validate_thumbnail(bogus)

    def test_thumbnail_uploads_after_the_video_and_can_fail_independently(self):
        self._approve()
        thumb = self._thumb()
        asset = self.ctx.assets.register(self.project, thumb, "thumbnail")
        Sandbox.thumb_status = 500
        started = self._publish(thumbnail_asset_id=asset["id"])
        self._drain(started["job"]["id"])
        record = h_publish_get({"project_id": self.project,
                                "publication_id": started["publication_id"]},
                               self.ctx)
        self.assertEqual(record["state"], "PROCESSING")
        self.assertEqual(record["thumbnail_state"], "failed")
        self.assertTrue(record["video_id"])
        self.assertEqual(record["thumbnail_asset_id"], asset["id"])

        # Web UI can retry just the thumbnail; the video is untouched.
        Sandbox.thumb_status = 200
        uploads_before = Sandbox.uploaded
        retried = h_publish_thumbnail({
            "project_id": self.project,
            "publication_id": record["id"]}, self.ctx)
        self.assertEqual(retried["publication"]["thumbnail_state"], "uploaded")
        self.assertEqual(Sandbox.uploaded, uploads_before,
                         "thumbnail retry re-uploaded the video")

    # ------------------------------------------------------------ scheduling
    def test_future_schedule_is_scheduled_not_published(self):
        self._approve()
        future = datetime.now(timezone.utc) + timedelta(days=1)
        started = self._publish(metadata={
            "title": "S", "categoryId": "22",
            "publishAt": future.isoformat()})
        self._drain(started["job"]["id"])
        Sandbox.publish_at = future.isoformat().replace("+00:00", "Z")
        record = h_publish_poll({"project_id": self.project,
                                 "publication_id": started["publication_id"],
                                 "timeout_s": 5}, self.ctx)
        self.assertEqual(record["state"], "SCHEDULED")
        self.assertTrue(record["publish_at"])
        self.assertIsNone(record["published_at"])

        # Once the moment passes and YouTube agrees, it becomes PUBLISHED.
        Sandbox.publish_at = (datetime.now(timezone.utc)
                              - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        published = h_publish_poll({"project_id": self.project,
                                    "publication_id": started["publication_id"],
                                    "timeout_s": 5}, self.ctx)
        self.assertEqual(published["state"], "PUBLISHED")
        self.assertTrue(published["published_at"])

    # -------------------------------------------------------------- approval
    def test_unapproved_outputs_are_refused_by_default(self):
        with self.assertRaises(EngineError) as caught:
            self._publish()
        self.assertEqual(caught.exception.code, "PUBLICATION_NOT_APPROVED")
        self.assertEqual(Sandbox.uploaded, 0)

        allowed = self._publish(confirm_unapproved=True)
        self._drain(allowed["job"]["id"])
        record = h_publish_get({"project_id": self.project,
                                "publication_id": allowed["publication_id"]},
                               self.ctx)
        self.assertEqual(record["review_status"], "pending")
        self.assertTrue(record["video_id"])

    def test_validate_reports_blockers_without_uploading(self):
        report = h_publish_validate({
            "project_id": self.project, "render_id": self.render_id,
            "metadata": {"title": "T", "categoryId": "22"}}, self.ctx)
        self.assertFalse(report["approved"])
        self.assertFalse(report["can_publish"])
        self.assertTrue(any("approved" in b for b in report["blockers"]))
        self._approve()
        report = h_publish_validate({
            "project_id": self.project, "render_id": self.render_id,
            "metadata": {"title": "T", "categoryId": "22"}}, self.ctx)
        self.assertTrue(report["can_publish"], report["blockers"])

    # ------------------------------------------------- integration + assets
    def test_publication_is_linked_to_the_project_asset(self):
        self._approve()
        started = self._publish()
        self._drain(started["job"]["id"])
        record = h_publish_get({"project_id": self.project,
                                "publication_id": started["publication_id"]},
                               self.ctx)
        assets = self.ctx.assets.list(self.project)["assets"]
        ids = {asset["id"] for asset in assets}
        self.assertIn(record["asset_id"], ids)
        self.assertEqual(record["project_id"], self.project)
        self.assertEqual(record["render_id"], self.render_id)
        self.assertEqual(record["channel_id"], CHANNEL_ID)
        listed = h_publish_list({"project_id": self.project}, self.ctx)
        self.assertEqual(len(listed["items"]), 1)

    # --------------------------------------------------- duplicates + retry
    def test_second_publish_is_refused_without_new_bytes(self):
        self._approve()
        first = self._publish()
        self._drain(first["job"]["id"])
        before = Sandbox.uploaded
        with self.assertRaises(EngineError) as caught:
            self._publish()
        self.assertEqual(caught.exception.code, "PUBLICATION_STATE_MISMATCH")
        self.assertEqual(Sandbox.uploaded, before)

    def test_retry_reconciles_an_accepted_session_instead_of_reuploading(self):
        self._approve()
        started = self._publish()
        self._drain(started["job"]["id"])
        record = h_publish_get({"project_id": self.project,
                                "publication_id": started["publication_id"]},
                               self.ctx)
        # Simulate an upload whose acceptance was never observed.
        document = self.ctx.publications._load(self.project)
        document["items"][0]["video_id"] = None
        document["items"][0]["state"] = "RETRYING"
        document["items"][0]["session_url"] = "http://127.0.0.1:9/session/1"
        self.ctx.publications._save(self.project, document)
        before = Sandbox.uploaded

        original = self.ctx.youtube.session_status
        self.ctx.youtube.session_status = lambda url, size: {
            "state": "done", "video_id": "vid-from-session"}
        self.addCleanup(setattr, self.ctx.youtube, "session_status", original)
        result = h_publish_retry({"project_id": self.project,
                                  "publication_id": record["id"]}, self.ctx)
        self.assertEqual(result["reconciled"], "already_accepted")
        self.assertEqual(result["publication"]["video_id"], "vid-from-session")
        self.assertEqual(Sandbox.uploaded, before,
                         "reconciliation must not send the file again")

    def test_retry_resumes_when_the_session_is_gone(self):
        self._approve()
        os.environ["NCLIP_TEST_YT_UPLOAD_URL"] = "http://127.0.0.1:9/upload"
        started = self._publish()
        self._drain(started["job"]["id"], timeout=40)
        record = h_publish_get({"project_id": self.project,
                                "publication_id": started["publication_id"]},
                               self.ctx)
        self.assertEqual(record["state"], "FAILED")
        os.environ["NCLIP_TEST_YT_UPLOAD_URL"] = self.env[
            "NCLIP_TEST_YT_UPLOAD_URL"]
        document = self.ctx.publications._load(self.project)
        document["items"][0]["session_url"] = ""
        self.ctx.publications._save(self.project, document)
        result = h_publish_retry({"project_id": self.project,
                                  "publication_id": record["id"]}, self.ctx)
        self.assertIn("job", result)
        self._drain(result["job"]["id"])
        final = h_publish_get({"project_id": self.project,
                               "publication_id": record["id"]}, self.ctx)
        self.assertEqual(final["id"], record["id"])
        self.assertEqual(final["state"], "PROCESSING")
        self.assertTrue(final["video_id"])

    def test_interrupted_upload_recovers_as_retrying(self):
        self._approve()
        started = self._publish()
        self._drain(started["job"]["id"])
        document = self.ctx.publications._load(self.project)
        document["items"][0]["state"] = "UPLOADING"
        self.ctx.publications._save(self.project, document)
        recovered = self.ctx.publications.recover_interrupted()
        self.assertTrue(any(item["id"] == started["publication_id"]
                            for item in recovered["recovered"]))
        record = h_publish_get({"project_id": self.project,
                                "publication_id": started["publication_id"]},
                               self.ctx)
        self.assertEqual(record["state"], "RETRYING")
        self.assertEqual(record["error"]["code"], "INTERRUPTED")

    # -------------------------------------------------------------- cancel
    def test_cancel_is_refused_after_youtube_accepted_the_video(self):
        self._approve()
        started = self._publish()
        self._drain(started["job"]["id"])
        with self.assertRaises(EngineError) as caught:
            h_publish_cancel({"project_id": self.project,
                              "publication_id": started["publication_id"]},
                             self.ctx)
        self.assertEqual(caught.exception.code, "PUBLICATION_STATE_MISMATCH")

    def test_autopost_publications_reach_the_ledger(self):
        self._approve()
        candidate = {"project_id": self.project, "render_id": self.render_id,
                     "output_path": self.path,
                     "metadata": {"title": "Auto", "categoryId": "22"}}
        job = self.ctx.autopost._start_publish(self.ctx, candidate)
        self._drain(job["id"])
        listed = h_publish_list({"project_id": self.project}, self.ctx)
        self.assertEqual(len(listed["items"]), 1)
        self.assertEqual(listed["items"][0]["origin"], "autopost")
        self.assertTrue(listed["items"][0]["video_id"])


if __name__ == "__main__":
    unittest.main()
