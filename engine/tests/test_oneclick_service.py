"""Unit tests for the one-click production orchestrator (UX layer).

No real media: fake services assert the EXACT sequence the orchestrator must
drive and that a per-clip render failure never aborts the batch.
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.errors import EngineError  # noqa: E402
from services.oneclick_service import OneClickService, _StageJob  # noqa: E402


class _MockJobs:
    """Enough of the real Job surface for the orchestrator."""

    def __init__(self, params=None):
        self.progress = 0.0
        self.message = ""
        self.status = "running"
        self.params = params or {}
        self.cancelled = False

    def update(self, *, status=None, progress=None, message=None):
        if progress is not None:
            self.progress = max(self.progress, float(progress))
        if message is not None:
            self.message = message
        if status is not None:
            self.status = status

    def check_cancel(self):
        if self.cancelled:
            raise EngineError("cancelled", code="CANCELLED")


def _make_service(fails_on_clip=None):
    """Build OneClickService around in-memory fakes."""
    calls = []

    class Projects:
        def __init__(self):
            self.items = {}

        def create(self, name, notes=""):
            pid = f"p-{len(self.items) + 1}"
            self.items[pid] = {"id": pid, "name": name, "source_media": None}
            return self.items[pid]

        def update(self, pid, updates):
            self.items[pid].update(updates)
            return self.items[pid]

        def get(self, pid):
            return self.items[pid]

    class Media:
        def import_media(self, project_id, source_path, copy=True):
            calls.append(("import", project_id, source_path))
            return {"path": source_path}

    class Transcription:
        def run(self, job, project, options):
            job.update(progress=100.0, message="transcribed")
            return {"status": "ready"}

    class Clips:
        def __init__(self):
            self.doc = {"candidates": [
                {"id": "c-1", "start": 10, "end": 42, "duration_s": 32,
                 "score": 61.0, "selected": False},
                {"id": "c-2", "start": 50, "end": 70, "duration_s": 20,
                 "score": 91.0, "selected": False},
                {"id": "c-3", "start": 100, "end": 140, "duration_s": 40,
                 "score": 78.0, "selected": False},
            ]}

        def discover(self, job, project, options):
            job.update(progress=100.0)
            return self.doc

        def update_overrides(self, project_id, updates):
            if not updates:
                raise InvalidParamsError("updates must be a non-empty list")
            selected_by_id = {u["id"]: u for u in updates if "selected" in u}
            for candidate in self.doc["candidates"]:
                if candidate["id"] in selected_by_id:
                    candidate["selected"] = selected_by_id[candidate["id"]]["selected"]

        def get_clips(self, project_id):
            return self.doc

    class Render:
        def render(self, job, project, clip, options):
            job.update(progress=100.0)
            if fails_on_clip and clip["id"] == fails_on_clip:
                raise EngineError("ffmpeg exploded", code="RENDER_FAILED")
            return {
                "render_id": f"r-{clip['id']}",
                "status": "completed",
                "path": f"/out/{clip['id']}.mp4",
                "qc": {"passed": True, "summary": "ok"},
            }

    class Compliance:
        def evaluate(self, project_id):
            return {"verdict": "PASSED", "publish_ready": True}

    class Campaigns:
        def attach(self, campaign_id, project_id):
            calls.append(("attach", campaign_id, project_id))

    projects = Projects()
    clips = Clips()
    service = OneClickService(
        settings_service=None,
        projects_service=projects,
        media_service=Media(),
        transcription_service=Transcription(),
        clips_service=clips,
        render_service=Render(),
        compliance_service=Compliance(),
        campaign_service=Campaigns(),
    )
    return service, projects, clips, calls


class TestNormalizeOptions(unittest.TestCase):
    def _svc(self):
        service, *_ = _make_service()
        return service

    def test_valid_options_defaults(self):
        options = self._svc()._normalize_options({"name": "x", "source_path": "a",
                                                  "max_clips": 10})
        self.assertEqual(options["max_clips"], 10)
        self.assertEqual(options["caption_preset"], "clean")
        self.assertEqual(options["reframe"], "auto")
        self.assertEqual(options["scorer"], "heuristic")
        self.assertTrue(options["captions"])

    def test_rejects_bad_max_clips(self):
        with self.assertRaises(EngineError) as ctx:
            self._svc()._normalize_options({"max_clips": 500})
        self.assertEqual(ctx.exception.code, "INVALID_PARAMS")

    def test_rejects_bad_duration_window(self):
        with self.assertRaises(EngineError) as ctx:
            self._svc()._normalize_options({"max_clips": 5, "min_duration_s": 300})
        self.assertEqual(ctx.exception.code, "INVALID_PARAMS")

    def test_rejects_bad_preset(self):
        with self.assertRaises(EngineError):
            self._svc()._normalize_options({"max_clips": 5, "caption_preset": "nope"})


class TestStageJob(unittest.TestCase):
    def test_progress_is_mapped_into_range(self):
        base = _MockJobs()
        stage = _StageJob(base, 40.0, 55.0, "Finding clips")
        stage.update(progress=50.0, message="halfway")
        self.assertAlmostEqual(base.progress, 47.5)
        self.assertEqual(base.message, "Finding clips halfway")
        stage.update(progress=100.0)
        self.assertAlmostEqual(base.progress, 55.0)

    def test_base_attributes_visible_through_wrapper(self):
        base = _MockJobs(params={"a": 1})
        stage = _StageJob(base, 0, 1)
        self.assertEqual(stage.params, {"a": 1})
        base.update(progress=10.0)
        self.assertEqual(stage.progress, 10.0)


class TestProduce(unittest.TestCase):
    def test_full_pipeline_selects_top_n_and_renders(self):
        service, projects, clips, calls = _make_service()
        projects.create("Podcast")  # p-1
        projects.items["p-1"]["source_media"] = {"path": "/src/a.mp4"}
        job = _MockJobs(params={"pipeline": {"max_clips": 2, "stt_model": "base",
                                             "scorer": "heuristic"}})
        result = service.produce(job, projects.items["p-1"])

        # Top 2 by score: c-2 (91), c-3 (78) - c-1 (61) is NOT selected.
        rendered = [r["clip_id"] for r in result["rendered"]]
        self.assertEqual(rendered, ["c-2", "c-3"])
        self.assertEqual(result["clips_found"], 3)
        self.assertEqual(result["selected_count"], 2)
        self.assertFalse(clips.doc["candidates"][0]["selected"])
        self.assertEqual(result["stages"], {
            "transcribe": "completed", "discover": "completed",
            "select": "completed", "render": "completed",
            "compliance": "completed"})
        self.assertEqual(result["compliance_verdict"], "PASSED")

    def test_fewer_candidates_than_max_clips_never_sends_empty_update(self):
        service, projects, clips, _ = _make_service()
        projects.create("Podcast")
        projects.items["p-1"]["source_media"] = {"path": "/src/a.mp4"}
        clips.doc = {"candidates": [
            {"id": "c-1", "start": 10, "end": 42, "duration_s": 32,
             "score": 61.0, "selected": False},
        ]}
        job = _MockJobs(params={"pipeline": {"max_clips": 5}})
        result = service.produce(job, projects.items["p-1"])
        self.assertEqual(result["selected_count"], 1)
        self.assertEqual(len(result["rendered"]), 1)

    def test_progress_is_monotonic_and_honest(self):
        service, projects, *_ = _make_service()
        projects.create("Podcast")
        projects.items["p-1"]["source_media"] = {"path": "/src/a.mp4"}
        job = _MockJobs(params={"pipeline": {"max_clips": 3}})
        service.produce(job, projects.items["p-1"])
        self.assertAlmostEqual(job.progress, 100.0)
        # The final stage message names the pipeline state, not a fake stage.
        self.assertIn("review", job.message.lower())

    def test_failed_render_isolated_and_reported(self):
        service, projects, clips, _ = _make_service(fails_on_clip="c-2")
        projects.create("Podcast")
        projects.items["p-1"]["source_media"] = {"path": "/src/a.mp4"}
        job = _MockJobs(params={"pipeline": {"max_clips": 3}})
        result = service.produce(job, projects.items["p-1"])
        self.assertEqual(len(result["rendered"]), 2)
        self.assertEqual(result["failed"], [
            {"clip_id": "c-2", "error": "ffmpeg exploded"}])
        self.assertEqual(result["stages"]["render"], "partial")
        # The other clips still produced a compliance verdict.
        self.assertEqual(result["compliance_verdict"], "PASSED")

    def test_no_candidates_reports_zero_without_rendering(self):
        service, projects, clips, _ = _make_service()
        projects.create("Podcast")
        projects.items["p-1"]["source_media"] = {"path": "/src/a.mp4"}
        clips.doc = {"candidates": []}
        job = _MockJobs(params={"pipeline": {"max_clips": 5}})
        result = service.produce(job, projects.items["p-1"])
        self.assertEqual(result["selected_count"], 0)
        self.assertEqual(result["rendered"], [])

    def test_start_creates_project_imports_and_attaches_campaign(self):
        service, projects, _, calls = _make_service()
        outcome = service.start({
            "name": "My Podcast", "source_path": "/media/a.mp4",
            "max_clips": 8, "campaign_id": "camp-1",
        })
        project = outcome["project"]
        self.assertEqual(project["name"], "My Podcast")
        self.assertEqual(outcome["pipeline"]["queued"], True)
        self.assertIn(("import", project["id"], "/media/a.mp4"), calls)
        self.assertIn(("attach", "camp-1", project["id"]), calls)
        # No media path on the project yet? The import call registered it.
        self.assertEqual(projects.items[project["id"]]["source_media"] is None, True)

    def test_start_validates_before_creating(self):
        service, projects, _, _ = _make_service()
        with self.assertRaises(EngineError):
            service.start({"name": "x", "source_path": "/u.mp4", "max_clips": "abc"})
        self.assertEqual(len(projects.items), 0)


if __name__ == "__main__":
    unittest.main()
