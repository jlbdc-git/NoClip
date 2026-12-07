"""Tests for core.path helpers: sanitisation and traversal protection."""
import os
import tempfile
import unittest

from core import paths
from core.errors import InvalidParamsError


class SanitizeFilenameTests(unittest.TestCase):
    def test_keeps_readable_names(self):
        self.assertEqual(paths.sanitize_filename("My Interview 2026 (part 2)"), "My Interview 2026 (part 2)")

    def test_strips_path_separators(self):
        self.assertNotIn("\\", paths.sanitize_filename(r"bad/name\here"))
        self.assertNotIn("/", paths.sanitize_filename("bad/name"))

    def test_strips_dots_prefix_and_suffix(self):
        self.assertEqual(paths.sanitize_filename("  ..hidden.. "), "hidden")

    def test_rejects_empty_result(self):
        with self.assertRaises(ValueError):
            paths.sanitize_filename("///")
        with self.assertRaises(ValueError):
            paths.sanitize_filename("")

    def test_windows_reserved_names_prefixed(self):
        self.assertTrue(paths.sanitize_filename("NUL").startswith("_"))
        self.assertTrue(paths.sanitize_filename("com1.txt").upper().startswith("_"))

    def test_max_length(self):
        long_name = "x" * 500
        self.assertLessEqual(len(paths.sanitize_filename(long_name)), 80)


class SafeJoinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_join_inside_root(self):
        result = paths.safe_join(self.tmp, "projects", "p1")
        self.assertTrue(paths.is_within(result, self.tmp))

    def test_join_escape_rejected(self):
        with self.assertRaises(ValueError):
            paths.safe_join(self.tmp, "..", "elsewhere")

    def test_is_within_drive_mismatch(self):
        self.assertFalse(paths.is_within(r"D:\somewhere", self.tmp))


class ProjectIdTests(unittest.TestCase):
    def test_valid_ids(self):
        self.assertTrue(paths.valid_project_id("p20260101-ab12cd"))
        self.assertTrue(paths.valid_project_id("A" * 64))

    def test_invalid_ids(self):
        for bad in ("", "-startdash", "has space", "../escape", "x" * 65, None):
            with self.subTest(bad=bad):
                if bad is None:
                    self.assertFalse(paths.valid_project_id(bad))
                else:
                    self.assertFalse(paths.valid_project_id(bad))


class ExpandPathTests(unittest.TestCase):
    def test_expanduser(self):
        self.assertTrue(os.path.isabs(paths.expand_path("~")))
        self.assertNotIn("~", paths.expand_path("~/x"))

    def test_empty_becomes_cwd(self):
        self.assertTrue(os.path.isabs(paths.expand_path("")))


if __name__ == "__main__":
    unittest.main()
