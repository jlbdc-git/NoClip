"""Publication ledger contract: state machine, durability, isolation, safety.

These tests exist because the engine used to upload without keeping any
record: the review hub reported a hardcoded `published: None` and a published
clip was indistinguishable from an unreviewed one. Every guarantee the
publishing UI makes now rests on this file.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from core.errors import EngineError, InvalidParamsError, NotFoundError
from services.publication_service import (
    ALLOWED_TRANSITIONS,
    STATES,
    PublicationService,
)
from services.settings_service import SettingsService


class PublicationLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = SettingsService(self.tmp.name)
        self.service = PublicationService(self.settings)
        self.project = "p20260101000000-aaaaaa"
        self.render = "r-20260101010101-c001"

    def _ledger(self, project_id=None) -> dict:
        path = self.service.ledger_path(project_id or self.project)
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    # ------------------------------------------------------------- creation
    def test_creating_a_record_persists_it_immediately(self):
        record = self.service.create(self.project, self.render,
                                     {"title": "Roast", "privacyStatus": "public"})
        self.assertEqual(record["state"], "DRAFT")
        self.assertTrue(os.path.isfile(self.service.ledger_path(self.project)))
        on_disk = self._ledger()
        self.assertEqual(len(on_disk["items"]), 1)
        self.assertEqual(on_disk["items"][0]["title"], "Roast")
        self.assertEqual(on_disk["items"][0]["privacy_status"], "public")

    def test_creating_twice_for_one_render_does_not_duplicate_it(self):
        first = self.service.create(self.project, self.render, {"title": "A"})
        second = self.service.create(self.project, self.render, {"title": "B"})
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self._ledger()["items"]), 1)

    def test_a_new_record_is_made_after_a_failure(self):
        first = self.service.create(self.project, self.render, {"title": "A"})
        self.service.fail(self.project, first["id"], "YT_NETWORK_ERROR", "boom")
        second = self.service.create(self.project, self.render, {"title": "A"})
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(self._ledger()["items"]), 2)

    # ------------------------------------------------------- state machine
    def test_the_happy_path_reaches_published(self):
        record = self.service.create(self.project, self.render, {"title": "A"})
        pid = record["id"]
        for state in ("QUEUED", "UPLOADING", "UPLOADED", "PROCESSING",
                      "PUBLISHED"):
            record = self.service.transition(self.project, pid, state,
                                             video_id="abc123" if state == "UPLOADED" else record.get("video_id"))
        self.assertEqual(record["state"], "PUBLISHED")
        self.assertEqual(record["video_id"], "abc123")
        self.assertTrue(record["uploaded_at"])
        self.assertTrue(record["published_at"])
        self.assertTrue(record["upload_started_at"])

    def test_published_is_terminal_and_cannot_be_reopened(self):
        record = self.service.create(self.project, self.render, {"title": "A"})
        pid = record["id"]
        for state in ("QUEUED", "UPLOADING", "UPLOADED", "PUBLISHED"):
            self.service.transition(self.project, pid, state)
        self.assertEqual(ALLOWED_TRANSITIONS["PUBLISHED"], frozenset())
        for illegal in ("UPLOADING", "DRAFT", "PROCESSING", "FAILED"):
            with self.assertRaises(EngineError) as caught:
                self.service.transition(self.project, pid, illegal)
            self.assertEqual(caught.exception.code,
                             "PUBLICATION_STATE_MISMATCH")

    def test_impossible_transitions_are_refused(self):
        record = self.service.create(self.project, self.render, {"title": "A"})
        pid = record["id"]
        for illegal in ("PUBLISHED", "PROCESSING", "UPLOADED"):
            with self.assertRaises(EngineError) as caught:
                self.service.transition(self.project, pid, illegal)
            self.assertEqual(caught.exception.code,
                             "PUBLICATION_STATE_MISMATCH")
        with self.assertRaises(InvalidParamsError):
            self.service.transition(self.project, pid, "NOT_A_STATE")

    def test_every_advertised_state_is_reachable_or_terminal(self):
        reachable = set()
        for edges in ALLOWED_TRANSITIONS.values():
            reachable |= set(edges)
        self.assertEqual(set(ALLOWED_TRANSITIONS), set(STATES))
        self.assertEqual(reachable | {"DRAFT"}, set(STATES))

    def test_unknown_publication_id_is_a_not_found(self):
        with self.assertRaises(NotFoundError):
            self.service.transition(self.project, "pub-missing", "QUEUED")

    # --------------------------------------------------------- upload facts
    def test_an_upload_without_a_video_id_is_never_recorded(self):
        with self.assertRaises(EngineError) as caught:
            self.service.record_upload(self.project, self.render, {})
        self.assertEqual(caught.exception.code, "PUBLICATION_NO_VIDEO_ID")
        self.assertFalse(os.path.isfile(self.service.ledger_path(self.project)))

    def test_a_confirmed_upload_records_video_channel_and_timestamps(self):
        record = self.service.record_upload(
            self.project, self.render,
            {"video_id": "vid-1", "bytes_sent": 4096},
            {"title": "A", "privacyStatus": "unlisted"},
            {"id": "chan-9", "title": "My Channel"})
        self.assertEqual(record["state"], "UPLOADED")
        self.assertEqual(record["video_id"], "vid-1")
        self.assertEqual(record["channel_id"], "chan-9")
        self.assertEqual(record["channel_title"], "My Channel")
        self.assertEqual(record["privacy_status"], "unlisted")
        stored = self._ledger()["items"][0]
        self.assertEqual(stored["video_id"], "vid-1")

    def test_publishing_the_same_render_twice_is_refused(self):
        record = self.service.record_upload(self.project, self.render,
                                            {"video_id": "vid-1"})
        self.service.transition(self.project, record["id"], "PROCESSING")
        self.service.transition(self.project, record["id"], "PUBLISHED")
        with self.assertRaises(EngineError) as caught:
            self.service.record_upload(self.project, self.render,
                                       {"video_id": "vid-2"})
        self.assertEqual(caught.exception.code, "PUBLICATION_STATE_MISMATCH")

    def test_processing_probe_drives_the_state(self):
        record = self.service.record_upload(self.project, self.render,
                                            {"video_id": "vid-1"})
        self.service.apply_processing_state(
            self.project, record["id"], {"state": "processing"})
        self.assertEqual(
            self.service.get(self.project, record["id"])["state"], "PROCESSING")
        self.service.apply_processing_state(
            self.project, record["id"], {"state": "processed"})
        published = self.service.get(self.project, record["id"])
        self.assertEqual(published["state"], "PUBLISHED")
        self.assertTrue(published["published_at"])

    def test_a_failed_probe_records_the_reason(self):
        record = self.service.record_upload(self.project, self.render,
                                            {"video_id": "vid-1"})
        self.service.apply_processing_state(
            self.project, record["id"],
            {"state": "failed", "detail": "invalid file format"})
        stored = self.service.get(self.project, record["id"])
        self.assertEqual(stored["state"], "FAILED")
        self.assertIn("invalid file format", stored["error"]["message"])

    def test_a_timeout_does_not_invent_a_terminal_state(self):
        record = self.service.record_upload(self.project, self.render,
                                            {"video_id": "vid-1"})
        self.service.apply_processing_state(
            self.project, record["id"], {"state": "processing"})
        self.service.apply_processing_state(
            self.project, record["id"], {"state": "timeout"})
        self.assertEqual(
            self.service.get(self.project, record["id"])["state"], "PROCESSING")

    # --------------------------------------------------------------- safety
    def test_credentials_are_never_written_to_the_ledger(self):
        record = self.service.create(
            self.project, self.render,
            {"title": "A", "access_token": "ya29.secret",
             "nested": {"refresh_token": "1//secret", "keep": "visible"},
             "client_secret": "GOCSPX-secret"})
        raw = open(self.service.ledger_path(self.project),
                   encoding="utf-8").read()
        self.assertNotIn("ya29.secret", raw)
        self.assertNotIn("1//secret", raw)
        self.assertNotIn("GOCSPX-secret", raw)
        self.assertIn("visible", raw)
        self.assertEqual(record["title"], "A")

    def test_a_traversal_project_id_is_refused(self):
        for bad in ("../evil", "a/b", "", "x" * 65, "..\\evil"):
            with self.assertRaises((InvalidParamsError, ValueError)):
                self.service.create(bad, self.render, {"title": "A"})

    # -------------------------------------------------- durability/isolation
    def test_records_survive_a_restart(self):
        record = self.service.record_upload(self.project, self.render,
                                            {"video_id": "vid-1"},
                                            {"title": "A"})
        fresh = PublicationService(SettingsService(self.tmp.name))
        reloaded = fresh.get(self.project, record["id"])
        self.assertEqual(reloaded["video_id"], "vid-1")
        self.assertEqual(reloaded["state"], "UPLOADED")

    def test_projects_do_not_share_a_ledger(self):
        other = "p20260101000000-bbbbbb"
        self.service.create(self.project, self.render, {"title": "A"})
        self.assertEqual(self.service.list_for_project(other)["items"], [])
        self.service.create(other, self.render, {"title": "B"})
        self.assertEqual(len(self.service.list_for_project(self.project)["items"]), 1)
        self.assertEqual(len(self.service.list_for_project(other)["items"]), 1)
        self.assertNotEqual(self.service.ledger_path(self.project),
                            self.service.ledger_path(other))

    def test_an_interrupted_upload_is_marked_for_retry_not_left_live(self):
        # A crash mid-upload: bytes were moving and nothing was confirmed.
        uploading = self.service.create(self.project, self.render,
                                        {"title": "A"})
        self.service.transition(self.project, uploading["id"], "QUEUED")
        self.service.transition(self.project, uploading["id"], "UPLOADING")
        queued = self.service.create(self.project, "r-other", {"title": "B"})
        self.service.transition(self.project, queued["id"], "QUEUED")
        # ...and one upload YouTube HAD accepted, still transcoding.
        accepted = self.service.record_upload(self.project, "r-third",
                                              {"video_id": "vid-3"})
        self.service.transition(self.project, accepted["id"], "PROCESSING")

        fresh = PublicationService(SettingsService(self.tmp.name))
        report = fresh.recover_interrupted()
        recovered_ids = {entry["id"] for entry in report["recovered"]}
        self.assertEqual(recovered_ids, {uploading["id"], queued["id"]})
        for publication_id in recovered_ids:
            record = fresh.get(self.project, publication_id)
            self.assertEqual(record["state"], "RETRYING")
            self.assertEqual(record["error"]["code"], "INTERRUPTED")
        # The accepted upload keeps its video id and is only queued for a poll.
        still_processing = fresh.get(self.project, accepted["id"])
        self.assertEqual(still_processing["state"], "PROCESSING")
        self.assertEqual(still_processing["video_id"], "vid-3")
        self.assertEqual([entry["video_id"] for entry in report["needs_poll"]],
                         ["vid-3"])

    def test_recovery_leaves_finished_work_alone(self):
        record = self.service.record_upload(self.project, self.render,
                                            {"video_id": "vid-1"})
        self.service.transition(self.project, record["id"], "PROCESSING")
        self.service.transition(self.project, record["id"], "PUBLISHED")
        report = self.service.recover_interrupted()
        self.assertEqual(report["recovered"], [])
        self.assertEqual(
            self.service.get(self.project, record["id"])["state"], "PUBLISHED")

    def test_a_corrupt_ledger_is_quarantined_not_fatal(self):
        self.service.create(self.project, self.render, {"title": "A"})
        path = self.service.ledger_path(self.project)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{ not json")
        items = self.service.list_for_project(self.project)["items"]
        self.assertEqual(items, [])
        self.assertTrue(os.path.isfile(path + ".corrupt"))
        # And the ledger is usable again.
        self.service.create(self.project, self.render, {"title": "B"})
        self.assertEqual(len(self.service.list_for_project(self.project)["items"]), 1)

    def test_no_temporary_files_are_left_behind(self):
        self.service.create(self.project, self.render, {"title": "A"})
        directory = os.path.dirname(self.service.ledger_path(self.project))
        leftovers = [name for name in os.listdir(directory)
                     if name.startswith(".") or name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_hub_summary_is_none_until_a_real_upload(self):
        self.assertIsNone(
            self.service.summary_for_render(self.project, self.render))
        self.service.record_upload(self.project, self.render,
                                   {"video_id": "vid-1"},
                                   {"title": "A"})
        summary = self.service.summary_for_render(self.project, self.render)
        self.assertEqual(summary["state"], "UPLOADED")
        self.assertEqual(summary["video_id"], "vid-1")


if __name__ == "__main__":
    unittest.main()
