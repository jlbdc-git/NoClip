"""Hardware-aware system information: CPU, RAM, GPUs, storage, OS.

Strategy:
- psutil when available (installed by default per Phase 1 setup).
- Dependency-free fallbacks: Windows GlobalMemoryStatusEx for RAM,
  os.cpu_count for logical cores, shutil.disk_usage for the data volume.
- GPUs via nvidia-smi (NVIDIA: name/VRAM/utilisation); a PowerShell
  Get-CimInstance fallback reports generic names only when nvidia-smi
  is absent.
All values are real measurements; unknown values are reported as null
instead of being fabricated.
"""
from __future__ import annotations

import ctypes
import logging
import os
import platform
import shutil
from typing import Any, Dict, List, Optional

from core.proc import run_command

LOGGER = logging.getLogger("engine.system")

try:  # optional dependency
    import psutil  # type: ignore
    PSUTIL_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only when psutil missing
    psutil = None  # type: ignore
    PSUTIL_AVAILABLE = False


def _cpu_name_windows() -> Optional[str]:
    try:  # pragma: no cover - depends on host registry
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        )
        try:
            value, _type = winreg.QueryValueEx(key, "ProcessorNameString")
            return str(value).strip() or None
        finally:
            winreg.CloseKey(key)
    except Exception:
        return platform.processor() or None


def _ram_windows_ctypes() -> Optional[Dict[str, Any]]:
    if os.name != "nt":  # pragma: no cover
        return None
    try:
        class MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatusEx()
        status.dwLength = ctypes.sizeof(MemoryStatusEx)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return None
        total = int(status.ullTotalPhys)
        available = int(status.ullAvailPhys)
        return {
            "total_mb": total // (1024 * 1024),
            "used_mb": (total - available) // (1024 * 1024),
            "available_mb": available // (1024 * 1024),
            "usage_pct": round((total - available) / total * 100, 1) if total else None,
        }
    except Exception as exc:  # pragma: no cover
        LOGGER.debug("ctypes RAM query failed: %s", exc)
        return None


def _parse_nvidia_smi() -> List[Dict[str, Any]]:
    cmd = [
        "nvidia-smi",
        "--query-gpu=name,driver_version,memory.total,memory.used,memory.free,utilization.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        code, stdout, _stderr = run_command(cmd, timeout=10, tool_name="nvidia-smi")
    except Exception:
        return []
    if code != 0 or not stdout.strip():
        return []
    gpus: List[Dict[str, Any]] = []
    for line in stdout.strip().splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 6:
            continue
        name, driver, vram_total, vram_used, vram_free, util = parts[:6]

        def _int(value: str) -> Optional[int]:
            try:
                return int(float(value))
            except ValueError:
                return None

        gpus.append(
            {
                "vendor": "NVIDIA",
                "name": name,
                "driver_version": driver,
                "vram_total_mb": _int(vram_total),
                "vram_used_mb": _int(vram_used),
                "vram_free_mb": _int(vram_free),
                "utilization_pct": _int(util),
            }
        )
    return gpus


def _generic_gpu_names() -> List[Dict[str, Any]]:
    """Fallback GPU detection (names only) via PowerShell."""
    cmd = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join [char]10",
    ]
    try:
        code, stdout, _stderr = run_command(cmd, timeout=15, tool_name="powershell")
    except Exception:
        return []
    if code != 0 or not stdout.strip():
        return []
    return [
        {"vendor": None, "name": name.strip(), "driver_version": None,
         "vram_total_mb": None, "vram_used_mb": None, "vram_free_mb": None,
         "utilization_pct": None}
        for name in stdout.strip().splitlines() if name.strip()
    ]


