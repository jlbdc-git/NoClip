"""Phase 5 editor service tests - persistence, undo/redo and review.

These run the real EditorService against a real EDL file on disk; only the
FFmpeg renderer and the projects store are lightweight stand-ins.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.errors import EngineError  # noqa: E402
from services.editor_service import (  # noqa: E402
    EditorService, segment_duration)

SOURCE_DURATION = 60.0


class _FakeSettings:
    def __init__(self, root):
        self.data_root = root

    def get(self, key):
        return None


class _FakeStorage:
    def __init__(self, root):
        self.data_root = root


class _FakeProjects:
    def __init__(self, root):
        self.projects_dir = os.path.join(root, "projects")
        os.makedirs(self.projects_dir, exist_ok=True)
        # render_edl refuses a project whose source media is missing on disk,
        # so the double points at a real (tiny) file.
        self.source_path = os.path.join(root, "source.mp4")
        with open(self.source_path, "wb") as handle:
            handle.write(b"\x00" * 64)

    def get(self, project_id):
        return {"id": project_id, "source_media": {
            "duration_s": SOURCE_DURATION, "path": self.source_path}}


class _FakeRender:
    def __init__(self):
        self.calls = []

    def render(self, job, project, clip, options):
        self.calls.append({"clip": clip, "options": options})
        return {"render_id": "r-" + clip["id"], "path": "C:/fake/x.mp4"}

    def _blackdetect(self, path):
        return {"passed": True, "issues": []}


class _FakeFfmpeg:
    def __init__(self):
        self.duration_s = 20.0

    def ffmpeg_path(self):
        return "ffmpeg"

    def probe(self, path):
        return {"video": {"width": 1080, "height": 1920},
                "duration_s": self.duration_s, "size_bytes": 500_000}


class _FakeJob:
    def __init__(self):
        self.updates = []

    def update(self, **kwargs):
        self.updates.append(kwargs)

    def check_cancel(self):
        return None


class EditorServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="editor-test-")
        self.addCleanup(self.tmp.cleanup)
        self.projects = _FakeProjects(self.tmp.name)
        self.render = _FakeRender()
        self.ffmpeg = _FakeFfmpeg()
        self.service = EditorService(
            _FakeSettings(self.tmp.name), _FakeStorage(self.tmp.name),
            self.projects, None, self.render, self.ffmpeg)
        self.pid = "p1"
        # The concat demuxer and its QC are exercised for real by
        # tests/editor_e2e_test.py; here we only assert what reaches FFmpeg.
        self._concat_calls = []

    def _render_edl(self):
        def fake_concat(job, project_id, rendered, cache_dir):
            self._concat_calls.append([r["segment_id"] for r in rendered])
            out = os.path.join(self.tmp.name, f"joined-{len(self._concat_calls)}.mp4")
            with open(out, "wb") as handle:
                handle.write(b"\x00" * 32_000)
            return out

        with mock.patch.object(EditorService, "_concat", side_effect=fake_concat):
            edl = self.service.get_edl(self.pid)
            self.ffmpeg.duration_s = sum(
                segment_duration(s) for s in edl["segments"] if s["enabled"])
            return self.service.render_edl(_FakeJob(), self.projects.get(self.pid))

    def _add(self, start=0.0, end=10.0, clip="c001"):
        return self.service.apply(self.pid, [{
            "op": "add",
            "args": {"clip_id": clip, "start": start, "end": end},
        }])

    # ------------------------------------------------------------- persistence
    def test_new_project_has_an_empty_edl(self):
        view = self.service.public_view(self.service.get_edl(self.pid))
        self.assertEqual(view["segments"], [])
        self.assertFalse(view["can_undo"])
        self.assertFalse(view["can_redo"])

    def test_apply_persists_and_is_visible_on_reload(self):
        self._add()
        reloaded = self.service.get_edl(self.pid)
        self.assertEqual(len(reloaded["segments"]), 1)
        self.assertTrue(self.service.public_view(reloaded)["can_undo"])

    def test_public_view_hides_the_history_stacks(self):
        self._add()
        view = self.service.public_view(self.service.get_edl(self.pid))
        self.assertNotIn("history", view)

    # ------------------------------------------------------------ undo / redo
    def test_undo_restores_the_previous_state(self):
        self._add(0.0, 10.0)
        self.service.apply(self.pid, [{"op": "trim", "args": {
            "segment_id": "s001", "start": 2.0, "end": 8.0}}])
        after = self.service.undo(self.pid)
        self.assertAlmostEqual(after["segments"][0]["source_start"], 0.0)
        self.assertAlmostEqual(after["segments"][0]["source_end"], 10.0)
        self.assertTrue(after["can_redo"])

    def test_redo_reapplies(self):
        self._add(0.0, 10.0)
        self.service.apply(self.pid, [{"op": "trim", "args": {
            "segment_id": "s001", "start": 2.0, "end": 8.0}}])
        self.service.undo(self.pid)
        after = self.service.redo(self.pid)
        self.assertAlmostEqual(after["segments"][0]["source_start"], 2.0)
        self.assertAlmostEqual(after["segments"][0]["source_end"], 8.0)

    def test_undo_without_history_is_rejected(self):
        with self.assertRaises(EngineError) as ctx:
            self.service.undo(self.pid)
        self.assertEqual(ctx.exception.code, "NOTHING_TO_UNDO")

    def test_redo_without_history_is_rejected(self):
        self._add()
        with self.assertRaises(EngineError) as ctx:
            self.service.redo(self.pid)
        self.assertEqual(ctx.exception.code, "NOTHING_TO_REDO")

    def test_a_failed_operation_leaves_the_edl_untouched(self):
        self._add()
        before = self.service.get_edl(self.pid)["segments"]
        with self.assertRaises(EngineError):
            self.service.apply(self.pid, [{"op": "trim", "args": {
                "segment_id": "s001", "start": 0.0, "end": 999.0}}])
        self.assertEqual(self.service.get_edl(self.pid)["segments"], before)

    def test_apply_requires_operations(self):
        with self.assertRaises(EngineError):
            self.service.apply(self.pid, [])

    # -------------------------------------------------------------- durations
    def test_total_duration_counts_enabled_segments_only(self):
        self._add(0.0, 10.0, "c001")
        self._add(20.0, 25.0, "c002")
        self.service.apply(self.pid, [{"op": "enabled", "args": {
            "segment_id": "s002", "enabled": False}}])
        view = self.service.public_view(self.service.get_edl(self.pid))
        self.assertAlmostEqual(view["total_duration_s"], 10.0)
        self.assertEqual(view["segment_count"], 2)
        self.assertEqual(view["enabled_count"], 1)

    # ----------------------------------------------------------------- render
    def test_render_passes_each_segment_to_the_renderer(self):
        self._add(0.0, 10.0, "c001")
        self.service.apply(self.pid, [
            {"op": "crop", "args": {"segment_id": "s001", "mode": "manual",
                                    "x_norm": 0.3, "zoom": 1.5}},
            {"op": "gain", "args": {"segment_id": "s001", "gain_db": -4.0}},
            {"op": "overlay_add", "args": {"segment_id": "s001",
                                           "overlay": {"text": "TITLE"}}},
        ])
        meta = self._render_edl()
        self.assertEqual(len(self.render.calls), 1)
        self.assertEqual(meta["status"], "completed")
        self.assertEqual(self._concat_calls, [["s001"]])
        options = self.render.calls[0]["options"]
        self.assertEqual(options["reframe"], "manual")
        self.assertAlmostEqual(options["manual_x_norm"], 0.3)
        self.assertAlmostEqual(options["audio_gain_db"], -4.0)
        self.assertEqual(options["overlays"][0]["text"], "TITLE")

    def test_render_skips_disabled_segments(self):
        self._add(0.0, 10.0, "c001")
        self._add(20.0, 25.0, "c002")
        self.service.apply(self.pid, [{"op": "enabled", "args": {
            "segment_id": "s002", "enabled": False}}])
        self._render_edl()
        self.assertEqual(len(self.render.calls), 1)
        self.assertEqual(self._concat_calls, [["s001"]])

    def test_render_follows_segment_order(self):
        self._add(0.0, 10.0, "c001")
        self._add(20.0, 25.0, "c002")
        self.service.apply(self.pid, [{"op": "move", "args": {
            "segment_id": "s002", "to_index": 0}}])
        self._render_edl()
        self.assertEqual([c["clip"]["id"] for c in self.render.calls],
                         ["s002", "s001"])
        self.assertEqual(self._concat_calls, [["s002", "s001"]])

    def test_render_of_an_empty_edit_is_rejected(self):
        with self.assertRaises(EngineError) as ctx:
            self.service.render_edl(_FakeJob(), self.projects.get(self.pid))
        self.assertEqual(ctx.exception.code, "EDIT_EMPTY")

    # ----------------------------------------------------------------- review
    def test_review_records_who_and_when(self):
        self._add()
        view = self.service.decide(self.pid, "approved", "casey", "looks good")
        review = view["review"]
        self.assertEqual(review["status"], "approved")
        self.assertEqual(review["decided_by"], "casey")
        self.assertTrue(review["decided_at"])
        self.assertEqual(review["history"][-1]["note"], "looks good")

    def test_review_requires_a_reviewer(self):
        self._add()
        with self.assertRaises(EngineError):
            self.service.decide(self.pid, "approved", "   ")

    def test_review_rejects_an_unknown_decision(self):
        self._add()
        with self.assertRaises(EngineError):
            self.service.decide(self.pid, "maybe", "casey")

    def test_send_back_and_reject_are_recorded(self):
        self._add()
        for decision in ("sent_back", "rejected"):
            view = self.service.decide(self.pid, decision, "casey", "note")
            self.assertEqual(view["review"]["status"], decision)

    def test_editing_invalidates_a_previous_approval(self):
        self._add()
        self.service.decide(self.pid, "approved", "casey")
        view = self.service.apply(self.pid, [{"op": "trim", "args": {
            "segment_id": "s001", "start": 1.0, "end": 9.0}}])
        self.assertEqual(view["review"]["status"], "not_reviewed",
                         "an edit after approval must force re-review")

    def test_undo_also_invalidates_a_previous_approval(self):
        self._add()
        self.service.decide(self.pid, "approved", "casey")
        self.service.undo(self.pid)
        self.assertEqual(self.service.get_review(self.pid)["status"],
                         "not_reviewed")

    def test_compliance_is_honestly_not_evaluated(self):
        self._add()
        self.service.decide(self.pid, "approved", "casey")
        review = self.service.get_review(self.pid)
        self.assertEqual(review["compliance"]["status"], "not_evaluated")
        self.assertTrue(review["render_blockers"],
                        "an approved render still cannot publish yet")

    def test_review_history_accumulates(self):
        self._add()
        self.service.decide(self.pid, "sent_back", "casey", "fix crop")
        self.service.decide(self.pid, "approved", "casey", "good now")
        review = self.service.get_review(self.pid)
        self.assertEqual([h["decision"] for h in review["history"]],
                         ["sent_back", "approved"])


if __name__ == "__main__":
    unittest.main()