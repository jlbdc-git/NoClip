"""Pinned Whisper model integrity checks."""
from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from unittest import mock

from core.errors import EngineError
from services import transcription_service as stt


class ModelIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = os.path.join(self.tmp.name, "snapshot")
        os.makedirs(self.directory)
        self.model = b"whisper-model-bytes"
        for name, body in (
            ("config.json", b"{}"),
            ("tokenizer.json", b"{}"),
            ("vocabulary.txt", b"a\n"),
            ("model.bin", self.model),
        ):
            with open(os.path.join(self.directory, name), "wb") as handle:
                handle.write(body)
        self.spec = {
            "repo": "example/model",
            "revision": "a" * 40,
            "model_bin_size": len(self.model),
            "model_bin_sha256": hashlib.sha256(self.model).hexdigest(),
            "files": {"config.json": 2, "tokenizer.json": 2,
                      "vocabulary.txt": 2},
        }

    def _verify(self):
        with mock.patch.dict(stt.MODEL_SPECS, {"test": self.spec},
                             clear=True):
            return stt._verify_model_directory(self.directory, "test")

    def test_valid_snapshot_is_verified_and_cached(self):
        first = self._verify()
        self.assertEqual(first["status"], "verified")
        self.assertFalse(first["cached"])
        marker = os.path.join(self.directory, stt.MODEL_INTEGRITY_FILE)
        self.assertTrue(os.path.isfile(marker))
        second = self._verify()
        self.assertTrue(second["cached"])

    def test_missing_file_is_incomplete(self):
        os.unlink(os.path.join(self.directory, "vocabulary.txt"))
        with self.assertRaises(EngineError) as caught:
            self._verify()
        self.assertEqual(caught.exception.code, "STT_MODEL_INCOMPLETE")

    def test_truncated_model_is_incomplete(self):
        with open(os.path.join(self.directory, "model.bin"), "wb") as handle:
            handle.write(self.model[:4])
        with self.assertRaises(EngineError) as caught:
            self._verify()
        self.assertEqual(caught.exception.code, "STT_MODEL_INCOMPLETE")

    def test_wrong_hash_is_corrupt_and_not_deleted(self):
        with open(os.path.join(self.directory, "model.bin"), "wb") as handle:
            handle.write(b"x" * len(self.model))
        with self.assertRaises(EngineError) as caught:
            self._verify()
        self.assertEqual(caught.exception.code, "STT_MODEL_CORRUPT")
        self.assertTrue(os.path.isfile(
            os.path.join(self.directory, "model.bin")))
        self.assertIn("does not delete model data",
                      caught.exception.details.get("recovery", ""))

    def test_unsupported_size_is_rejected_before_download(self):
        service = stt.TranscriptionService(None, None, None, None, None)
        with self.assertRaises(Exception) as caught:
            service._load_model("unpinned-model", mock.Mock())
        self.assertIn("Unsupported speech-to-text model",
                      str(caught.exception))


if __name__ == "__main__":
    unittest.main()
