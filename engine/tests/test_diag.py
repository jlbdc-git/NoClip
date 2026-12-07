"""Tests for the diagnostics service (uses a real context on a temp workspace)."""
import tempfile
import unittest

from core.errors import InvalidParamsError
from engine import EngineContext
from services.diagnostics_service import DiagnosticsService, CHECK_ORDER


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.ctx = EngineContext(self.tmp_ctx.name)
        # Closes the queue's SQLite handle so Windows can delete the workspace.
        self.addCleanup(self.ctx.close)
        self.diag = DiagnosticsService(self.ctx)

    def test_run_all_statuses_valid_and_counted(self):
        report = self.diag.run()
        names = [check["name"] for check in report["checks"]]
        self.assertEqual(set(names), set(CHECK_ORDER))
        summary = report["summary"]
        self.assertEqual(
            summary["pass"] + summary["warn"] + summary["fail"], len(report["checks"])
        )
        for check in report["checks"]:
            with self.subTest(check=check["name"]):
                self.assertIn(check["status"], ("pass", "warn", "fail"))
                self.assertTrue(check["detail"])

    def test_structure_and_storage_always_pass_on_clean_workspace(self):
        report = self.diag.run(["structure", "storage"])
        for check in report["checks"]:
            self.assertEqual(check["status"], "pass", check["detail"])

    def test_unknown_check_name_rejected(self):
        with self.assertRaises(InvalidParamsError):
            self.diag.run(["martian_engine"])

    def test_ffmpeg_missing_reported_fail_not_crash(self):
        class StubFfmpeg:
            def check(self):
                return {
                    "ffmpeg": {"found": False, "path": None, "version": None},
                    "ffprobe": {"found": False, "path": None, "version": None},
                }

        self.ctx.ffmpeg = StubFfmpeg()
        report = self.diag.run(["ffmpeg", "ffmpeg_functional"])
        by_name = {check["name"]: check for check in report["checks"]}
        self.assertEqual(by_name["ffmpeg"]["status"], "fail")
        self.assertIn("scoop install ffmpeg", by_name["ffmpeg"]["detail"])
        # functional check is skipped (warn), never fabricated
        self.assertEqual(by_name["ffmpeg_functional"]["status"], "warn")

    def test_gpu_missing_reported_warn(self):
        class StubSystem:
            psutil_available = False

            def gpu_probe(self):
                return {"nvidia_smi_available": False, "gpus": [], "allow_gpu_setting": True}

        self.ctx.system = StubSystem()
        report = self.diag.run(["gpu"])
        self.assertEqual(report["checks"][0]["status"], "warn")


if __name__ == "__main__":
    unittest.main()
