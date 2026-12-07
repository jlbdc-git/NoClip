"""Phase 5 editor unit tests - pure EDL operations, undo/redo, review."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.errors import EngineError  # noqa: E402
from services.crop_planner import manual_crop_expression  # noqa: E402
from services.editor_service import (  # noqa: E402
    apply_operation,
    new_segment,
    op_add,
    op_add_overlay,
    op_delete,
    op_move,
    op_remove_overlay,
    op_set_captions,
    op_set_crop,
    op_set_enabled,
    op_set_gain,
    op_split,
    op_trim,
    segment_duration,
    segment_render_options,
)

SOURCE_DURATION = 60.0


def base_segments():
    return [
        new_segment("s001", "c001", 0.0, 10.0, 90.0),
        new_segment("s002", "c002", 20.0, 30.0, 70.0),
    ]


class OperationTests(unittest.TestCase):
    def test_add_appends_and_clamps_ids(self):
        segments = op_add([], "c001", 1.0, 9.0, SOURCE_DURATION)
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["id"], "s001")
        self.assertAlmostEqual(segment_duration(segments[0]), 8.0)

    def test_add_never_reuses_a_segment_id(self):
        segments = base_segments()
        segments = op_add(segments, "c003", 40.0, 50.0, SOURCE_DURATION)
        ids = [s["id"] for s in segments]
        self.assertEqual(len(ids), len(set(ids)), "segment ids must be unique")

    def test_add_after_a_specific_segment(self):
        segments = op_add(base_segments(), "c003", 40.0, 50.0, SOURCE_DURATION,
                          after_id="s001")
        self.assertEqual([s["id"] for s in segments], ["s001", "s003", "s002"])

    def test_add_rejects_a_window_outside_the_source(self):
        with self.assertRaises(EngineError) as ctx:
            op_add([], "c001", 50.0, 90.0, SOURCE_DURATION)
        self.assertEqual(ctx.exception.code, "INVALID_PARAMS")

    def test_add_rejects_a_sub_minimum_segment(self):
        with self.assertRaises(EngineError):
            op_add([], "c001", 5.0, 5.2, SOURCE_DURATION)

    def test_trim_moves_both_boundaries(self):
        segments = op_trim(base_segments(), "s001", 2.0, 8.0, SOURCE_DURATION)
        self.assertEqual(segments[0]["source_start"], 2.0)
        self.assertEqual(segments[0]["source_end"], 8.0)
        self.assertAlmostEqual(segment_duration(segments[0]), 6.0)

    def test_trim_does_not_mutate_the_input(self):
        original = base_segments()
        snapshot = [dict(s) for s in original]
        op_trim(original, "s001", 1.0, 5.0, SOURCE_DURATION)
        self.assertEqual(original[0]["source_start"], snapshot[0]["source_start"])

    def test_trim_rejects_unknown_segment(self):
        with self.assertRaises(EngineError) as ctx:
            op_trim(base_segments(), "nope", 1.0, 5.0, SOURCE_DURATION)
        self.assertEqual(ctx.exception.code, "NOT_FOUND")

    def test_split_creates_two_segments(self):
        segments = op_split(base_segments(), "s001", 5.0, SOURCE_DURATION)
        self.assertEqual(len(segments), 3)
        first, second = segments[0], segments[1]
        self.assertEqual(first["source_end"], 5.0)
        self.assertEqual(second["source_start"], 5.0)
        self.assertNotEqual(first["id"], second["id"])
        self.assertAlmostEqual(segment_duration(first) + segment_duration(second),
                               10.0, places=3)

    def test_split_point_must_be_inside_the_segment(self):
        for at in (0.0, 10.0, -1.0, 12.0):
            with self.assertRaises(EngineError):
                op_split(base_segments(), "s001", at, SOURCE_DURATION)

    def test_delete_removes_one_segment(self):
        segments = op_delete(base_segments(), "s001")
        self.assertEqual([s["id"] for s in segments], ["s002"])

    def test_delete_refuses_to_empty_the_edit(self):
        with self.assertRaises(EngineError):
            op_delete([new_segment("s001", "c001", 0, 5)], "s001")

    def test_move_reorders_segments(self):
        segments = op_move(base_segments(), "s002", 0)
        self.assertEqual([s["id"] for s in segments], ["s002", "s001"])

    def test_move_clamps_the_target_index(self):
        segments = op_move(base_segments(), "s001", 99)
        self.assertEqual([s["id"] for s in segments], ["s002", "s001"])

    def test_set_crop_manual(self):
        segments = op_set_crop(base_segments(), "s001", "manual", 0.25, 1.5)
        crop = segments[0]["crop"]
        self.assertEqual(crop["mode"], "manual")
        self.assertAlmostEqual(crop["x_norm"], 0.25)
        self.assertAlmostEqual(crop["zoom"], 1.5)

    def test_crop_validation(self):
        for mode, x, zoom in (("bogus", 0.5, 1.0), ("manual", 1.4, 1.0),
                              ("manual", 0.5, 0.5), ("manual", 0.5, 9.0)):
            with self.assertRaises(EngineError):
                op_set_crop(base_segments(), "s001", mode, x, zoom)

    def test_caption_preset_is_validated(self):
        with self.assertRaises(EngineError):
            op_set_captions(base_segments(), "s001", True, "sparkles")
        segments = op_set_captions(base_segments(), "s001", False, "bold")
        self.assertEqual(segments[0]["captions"],
                         {"enabled": False, "preset": "bold"})

    def test_audio_gain_is_bounded(self):
        segments = op_set_gain(base_segments(), "s001", -6.5)
        self.assertAlmostEqual(segments[0]["audio_gain_db"], -6.5)
        for bad in (-100.0, 50.0):
            with self.assertRaises(EngineError):
                op_set_gain(base_segments(), "s001", bad)

    def test_overlay_add_and_remove(self):
        segments = op_add_overlay(base_segments(), "s001",
                                  {"text": "HELLO", "size": 40, "x": 10, "y": 20})
        self.assertEqual(len(segments[0]["overlays"]), 1)
        self.assertEqual(segments[0]["overlays"][0]["text"], "HELLO")
        segments = op_remove_overlay(segments, "s001", 0)
        self.assertEqual(segments[0]["overlays"], [])

    def test_overlay_requires_text(self):
        with self.assertRaises(EngineError):
            op_add_overlay(base_segments(), "s001", {"text": "   "})

    def test_overlay_index_is_validated(self):
        with self.assertRaises(EngineError):
            op_remove_overlay(base_segments(), "s001", 3)

    def test_enable_disable_toggles_render_inclusion(self):
        segments = op_set_enabled(base_segments(), "s001", False)
        self.assertFalse(segments[0]["enabled"])


class ApplyOperationTests(unittest.TestCase):
    def _edl(self):
        return {"segments": base_segments(), "history": {"undo": [], "redo": []}}

    def test_unknown_operation_is_rejected(self):
        with self.assertRaises(EngineError) as ctx:
            apply_operation(self._edl(), {"op": "teleport"},
                            SOURCE_DURATION)
        self.assertEqual(ctx.exception.code, "INVALID_PARAMS")

    def test_every_operation_kind_dispatches(self):
        cases = [
            {"op": "trim", "args": {"segment_id": "s001", "start": 1.0, "end": 9.0}},
            {"op": "split", "args": {"segment_id": "s001", "at": 5.0}},
            {"op": "crop", "args": {"segment_id": "s001", "mode": "manual",
                                    "x_norm": 0.3, "zoom": 1.2}},
            {"op": "captions", "args": {"segment_id": "s001", "enabled": True,
                                        "preset": "bold"}},
            {"op": "gain", "args": {"segment_id": "s001", "gain_db": -3.0}},
            {"op": "overlay_add", "args": {"segment_id": "s001",
                                           "overlay": {"text": "HI"}}},
            {"op": "enabled", "args": {"segment_id": "s001", "enabled": False}},
            {"op": "move", "args": {"segment_id": "s001", "to_index": 0}},
            {"op": "delete", "args": {"segment_id": "s001"}},
            {"op": "add", "args": {"clip_id": "c009", "start": 40.0,
                                   "end": 50.0}},
        ]
        for operation in cases:
            with self.subTest(op=operation["op"]):
                result = apply_operation(self._edl(), operation, SOURCE_DURATION)
                self.assertIn("segments", result)
                self.assertTrue(result["segments"])


def test_overlay_remove_dispatches_after_an_add(self):
        edl = self._edl()
        edl = apply_operation(edl, {"op": "overlay_add", "args": {
            "segment_id": "s001", "overlay": {"text": "HI"}}}, SOURCE_DURATION)
        result = apply_operation(
            edl, {"op": "overlay_remove", "args": {"segment_id": "s001",
                                                   "index": 0}}, SOURCE_DURATION)
        self.assertEqual(result["segments"][0]["overlays"], [])


def test_overlay_remove_on_a_segment_without_overlays_is_rejected(self):
        with self.assertRaises(EngineError):
            apply_operation(self._edl(), {"op": "overlay_remove", "args": {
                "segment_id": "s001", "index": 0}}, SOURCE_DURATION)


class ManualCropTests(unittest.TestCase):
    def test_centered_zoom_one_matches_phase4_geometry(self):
        crop = manual_crop_expression(0.5, 1.0, 1920, 1080)
        self.assertEqual(crop["crop_width"], 608)
        self.assertEqual(crop["crop_height"], 1080)
        self.assertTrue(crop["filter"].startswith("crop=608:1080:"))

    def test_zoom_narrows_the_window(self):
        wide = manual_crop_expression(0.5, 1.0, 1280, 720)
        tight = manual_crop_expression(0.5, 2.0, 1280, 720)
        self.assertLess(tight["crop_width"], wide["crop_width"])
        # Zooming shrinks BOTH dimensions: keeping the height while halving the
        # width would stretch the picture when it is scaled to 1080x1920.
        self.assertLess(tight["crop_height"], wide["crop_height"])
        self.assertAlmostEqual(tight["crop_width"] / tight["crop_height"],
                               wide["crop_width"] / wide["crop_height"], places=3)

    def test_x_is_clamped_inside_the_source(self):
        left = manual_crop_expression(0.0, 1.0, 1280, 720)
        right = manual_crop_expression(1.0, 1.0, 1280, 720)
        self.assertGreaterEqual(left["keyframes"][0]["x"], 0)
        self.assertLessEqual(right["keyframes"][0]["x"],
                             1280 - right["crop_width"])

    def test_manual_x_shifts_the_window(self):
        left = manual_crop_expression(0.2, 1.0, 1280, 720)
        right = manual_crop_expression(0.8, 1.0, 1280, 720)
        self.assertLess(left["keyframes"][0]["x"], right["keyframes"][0]["x"])

    def test_zoom_is_clamped(self):
        self.assertEqual(manual_crop_expression(0.5, 99.0, 1280, 720)["manual"]["zoom"],
                         3.0)


class SegmentRenderOptionTests(unittest.TestCase):
    def test_manual_crop_maps_to_render_options(self):
        options = segment_render_options(new_segment("s001", "c001", 0, 10))
        options["crop"] = {"mode": "manual", "x_norm": 0.3, "zoom": 1.5}
        mapped = segment_render_options(
            {**new_segment("s001", "c001", 0, 10),
             "crop": {"mode": "manual", "x_norm": 0.3, "zoom": 1.5}})
        self.assertEqual(mapped["reframe"], "manual")
        self.assertAlmostEqual(mapped["manual_x_norm"], 0.3)
        self.assertAlmostEqual(mapped["manual_zoom"], 1.5)

    def test_defaults_pass_through(self):
        segment = new_segment("s001", "c001", 0, 10)
        mapped = segment_render_options(segment)
        self.assertEqual(mapped["reframe"], "auto")
        self.assertTrue(mapped["captions"])
        self.assertEqual(mapped["caption_preset"], "clean")
        self.assertEqual(mapped["audio_gain_db"], 0.0)
        self.assertEqual(mapped["overlays"], [])


if __name__ == "__main__":
    unittest.main()