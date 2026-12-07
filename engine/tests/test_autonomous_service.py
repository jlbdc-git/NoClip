"""Milestone G: goals, planning, policy limits and autonomous execution."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest

from core.errors import EngineError, InvalidParamsError
from engine import EngineContext
from services.research_providers import ProviderRegistry, ResearchProvider


class FakeProvider(ResearchProvider):
    name = "autonomy-fake"
    label = "Autonomy fake provider"
    capabilities = ("web_search",)
    requires_key = False
    rate_limit = 600
    min_interval = 0.0

    def search(self, query, capability="web_search", limit=10):
        return [
            {
                "provider": self.name, "capability": capability,
                "external_id": "first", "title": "First idea research",
                "url": "https://example.com/autonomy-first",
                "canonical_url": "https://example.com/autonomy-first",
                "publisher": "example.com", "author": None,
                "published_at": None, "retrieved_at": "2026-11-11T00:00:00Z",
                "content_type": "article",
                "description": "A saved first idea result for the niche.",
                "language": "en", "metadata": {},
            },
            {
                "provider": self.name, "capability": capability,
                "external_id": "second", "title": "Second idea research",
                "url": "https://example.com/autonomy-second",
                "canonical_url": "https://example.com/autonomy-second",
                "publisher": "example.com", "author": None,
                "published_at": None, "retrieved_at": "2026-11-11T00:00:00Z",
                "content_type": "article",
                "description": "Another saved research result.",
                "language": "en", "metadata": {},
            },
        ][:limit]


def _goals(**overrides):
    values = {
        "niche": "First idea research", "audience": "curious viewers",
        "language": "en", "formats": ["custom"],
        "preferred_duration_s": 30, "platforms": ["youtube"],
        "prioritize": ["first", "research"], "avoid": [],
        "autonomy_level": 3,
        "research_requirements": {"min_sources": 2, "min_evidence": 0},
        "resources": {"allow_rendering": True, "max_concurrent_jobs": 1},
        "policy": {"max_retries": 1, "daily_research_limit": 3,
                   "daily_production_limit": 2, "max_concurrent_jobs": 1,
                   "auto_retry_safe": True,
                   "publishing_authorization": "canonical"},
    }
    values.update(overrides)
    return values


class AutonomyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ctx = EngineContext(self.tmp.name)
        self.addCleanup(self._cleanup)
        self.ctx.workflows.set_event_sink(lambda _name, _data: None)
        self.ctx.jobs.set_event_sink(lambda _name, _data: None)
        self.ctx.queue.set_event_sink(lambda _name, _data: None)
        self.ctx.research_engine.registry = ProviderRegistry(
            providers=[FakeProvider()])
        self.project = self.ctx.projects.create("Autonomy project")
        self.project_id = self.project["id"]

    def _cleanup(self):
        # Context shutdown joins autonomy workers before the temporary
        # directory is removed. Keep this ordering in one cleanup so a late
        # activity.json write cannot race Windows rmtree.
        try:
            self.ctx.close()
        finally:
            self.tmp.cleanup()

    def _wait(self, plan_id, statuses, timeout=45.0):
        deadline = time.time() + timeout
        plan = None
        while time.time() < deadline:
            plan = self.ctx.autonomy.get_plan(plan_id)["plan"]
            if plan.get("status") in statuses:
                return plan
            time.sleep(0.1)
        self.fail(f"plan {plan_id} did not reach {statuses}: {plan}")

    def test_goals_persist_and_credentials_are_rejected(self):
        saved = self.ctx.autonomy.save_goals(_goals(autonomy_level=2))
        self.assertEqual(saved["goals"]["autonomy_level"], 2)
        reopened = EngineContext(self.tmp.name)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.autonomy.goals()["goals"]["niche"],
                         "First idea research")
        with self.assertRaises(InvalidParamsError):
            self.ctx.autonomy.save_goals({"policy": {"api_key": "no"}})
        with self.assertRaises(InvalidParamsError):
            self.ctx.autonomy.save_goals({"niche": "x",
                                          "policy": {
                                              "publishing_authorization":
                                              "preauthorized"}})

    def test_level_two_prepares_a_plan_then_waits_for_plan_approval(self):
        self.ctx.autonomy.save_goals(_goals(
            autonomy_level=2,
            resources={"allow_rendering": False, "max_concurrent_jobs": 1}))
        plan = self.ctx.autonomy.create_plan(self.project_id,
                                             "First idea research")["plan"]
        awaiting = self._wait(plan["id"], {"AWAITING_PLAN_APPROVAL",
                                            "FAILED"}, 30)
        self.assertEqual(awaiting["status"], "AWAITING_PLAN_APPROVAL",
                         awaiting)
        self.assertTrue(awaiting["workflow_id"])
        self.assertTrue(awaiting["ranking_id"])
        self.assertGreaterEqual(len(awaiting["opportunities"]), 2)
        self.assertTrue(all(item["source_ids"]
                            for item in awaiting["opportunities"]))
        workflow = self.ctx.workflows.get(
            self.project_id, awaiting["workflow_id"])["workflow"]
        self.assertEqual(workflow["status"], "DRAFT")
        approved = self.ctx.autonomy.approve_plan(awaiting["id"], "tester")
        self.assertEqual(approved["plan"]["decisions"][-1]["decision"],
                         "plan_approved")
        # Let the approved workflow reach a terminal state before the temp
        # workspace is removed. No media means production must stop honestly.
        self._wait(awaiting["id"], {"COMPLETED", "FAILED", "PAUSED"}, 30)

    def test_close_joins_autonomy_workers_before_workspace_removal(self):
        self.ctx.autonomy.save_goals(_goals(
            autonomy_level=2,
            resources={"allow_rendering": False, "max_concurrent_jobs": 1}))
        plan = self.ctx.autonomy.create_plan(self.project_id,
                                             "First idea research")["plan"]
        self._wait(plan["id"], {"AWAITING_PLAN_APPROVAL", "FAILED"}, 30)
        self.ctx.autonomy.approve_plan(plan["id"], "tester")
        self._wait(plan["id"], {"COMPLETED", "FAILED", "PAUSED"}, 30)

        self.ctx.autonomy.close()
        self.assertFalse(self.ctx.autonomy.has_live_threads())
        # The registered cleanup closes the context again and removes this
        # directory. It must not race a late activity write.

    def test_opportunity_scores_have_evidence_and_explanations(self):
        self.ctx.autonomy.save_goals(_goals(
            autonomy_level=2,
            resources={"allow_rendering": False, "max_concurrent_jobs": 1}))
        plan = self.ctx.autonomy.create_plan(self.project_id,
                                             "First idea research")["plan"]
        prepared = self._wait(plan["id"], {"AWAITING_PLAN_APPROVAL",
                                            "FAILED"}, 30)
        self.assertEqual(prepared["status"], "AWAITING_PLAN_APPROVAL",
                         prepared)
        opportunity = prepared["opportunities"][0]
        self.assertIn("Goal relevance", opportunity["components"])
        self.assertIn("Evidence quality", opportunity["components"])
        self.assertIn("Production feasibility", opportunity["components"])
        self.assertTrue(opportunity["reason"])
        ranking = self.ctx.rankings.get(self.project_id,
                                        prepared["ranking_id"])
        self.assertEqual(len(ranking["candidates"]), 2)
        self.assertEqual(len(ranking["order"]), 2)
        self.assertTrue(all(candidate["source_ids"]
                            for candidate in ranking["candidates"]))
        self.assertNotIn("token", str(prepared).lower())

    def test_daily_limit_blocks_a_second_automatic_research(self):
        self.ctx.autonomy.save_goals(_goals(
            autonomy_level=3,
            policy={"max_retries": 1, "daily_research_limit": 1,
                    "daily_production_limit": 2,
                    "max_concurrent_jobs": 1,
                    "auto_retry_safe": True,
                    "publishing_authorization": "canonical"}))
        first = self.ctx.autonomy.create_plan(self.project_id,
                                              "First idea research")["plan"]
        self._wait(first["id"], {"AWAITING_PLAN_APPROVAL", "FAILED",
                                  "WAITING_FOR_APPROVAL", "COMPLETED"}, 30)
        with self.assertRaises(EngineError) as caught:
            self.ctx.autonomy.create_plan(self.project_id,
                                          "First idea research")
        self.assertEqual(caught.exception.code, "AUTONOMY_RESEARCH_LIMIT")

    def test_cancel_is_persisted_and_plans_are_project_scoped(self):
        self.ctx.autonomy.save_goals(_goals(
            autonomy_level=1,
            resources={"allow_rendering": False, "max_concurrent_jobs": 1}))
        first = self.ctx.autonomy.create_plan(self.project_id, "")
        second_project = self.ctx.projects.create("Other project")
        second = self.ctx.autonomy.create_plan(second_project["id"], "")
        listing = self.ctx.autonomy.list_plans(self.project_id)
        self.assertEqual([item["id"] for item in listing["plans"]],
                         [first["plan"]["id"]])
        cancelled = self.ctx.autonomy.cancel_plan(first["plan"]["id"])
        self.assertEqual(cancelled["plan"]["status"], "CANCELLED")
        self.assertNotEqual(second["plan"]["id"], first["plan"]["id"])

    def test_safe_retry_is_bounded_and_audited(self):
        self.ctx.autonomy.save_goals(_goals(
            autonomy_level=3, resources={"allow_rendering": False,
                                         "max_concurrent_jobs": 1},
            policy={"max_retries": 1, "daily_research_limit": 3,
                    "daily_production_limit": 2,
                    "max_concurrent_jobs": 1, "auto_retry_safe": True,
                    "publishing_authorization": "canonical"}))
        plan = self.ctx.autonomy.create_plan(
            self.project_id, "", auto_run=False)["plan"]
        plan = self.ctx.autonomy._update(
            plan["id"], workflow_id="wf-fixture", status="RUNNING",
            autonomy_level=3)
        calls = []

        def fake_run(_project_id, _workflow_id):
            calls.append("run")
            if len(calls) == 1:
                return {"workflow": {
                    "status": "FAILED",
                    "error": {"code": "RENDER_FAILED", "retry_safe": True,
                              "message": "fixture render failed"},
                }}
            return {"workflow": {"status": "COMPLETED", "error": None}}

        def fake_retry(_project_id, _workflow_id, background=False):
            calls.append("retry")
            return {"workflow": {"status": "QUEUED"}}

        self.ctx.workflows.run_now = fake_run
        self.ctx.workflows.retry = fake_retry
        self.ctx.autonomy._sync_plan = lambda current: current
        self.ctx.autonomy._run_workflow_loop(plan["id"])
        final = self.ctx.autonomy.get_plan(plan["id"])["plan"]
        self.assertEqual(calls, ["run", "retry", "run"])
        self.assertEqual(final["status"], "COMPLETED")
        self.assertEqual(final["retry_count"], 1)
        self.assertEqual(final["corrections"][0]["error"]["code"],
                         "RENDER_FAILED")

    def test_pause_during_a_step_is_not_overwritten_by_the_loop(self):
        self.ctx.autonomy.save_goals(_goals(autonomy_level=3))
        plan = self.ctx.autonomy.create_plan(
            self.project_id, "", auto_run=False)["plan"]
        plan = self.ctx.autonomy._update(
            plan["id"], workflow_id="wf-fixture", status="RUNNING")
        calls = []

        def fake_run(_project_id, _workflow_id):
            calls.append("run")
            # The user pauses while the step is in flight; the step still
            # reports RUNNING when it returns.
            self.ctx.autonomy._update(plan["id"], status="PAUSED")
            return {"workflow": {"status": "RUNNING"}}

        self.ctx.workflows.run_now = fake_run
        self.ctx.autonomy._sync_plan = lambda current: current
        self.ctx.autonomy._run_workflow_loop(plan["id"])
        final = self.ctx.autonomy.get_plan(plan["id"])["plan"]
        self.assertEqual(calls, ["run"])
        self.assertEqual(final["status"], "PAUSED")


class AutonomyEndToEndTests(unittest.TestCase):
    """Goals -> research -> selection -> workflow -> QC -> canonical approval."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = EngineContext(self.tmp.name)
        self.addCleanup(self.ctx.close)
        self.ctx.workflows.set_event_sink(lambda _name, _data: None)
        self.ctx.jobs.set_event_sink(lambda _name, _data: None)
        self.ctx.queue.set_event_sink(lambda _name, _data: None)
        self.ctx.research_engine.registry = ProviderRegistry(
            providers=[FakeProvider()])
        self.project = self.ctx.projects.create("Autonomy E2E")
        self.project_id = self.project["id"]
        asset = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), "test_assets",
            "golden_test_video.mp4")
        self.assertTrue(os.path.isfile(asset), asset)
        self.ctx.media.import_media(self.project_id, asset, copy=True)
        self.ctx.queue.start()
        job = self.ctx.queue.enqueue(
            "transcribe", self.project_id, {"options": {"model": "tiny"}},
            message="Autonomy E2E transcription", category="transcription")
        self.ctx.queue.wake()
        deadline = time.time() + 180
        completed = None
        while time.time() < deadline:
            completed = self.ctx.queue.get(job["id"])
            if completed.get("status") in ("completed", "failed",
                                           "cancelled"):
                break
            time.sleep(0.2)
        self.assertEqual((completed or {}).get("status"), "completed",
                         (completed or {}).get("error"))

    def _wait(self, plan_id, statuses, timeout=180.0):
        deadline = time.time() + timeout
        plan = None
        while time.time() < deadline:
            plan = self.ctx.autonomy.get_plan(plan_id)["plan"]
            if plan.get("status") in statuses:
                return plan
            time.sleep(0.2)
        self.fail(f"plan {plan_id} did not reach {statuses}: {plan}")

    def test_goals_to_research_to_render_to_approval(self):
        self.ctx.autonomy.save_goals(_goals(
            autonomy_level=3, formats=["custom"],
            preferred_duration_s=15,
            publish_after_approval=False))
        plan = self.ctx.autonomy.create_plan(
            self.project_id, "First idea research")["plan"]
        waiting = self._wait(plan["id"], {"WAITING_FOR_APPROVAL",
                                          "FAILED", "PAUSED"}, 240)
        self.assertEqual(waiting["status"], "WAITING_FOR_APPROVAL", waiting)
        self.assertTrue(waiting["ranking_id"])
        self.assertTrue(waiting["workflow_id"])
        workflow = self.ctx.workflows.get(
            self.project_id, waiting["workflow_id"])["workflow"]
        self.assertEqual(workflow["status"], "WAITING_FOR_APPROVAL")
        render_stage = next(item for item in workflow["stages"]
                            if item["id"] == "render")
        self.assertTrue(render_stage["result"].get("path"))
        self.assertTrue(os.path.isfile(render_stage["result"]["path"]))
        qc = next(item for item in workflow["stages"] if item["id"] == "qc")
        self.assertTrue(qc["result"].get("qc", {}).get("passed"), qc)
        render_id = render_stage["result"]["render_id"]
        review = self.ctx.reviews.get(self.project_id, "clip", render_id)
        self.assertEqual(review["status"], "pending")
        approved = self.ctx.autonomy.review_plan(
            waiting["id"], "approved", "tester", "looks good")
        self.assertEqual(approved["plan"]["decisions"][-1]["decision"],
                         "content_approved")
        done = self._wait(waiting["id"], {"COMPLETED", "FAILED", "PAUSED"},
                          120)
        self.assertEqual(done["status"], "COMPLETED", done)
        final = self.ctx.workflows.get(self.project_id,
                                       waiting["workflow_id"])["workflow"]
        self.assertEqual(final["status"], "COMPLETED")
        analytics = next(item for item in final["stages"]
                         if item["id"] == "analytics")
        self.assertEqual(analytics["status"], "SKIPPED")
        self.assertEqual(analytics["result"]["workflow_id"],
                         waiting["workflow_id"])


if __name__ == "__main__":
    unittest.main()