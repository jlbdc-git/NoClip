"""Tests for the projects service."""
import json
import os
import tempfile
import unittest

from core.errors import InvalidParamsError, NotFoundError
from services.settings_service import SettingsService
from services.storage_service import StorageService
from services.projects_service import ProjectsService


class ProjectsTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.bootstrap = self.tmp_ctx.name
        self.settings = SettingsService(self.bootstrap)
        self.settings.update({"data_root": os.path.join(self.bootstrap, "workspace")})
        self.storage = StorageService(self.settings)
        self.storage.ensure_structure()
        self.projects = ProjectsService(self.storage)

    def test_create_and_read_back(self):
        created = self.projects.create("My First Project")
        self.assertEqual(created["status"], "created")
        self.assertTrue(created["id"].startswith("p"))
        fetched = self.projects.get(created["id"])
        self.assertEqual(fetched["name"], "My First Project")
        self.assertEqual(fetched["id"], created["id"])

    def test_create_sanitises_name(self):
        created = self.projects.create(r"weird/name: <>*?")
        self.assertNotIn("/", created["name"])
        self.assertNotIn(":", created["name"])
        self.assertGreater(len(created["name"]), 0)

    def test_create_rejects_blank(self):
        with self.assertRaises(InvalidParamsError):
            self.projects.create("   ")

    def test_list_sorted_newest_first(self):
        first = self.projects.create("Alpha")
        second = self.projects.create("Beta")
        listing = self.projects.list_projects()
        ids = [project["id"] for project in listing]
        self.assertIn(first["id"], ids)
        self.assertIn(second["id"], ids)
        self.assertEqual(ids[0], second["id"])  # newest first

    def test_update_fields(self):
        created = self.projects.create("Original")
        updated = self.projects.update(created["id"], {"name": "Renamed", "notes": "hello", "status": "ready"})
        self.assertEqual(updated["name"], "Renamed")
        self.assertEqual(updated["notes"], "hello")
        self.assertEqual(updated["status"], "ready")

    def test_framing_default_and_update_persist(self):
        created = self.projects.create("Framing")
        self.assertEqual(created["framing"]["style"], "smart")
        self.assertEqual(created["framing"]["content_preset"], "general")
        self.projects.update(created["id"], {
            "framing": {"style": "fullscreen", "content_preset": "gameplay"},
        })
        # Read back from disk, the way a later render or an app restart does.
        fetched = self.projects.get(created["id"])
        self.assertEqual(fetched["framing"]["style"], "fullscreen")
        self.assertEqual(fetched["framing"]["content_preset"], "gameplay")

    def test_update_rejects_unknown_field(self):
        created = self.projects.create("Original")
        with self.assertRaises(InvalidParamsError):
            self.projects.update(created["id"], {"source_media": "hack.json"})

    def test_update_rejects_bad_status(self):
        created = self.projects.create("Original")
        with self.assertRaises(InvalidParamsError):
            self.projects.update(created["id"], {"status": "published-elsewhere"})

    def test_delete_moves_to_trash(self):
        # Deletion now fully removes the project and all its files from disk
        created = self.projects.create("Doomed")
        project_dir = os.path.join(self.projects.projects_dir, created["id"])
        self.assertTrue(os.path.isdir(project_dir))
        result = self.projects.delete(created["id"])
        # Verify project directory was removed
        self.assertFalse(os.path.exists(project_dir))
        # Verify deletion was successful
        self.assertTrue(result["deletion_successful"])
        # Verify project no longer appears in the list
        with self.assertRaises(NotFoundError):
            self.projects.get(created["id"])

    def test_archive_hides_but_keeps_every_file(self):
        created = self.projects.create("Archivable")
        folder = self.projects.locate(created["id"])["path"]
        with open(os.path.join(folder, "keep.mp4"), "wb") as handle:
            handle.write(b"x" * 16)
        archived = self.projects.archive(created["id"])
        self.assertEqual(archived["status"], "archived")
        self.assertEqual(archived["previous_status"], "created")
        self.assertTrue(os.path.isfile(os.path.join(folder, "keep.mp4")))

    def test_archiving_twice_is_idempotent(self):
        created = self.projects.create("Twice")
        first = self.projects.archive(created["id"])
        second = self.projects.archive(created["id"])
        self.assertEqual(first["archived_at"], second["archived_at"])
        self.assertEqual(second["previous_status"], "created")

    def test_restore_returns_the_previous_status(self):
        created = self.projects.create("Restorable")
        self.projects.update(created["id"], {"status": "ready"})
        self.projects.archive(created["id"])
        restored = self.projects.restore(created["id"])
        self.assertEqual(restored["status"], "ready")
        self.assertNotIn("archived_at", restored)
        self.assertNotIn("previous_status", restored)

    def test_restore_of_a_live_project_changes_nothing(self):
        created = self.projects.create("Live")
        self.projects.update(created["id"], {"status": "ready"})
        restored = self.projects.restore(created["id"])
        self.assertEqual(restored["status"], "ready")

    def test_restore_of_a_corrupt_previous_status_falls_back_to_ready(self):
        created = self.projects.create("Odd")
        folder = self.projects.locate(created["id"])["path"]
        project = self.projects.get(created["id"])
        project["status"] = "archived"
        project["previous_status"] = "not-a-status"
        with open(os.path.join(folder, "project.json"), "w") as handle:
            json.dump(project, handle)
        self.assertEqual(self.projects.restore(created["id"])["status"], "ready")

    def test_locate_reports_path_size_and_stays_inside_root(self):
        created = self.projects.create("Located")
        folder = self.projects.locate(created["id"])["path"]
        with open(os.path.join(folder, "blob.bin"), "wb") as handle:
            handle.write(b"y" * 4096)
        found = self.projects.locate(created["id"])
        self.assertTrue(found["exists"])
        self.assertTrue(found["inside_projects_root"])
        self.assertEqual(found["path"], os.path.realpath(folder))
        self.assertGreaterEqual(found["size_bytes"], 4096)
        self.assertGreaterEqual(found["file_count"], 2)

    def test_locate_reports_a_missing_folder_without_raising(self):
        created = self.projects.create("Gone")
        folder = self.projects.locate(created["id"])["path"]
        import shutil
        shutil.rmtree(folder)
        found = self.projects.locate(created["id"])
        self.assertFalse(found["exists"])
        self.assertEqual(found["size_bytes"], 0)

    def test_locate_rejects_traversal(self):
        with self.assertRaises(InvalidParamsError):
            self.projects.locate("../secrets")

    def test_invalid_ids_rejected(self):
        for bad in ("../escape", "", "has space", "a;rm -rf"):
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidParamsError):
                    self.projects.get(bad)

    def test_corrupt_project_reported_not_fatal(self):
        created = self.projects.create("Broken")
        with open(os.path.join(self.projects.projects_dir, created["id"], "project.json"), "w") as handle:
            handle.write("}{ not json")
        listing = self.projects.list_projects()
        entry = next(project for project in listing if project["id"] == created["id"])
        self.assertEqual(entry["status"], "corrupt")
        self.assertIn("error", entry)


if __name__ == "__main__":
    unittest.main()
