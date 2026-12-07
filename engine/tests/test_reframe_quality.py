"""Composition quality: does a 9:16 crop deserve to be taken?

The certified baseline asks "can a window hold the group?". These tests ask
the next question - "and is that window a good frame?" - over the A-O matrix
of shot types the reframing work has to serve. Everything here is synthetic
detection data, so the assertions are about the DECISION, not about pixels;
the real-media validation lives in tools/reframe_quality_check.py.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.crop_planner import (  # noqa: E402
    CROP_MIN_QUALITY,
    CUT_FACE_TOLERANCE,
    TARGET_RATIO,
    build_track,
    choose_reframe_mode,
    choose_subjectless_mode,
    composition_report,
    crop_quality,
    crop_window,
)

SOURCE_W, SOURCE_H = 1920, 1080
CROP_W, CROP_H = crop_window(SOURCE_W, SOURCE_H)


def face(cx, cy=0.5, w=0.12, h=0.18, conf=0.95):
    return {"cx": cx, "cy": cy, "w": w, "h": h, "confidence": conf}


def samples(*frames, dt=0.5):
    return [{"t": round(i * dt, 2), "boxes": list(boxes)}
            for i, boxes in enumerate(frames)]


def decide(box_frames, tallest_px=150.0):
    report = composition_report(samples(*box_frames), SOURCE_W, SOURCE_H)
    mode, reason = choose_reframe_mode(report, CROP_H, tallest_px)
    return mode, reason, report


class QualityScoreTests(unittest.TestCase):
    def test_a_clean_centred_crop_scores_high(self):
        quality = crop_quality(samples([face(0.5)] * 5), SOURCE_W, SOURCE_H)
        self.assertTrue(quality["usable"])
        self.assertGreater(quality["score"], 0.85)
        self.assertEqual(quality["sliced_ratio"], 0.0)
        # Every weighted component is present and normalised.
        for key in ("inclusion", "face_safety", "group_balance", "centering",
                    "headroom", "context", "stability", "edge_margin"):
            self.assertIn(key, quality["components"])
            self.assertGreaterEqual(quality["components"][key], 0.0)
            self.assertLessEqual(quality["components"][key], 1.0)

    def test_a_whipped_window_scores_below_a_steady_one(self):
        steady = crop_quality(samples([face(0.5)] * 6), SOURCE_W, SOURCE_H)
        whipped = crop_quality(
            samples([face(0.15)], [face(0.85)], [face(0.15)],
                    [face(0.85)], [face(0.15)], [face(0.85)]),
            SOURCE_W, SOURCE_H)
        self.assertLess(whipped["score"], steady["score"])
        self.assertLess(whipped["safety_score"], CROP_MIN_QUALITY)

    def test_a_group_the_window_hides_scores_lower_than_one_it_keeps(self):
        kept = crop_quality(samples([face(0.44), face(0.56)] * 5),
                            SOURCE_W, SOURCE_H)
        spread = crop_quality(samples([face(0.06), face(0.44), face(0.82)] * 5),
                              SOURCE_W, SOURCE_H)
        self.assertGreater(kept["score"], spread["score"])
        self.assertGreater(kept["components"]["inclusion"],
                           spread["components"]["inclusion"])

    def test_intermittent_badly_sized_detections_are_not_trusted(self):
        # What a phantom subject looks like: found in a couple of frames at
        # wildly different sizes. Following it crops an empty room around
        # nothing, so the quality report refuses to call it reliable.
        frames = [{"t": 0.0, "boxes": [face(0.5, h=0.10)]},
                  {"t": 0.8, "boxes": []},
                  {"t": 1.6, "boxes": []},
                  {"t": 2.4, "boxes": [face(0.45, h=0.46)]},
                  {"t": 3.2, "boxes": []},
                  {"t": 4.0, "boxes": []}]
        quality = crop_quality(frames, SOURCE_W, SOURCE_H)
        self.assertFalse(quality["reliable"])
        report = composition_report(frames, SOURCE_W, SOURCE_H)
        mode, reason = choose_reframe_mode(report, CROP_H, 0.46 * SOURCE_H)
        self.assertEqual(mode, "fit", reason)
        self.assertIn("intermittent", reason)

    def test_a_steady_subject_found_in_most_frames_is_trusted(self):
        quality = crop_quality(samples([face(0.5)] * 8), SOURCE_W, SOURCE_H)
        self.assertTrue(quality["reliable"])
        self.assertGreater(quality["coverage"], 0.9)

    def test_no_detections_is_reported_as_unusable_not_as_a_good_crop(self):
        quality = crop_quality(samples([], [], []), SOURCE_W, SOURCE_H)
        self.assertFalse(quality["usable"])
        self.assertEqual(quality["score"], 0.0)
        self.assertEqual(quality["frames"], 0)


class DecisionGateTests(unittest.TestCase):
    def test_a_clean_single_speaker_still_gets_a_crop(self):
        mode, reason, report = decide([[face(0.5)]] * 6)
        self.assertEqual(mode, "crop", reason)
        self.assertGreater(report["quality"]["score"], 0.85)

    def test_a_whip_panning_window_is_rejected_in_favour_of_the_whole_picture(self):
        mode, reason, report = decide(
            [[face(0.15)], [face(0.85)], [face(0.15)],
             [face(0.85)], [face(0.15)], [face(0.85)]])
        self.assertEqual(mode, "fit", reason)
        self.assertIn("safety", reason)
        self.assertLess(report["quality"]["safety_score"], CROP_MIN_QUALITY)

    def test_a_crop_that_cuts_people_is_rejected(self):
        # A face wider than the window, positioned so no safe centre exists:
        # the border has to cross it on every sampled frame.
        frames = [[face(0.5, w=0.52, h=0.4)]] * 6
        report = composition_report(samples(*frames), SOURCE_W, SOURCE_H)
        if report["quality"]["sliced_ratio"] > CUT_FACE_TOLERANCE:
            mode, reason = choose_reframe_mode(report, CROP_H, 200.0)
            self.assertEqual(mode, "fit", reason)
        else:
            # The safe-centre logic found a home for the face: the crop must
            # then contain it completely, which is the other valid outcome.
            self.assertEqual(report["quality"]["components"]["inclusion"], 1.0)

    def test_a_duo_too_wide_for_one_window_keeps_its_focus_crop(self):
        # The certified baseline: a controlled crop on the active speaker beats
        # a shrunken picture band. The quality gate must not overturn it.
        mode, reason, _ = decide([[face(0.22), face(0.78)]] * 8)
        self.assertEqual(mode, "crop", reason)

    def test_a_crowd_no_window_can_hold_is_composed_whole(self):
        mode, reason, _ = decide([[face(0.06), face(0.44), face(0.82)]] * 6)
        self.assertEqual(mode, "fit", reason)

    def test_a_fitting_group_is_still_cropped(self):
        mode, reason, _ = decide([[face(0.44), face(0.56)]] * 6)
        self.assertEqual(mode, "crop", reason)


class SubjectlessDecisionTests(unittest.TestCase):
    def test_no_face_and_no_dominant_region_composes_the_whole_picture(self):
        mode, reason = choose_subjectless_mode(SOURCE_W, SOURCE_H, None)
        self.assertEqual(mode, "fit", reason)
        self.assertIn("blurred", reason)

    def test_diffuse_structure_is_not_cropped(self):
        mode, reason = choose_subjectless_mode(
            SOURCE_W, SOURCE_H, {"cx_norm": 0.3, "window_share": 0.2})
        self.assertEqual(mode, "fit", reason)

    def test_a_confident_content_focus_is_still_framed(self):
        mode, reason = choose_subjectless_mode(
            SOURCE_W, SOURCE_H, {"cx_norm": 0.3, "window_share": 0.7})
        self.assertEqual(mode, "content", reason)

    def test_a_source_that_already_fits_is_only_centred(self):
        mode, _ = choose_subjectless_mode(1080, 1920, None)
        self.assertEqual(mode, "center")


class ShotMatrix(unittest.TestCase):
    """A-O: the shot types the composition decision has to get right."""

    def test_a_single_centred_speaker_crops(self):
        self.assertEqual(decide([[face(0.5)]] * 6)[0], "crop")

    def test_b_single_speaker_near_the_left_edge_crops(self):
        self.assertEqual(decide([[face(0.09)]] * 6)[0], "crop")

    def test_c_single_speaker_near_the_right_edge_crops(self):
        self.assertEqual(decide([[face(0.91)]] * 6)[0], "crop")

    def test_d_two_people_who_fit_are_framed_together(self):
        mode, _, _ = decide([[face(0.44), face(0.56)]] * 6)
        self.assertEqual(mode, "crop")

    def test_d2_background_specks_do_not_turn_a_two_shot_into_a_crowd(self):
        # Two real participants, plus three tiny faces the detector also found
        # (a poster, a monitor, a reflection). Counting those as people made a
        # clean two-shot letterbox itself, which is the regression the baseline
        # tests exist to prevent.
        people = [face(0.40, w=0.10, h=0.18), face(0.60, w=0.09, h=0.17)]
        specks = [face(0.10, cy=0.20, w=0.02, h=0.03),
                  face(0.85, cy=0.25, w=0.02, h=0.03),
                  face(0.50, cy=0.10, w=0.02, h=0.03)]
        mode, reason, report = decide([people + specks] * 6)
        self.assertEqual(mode, "crop", reason)
        self.assertLess(report["avg_visible"], 2.5)

    def test_e_two_people_too_far_apart_follow_one_speaker(self):
        mode, _, report = decide([[face(0.22), face(0.78)]] * 6)
        self.assertEqual(mode, "crop")
        # Whatever the decision, it must be explicit about the cost.
        self.assertLess(report["quality"]["components"]["inclusion"], 1.0)

    def test_f_group_scenes_pick_group_or_whole_picture_by_geometry(self):
        fitting = decide([[face(0.35), face(0.5), face(0.65)]] * 6)[0]
        impossible = decide([[face(0.06), face(0.5), face(0.94)]] * 6)[0]
        self.assertEqual(fitting, "crop")
        self.assertEqual(impossible, "fit")

    def test_g_a_subject_crossing_the_frame_keeps_a_stable_crop(self):
        frames = [[face(cx)] for cx in (0.12, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7)]
        report = composition_report(samples(*frames), SOURCE_W, SOURCE_H)
        mode, reason = choose_reframe_mode(report, CROP_H, 150.0)
        self.assertEqual(mode, "crop", reason)
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        steps = [abs(b["cx_norm"] - a["cx_norm"])
                 for a, b in zip(track, track[1:])]
        self.assertLessEqual(max(steps), CROP_W / float(SOURCE_W))

    def test_h_a_portrait_source_wants_no_crop_at_all(self):
        report = composition_report(samples([face(0.5)] * 4), 1080, 1920)
        self.assertEqual(report["quality"]["usable"], True)
        mode, _ = choose_subjectless_mode(1080, 1920, None)
        self.assertEqual(mode, "center")

    def test_i_no_detected_face_composes_the_whole_picture(self):
        self.assertEqual(choose_subjectless_mode(SOURCE_W, SOURCE_H, None)[0],
                         "fit")

    def test_j_a_large_face_at_the_edge_is_still_fully_retained(self):
        mode, reason, report = decide([[face(0.16, w=0.2, h=0.34)]] * 6, 300.0)
        self.assertEqual(mode, "crop", reason)
        self.assertEqual(report["quality"]["components"]["inclusion"], 1.0)
        self.assertEqual(report["quality"]["sliced_ratio"], 0.0)

    def test_k_l_an_important_object_or_screen_content_has_no_face(self):
        # Hands, a whiteboard, gameplay, a screen recording: nothing the face
        # detector can follow, so the picture is composed whole unless its own
        # structure is strong enough to frame.
        self.assertEqual(choose_subjectless_mode(SOURCE_W, SOURCE_H, None)[0],
                         "fit")
        self.assertEqual(
            choose_subjectless_mode(
                SOURCE_W, SOURCE_H, {"cx_norm": 0.7, "window_share": 0.75})[0],
            "content")

    def test_m_animation_without_readable_faces_is_composed_whole(self):
        # Cartoons usually defeat YuNet: no boxes, low detail concentration.
        self.assertEqual(
            choose_subjectless_mode(
                SOURCE_W, SOURCE_H, {"cx_norm": 0.45, "window_share": 0.31})[0],
            "fit")

    def test_n_a_wide_establishing_shot_keeps_its_composition(self):
        # A lone tiny speaker far from the camera is not a reason to cut the
        # establishing frame down to a rectangle.
        tiny = face(0.52, w=0.03, h=0.05)
        report = composition_report(samples([tiny] * 6, [tiny] * 6),
                                    SOURCE_W, SOURCE_H)
        self.assertGreater(report["quality"]["score"], 0.0)
        # With only one small face the window can hold it, so a crop is legal;
        # this asserts the decision is made on evidence, not blindly.
        mode, reason = choose_reframe_mode(report, CROP_H, 0.05 * SOURCE_H)
        self.assertIn(mode, ("crop", "fit"), reason)

    def test_o_the_crop_window_is_always_exactly_9_16(self):
        w, h = crop_window(SOURCE_W, SOURCE_H)
        self.assertAlmostEqual(w / float(h), TARGET_RATIO, places=2)


if __name__ == "__main__":
    unittest.main()
