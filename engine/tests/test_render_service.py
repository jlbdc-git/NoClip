"""Unit tests for Phase 4: crop planning, ASS captions, render metadata."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)

from services.crop_planner import (  # noqa: E402
    build_track,
    choose_reframe_mode,
    composition_report,
    smooth_track,
    crop_keyframes,
    crop_filter_expression,
    _clear_sliced_faces,
    crop_window,
    _focus_for_sample,
)
from services.render_service import (  # noqa: E402
    RenderService,
    _ass_time,
    _ffescape,
    build_ass_events,
    build_ass_from_words,
    build_ass_header,
    caption_group_for_window,
    clipped_faces,
)


class CropPlannerTests(unittest.TestCase):
    def _samples(self, positions, interval=1.0, start=0.5):
        return [
            {"t": round(start + i * interval, 2), "cx_norm": cx, "faces": 1 if cx is not None else 0}
            for i, cx in enumerate(positions)
        ]

    def test_track_interpolates_missing_faces(self):
        samples = self._samples([0.4, None, None, 0.6])
        track = build_track(samples)
        self.assertEqual(len(track), 4)
        self.assertIsNotNone(track[1]["cx_norm"])
        self.assertIsNotNone(track[2]["cx_norm"])
        # Interpolated values lie between the anchors.
        self.assertGreater(track[1]["cx_norm"], 0.4)
        self.assertLess(track[2]["cx_norm"], 0.6)

    def test_smooth_track_reduces_jitter(self):
        samples = self._samples([0.3, 0.7, 0.3, 0.7, 0.3])
        raw = build_track(samples)
        smoothed = smooth_track(raw, window=3)
        jitter_raw = sum(abs(raw[i]["cx_norm"] - raw[i + 1]["cx_norm"]) for i in range(len(raw) - 1))
        jitter_smooth = sum(abs(smoothed[i]["cx_norm"] - smoothed[i + 1]["cx_norm"]) for i in range(len(smoothed) - 1))
        self.assertLess(jitter_smooth, jitter_raw)

    def test_static_subject_yields_one_keyframe(self):
        samples = self._samples([0.5] * 30)
        track = smooth_track(build_track(samples), window=3)
        keyframes = crop_keyframes(track, 1920, 1080)
        self.assertEqual(len(keyframes), 1)
        crop = crop_filter_expression(keyframes, 1920, 1080, 30.0)
        self.assertEqual(crop["crop_width"], 608)  # 1080*9/16 = 607.5 -> even 608
        self.assertEqual(crop["crop_height"], 1080)
        self.assertIn("crop=608:1080:", crop["filter"])

    def test_moving_subject_yields_few_keyframes(self):
        # Subject walks from x=0.3 to x=0.7 over 30 samples. Keyframes are
        # minimal: one per drift-tolerance step, not per sample.
        positions = [0.3 + i * (0.4 / 29) for i in range(30)]
        track = smooth_track(build_track(self._samples(positions)), window=3)
        keyframes = crop_keyframes(track, 1920, 1080)
        self.assertGreaterEqual(len(keyframes), 2)
        # 0.4 drift / 0.038 tolerance + start keyframe.
        self.assertLessEqual(len(keyframes), 13)
        crop = crop_filter_expression(keyframes, 1920, 1080, 30.0)
        self.assertTrue(crop["filter"].startswith("crop=608:1080:"))

    def test_group_of_two_faces_is_framed_together_when_it_fits(self):
        samples = [{
            "t": 0.5, "cx_norm": 0.5, "faces": 2,
            "boxes": [
                {"cx": 0.44, "cy": 0.5, "w": 0.08, "h": 0.14},
                {"cx": 0.56, "cy": 0.52, "w": 0.08, "h": 0.14},
            ],
        }]
        track = build_track(samples, 1920, 1080)
        self.assertEqual(track[0]["composition"], "two-person")
        self.assertAlmostEqual(track[0]["cx_norm"], 0.5, places=2)
        keyframes = crop_keyframes(track, 1920, 1080)
        crop = crop_filter_expression(keyframes, 1920, 1080, 3.0)
        # Both faces (0.40..0.60 of the frame) fit inside the 608px crop.
        self.assertEqual(crop["crop_width"], 608)

    def test_faces_too_far_apart_track_the_dominant_speaker(self):
        samples = [{
            "t": 0.5, "cx_norm": 0.5, "faces": 2,
            "boxes": [
                {"cx": 0.15, "cy": 0.5, "w": 0.06, "h": 0.12},
                {"cx": 0.85, "cy": 0.5, "w": 0.16, "h": 0.28},
            ],
        }]
        track = build_track(samples, 1920, 1080)
        # A 9:16 window cannot hold both; follow the larger (dominant) face so
        # it is not cut out of the frame.
        self.assertEqual(track[0]["composition"], "dominant")
        self.assertAlmostEqual(track[0]["cx_norm"], 0.85, places=2)

    def _face(self, cx, cy=0.5, w=0.08, h=0.14):
        return {"cx": cx, "cy": cy, "w": w, "h": h}

    # ------------------------------------------------- edge-safe composition
    def test_a_bystander_is_never_sliced_by_the_window_edge(self):
        # The subject is centred, a second person stands just inside the
        # window border. Half a face at the edge looks like a framing accident,
        # so the window slides until that person is wholly outside.
        subject = self._face(0.5, w=0.10)
        bystander = self._face(0.68, w=0.10)  # 0.63-0.73; window 0.34-0.66
        span = 0.32
        moved = _clear_sliced_faces(0.5, span, [subject, bystander], [subject])
        self.assertLess(moved, 0.5)
        self.assertLessEqual(moved + span / 2.0, 0.63 + 1e-6)
        # The subject stays comfortably inside the window it now defines.
        self.assertLessEqual(moved - span / 2.0, 0.45)
        self.assertGreaterEqual(moved + span / 2.0, 0.55)

    def test_no_shift_when_nobody_is_cut(self):
        subject = self._face(0.5, w=0.10)
        bystander = self._face(0.85, w=0.10)
        self.assertEqual(_clear_sliced_faces(0.5, 0.32, [subject, bystander], [subject]), 0.5)

    def test_an_impossible_shift_is_refused(self):
        # Subject near the middle with a wide bystander just past the window
        # border: pushing the face out would evict the subject, pulling it in
        # would too, and neither window clears it. The shot keeps its subject
        # instead of inventing a crop that cannot exist.
        subject = self._face(0.30, w=0.14)
        bystander = self._face(0.48, w=0.20)
        self.assertEqual(
            _clear_sliced_faces(0.30, 0.32, [subject, bystander], [subject]),
            0.30)

    def _rendered_window(self, focus, source_w, source_h):
        """The window FFmpeg draws: x is clamped inside the source."""
        crop_w, _crop_h = crop_window(source_w, source_h)
        x = round(float(focus["cx_norm"]) * source_w - crop_w / 2.0)
        x = max(0, min(max(0, source_w - crop_w), x))
        return x / float(source_w), (x + crop_w) / float(source_w)

    @staticmethod
    def _visible_share(face, left, right):
        """Share of the face inside the window: 1.0 wholly in, 0.0 wholly out."""
        width = float(face["w"])
        f_left = float(face["cx"]) - width / 2.0
        f_right = float(face["cx"]) + width / 2.0
        inside = min(right, f_right) - max(left, f_left)
        return max(0.0, min(1.0, inside / width))

    def test_a_tight_two_person_shot_pulls_the_bystander_whole_into_frame(self):
        # Regression: the only remedy was pushing a bystander out of frame.
        # With the subject just left of centre that window runs off the left
        # edge, so nothing moved and the bystander kept a face cut down the
        # middle. Pulling them wholly inside is legal and leaves nobody cut.
        subject = self._face(0.22, w=0.14)
        bystander = self._face(0.38, w=0.14)
        focus = _focus_for_sample({"t": 0.0, "boxes": [subject, bystander]},
                                  1920, 1080)
        left, right = self._rendered_window(focus, 1920, 1080)
        self.assertGreaterEqual(left, 0.0)
        self.assertLessEqual(right, 1.0)
        self.assertEqual(self._visible_share(bystander, left, right), 1.0,
                         "bystander is still cut by the frame edge")
        self.assertEqual(self._visible_share(subject, left, right), 1.0,
                         "subject must stay fully framed")

    def test_a_face_by_the_pinned_source_edge_is_not_left_half_visible(self):
        # Regression: the planner measured the window at its unclamped centre
        # (-0.13 here), saw nobody cut and returned immediately, while FFmpeg
        # pinned x=0 and drew the right border across 82% of a bystander.
        subject = self._face(0.08, w=0.10)
        bystander = self._face(0.38, w=0.10)
        focus = _focus_for_sample({"t": 0.0, "boxes": [subject, bystander]},
                                  656, 480)
        left, right = self._rendered_window(focus, 656, 480)
        self.assertGreaterEqual(self._visible_share(bystander, left, right),
                                0.99,
                                "bystander is bisected by the rendered edge")
        self.assertEqual(self._visible_share(subject, left, right), 1.0,
                         "subject must stay fully framed")

    def test_three_person_group_is_cropped_not_letterboxed(self):
        # Three speakers spread across a landscape frame. One 9:16 window can
        # hold two of them, so the clip must be cropped and tracked (large
        # subjects) instead of framed as a full-width picture band.
        samples = [{"t": 0.5 + i, "boxes": [
            self._face(0.18), self._face(0.38), self._face(0.58),
        ]} for i in range(6)]
        report = composition_report(samples, 1920, 1080)
        self.assertGreaterEqual(report["focus_share"], 0.45)
        self.assertEqual(report["max_faces"], 2)
        self.assertEqual(report["avg_visible"], 3)
        mode, reason = choose_reframe_mode(report, 1080, 140.0)
        self.assertEqual(mode, "crop", reason)

        track = build_track(samples, 1920, 1080)
        self.assertEqual(track[0]["composition"], "two-person")
        # It follows one pair rather than averaging all three into a window
        # that would clip the outer two.
        self.assertNotAlmostEqual(track[0]["cx_norm"], 0.5, places=2)

    def test_crowd_is_reframed_to_a_group_not_letterboxed(self):
        # Five people spread across the frame. A 9:16 window can still hold a
        # pair, so the clip follows that pair (large subjects) instead of
        # shrinking the whole frame into a band.
        samples = [{"t": 0.5 + i, "boxes": [
            self._face(cx) for cx in (0.1, 0.3, 0.5, 0.7, 0.9)
        ]} for i in range(6)]
        report = composition_report(samples, 1920, 1080)
        self.assertLess(report["focus_share"], 0.5)
        mode, reason = choose_reframe_mode(report, 1080, 140.0)
        self.assertEqual(mode, "crop", reason)
        track = build_track(samples, 1920, 1080)
        self.assertEqual(track[0]["composition"], "two-person")
        # The followed pair is one of the real pairs, not the frame centre.
        self.assertTrue(any(abs(track[0]["cx_norm"] - value) < 0.03
                            for value in (0.2, 0.4, 0.6, 0.8)),
                        track[0]["cx_norm"])

    def test_close_up_is_fitted_regardless_of_group(self):
        report = {"samples": 5, "focus_share": 1.0, "max_faces": 1}
        mode, reason = choose_reframe_mode(report, 1080, 800.0)
        self.assertEqual(mode, "fit")
        self.assertIn("close-up", reason)

    def test_group_following_is_sticky_between_equal_people(self):
        # Two almost equally large people far apart. The second sample's right
        # face is marginally bigger; without hysteresis the frame would flip
        # sides. Within the stickiness margin the established group keeps the
        # frame, so the camera does not hop between them.
        samples = [
            {"t": 0.5, "boxes": [self._face(0.2, w=0.10), self._face(0.8, w=0.095)]},
            {"t": 1.5, "boxes": [self._face(0.2, w=0.10), self._face(0.8, w=0.099)]},
            {"t": 2.5, "boxes": [self._face(0.2, w=0.10), self._face(0.8, w=0.099)]},
        ]
        track = build_track(samples, 1920, 1080)
        self.assertLess(track[0]["cx_norm"], 0.5)
        self.assertTrue(all(point["cx_norm"] < 0.5 for point in track),
                        [point["cx_norm"] for point in track])

    def test_vertical_position_is_tracked_when_the_frame_allows_it(self):
        # A 1080x1920 source is exactly 9:16, so there is no vertical room;
        # a 1080x2400 phone capture has room and must follow the subject.
        samples = [
            {"t": 0.5, "cx_norm": 0.5, "cy_norm": 0.2,
             "boxes": [{"cx": 0.5, "cy": 0.2, "w": 0.2, "h": 0.2}]},
            {"t": 3.5, "cx_norm": 0.5, "cy_norm": 0.8,
             "boxes": [{"cx": 0.5, "cy": 0.8, "w": 0.2, "h": 0.2}]},
        ]
        track = smooth_track(build_track(samples, 1080, 2400), window=1)
        keyframes = crop_keyframes(track, 1080, 2400)
        crop = crop_filter_expression(keyframes, 1080, 2400, 5.0)
        self.assertEqual(crop["crop_height"], 1920)
        ys = [k["y"] for k in crop["keyframes"]]
        self.assertLess(min(ys), max(ys))
        self.assertTrue(all(0 <= y <= 2400 - 1920 for y in ys))

    def test_animated_expression_is_valid_ffmpeg(self):
        # Regression: the ternary used to close lt() after the move value, so
        # lt() received four arguments and FFmpeg rejected EVERY animated crop
        # ("Missing ')' or too many args in 'lt("). No rendered clip survived
        # on real footage. Validate the expression with FFmpeg itself.
        kf = [
            {"t": 0.0, "cx_norm": 0.50, "cy_norm": 0.5},
            {"t": 1.2, "cx_norm": 0.62, "cy_norm": 0.5},
            {"t": 2.0, "cx_norm": 0.40, "cy_norm": 0.5},
            {"t": 3.6, "cx_norm": 0.55, "cy_norm": 0.5},
        ]
        crop = crop_filter_expression(kf, 640, 360, 4.0)
        expression = crop["filter"]
        self.assertIn("if(lt(", expression)
        # lt() must take exactly two arguments: lt(t,X)
        self.assertNotRegex(expression, r"lt\(t,[^()]*,[^()]*,if")
        self.assertEqual(expression.count("("), expression.count(")"))
        # No stray empty argument ("...,,") left behind by expression maths.
        self.assertNotIn(",,if", expression)

        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "crop.mp4")
            proc = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                 "-i", "testsrc2=s=640x360:r=30:d=4", "-vf", expression,
                 "-frames:v", "6", "-y", out],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 0,
                             f"FFmpeg rejected the crop expression: {proc.stderr[-400:]}")
            self.assertGreater(os.path.getsize(out), 0)

    def test_expression_survives_extremes(self):
        # Faces hugging both edges; clamped pixel x must stay in frame.
        positions = [0.05] * 5 + [0.95] * 5
        track = smooth_track(build_track(self._samples(positions)), window=3)
        keyframes = crop_keyframes(track, 1920, 1080)
        crop = crop_filter_expression(keyframes, 1920, 1080, 10.0)
        max_x = 1920 - crop["crop_width"]
        for point in crop["keyframes"]:
            self.assertGreaterEqual(point["x"], 0)
            self.assertLessEqual(point["x"], max_x)


class AssCaptionTests(unittest.TestCase):
    def test_ass_time_format(self):
        self.assertEqual(_ass_time(0), "0:00:00.00")
        self.assertEqual(_ass_time(75.5), "0:01:15.50")
        self.assertEqual(_ass_time(3671.5), "1:01:11.50")

    def test_caption_groups_split_long_windows(self):
        words = [{"word": w, "start": i * 0.5, "end": i * 0.5 + 0.4}
                 for i, w in enumerate(["one", "two", "three", "four", "five",
                                        "six", "seven", "eight", "nine"])]
        groups = caption_group_for_window(words, 0.0, 5.0, max_tokens=4)
        self.assertEqual(len(groups), 3)
        self.assertEqual([g[0]["word"] for g in groups], ["one", "five", "nine"])

    def test_build_ass_events_relies_on_relative_times(self):
        style = {"font_name": "Arial", "font_size": 20, "primary": "&H00FFFFFF",
                 "outline": "&H00000000", "outline_width": 2, "shadow": 0,
                 "bold": False, "uppercase": False, "margin_v": 60}
        segments = [{
            "start": 10.0, "end": 13.0, "text": "hello world",
            "words": [
                {"word": "hello", "start": 10.0, "end": 10.5, "probability": 0.9},
                {"word": "world", "start": 10.6, "end": 12.9, "probability": 0.9},
            ],
        }]
        lines = build_ass_events(segments, clip_start=10.0, clip_end=20.0,
                                 style=style, target_height=1920)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Dialogue: 0,0:00:00.00,"))
        self.assertIn("hello world", lines[0])

    def test_events_skip_segments_outside_clip(self):
        style = {"font_name": "Arial", "font_size": 20, "primary": "&H00FFFFFF",
                 "outline": "&H00000000", "outline_width": 2, "shadow": 0,
                 "bold": False, "uppercase": False, "margin_v": 60}
        segments = [
            {"start": 0.0, "end": 5.0, "text": "before", "words": []},
            {"start": 30.0, "end": 35.0, "text": "after", "words": []},
        ]
        lines = build_ass_events(segments, 10.0, 20.0, style, 1920)
        self.assertEqual(lines, [])

    def test_ffescape_windows_path(self):
        escaped = _ffescape(r"C:\Users\j l\cache\x.ass")
        self.assertNotIn("\\", escaped.replace("\\:", ""))  # backslashes -> forward
        self.assertIn("C\\:/Users/j l/cache/x.ass", escaped)


class _FakeJob:
    def __init__(self):
        self.updates = []

    def update(self, **kwargs):
        self.updates(kwargs) if False else self.updates.append(kwargs)

    def check_cancel(self):
        pass


class _FakeFfmpeg:
    """Records commands; probes return canned metadata."""

    def __init__(self, fail_render=False, content=None):
        self.commands = []
        self.fail_render = fail_render
        self.content = content

    def video_encoder_args(self, crf=20, preset="veryfast"):
        return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf)]

    def content_rect(self, path, duration_s=None, limit=24):
        """Picture rectangle inside the nominal frame (padding detection)."""
        if self.content is not None:
            return dict(self.content)
        probe = self.probe(path)
        video = probe.get("video") or {}
        return {"x": 0, "y": 0, "width": int(video.get("width") or 1920),
                "height": int(video.get("height") or 1080),
                "source": "frame", "samples": 0}

    def ffmpeg_path(self):
        # Real binary so the QC blackdetect scan genuinely runs; the fake only
        # intercepts the encode call itself.
        return "ffmpeg"

    def probe(self, path):
        self.commands.append(("probe", path))
        if os.path.basename(path).startswith("r-"):
            return {"video": {"codec": "h264", "width": 1080, "height": 1920},
                    "duration_s": 10.0, "size_bytes": 500_000}
        return {"video": {"codec": "h264", "width": 1920, "height": 1080, "fps": 30.0},
                "duration_s": 60.0, "size_bytes": 10_000_000}

    def extract_audio_wav(self, *a, **k):
        raise NotImplementedError


class _FakeTranscription:
    def __init__(self, transcript):
        self._transcript = transcript

    def get_transcript(self, project_id):
        return self._transcript


class _FakeVision:
    def __init__(self, available=False):
        self.available = available

    def info(self):
        return {"import_ok": self.available}

    def load_detector(self):
        return object()

    def sample_timestamps(self, duration_s, interval_s=1.0):
        return [1.0]

    def detect_faces_at(self, detector, path, timestamps):
        return [{"t": t, "cx_norm": 0.5, "faces": 1} for t in timestamps]

    def detect_content_focus(self, path, timestamps):
        return None


class _ContentVision(_FakeVision):
    """No face at all, but the picture has a clear subject off-centre."""

    def __init__(self, cx=0.25, available=True):
        super().__init__(available=available)
        self.cx = cx

    def detect_faces_at(self, detector, path, timestamps):
        return [{"t": t, "cx_norm": None, "faces": 0} for t in timestamps]

    def detect_content_focus(self, path, timestamps):
        return {"cx_norm": self.cx, "cy_norm": 0.5, "frames": len(timestamps),
                "window_share": 0.71, "centre_share": 0.3, "spread": 1.0}


class _NoFaceVision(_FakeVision):
    def detect_faces_at(self, detector, path, timestamps):
        return [{"t": t, "cx_norm": None, "faces": 0} for t in timestamps]


class _CrowdVision(_FakeVision):
    """Four people spread across a wide frame: no 9:16 window holds them."""

    def __init__(self, available=True):
        super().__init__(available=available)

    def sample_timestamps(self, duration_s, interval_s=1.0):
        return [1.0 + i for i in range(4)]

    def detect_faces_at(self, detector, path, timestamps):
        boxes = [{"cx": 0.12, "cy": 0.45, "w": 0.07, "h": 0.12},
                 {"cx": 0.38, "cy": 0.45, "w": 0.07, "h": 0.12},
                 {"cx": 0.64, "cy": 0.45, "w": 0.07, "h": 0.12},
                 {"cx": 0.89, "cy": 0.45, "w": 0.07, "h": 0.12}]
        return [{"t": t, "cx_norm": 0.5, "faces": len(boxes), "boxes": boxes}
                for t in timestamps]


class _PanningVision(_FakeVision):
    def sample_timestamps(self, duration_s, interval_s=1.0):
        return [1.0 + i for i in range(8)]

    def detect_faces_at(self, detector, path, timestamps):
        step = 0.6 / max(1, len(timestamps) - 1)
        return [{"t": t, "cx_norm": 0.2 + step * i, "faces": 1}
                for i, t in enumerate(timestamps)]


class _FakeSettings:
    def __init__(self, root):
        self.data_root = root

    def get(self, key):
        return None


class RenderServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="render-test-")
        self.addCleanup(self.tmp.cleanup)
        self.project_id = "p1"
        os.makedirs(os.path.join(self.tmp.name, "projects", self.project_id), exist_ok=True)
        os.makedirs(os.path.join(self.tmp.name, "output", self.project_id), exist_ok=True)

    def _service(self, ffmpeg=None, vision=None):
        settings = _FakeSettings(self.tmp.name)
        projects = type("P", (), {"set_renders_meta": lambda self, pid, meta: None})()
        transcript = {"status": "ready", "segments": [{
            "id": 0, "start": 0.0, "end": 60.0, "text": "hello world",
            "words": [{"word": "hello", "start": 1.0, "end": 1.5, "probability": 0.9},
                      {"word": "world", "start": 1.6, "end": 2.4, "probability": 0.9}],
        }]}
        # A real dummy source file: render() checks existence on disk.
        source_path = os.path.join(self.tmp.name, "source.mp4")
        if not os.path.isfile(source_path):
            with open(source_path, "wb") as handle:
                handle.write(b"\x00" * 4096)
        self.source_path = source_path
        return RenderService(settings, type("S", (), {"data_root": self.tmp.name})(),
                             projects, ffmpeg or _FakeFfmpeg(),
                             _FakeTranscription(transcript),
                             vision or _FakeVision(available=False))

    def test_plan_landscape_uses_crop(self):
        service = self._service()
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        plan = service._plan(self.project_id, clip, {"reframe": "center"})
        self.assertEqual(plan["source"]["width"], 1920)
        self.assertEqual(plan["crop"]["crop_width"], 608)
        self.assertTrue(plan["crop"]["filter"].startswith("crop=608:1080:"))
        self.assertFalse(plan["captions"]["enabled"] is False)

    def test_plan_rejects_unknown_reframe_mode(self):
        service = self._service()
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        from core.errors import EngineError
        with self.assertRaises(EngineError) as ctx:
            service._plan(self.project_id, clip, {"reframe": "spiral"})
        self.assertEqual(ctx.exception.code, "INVALID_PARAMS")

    def test_plan_manual_mode_uses_the_editor_override(self):
        service = self._service()
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        plan = service._plan(self.project_id, clip, {
            "reframe": "manual", "manual_x_norm": 0.2, "manual_zoom": 1.5})
        self.assertEqual(plan["reframe_mode"], "manual")
        self.assertEqual(plan["manual"], {"x_norm": 0.2, "y_norm": 0.5, "zoom": 1.5})
        # Zoom narrows BOTH dimensions of the 9:16 window (608x1080 -> 404x720
        # at 1.5x), so zooming in never stretches the picture. The window is
        # centred vertically and its left edge is clamped inside the source.
        self.assertEqual(plan["crop"]["crop_width"], 404)
        self.assertEqual(plan["crop"]["crop_height"], 720)
        self.assertEqual(plan["crop"]["filter"], "crop=404:720:182:180")

    def test_plan_manual_mode_rejects_out_of_range_values(self):
        from core.errors import EngineError
        service = self._service()
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        for bad in ({"reframe": "manual", "manual_x_norm": 1.4},
                    {"reframe": "manual", "manual_zoom": 5.0}):
            with self.assertRaises(EngineError) as ctx:
                service._plan(self.project_id, clip, bad)
            self.assertEqual(ctx.exception.code, "INVALID_PARAMS")

    def test_manual_is_an_official_reframe_mode(self):
        from services.render_service import REFRAME_MODES
        self.assertIn("manual", REFRAME_MODES)

    def test_plan_face_mode_tracks_and_uses_track(self):
        service = self._service(vision=_PanningVision(available=True))
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        plan = service._plan(self.project_id, clip, {"reframe": "face"})
        self.assertEqual(plan["reframe_mode"], "face")
        self.assertGreater(plan["track_points"], 0)
        self.assertGreater(len(plan["crop"]["keyframes"]), 1)
        self.assertIn("if(lt(t,", plan["crop"]["filter"])

    def test_plan_face_mode_falls_back_when_no_faces(self):
        service = self._service(vision=_NoFaceVision(available=True))
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        plan = service._plan(self.project_id, clip, {"reframe": "face"})
        self.assertEqual(plan["reframe_mode"], "center")
        self.assertEqual(plan["track_points"], 0)

    def test_plan_frames_on_content_when_no_face_is_found(self):
        # Hands / whiteboard / wide shots: the crop must follow the picture's
        # subject instead of blindly centring the frame.
        service = self._service(vision=_ContentVision(cx=0.25))
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        plan = service._plan(self.project_id, clip, {"reframe": "auto"})
        self.assertEqual(plan["reframe_mode"], "content")
        self.assertGreater(plan["track_points"], 0)
        self.assertIn("content", plan["compositions"])
        # A focused subject means a STATIC crop (no jitter), placed left of
        # centre and still clamped inside the 1920px source.
        self.assertEqual(len(plan["crop"]["keyframes"]), 1)
        x = plan["crop"]["keyframes"][0]["x"]
        self.assertLess(x, (1920 - 608) // 2)
        self.assertGreaterEqual(x, 0)

    def test_plan_center_mode_skips_vision_entirely(self):
        class _ExplodingVision(_FakeVision):
            def load_detector(self):
                raise AssertionError("centre crop must not load the detector")

        service = self._service(vision=_ExplodingVision(available=True))
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        plan = service._plan(self.project_id, clip, {"reframe": "center"})
        self.assertEqual(plan["reframe_mode"], "center")

    def test_plan_portrait_source_is_not_cropped(self):
        class _PortraitFfmpeg(_FakeFfmpeg):
            def probe(self, path):
                data = _FakeFfmpeg.probe(self, path)
                data["video"] = {"codec": "h264", "width": 1080, "height": 1920}
                return data

        service = self._service(ffmpeg=_PortraitFfmpeg())
        clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}
        plan = service._plan(self.project_id, clip, {"reframe": "auto"})
        self.assertEqual(plan["source"]["width"], 1080)
        # A portrait source already fits 9:16 - no horizontal crop is applied.
        self.assertEqual(plan["crop"]["crop_width"], 1080)
        self.assertEqual(plan["track_points"], 0)

    # ------------------------------------------------ user framing styles
    def _plan_clip(self):
        return {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                "source_path": self.source_path}

    def test_plan_preserve_full_frame_never_crops_and_does_not_track(self):
        class _ExplodingVision(_FakeVision):
            def load_detector(self):
                raise AssertionError("Preserve Full Frame must not crop or track")

        service = self._service(vision=_ExplodingVision(available=True))
        plan = service._plan(self.project_id, self._plan_clip(),
                             {"reframe": "preserve", "captions": False})
        self.assertEqual(plan["reframe_mode"], "fit")
        self.assertEqual(plan["framing_style"], "preserve")
        self.assertEqual(plan["crop"]["filter"], "")
        self.assertEqual(plan["track_points"], 0)
        self.assertEqual(plan["crop"]["keyframes"], [])

    def test_plan_fullscreen_crops_a_crowd_that_smart_would_compose(self):
        crowd = _CrowdVision(available=True)
        smart = self._service(vision=crowd)._plan(
            self.project_id, self._plan_clip(), {"reframe": "smart"})
        fullscreen = self._service(vision=crowd)._plan(
            self.project_id, self._plan_clip(), {"reframe": "fullscreen"})
        self.assertEqual(smart["reframe_mode"], "fit")
        # A tracked crop records what made the frame ("face"), while the style
        # still says which user choice produced it.
        self.assertEqual(fullscreen["reframe_mode"], "face")
        self.assertEqual(fullscreen["framing_style"], "fullscreen")
        self.assertTrue(fullscreen["crop"]["filter"].startswith("crop="))

    def test_plan_rejects_an_unknown_content_preset(self):
        from core.errors import EngineError
        service = self._service()
        with self.assertRaises(EngineError) as ctx:
            service._plan(self.project_id, self._plan_clip(),
                          {"reframe": "smart", "content_preset": "nope"})
        self.assertEqual(ctx.exception.code, "INVALID_PARAMS")

    def test_plan_records_the_requested_style_and_preset(self):
        service = self._service()
        plan = service._plan(self.project_id, self._plan_clip(),
                             {"reframe": "smart", "content_preset": "talking_head"})
        self.assertEqual(plan["framing_style"], "smart")
        self.assertEqual(plan["content_preset"], "talking_head")

    def test_preserve_is_an_official_reframe_mode(self):
        from services.render_service import REFRAME_MODES
        for style in ("smart", "preserve", "fullscreen"):
            self.assertIn(style, REFRAME_MODES)

    def test_crop_is_clamped_inside_the_source_content_rectangle(self):
        # 1280x720 with a 22 px padded right edge (the reproduced defect).
        class _PaddedFfmpeg(_FakeFfmpeg):
            def probe(self, path):
                data = _FakeFfmpeg.probe(self, path)
                if not os.path.basename(path).startswith("r-"):
                    data["video"] = {"codec": "h264", "width": 1280,
                                     "height": 720, "fps": 30.0}
                return data

            def content_rect(self, path, duration_s=None, limit=24):
                return {"x": 0, "y": 0, "width": 1258, "height": 720,
                        "source": "cropdetect", "samples": 3}

        class _EdgeVision(_FakeVision):
            def sample_timestamps(self, duration_s, interval_s=1.0):
                return [1.0, 2.0]

            def detect_faces_at(self, detector, path, timestamps):
                # The subject sits at the right edge of the real picture.
                return [{"t": t, "cx_norm": 0.70, "faces": 1,
                         "boxes": [{"cx": 0.70, "cy": 0.5,
                                    "w": 0.12, "h": 0.22}]}
                        for t in timestamps]

        service = self._service(ffmpeg=_PaddedFfmpeg(),
                                vision=_EdgeVision(available=True))
        plan = service._plan(self.project_id, self._plan_clip(), {"reframe": "smart"})
        self.assertEqual(plan["content_rect"]["width"], 1258)
        width = plan["crop"]["crop_width"]
        for keyframe in plan["crop"]["keyframes"]:
            self.assertLessEqual(int(keyframe["x"]) + width, 1258,
                                 "crop must never expose the padded edge")

    # ------------------------------------------------------- caption layout QC
    def _ass_file(self, name, style, events):
        path = os.path.join(self.tmp.name, name)
        lines = [build_ass_header(style, 1080, 1920)]
        lines.extend(events)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        return path

    def _captions_plan(self, **overrides):
        captions = {"enabled": True, "preset": "clean", "events": 1}
        captions.update(overrides)
        return {"captions": captions}

    def test_caption_layout_measures_the_real_text_box(self):
        from services.render_service import CAPTION_PRESETS

        style = dict(CAPTION_PRESETS["clean"])
        style["margin_h"] = 90
        words = [{"word": w, "start": 0.6 + 0.3 * i, "end": 0.9 + 0.3 * i}
                 for i, w in enumerate(["This", "is", "a", "caption", "line"])]
        events = build_ass_from_words(words, style, clip_duration=6.0)
        ass = self._ass_file("caps.ass", style, events)
        result = self._service()._caption_layout_check(
            ass, self._captions_plan(), 6.0)
        self.assertTrue(result["checked"], result)
        self.assertEqual(result["events"], 1)
        self.assertEqual(result["hard_failures"], [])
        self.assertTrue(result["samples"], "no caption frame was measured")
        x, y, width, height = result["samples"][0]["box"]
        self.assertGreater(width, 40)
        self.assertGreater(height, 20)
        # Centred horizontally, and above the bottom platform UI strip.
        self.assertAlmostEqual(x + width / 2.0, 540, delta=60)
        self.assertLessEqual(y + height, 1920 - 260 + 60)
        self.assertEqual(result["issues"], [])

    def test_caption_layout_flags_captions_that_leave_the_frame(self):
        from services.render_service import CAPTION_PRESETS

        style = dict(CAPTION_PRESETS["clean"])
        style["margin_v"] = -900  # pushes the block below the bottom edge
        events = build_ass_from_words(
            [{"word": "lowered", "start": 0.5, "end": 1.5}], style, 6.0)
        ass = self._ass_file("low.ass", style, events)
        result = self._service()._caption_layout_check(
            ass, self._captions_plan(), 6.0)
        self.assertTrue(result["hard_failures"], result)

    def test_caption_layout_flags_events_that_render_nothing(self):
        from services.render_service import CAPTION_PRESETS

        style = dict(CAPTION_PRESETS["clean"])
        # An event with no glyphs at all is what a missing/broken font looks
        # like: the pipeline thinks it burned captions and the viewer sees none.
        events = ["Dialogue: 0,0:00:00.50,0:00:02.00,Cap,,0,0,0,,   "]
        ass = self._ass_file("blank.ass", style, events)
        result = self._service()._caption_layout_check(
            ass, self._captions_plan(), 6.0)
        self.assertIn("captions not rendered", result["hard_failures"])

    def test_parse_ass_dialogues_reads_only_real_events(self):
        from services.render_service import parse_ass_dialogues

        ass = os.path.join(self.tmp.name, "parse.ass")
        with open(ass, "w", encoding="utf-8") as handle:
            handle.write("[Events]\n"
                         "Dialogue: 0,0:00:01.00,0:00:02.50,Cap,,0,0,0,,hello\n"
                         "Dialogue: 0,broken,line\n")
        events = parse_ass_dialogues(ass)
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(events[0]["start"], 1.0)
        self.assertAlmostEqual(events[0]["end"], 2.5)
        self.assertEqual(events[0]["text"], "hello")

    def test_detect_faces_returns_plain_floats(self):
        # cv2 returns numpy float32 boxes; these must be coerced to Python
        # floats or the render meta would not be JSON-serialisable.
        import numpy as np
        from services import vision_service as vs_mod

        class _Det:
            def setInputSize(self, size):
                self.size = size

            def detect(self, frame):
                return 2, np.array(
                    [[10.0, 20.0, 30.0, 40.0, 0.9],
                     [100.0, 50.0, 20.0, 20.0, 0.8]], dtype=np.float32)

        class _Cap:
            def isOpened(self):
                return True

            def get(self, prop):
                return {1: 25.0, 3: 1280.0, 4: 720.0}.get(prop, 0)

            def set(self, prop, value):
                return True

            def read(self):
                return True, np.zeros((720, 1280, 3), dtype=np.uint8)

            def release(self):
                pass

        class _Module:
            CAP_PROP_FPS, CAP_PROP_FRAME_WIDTH = 1, 3
            CAP_PROP_FRAME_HEIGHT, CAP_PROP_POS_FRAMES = 4, 5
            VideoCapture = staticmethod(lambda path: _Cap())

            @staticmethod
            def resize(frame, size):
                return np.zeros((size[1], size[0], 3), dtype=np.uint8)

        original = dict(vs_mod._vision_import_state)
        # done=True matters: _cv2() re-imports (and overwrites the stub) when the
        # warm-up state says it never ran.
        vs_mod._vision_import_state.update(module=_Module, done=True, error=None)
        # detect_faces_at validates the path before opening it (a missing file
        # is a NOT_FOUND error, not a silent empty track), so the stub capture
        # needs a real path to stand in for the video.
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as handle:
            fake_video = handle.name
        self.addCleanup(lambda: os.path.exists(fake_video) and os.unlink(fake_video))
        try:
            service = vs_mod.VisionService.__new__(vs_mod.VisionService)
            samples = service.detect_faces_at(_Det(), fake_video, [0.5, 1.5])
        finally:
            vs_mod._vision_import_state.clear()
            vs_mod._vision_import_state.update(original)
        self.assertEqual(len(samples), 2)
        for sample in samples:
            self.assertIsInstance(sample["cx_norm"], float)
            self.assertIsInstance(sample["faces"], int)
        # Mean of the two face centres over the 640px analysis width.
        self.assertAlmostEqual(samples[0]["cx_norm"], 67.5 / 640.0, places=4)
        self.assertEqual(samples[0]["faces"], 2)
        # Boxes and vertical centres are exported for crop composition too.
        self.assertEqual(len(samples[0]["boxes"]), 2)
        self.assertIsInstance(samples[0]["cy_norm"], float)
        import json
        json.dumps(samples)  # must be JSON-serialisable (no numpy scalars)

    def test_clipped_faces_detects_a_head_cut_by_the_frame(self):
        # Face at the right edge of a 1080x1920 output: its right side is gone.
        faces = [[700.0, 600.0, 400.0, 420.0, 0.9]]
        clipped = clipped_faces(faces, 1080.0, 1920.0)
        self.assertEqual(len(clipped), 1)
        self.assertLess(clipped[0]["right_gap"], 0)

    def test_clipped_faces_accepts_a_well_composed_subject(self):
        faces = [[340.0, 620.0, 400.0, 420.0, 0.9]]
        self.assertEqual(clipped_faces(faces, 1080.0, 1920.0), [])

    def test_render_writes_meta_and_qc(self):
        # The fake "encode" copies a real, decodable mp4 into the output path
        # so the QC pass (probe + blackdetect via real ffmpeg) is exercised
        # genuinely end-to-end.
        import shutil
        import subprocess as sp
        fixture = os.path.join(self.tmp.name, "fixture.mp4")
        if not os.path.isfile(fixture):
            sp.run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=10:size=1080x1920:rate=10",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", fixture],
                   check=True, capture_output=True, timeout=300)

        service = self._service(ffmpeg=_FakeFfmpeg())

        real_popen = sp.Popen

        import io as _io

        class _FakeProc:
            """Intercepts ONLY the render encode and copies a real decodable
            mp4 into place. The QC probe/blackdetect calls are delegated to the
            real ffmpeg so the quality check is exercised for real."""

            returncode = 0

            def __init__(self, command, **kwargs):
                _FakeProc.command = command
                if any("blackdetect" in str(a) for a in command):
                    self._real = real_popen(command, **kwargs)
                    return
                self._real = None
                self.stderr = _io.StringIO("")

            def wait(self, timeout=None):
                if self._real is not None:
                    return self._real.wait(timeout=timeout)
                shutil.copyfile(fixture, _FakeProc.command[-1])
                return 0

            def poll(self):
                if self._real is not None:
                    return self._real.poll()
                return _FakeProc.returncode

            def kill(self):
                if self._real is not None:
                    self._real.kill()

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                if self._real is not None:
                    return self._real.__exit__(*exc)
                return False

            def communicate(self, input=None, timeout=None):
                if self._real is not None:
                    return self._real.communicate(input=input, timeout=timeout)
                return ("", "")

            def __getattr__(self, name):
                real = self.__dict__.get("_real")
                if real is None:
                    raise AttributeError(name)
                return getattr(real, name)

        import services.render_service as rs
        original = rs.subprocess.Popen
        rs.subprocess.Popen = _FakeProc
        try:
            clip = {"id": "c001", "start": 5.0, "end": 15.0, "duration_s": 10.0,
                    "score": 88.0, "text_preview": "hello world"}
            project = {"id": self.project_id,
                       "source_media": {"path": self.source_path, "has_audio": True}}
            result = service.render(_FakeJob(), project, clip,
                                    {"captions": True, "caption_preset": "clean"})
        finally:
            rs.subprocess.Popen = original
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["qc"]["summary"].find("1080x1920"), 0)
        meta = service.get_render(self.project_id, result["render_id"])
        self.assertEqual(meta["clip_id"], "c001")
        self.assertEqual(meta["plan"]["captions"]["preset"], "clean")
        self.assertTrue(meta["qc"]["passed"])
        self.assertEqual(len(service.list_renders(self.project_id)), 1)

    def test_blackdetect_flags_an_all_black_render(self):
        # Regression: `pix_th` is a per-pixel luma threshold, not a black
        # fraction. The old value (0.90) flagged good renders as 100% black;
        # this pins the corrected behaviour in BOTH directions.
        import subprocess as sp

        service = self._service()
        black = os.path.join(self.tmp.name, "black.mp4")
        sp.run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i",
                "color=c=black:duration=3:size=1080x1920:rate=10",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", black],
               check=True, capture_output=True, timeout=300)
        result = service._blackdetect(black)
        self.assertFalse(result["passed"],
                         "an all-black render is an encode failure and must fail")
        self.assertEqual(result["issues"][0]["check"], "black_frames")
        self.assertIn("black", result["issues"][0]["detail"])

    def test_blackdetect_passes_a_normal_render(self):
        import subprocess as sp

        service = self._service()
        good = os.path.join(self.tmp.name, "good.mp4")
        sp.run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i",
                "testsrc=duration=3:size=1080x1920:rate=10",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", good],
               check=True, capture_output=True, timeout=300)
        result = service._blackdetect(good)
        self.assertTrue(result["passed"], "a normal render must not be flagged")
        self.assertEqual(result["issues"], [])


    def test_get_render_not_found(self):
        service = self._service()
        from core.errors import EngineError
        with self.assertRaises(EngineError) as ctx:
            service.get_render(self.project_id, "r-nope")
        self.assertEqual(ctx.exception.code, "NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
