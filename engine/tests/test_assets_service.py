"""Milestone A2: project asset registry.

The registry is exercised against real files in a real workspace: registration,
idempotent reconciliation, missing-file detection, duplicate safety, ownership
and deletion. A fake render service supplies render metadata without FFmpeg.
"""
import json
import os
import tempfile
import unittest

from core.errors import EngineError, InvalidParamsError, NotFoundError
from services.assets_service import AssetsService
from services.projects_service import ProjectsService
from services.settings_service import SettingsService
from services.storage_service import StorageService


class FakeRenders:
    def __init__(self):
        self.by_project = {}

    def list_renders(self, project_id):
        return list(self.by_project.get(project_id, []))


class AssetRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.settings = SettingsService(self.root)
        self.settings.update({"data_root": os.path.join(self.root, "workspace")})
        self.storage = StorageService(self.settings)
        self.storage.ensure_structure()
        self.projects = ProjectsService(self.storage)
        self.renders = FakeRenders()
        self.assets = AssetsService(self.storage, self.projects, self.renders)
        self.project = self.projects.create("Asset target")
        self.pid = self.project["id"]
        self.source = os.path.join(self.storage.data_root, "sources", self.pid,
                                   "source.mp4")
        os.makedirs(os.path.dirname(self.source), exist_ok=True)
        with open(self.source, "wb") as handle:
            handle.write(b"\x00" * 128)
        self.projects.set_source_media(self.pid, {
            "path": self.source, "filename": "my_video.mp4",
            "duration_s": 30.0, "copied": True})

    def _asset(self, listing, asset_type):
        return next(a for a in listing["assets"] if a["type"] == asset_type)

    # ------------------------------------------------------------ registration
    def test_reconcile_registers_the_real_files(self):
        result = self.assets.reconcile(self.pid)
        self.assertGreaterEqual(result["assets"], 1)
        listing = self.assets.list(self.pid)
        source = self._asset(listing, "imported_media")
        self.assertEqual(source["project_id"], self.pid)
        self.assertEqual(source["original_filename"], "my_video.mp4")
        self.assertEqual(source["status"], "ready")
        self.assertGreater(source["size_bytes"], 0)
        self.assertEqual(source["origin"], "import")
        self.assertTrue(source["id"].startswith("a-"))

    def test_reconcile_is_idempotent(self):
        self.assets.reconcile(self.pid)
        first = self.assets.list(self.pid)["assets"]
        self.assets.reconcile(self.pid)
        second = self.assets.list(self.pid)["assets"]
        self.assertEqual([a["id"] for a in first], [a["id"] for a in second])
        registry = os.path.join(self.storage.data_root, "projects", self.pid,
                                "assets.json")
        with open(registry, "r", encoding="utf-8") as handle:
            document = json.load(handle)
        self.assertEqual(len(document["assets"]), len(first))

    def test_render_outputs_are_registered_and_related_to_the_source(self):
        output = os.path.join(self.storage.data_root, "output", self.pid,
                              "clip.mp4")
        os.makedirs(os.path.dirname(output), exist_ok=True)
        with open(output, "wb") as handle:
            handle.write(b"\x00" * 64)
        self.renders.by_project[self.pid] = [{
            "id": "r-1", "origin": "clip", "status": "completed",
            "clip_id": "c1", "output": {"path": output}}]
        self.assets.reconcile(self.pid)
        listing = self.assets.list(self.pid)
        render = self._asset(listing, "render_output")
        source = self._asset(listing, "imported_media")
        self.assertEqual(render["related_to"], source["id"])
        self.assertEqual(render["metadata"]["render_id"], "r-1")

    def test_the_same_file_is_never_registered_twice(self):
        first = self.assets.register(self.pid, self.source, "imported_media")
        # A different spelling of the same path resolves to the same record.
        aliased = os.path.join(os.path.dirname(self.source), ".",
                               os.path.basename(self.source))
        second = self.assets.register(self.pid, aliased, "original_video")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.assets.list(self.pid)["assets"]), 1)

    def test_two_projects_never_share_assets(self):
        other = self.projects.create("Other")
        other_dir = os.path.join(self.storage.data_root, "sources", other["id"])
        os.makedirs(other_dir, exist_ok=True)
        with open(os.path.join(other_dir, "other.mp4"), "wb") as handle:
            handle.write(b"\x00" * 10)
        self.assets.reconcile(self.pid)
        listing = self.assets.list(other["id"])
        self.assertEqual(listing["assets"], [])

    def test_registering_a_foreign_path_is_refused(self):
        foreign = os.path.join(self.storage.data_root, "sources", "p-other", "x.mp4")
        with self.assertRaises(EngineError) as caught:
            self.assets.register(self.pid, foreign, "image")
        self.assertEqual(caught.exception.code, "ASSET_OUTSIDE_PROJECT")

    def test_unknown_type_is_refused(self):
        with self.assertRaises(InvalidParamsError):
            self.assets.register(self.pid, self.source, "screenshot")

    # ------------------------------------------------------------------ files
    def test_missing_file_is_reported_not_dropped(self):
        self.assets.reconcile(self.pid)
        asset = self._asset(self.assets.list(self.pid), "imported_media")
        os.unlink(self.source)
        listing = self.assets.list(self.pid)
        missing = self._asset(listing, "imported_media")
        self.assertEqual(missing["status"], "missing")
        self.assertEqual(missing["size_bytes"], 0)
        self.assertEqual(listing["missing"], 1)
        # Restoring the file repairs the same record rather than adding one.
        with open(self.source, "wb") as handle:
            handle.write(b"\x00" * 128)
        repaired = self._asset(self.assets.list(self.pid), "imported_media")
        self.assertEqual(repaired["status"], "ready")
        self.assertEqual(repaired["id"], asset["id"])

    def test_asset_survives_a_new_service_instance(self):
        self.assets.reconcile(self.pid)
        again = AssetsService(self.storage, self.projects, self.renders)
        listing = again.list(self.pid)
        self.assertEqual(len(listing["assets"]), 1)

    def test_delete_removes_the_file_and_the_record(self):
        self.assets.reconcile(self.pid)
        asset = self._asset(self.assets.list(self.pid), "imported_media")
        result = self.assets.delete(self.pid, asset["id"])
        self.assertTrue(result["deleted"])
        self.assertFalse(os.path.isfile(self.source))
        self.assertEqual(self.assets.list(self.pid)["assets"], [])

    def test_registry_files_cannot_be_deleted(self):
        project_json = os.path.join(self.storage.data_root, "projects", self.pid,
                                    "project.json")
        asset = self.assets.register(self.pid, project_json, "supporting_file")
        with self.assertRaises(EngineError) as caught:
            self.assets.delete(self.pid, asset["id"])
        self.assertEqual(caught.exception.code, "ASSET_PROTECTED")
        self.assertTrue(os.path.isfile(project_json))

    def test_prune_missing_is_explicit(self):
        self.assets.reconcile(self.pid)
        os.unlink(self.source)
        self.assets.list(self.pid)  # marks it missing, keeps it
        self.assertEqual(len(self.assets.list(self.pid)["assets"]), 1)
        result = self.assets.prune_missing(self.pid)
        self.assertEqual(result["removed"], 1)
        self.assertEqual(self.assets.list(self.pid)["assets"], [])

    def test_unknown_asset_lookup(self):
        with self.assertRaises(NotFoundError):
            self.assets.get(self.pid, "a-doesnotexist")

    # ------------------------------------------------------------- migration
    def test_migration_registers_existing_projects(self):
        self.assets.reconcile(self.pid)
        report = self.assets.migrate_all()
        self.assertGreaterEqual(report["projects"], 1)
        self.assertGreaterEqual(report["assets"], 1)
        # Repeated migration adds no duplicates.
        again = self.assets.migrate_all()
        self.assertEqual(len(self.assets.list(self.pid)["assets"]), 1)
        self.assertGreaterEqual(again["projects"], 1)


if __name__ == "__main__":
    unittest.main()
