"""Tests for the no-face content framing fallback (VisionService).

The crop must not fall back to a blind centre crop when the detector finds no
face: it frames the part of the picture that actually carries detail, and it
stays centred when the frame has no dominant region.
"""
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

from services import vision_service as vs_mod  # noqa: E402
from services.vision_service import _best_window, _window_share  # noqa: E402


class BestWindowTests(unittest.TestCase):
    def _columns(self, subject_centre, subject_width, frame_w=320):
        columns = [0.0] * frame_w
        lo = int(subject_centre * frame_w - subject_width * frame_w / 2)
        hi = int(subject_centre * frame_w + subject_width * frame_w / 2)
        for index in range(max(0, lo), min(frame_w, hi)):
            columns[index] = 10.0
        return columns

    def test_window_lands_on_the_subject(self):
        columns = self._columns(0.25, 0.2)
        centre, share = _best_window(columns, window=100, frame_w=320)
        # Any window that fully covers the subject ties; the tie-break keeps
        # the crop as close to the centre as possible while still covering it.
        self.assertLess(centre / 320.0, 0.4)
        self.assertGreater(share, 0.95)

    def test_diffuse_frame_prefers_the_centre(self):
        columns = [10.0] * 320
        centre, share = _best_window(columns, window=100, frame_w=320)
        self.assertAlmostEqual(centre / 320.0, 0.5, delta=0.03)
        self.assertLess(share, 0.45)  # no region dominates

    def test_window_share_matches_the_selected_window(self):
        columns = self._columns(0.8, 0.2)
        centre, share = _best_window(columns, window=100, frame_w=320)
        self.assertAlmostEqual(share, _window_share(columns, centre, 100, 320),
                               places=3)


class ContentFocusTests(unittest.TestCase):
    """Real frames through FFmpeg + OpenCV (skipped when unavailable)."""

    @classmethod
    def setUpClass(cls):
        vs_mod.warm_up_vision_imports()
        if vs_mod._cv2() is None:
            raise unittest.SkipTest("opencv is not installed")
        if shutil.which("ffmpeg") is None:
            raise unittest.SkipTest("ffmpeg is not on PATH")
        cls.tmp = tempfile.mkdtemp(prefix="content-focus-")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)

    def _video(self, name, filter_chain):
        path = os.path.join(self.tmp, name)
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=0x202020:s=1920x1080:r=10:d=4",
            "-vf", filter_chain, "-pix_fmt", "yuv420p", "-y", path,
        ], check=True, capture_output=True, timeout=120)
        return path

    def test_subject_on_the_left_is_framed(self):
        video = self._video(
            "left.mp4",
            "drawbox=x=250:y=300:w=420:h=520:color=0xE8E8E8:t=fill,"
            "noise=alls=60:allf=t+u")
        focus = vs_mod.VisionService(None, None).detect_content_focus(
            video, [0.5, 1.5, 2.5, 3.5])
        self.assertIsNotNone(focus)
        self.assertLess(focus["cx_norm"], 0.4)
        self.assertGreater(focus["window_share"], focus["centre_share"])
        self.assertEqual(focus["frames"], 4)

    def test_featureless_or_diffuse_footage_stays_centred(self):
        video = self._video("flat.mp4", "noise=alls=80:allf=t+u")
        focus = vs_mod.VisionService(None, None).detect_content_focus(
            video, [0.5, 1.5, 2.5, 3.5])
        self.assertIsNone(focus)


if __name__ == "__main__":
    unittest.main()
