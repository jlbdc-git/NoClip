"""Tests for the storage service."""
import os
import tempfile
import unittest

from core import paths
from core.errors import NotFoundError
from services.settings_service import SettingsService
from services.storage_service import StorageService


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.bootstrap = self.tmp_ctx.name
        self.workspace = os.path.join(self.bootstrap, "workspace")
        self.settings = SettingsService(self.bootstrap)
        self.settings.update({"data_root": self.workspace})
        self.storage = StorageService(self.settings)

    def test_ensure_structure_creates_spec_dirs(self):
        result = self.storage.ensure_structure()
        names = {os.path.basename(d) for d in result["dirs"]}
        self.assertEqual(len(result["dirs"]), len(paths.DATA_SUBDIRS))
        self.assertIn("models", names)
        self.assertIn("projects", names)
        self.assertIn("cache", names)
        self.assertIn("queue", names)
        self.assertIn("campaigns", names)
        # The workspace root is the project root, so the engine's own source
        # folder must never be treated as workspace storage.
        self.assertNotIn("engine", names)

    def test_stats_reports_dirs_and_disk(self):
        self.storage.ensure_structure()
        stats = self.storage.stats()
        by_name = {entry["name"]: entry for entry in stats["per_dir"]}
        self.assertEqual(set(by_name), set(paths.DATA_SUBDIRS))
        self.assertGreaterEqual(stats["total_bytes"], 0)
        self.assertIsNotNone(stats["disk"]["free_bytes"])

    def test_subdir_rejects_unknown(self):
        with self.assertRaises(NotFoundError):
            self.storage.subdir("../escape")

    def test_write_probe_roundtrip(self):
        self.storage.ensure_structure()
        cache_dir = self.storage.write_probe()
        self.assertTrue(os.path.isdir(cache_dir))
        leftovers = [f for f in os.listdir(cache_dir) if f.startswith("probe-")]
        self.assertEqual(leftovers, [])  # probe always cleans up

    def test_open_in_explorer_validates(self):
        with self.assertRaises(NotFoundError):
            self.storage.open_in_explorer("../../system32")

    def test_move_to_trash(self):
        source = os.path.join(self.workspace, "removable-dir")
        os.makedirs(source)
        with open(os.path.join(source, "keep.txt"), "w") as handle:
            handle.write("data")
        destination = self.storage.move_to_trash(source, "projects")
        self.assertFalse(os.path.exists(source))
        self.assertTrue(os.path.isdir(destination))
        self.assertTrue(os.path.isfile(os.path.join(destination, "keep.txt")))


if __name__ == "__main__":
    unittest.main()
