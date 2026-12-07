"""Unit tests for the user framing modes, presets and subject safety.

These tests cover the policy layer (which mode a style/preset chooses), the
content-rectangle clamp that fixed the black-pillar defect, and the drawn-path
safety audit that fixed the sliced-presenter defect. They use synthetic
detections: no media, no model, no FFmpeg.
"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)

from services.crop_planner import (  # noqa: E402
    CONTENT_PRESETS,
    FRAMING_STYLES,
    SAFE_CUT_FACE_TOLERANCE,
    choose_framing_mode,
    choose_reframe_mode,
    crop_filter_expression,
    crop_path_safety,
    crop_window,
    manual_crop_expression,
    repair_track_for_subjects,
)

SOURCE_W, SOURCE_H = 1920, 1080


def _face(cx, cy=0.5, w=0.08, h=0.14):
    return {"cx": cx, "cy": cy, "w": w, "h": h}


def _report(avg_visible=1.0, avg_faces=1.0, focus_share=0.95,
            quality=None, max_faces=1, max_span=1.0):
    return {
        "samples": 10, "faces": 10, "focus_share": focus_share,
        "multi_ratio": 0.0, "max_faces": max_faces, "max_span": max_span,
        "avg_faces": avg_faces, "avg_visible": avg_visible,
        "quality": quality if quality is not None else {
            "frames": 10, "score": 0.9, "safety_score": 0.9,
            "sliced_ratio": 0.0, "usable": True, "reliable": True,
            "coverage": 0.9, "size_cv": 0.1,
        },
    }


class FramingStyleTests(unittest.TestCase):
    """The three user-facing styles must mean what the UI promises."""

    def test_styles_and_presets_are_the_published_vocabulary(self):
        self.assertEqual(FRAMING_STYLES, ("smart", "preserve", "fullscreen"))
        self.assertIn("talking_head", CONTENT_PRESETS)
        self.assertIn("two_person", CONTENT_PRESETS)
        self.assertIn("group_crowd", CONTENT_PRESETS)
        self.assertIn("screen_recording", CONTENT_PRESETS)
        self.assertIn("gameplay", CONTENT_PRESETS)
        self.assertIn("landscape", CONTENT_PRESETS)
        self.assertIn("animation", CONTENT_PRESETS)
        self.assertIn("general", CONTENT_PRESETS)

    def test_preserve_full_frame_never_crops_even_for_a_perfect_subject(self):
        # A single, large, perfectly centred face: the best possible crop.
        report = _report(avg_visible=1.0, avg_faces=1.0, quality={
            "frames": 10, "score": 0.99, "safety_score": 0.99,
            "sliced_ratio": 0.0, "usable": True, "reliable": True,
            "coverage": 1.0, "size_cv": 0.05})
        mode, reason = choose_framing_mode("preserve", "general", report, 1080, 200.0)
        self.assertEqual(mode, "fit")
        self.assertIn("Preserve Full Frame", reason)

    def test_preserve_full_frame_ignores_a_blocking_close_up_rule(self):
        # Close-up detection would force a crop source to fit anyway; the
        # explicit style must not be overridden by any automatic rule.
        mode, _ = choose_framing_mode("preserve", "talking_head", _report(),
                                      1080, 2000.0)
        self.assertEqual(mode, "fit")

    def test_smart_auto_matches_the_existing_automatic_decision(self):
        for report in (
            _report(),
            _report(avg_visible=4.0, avg_faces=1.0),
            _report(quality={"frames": 10, "score": 0.2, "safety_score": 0.3,
                             "sliced_ratio": 0.4, "usable": True,
                             "reliable": True, "coverage": 1.0, "size_cv": 0.1}),
        ):
            expected, _ = choose_reframe_mode(report, 1080, 150.0)
            actual, _ = choose_framing_mode("smart", "general", report, 1080, 150.0)
            self.assertEqual(actual, expected)

    def test_fullscreen_keeps_a_crowd_in_frame_that_smart_would_fit(self):
        crowd = _report(avg_visible=4.0, avg_faces=1.2)
        smart, _ = choose_framing_mode("smart", "general", crowd, 1080, 150.0)
        fullscreen, reason = choose_framing_mode("fullscreen", "general", crowd,
                                                 1080, 150.0)
        self.assertEqual(smart, "fit")
        self.assertEqual(fullscreen, "crop")
        self.assertIn("Fullscreen Crop", reason)

    def test_fullscreen_still_refuses_to_decapitate_a_close_up(self):
        mode, reason = choose_framing_mode("fullscreen", "general", _report(),
                                           1080, 900.0)
        self.assertEqual(mode, "fit")
        self.assertIn("close-up", reason)


class ContentPresetTests(unittest.TestCase):
    """Presets change the composition policy - and only that."""

    def test_screen_recording_and_landscape_keep_the_whole_frame(self):
        for preset in ("screen_recording", "landscape"):
            mode, _ = choose_framing_mode("smart", preset, _report(), 1080, 150.0)
            self.assertEqual(mode, "fit", preset)

    def test_group_preset_refuses_to_drop_people_from_a_group(self):
        group = _report(avg_visible=3.2, avg_faces=1.4)
        mode, reason = choose_framing_mode("smart", "group_crowd", group, 1080, 150.0)
        self.assertEqual(mode, "fit")
        self.assertIn("group preset", reason)

    def test_group_preset_still_crops_a_group_that_fits(self):
        group = _report(avg_visible=2.0, avg_faces=2.0)
        mode, _ = choose_framing_mode("smart", "group_crowd", group, 1080, 150.0)
        self.assertEqual(mode, "crop")

    def test_two_person_preset_fits_when_both_speakers_cannot_share_the_window(self):
        pair = _report(avg_visible=2.0, avg_faces=1.2)
        mode, reason = choose_framing_mode("smart", "two_person", pair, 1080, 150.0)
        self.assertEqual(mode, "fit")
        self.assertIn("two-person", reason)

    def test_talking_head_preset_crops_a_single_speaker(self):
        mode, _ = choose_framing_mode("smart", "talking_head", _report(), 1080, 150.0)
        self.assertEqual(mode, "crop")

    def test_unknown_style_and_preset_fall_back_safely(self):
        mode, _ = choose_framing_mode("nonsense", "nonsense", _report(), 1080, 150.0)
        self.assertIn(mode, ("crop", "fit"))


class DrawnPathSafetyTests(unittest.TestCase):
    """The audit must judge the window FFmpeg draws, not the ideal window."""

    def _samples(self, boxes_by_time):
        return [{"t": t, "boxes": boxes} for t, boxes in boxes_by_time]

    def test_a_clean_drawn_path_is_safe(self):
        samples = self._samples([(1.0, [_face(0.5)]), (2.0, [_face(0.5)])])
        keyframes = [{"t": 0.0, "cx_norm": 0.5, "cy_norm": 0.5},
                     {"t": 3.0, "cx_norm": 0.5, "cy_norm": 0.5}]
        safety = crop_path_safety(keyframes, samples, SOURCE_W, SOURCE_H)
        self.assertEqual(safety["sliced_frames"], 0)
        self.assertEqual(safety["missing_frames"], 0)
        self.assertEqual(safety["sliced_ratio"], 0.0)

    def test_a_face_cut_by_the_drawn_border_is_detected(self):
        # The window's right border lands inside this face.
        samples = self._samples([(1.0, [_face(0.68, w=0.08)])])
        keyframes = [{"t": 0.0, "cx_norm": 0.5, "cy_norm": 0.5}]
        safety = crop_path_safety(keyframes, samples, SOURCE_W, SOURCE_H)
        self.assertEqual(safety["sliced_frames"], 1)
        self.assertGreater(safety["sliced_ratio"], SAFE_CUT_FACE_TOLERANCE)
        self.assertIn("cuts an important face", safety["reason"])

    def test_a_window_pointed_away_from_the_subject_is_detected(self):
        samples = self._samples([(1.0, [_face(0.1)])])
        keyframes = [{"t": 0.0, "cx_norm": 0.9, "cy_norm": 0.5}]
        safety = crop_path_safety(keyframes, samples, SOURCE_W, SOURCE_H)
        self.assertEqual(safety["missing_frames"], 1)
        self.assertGreater(safety["missing_ratio"], 0.0)

    def test_a_bystander_sized_face_does_not_veto_a_clean_subject_crop(self):
        # Background head a third the size of the subject: not "important".
        samples = self._samples([(1.0, [_face(0.5, w=0.12, h=0.2),
                                        _face(0.68, w=0.04, h=0.07)])])
        keyframes = [{"t": 0.0, "cx_norm": 0.5, "cy_norm": 0.5}]
        safety = crop_path_safety(keyframes, samples, SOURCE_W, SOURCE_H)
        self.assertEqual(safety["sliced_frames"], 0)

    def test_repair_moves_the_window_to_clear_a_sliced_face(self):
        # Face straddling the left border of a centred window.
        face = _face(0.376, w=0.10)
        samples = self._samples([(1.0, [face])])
        track = [{"t": 1.0, "cx_norm": 0.5, "cy_norm": 0.5}]
        keyframes = [{"t": 0.0, "cx_norm": 0.5, "cy_norm": 0.5}]
        before = crop_path_safety(keyframes, samples, SOURCE_W, SOURCE_H)
        self.assertEqual(before["sliced_frames"], 1)
        repaired, moved = repair_track_for_subjects(track, samples, SOURCE_W, SOURCE_H)
        self.assertEqual(moved, 1)
        fixed = crop_filter_expression(
            [{"t": 0.0, "cx_norm": repaired[0]["cx_norm"], "cy_norm": 0.5}],
            SOURCE_W, SOURCE_H, 3.0)["keyframes"]
        after = crop_path_safety(
            [{"t": 0.0, "cx_norm": fixed[0]["cx_norm"], "cy_norm": 0.5}],
            samples, SOURCE_W, SOURCE_H)
        self.assertEqual(after["sliced_frames"], 0)

    def test_repair_leaves_an_impossible_group_for_the_fallback(self):
        # Two important people a window cannot hold at once.
        samples = self._samples([(1.0, [_face(0.2), _face(0.8)])])
        track = [{"t": 1.0, "cx_norm": 0.5, "cy_norm": 0.5}]
        repaired, moved = repair_track_for_subjects(track, samples, SOURCE_W, SOURCE_H)
        self.assertEqual(moved, 0)
        self.assertAlmostEqual(repaired[0]["cx_norm"], 0.5)


class ContentRectTests(unittest.TestCase):
    """The black-pillar fix: crop inside the real picture, never the padding."""

    def test_default_content_rect_is_the_nominal_frame(self):
        crop = crop_filter_expression(
            [{"t": 0.0, "cx_norm": 0.5, "cy_norm": 0.5}],
            SOURCE_W, SOURCE_H, 5.0)
        self.assertEqual(crop["content_rect"],
                         {"x": 0, "y": 0, "width": SOURCE_W, "height": SOURCE_H})

    def test_crop_stays_inside_a_padded_source(self):
        # 1280x720 source with a 22 px black margin on the right - the real
        # validation defect. A subject at the right edge must not pull the
        # window into the padding.
        content = {"x": 0, "y": 0, "width": 1258, "height": 720}
        crop = crop_filter_expression(
            [{"t": 0.0, "cx_norm": 0.685, "cy_norm": 0.5}],
            1280, 720, 5.0, content_rect=content)
        self.assertLessEqual(crop["crop_width"], 1258)
        for keyframe in crop["keyframes"]:
            self.assertGreaterEqual(keyframe["x"], 0)
            self.assertLessEqual(keyframe["x"] + crop["crop_width"], 1258)

    def test_content_rect_on_the_left_offsets_the_window(self):
        content = {"x": 22, "y": 0, "width": 1258, "height": 720}
        crop = crop_filter_expression(
            [{"t": 0.0, "cx_norm": 0.02, "cy_norm": 0.5}],
            1280, 720, 5.0, content_rect=content)
        for keyframe in crop["keyframes"]:
            self.assertGreaterEqual(keyframe["x"], 22)

    def test_letterboxed_content_keeps_a_nine_by_sixteen_window(self):
        # Content narrower than 9:16: the window must shrink, never stretch.
        content = {"x": 0, "y": 60, "width": 900, "height": 600}
        crop = crop_filter_expression(
            [{"t": 0.0, "cx_norm": 0.5, "cy_norm": 0.5}],
            1280, 720, 5.0, content_rect=content)
        self.assertAlmostEqual(crop["crop_width"] / float(crop["crop_height"]),
                               9.0 / 16.0, places=2)
        self.assertLessEqual(crop["crop_height"], 600)
        for keyframe in crop["keyframes"]:
            self.assertGreaterEqual(keyframe["y"], 60)

    def test_manual_crop_is_clamped_inside_the_content(self):
        content = {"x": 0, "y": 0, "width": 1258, "height": 720}
        crop = manual_crop_expression(0.99, 1.0, 1280, 720,
                                      content_rect=content)
        self.assertLessEqual(crop["keyframes"][0]["x"] + crop["crop_width"], 1258)
        self.assertEqual(crop_window(1258, 720),
                         (crop["crop_width"], crop["crop_height"]))


class PerClipOverrideTests(unittest.TestCase):
    """A clip's own choice must beat the project's saved style."""

    def _handler(self):
        import engine as engine_module  # noqa: PLC0415

        captured = {}

        class _Jobs:
            def start(self, kind, project_id, action):
                captured["action"] = action
                return {"id": "j1", "type": kind}

        class _Render:
            def render(self, job, project, clip, options):
                captured["options"] = options
                return {"qc": {"passed": True}}

        class _Ctx:
            def __init__(self):
                self.jobs = _Jobs()
                self.render = _Render()
                self.project = {"id": "p1", "framing": {"style": "fullscreen"}}
                self.clip = {"id": "c1", "framing_style": "preserve"}

            def _require_project(self, project_id):
                return self.project

            def _resolve_clip(self, project_id, clip_id):
                return self.clip

        return engine_module, _Ctx(), captured

    def _start(self, handler, ctx, captured, options):
        result = handler({"project_id": "p1", "clip_id": "c1",
                          "options": options}, ctx)
        captured["action"](result["job"])
        return captured["options"]

    def test_clip_override_applies_when_the_caller_sends_no_choice(self):
        module, ctx, captured = self._handler()
        options = self._start(module.h_render_start, ctx, captured, {})
        self.assertEqual(options["reframe"], "preserve")

    def test_an_explicit_request_beats_the_clip_override(self):
        module, ctx, captured = self._handler()
        options = self._start(module.h_render_start, ctx, captured,
                              {"reframe": "fullscreen"})
        self.assertEqual(options["reframe"], "fullscreen")

    def test_a_clip_without_an_override_defers_to_the_project(self):
        module, ctx, captured = self._handler()
        ctx.clip = {"id": "c1"}
        options = self._start(module.h_render_start, ctx, captured, {})
        self.assertNotIn("reframe", options)


if __name__ == "__main__":
    unittest.main()
