"""Tests for core.fs: the atomic replace retry that keeps queue jobs alive.

On Windows os.replace fails with ERROR_ACCESS_DENIED while another thread has
the destination open. The engine writes project/clip/render JSON from worker
threads while RPC threads read them, so those failures must be retried instead
of crashing the pipeline.
"""
import builtins
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)

from core.fs import atomic_replace, read_text_retry  # noqa: E402


class AtomicReplaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="core-fs-")
        self.addCleanup(self.tmp.cleanup)
        self.source = os.path.join(self.tmp.name, "tmp.json")
        self.target = os.path.join(self.tmp.name, "project.json")
        with open(self.source, "w", encoding="utf-8") as handle:
            handle.write("new")

    def test_replace_succeeds_immediately(self):
        atomic_replace(self.source, self.target)
        self.assertFalse(os.path.exists(self.source))
        with open(self.target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "new")

    def test_retries_while_a_reader_holds_the_target(self):
        real_replace = os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] <= 3:
                error = PermissionError(13, "Access is denied")
                error.winerror = 5
                raise error
            return real_replace(src, dst)

        with mock.patch("os.replace", side_effect=flaky):
            atomic_replace(self.source, self.target, delay_s=0.001)
        self.assertEqual(calls["n"], 4)
        with open(self.target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "new")

    def test_gives_up_and_raises_when_the_file_never_unlocks(self):
        def always_blocked(src, dst):
            error = PermissionError(13, "Access is denied")
            error.winerror = 32
            raise error

        with mock.patch("os.replace", side_effect=always_blocked):
            with self.assertRaises(PermissionError):
                atomic_replace(self.source, self.target, attempts=3,
                               delay_s=0.001)

    def test_non_sharing_errors_are_not_retried(self):
        calls = {"n": 0}

        def broken(src, dst):
            calls["n"] += 1
            raise OSError(2, "No such file or directory")

        with mock.patch("os.replace", side_effect=broken):
            with self.assertRaises(OSError):
                atomic_replace(self.source, self.target, delay_s=0.001)
        self.assertEqual(calls["n"], 1)


class ReadTextRetryTests(unittest.TestCase):
    def test_reads_a_normal_file(self):
        tmp = tempfile.TemporaryDirectory(prefix="core-fs-read-")
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "a.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("hello")
        self.assertEqual(read_text_retry(path), "hello")

    def test_retries_a_transient_missing_file(self):
        tmp = tempfile.TemporaryDirectory(prefix="core-fs-read-")
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "b.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("late")

        real_open = builtins.open
        calls = {"n": 0}

        def flaky_open(file, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise FileNotFoundError(2, "gone", str(file))
            return real_open(file, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=flaky_open):
            self.assertEqual(read_text_retry(path, delay_s=0.001), "late")
        self.assertEqual(calls["n"], 2)


if __name__ == "__main__":
    unittest.main()
