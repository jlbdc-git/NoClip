"""Handler-level tests: exercise the same functions the RPC loop calls."""
import os
import tempfile
import unittest

from core.errors import EngineError, InvalidParamsError, NotFoundError
from engine import (
    EngineContext,
    build_dispatcher,
    h_diag_run,
    h_media_probe,
    h_media_thumbnail,
    h_edit_apply,
    h_edit_get,
    h_edit_redo,
    h_edit_render_start,
    h_edit_undo,
    h_ping,
    h_review_decide,
    h_review_get,
    h_projects_create,
    h_projects_delete,
    h_projects_list,
    h_settings_get,
    h_settings_update,
    h_jobs_cancel,
    h_storage_ensure,
    h_storage_stats,
    h_youtube_connect_start,
    h_youtube_publish_start,
    h_youtube_status,
    h_autopost_status,
    h_autopost_configure,
    h_autopost_enroll,
    h_autopost_unenroll,
    h_autopost_run,
    h_autopost_confirm,
)


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.ctx = EngineContext(self.tmp_ctx.name)
        # Closes the queue's SQLite handle so Windows can delete the workspace.
        self.addCleanup(self.ctx.close)

    def test_ping(self):
        result = h_ping({}, self.ctx)
        self.assertTrue(result["pong"])

    def test_cancel_falls_through_to_the_queue(self):
        # The one-click pipeline is a queue job; Cancel must reach the queue.
        project = h_projects_create({"name": "Queue cancel"}, self.ctx)["project"]
        queued = self.ctx.queue.enqueue("autoproduce", project["id"],
                                        {"pipeline": {"max_clips": 1}})
        result = h_jobs_cancel({"id": queued["id"]}, self.ctx)
        self.assertEqual(result["origin"], "queue")
        self.assertEqual(result["job"]["status"], "cancelled")
        # A genuinely unknown id is still an honest NOT_FOUND.
        from core.errors import NotFoundError
        with self.assertRaises(NotFoundError):
            h_jobs_cancel({"id": "does-not-exist"}, self.ctx)

    # ---------------------------------------------------------- Phase 8 RPCs
    def test_youtube_status_reflects_honest_state(self):
        # No grant stored: status none, scope always present for the UI.
        result = h_youtube_status({}, self.ctx)
        self.assertEqual(result["status"], "none")
        self.assertIn("youtube.upload", result["scope"])

    def test_publish_start_requires_render_id(self):
        project = h_projects_create({"name": "P8 Handler"}, self.ctx)["project"]
        with self.assertRaises(InvalidParamsError):
            h_youtube_publish_start({"project_id": project["id"]}, self.ctx)

    def test_youtube_connect_start_validates_port(self):
        with self.assertRaises(InvalidParamsError):
            h_youtube_connect_start({"port": "not-a-port"}, self.ctx)

    # ------------------------------------------------------------ Phase 9 RPCs
    def test_autopost_status_ships_off(self):
        payload = h_autopost_status({}, self.ctx)["autopost"]
        self.assertIs(payload["config"]["enabled"], False)
        self.assertEqual(payload["config"]["mode"], "safe")
        self.assertEqual(payload["candidates"], [])

    def test_autopost_configure_validates_updates(self):
        with self.assertRaises(InvalidParamsError):
            h_autopost_configure({}, self.ctx)
        with self.assertRaises(InvalidParamsError):
            h_autopost_configure({"updates": {"mode": "yolo"}}, self.ctx)
        with self.assertRaises(InvalidParamsError):
            h_autopost_configure({"updates": {"mode": "full"}}, self.ctx)
        payload = h_autopost_configure(
            {"updates": {"mode": "semi", "enabled": True}}, self.ctx)["autopost"]
        self.assertEqual(payload["mode"], "semi")
        self.assertIs(payload["enabled"], True)

    def test_autopost_enroll_roundtrip(self):
        project = h_projects_create({"name": "P9 Handler"}, self.ctx)["project"]
        with self.assertRaises(InvalidParamsError):
            h_autopost_enroll({"project_id": project["id"]}, self.ctx)
        payload = h_autopost_enroll(
            {"project_id": project["id"], "render_id": "r-1",
             "metadata": {"title": "Handler title"}}, self.ctx)["autopost"]
        self.assertIn(project["id"], payload["enrollments"])
        payload = h_autopost_unenroll(
            {"project_id": project["id"]}, self.ctx)["autopost"]
        self.assertNotIn(project["id"], payload["enrollments"])

    def test_autopost_run_reports_honestly_when_disabled(self):
        project = h_projects_create({"name": "P9 Run"}, self.ctx)["project"]
        h_autopost_enroll({"project_id": project["id"], "render_id": "r-1",
                           "metadata": {"title": "T"}}, self.ctx)
        payload = h_autopost_run({}, self.ctx)["autopost"]
        self.assertEqual(payload["started"], 0)
        self.assertEqual(payload["results"][0]["action"], "evaluated_only")
        self.assertTrue(payload["results"][0]["blocked_by"])

    def test_autopost_confirm_requires_project_id(self):
        with self.assertRaises(InvalidParamsError):
            h_autopost_confirm({}, self.ctx)

    def test_dispatcher_knows_the_phase9_methods(self):
        names = build_dispatcher().method_names()
        for expected in ("autopost.status", "autopost.configure",
                         "autopost.enroll", "autopost.unenroll",
                         "autopost.run", "autopost.confirm"):
            with self.subTest(method=expected):
                self.assertIn(expected, names)

    def test_settings_roundtrip_via_handlers(self):
        h_settings_update({"updates": {"log_level": "WARNING"}}, self.ctx)
        payload = h_settings_get({}, self.ctx)
        self.assertEqual(payload["settings"]["log_level"], "WARNING")
        self.assertTrue(os.path.isfile(payload["settings_path"]))

    def test_settings_update_creates_workspace(self):
        fresh_root = os.path.join(self.tmp_ctx.name, "moved-workspace")
        h_settings_update({"updates": {"data_root": fresh_root}}, self.ctx)
        self.assertTrue(os.path.isdir(os.path.join(fresh_root, "projects")))
        self.assertEqual(self.ctx.settings.data_root, os.path.normpath(fresh_root))

    def test_project_flow_via_handlers(self):
        created = h_projects_create({"name": "Handler Flow"}, self.ctx)["project"]
        listing = h_projects_list({}, self.ctx)["projects"]
        self.assertEqual(len(listing), 1)
        deleted = h_projects_delete({"id": created["id"]}, self.ctx)
        # New delete fully removes the project; verify it's gone
        self.assertTrue(deleted["deletion_successful"])
        self.assertEqual(len(h_projects_list({}, self.ctx)["projects"]), 0)

    def test_storage_handlers(self):
        h_storage_ensure({}, self.ctx)
        stats = h_storage_stats({}, self.ctx)
        self.assertEqual(len(stats["per_dir"]), 12)

    def test_media_probe_requires_path(self):
        with self.assertRaises(InvalidParamsError):
            h_media_probe({"path": "  "}, self.ctx)

    def test_media_probe_missing_file(self):
        with self.assertRaises(EngineError):
            h_media_probe({"path": os.path.join(self.tmp_ctx.name, "nope.mp4")}, self.ctx)

    def test_diag_bad_name(self):
        with self.assertRaises(InvalidParamsError):
            h_diag_run({"names": ["does_not_exist"]}, self.ctx)

    # ------------------------------------------------------------- Phase 5 RPCs
    def test_edit_handlers_require_a_project(self):
        for handler in (h_edit_get, h_edit_apply, h_edit_undo, h_edit_redo,
                        h_review_get, h_edit_render_start):
            with self.subTest(handler=handler.__name__):
                with self.assertRaises(InvalidParamsError):
                    handler({}, self.ctx)

    def test_edit_get_on_a_real_project_is_empty(self):
        project = h_projects_create({"name": "Edit Flow"}, self.ctx)["project"]
        edl = h_edit_get({"project_id": project["id"]}, self.ctx)["edl"]
        self.assertEqual(edl["segments"], [])
        self.assertFalse(edl["can_undo"])
        self.assertEqual(edl["review"]["status"], "not_reviewed")

    def test_edit_apply_rejects_an_empty_operation_list(self):
        project = h_projects_create({"name": "Edit Ops"}, self.ctx)["project"]
        with self.assertRaises(InvalidParamsError):
            h_edit_apply({"project_id": project["id"], "operations": []}, self.ctx)

    def test_review_decide_validates_the_decision(self):
        project = h_projects_create({"name": "Review Ops"}, self.ctx)["project"]
        with self.assertRaises(InvalidParamsError):
            h_review_decide({"project_id": project["id"],
                             "decision": "shipit", "reviewer": "casey"}, self.ctx)

    def test_media_thumbnail_requires_a_path_and_a_number(self):
        with self.assertRaises(InvalidParamsError):
            h_media_thumbnail({"path": "  "}, self.ctx)
        inside = os.path.join(self.ctx.storage.data_root, "output", "p1", "x.mp4")
        with self.assertRaises(InvalidParamsError):
            h_media_thumbnail({"path": inside, "at_s": "soon"}, self.ctx)
        with self.assertRaises(InvalidParamsError):
            h_media_thumbnail({"path": inside, "width": "big"}, self.ctx)

    def test_dispatcher_knows_the_phase5_methods(self):
        names = build_dispatcher().method_names()
        for expected in ("edit.get", "edit.apply", "edit.undo", "edit.redo",
                         "edit.render.start", "review.get", "review.decide",
                         "media.thumbnail"):
            with self.subTest(method=expected):
                self.assertIn(expected, names)

    def test_dispatcher_knows_phase1_methods(self):
        dispatcher = build_dispatcher()
        names = dispatcher.method_names()
        for expected in ("ping", "engine.info", "system.info", "settings.get", "settings.update",
                         "projects.list", "projects.create", "projects.delete", "ffmpeg.check",
                         "media.probe", "diag.run", "storage.stats", "storage.open", "shutdown"):
            with self.subTest(method=expected):
                self.assertIn(expected, names)

    def test_dispatch_unknown_method_code(self):
        dispatcher = build_dispatcher()
        with self.assertRaises(EngineError) as caught:
            dispatcher.dispatch("totally.missing", {}, self.ctx)
        self.assertEqual(caught.exception.code, "METHOD_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
