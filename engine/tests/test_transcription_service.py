"""Transcription service tests using a fake Whisper model (no downloads)."""
import os
import tempfile
import unittest
from unittest import mock

from core.errors import EngineError, InvalidParamsError
from services.jobs_service import JobCancelled, JobsService
from services.settings_service import SettingsService
from services.storage_service import StorageService
from services.projects_service import ProjectsService
from services.ffmpeg_service import FfmpegService
from services.media_service import MediaService
from services import transcription_service
from services.jobs_service import Job
from services.transcription_service import TranscriptionService


class FakeWord:
    def __init__(self, word, start, end, probability):
        self.word = word
        self.start = start
        self.end = end
        self.probability = probability


class FakeSegment:
    def __init__(self, start, end, text, words):
        self.start = start
        self.end = end
        self.text = text
        self.words = words


class FakeInfo:
    language = "en"
    language_probability = 0.97
    duration = 10.0


class FakeModel:
    """Yields two segments; optionally blocks for cancellation tests."""

    def __init__(self, gate=None):
        self.gate = gate
        self.transcribe_calls = []

    def transcribe(self, path, **kwargs):
        self.transcribe_calls.append(kwargs)
        if self.gate is not None:
            self.gate.wait(5)
        segments = [
            FakeSegment(0.0, 4.0, " Hello world.", [FakeWord(" Hello", 0.0, 0.5, 0.9)]),
            FakeSegment(4.0, 10.0, " Second part.", []),
        ]
        return iter(segments), FakeInfo()


def build_service(tmp):
    settings = SettingsService(tmp)
    storage = StorageService(settings)
    storage.ensure_structure()
    projects = ProjectsService(storage)
    ffmpeg = FfmpegService(settings)
    media = MediaService(settings, storage, projects, ffmpeg)
    system = mock.Mock()
    system.nvidia_vram_used_mb.return_value = 111
    service = TranscriptionService(settings, storage, projects, media, system)
    return settings, storage, projects, media, service


def prepare_project_with_source(tmp, settings, storage, projects, media, project_id):
    # real dummy media file + registered source
    video = os.path.join(tmp, "clip.mp4")
    with open(video, "wb") as handle:
        handle.write(b"\x00" * 64)
    projects.set_source_media(project_id, {
        "path": video, "has_audio": True, "duration_s": 10.0,
        "filename": "clip.mp4", "copied": False,
    })

    wav = os.path.join(tmp, "source-16k.wav")
    with open(wav, "wb") as handle:
        handle.write(b"RIFF" * 16)

    original_extract = media.extract_audio

    def fake_extract(pid, *, overwrite=False):
        return {"audio_path": wav, "size_bytes": 64, "reused": False}

    media.extract_audio = fake_extract  # type: ignore[method-assign]
    return video, wav


class DeviceSelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.settings, self.storage, self.projects, self.media, self.service = build_service(self.tmp)
        # Warm-up normally runs on the engine's main thread; in tests we inject
        # module objects and the CUDA-runtime probe result directly.
        import types

        fake_modules = (
            types.SimpleNamespace(__version__="1.2.1"),
            types.SimpleNamespace(__version__="4.8.2", get_cuda_device_count=lambda: 1),
        )
        patcher = mock.patch.object(
            transcription_service, "_STT_IMPORT_STATE",
            {"done": True, "modules": fake_modules, "error": None,
             "cuda_runtime_ok": True, "cuda_runtime_reason": "test"},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_gpu_selected_when_allowed_and_available(self):
        self.settings.update({"allow_gpu": True})
        selection = self.service._select_device()
        self.assertEqual(selection["device"], "cuda")
        self.assertEqual(selection["compute_type"], "int8_float16")

    def test_device_plan_includes_cpu_fallback_for_cuda(self):
        self.settings.update({"allow_gpu": True})
        plan = self.service._device_plan()
        self.assertEqual([p["device"] for p in plan], ["cuda", "cpu"])

    def test_cpu_when_gpu_disabled(self):
        self.settings.update({"allow_gpu": False})
        selection = self.service._select_device()
        self.assertEqual(selection["device"], "cpu")
        self.assertEqual(selection["compute_type"], "int8")

    def test_cpu_when_no_cuda(self):
        self.service._device_plan()  # prime nothing; patch count below
        with mock.patch.object(self.service, "_cuda_device_count", return_value=0):
            selection = self.service._select_device()
        self.assertEqual(selection["device"], "cpu")

    def test_cpu_when_cuda_runtime_unusable(self):
        with mock.patch.object(
            transcription_service, "_probe_cuda_runtime",
            return_value=(False, "cuBLAS missing"),
        ):
            plan = self.service._device_plan()
        self.assertEqual([p["device"] for p in plan], ["cpu"])
        self.assertIn("cuBLAS", plan[0]["reason"])

    def test_info_reports_import_state(self):
        info = self.service.info()
        self.assertIn("import_ok", info)
        self.assertIn("default_model", info)
        self.assertEqual(info["default_model"], "small")


class TranscriptionRunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.settings, self.storage, self.projects, self.media, self.service = build_service(self.tmp)
        self.project = self.projects.create("Transcribe Me")["id"]
        self.video, self.wav = prepare_project_with_source(
            self.tmp, self.settings, self.storage, self.projects, self.media, self.project
        )
        self.jobs = JobsService()

    def _run_job(self, model, options=None, patch_load=True):
        """Start the job and WAIT inside the patch context (the runner is async)."""
        def start_job():
            return self.jobs.start(
                "transcribe", self.project,
                runner=lambda job: self.service.run(
                    job, self.projects.get(self.project), options or {}),
            )

        import time

        if patch_load:
            with mock.patch.object(self.service, "_load_model", return_value=(model, {
                "name": "tiny", "device": "cpu", "compute_type": "int8",
                "load_seconds": 0.1, "vram_before_mb": None,
            })):
                started = start_job()
                return started, self._wait_terminal(started["id"])
        started = start_job()
        return started, self._wait_terminal(started["id"])

    def _wait_terminal(self, job_id, timeout=10):
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.jobs.get(job_id)
            if job["status"] in ("completed", "failed", "cancelled"):
                return job
            time.sleep(0.01)
        raise AssertionError("job did not finish in time")

    def test_successful_run_writes_transcript_and_meta(self):
        model = FakeModel()
        _started, job = self._run_job(model)

        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["result"]["segments"], 2)
        self.assertEqual(job["result"]["language"], "en")

        transcript = self.service.get_transcript(self.project)
        self.assertEqual(transcript["status"], "ready")
        self.assertEqual(len(transcript["segments"]), 2)
        self.assertEqual(transcript["segments"][0]["text"], "Hello world.")
        self.assertEqual(transcript["segments"][0]["words"][0]["word"], "Hello")
        self.assertEqual(transcript["model"]["name"], "tiny")
        self.assertEqual(transcript["model"]["device"], "cpu")
        self.assertIsNone(transcript["segments"][0]["speaker"])

        meta = self.projects.get(self.project)["transcript"]
        self.assertEqual(meta["status"], "ready")
        self.assertEqual(meta["segment_count"], 2)

        # model kwargs: language auto (None), vad on, word timestamps on
        kwargs = model.transcribe_calls[0]
        self.assertIsNone(kwargs["language"])
        self.assertTrue(kwargs["vad_filter"])
        self.assertTrue(kwargs["word_timestamps"])

    def test_language_option_passed_through(self):
        model = FakeModel()
        _started, job = self._run_job(model, options={"language": "de"})
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(model.transcribe_calls[0]["language"], "de")

    def test_invalid_language_rejected_before_model_load(self):
        model = FakeModel()
        _started, job = self._run_job(model, options={"language": "not-a-lang"})
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error_code"], "INVALID_PARAMS")
        # rejected before any model load or transcription attempt
        self.assertEqual(model.transcribe_calls, [])

    def test_cancel_mid_transcription_persists_partial(self):
        gate = __import__("threading").Event()
        model = FakeModel(gate=gate)

        import threading
        import time

        def start_and_cancel():
            with mock.patch.object(self.service, "_load_model", return_value=(model, {
                "name": "tiny", "device": "cpu", "compute_type": "int8",
            })):
                started = self.jobs.start(
                    "transcribe", self.project,
                    runner=lambda job: self.service.run(
                        job, self.projects.get(self.project), {}),
                )
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and \
                        self.jobs.get(started["id"])["status"] != "running":
                    time.sleep(0.01)
                self.jobs.cancel(started["id"])
                gate.set()
                return started, self._wait_terminal(started["id"])

        _started, job = start_and_cancel()

        self.assertEqual(job["status"], "cancelled")
        meta = self.projects.get(self.project)["transcript"]
        self.assertEqual(meta["status"], "cancelled")
        # transcript file may or may not have segments, but must exist and be valid
        transcript = self.service.get_transcript(self.project)
        self.assertEqual(transcript["status"], "cancelled")

    def test_run_requires_source(self):
        other = self.projects.create("Empty")["id"]
        dummy_job = Job("j-x", "transcribe", other)
        with self.assertRaises(InvalidParamsError):
            self.service.run(dummy_job, self.projects.get(other), {})

    # -------------------------------------------------------------- cache
    def _second_project(self, video, duration=10.0):
        project = self.projects.create("Same Source")["id"]
        self.projects.set_source_media(project, {
            "path": video, "has_audio": True, "duration_s": duration,
            "filename": os.path.basename(video), "copied": False,
        })
        return project

    def _run_for(self, project, model, options=None):
        started = self.jobs.start(
            "transcribe", project,
            runner=lambda job: self.service.run(
                job, self.projects.get(project), options or {}),
        )
        return self._wait_terminal(started["id"])

    def test_second_run_on_same_file_reuses_the_transcript(self):
        with mock.patch.object(self.service, "_load_model", return_value=(FakeModel(), {
            "name": "tiny", "device": "cpu", "compute_type": "int8",
        })):
            first = self._run_for(self.project, FakeModel())
        self.assertEqual(first["status"], "completed", first.get("error"))

        again = self._second_project(self.video)
        cached_model = FakeModel()
        with mock.patch.object(self.service, "_load_model", return_value=(cached_model, {
            "name": "tiny", "device": "cpu", "compute_type": "int8",
        })):
            second = self._run_for(again, cached_model)

        self.assertEqual(second["status"], "completed", second.get("error"))
        self.assertTrue(second["result"].get("cached"))
        self.assertEqual(cached_model.transcribe_calls, [],
                         "the cached transcript must not run the model again")
        transcript = self.service.get_transcript(again)
        self.assertEqual(transcript["project_id"], again)
        self.assertEqual(len(transcript["segments"]), 2)
        self.assertEqual(transcript["source"]["path"], self.video)
        self.assertTrue(self.projects.get(again)["transcript"]["cached"])

    def test_model_change_invalidates_the_cache(self):
        with mock.patch.object(self.service, "_load_model", return_value=(FakeModel(), {
            "name": "tiny", "device": "cpu", "compute_type": "int8",
        })):
            self.assertEqual(self._run_for(self.project, FakeModel())["status"], "completed")

        other = self._second_project(self.video)
        model = FakeModel()
        with mock.patch.object(self.service, "_load_model", return_value=(model, {
            "name": "base", "device": "cpu", "compute_type": "int8",
        })):
            job = self._run_for(other, model, options={"model": "base"})
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertFalse(job["result"].get("cached"))
        self.assertEqual(len(model.transcribe_calls), 1)

    def test_language_change_invalidates_the_cache(self):
        with mock.patch.object(self.service, "_load_model", return_value=(FakeModel(), {
            "name": "tiny", "device": "cpu", "compute_type": "int8",
        })):
            self.assertEqual(self._run_for(self.project, FakeModel())["status"], "completed")

        other = self._second_project(self.video)
        model = FakeModel()
        with mock.patch.object(self.service, "_load_model", return_value=(model, {
            "name": "tiny", "device": "cpu", "compute_type": "int8",
        })):
            job = self._run_for(other, model, options={"language": "de"})
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertFalse(job["result"].get("cached"))
        self.assertEqual(model.transcribe_calls[0]["language"], "de")


if __name__ == "__main__":
    unittest.main()
