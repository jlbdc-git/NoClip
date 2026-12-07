"""Tests for the settings service."""
import json
import os
import tempfile
import unittest

from core.errors import SettingsError
from services.settings_service import SETTING_DEFS, SettingsService


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.bootstrap = self.tmp_ctx.name
        self.service = SettingsService(self.bootstrap)

    def test_defaults_written_on_first_load(self):
        path = os.path.join(self.bootstrap, "settings", "settings.json")
        self.assertTrue(os.path.isfile(path))
        with open(path, "r", encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual(stored["log_level"], "INFO")
        self.assertTrue(stored["allow_gpu"])
        self.assertEqual(stored["theme"], "system")

    def test_invalid_stored_values_fall_back(self):
        path = os.path.join(self.bootstrap, "settings", "settings.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"log_level": "NOISY", "allow_gpu": "yes-please", "unknown_junk": 1}, handle)
        service = SettingsService(self.bootstrap)
        self.assertEqual(service.get("log_level"), "INFO")
        self.assertIs(service.get("allow_gpu"), True)
        self.assertNotIn("unknown_junk", service.all())

    def test_update_valid_value(self):
        result = self.service.update({"log_level": "DEBUG"})
        self.assertEqual(result["log_level"], "DEBUG")
        # persisted?
        again = SettingsService(self.bootstrap)
        self.assertEqual(again.get("log_level"), "DEBUG")

    def test_framing_defaults_and_persistence(self):
        # Existing installs (no saved preference) must read Smart Auto.
        self.assertEqual(self.service.get("framing_style"), "smart")
        self.assertEqual(self.service.get("content_preset"), "general")
        self.service.update({"framing_style": "preserve",
                             "content_preset": "two_person"})
        again = SettingsService(self.bootstrap)
        self.assertEqual(again.get("framing_style"), "preserve")
        self.assertEqual(again.get("content_preset"), "two_person")
        with self.assertRaises(SettingsError):
            self.service.update({"framing_style": "magic"})
        with self.assertRaises(SettingsError):
            self.service.update({"content_preset": "nonsense"})

    def test_update_rejects_unknown_key(self):
        with self.assertRaises(SettingsError):
            self.service.update({"nope": 1})

    def test_update_rejects_wrong_type(self):
        with self.assertRaises(SettingsError):
            self.service.update({"allow_gpu": "true"})

    def test_update_rejects_bad_choice(self):
        with self.assertRaises(SettingsError):
            self.service.update({"theme": "neon"})

    def test_update_rejects_empty(self):
        with self.assertRaises(SettingsError):
            self.service.update({})

    def test_data_root_drive_rejected(self):
        with self.assertRaises(SettingsError):
            self.service.update({"data_root": "C:\\"})

    def test_data_root_expanded_and_absolute(self):
        result = self.service.update({"data_root": "~/somewhere/AI-Clips"})
        expanded = result["data_root"]
        self.assertTrue(os.path.isabs(expanded))
        self.assertIn("AI-Clips", expanded)
        self.assertEqual(self.service.data_root, expanded)

    def test_whitespace_rejected(self):
        with self.assertRaises(SettingsError):
            self.service.update({"ffmpeg_path": " C:\\ffmpeg\\bin "})

    def test_every_def_has_type_and_default(self):
        for key, definition in SETTING_DEFS.items():
            with self.subTest(key=key):
                self.assertIn(definition["type"], (str, bool))
                self.assertIn("default", definition)

    def test_corrupt_file_uses_defaults(self):
        path = os.path.join(self.bootstrap, "settings", "settings.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{ broken json")
        service = SettingsService(self.bootstrap)
        self.assertEqual(service.get("log_level"), "INFO")
        # and it rewrote a valid file
        with open(path, "r", encoding="utf-8") as handle:
            json.load(handle)


if __name__ == "__main__":
    unittest.main()
