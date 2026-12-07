"""Phase 9 auto-posting service tests.

These tests run the REAL AutopostService against a real EngineContext
(temp workspace) — no fake compliance documents, no fake YouTube status.
The Phase 8/7 machinery underneath (SecretsService, ComplianceService)
is the production code, so an interlock that passes here passes because
the real gate said so.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from core.errors import EngineError, InvalidParamsError
from engine import EngineContext
from services.autopost_service import (
    BLOCK_AUTOPOST_DISABLED,
    BLOCK_COMPLIANCE,
    BLOCK_DAILY_LIMIT,
    BLOCK_MIN_INTERVAL,
    BLOCK_MODE_CONFIRMATION,
    BLOCK_NOT_CONNECTED,
    BLOCK_NO_RENDER,
    BLOCK_RETRY_CAP,
    AutopostService,
)


class AutopostServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.ctx = EngineContext(self.tmp_ctx.name)
        # Closes the queue's SQLite handle so Windows can delete the workspace.
        self.addCleanup(self.ctx.close)
        self.service = self.ctx.autopost

    # ------------------------------------------------------------- defaults
    def test_ships_off_and_safe(self):
        doc = self.service._load()
        self.assertIs(doc["enabled"], False)
        self.assertEqual(doc["mode"], "safe")
        self.assertIsNone(doc["full_mode_confirmed_at"])
        self.assertEqual(doc["limits"]["max_posts_per_day"], 3)
        self.assertEqual(doc["limits"]["min_interval_minutes"], 60)
        self.assertEqual(doc["limits"]["max_retries_per_candidate"], 2)

    def test_status_reports_disabled_and_blocked_candidates(self):
        project = self.ctx.projects.create("P9 Status")
        self.service.enroll(project["id"], "r-x",
                            {"title": "T", "privacyStatus": "private"})
        payload = self.service.evaluate(self.ctx)
        self.assertEqual(payload["youtube_status"], "none")
        candidate = payload["candidates"][0]
        self.assertIs(candidate["eligible"], False)
        self.assertIn(BLOCK_AUTOPOST_DISABLED, candidate["blocked_by"])
        self.assertIn(BLOCK_NOT_CONNECTED, candidate["blocked_by"])

    # ------------------------------------------------------------ configure
    def test_configure_rejects_unknown_fields(self):
        with self.assertRaises(InvalidParamsError):
            self.service.configure({"nonsense": True})

    def test_configure_validates_mode(self):
        with self.assertRaises(InvalidParamsError):
            self.service.configure({"mode": "chaos"})
        doc = self.service.configure({"mode": "semi"})
        self.assertEqual(doc["mode"], "semi")

    def test_full_mode_requires_explicit_confirmation(self):
        with self.assertRaises(InvalidParamsError):
            self.service.configure({"mode": "full"})
        doc = self.service.configure({"mode": "full", "confirm_full": True})
        self.assertEqual(doc["mode"], "full")
        self.assertIsNotNone(doc["full_mode_confirmed_at"])
        # Switching away clears the confirmation.
        doc = self.service.configure({"mode": "safe"})
        self.assertIsNone(doc["full_mode_confirmed_at"])

    def test_enabled_true_validated(self):
        with self.assertRaises(InvalidParamsError):
            self.service.configure({"enabled": "yes"})
        doc = self.service.configure({"enabled": True})
        self.assertIs(doc["enabled"], True)

    def test_enable_full_without_confirmation_refused(self):
        self.service.configure({"mode": "full", "confirm_full": True})
        self.service.configure({"mode": "semi"})  # confirmation cleared
        with self.assertRaises(EngineError):
            self.service.configure({"mode": "full", "enabled": True})

    def test_limits_validated_and_bounded(self):
        with self.assertRaises(InvalidParamsError):
            self.service.configure({"limits": {"max_posts_per_day": -1}})
        with self.assertRaises(InvalidParamsError):
            self.service.configure({"limits": {"min_interval_minutes": True}})
        with self.assertRaises(InvalidParamsError):
            self.service.configure({"limits": {"bogus": 1}})
        doc = self.service.configure({"limits": {
            "max_posts_per_day": 5, "min_interval_minutes": 0,
            "max_retries_per_candidate": 0}})
        self.assertEqual(doc["limits"]["max_posts_per_day"], 5)
        self.assertEqual(doc["limits"]["min_interval_minutes"], 0)

    def test_config_persists_across_instances(self):
        self.service.configure({"mode": "semi", "enabled": True})
        project = self.ctx.projects.create("P9 Persist")
        self.service.enroll(project["id"], "r-1", {"title": "Persist"})
        reloaded = AutopostService(self.ctx.settings)._load()
        self.assertEqual(reloaded["mode"], "semi")
        self.assertIs(reloaded["enabled"], True)
        self.assertIn(project["id"], reloaded["enrollments"])

    def test_corrupt_config_falls_back_to_defaults(self):
        with open(self.service.doc_path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        doc = self.service._load()
        self.assertIs(doc["enabled"], False)
        self.assertEqual(doc["mode"], "safe")

    # ------------------------------------------------------------ enrollment
    def test_enroll_requires_project_render_title(self):
        with self.assertRaises(InvalidParamsError):
            self.service.enroll("", "r-1", {"title": "T"})
        with self.assertRaises(InvalidParamsError):
            self.service.enroll("p1", "", {"title": "T"})
        with self.assertRaises(InvalidParamsError):
            self.service.enroll("p1", "r-1", {"title": "  "})

    def test_unenroll_is_idempotent(self):
        project = self.ctx.projects.create("P9 Unenroll")
        self.service.enroll(project["id"], "r-1", {"title": "T"})
        self.service.unenroll(project["id"])
        doc = self.service.unenroll(project["id"])  # again: no error
        self.assertNotIn(project["id"], doc["enrollments"])

    # ------------------------------------------------------------ interlocks
    def test_disabled_mode_blocks_everything(self):
        project = self.ctx.projects.create("P9 Disabled")
        self.service.enroll(project["id"], "r-1", {"title": "T"})
        payload = self.service.evaluate(self.ctx)
        blocked = payload["candidates"][0]["blocked_by"]
        self.assertIn(BLOCK_AUTOPOST_DISABLED, blocked)
        self.assertIn(BLOCK_NOT_CONNECTED, blocked)
        self.assertIn(BLOCK_NO_RENDER, blocked)
        self.assertIn(BLOCK_COMPLIANCE, blocked)

    def test_safe_mode_never_publishes_even_when_eligible_shape(self):
        """safe mode reports evaluated_only forever, started==0."""
        project = self.ctx.projects.create("P9 Safe")
        self.service.enroll(project["id"], "r-1", {"title": "T"})
        self.service.configure({"enabled": True, "mode": "safe"})
        result = self.service.run(self.ctx)
        self.assertEqual(result["started"], 0)
        self.assertEqual(result["results"][0]["action"], "evaluated_only")

    def test_invalid_metadata_blocks(self):
        project = self.ctx.projects.create("P9 Meta")
        self.service.enroll(project["id"], "r-1",
                            {"title": "T", "privacyStatus": "public-at-3am"})
        payload = self.service.evaluate(self.ctx)
        self.assertIn("invalid_metadata",
                      payload["candidates"][0]["blocked_by"])

    # ----------------------------------------------------------------- run
    def test_run_without_enrollments_is_honest_noop(self):
        result = self.service.run(self.ctx)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["started"], 0)

    def test_semi_mode_awaits_confirmation_never_autopublishes(self):
        project = self.ctx.projects.create("P9 Semi")
        self.service.enroll(project["id"], "r-1", {"title": "T"})
        self.service.configure({"enabled": True, "mode": "semi"})
        result = self.service.run(self.ctx)
        # Still blocked by connection/compliance; semi mode cannot lift those.
        self.assertIn("blocked", result["results"][0]["action"])

    def test_confirm_requires_enrollment(self):
        with self.assertRaises(EngineError) as caught:
            self.service.confirm(self.ctx, "p-ghost")
        self.assertEqual(caught.exception.code, "NOT_FOUND")

    def test_confirm_refused_while_disabled(self):
        project = self.ctx.projects.create("P9 ConfirmOff")
        self.service.enroll(project["id"], "r-1", {"title": "T"})
        with self.assertRaises(EngineError) as caught:
            self.service.confirm(self.ctx, project["id"])
        self.assertEqual(caught.exception.code, "AUTOPOST_DISABLED")

    def test_confirm_refused_without_connection(self):
        project = self.ctx.projects.create("P9 ConfirmNoYT")
        self.service.enroll(project["id"], "r-1", {"title": "T"})
        self.service.configure({"enabled": True, "mode": "semi"})
        with self.assertRaises(EngineError) as caught:
            self.service.confirm(self.ctx, project["id"])
        self.assertEqual(caught.exception.code, "YT_NOT_CONNECTED")

    # ---------------------------------------------------------------- limits
    def test_daily_limit_blocks_from_history(self):
        project = self.ctx.projects.create("P9 Daily")
        self.service.configure({"enabled": True, "mode": "semi",
                                "limits": {"max_posts_per_day": 1}})
        doc = self.service._load()
        self.service._record(doc, "publish_started", project["id"],
                             render_id="r-1", job_id="j1")
        self.service._save(doc)
        blocks = self.service._limit_blocks(self.service._load(), project["id"])
        self.assertIn(BLOCK_DAILY_LIMIT, blocks)

    def test_min_interval_blocks_from_history(self):
        project = self.ctx.projects.create("P9 Interval")
        doc = self.service._load()
        self.service._record(doc, "publish_started", project["id"],
                             render_id="r-1", job_id="j1")
        self.service._save(doc)
        blocks = self.service._limit_blocks(self.service._load(), project["id"])
        self.assertIn(BLOCK_MIN_INTERVAL, blocks)

    def test_retry_cap_blocks_after_max_attempts(self):
        project = self.ctx.projects.create("P9 Retry")
        self.service.configure({"limits": {"max_retries_per_candidate": 2}})
        doc = self.service._load()
        for i in range(3):
            self.service._record(doc, "publish_started", project["id"],
                                 render_id="r-1", job_id=f"j{i}")
        self.service._save(doc)
        blocks = self.service._limit_blocks(self.service._load(), project["id"])
        self.assertIn(BLOCK_RETRY_CAP, blocks)

    def test_daily_budget_accounting(self):
        doc = self.service._load()
        for i in range(2):
            self.service._record(doc, "publish_started", "p1",
                                 render_id="r-1", job_id=f"j{i}")
        self.assertEqual(self.service._remaining_daily_budget(doc), 1)

    # ------------------------------------------------------------------ file
    def test_history_keeps_the_audit_trail_on_disk(self):
        project = self.ctx.projects.create("P9 History")
        doc = self.service._load()
        self.service._record(doc, "publish_started", project["id"],
                             render_id="r-1", job_id="j1")
        self.service._save(doc)
        with open(self.service.doc_path, "r", encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual(len(stored["history"]), 1)
        self.assertEqual(stored["history"][0]["action"], "publish_started")

    def test_public_view_caps_history_at_50(self):
        doc = self.service._load()
        for i in range(60):
            self.service._record(doc, "publish_started", "p",
                                 render_id="r", job_id=f"j{i}")
        self.assertEqual(len(self.service._public(doc)["history"]), 50)


if __name__ == "__main__":
    unittest.main()
