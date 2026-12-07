"""Phase 8 secrets tests — DPAPI store + honest statuses.

Windows DPAPI with user scope; tests must NOT assume any UI prompt, and
refuser callbacks raise EngineError with a code the status reports.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from core.errors import EngineError, InvalidParamsError
from services.secrets_service import SecretsService
from services.settings_service import SettingsService


class SecretsServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.settings = SettingsService(self.tmp_ctx.name)
        self.service = SecretsService(self.settings)

    # -------------------------------------------------------------- lifecycle
    def test_status_is_none_when_nothing_stored(self):
        self.assertEqual(self.service.status()["status"], "none")

    def test_save_then_load_roundtrips_protected_values(self):
        self.service.save({
            "refresh_token": "1//09" + "a" * 40,
            "account_email": "creator@example.com",
        })
        protected = self.service.load()
        self.assertEqual(protected["account_email"], "creator@example.com")
        self.assertTrue(protected["refresh_token"].startswith("1//09"))

    def test_blob_at_rest_holds_no_plaintext(self):
        secret = "1//09SUPER-SENSITIVE-REFRESH-TOKEN-VALUE"
        self.service.save({"refresh_token": secret})
        with open(self.service.blob_path, "rb") as handle:
            blob = handle.read()
        self.assertNotIn(secret.encode(), blob)
        self.assertNotIn(b"refresh_token", blob)
        self.assertNotIn(b"SUPER-SENSITIVE", blob)
        self.assertTrue(blob.startswith(b"DP-API-v1|"))

    def test_tampered_blob_refused(self):
        self.service.save({"refresh_token": "ok"})
        with open(self.service.blob_path, "rb") as handle:
            blob = bytearray(handle.read())
        blob[len(blob) // 2] ^= 0xFF
        with open(self.service.blob_path, "wb") as handle:
            handle.write(bytes(blob))
        with self.assertRaises(EngineError) as caught:
            self.service.load()
        self.assertIn(caught.exception.code,
                      ("SECRET_WRONG_USER", "SECRET_BLOB_INVALID"))

    def test_save_rejects_non_scalar_values(self):
        with self.assertRaises(InvalidParamsError):
            self.service.save({"nested": {"no": "objects"}})
        with self.assertRaises(InvalidParamsError):
            self.service.save({})

    def test_save_caps_long_values(self):
        huge = "x" * 10000
        self.service.save({"refresh_token": huge})
        # The DPAPI blob is opaque; verify via decrypt the stored value is
        # the full string (no silent truncation happened for scalars).
        protected = self.service.load()
        self.assertEqual(len(protected["refresh_token"]), 10000)

    # ----------------------------------------------------------------- status
    def test_status_never_reports_connected_without_a_refresher(self):
        self.service.save({"refresh_token": "fine"})
        status = self.service.status()
        self.assertEqual(status["status"], "unknown")
        self.assertIn("unknown until a real refresh", status["detail"])

    def test_status_connected_only_after_successful_refresh(self):
        self.service.save({"refresh_token": "fine"})
        calls = []

        def refresher(protected):
            calls.append(protected["refresh_token"])

        status = self.service.status(refresher=refresher)
        self.assertEqual(status["status"], "connected")
        self.assertEqual(len(calls), 1, "refresher ran exactly once")

    def test_status_reports_last_refresh_failure_with_detail(self):
        self.service.save({"refresh_token": "stale-or-revoked"})

        def refresher(protected):
            raise EngineError("Token refresh failed: invalid_grant",
                              code="YT_GRANT_REVOKED")

        status = self.service.status(refresher=refresher)
        self.assertEqual(status["status"], "unknown")
        self.assertIn("invalid_grant", status["detail"])

    def test_status_stale_when_scope_differs(self):
        # Forge a metadata file whose scope no longer matches the build.
        os.makedirs(self.service.secrets_dir, exist_ok=True)
        self.service.save({"refresh_token": "x"})
        with open(self.service.meta_path, "r", encoding="utf-8") as handle:
            meta = json.load(handle)
        meta["scope"] = "https://www.googleapis.com/auth/some-old-scope"
        with open(self.service.meta_path, "w", encoding="utf-8") as handle:
            json.dump(meta, handle)
        status = self.service.status()
        self.assertEqual(status["status"], "stale")

    def test_clear_is_idempotent_and_reports_what_happened(self):
        self.service.save({"refresh_token": "x"})
        first = self.service.clear()
        self.assertTrue(first["blob_removed"] and first["meta_removed"])
        second = self.service.clear()
        self.assertFalse(second["blob_removed"] and second["meta_removed"])
        self.assertEqual(self.service.status()["status"], "none")

    def test_load_without_blob_raises_NOT_FOUND(self):
        with self.assertRaises(EngineError) as caught:
            self.service.load()
        self.assertEqual(caught.exception.code, "NOT_FOUND")


if __name__ == "__main__":
    unittest.main()