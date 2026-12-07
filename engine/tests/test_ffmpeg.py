"""Tests for the FFmpeg service: parsing, discovery, probing.

The real-encode/probe tests skip automatically when FFmpeg is absent,
so the suite stays portable.
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from core.errors import ExternalToolError, NotFoundError
from services import ffmpeg_service
from services.ffmpeg_service import FfmpegService, _parse_fps, sample_content_box
from services.settings_service import SettingsService


def make_service(tmp):
    settings = SettingsService(tmp)
    return FfmpegService(settings)


class ParseFpsTests(unittest.TestCase):
    def test_fractional(self):
        self.assertAlmostEqual(_parse_fps("30000/1001"), 29.97, places=2)

    def test_plain(self):
        self.assertAlmostEqual(_parse_fps("25"), 25.0)

    def test_zero_denominator(self):
        self.assertIsNone(_parse_fps("30/0"))

    def test_garbage(self):
        self.assertIsNone(_parse_fps("abc"))


class ContentScanTests(unittest.TestCase):
    """The LGPL build has no cropdetect, so the frame scan must find padding."""

    def test_frame_scan_finds_a_letterboxed_picture(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not available")
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "padded.mp4")
            subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error",
                 "-f", "lavfi", "-i", "testsrc=size=480x270:rate=10:duration=2",
                 "-vf", "pad=640:360:80:45:black", "-y", source],
                check=True, timeout=120,
            )
            box = sample_content_box(ffmpeg, source, 640, 360, window_s=2, limit=24)
        self.assertIsNotNone(box)
        self.assertAlmostEqual(box["x"], 80, delta=4)
        self.assertAlmostEqual(box["y"], 45, delta=4)
        self.assertAlmostEqual(box["width"], 480, delta=8)
        self.assertAlmostEqual(box["height"], 270, delta=8)


class DiscoveryTests(unittest.TestCase):
    def test_override_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "my-ffmpeg.exe")
            with open(fake, "w") as handle:
                handle.write("not really ffmpeg")
            service = make_service(tmp)
            service._settings.update({"ffmpeg_path": fake})
            self.assertEqual(service.ffmpeg_path(), fake)

    def test_not_found_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            with mock.patch.object(ffmpeg_service.shutil, "which", return_value=None), \
                 mock.patch.object(ffmpeg_service.os.path, "expanduser", side_effect=lambda p: p), \
                 mock.patch.object(ffmpeg_service, "_COMMON_FFMPEG_DIRS", []):
                self.assertIsNone(service.ffmpeg_path())

    def test_check_reports_both(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            info = service.check()
            self.assertIn("ffmpeg", info)
            self.assertIn("ffprobe", info)


class EncoderSelectionTests(unittest.TestCase):
    def test_auto_prefers_libx264_when_the_build_has_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            with mock.patch.object(service, "encoders",
                                   return_value=["libx264", "h264_mf"]):
                self.assertEqual(service.video_encoder(), "libx264")
                self.assertIn("libx264", service.video_encoder_args())

    def test_auto_uses_media_foundation_when_libx264_is_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            with mock.patch.object(service, "encoders",
                                   return_value=["h264_mf", "h264_nvenc"]):
                self.assertEqual(service.video_encoder(), "h264_mf")
                args = service.video_encoder_args()
                self.assertIn("h264_mf", args)
                self.assertIn("quality", args)
                self.assertNotIn("-crf", args)

    def test_explicit_encoder_must_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            service._settings.update({"h264_encoder": "h264_mf"})
            with mock.patch.object(service, "encoders",
                                   return_value=["libx264"]):
                with self.assertRaises(ExternalToolError) as caught:
                    service.video_encoder()
                self.assertEqual(caught.exception.code, "ENCODER_UNAVAILABLE")


class ProbeParsingTests(unittest.TestCase):
    FAKE_JSON = (
        '{"format": {"format_name": "mov,mp4", "duration": "12.5", "size": "1024", "bit_rate": "800000"},'
        ' "streams": ['
        '{"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080,'
        ' "avg_frame_rate": "30000/1001", "pix_fmt": "yuv420p"},'
        '{"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2,'
        ' "channel_layout": "stereo"}]}'
    )

    def test_probe_parses_streams(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            media = os.path.join(tmp, "clip.mp4")
            with open(media, "w") as handle:
                handle.write("stub")

            def fake_run(cmd, **_kwargs):
                self.assertIn("-print_format", cmd)
                return 0, self.FAKE_JSON, ""

            with mock.patch.object(ffmpeg_service, "run_command", side_effect=fake_run), \
                 mock.patch.object(service, "ffprobe_path", return_value="ffprobe-stub"):
                result = service.probe(media)

            self.assertEqual(result["container"], "mov,mp4")
            self.assertAlmostEqual(result["duration_s"], 12.5)
            self.assertEqual(result["video"]["width"], 1920)
            self.assertAlmostEqual(result["video"]["fps"], 29.97, places=2)
            self.assertEqual(result["audio"]["channels"], 2)

    def test_probe_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            with mock.patch.object(service, "ffprobe_path", return_value="ffprobe-stub"):
                with self.assertRaises(NotFoundError):
                    service.probe(os.path.join(tmp, "missing.mp4"))

    def test_encode_test_failure_surfaces_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            with mock.patch.object(ffmpeg_service, "run_command", return_value=(1, "", "boom boom")), \
                 mock.patch.object(service, "ffmpeg_path", return_value="ffmpeg-stub"), \
                 mock.patch.object(service, "encoders", return_value=["libx264"]):
                with self.assertRaises(ExternalToolError) as caught:
                    service.encode_test(os.path.join(tmp, "out.mp4"))
                self.assertIn("boom", caught.exception.details.get("stderr_tail", ""))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
class RealFfmpegTests(unittest.TestCase):
    def test_real_probe_of_real_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            out = os.path.join(tmp, "probe-me.mp4")
            service.encode_test(out)
            probe = service.probe(out)
            self.assertAlmostEqual(probe["duration_s"], 1.0, delta=0.3)
            self.assertEqual(probe["video"]["codec"], "h264")
            self.assertIsNotNone(probe["audio"])


if __name__ == "__main__":
    unittest.main()
