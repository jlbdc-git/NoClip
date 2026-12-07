"""Milestone F: workflow state, gates, recovery and real local execution."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest

from core.errors import EngineError, InvalidParamsError
from engine import EngineContext, build_dispatcher
from services.publication_service import PublicationService
from services.research_providers import ProviderRegistry, ResearchProvider


class FakeProvider(ResearchProvider):
    name = "workflow-fake"
    label = "Workflow fake provider"
    capabilities = ("web_search",)
    requires_key = False
    rate_limit = 600
    min_interval = 0.0

    def search(self, query, capability="web_search", limit=10):
        return [
            {
                "provider": self.name, "capability": capability,
                "external_id": "one", "title": "First idea",
                "url": "https://example.com/first",
                "canonical_url": "https://example.com/first",
                "publisher": "example.com", "author": None,
                "published_at": None, "retrieved_at": "2026-11-10T00:00:00Z",
                "content_type": "article",
                "description": "First saved provider result",
                "language": "en", "metadata": {},
            },
            {
                "provider": self.name, "capability": capability,
                "external_id": "two", "title": "Second idea",
                "url": "https://example.com/second",
                "canonical_url": "https://example.com/second",
                "publisher": "example.com", "author": None,
                "published_at": None, "retrieved_at": "2026-11-10T00:00:00Z",
                "content_type": "article",
                "description": "Second saved provider result",
                "language": "en", "metadata": {},
            },
        ][:limit]


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = EngineContext(self.tmp.name)
        self.ctx.workflows.set_event_sink(lambda _name, _data: None)
        self.addCleanup(self.ctx.close)
        self.project = self.ctx.projects.create("Workflow project")
        self.project_id = self.project["id"]

    def _create(self, config=None, name="Workflow"):
        return self.ctx.workflows.create(
            self.project_id, name, config=config or {})["workflow"]

    def _wait_status(self, workflow_id, statuses, timeout=15.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            workflow = self.ctx.workflows.get(self.project_id,
                                              workflow_id)["workflow"]
            if workflow["status"] in statuses:
                return workflow
            time.sleep(0.05)
        return self.ctx.workflows.get(self.project_id,
                                      workflow_id)["workflow"]

    def test_templates_ship_without_credentials_and_crud(self):
        listing = self.ctx.workflows.list_templates()
        self.assertEqual(len(listing["templates"]), 3)
        self.assertTrue(all(item["builtin"] for item in listing["templates"]))
        created = self.ctx.workflows.save_template({
            "name": "Custom safe",
            "description": "No credentials",
            "config": {"research": {"enabled": True}},
        })["template"]
        self.assertFalse(created["builtin"])
        updated = self.ctx.workflows.save_template({
            "id": created["id"], "name": "Custom renamed",
            "description": "Edited", "config": {"publish": {"enabled": False}},
        })["template"]
        self.assertEqual(updated["name"], "Custom renamed")
        duplicate = self.ctx.workflows.duplicate_template(
            created["id"], "Copy")["template"]
        self.assertEqual(duplicate["name"], "Copy")
        self.ctx.workflows.delete_template(created["id"])
        with self.assertRaises(EngineError):
            self.ctx.workflows.delete_template("tpl-full-pipeline")
        with self.assertRaises(InvalidParamsError):
            self.ctx.workflows.save_template({
                "name": "Bad",
                "config": {"publish": {"enabled": True, "client_secret": "x"}},
            })

    def test_workflow_creation_has_dependencies_and_statuses(self):
        workflow = self._create()
        self.assertEqual(workflow["status"], "DRAFT")
        self.assertEqual([stage["id"] for stage in workflow["stages"]],
                         ["research", "ranking", "production", "render",
                          "qc", "review", "publish", "analytics"])
        for index, stage in enumerate(workflow["stages"]):
            expected = [] if index == 0 else [workflow["stages"][index - 1]["id"]]
            self.assertEqual(stage["dependencies"], expected)
            self.assertEqual(stage["status"], "PENDING")
        self.assertNotIn("token", str(workflow).lower())

    def test_execution_ordering_and_disabled_publish(self):
        workflow = self._create({
            "publish": {"enabled": False},
            "analytics": {"enabled": True, "required": False},
        })
        calls = []

        def fake_stage(project_id, current, stage):
            calls.append(stage["id"])
            return {"status": "succeeded", "message": stage["id"],
                    "result": {"ok": True}}

        self.ctx.workflows._run_stage = fake_stage
        result = self.ctx.workflows.run_now(self.project_id, workflow["id"])
        self.assertEqual(result["workflow"]["status"], "COMPLETED")
        self.assertEqual(calls, ["research", "ranking", "production",
                                 "render", "qc", "review", "analytics"])
        publish = result["workflow"]["stages"][6]
        self.assertEqual(publish["status"], "SKIPPED")

    def test_partial_failure_stops_and_retry_preserves_prior_stages(self):
        workflow = self._create()
        calls = []
        failed_once = {"value": False}

        def fake_stage(project_id, current, stage):
            calls.append(stage["id"])
            if stage["id"] == "production" and not failed_once["value"]:
                failed_once["value"] = True
                return {"status": "failed", "code": "FIXTURE_FAILURE",
                        "message": "fixture failed", "retry_safe": True}
            return {"status": "succeeded", "result": {"ok": True}}

        self.ctx.workflows._run_stage = fake_stage
        first = self.ctx.workflows.run_now(self.project_id, workflow["id"])
        self.assertEqual(first["workflow"]["status"], "FAILED")
        self.assertEqual(first["workflow"]["error"]["code"], "FIXTURE_FAILURE")
        self.assertIn("artifacts_preserved", first["workflow"]["error"])
        ranking = next(item for item in first["workflow"]["stages"]
                       if item["id"] == "ranking")
        self.assertEqual(ranking["status"], "SUCCEEDED")
        self.ctx.workflows.retry(self.project_id, workflow["id"],
                                background=False)
        second = self.ctx.workflows.run_now(self.project_id, workflow["id"])
        self.assertEqual(second["workflow"]["status"], "COMPLETED")
        self.assertEqual(calls.count("research"), 1)
        self.assertEqual(calls.count("ranking"), 1)
        self.assertEqual(calls.count("production"), 2)

    def test_pause_and_cancel_are_cooperative_and_persisted(self):
        workflow = self._create()
        started = threading.Event()
        release = threading.Event()

        def slow_stage(project_id, current, stage):
            if stage["id"] == "research":
                started.set()
                release.wait(8)
            return {"status": "succeeded", "result": {}}

        self.ctx.workflows._run_stage = slow_stage
        self.ctx.workflows.start(self.project_id, workflow["id"])
        self.assertTrue(started.wait(5))
        paused = self.ctx.workflows.pause(self.project_id, workflow["id"])
        self.assertEqual(paused["workflow"]["status"], "PAUSED")
        release.set()
        time.sleep(0.2)
        persisted = self.ctx.workflows.get(self.project_id,
                                           workflow["id"])["workflow"]
        self.assertEqual(persisted["status"], "PAUSED")

        cancelled = self.ctx.workflows.cancel(self.project_id, workflow["id"])
        self.assertEqual(cancelled["workflow"]["status"], "CANCELLED")

    def test_restart_recovery_requeues_interrupted_stages(self):
        workflow = self._create()

        def mutate(current):
            current["status"] = "RUNNING"
            current["current_stage"] = "production"
            current["stages"][0]["status"] = "SUCCEEDED"
            current["stages"][1]["status"] = "SUCCEEDED"
            current["stages"][2]["status"] = "RUNNING"
        self.ctx.workflows._update(self.project_id, workflow["id"], mutate)
        self.ctx.workflows._recover_interrupted()
        recovered = self.ctx.workflows.get(self.project_id,
                                           workflow["id"])["workflow"]
        self.assertEqual(recovered["status"], "QUEUED")
        self.assertEqual(recovered["stages"][2]["status"], "PENDING")
        self.assertEqual(recovered["stages"][0]["status"], "SUCCEEDED")
        self.assertEqual(recovered["execution_history"][-1]["event"],
                         "recovered")

    def test_duplicate_render_output_is_reused(self):
        workflow = self._create()
        output = os.path.join(self.tmp.name, "already-rendered.mp4")
        with open(output, "wb") as handle:
            handle.write(b"fake-video")
        stage = next(item for item in workflow["stages"]
                     if item["id"] == "render")
        stage = {**stage, "result": {"render_id": "r-existing",
                                     "path": output,
                                     "ranking_id": "rk-existing"}}
        workflow = {**workflow, "stages": [
            stage if item["id"] == "render" else item
            for item in workflow["stages"]
        ]}
        outcome = self.ctx.workflows._stage_render(
            self.project_id, workflow, stage)
        self.assertEqual(outcome["status"], "succeeded")
        self.assertEqual(outcome["result"]["render_id"], "r-existing")

    def test_review_gate_uses_canonical_store_and_blocks_publish(self):
        render_id = "r-workflow-gate"
        record = self.ctx.reviews.decide(
            self.project_id, "clip", render_id, "pending", "NoClip workflow",
            "gate fixture", source="workflow")
        workflow = self._create()
        for stage in workflow["stages"]:
            if stage["id"] in ("research", "ranking", "production", "render"):
                stage["status"] = "SUCCEEDED"
                stage["result"] = {"render_id": render_id}
        review_stage = next(item for item in workflow["stages"]
                            if item["id"] == "review")
        outcome = self.ctx.workflows._stage_review(
            self.project_id, workflow, review_stage)
        self.assertEqual(outcome["status"], "waiting")
        self.assertEqual(record["status"], "pending")

        publish_stage = next(item for item in workflow["stages"]
                             if item["id"] == "publish")
        blocked = self.ctx.workflows._stage_publish(
            self.project_id, workflow, publish_stage)
        self.assertEqual(blocked["status"], "paused")
        self.assertEqual(blocked["code"], "APPROVAL_REQUIRED")

        self.ctx.reviews.decide(
            self.project_id, "clip", render_id, "approved", "Human reviewer",
            "approved fixture", source="user")
        approved = self.ctx.workflows._stage_review(
            self.project_id, workflow, review_stage)
        self.assertEqual(approved["status"], "succeeded")

    def test_publish_continues_existing_processing_record(self):
        workflow = self._create()
        output = os.path.join(self.tmp.name, "publish.mp4")
        with open(output, "wb") as handle:
            handle.write(b"video")
        render_id = "r-publish-existing"
        self.ctx.reviews.decide(
            self.project_id, "clip", render_id, "approved", "Human reviewer",
            "ok")
        record = self.ctx.publications.create(
            self.project_id, render_id, {"title": "Workflow publication"},
            asset_path=output)
        self.ctx.publications.transition(self.project_id, record["id"], "QUEUED")
        self.ctx.publications.transition(self.project_id, record["id"],
                                        "UPLOADING")
        self.ctx.publications.transition(self.project_id, record["id"],
                                        "UPLOADED", video_id="vid-existing")
        self.ctx.publications.transition(self.project_id, record["id"],
                                        "PROCESSING")
        for stage in workflow["stages"]:
            if stage["id"] == "render":
                stage["result"] = {"render_id": render_id, "path": output,
                                   "qc": {"passed": True}}
            if stage["id"] == "publish":
                stage["result"] = {"publication_id": record["id"]}
        previous = self.ctx.youtube.status
        self.ctx.youtube.status = lambda: {"configured": True,
                                          "status": "connected"}

        def poll(project_id, publication_id):
            return self.ctx.publications.apply_processing_state(
                project_id, publication_id,
                {"state": "processed", "privacyStatus": "private"})
        self.ctx.workflows._publish_poll = poll
        try:
            stage = next(item for item in workflow["stages"]
                         if item["id"] == "publish")
            outcome = self.ctx.workflows._stage_publish(
                self.project_id, workflow, stage)
            self.assertEqual(outcome["status"], "succeeded")
            self.assertEqual(outcome["result"]["video_id"], "vid-existing")
        finally:
            self.ctx.youtube.status = previous

    def test_analytics_stage_records_association_without_inventing_data(self):
        workflow = self._create()
        render_result = {"render_id": "r-a"}
        publish_result = {"publication_id": "pub-a", "video_id": "vid-a"}
        for stage in workflow["stages"]:
            if stage["id"] == "render":
                stage["result"] = render_result
            if stage["id"] == "publish":
                stage["result"] = publish_result
        previous = self.ctx.analytics.status
        self.ctx.analytics.status = lambda: {
            "configured": False, "connected": False, "detail": "none"}
        try:
            analytics_stage = next(item for item in workflow["stages"]
                                   if item["id"] == "analytics")
            outcome = self.ctx.workflows._stage_analytics(
                self.project_id, workflow, analytics_stage)
            self.assertEqual(outcome["status"], "skipped")
            self.assertEqual(outcome["result"]["publication_id"], "pub-a")
            self.assertEqual(outcome["result"]["workflow_id"], workflow["id"])
            self.assertEqual(outcome["result"]["sync_state"], "unavailable")
        finally:
            self.ctx.analytics.status = previous

    def test_project_isolation(self):
        other = self.ctx.projects.create("Other workflow project")["id"]
        first = self._create()
        second = self.ctx.workflows.create(
            other, "Other", config={})["workflow"]
        listing = self.ctx.workflows.list(self.project_id)["workflows"]
        self.assertEqual([item["id"] for item in listing], [first["id"]])
        other_listing = self.ctx.workflows.list(other)["workflows"]
        self.assertEqual([item["id"] for item in other_listing],
                         [second["id"]])
        self.assertTrue(os.path.isfile(os.path.join(
            self.tmp.name, "workflows", self.project_id, "workflows.json")))
        self.assertTrue(os.path.isfile(os.path.join(
            self.tmp.name, "workflows", other, "workflows.json")))

    def test_dispatcher_exposes_workflow_methods(self):
        names = build_dispatcher().method_names()
        for method in ("workflow.list", "workflow.create", "workflow.start",
                       "workflow.pause", "workflow.resume", "workflow.cancel",
                       "workflow.retry", "workflow.templates.save"):
            with self.subTest(method=method):
                self.assertIn(method, names)


class WorkflowEndToEndTests(unittest.TestCase):
    """Real project media + real render queue + canonical review gate.

    Research runs through the real ResearchEngine with a fake provider (no
    network). Publishing and live YouTube analytics remain BLOCKED because no
    OAuth grant exists; analytics association is still verified.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = EngineContext(self.tmp.name)
        self.addCleanup(self.ctx.close)
        self.ctx.workflows.set_event_sink(lambda _name, _data: None)
        self.ctx.queue.set_event_sink(lambda _name, _data: None)
        self.ctx.jobs.set_event_sink(lambda _name, _data: None)
        self.project = self.ctx.projects.create("Workflow E2E")
        self.project_id = self.project["id"]
        asset = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), "test_assets",
            "golden_test_video.mp4")
        self.assertTrue(os.path.isfile(asset), asset)
        self.ctx.media.import_media(self.project_id, asset, copy=True)
        self.ctx.research_engine.registry = ProviderRegistry(
            providers=[FakeProvider()])
        self.ctx.queue.start()
        job = self.ctx.queue.enqueue(
            "transcribe", self.project_id, {"options": {"model": "tiny"}},
            message="E2E transcription", category="transcription")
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

    def test_research_to_analytics_association_local(self):
        workflow = self.ctx.workflows.create(
            self.project_id, "E2E ranking", config={
                "research": {"enabled": True, "query": "Workflow evidence",
                             "capability": "web_search", "limit": 10,
                             "min_results": 2},
                "ranking": {"enabled": True, "format": "custom",
                            "entry_count": 2, "orientation": "vertical",
                            "discover": True, "suggest_order": True},
                "render": {"enabled": True, "narration": False,
                           "captions": True, "content_preset": "general"},
                "qc": {"enabled": True, "require_pass": True},
                "review": {"enabled": True, "required": True},
                "publish": {"enabled": False},
                "analytics": {"enabled": True, "required": False},
            })["workflow"]
        first = self.ctx.workflows.run_now(self.project_id, workflow["id"])
        self.assertEqual(first["workflow"]["status"], "PAUSED",
                         first["workflow"].get("error"))
        self.assertEqual(first["workflow"]["error"]["code"], "SCORES_REQUIRED")
        ranking_stage = next(item for item in first["workflow"]["stages"]
                             if item["id"] == "ranking")
        ranking_id = ranking_stage["result"]["ranking_id"]
        ranking = self.ctx.rankings.get(self.project_id, ranking_id)
        self.assertEqual(len(ranking["candidates"]), 2)
        self.assertEqual(len(ranking["candidates"][0]["source_ids"]), 1)
        criterion = ranking["criteria"][0]["id"]
        for candidate in ranking["candidates"]:
            self.ctx.rankings.update_candidate(
                self.project_id, ranking_id, candidate["id"],
                {"scores": {criterion: 5.0}})

        second = self.ctx.workflows.run_now(self.project_id, workflow["id"])
        self.assertEqual(second["workflow"]["status"],
                         "WAITING_FOR_APPROVAL",
                         second["workflow"].get("error"))
        render_stage = next(item for item in second["workflow"]["stages"]
                            if item["id"] == "render")
        render_id = render_stage["result"]["render_id"]
        self.assertTrue(os.path.isfile(render_stage["result"]["path"]))
        self.assertTrue(render_stage["result"]["qc"]["passed"])
        asset_ids = {item["id"] for item in
                     self.ctx.assets.list(self.project_id)["assets"]}
        output_assets = [item for item in
                         self.ctx.assets.list(self.project_id)["assets"]
                         if item.get("related_to") == render_id]
        self.assertTrue(output_assets)
        self.assertTrue(asset_ids)

        self.ctx.reviews.decide(
            self.project_id, "clip", render_id, "approved", "E2E reviewer",
            "approved local workflow")
        third = self.ctx.workflows.run_now(self.project_id, workflow["id"])
        self.assertEqual(third["workflow"]["status"], "COMPLETED")
        analytics_stage = next(item for item in third["workflow"]["stages"]
                               if item["id"] == "analytics")
        self.assertEqual(analytics_stage["status"], "SKIPPED")
        self.assertEqual(analytics_stage["result"]["workflow_id"],
                         workflow["id"])
        self.assertIn("publication_id", analytics_stage["result"])


if __name__ == "__main__":
    unittest.main()
