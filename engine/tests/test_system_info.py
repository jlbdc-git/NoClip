"""Tests for system info: real RAM fallback + mocked nvidia-smi parsing."""
import tempfile
import unittest
from unittest import mock

from services import system_info
from services.settings_service import SettingsService


def make_service(bootstrap_dir: str) -> system_info.SystemInfoService:
    return system_info.SystemInfoService(SettingsService(bootstrap_dir))


class NvidiaSmiParsingTests(unittest.TestCase):
    def _with_smi_output(self, stdout, code=0):
        with mock.patch.object(system_info, "run_command", return_value=(code, stdout, "")):
            return system_info._parse_nvidia_smi()

    def test_single_gpu(self):
        gpus = self._with_smi_output("NVIDIA GeForce RTX 2050, 591.86, 4096, 123, 3973, 15\n")
        self.assertEqual(len(gpus), 1)
        gpu = gpus[0]
        self.assertEqual(gpu["name"], "NVIDIA GeForce RTX 2050")
        self.assertEqual(gpu["vram_total_mb"], 4096)
        self.assertEqual(gpu["vram_used_mb"], 123)
        self.assertEqual(gpu["utilization_pct"], 15)

    def test_multi_gpu(self):
        stdout = "GPU A, 500.00, 8192, 1, 8191, 0\nGPU B, 500.00, 8192, 2, 8190, 99\n"
        self.assertEqual(len(self._with_smi_output(stdout)), 2)

    def test_non_numeric_values_ignored(self):
        gpus = self._with_smi_output("GPU X, driver, N/A, N/A, N/A, N/A\n")
        self.assertEqual(len(gpus), 1)
        self.assertIsNone(gpus[0]["vram_total_mb"])

    def test_failure_returns_empty(self):
        self.assertEqual(self._with_smi_output("", code=1), [])


class FallbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.service = make_service(tmp.name)

    def test_ram_without_psutil(self):
        with mock.patch.object(system_info, "PSUTIL_AVAILABLE", False):
            ram = self.service.ram()
        self.assertIsNotNone(ram["total_mb"])
        self.assertGreater(ram["total_mb"], 0)

    def test_snapshot_shape(self):
        snapshot = self.service.snapshot()
        for key in ("cpu", "ram", "gpus", "storage", "os", "psutil_available"):
            self.assertIn(key, snapshot)
        self.assertIn("cores_logical", snapshot["cpu"])
        self.assertIsInstance(snapshot["gpus"], list)

    def test_storage_contains_data_root(self):
        storage = self.service.storage()
        self.assertEqual(storage["data_root"], self.service._settings.data_root)
        self.assertTrue(storage["volumes"])


if __name__ == "__main__":
    unittest.main()
