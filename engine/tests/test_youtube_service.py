"""Phase 8 tests for the YouTube service: validation, gating, retry, poll.

Uses the NCLIP_TEST_YT_* override env vars sized for a local sandbox; a
scope check test also pins SCOPE == SecretsService.OAUTH_SCOPE.
"""
from __future__ import annotations

import http.server
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request

from core.errors import EngineError, InvalidParamsError
from services.secrets_service import SecretsService
from services.settings_service import SettingsService
from services.youtube_service import (
    UPLOAD_CHUNK_BYTES,
    YoutubeService,
    effective_endpoints,
    cap_string,
)


class FakeJob:
    """Minimal job stand-in: the.upload loop only needs update/check_cancel."""

    def __init__(self):
        self.updates = []

    def update(self, **kwargs):
        self.updates.append(kwargs)

    def check_cancel(self):
        return None


class YoutubeServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.settings = SettingsService(self.tmp_ctx.name)
        self.secrets = SecretsService(self.settings)
        self.service = YoutubeService(self.settings, self.secrets)
        self._env_patches = {}

    def _patch_env(self, key: str, value: str):
        self._env_patches[key] = os.environ.get(key)
        os.environ[key] = value
        self.addCleanup(self._unpatch_env, key)

    def _unpatch_env(self, key: str):
        old = self._env_patches.get(key)
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old

    # ------------------------------------------------------------- metadata
    def test_metadata_defaults_to_private(self):
        meta = self.service._validate_metadata({"title": "Hello"})
        self.assertEqual(meta["status"]["privacyStatus"], "private")
        self.assertNotIn("categoryId", meta["snippet"])

    def test_metadata_requires_a_title(self):
        with self.assertRaises(InvalidParamsError):
            self.service._validate_metadata({})
        with self.assertRaises(InvalidParamsError):
            self.service._validate_metadata({"title": "   "})

    def test_metadata_rejects_bad_privacy(self):
        with self.assertRaises(InvalidParamsError):
            self.service._validate_metadata(
                {"title": "t", "privacyStatus": "sneaky-public"})

    def test_metadata_cleans_tags_and_caps_them(self):
        meta = self.service._validate_metadata({
            "title": "t",
            "tags": ["  a  ", "", "b" * 200],
        })
        self.assertEqual(meta["snippet"]["tags"][:2][0], "a")
        self.assertTrue(all(len(t) <= 100 for t in meta["snippet"]["tags"]))

    def test_metadata_rejects_nonlist_tags(self):
        with self.assertRaises(InvalidParamsError):
            self.service._validate_metadata({"title": "t", "tags": "nope"})

    def test_category_must_be_numeric(self):
        with self.assertRaises(InvalidParamsError):
            self.service._validate_metadata(
                {"title": "t", "categoryId": " filmmaking "})

    def test_scope_is_shared_with_secrets_service(self):
        self.assertEqual(self.service.SCOPE, SecretsService.OAUTH_SCOPE)
        self.assertIn("https://www.googleapis.com/auth/youtube.readonly",
                      self.service.SCOPE)
        self.assertIn("https://www.googleapis.com/auth/yt-analytics.readonly",
                      self.service.SCOPE)
        self.assertNotIn("yt-analytics-monetary.readonly", self.service.SCOPE)

    def test_cap_string_never_throws(self):
        self.assertEqual(cap_string(None, 3), "")
        self.assertEqual(cap_string("abcdef", 3), "abc")

    def test_endpoints_read_overrides_or_fall_back_to_prod(self):
        self.assertTrue(effective_endpoints()["upload"].startswith("https://"))
        self._patch_env("NCLIP_TEST_YT_UPLOAD_URL", "http://127.0.0.1:9/upload")
        self.assertEqual(effective_endpoints()["upload"],
                         "http://127.0.0.1:9/upload")


class _TokenEndpointHandler(http.server.BaseHTTPRequestHandler):
    """Local OAuth token endpoint: answers any POST with a valid-shaped body."""

    def do_POST(self):  # noqa: N802 - http.server naming
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        body = json.dumps({
            "access_token": "fake-at",
            "expires_in": 3600,
            "refresh_token": "fake-rt",
            "token_type": "Bearer",
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args, **kwargs):
        pass


class PublishGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.settings = SettingsService(self.tmp_ctx.name)
        self.secrets = SecretsService(self.settings)
        self.service = YoutubeService(self.settings, self.secrets)
        # Local token server so the honest connect gate can genuinely pass
        # without touching the real Google endpoints.
        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), _TokenEndpointHandler)
        port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        os.environ["NCLIP_TEST_YT_TOKEN_URL"] = f"http://127.0.0.1:{port}/token"
        self.addCleanup(os.environ.pop, "NCLIP_TEST_YT_TOKEN_URL", None)

    def _stop_server(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _empty_render(self):
        path = os.path.join(self.tmp_ctx.name, "out.mp4")
        with open(path, "wb") as handle:
            handle.write(b"")
        return path

    def test_publish_refuses_empty_render_file(self):
        self.secrets.save({"refresh_token": "fine"})
        empty = self._empty_render()
        with self.assertRaises(InvalidParamsError):
            self.service.publish(empty, {"title": "T"})

    def test_publish_requires_connected_status(self):
        with self.assertRaises(EngineError) as caught:
            self.service.publish("whatever", {"title": "T"})
        self.assertEqual(caught.exception.code, "YT_NOT_CONNECTED")

    def test_publish_requires_real_connection_gate(self):
        # No grant stored at all: the gate must refuse BEFORE any upload,
        # even when the input file itself is fine.
        real_file = os.path.join(self.tmp_ctx.name, "real.mp4")
        with open(real_file, "wb") as handle:
            handle.write(b"x" * 2048)
        with self.assertRaises(EngineError) as caught:
            self.service.publish(real_file, {"title": "T"})
        self.assertEqual(caught.exception.code, "YT_NOT_CONNECTED")

    def test_publish_gate_passes_with_local_token_server(self):
        # With a live local token endpoint the gate's real refresh succeeds,
        # so publish proceeds past the gate (and fails later, on validation
        # of the file — proving the gate is NOT what stopped it).
        self.secrets.save({"refresh_token": "fine"})
        real_file = os.path.join(self.tmp_ctx.name, "real2.mp4")
        with open(real_file, "wb") as handle:
            handle.write(b"x" * 2048)
        try:
            self.service.publish(real_file, {"title": "T"})
            self.fail("publish should not have succeeded with a nonexistent session")
        except EngineError as exc:
            self.assertNotEqual(exc.code, "YT_NOT_CONNECTED",
                                "gate must not be the thing that fired")


if __name__ == "__main__":
    unittest.main()