class SystemInfoService:
    def __init__(self, settings_service):
        self._settings = settings_service

    @property
    def psutil_available(self) -> bool:
        return PSUTIL_AVAILABLE

    def cpu(self) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "name": _cpu_name_windows(),
            "cores_logical": os.cpu_count(),
            "cores_physical": None,
            "usage_pct": None,
            "freq_mhz": None,
        }
        if PSUTIL_AVAILABLE:
            try:
                info["cores_physical"] = psutil.cpu_count(logical=False)  # type: ignore[union-attr]
                info["usage_pct"] = psutil.cpu_percent(interval=0.1)  # type: ignore[union-attr]
                freq = psutil.cpu_freq()  # type: ignore[union-attr]
                if freq:
                    info["freq_mhz"] = round(freq.current or 0)
            except Exception as exc:  # pragma: no cover
                LOGGER.debug("psutil CPU query failed: %s", exc)
        return info

    def ram(self) -> Dict[str, Any]:
        if PSUTIL_AVAILABLE:
            try:
                memory = psutil.virtual_memory()  # type: ignore[union-attr]
                return {
                    "total_mb": memory.total // (1024 * 1024),
                    "used_mb": (memory.total - memory.available) // (1024 * 1024),
                    "available_mb": memory.available // (1024 * 1024),
                    "usage_pct": round(memory.percent, 1),
                }
            except Exception as exc:  # pragma: no cover
                LOGGER.debug("psutil RAM query failed: %s", exc)
        fallback = _ram_windows_ctypes()
        if fallback:
            return fallback
        return {"total_mb": None, "used_mb": None, "available_mb": None, "usage_pct": None}

    def gpus(self) -> List[Dict[str, Any]]:
        gpus = _parse_nvidia_smi()
        if gpus:
            return gpus
        return _generic_gpu_names()

    def storage(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {"data_root": None, "volumes": []}
        root = self._settings.data_root
        volumes: List[Dict[str, Any]] = []
        if PSUTIL_AVAILABLE:
            try:
                for part in psutil.disk_partitions(all=False):  # type: ignore[union-attr]
                    if "cdrom" in (part.opts or "").lower() or not part.fstype:
                        continue
                    try:
                        usage = psutil.disk_usage(part.mountpoint)  # type: ignore[union-attr]
                    except (PermissionError, OSError):
                        continue
                    volumes.append({
                        "mount": part.mountpoint,
                        "total_gb": round(usage.total / 1024**3, 1),
                        "free_gb": round(usage.free / 1024**3, 1),
                        "usage_pct": round(usage.percent, 1),
                    })
            except Exception as exc:  # pragma: no cover
                LOGGER.debug("psutil partitions failed: %s", exc)
        if not volumes and root:
            try:
                usage = shutil.disk_usage(root)
                volumes.append({
                    "mount": root,
                    "total_gb": round(usage.total / 1024**3, 1),
                    "free_gb": round(usage.free / 1024**3, 1),
                    "usage_pct": round(usage.used / usage.total * 100, 1) if usage.total else None,
                })
            except OSError as exc:
                LOGGER.debug("disk_usage failed: %s", exc)
        result["volumes"] = volumes
        result["data_root"] = root
        return result

    def os_info(self) -> Dict[str, Optional[str]]:
        return {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        }

    def snapshot(self) -> Dict[str, Any]:
        return {
            "cpu": self.cpu(),
            "ram": self.ram(),
            "gpus": self.gpus(),
            "storage": self.storage(),
            "os": self.os_info(),
            "psutil_available": PSUTIL_AVAILABLE,
        }

    def nvidia_vram_used_mb(self) -> Optional[int]:
        """VRAM currently in use on the first NVIDIA GPU (None if unknown)."""
        gpus = _parse_nvidia_smi()
        if gpus and gpus[0].get("vram_used_mb") is not None:
            return int(gpus[0]["vram_used_mb"])  # type: ignore[return-value]
        return None

    def gpu_probe(self) -> Dict[str, Any]:
        """Focused GPU check used by diagnostics; reports nvidia-smi availability."""
        try:
            code, stdout, stderr = run_command(["nvidia-smi"], timeout=10, tool_name="nvidia-smi")
            available = code == 0
        except Exception as exc:
            available = False
            stdout, stderr = "", str(exc)
        gpus = self.gpus()
        return {
            "nvidia_smi_available": available,
            "stdout_head": (stdout or "")[:400],
            "stderr_head": (stderr or "")[:400],
            "gpus": gpus,
            "allow_gpu_setting": bool(self._settings.get("allow_gpu")),
        }
