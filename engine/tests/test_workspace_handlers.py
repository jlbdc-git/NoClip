"""Milestone A2 handler-level tests: the RPC surface the Flutter UI calls."""
import json
import os
import tempfile
import unittest

from core.errors import InvalidParamsError, NotFoundError
from engine import (
    EngineContext,
    h_assets_delete,
    h_assets_list,
    h_assets_reconcile,
    h_projects_create,
    h_projects_overview,
    h_queue_history,
    h_research_add,
    h_research_delete,
    h_research_get,
    h_review_decide,
    h_review_get,
    h_review_list,
    h_review_migrate,
    h_reviewhub_decide,
    h_reviewhub_list,
)


class WorkspaceHandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = EngineContext(self.tmp.name)
        self.addCleanup(self.ctx.close)
        self.project = h_projects_create({"name": "Workspace"}, self.ctx)["project"]
        self.pid = self.project["id"]

    def _render(self, render_id="r-1", status="completed"):
        output_dir = os.path.join(self.ctx.data_root, "output", self.pid)
        os.makedirs(output_dir, exist_ok=True)
        path = os.path.join(output_dir, f"{render_id}.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"id": render_id, "status": status,
                       "origin": "clip", "output": {}}, handle)
        return path

    def _edl(self):
        path = os.path.join(self.ctx.data_root, "projects", self.pid,
                            "edit.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"schema_version": 1, "project_id": self.pid,
                       "segments": [{"id": "s1", "source_start": 0.0,
                                     "source_end": 3.0, "enabled": True}],
                       "history": {"undo": [], "redo": []},
                       "review": {"status": "not_reviewed", "history": []}},
                      handle)

    # ------------------------------------------------------------------ assets
    def test_assets_list_is_empty_but_valid_for_a_new_project(self):
        result = h_assets_list({"project_id": self.pid}, self.ctx)
        self.assertEqual(result["assets"], [])
        self.assertEqual(result["missing"], 0)

    def test_assets_reconcile_registers_the_imported_source(self):
        source = os.path.join(self.ctx.data_root, "sources", self.pid, "src.mp4")
        os.makedirs(os.path.dirname(source), exist_ok=True)
        with open(source, "wb") as handle:
            handle.write(b"\x00" * 32)
        self.ctx.projects.set_source_media(self.pid, {
            "path": source, "filename": "src.mp4", "duration_s": 10.0,
            "copied": True})
        result = h_assets_reconcile({"project_id": self.pid}, self.ctx)
        self.assertEqual(result["summary"]["total"], 1)
        listing = h_assets_list({"project_id": self.pid}, self.ctx)
        asset = listing["assets"][0]
        self.assertEqual(asset["type"], "imported_media")
        h_assets_delete({"project_id": self.pid, "asset_id": asset["id"]},
                        self.ctx)
        self.assertFalse(os.path.isfile(source))

    def test_assets_require_a_real_project(self):
        with self.assertRaises(NotFoundError):
            h_assets_list({"project_id": "p-missing"}, self.ctx)

    # ---------------------------------------------------------------- research
    def test_research_round_trip(self):
        added = h_research_add({"project_id": self.pid, "kind": "topics",
                                "title": "Hook analysis"}, self.ctx)["item"]
        self.assertEqual(added["title"], "Hook analysis")
        document = h_research_get({"project_id": self.pid}, self.ctx)["research"]
        self.assertEqual(document["topics"][0]["id"], added["id"])
        h_research_delete({"project_id": self.pid, "kind": "topics",
                           "id": added["id"]}, self.ctx)
        self.assertEqual(
            h_research_get({"project_id": self.pid}, self.ctx)["research"]["topics"],
            [])

    def test_research_rejects_unknown_kind(self):
        with self.assertRaises(InvalidParamsError):
            h_research_add({"project_id": self.pid, "kind": "rumours",
                            "title": "x"}, self.ctx)

    # ----------------------------------------------------------------- reviews
    def test_review_list_and_decide_share_one_record(self):
        self._edl()
        h_review_decide({"project_id": self.pid, "decision": "approved",
                         "reviewer": "john", "note": "ok"}, self.ctx)
        listing = h_review_list({"project_id": self.pid}, self.ctx)
        self.assertEqual(listing["counts"]["approved"], 1)
        self.assertEqual(listing["items"][0]["decided_by"], "john")
        self.assertEqual(h_review_get({"project_id": self.pid},
                                      self.ctx)["review"]["status"], "approved")

    def test_review_stale_revision_is_rejected(self):
        self._edl()
        h_review_decide({"project_id": self.pid, "decision": "approved",
                         "reviewer": "john"}, self.ctx)
        with self.assertRaises(Exception) as caught:
            h_review_decide({"project_id": self.pid, "decision": "rejected",
                             "reviewer": "ana", "expected_revision": 0},
                            self.ctx)
        self.assertEqual(getattr(caught.exception, "code", ""), "REVIEW_CONFLICT")

    def test_hub_and_editor_read_the_same_decision(self):
        self._edl()
        self._render("r-1")
        h_reviewhub_decide({"render_id": "r-1", "decision": "rejected",
                            "reviewer": "ana", "note": "logo cut"},
                           self.ctx)
        items = h_reviewhub_list({}, self.ctx)["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["hub_status"], "rejected")
        self.assertEqual(items[0]["review_status"], "rejected")
        self.assertEqual(items[0]["review_note"], "logo cut")
        record = self.ctx.reviews.get(self.pid, "clip", "r-1")
        self.assertEqual(record["decided_by"], "ana")
        # The canonical decision is visible from the project-level API too.
        listing = h_review_list({"project_id": self.pid}, self.ctx)
        self.assertEqual(listing["counts"]["rejected"], 1)

    def test_deciding_an_edit_render_writes_the_project_record_only(self):
        self._edl()
        self._render("e-1")
        with open(os.path.join(self.ctx.data_root, "output", self.pid,
                               "e-1.json"), "w", encoding="utf-8") as handle:
            json.dump({"id": "e-1", "status": "completed",
                       "origin": "editor", "output": {}}, handle)
        result = h_reviewhub_decide({"render_id": "e-1",
                                     "decision": "approved",
                                     "reviewer": "john"}, self.ctx)
        self.assertEqual(result["target"], "project")
        self.assertEqual(
            self.ctx.reviews.status(self.pid, "project", self.pid), "approved")
        # No contradictory second record for the identical cut.
        self.assertIsNone(self.ctx.reviews.get(self.pid, "clip", "e-1"))
        items = h_reviewhub_list({}, self.ctx)["items"]
        self.assertEqual(items[0]["hub_status"], "approved")
        self.assertEqual(items[0]["review_status"], "approved")

    def test_a_standalone_clip_does_not_inherit_the_project_verdict(self):
        self._edl()
        h_review_decide({"project_id": self.pid, "decision": "approved",
                         "reviewer": "john"}, self.ctx)
        self._render("r-1")
        items = h_reviewhub_list({}, self.ctx)["items"]
        self.assertEqual(items[0]["hub_status"], "ready_review")
        self.assertEqual(items[0]["project_review_status"], "approved")

    def test_hub_needs_revision_vocabulary(self):
        self._render("r-2")
        result = h_reviewhub_decide({"render_id": "r-2",
                                     "decision": "needs_revision",
                                     "reviewer": "user"}, self.ctx)
        self.assertEqual(result["status"], "needs_revision")
        items = h_reviewhub_list({"project_id": self.pid}, self.ctx)["items"]
        self.assertEqual(items[0]["hub_status"], "needs_revision")

    def test_hub_decision_for_a_deleted_render_is_refused(self):
        with self.assertRaises(NotFoundError):
            h_reviewhub_decide({"render_id": "r-nope", "decision": "approved"},
                               self.ctx)

    def test_hub_list_can_be_scoped_to_one_project(self):
        self._render("r-1")
        other = h_projects_create({"name": "Other"}, self.ctx)["project"]
        items = h_reviewhub_list({"project_id": other["id"]}, self.ctx)["items"]
        self.assertEqual(items, [])

    def test_migration_handler_is_idempotent(self):
        first = h_review_migrate({}, self.ctx)["migration"]
        second = h_review_migrate({}, self.ctx)["migration"]
        self.assertEqual(second["hub_migrated"], 0)
        self.assertIn("projects", first)

    # ------------------------------------------------------------ overview
    def test_projects_overview_reports_real_counts(self):
        source = os.path.join(self.ctx.data_root, "sources", self.pid, "src.mp4")
        os.makedirs(os.path.dirname(source), exist_ok=True)
        with open(source, "wb") as handle:
            handle.write(b"\x00" * 32)
        self.ctx.projects.set_source_media(self.pid, {
            "path": source, "filename": "src.mp4", "duration_s": 10.0,
            "copied": True})
        self.ctx.assets.reconcile(self.pid)
        self._edl()
        h_review_decide({"project_id": self.pid, "decision": "approved",
                         "reviewer": "john"}, self.ctx)
        overview = h_projects_overview({}, self.ctx)["projects"]
        entry = next(item for item in overview
                     if item["project_id"] == self.pid)
        self.assertEqual(entry["review"]["approved"], 1)
        self.assertEqual(entry["assets"]["total"], 1)
        self.assertEqual(entry["jobs"]["active"], 0)
        self.assertEqual(entry["published"], 0)

    # --------------------------------------------------------------- history
    def test_queue_history_handler(self):
        self.ctx.queue.enqueue("render", self.pid, {})
        result = h_queue_history({"project_id": self.pid}, self.ctx)
        self.assertEqual(result["total"], 0)
        with self.assertRaises(InvalidParamsError):
            h_queue_history({"limit": "ten"}, self.ctx)


if __name__ == "__main__":
    unittest.main()
