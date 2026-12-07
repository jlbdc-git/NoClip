"""Diagnostics: honest, evidence-backed checks over the whole foundation.

Every check returns a real measurement or an explicit failure reason.
No check ever "simulates" success.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, Dict, List, Optional

from core.errors import ExternalToolError

LOGGER = logging.getLogger("engine.diagnostics")

CHECK_ORDER = (
    "engine",
    "python_deps",
    "settings",
    "structure",
    "storage",
    "ffmpeg",
    "ffmpeg_functional",
    "gpu",
    "stt",
    "llm",
    "vision",
)

FREE_SPACE_FAIL_BYTES = 1 * 1024**3      # below 1 GB free -> fail
FREE_SPACE_WARN_BYTES = 5 * 1024**3      # below 5 GB free -> warn


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _check(name: str, status: str, detail: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if status not in ("pass", "warn", "fail"):
        raise ValueError("bad status")
    return {"name": name, "status": status, "detail": detail, "data": data or {}, "checked_at": _now_iso()}


class DiagnosticsService:
    def __init__(self, ctx):
        self._ctx = ctx

    # ------------------------------------------------------------------ run
    def run(self, names: Optional[List[str]] = None) -> Dict[str, Any]:
        wanted = list(names) if names else list(CHECK_ORDER)
        unknown = [name for name in wanted if name not in CHECK_ORDER]
        if unknown:
            from core.errors import InvalidParamsError

            raise InvalidParamsError(f"Unknown check(s): {', '.join(unknown)}")

        results: List[Dict[str, Any]] = []
        started = time.perf_counter()
        for name in CHECK_ORDER:
            if name not in wanted:
                continue
            fn: Callable[[], Dict[str, Any]] = getattr(self, f"_check_{name}")
            try:
                results.append(fn())
            except Exception as exc:  # a broken check must not kill the batch
                LOGGER.exception("Check %s crashed", name)
                results.append(_check(name, "fail", f"Check crashed: {exc.__class__.__name__}: {exc}"))
        elapsed_ms = round((time.perf_counter() - started) * 1000)

        summary = {
            "pass": sum(1 for r in results if r["status"] == "pass"),
            "warn": sum(1 for r in results if r["status"] == "warn"),
            "fail": sum(1 for r in results if r["status"] == "fail"),
            "elapsed_ms": elapsed_ms,
        }
        return {"checks": results, "summary": summary, "ran_at": _now_iso()}

    # --------------------------------------------------------------- checks
    def _check_engine(self) -> Dict[str, Any]:
        ctx = self._ctx
        return _check(
            "engine",
            "pass",
            f"Engine v{ctx.engine_version} responding (Python {ctx.python_version})",
            {
                "engine_version": ctx.engine_version,
                "python_version": ctx.python_version,
                "pid": os.getpid(),
                "uptime_s": round(time.monotonic() - ctx.started_monotonic, 1),
                "protocol_version": ctx.protocol_version,
            },
        )

    def _check_python_deps(self) -> Dict[str, Any]:
        available = self._ctx.system.psutil_available
        if available:
            import psutil

            return _check("python_deps", "pass", f"psutil {psutil.__version__} available", {"psutil": True})
        return _check(
            "python_deps",
            "warn",
            "psutil not installed - CPU%/process metrics unavailable. Fix: python -m pip install -r engine/requirements.txt",
            {"psutil": False},
        )

    def _check_settings(self) -> Dict[str, Any]:
        settings = self._ctx.settings
        try:
            exists = os.path.isfile(settings.settings_path)
            with open(settings.settings_path, "r", encoding="utf-8") as handle:
                import json

                json.load(handle)
            return _check(
                "settings",
                "pass" if exists else "warn",
                f"Settings file {'valid' if exists else 'created with defaults'} at {settings.settings_path}",
                {"settings_path": settings.settings_path, "bootstrap_root": settings.bootstrap_root},
            )
        except Exception as exc:
            return _check("settings", "fail", f"Settings unreadable: {exc}")

    def _check_structure(self) -> Dict[str, Any]:
        result = self._ctx.storage.ensure_structure()
        return _check(
            "structure",
            "pass",
            f"{len(result['dirs'])} workspace folders present under {result['data_root']}",
            {"data_root": result["data_root"], "dir_count": len(result["dirs"])},
        )

    def _check_storage(self) -> Dict[str, Any]:
        data = self._ctx.storage.stats()
        cache_dir = self._ctx.storage.write_probe()
        free = data.get("disk", {}).get("free_bytes")
        detail = f"Workspace writable (probe in {cache_dir})"
        status = "pass"
        if free is not None:
            if free < FREE_SPACE_FAIL_BYTES:
                status = "fail"
                detail = f"Only {free / 1024**3:.1f} GB free on workspace drive"
            elif free < FREE_SPACE_WARN_BYTES:
                status = "warn"
                detail = f"Low space: {free / 1024**3:.1f} GB free"
            else:
                detail += f"; {free / 1024**3:.0f} GB free"
        return _check("storage", status, detail, {
            "total_bytes": data.get("total_bytes"),
            "free_bytes": free,
            "per_dir": data.get("per_dir"),
        })

    def _check_ffmpeg(self) -> Dict[str, Any]:
        info = self._ctx.ffmpeg.check()
        if info["ffmpeg"]["found"] and info["ffprobe"]["found"]:
            return _check(
                "ffmpeg",
                "pass",
                f"ffmpeg: {info['ffmpeg']['version']}",
                info,
            )
        missing = [b for b in ("ffmpeg", "ffprobe") if not info[b]["found"]]
        return _check(
            "ffmpeg",
            "fail",
            f"{', '.join(missing)} not found. Fix: scoop install ffmpeg (or set ffmpeg_path/ffprobe_path in Settings)",
            info,
        )

    def _check_ffmpeg_functional(self) -> Dict[str, Any]:
        ffmpeg_info = self._ctx.ffmpeg.check()
        if not (ffmpeg_info["ffmpeg"]["found"] and ffmpeg_info["ffprobe"]["found"]):
            return _check("ffmpeg_functional", "warn", "Skipped: ffmpeg/ffprobe not installed")
        out_path = os.path.join(self._ctx.storage.data_root, "cache", "diag", "encode-test.mp4")
        try:
            encode = self._ctx.ffmpeg.encode_test(out_path)
            probe = self._ctx.ffmpeg.probe(out_path)
        except ExternalToolError as exc:
            return _check("ffmpeg_functional", "fail", f"Test encode failed: {exc}", exc.details)
        finally:
            try:
                if os.path.isfile(out_path):
                    os.unlink(out_path)
            except OSError:
                pass
        duration = probe.get("duration_s")
        if not duration or abs(duration - 1.0) > 0.2:
            return _check(
                "ffmpeg_functional",
                "fail",
                f"Test clip duration unexpected: {duration}s (expected ~1s)",
                {"probe": probe},
            )
        return _check(
            "ffmpeg_functional",
            "pass",
            f"Encode+probe OK ({encode['size_bytes']} B test clip, {duration:.2f}s)",
            {"size_bytes": encode["size_bytes"], "duration_s": duration},
        )

    def _check_gpu(self) -> Dict[str, Any]:
        probe = self._ctx.system.gpu_probe()
        gpus = probe["gpus"]
        if gpus:
            names = ", ".join(
                f"{g.get('name') or 'Unknown GPU'}"
                + (f" ({g['vram_total_mb']} MB)" if g.get("vram_total_mb") else "")
                for g in gpus
            )
            status = "pass" if probe["nvidia_smi_available"] else "warn"
            detail = f"GPU detected: {names}" + (
                "" if probe["nvidia_smi_available"] else " (nvidia-smi unavailable; VRAM/usage unknown)"
            )
            return _check("gpu", status, detail, probe)
        return _check(
            "gpu",
            "warn",
            "No GPU detected. CPU processing will be used; AI phases will be significantly slower.",
            probe,
        )

    def _check_stt(self) -> Dict[str, Any]:
        """Speech-to-text availability. Imports the library only - loading
        model weights is heavy and is exercised by real transcription runs."""
        info = self._ctx.transcription.info()
        if not info["import_ok"]:
            return _check(
                "stt",
                "fail",
                "faster-whisper not importable. Fix: python -m pip install -r engine/requirements.txt",
                {"error": info.get("import_error")},
            )
        device = info["selected_device"]
        detail = (
            f"faster-whisper {info['faster_whisper']} ready; "
            f"device: {device} ({info['selected_compute_type']})"
        )
        status = "pass"
        if device == "cpu" and info.get("allow_gpu"):
            if info.get("cuda_device_count", 0) == 0:
                detail += "; no CUDA device visible - transcription will use CPU"
            else:
                detail += f"; CUDA runtime unusable ({info.get('cuda_runtime_reason')}) - " \
                          "transcription will use CPU. Fix: install the CUDA 12 runtime " \
                          "(cuBLAS/cuDNN) so ctranslate2 can load it"
        downloaded = info.get("downloaded_models") or []
        if not downloaded:
            detail += "; no models downloaded yet (first transcription downloads " \
                      f"'{info['default_model']}' from Hugging Face)"
        return _check("stt", status, detail, info)

    def _check_llm(self) -> Dict[str, Any]:
        """Local clip-scoring LLM. Optional dependency: heuristic scoring
        works without it, so an absent runtime is a warn, not a fail."""
        info = self._ctx.llm.info()
        if not info["import_ok"]:
            return _check(
                "llm",
                "warn",
                "llama-cpp-python not installed - AI clip scoring unavailable "
                "(heuristic scoring still works). Fix: "
                "python -m pip install -r engine/requirements-llm.txt",
                {"error": info.get("import_error")},
            )
        if not info["model_present"]:
            return _check(
                "llm",
                "warn",
                f"llama-cpp-python {info['llama_cpp_version']} ready; model "
                f"{info['model_file']} ({info['expected_size_bytes'] / 1024 / 1024:.0f} MB, "
                f"{info['licence']}) downloads on first AI-scored discovery",
                info,
            )
        if not info["size_matches"]:
            return _check(
                "llm",
                "fail",
                "Model file has unexpected size - it will be re-downloaded",
                info,
            )
        verified = "sha256 verified" if info["sha256_verified"] else "sha256 not recorded (manual copy?)"
        return _check(
            "llm",
            "pass",
            f"LLM ready: {info['model_file']} ({info['licence']}, {verified}); "
            "AI clip scoring available",
            info,
        )

    def _check_vision(self) -> Dict[str, Any]:
        """Face detection for auto-reframing. Optional dependency: renders
        fall back to a centre crop without it, so absence is a warn."""
        info = self._ctx.vision.info()
        if not info["import_ok"]:
            return _check(
                "vision",
                "warn",
                "opencv-python not installed - auto-reframing uses a centre "
                "crop. Fix: python -m pip install -r engine/requirements-vision.txt",
                {"error": info.get("import_error")},
            )
        if not info["model_present"]:
            return _check(
                "vision",
                "warn",
                f"opencv {info['opencv_version']} ready; detector "
                f"{info['model_file']} ({info['expected_size_bytes']} B, {info['licence']}) "
                "downloads on first render",
                info,
            )
        verified = "sha256 verified" if info["sha256_verified"] else "sha256 not recorded"
        return _check(
            "vision",
            "pass",
            f"Face detection ready: {info['model_file']} ({info['licence']}, {verified})",
            info,
        )
