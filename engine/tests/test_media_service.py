"""Tests for the media service (probe/ffmpeg mocked; file ops real)."""
import os
import tempfile
import unittest
from unittest import mock

from core.errors import InvalidParamsError, NotFoundError
from services.settings_service import SettingsService
from services.storage_service import StorageService
from services.projects_service import ProjectsService
from services.ffmpeg_service import FfmpegService
from services.media_service import MediaService


def fake_probe(path):
    return {
        "path": path,
        "container": "mov,mp4",
        "duration_s": 30.0,
        "size_bytes": 12345,
        "bitrate_bps": 800000,
        "video": {"codec": "h264", "width": 1920, "height": 1080, "fps": 30.0},
        "audio": {"codec": "aac", "sample_rate": 48000, "channels": 2},
        "stream_count": 2,
    }


class MediaServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = SettingsService(tmp.name)
        self.storage = StorageService(self.settings)
        self.storage.ensure_structure()
        self.projects = ProjectsService(self.storage)
        self.ffmpeg = FfmpegService(self.settings)
        self.media = MediaService(self.settings, self.storage, self.projects, self.ffmpeg)
        self.project = self.projects.create("Media Test")["id"]

        # a real tiny "video" file (content irrelevant; probe is mocked)
        self.video_path = os.path.join(tmp.name, "clip.mp4")
        with open(self.video_path, "wb") as handle:
            handle.write(b"\x00" * 128)

    def _service_with_probe(self, probe=fake_probe):
        return MediaService(self.settings, self.storage, self.projects,
                            _StubFfmpeg(probe))

    def test_import_copies_into_sources_and_registers(self):
        service = self._service_with_probe()
        media = service.import_media(self.project, self.video_path, copy=True)

        self.assertTrue(media["copied"])
        expected_dir = os.path.join(self.storage.data_root, "sources", self.project)
        self.assertEqual(
            os.path.normcase(os.path.realpath(os.path.dirname(media["path"]))),
            os.path.normcase(os.path.realpath(expected_dir)),
        )
        self.assertTrue(os.path.isfile(media["path"]))
        project = self.projects.get(self.project)
        self.assertEqual(project["source_media"]["duration_s"], 30.0)
        self.assertTrue(project["source_media"]["has_audio"])

    def test_import_without_copy_registers_original(self):
        service = self._service_with_probe()
        media = service.import_media(self.project, self.video_path, copy=False)
        self.assertFalse(media["copied"])
        self.assertEqual(os.path.normpath(media["path"]), os.path.normpath(self.video_path))

    def test_import_rejects_missing_file(self):
        service = self._service_with_probe()
        with self.assertRaises(NotFoundError):
            service.import_media(self.project, "Z:/nope.mp4")

    def test_import_rejects_unsupported_extension(self):
        service = self._service_with_probe()
        txt = self.video_path.replace(".mp4", ".txt")
        with open(txt, "w") as handle:
            handle.write("not a video")
        with self.assertRaises(InvalidParamsError):
            service.import_media(self.project, txt)

    def test_import_rejects_second_source(self):
        service = self._service_with_probe()
        service.import_media(self.project, self.video_path)
        with self.assertRaises(InvalidParamsError):
            service.import_media(self.project, self.video_path)

    def test_import_rejects_no_video_stream(self):
        def probe_no_video(path):
            data = fake_probe(path)
            data["video"] = None
            return data

        service = self._service_with_probe(probe_no_video)
        with self.assertRaises(InvalidParamsError):
            service.import_media(self.project, self.video_path)

    def test_extract_audio_requires_source_and_audio(self):
        service = self._service_with_probe()
        with self.assertRaises(InvalidParamsError):
            service.extract_audio(self.project)  # no media imported

        service.import_media(self.project, self.video_path)

        def probe_no_audio(path):
            data = fake_probe(path)
            data["audio"] = None
            return data

        no_audio = MediaService(self.settings, self.storage, self.projects,
                                _StubFfmpeg(probe_no_audio, probe_result_overrides=None))
        # Re-register source media directly with has_audio False:
        self.projects.set_source_media(self.project, {
            "path": self.video_path, "has_audio": False, "duration_s": 30.0,
        })
        with self.assertRaises(InvalidParamsError):
            no_audio.extract_audio(self.project)

    def test_extract_audio_runs_ffmpeg_and_reuses(self):
        service = self._service_with_probe()
        service.import_media(self.project, self.video_path)

        calls = []

        def fake_extract(source, out_path, sample_rate=16000):
            calls.append((source, out_path, sample_rate))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with open(out_path, "wb") as handle:
                handle.write(b"RIFF" * 8)

        with mock.patch.object(service._ffmpeg, "extract_audio_wav", side_effect=fake_extract):
            first = service.extract_audio(self.project)
            second = service.extract_audio(self.project)

        self.assertFalse(first["reused"])
        self.assertTrue(second["reused"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2], 16000)

    def test_remove_media_trashes_copy(self):
        service = self._service_with_probe()
        media = service.import_media(self.project, self.video_path)
        result = service.remove_media(self.project)
        self.assertFalse(os.path.exists(media["path"]))
        self.assertTrue(result["trash_path"])
        self.assertIsNone(self.projects.get(self.project)["source_media"])

    def test_library_lists_sources(self):
        service = self._service_with_probe()
        service.import_media(self.project, self.video_path)
        library = service.library()
        self.assertEqual(len(library["items"]), 1)
        self.assertEqual(library["items"][0]["project_id"], self.project)
        self.assertEqual(library["items"][0]["source"]["filename"].lower(), "clip.mp4")

    # ------------------------------------------------------------ thumbnails
    def test_thumbnail_writes_a_frame_inside_the_workspace(self):
        service = self._service_with_probe()
        media = service.import_media(self.project, self.video_path, copy=True)
        calls = []

        def fake_frame(source, out_path, at_s=0.0, width=540):
            calls.append((source, at_s, width))
            with open(out_path, "wb") as handle:
                handle.write(b"\xff\xd8\xff" + b"\x00" * 64)
            return {"output": out_path, "at_s": at_s, "width": width}

        with mock.patch.object(service._ffmpeg, "extract_frame", side_effect=fake_frame):
            thumb = service.thumbnail(media["path"], at_s=1.5, width=540)
            again = service.thumbnail(media["path"], at_s=1.5, width=540)

        self.assertTrue(os.path.isfile(thumb["path"]))
        self.assertEqual(
            os.path.normcase(os.path.dirname(thumb["path"])),
            os.path.normcase(os.path.realpath(
                os.path.join(self.storage.data_root, "cache", "thumbs"))),
        )
        self.assertFalse(thumb["reused"])
        self.assertTrue(again["reused"], "an identical request is reused")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], 1.5)

    def test_thumbnail_rejects_paths_outside_the_workspace(self):
        service = self._service_with_probe()
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        stranger = os.path.join(outside.name, "somebody-elses.mp4")
        with open(stranger, "wb") as handle:
            handle.write(b"\x00" * 32)
        with self.assertRaises(InvalidParamsError):
            service.thumbnail(stranger)

    def test_thumbnail_rejects_a_missing_file(self):
        service = self._service_with_probe()
        inside = os.path.join(self.storage.data_root, "output", self.project, "gone.mp4")
        with self.assertRaises(NotFoundError):
            service.thumbnail(inside)


class _StubFfmpeg:
    """Stands in for FfmpegService with a canned probe result."""

    def __init__(self, probe_fn, probe_result_overrides=None):
        self._probe_fn = probe_fn

    def probe(self, path):
        return self._probe_fn(path)

    def extract_audio_wav(self, source, out_path, sample_rate=16000):
        raise AssertionError("extract_audio_wav should be mocked in tests")

    def extract_frame(self, source, out_path, at_s=0.0, width=540):
        raise AssertionError("extract_frame should be mocked in tests")


if __name__ == "__main__":
    unittest.main()
