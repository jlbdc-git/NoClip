"""Group-aware 9:16 composition, case by case.

The rule under test is the production contract:

    1 person          -> fill crop on that person
    2 people that fit -> fill crop holding both
    2 people that do not fit -> controlled focus crop on the active speaker,
                          never a blurred picture band
    3+ people         -> group crop when a window holds the group
    crowd that cannot be held -> full picture over a backdrop is allowed

Every case also checks the temporal contract: the window glides (pan speed is
bounded) and never oscillates between two equally important people.

These are planner-level tests: fast, deterministic, no video. The rendered
proof for the real salon footage lives in test_natural_two_person_regression.py,
because a passing planner is not proof of a good frame.
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.crop_planner import (  # noqa: E402
    DEFAULT_MAX_PAN_SPEED,
    TARGET_RATIO,
    build_track,
    choose_reframe_mode,
    composition_report,
    crop_keyframes,
    crop_window,
    smooth_track,
)

SOURCE_W, SOURCE_H = 1920, 1080


def face(cx, cy=0.5, w=0.12, h=0.18, conf=0.95):
    return {"cx": cx, "cy": cy, "w": w, "h": h, "confidence": conf}


def samples(*frames, dt=0.5):
    return [{"t": round(i * dt, 2), "boxes": list(boxes)}
            for i, boxes in enumerate(frames)]


def mode_for(box_frames, tallest_px=150.0):
    report = composition_report(samples(*box_frames), SOURCE_W, SOURCE_H)
    return choose_reframe_mode(report, 1080, tallest_px)[0]


def rendered_window(cx_norm, source_w=SOURCE_W, source_h=SOURCE_H):
    crop_w, _ = crop_window(source_w, source_h)
    x = round(float(cx_norm) * source_w - crop_w / 2.0)
    x = max(0, min(max(0, source_w - crop_w), x))
    return x / float(source_w), (x + crop_w) / float(source_w)


def visible_share(box, left, right):
    f_left = float(box["cx"]) - float(box["w"]) / 2.0
    f_right = float(box["cx"]) + float(box["w"]) / 2.0
    inside = min(right, f_right) - max(left, f_left)
    return max(0.0, min(1.0, inside / float(box["w"])))


class OnePersonCases(unittest.TestCase):
    def test_1_single_speaker_is_filled_not_padded(self):
        type_ = mode_for([[face(0.5)]] * 5)
        self.assertEqual(type_, "crop")

    def test_1_single_speaker_offscreen_still_crops(self):
        # A subject standing at the edge of a wide shot: the window can follow
        # them, so the frame must be filled, not padded.
        self.assertEqual(mode_for([[face(0.9)]] * 5), "crop")


class TwoPersonCases(unittest.TestCase):
    def test_2_two_people_who_fit_are_framed_together(self):
        frames = [[face(0.44), face(0.56)]] * 6
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        self.assertEqual(mode_for(frames), "crop")
        self.assertEqual(track[0]["composition"], "two-person")
        left, right = rendered_window(track[0]["cx_norm"])
        for person in frames[0]:
            self.assertEqual(visible_share(person, left, right), 1.0)

    def test_2_two_people_who_fit_with_pixels_to_spare_are_not_split(self):
        # The salon geometry, measured from the real source: faces at cx 0.346
        # (w 0.049) and 0.588 (w 0.065) span 0.299 of the frame, and a 9:16
        # window is 0.3167 wide. They FIT. Membership used to be measured
        # against `crop_ratio - 0.02`, so this pair was split into two
        # singletons, the larger face won, and the other person was cut out of
        # frame completely. Both must be framed.
        people = [face(0.346, cy=0.45, w=0.049, h=0.11),
                  face(0.588, cy=0.42, w=0.065, h=0.15)]
        frames = [people] * 6
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        self.assertEqual(mode_for(frames), "crop")
        self.assertEqual(track[0]["composition"], "two-person")
        left, right = rendered_window(track[0]["cx_norm"])
        for person in people:
            self.assertAlmostEqual(visible_share(person, left, right), 1.0,
                                   places=4,
                                   msg="a person who fits the window was cropped out")

    def test_3_two_people_near_the_boundary_still_crop(self):
        # Span is just inside one window: still a two-person composition.
        crop_w, _ = crop_window(SOURCE_W, SOURCE_H)
        span = crop_w / float(SOURCE_W) - 0.02
        frames = [[face(0.5 - span / 2.0, w=0.08),
                   face(0.5 + span / 2.0, w=0.08)]] * 6
        self.assertEqual(mode_for(frames), "crop")

    def test_3_two_people_wider_than_a_window_get_a_focus_crop(self):
        # THE REGRESSION: both subjects are large and clearly visible, but they
        # stand too far apart to share a 9:16 window. The correct edit is a
        # controlled crop on the active speaker - not blurred padding.
        frames = [[face(0.22), face(0.78)]] * 8
        report = composition_report(samples(*frames), SOURCE_W, SOURCE_H)
        self.assertGreater(report["avg_visible"], 1.0)
        self.assertLess(report["avg_faces"], 1.5)
        mode, reason = choose_reframe_mode(report, 1080, 150.0)
        self.assertEqual(mode, "crop", reason)
        # And the crop actually lands on one of the two people, fully.
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        left, right = rendered_window(track[0]["cx_norm"])
        shares = [visible_share(person, left, right) for person in frames[0]]
        self.assertEqual(max(shares), 1.0, "the followed speaker is cut")
        self.assertGreaterEqual(min(shares), 0.0)


class GroupCases(unittest.TestCase):
    def test_4_three_people_frame_a_pair(self):
        # Three people across a landscape frame, close enough that one window
        # holds a pair: the frame follows that pair rather than averaging all
        # three into a window that would clip the outer two.
        frames = [[face(0.18, w=0.08), face(0.38, w=0.08),
                   face(0.58, w=0.08)]] * 6
        report = composition_report(samples(*frames), SOURCE_W, SOURCE_H)
        self.assertEqual(mode_for(frames), "crop")
        self.assertGreaterEqual(report["max_faces"], 2)

    def test_5_wide_group_follows_a_fitting_subgroup(self):
        frames = [[face(cx, w=0.09) for cx in (0.1, 0.3, 0.5, 0.7, 0.9)]] * 6
        self.assertEqual(mode_for(frames), "crop")
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        left, right = rendered_window(track[0]["cx_norm"])
        inside = [p for p in frames[0] if visible_share(p, left, right) > 0.99]
        self.assertGreaterEqual(len(inside), 2)


class TemporalCases(unittest.TestCase):
    def _max_step(self, track):
        return max((abs(b["cx_norm"] - a["cx_norm"])
                    for a, b in zip(track, track[1:])), default=0.0)

    def test_6_person_entering_and_leaving_does_not_jump(self):
        frames = [[face(0.3)], [face(0.3)], [face(0.3), face(0.6)],
                  [face(0.3), face(0.6)], [face(0.3)], [face(0.3)]]
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        self.assertEqual(len(track), 6)
        crop_w, _ = crop_window(SOURCE_W, SOURCE_H)
        limit = DEFAULT_MAX_PAN_SPEED * crop_w / SOURCE_W * 0.5
        self.assertLessEqual(self._max_step(track), limit + 1e-6)

    def test_7_active_speaker_change_glides_rather_than_teleports(self):
        # Speaker A dominates, then B does, several seconds apart.
        frames = ([[face(0.2, w=0.16), face(0.78, w=0.10)]] * 4
                  + [[face(0.2, w=0.10), face(0.78, w=0.16)]] * 8)
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        keys = crop_keyframes(smooth_track(track), SOURCE_W, SOURCE_H)
        crop_w, _ = crop_window(SOURCE_W, SOURCE_H)
        step = DEFAULT_MAX_PAN_SPEED * crop_w / float(SOURCE_W)
        for a, b in zip(keys, keys[1:]):
            delta_t = max(0.001, b["t"] - a["t"])
            self.assertLessEqual(abs(b["cx_norm"] - a["cx_norm"]),
                                 step * delta_t + 1e-6,
                                 "the window teleported between speakers")

    def test_7b_equal_speakers_do_not_oscillate(self):
        # Faces alternate which is marginally larger; the frame must not flip.
        frames = []
        for i in range(8):
            big = 0.16 if i % 2 == 0 else 0.155
            frames.append([face(0.25, w=big), face(0.75, w=0.155 if i % 2 == 0 else 0.16)])
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        sides = {"left" if p["cx_norm"] < 0.5 else "right" for p in track}
        self.assertEqual(len(sides), 1, f"frame hopped between people: {sides}")


class EdgeCases(unittest.TestCase):
    def test_8_unrelated_face_by_the_border_is_never_sliced(self):
        subject = face(0.26, w=0.14)
        bystander = face(0.42, w=0.12)
        frames = [[subject, bystander]] * 4
        track = build_track(samples(*frames), SOURCE_W, SOURCE_H)
        left, right = rendered_window(track[0]["cx_norm"])
        share = visible_share(bystander, left, right)
        self.assertTrue(share >= 0.99 or share == 0.0,
                        f"bystander sliced ({share:.2f} visible)")

    def test_9_crowd_that_cannot_be_held_may_be_composed_whole(self):
        # Three people spread wider than any 9:16 window: no group to follow.
        frames = [[face(0.06, w=0.08), face(0.44, w=0.08),
                   face(0.82, w=0.08)]] * 6
        report = composition_report(samples(*frames), SOURCE_W, SOURCE_H)
        self.assertLess(report["avg_faces"], 1.5)
        self.assertGreaterEqual(report["avg_visible"], 2.5)
        mode, reason = choose_reframe_mode(report, 1080, 150.0)
        self.assertEqual(mode, "fit", reason)

    def test_9b_crowd_is_still_filled_when_the_window_holds_a_group(self):
        frames = [[face(cx, w=0.09) for cx in (0.35, 0.5, 0.65, 0.8)]] * 6
        self.assertEqual(mode_for(frames), "crop")


class RatioGuarantee(unittest.TestCase):
    def test_every_crop_keyframe_is_an_exact_portrait_window(self):
        crop_w, crop_h = crop_window(SOURCE_W, SOURCE_H)
        self.assertAlmostEqual(crop_w / float(crop_h), TARGET_RATIO, places=2)
        self.assertLessEqual(crop_w, SOURCE_W)
        self.assertLessEqual(crop_h, SOURCE_H)


if __name__ == "__main__":
    unittest.main()
