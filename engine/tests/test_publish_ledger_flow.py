"""End-to-end publishing through the real dispatcher, against a sandbox API.

This is the wiring test the ledger needed: it drives ``publish.start`` exactly
as the app does, with a local HTTP server standing in for Google, and then
checks what is on disk and what the review hub reports. It proves the chain
render -> upload -> confirmed video id -> processing -> PUBLISHED, and that a
second publish of the same render cannot create a duplicate video.
"""
from __future__ import annotations

import http.server
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from core.errors import EngineError
from engine import (
    EngineContext,
    h_publish_get,
    h_publish_list,
    h_publish_poll,
    h_publish_retry,
    h_reviewhub_list,
    h_youtube_publish_start,
    h_youtube_status,
)

VIDEO_ID = "vid-sandbox-42"
CHANNEL_ID = "chan-sandbox-7"
CHANNEL_TITLE = "Kitchen Takes"


class _Sandbox(http.server.BaseHTTPRequestHandler):
    """Minimal Google-shaped API: token, resumable upload, channels, videos."""

    received = []
    uploaded_bytes = 0

    def _json(self, status: int, payload: dict, extra: dict | None = None):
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
        _Sandbox.received.append((self.command, self.path, payload))
        if self.path.endswith("/token"):
            return self._json(200, {"access_token": "at-1", "expires_in": 3600,
                                    "refresh_token": "rt-1",
                                    "token_type": "Bearer"})
        if "/upload" in self.path:
            location = f"http://127.0.0.1:{self.server.server_address[1]}/session"
            return self._json(200, {}, {"Location": location})
        return self._json(404, {"error": "unexpected POST"})

    def do_PUT(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        chunk = self.rfile.read(length)
        _Sandbox.uploaded_bytes += len(chunk)
        if self.path.startswith("/session"):
            return self._json(200, {"id": VIDEO_ID})
        return self._json(404, {"error": "unexpected PUT"})

    def do_GET(self):  # noqa: N802
        if "/channels" in self.path:
            return self._json(200, {"items": [{"id": CHANNEL_ID,
                                               "snippet": {"title": CHANNEL_TITLE}}]})
        if "/videos" in self.path:
            return self._json(200, {"items": [{
                "id": VIDEO_ID,
                "status": {"uploadStatus": "processed"},
                "processingDetails": {"processingStatus": "succeeded"},
            }]})
        return self._json(404, {"error": "unexpected GET"})

    def log_message(self, *args, **kwargs):
        pass


class PublishFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _Sandbox)
        _Sandbox.received = []
        _Sandbox.uploaded_bytes = 0
        port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        base = f"http://127.0.0.1:{port}"
        self._env = {
            "NCLIP_TEST_YT_TOKEN_URL": f"{base}/token",
            "NCLIP_TEST_YT_UPLOAD_URL": f"{base}/upload",
            "NCLIP_TEST_YT_CHANNEL_URL": f"{base}/channels",
            "NCLIP_TEST_YT_VIDEO_URL": f"{base}/videos",
        }
        for key, value in self._env.items():
            self._old = os.environ.get(key)
            os.environ[key] = value
            self.addCleanup(self._restore_env, key, self._old)

        self.ctx = EngineContext(self.tmp.name)
        self.addCleanup(self.ctx.close)
        self.ctx.secrets.save({"refresh_token": "rt-envelope"})

        self.project_id = "p20260101000000-abc123"
        self.render_id = "r-20260101010101-c001"
        self.render_path = os.path.join(self.tmp.name, "clip.mp4")
        with open(self.render_path, "wb") as handle:
            handle.write(b"\0" * (300 * 1024))

    def _restore_env(self, key, old):
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()

    # -------------------------------------------------------------- helpers
    def _stub_render(self):
        """Point the render service at our fake output without a real render."""
        record = {"id": self.render_id, "status": "completed",
                  "output": {"path": self.render_path},
                  "clip": {"id": self.render_id}}
        patcher = mock.patch.object(self.ctx.render, "get_render",
                                    return_value=record)
        patcher.start()
        self.addCleanup(patcher.stop)
        lister = mock.patch.object(self.ctx.render, "list_renders",
                                   return_value=[record])
        lister.start()
        self.addCleanup(lister.stop)

    def _real_project(self) -> None:
        """Publish into a project that actually exists, so the hub sees it."""
        created = self.ctx.projects.create("Kitchen flow")
        self.project_id = created["id"]

    def _approve(self) -> None:
        """Publishing is gated on the canonical review verdict."""
        self.ctx.reviews.decide(self.project_id, "clip", self.render_id,
                                "approved", "test")

    def _drain(self, job_id, timeout=15.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.ctx.jobs.get(job_id) if hasattr(self.ctx.jobs, "get") else None
            if job and job.get("status") in ("completed", "failed",
                                             "cancelled", "error"):
                return job
            time.sleep(0.05)
        self.fail(f"publish job {job_id} never finished")

    # ---------------------------------------------------------------- tests
    def test_a_real_upload_is_recorded_and_becomes_published(self):
        self._real_project()
        self._stub_render()
        self._approve()
        started = h_youtube_publish_start(
            {"project_id": self.project_id, "render_id": self.render_id,
             "metadata": {"title": "Taco Bell roast", "privacyStatus": "public"}},
            self.ctx)
        publication_id = started["publication_id"]
        job = self._drain(started["job"]["id"])
        self.assertIn(job["status"], ("completed",), job)
        self.assertGreater(_Sandbox.uploaded_bytes, 0,
                           "no bytes reached the upload session")

        # The record exists on disk with the confirmed video id.
        record = h_publish_get({"project_id": self.project_id,
                                "publication_id": publication_id}, self.ctx)
        self.assertEqual(record["video_id"], VIDEO_ID)
        self.assertEqual(record["channel_id"], CHANNEL_ID)
        self.assertEqual(record["channel_title"], CHANNEL_TITLE)
        self.assertEqual(record["privacy_status"], "public")
        # An accepted upload is NOT a published video yet.
        self.assertEqual(record["state"], "PROCESSING")
        ledger = os.path.join(self.ctx.data_root, "published", self.project_id,
                              "publications.json")
        self.assertTrue(os.path.isfile(ledger))
        raw = open(ledger, encoding="utf-8").read()
        self.assertNotIn("rt-envelope", raw)
        self.assertNotIn("at-1", raw)

        # A real processing check from YouTube flips it to PUBLISHED.
        published = h_publish_poll({"project_id": self.project_id,
                                    "publication_id": publication_id,
                                    "timeout_s": 5}, self.ctx)
        self.assertEqual(published["state"], "PUBLISHED")
        self.assertTrue(published["published_at"])

        listed = h_publish_list({"project_id": self.project_id}, self.ctx)
        self.assertEqual(len(listed["items"]), 1)
        self.assertEqual(listed["items"][0]["state"], "PUBLISHED")

        # And the review hub reports it instead of a hardcoded null.
        hub = h_reviewhub_list({}, self.ctx)
        entries = [item for item in hub["items"]
                   if item.get("publication") or item.get("published")]
        self.assertTrue(entries, "the hub did not surface the publication")
        self.assertEqual(entries[0]["published"]["video_id"], VIDEO_ID)

    def test_publishing_twice_does_not_duplicate_the_video(self):
        self._real_project()
        self._stub_render()
        self._approve()
        first = h_youtube_publish_start(
            {"project_id": self.project_id, "render_id": self.render_id,
             "metadata": {"title": "One"}}, self.ctx)
        self._drain(first["job"]["id"])
        h_publish_poll({"project_id": self.project_id,
                        "publication_id": first["publication_id"],
                        "timeout_s": 5}, self.ctx)
        before = _Sandbox.uploaded_bytes
        with self.assertRaises(EngineError) as caught:
            h_youtube_publish_start(
                {"project_id": self.project_id, "render_id": self.render_id,
                 "metadata": {"title": "One"}}, self.ctx)
        self.assertEqual(caught.exception.code, "PUBLICATION_STATE_MISMATCH")
        self.assertEqual(_Sandbox.uploaded_bytes, before,
                         "a refused publish still sent bytes to YouTube")

    def test_a_failed_upload_is_recorded_and_retryable(self):
        self._real_project()
        self._stub_render()
        self._approve()
        # Point uploads at a port that refuses connections.
        os.environ["NCLIP_TEST_YT_UPLOAD_URL"] = "http://127.0.0.1:9/upload"
        started = h_youtube_publish_start(
            {"project_id": self.project_id, "render_id": self.render_id,
             "metadata": {"title": "Doomed"}}, self.ctx)
        self._drain(started["job"]["id"], timeout=40)
        record = h_publish_get({"project_id": self.project_id,
                                "publication_id": started["publication_id"]},
                               self.ctx)
        self.assertEqual(record["state"], "FAILED")
        self.assertIsNotNone(record["error"])
        self.assertTrue(record["error"]["code"])
        self.assertIsNone(record["video_id"])
        retried = h_publish_retry({"project_id": self.project_id,
                                   "publication_id": record["id"]}, self.ctx)
        # Retry reuses the SAME record (never a second publication).
        self.assertEqual(retried["publication"]["id"], record["id"])
        self.assertEqual(retried["publication"]["state"], "QUEUED")

    def test_publish_refuses_when_no_client_is_configured(self):
        self._stub_render()
        for key in list(self._env):
            os.environ.pop(key, None)
        status = h_youtube_status({}, self.ctx)
        self.assertFalse(status["configured"])
        with self.assertRaises(EngineError) as caught:
            h_youtube_publish_start(
                {"project_id": self.project_id, "render_id": self.render_id,
                 "metadata": {"title": "X"}}, self.ctx)
        self.assertEqual(caught.exception.code, "YT_NOT_CONFIGURED")


if __name__ == "__main__":
    unittest.main()
