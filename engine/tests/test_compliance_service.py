"""Phase 7 compliance engine tests.

Every verdict here is driven by a REAL rendered file (produced with the
project's actual FFmpeg) or by a fact planted on disk - no mocked probe
results. What is deliberately *not* exercised with real pixels: the caption
and branding checks read the render plan (the same evidence the QC pass
uses); a unit test proving FFmpeg burned text into frames belongs to the
Phase 4/5 E2Es that already measure pixels.
"""
import os
import subprocess
import tempfile
import unittest

from core.errors import EngineError, InvalidParamsError
from services.campaign_service import CampaignService
from services.compliance_service import ComplianceService
from services.editor_service import EditorService
from services.media_service import MediaService
from services.projects_service import ProjectsService
from services.render_service import RenderService
from services.settings_service import SettingsService
from services.storage_service import StorageService
from services.system_info import SystemInfoService
from services.ffmpeg_service import FfmpegService


def _ffmpeg_available() -> bool:
    try:
        subprocess.run(["ffmpeg", "-version"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=15, check=True)
        return True
    except Exception:
        return False


class ComplianceServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg_ok = _ffmpeg_available()

    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.workspace = os.path.join(self.tmp_ctx.name, "workspace")
        self.settings = SettingsService(self.tmp_ctx.name)
        self.settings.update({"data_root": self.workspace})
        self.storage = StorageService(self.settings)
        self.storage.ensure_structure()
        self.projects = ProjectsService(self.storage)
        self.campaigns = CampaignService(self.storage, self.projects)
        self.ffmpeg = FfmpegService(self.settings)
        self.system = SystemInfoService(self.settings)
        self.media = MediaService(self.settings, self.storage, self.projects,
                                  self.ffmpeg)
        self.render = RenderService(self.settings, self.storage, self.projects,
                                    self.ffmpeg, None, None)
        self.editor = EditorService(self.settings, self.storage, self.projects,
                                    None, self.render, self.ffmpeg)
        self.compliance = ComplianceService(
            self.settings, self.projects, self.campaigns,
            self.render, self.ffmpeg, self.editor)

    # ------------------------------------------------------------------ tools
    def _encode_real_render(self, project_id: str, *, size="1080x1920",
                            duration=5.0, overlays=None, captions=False,
                            preset="clean"):
        """Encode a real H.264 file and register it through the render
        pipeline's own metadata path, so the compliance engine reads what a
        genuine render would have written."""
        out_dir = os.path.join(self.workspace, "output", project_id)
        os.makedirs(out_dir, exist_ok=True)
        render_id = f"r-test-{len(os.listdir(out_dir)) + 1}"
        path = os.path.join(out_dir, f"{render_id}.mp4")
        width, height = (int(x) for x in size.split("x"))
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i",
            f"testsrc=duration={duration}:size={width}x{height}:rate=15",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k", "-y", path,
        ]
        subprocess.run(cmd, check=True, timeout=120,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        plan = {
            "reframe_mode": "center",
            "captions": {"enabled": captions, "preset": preset, "events": 4},
            "overlays": overlays or [],
        }
        meta = {
            "schema_version": 1, "id": render_id, "project_id": project_id,
            "clip_id": "c1",
            "clip": {"start": 0.0, "end": duration, "duration_s": duration,
                     "score": 90.0, "text_preview": "test clip"},
            "output": {"path": path, "size_bytes": os.path.getsize(path)},
            "plan": plan,
            "qc": {"passed": True,
                   "summary": f"{width}x{height}, {duration:.1f}s",
                   "issues": []},
            "status": "completed", "elapsed_s": 1.0,
            "created_at": "2026-10-06T00:00:00.000001Z",
        }
        meta_path = os.path.join(out_dir, f"{render_id}.json")
        with open(meta_path, "w", encoding="utf-8") as handle:
            import json
            json.dump(meta, handle)
        return meta

    def _project(self, *, with_render=False, approved=False, campaign_id=None,
                 name="Compliance Test"):
        project = self.projects.create(name)
        if with_render:
            # Captions on by default: the 'healthy render' baseline. Tests
            # that exercise the no-captions path opt out explicitly.
            self._encode_real_render(project["id"], captions=True)
        if approved:
            self._approve(project["id"])
        if campaign_id:
            self.campaigns.attach(campaign_id, project["id"])
        return project

    def _approve(self, project_id: str) -> None:
        """Approve through the editor's own API (it enforces a non-empty EDL
        and a real source duration, exactly as production does)."""
        if not any(p["id"] == project_id for p in self.projects.list_projects()
                   if (self.projects.get(project_id).get("source_media"))):
            self.projects.set_source_media(project_id, {
                "path": "\\\\fake\\source.mp4", "duration_s": 60.0,
            })
        self.editor.apply(project_id, [{
            "op": "add",
            "args": {"clip_id": "c1", "start": 0.0, "end": 3.0},
        }])
        self.editor.decide(project_id, "approved", "casey", "ok")

    # ------------------------------------------------------------ not evaluated
    def test_get_before_any_evaluation_is_honestly_not_evaluated(self):
        project = self.projects.create("Fresh")
        doc = self.compliance.get(project["id"])
        self.assertEqual(doc["verdict"], "not_evaluated")
        self.assertFalse(doc["publish_ready"])
        self.assertIn("No compliance evaluation", doc["detail"])

    # ------------------------------------------------------------- PASSED path
    def test_own_content_with_render_and_approval_passes(self):
        self.assertLessEqual(0, 0)  # guard: run order sanity
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self._project(with_render=True, approved=True, name="PassPath")
        # 'Own' footage rights: without a recorded authorization the
        # engine (correctly) demands human review instead of passing.
        campaign = self.campaigns.create("OwnPass", authorization="own")
        self.campaigns.attach(campaign["id"], project["id"])
        doc = self.compliance.evaluate(project["id"])
        self.assertEqual(doc["verdict"], "passed")
        self.assertTrue(doc["publish_ready"])
        names = [c["name"] for c in doc["checks"]]
        for expected in ("render_present", "render_qc", "resolution",
                         "duration", "captions", "authorization", "human_review"):
            self.assertIn(expected, names)

    # ------------------------------------------------------------ FAILED paths
    def test_no_render_fails_with_honest_detail(self):
        project = self.projects.create("NoRender")
        doc = self.compliance.evaluate(project["id"])
        self.assertEqual(doc["verdict"], "failed")
        self.assertFalse(doc["publish_ready"])
        render_check = next(c for c in doc["checks"] if c["name"] == "render_present")
        self.assertEqual(render_check["status"], "fail")
        self.assertIn("No completed render", render_check["detail"])

    def test_wrong_resolution_fails_against_a_real_probe(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("WrongSize")
        self._encode_real_render(project["id"], size="640x480")
        doc = self.compliance.evaluate(project["id"])
        self.assertEqual(doc["verdict"], "failed")
        res = next(c for c in doc["checks"] if c["name"] == "resolution")
        self.assertEqual(res["status"], "fail")
        self.assertIn("640x480", res["detail"])

    def test_required_captions_missing_fails(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("CapReq")
        self._encode_real_render(project["id"], captions=False)
        self._approve(project["id"])
        campaign = self.campaigns.create("CapCamp", captions_required=True,
                                         authorization="own")
        self.campaigns.attach(campaign["id"], project["id"])
        doc = self.compliance.evaluate(project["id"])
        cap = next(c for c in doc["checks"] if c["name"] == "captions")
        self.assertEqual(cap["status"], "fail")
        self.assertEqual(doc["verdict"], "failed")

    def test_qc_failed_render_fails_compliance(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("BadQC")
        meta = self._encode_real_render(project["id"])
        meta["qc"]["passed"] = False
        meta["qc"]["summary"] = "black frames"
        meta_path = meta["output"]["path"].replace(".mp4", ".json")
        import json
        with open(meta_path, "w", encoding="utf-8") as handle:
            json.dump(meta, handle)
        doc = self.compliance.evaluate(project["id"])
        qc = next(c for c in doc["checks"] if c["name"] == "render_qc")
        self.assertEqual(qc["status"], "fail")

    # --------------------------------------------------- HUMAN_REVIEW_REQUIRED
    def test_unapproved_review_requires_a_human(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self._project(with_render=True, approved=False)
        doc = self.compliance.evaluate(project["id"])
        self.assertEqual(doc["verdict"], "human_review_required")
        self.assertFalse(doc["publish_ready"])
        review = next(c for c in doc["checks"] if c["name"] == "human_review")
        self.assertEqual(review["status"], "human_review")

    def test_unknown_authorization_requires_a_human(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self._project(with_render=True, approved=True)
        doc = self.compliance.evaluate(project["id"])
        auth = next(c for c in doc["checks"] if c["name"] == "authorization")
        self.assertEqual(auth["status"], "human_review")
        self.assertEqual(doc["verdict"], "human_review_required")
        self.assertIn("UNKNOWN", auth["detail"])

    # --------------------------------------------------------------- WARNING
    def test_missing_captions_without_requirement_warns(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("NoCap")
        self._encode_real_render(project["id"], captions=False)
        self._approve(project["id"])
        self.campaigns.attach(
            self.campaigns.create("Auth", authorization="own")["id"],
            project["id"])
        doc = self.compliance.evaluate(project["id"])
        cap = next(c for c in doc["checks"] if c["name"] == "captions")
        self.assertEqual(cap["status"], "warning")
        self.assertEqual(doc["verdict"], "warning")
        self.assertTrue(doc["publish_ready"])

    def test_branding_handle_missing_warns(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("Brandless")
        self._encode_real_render(project["id"], captions=True)
        self._approve(project["id"])
        self.campaigns.attach(
            self.campaigns.create("Brand", authorization="own",
                                  branding={"handle": "@acme"})["id"],
            project["id"])
        doc = self.compliance.evaluate(project["id"])
        brand = next(c for c in doc["checks"] if c["name"] == "branding")
        self.assertEqual(brand["status"], "warning")

    def test_branding_handle_present_passes(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("Branded")
        self._encode_real_render(
            project["id"], captions=True,
            overlays=[{"text": "follow @acme", "x": 60, "y": 120}])
        self._approve(project["id"])
        self.campaigns.attach(
            self.campaigns.create("Brand2", authorization="own",
                                  branding={"handle": "@acme"})["id"],
            project["id"])
        doc = self.compliance.evaluate(project["id"])
        brand = next(c for c in doc["checks"] if c["name"] == "branding")
        self.assertEqual(brand["status"], "pass")

    def test_disclosure_is_a_standing_warning(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("Disclose")
        self._encode_real_render(project["id"], captions=True)
        self._approve(project["id"])
        self.campaigns.attach(
            self.campaigns.create("Disc", authorization="own",
                                  disclosure="Paid partnership with ACME")["id"],
            project["id"])
        doc = self.compliance.evaluate(project["id"])
        disc = next(c for c in doc["checks"] if c["name"] == "disclosure")
        self.assertEqual(disc["status"], "warning")
        self.assertIn("Paid partnership", disc["detail"])

    def test_duration_outside_campaign_targets_warns_or_fails(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        campaign = self.campaigns.create("Targets", durations=[30.0],
                                         authorization="own")
        project = self.projects.create("LongClip")
        self._encode_real_render(project["id"], duration=5.0, captions=True)
        self._approve(project["id"])
        self.campaigns.attach(campaign["id"], project["id"])
        doc = self.compliance.evaluate(project["id"])
        dur = next(c for c in doc["checks"] if c["name"] == "duration")
        self.assertEqual(dur["status"], "fail")  # 5s vs 30s target is far off

    def test_duration_within_platform_limit_passes(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("ShortOk")
        self._encode_real_render(project["id"], duration=5.0, captions=True)
        self._approve(project["id"])
        self.campaigns.attach(
            self.campaigns.create("Plat", authorization="own",
                                  platform="tiktok")["id"],
            project["id"])
        doc = self.compliance.evaluate(project["id"])
        dur = next(c for c in doc["checks"] if c["name"] == "duration")
        self.assertEqual(dur["status"], "pass")

    # ------------------------------------------------------------- overrides
    def test_override_requires_evaluation_author_and_reason(self):
        project = self.projects.create("OverEarly")
        with self.assertRaises(EngineError):
            self.compliance.override(project["id"], "allow_publish", "me", "why")
        self.compliance.evaluate(project["id"])  # verdict: failed (no render)
        with self.assertRaises(InvalidParamsError):
            self.compliance.override(project["id"], "allow_publish", "", "why")
        with self.assertRaises(InvalidParamsError):
            self.compliance.override(project["id"], "allow_publish", "me", "")
        with self.assertRaises(InvalidParamsError):
            self.compliance.override(project["id"], "wing_it", "me", "why")

    def test_allow_override_publishes_a_failed_verdict(self):
        project = self.projects.create("OverAllow")
        doc = self.compliance.evaluate(project["id"])
        self.assertEqual(doc["verdict"], "failed")
        overridden = self.compliance.override(
            project["id"], "allow_publish", "casey",
            "B-roll render pending; the source is my own footage")
        self.assertTrue(overridden["publish_ready"])
        self.assertEqual(overridden["override"]["author"], "casey")
        self.assertEqual(overridden["override"]["machine_verdict"], "failed")
        self.assertTrue(overridden["override"]["at"])

    def test_block_override_blocks_a_passed_verdict(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self._project(with_render=True, approved=True, name="BlockOver")
        campaign = self.campaigns.create("Own2", authorization="own")
        self.campaigns.attach(campaign["id"], project["id"])
        doc = self.compliance.evaluate(project["id"])
        self.assertEqual(doc["verdict"], "passed")
        blocked = self.compliance.override(
            project["id"], "block_publish", "dana", "second thoughts")
        self.assertFalse(blocked["publish_ready"])

    def test_override_persists_and_accumulates_history(self):
        project = self.projects.create("OverHist")
        self.compliance.evaluate(project["id"])
        self.compliance.override(project["id"], "allow_publish", "a", "one")
        self.compliance.override(project["id"], "block_publish", "b", "two")
        doc = self.compliance.get(project["id"])
        self.assertEqual(doc["override"]["decision"], "block_publish")
        self.assertEqual(len(doc["override_history"]), 2)
        # survives a fresh service instance (file on disk)
        fresh = ComplianceService(self.settings, self.projects, self.campaigns,
                                  self.render, self.ffmpeg, self.editor)
        self.assertEqual(fresh.get(project["id"])["override"]["author"], "b")

    def test_reevaluation_keeps_an_active_override(self):
        project = self.projects.create("OverKeep")
        self.compliance.evaluate(project["id"])
        self.compliance.override(project["id"], "allow_publish", "a", "one")
        again = self.compliance.evaluate(project["id"])
        self.assertEqual(again["override"]["decision"], "allow_publish")

    # ------------------------------------------------------------ verdict math
    def test_failed_outranks_human_review(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        # No render (fail) + no approval (human review) + unknown auth (review)
        project = self.projects.create("Ranking")
        doc = self.compliance.evaluate(project["id"])
        self.assertEqual(doc["verdict"], "failed")

    def test_get_returns_the_stored_verdict_after_evaluation(self):
        project = self.projects.create("Stored")
        doc = self.compliance.evaluate(project["id"])
        fetched = self.compliance.get(project["id"])
        self.assertEqual(fetched["verdict"], doc["verdict"])
        self.assertEqual(fetched["evaluated_at"], doc["evaluated_at"])
        self.assertTrue(os.path.isfile(
            os.path.join(self.projects.projects_dir, project["id"],
                         "compliance.json")))

    def test_missing_render_file_is_not_a_pass(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self.projects.create("Ghost")
        meta = self._encode_real_render(project["id"])
        os.unlink(meta["output"]["path"])  # the file vanishes
        doc = self.compliance.evaluate(project["id"])
        self.assertEqual(doc["verdict"], "failed")
        render_check = next(c for c in doc["checks"] if c["name"] == "render_present")
        self.assertEqual(render_check["status"], "fail")

    def test_missing_campaign_degrades_to_defaults(self):
        if not self.ffmpeg_ok:
            self.skipTest("ffmpeg not available")
        project = self._project(with_render=True, approved=True)
        # Point the project at a campaign that no longer exists.
        self.projects.set_campaign_meta(project["id"], "c-gone")
        doc = self.compliance.evaluate(project["id"])
        self.assertIsNone(doc["campaign_id"])
        auth = next(c for c in doc["checks"] if c["name"] == "authorization")
        self.assertEqual(auth["status"], "human_review")  # honest default


if __name__ == "__main__":
    unittest.main()
