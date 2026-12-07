"""Milestone A2: one authoritative review-decision system.

Covers the canonical store, the vocabulary, conflict protection, and the
idempotent migration of both legacy stores (`hub_reviews.json` and the EDL
review block) without losing a decision.
"""
import json
import os
import tempfile
import unittest

from core.errors import EngineError, InvalidParamsError
from services.editor_service import EditorService
from services.projects_service import ProjectsService
from services.review_service import ReviewService
from services.settings_service import SettingsService
from services.storage_service import StorageService


class _FakeRender:
    def list_renders(self, project_id):
        directory = os.path.join(self.projects_dir, project_id, "output")
        if not os.path.isdir(directory):
            return []
        return []


class ReviewServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.settings = SettingsService(self.root)
        self.settings.update({"data_root": os.path.join(self.root, "workspace")})
        self.storage = StorageService(self.settings)
        self.storage.ensure_structure()
        self.projects = ProjectsService(self.storage)
        self.reviews = ReviewService(self.storage, self.projects)
        self.project = self.projects.create("Review target")
        self.pid = self.project["id"]

    # ------------------------------------------------------------- canonical
    def test_decision_is_recorded_with_reviewer_timestamp_and_note(self):
        record = self.reviews.decide(self.pid, "clip", "r-1", "approved",
                                     "john", "looks good")
        self.assertEqual(record["status"], "approved")
        self.assertEqual(record["decided_by"], "john")
        self.assertEqual(record["note"], "looks good")
        self.assertTrue(record["decided_at"])
        self.assertEqual(record["revision"], 1)
        self.assertEqual(self.reviews.status(self.pid, "clip", "r-1"), "approved")

    def test_vocabulary_accepts_legacy_spellings(self):
        record = self.reviews.decide(self.pid, "clip", "r-1", "sent_back", "john")
        self.assertEqual(record["status"], "needs_revision")
        record = self.reviews.decide(self.pid, "project", self.pid,
                                     "not_reviewed", "john")
        self.assertEqual(record["status"], "pending")

    def test_unknown_decision_rejected(self):
        with self.assertRaises(InvalidParamsError):
            self.reviews.decide(self.pid, "clip", "r-1", "maybe", "john")

    def test_reviewer_required(self):
        with self.assertRaises(InvalidParamsError):
            self.reviews.decide(self.pid, "clip", "r-1", "approved", "  ")

    def test_repeated_decision_is_idempotent(self):
        first = self.reviews.decide(self.pid, "clip", "r-1", "approved",
                                    "john", "ok")
        again = self.reviews.decide(self.pid, "clip", "r-1", "approved",
                                    "john", "ok")
        self.assertEqual(first["revision"], 1)
        self.assertEqual(again["revision"], 1)
        self.assertEqual(len(again["history"]), 1)

    def test_new_decision_appends_history_and_keeps_previous(self):
        self.reviews.decide(self.pid, "clip", "r-1", "approved", "john", "ok")
        record = self.reviews.decide(self.pid, "clip", "r-1", "needs_revision",
                                     "ana", "cut is too fast")
        self.assertEqual(record["status"], "needs_revision")
        self.assertEqual(record["revision"], 2)
        self.assertEqual(len(record["history"]), 2)
        self.assertEqual(record["history"][0]["status"], "approved")
        self.assertEqual(record["history"][0]["note"], "ok")
        self.assertEqual(record["history"][1]["previous_status"], "approved")
        self.assertEqual(record["first_decided_by"], "john")

    def test_stale_decision_is_a_conflict_not_an_overwrite(self):
        self.reviews.decide(self.pid, "clip", "r-1", "approved", "john")
        with self.assertRaises(EngineError) as caught:
            self.reviews.decide(self.pid, "clip", "r-1", "rejected", "ana",
                                expected_revision=0)
        self.assertEqual(caught.exception.code, "REVIEW_CONFLICT")
        self.assertEqual(self.reviews.status(self.pid, "clip", "r-1"), "approved")
        # The correct revision still works.
        record = self.reviews.decide(self.pid, "clip", "r-1", "rejected", "ana",
                                     expected_revision=1)
        self.assertEqual(record["revision"], 2)

    def test_counts_and_pending_view(self):
        self.reviews.decide(self.pid, "clip", "r-1", "approved", "john")
        self.reviews.decide(self.pid, "clip", "r-2", "pending", "john")
        self.reviews.decide(self.pid, "clip", "r-3", "needs_revision", "john")
        counts = self.reviews.summary(self.pid)
        self.assertEqual(counts["approved"], 1)
        self.assertEqual(counts["pending"], 1)
        self.assertEqual(counts["needs_revision"], 1)
        self.assertEqual(counts["total"], 3)
        self.assertEqual(len(self.reviews.pending_items()), 2)

    def test_decisions_survive_a_new_service_instance(self):
        self.reviews.decide(self.pid, "clip", "r-1", "approved", "john")
        reopened = ReviewService(self.storage, self.projects)
        self.assertEqual(reopened.status(self.pid, "clip", "r-1"), "approved")

    # ------------------------------------------------------------- migration
    def _write_edl(self, review, segments=None):
        directory = os.path.join(self.storage.data_root, "projects", self.pid)
        path = os.path.join(directory, "edit.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({
                "schema_version": 1, "project_id": self.pid,
                "segments": segments if segments is not None else [{
                    "id": "s1", "clip_id": "c1", "source_start": 0.0,
                    "source_end": 5.0, "enabled": True,
                    "crop": {"mode": "auto"}, "captions": {"enabled": True,
                    "preset": "clean"}, "overlays": [], "audio_gain_db": 0.0}],
                "history": {"undo": [], "redo": []}, "review": review,
            }, handle)
        return path

    def test_edl_approval_is_migrated_with_its_history(self):
        self._write_edl({
            "status": "approved", "decided_by": "ana",
            "decided_at": "2026-01-02T03:04:05Z", "note": "ship it",
            "history": [
                {"decision": "sent_back", "reviewer": "john",
                 "at": "2026-01-01T00:00:00Z", "note": "tighten"},
                {"decision": "approved", "reviewer": "ana",
                 "at": "2026-01-02T03:04:05Z", "note": "ship it"},
            ],
        })
        report = self.reviews.migrate_all()
        self.assertTrue(report["projects"][0]["edl"])
        record = self.reviews.project_record(self.pid)
        self.assertEqual(record["status"], "approved")
        self.assertEqual(record["decided_by"], "ana")
        self.assertEqual(record["decided_at"], "2026-01-02T03:04:05Z")
        self.assertEqual(len(record["history"]), 2)
        self.assertEqual(record["history"][0]["status"], "needs_revision")

    def test_edl_migration_is_idempotent(self):
        self._write_edl({"status": "approved", "decided_by": "ana",
                         "decided_at": "2026-01-02T03:04:05Z", "note": "",
                         "history": []})
        self.reviews.migrate_all()
        first = self.reviews.project_record(self.pid)
        second_report = self.reviews.migrate_all()
        second = self.reviews.project_record(self.pid)
        self.assertEqual(first["revision"], second["revision"])
        self.assertEqual(len(second["history"]), 1)
        self.assertEqual(second_report["hub_migrated"], 0)

    def test_canonical_decision_wins_over_legacy_edl(self):
        self.reviews.decide(self.pid, "project", self.pid, "rejected", "john")
        self._write_edl({"status": "approved", "decided_by": "ana",
                         "decided_at": "2026-01-02T03:04:05Z",
                         "history": []})
        self.reviews.migrate_project(self.pid)
        self.assertEqual(self.reviews.status(self.pid, "project", self.pid),
                         "rejected")

    def test_hub_decisions_are_migrated_and_legacy_file_is_preserved(self):
        os.makedirs(os.path.join(self.storage.data_root, "output", self.pid),
                    exist_ok=True)
        with open(os.path.join(self.storage.data_root, "output", self.pid,
                               "r-abc.json"), "w", encoding="utf-8") as handle:
            json.dump({"id": "r-abc", "status": "completed"}, handle)
        hub_path = os.path.join(self.storage.data_root, "projects",
                                "hub_reviews.json")
        with open(hub_path, "w", encoding="utf-8") as handle:
            json.dump({"r-abc": {"status": "rejected", "reviewer": "john",
                                 "note": "logo cut off",
                                 "at": "2026-02-03T04:05:06Z"}}, handle)
        report = self.reviews.migrate_all()
        self.assertEqual(report["hub_migrated"], 1)
        record = self.reviews.get(self.pid, "clip", "r-abc")
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(record["note"], "logo cut off")
        self.assertTrue(record.get("migrated"))
        self.assertFalse(os.path.exists(hub_path))
        archived = os.path.join(self.storage.data_root, "projects",
                                "hub_reviews.migrated.json")
        self.assertTrue(os.path.isfile(archived))
        # Running it again changes nothing and duplicates nothing.
        self.reviews.migrate_all()
        self.assertEqual(len(self.reviews.list_for_project(self.pid)["items"]), 1)

    def test_unplaceable_hub_decision_is_preserved_as_orphan(self):
        hub_path = os.path.join(self.storage.data_root, "projects",
                                "hub_reviews.json")
        with open(hub_path, "w", encoding="utf-8") as handle:
            json.dump({"r-gone": {"status": "approved", "reviewer": "john"}},
                      handle)
        report = self.reviews.migrate_all()
        self.assertEqual(report["orphans"], 1)
        orphans_path = os.path.join(self.storage.data_root, "projects",
                                    "review_orphans.json")
        with open(orphans_path, "r", encoding="utf-8") as handle:
            orphans = json.load(handle)
        self.assertEqual(orphans["r-gone"]["status"], "approved")

    # -------------------------------------------------------- editor wiring
    def _editor(self):
        return EditorService(
            self.settings, self.storage, self.projects, None, None, None,
            review_service=self.reviews)

    def test_editor_and_canonical_store_share_one_decision(self):
        editor = self._editor()
        self._write_edl({"status": "not_reviewed", "history": []})
        view = editor.decide(self.pid, "approved", "john", "great")
        self.assertEqual(view["review"]["status"], "approved")
        self.assertEqual(view["review"]["canonical_status"], "approved")
        self.assertEqual(self.reviews.status(self.pid, "project", self.pid),
                         "approved")
        # Re-reading the review returns the same canonical decision even if the
        # EDL block was written by an older build.
        self._write_edl({"status": "not_reviewed", "history": []})
        self.assertEqual(editor.get_review(self.pid)["status"], "approved")

    def test_editor_reset_keeps_the_decision_in_history(self):
        self.projects.set_source_media(self.pid, {"duration_s": 30.0, "path": ""})
        editor = self._editor()
        self._write_edl({"status": "not_reviewed", "history": []})
        editor.decide(self.pid, "approved", "john")
        view = editor.apply(self.pid, [
            {"op": "enabled",
             "args": {"segment_id": "s1", "enabled": False}}])
        self.assertEqual(view["review"]["status"], "not_reviewed")
        record = self.reviews.project_record(self.pid)
        self.assertEqual(record["status"], "pending")
        self.assertEqual([h["status"] for h in record["history"]],
                         ["approved", "pending"])
        self.assertIn("superseded", record["history"][-1]["note"])


if __name__ == "__main__":
    unittest.main()
