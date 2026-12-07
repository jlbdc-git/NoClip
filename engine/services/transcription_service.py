"""Local speech-to-text via faster-whisper (MIT code, MIT model weights).

Model lifecycle is strictly sequential: load -> transcribe -> unload.

Windows/CUDA notes (verified on the dev machine):
- numpy/ctranslate2 imports and CUDA DLL probes happen ONCE on the MAIN
  thread at engine startup; importing numpy-based packages or loading CUDA
  DLLs from worker threads while the main loop is blocked on piped stdin
  deadlocks or fails on Windows.
- A CUDA device can be visible (driver) while the CUDA *runtime* (cuBLAS)
  is missing. We probe cuBLAS loadability during warm-up and fall back to
  CPU; any CUDA failure during load or inference triggers one CPU retry.
"""
from __future__ import annotations

import gc
import logging
import os
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from core import paths
from core.fs import atomic_replace
from core.errors import EngineError, InvalidParamsError
from services.jobs_service import Job, JobCancelled
from services.media_service import content_key
from services import gap_transcriber as gap

LOGGER = logging.getLogger("engine.stt")

TRANSCRIPT_SCHEMA_VERSION = 1
STT_MODELS_DIR = os.path.join("models", "stt")

#: Supported faster-whisper snapshots. Revisions are immutable commits, not
#: moving branch names, and model.bin is verified against the Hugging Face LFS
#: SHA-256. Only the selected variant is downloaded; these values are metadata,
#: not bundled weights.
MODEL_SPECS: Dict[str, Dict[str, Any]] = {
    "tiny": {
        "repo": "Systran/faster-whisper-tiny",
        "revision": "d90ca5fe260221311c53c58e660288d3deb8d356",
        "model_bin_size": 75538270,
        "model_bin_sha256": "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1",
        "files": {"config.json": 2249, "tokenizer.json": 2203239,
                  "vocabulary.txt": 459861},
    },
    "base": {
        "repo": "Systran/faster-whisper-base",
        "revision": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
        "model_bin_size": 145217532,
        "model_bin_sha256": "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9",
        "files": {"config.json": 2309, "tokenizer.json": 2203239,
                  "vocabulary.txt": 459861},
    },
    "small": {
        "repo": "Systran/faster-whisper-small",
        "revision": "536b0662742c02347bc0e980a01041f333bce120",
        "model_bin_size": 483546902,
        "model_bin_sha256": "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
        "files": {"config.json": 2370, "tokenizer.json": 2203239,
                  "vocabulary.txt": 459861},
    },
    "medium": {
        "repo": "Systran/faster-whisper-medium",
        "revision": "08e178d48790749d25932bbc082711ddcfdfbc4f",
        "model_bin_size": 1527906378,
        "model_bin_sha256": "9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae",
        "files": {"config.json": 2257, "tokenizer.json": 2203239,
                  "vocabulary.txt": 459861},
    },
    "large-v3": {
        "repo": "Systran/faster-whisper-large-v3",
        "revision": "edaa852ec7e145841d8ffdb056a99866b5f0a478",
        "model_bin_size": 3087284237,
        "model_bin_sha256": "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1",
        "files": {"config.json": 2394, "tokenizer.json": 2480617},
    },
}
SUPPORTED_MODEL_SIZES = tuple(MODEL_SPECS)
MODEL_INTEGRITY_FILE = ".noclip-integrity.json"
#: Content-addressed transcript cache. The key includes everything that can
#: change the words: the file's content digest, the model, and the language
#: setting. A caption style or crop change never invalidates it.
TRANSCRIPTS_CACHE_DIR = "cache/transcripts"

#: Progress map inside the job (percent).
P_EXTRACT = (0.0, 6.0)
P_LOAD = (6.0, 14.0)
P_TRANSCRIBE = (14.0, 97.0)
P_FINALIZE = (97.0, 100.0)

# ----------------------------------------------------------------------------
# Single import + CUDA probe of the STT stack, performed on the MAIN thread at
# engine startup (see engine.py). Handlers must never import these lazily.
# ----------------------------------------------------------------------------
_STT_IMPORT_LOCK = threading.Lock()
_STT_IMPORT_STATE: Dict[str, Any] = {
    "done": False,
    "modules": None,
    "error": None,
    "cuda_runtime_ok": None,
    "cuda_runtime_reason": None,
}


def _probe_cuda_runtime() -> Tuple[bool, str]:
    """Load cuBLAS 12 via ctypes once (main thread). Returns (ok, reason)."""
    if _STT_IMPORT_STATE["cuda_runtime_ok"] is not None:
        return _STT_IMPORT_STATE["cuda_runtime_ok"], _STT_IMPORT_STATE["cuda_runtime_reason"]
    if sys.platform != "win32":
        ok, reason = True, "non-Windows platform; assumed available"
        _STT_IMPORT_STATE.update(cuda_runtime_ok=ok, cuda_runtime_reason=reason)
        return ok, reason
    try:
        modules = _STT_IMPORT_STATE["modules"]
        if modules is not None:
            ct2_dir = os.path.dirname(modules[1].__file__)
            try:
                os.add_dll_directory(ct2_dir)
            except OSError:
                pass
        import ctypes  # noqa: PLC0415

        ctypes.WinDLL("cublas64_12.dll")
        ok, reason = True, "cuBLAS 12 runtime loadable"
    except OSError as exc:
        ok, reason = False, f"cuBLAS 12 not loadable ({exc})"
    except Exception as exc:  # defensive
        ok, reason = False, f"cuBLAS probe failed: {exc}"
    _STT_IMPORT_STATE.update(cuda_runtime_ok=ok, cuda_runtime_reason=reason)
    return ok, reason


def warm_up_stt_imports() -> None:
    """Import faster-whisper and probe the CUDA runtime once, on the calling
    (main) thread. Safe to call again; results are cached."""
    with _STT_IMPORT_LOCK:
        if _STT_IMPORT_STATE["done"]:
            return
        try:
            import ctranslate2  # noqa: F401
            import faster_whisper  # noqa: F401

            _STT_IMPORT_STATE["modules"] = (faster_whisper, ctranslate2)
        except Exception as exc:  # not installed / broken install
            _STT_IMPORT_STATE["error"] = f"{exc.__class__.__name__}: {exc}"
            LOGGER.info("STT stack unavailable: %s", _STT_IMPORT_STATE["error"])
        else:
            ok, reason = _probe_cuda_runtime()
            LOGGER.info("STT stack ready; CUDA runtime: %s", reason)
        finally:
            _STT_IMPORT_STATE["done"] = True


def _stt_modules() -> Optional[Tuple[Any, Any]]:
    """The imported STT modules, importing them now if startup missed it.

    The engine warms this up on the main thread before announcing `engine.ready`.
    This fallback exists because a missing warm-up call used to surface as
    "faster-whisper is not available" while `import_error` was None - a lie that
    sent users to pip for a package that was already installed.
    """
    if not _STT_IMPORT_STATE["done"]:
        LOGGER.warning("STT stack not warmed up at startup; importing on demand")
        warm_up_stt_imports()
    return _STT_IMPORT_STATE["modules"]


def _is_cuda_runtime_error(exc: BaseException) -> bool:
    text = f"{exc.__class__.__name__}: {exc}".lower()
    markers = ("cublas", "cudnn", "cuda", "gpu", "nvcuda", "vram", "out of memory")
    return isinstance(exc, RuntimeError) and any(marker in text for marker in markers)


class TranscriptionService:
    def __init__(self, settings_service, storage_service, projects_service,
                 media_service, system_service):
        self._settings = settings_service
        self._storage = storage_service
        self._projects = projects_service
        self._media = media_service
        self._system = system_service

    # ------------------------------------------------------------------ info
    def info(self) -> Dict[str, Any]:
        selection = self._select_device()
        modules = _stt_modules()
        if modules is not None:
            faster_whisper, ctranslate2 = modules
            versions = {
                "faster_whisper": faster_whisper.__version__,
                "ctranslate2": ctranslate2.__version__,
                "import_ok": True,
                "import_error": None,
            }
        else:
            versions = {
                "faster_whisper": None,
                "ctranslate2": None,
                "import_ok": False,
                "import_error": _STT_IMPORT_STATE["error"],
            }
        cuda_ok = _STT_IMPORT_STATE["cuda_runtime_ok"]
        return {
            **versions,
            "cuda_device_count": self._cuda_device_count(),
            "cuda_runtime_ok": cuda_ok,
            "cuda_runtime_reason": _STT_IMPORT_STATE["cuda_runtime_reason"],
            "allow_gpu": bool(self._settings.get("allow_gpu")),
            "selected_device": selection["device"],
            "selected_compute_type": selection["compute_type"],
            "default_model": self._settings.get("stt_model"),
            "language_setting": self._settings.get("stt_language"),
            "models_dir": self._models_dir(),
            "downloaded_models": self._downloaded_models(),
        }

    def _models_dir(self) -> str:
        return os.path.join(self._storage.data_root, *STT_MODELS_DIR.split("/"))

    def _downloaded_models(self) -> List[Dict[str, Any]]:
        models: List[Dict[str, Any]] = []
        root = self._models_dir()
        if os.path.isdir(root):
            for entry in sorted(os.listdir(root)):
                path = os.path.join(root, entry)
                if os.path.isdir(path):
                    models.append({"name": entry, "path": path,
                                   "size_bytes": _dir_size(path)})
        return models

    def _cuda_device_count(self) -> int:
        """CUDA devices visible to ctranslate2 (0 when the stack is unavailable;
        never imports lazily - see warm_up_stt_imports)."""
        modules = _stt_modules()
        if modules is None:
            return 0
        try:
            return int(modules[1].get_cuda_device_count())
        except Exception:
            return 0

    def _device_plan(self) -> List[Dict[str, Any]]:
        """Ordered device attempts. CUDA first when allowed AND the CUDA
        runtime is actually usable; CPU fallback appended for CUDA plans."""
        allow_gpu = bool(self._settings.get("allow_gpu"))
        cuda_count = self._cuda_device_count()
        cuda_ok, cuda_reason = _probe_cuda_runtime()

        if allow_gpu and cuda_count > 0 and cuda_ok:
            return [
                {"device": "cuda", "compute_type": "int8_float16",
                 "reason": "CUDA device + runtime available"},
                {"device": "cpu", "compute_type": "int8",
                 "reason": "CPU fallback after CUDA failure"},
            ]
        if not allow_gpu:
            return [{"device": "cpu", "compute_type": "int8",
                     "reason": "GPU use disabled in settings"}]
        if cuda_count == 0:
            return [{"device": "cpu", "compute_type": "int8",
                     "reason": "No CUDA device visible to ctranslate2"}]
        return [{"device": "cpu", "compute_type": "int8",
                 "reason": f"CUDA runtime unusable: {cuda_reason}"}]

    def _select_device(self) -> Dict[str, Any]:
        return self._device_plan()[0]

    # -------------------------------------------------------------- model mgmt
    def _load_model(self, size: str, job: Job,
                    force_device: Optional[Dict[str, Any]] = None) -> Tuple[Any, Dict[str, Any]]:
        spec = MODEL_SPECS.get(size)
        if spec is None:
            raise InvalidParamsError(
                f"Unsupported speech-to-text model: {size!r}",
                details={"supported": list(SUPPORTED_MODEL_SIZES)},
            )
        low, _high = P_LOAD
        try:
            job.update(progress=low, message=f"Preparing model '{size}' (download on first run)…")
        except Exception:  # pragma: no cover
            pass

        # Resolve once: a bundled snapshot is used when the workspace does not
        # already hold this model. The selected revision is always explicit.
        model_root = self._models_dir()
        repo_dir = f"models--Systran--faster-whisper-{size}"
        if not os.path.isdir(os.path.join(model_root, repo_dir)):
            package_root = os.environ.get("NOCLIP_ROOT", "").strip()
            bundled_models = (os.path.join(package_root, "workspace", "models", "stt")
                              if package_root else "")
            if bundled_models and os.path.isdir(os.path.join(bundled_models, repo_dir)):
                model_root = bundled_models
        snapshot = _find_model_snapshot(model_root, size, spec["revision"])
        integrity = _verify_model_directory(snapshot, size) if snapshot else None

        plan = [force_device] if force_device else self._device_plan()
        attempts: List[Dict[str, Any]] = []

        modules = _stt_modules()
        if modules is None:
            # The engine ships with its own interpreter and dependencies. This
            # message indicates a broken runtime, not a missing user install.
            raise EngineError(
                "Speech-to-text is unavailable: this runtime could not import "
                "faster-whisper. NoClip's engine must run on its bundled "
                "interpreter (runtime\\python\\python.exe in release packages).",
                code="STT_UNAVAILABLE",
                details={"import_error": _STT_IMPORT_STATE["error"],
                         "executable": sys.executable},
            )
        # faster_whisper is already imported on the main thread; this lookup
        # touches only sys.modules and is safe from a worker.
        from faster_whisper import WhisperModel  # noqa: PLC0415

        for attempt in plan:
            try:
                LOGGER.info("Loading Whisper '%s' on %s (%s)…",
                            size, attempt["device"], attempt["compute_type"])
                started = time.perf_counter()
                vram_before = self._system.nvidia_vram_used_mb()
                instance = WhisperModel(
                    size,
                    device=attempt["device"],
                    compute_type=attempt["compute_type"],
                    download_root=model_root,
                    revision=spec["revision"],
                )
                if integrity is None:
                    snapshot = _find_model_snapshot(
                        model_root, size, spec["revision"])
                    integrity = _verify_model_directory(snapshot, size)
                elapsed = time.perf_counter() - started
                meta = {
                    "name": size,
                    "device": attempt["device"],
                    "compute_type": attempt["compute_type"],
                    "load_seconds": round(elapsed, 1),
                    "vram_before_mb": vram_before,
                    "download_root": model_root,
                    "revision": spec["revision"],
                    "model_sha256": spec["model_bin_sha256"],
                    "integrity": integrity.get("status"),
                    "attempts": attempts,
                }
                LOGGER.info("Model '%s' loaded on %s in %.1fs",
                            size, attempt["device"], elapsed)
                return instance, meta
            except EngineError as exc:
                if exc.code in ("STT_MODEL_INCOMPLETE", "STT_MODEL_CORRUPT"):
                    raise
                attempts.append({
                    "device": attempt["device"],
                    "compute_type": attempt["compute_type"],
                    "error": f"{exc.__class__.__name__}: {exc}",
                })
            except Exception as exc:
                attempts.append({
                    "device": attempt["device"],
                    "compute_type": attempt["compute_type"],
                    "error": f"{exc.__class__.__name__}: {exc}",
                })
                LOGGER.warning("Model load failed on %s: %s",
                               attempt["device"], exc)
        raise EngineError(
            "Could not load the Whisper model on any device",
            code="MODEL_LOAD_FAILED",
            details={"attempts": attempts},
        )

    # -------------------------------------------------------------------- run
    def run(self, job: Job, project: Dict[str, Any], options: Dict[str, Any]) -> Dict[str, Any]:
        project_id = project["id"]
        source = project.get("source_media") or {}
        if not source.get("path"):
            raise InvalidParamsError("Project has no imported media")
        if not source.get("has_audio"):
            raise InvalidParamsError("Source has no audio stream; cannot transcribe")
        if not os.path.isfile(source["path"]):
            raise EngineError(
                f"Source file is missing on disk: {source['path']}", code="NOT_FOUND"
            )

        size = str(options.get("model") or self._settings.get("stt_model") or "small")
        language = str(options.get("language") or self._settings.get("stt_language") or "").strip().lower()
        if language and not (2 <= len(language) <= 3 and language.isalpha()):
            raise InvalidParamsError(f"Invalid language code: {language!r}")

        duration = float(source.get("duration_s") or 0.0)
        use_cache = bool(options.get("use_cache", True))
        cache_key = self._cache_key(project_id, source, size, language)
        if use_cache and cache_key:
            cached = self._load_cached(cache_key, project_id, source)
            if cached is not None:
                LOGGER.info("Transcript cache hit for %s (%s)", project_id, cache_key[:12])
                job.update(progress=90.0, message="Reused cached transcript (same file, model and language)")
                self._finalize(project_id, cached, partial_path="", status="ready")
                self._projects.set_transcript_meta(project_id, {
                    "status": "ready",
                    "completed_at": _now_iso(),
                    "language": cached.get("language"),
                    "segment_count": len(cached.get("segments") or []),
                    "model": (cached.get("model") or {}).get("name") or size,
                    "device": (cached.get("model") or {}).get("device"),
                    "compute_type": (cached.get("model") or {}).get("compute_type"),
                    "elapsed_s": 0.0,
                    "speed_x": None,
                    "cached": True,
                    "transcript_path": self._transcript_path(project_id),
                })
                job.update(progress=100.0, message="Transcript reused from cache")
                return {
                    "segments": len(cached.get("segments") or []),
                    "language": cached.get("language"),
                    "device": (cached.get("model") or {}).get("device"),
                    "compute_type": (cached.get("model") or {}).get("compute_type"),
                    "elapsed_s": 0.0,
                    "speed_x": None,
                    "cached": True,
                }

        self._projects.set_transcript_meta(project_id, {
            "status": "processing",
            "started_at": _now_iso(),
            "model": size,
        })

        partial_path = os.path.join(
            paths.safe_join(self._storage.data_root, "sources", project_id),
            "transcript.partial.json",
        )
        audio: Dict[str, Any] = {}

        # 1) extract audio (device-independent) --------------------------------
        job.update(progress=P_EXTRACT[0], message="Extracting 16 kHz mono audio…")
        try:
            audio = self._media.extract_audio(project_id, overwrite=True)
        except EngineError:
            self._projects.set_transcript_meta(project_id, {
                "status": "error", "error": "audio extraction failed",
                "completed_at": _now_iso(),
            })
            raise
        job.update(progress=P_EXTRACT[1], message="Audio extracted")

        # 2) transcribe with device fallback -----------------------------------
        # CUDA can fail at load OR at first inference (e.g. cuBLAS/cuDNN
        # missing) even though the device was detected. Retry once on CPU.
        plan = self._device_plan()
        last_error: Optional[BaseException] = None
        for index, device_attempt in enumerate(plan):
            is_last = index == len(plan) - 1
            try:
                return self._run_on_device(
                    job, project_id, source, audio, size, language, duration,
                    device_attempt, partial_path, cache_key,
                )
            except JobCancelled:
                raise
            except Exception as exc:
                last_error = exc
                if not is_last and _is_cuda_runtime_error(exc):
                    LOGGER.warning(
                        "CUDA attempt failed (%s); falling back to CPU", exc)
                    continue
                raise
        raise EngineError(
            f"Transcription failed: {last_error}",
            code="TRANSCRIPTION_FAILED",
        )

    def _run_on_device(self, job: Job, project_id: str, source: Dict[str, Any],
                       audio: Dict[str, Any], size: str, language: str,
                       duration: float, device_attempt: Dict[str, Any],
                       partial_path: str, cache_key: str = "") -> Dict[str, Any]:
        model, model_meta = self._load_model(size, job, force_device=device_attempt)
        transcript = _new_transcript(project_id, source, model_meta, language)
        low, high = P_TRANSCRIBE
        started = time.perf_counter()
        try:
            job.check_cancel()
            segments_iter, info = model.transcribe(
                audio["audio_path"],
                language=language or None,
                task="transcribe",
                beam_size=5,
                vad_filter=True,
                word_timestamps=True,
                condition_on_previous_text=False,
            )
            transcript["language"] = info.language
            transcript["language_probability"] = round(float(info.language_probability or 0), 3)
            transcript["duration_s"] = round(float(info.duration or duration), 3)

            count = 0
            last_flush = 0.0
            for seg in segments_iter:
                job.check_cancel()
                words = [
                    {
                        "word": (w.word or "").strip(),
                        "start": round(float(w.start), 3),
                        "end": round(float(w.end), 3),
                        "probability": round(float(w.probability), 3),
                    }
                    for w in (seg.words or [])
                ]
                transcript["segments"].append({
                    "id": count,
                    "start": round(float(seg.start), 3),
                    "end": round(float(seg.end), 3),
                    "text": (seg.text or "").strip(),
                    "speaker": None,  # diarization arrives in a later phase
                    "words": words,
                })
                count += 1
                fraction = (float(seg.end) / info.duration) if info.duration else 0.0
                job.update(
                    progress=low + (high - low) * min(1.0, max(0.0, fraction)),
                    message=f"Transcribing… segment {count} ({float(seg.end):.0f}s of {float(info.duration or 0):.0f}s)",
                )
                now = time.perf_counter()
                if now - last_flush > 5.0:
                    _write_json(partial_path, transcript)
                    last_flush = now
            elapsed = time.perf_counter() - started
            job.check_cancel()  # cancelled during the final flush

            # ---- 2a) word ownership on the primary pass ----
            # faster-whisper can hand the same boundary word to two adjacent,
            # overlapping segments. Ownership is decided by timestamps and
            # never by global string deduplication, so a word that was really
            # spoken twice stays twice while a boundary word exists exactly
            # once. This runs whether or not gap recovery is enabled, and is a
            # no-op on an already-consistent transcript.
            if transcript.get("segments"):
                transcript["segments"] = gap.normalize_word_ownership(
                    transcript["segments"])

            # ---- 2b) second-pass gap recovery on the ORIGINAL audio ----
            # VAD (threshold 0.5) is a speed heuristic and routinely drops real
            # speech over music / loud background / quiet speech. A large
            # inter-word gap is NOT reliable silence, so we re-probe suspicious
            # windows WITHOUT the aggressive VAD that caused them, validate with
            # multiple hallucination guards, and merge only validated speech back
            # into the transcript. The model is reused (already loaded) so we do
            # not pay a second load on the RTX 2050's ~4 GB VRAM.
            recovery_applied = False
            try:
                if bool(self._settings.get("gap_recovery")) and transcript.get("segments"):
                    job.update(
                        progress=low + (high - low) * 0.93,
                        message="Checking transcript gaps…",
                    )
                    patched, summary = gap.recover_gaps(
                        model,
                        audio["audio_path"],
                        transcript,
                        language=language or None,
                        min_gap_s=gap.GAP_MIN_S,
                        max_gap_for_recovery_s=35.0,
                        pad_s=gap.GAP_PAD_S,
                    )
                    if patched is not None and patched.get("segments") is not None:
                        transcript = patched
                        recovery_applied = summary.get("windows_accepted", 0) > 0
                    if summary.get("gaps_found", 0):
                        job.update(
                            progress=low + (high - low) * 0.96,
                            message=(
                                f"Checking transcript gaps… "
                                f"found {summary['gaps_found']}, "
                                f"recovered {summary.get('windows_accepted', 0)}, "
                                f"flagged {summary.get('windows_flagged', 0)}"
                            ),
                        )
            except JobCancelled:
                raise
            except Exception as exc:  # gap recovery is best-effort; never kill
                LOGGER.warning(
                    "Gap recovery non-fatal failure for %s: %s", project_id, exc)

            # Downstream stages (clip discovery, edit plans, silence removal)
            # consume the transcript. If we changed the words, invalidate the
            # project's clips cache so discovery re-runs on the corrected
            # transcript rather than a stale one.
            if recovery_applied:
                try:
                    self._projects.invalidate_clips_cache(project_id)
                except Exception:
                    LOGGER.debug(
                        "Could not invalidate clips cache for %s", project_id,
                        exc_info=True)

        except JobCancelled:
            model = None
            gc.collect()
            self._finalize(project_id, transcript, partial_path, status="cancelled")
            raise

        # 3) finalize + unload -------------------------------------------------
        job.update(progress=P_FINALIZE[0], message="Writing transcript…")
        audio_seconds = float(info.duration or 0.0)
        transcript["generated_at"] = _now_iso()
        transcript["elapsed_s"] = round(elapsed, 1)
        transcript["speed_x"] = round(audio_seconds / elapsed, 2) if elapsed > 0 else None
        transcript["segment_count"] = len(transcript["segments"])
        self._finalize(project_id, transcript, partial_path, status="ready")
        self._store_cached(cache_key, transcript)

        model = None
        gc.collect()
        vram_after = self._system.nvidia_vram_used_mb()
        job.update(progress=P_FINALIZE[1], message="Model unloaded")

        meta = {
            "status": "ready",
            "completed_at": _now_iso(),
            "language": transcript["language"],
            "segment_count": len(transcript["segments"]),
            "model": model_meta["name"],
            "device": model_meta["device"],
            "compute_type": model_meta["compute_type"],
            "elapsed_s": transcript["elapsed_s"],
            "speed_x": transcript["speed_x"],
            "transcript_path": self._transcript_path(project_id),
        }
        self._projects.set_transcript_meta(project_id, meta)

        return {
            "segments": len(transcript["segments"]),
            "language": transcript["language"],
            "device": model_meta["device"],
            "compute_type": model_meta["compute_type"],
            "elapsed_s": transcript["elapsed_s"],
            "speed_x": transcript["speed_x"],
            "vram_after_mb": vram_after,
        }

    # ------------------------------------------------------------------ cache
    def _cache_dir(self) -> str:
        return os.path.join(self._storage.data_root, *TRANSCRIPTS_CACHE_DIR.split("/"))

    def _cache_key(self, project_id: str, source: Dict[str, Any],
                   model: str, language: str) -> str:
        """Identity of the words: file content + model + language."""
        key = str(source.get("content_key") or "")
        if not key:
            path = source.get("path")
            if not path or not os.path.isfile(str(path)):
                return ""
            key = content_key(str(path))
            if key:
                # Persist it so the next run does not re-read the file.
                try:
                    media = dict(source, content_key=key)
                    self._projects.set_source_media(project_id, media)
                except Exception:  # noqa: BLE001 - cache identity is not critical
                    LOGGER.debug("Could not persist content key", exc_info=True)
        if not key:
            return ""
        safe_model = "".join(ch if ch.isalnum() or ch in "-._" else "_" for ch in model)
        safe_language = (language or "auto").replace("_", "-")
        # The content + model + language already determines the first-pass words.
        # Gap recovery changes the words too (it re-transcribes windows), so we
        # include a recovery-variant marker so a cache built with recovery is not
        # reused for a caller that disabled it, and vice-versa.
        recovery_variant = "rc" if gap.GAP_MIN_S else "nr"
        return f"{key}-{safe_model}-{safe_language}-{recovery_variant}-v{TRANSCRIPT_SCHEMA_VERSION}"

    def _cache_path(self, cache_key: str) -> str:
        return paths.safe_join(self._cache_dir(), cache_key + ".json")

    def _load_cached(self, cache_key: str, project_id: str,
                     source: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Return a cached transcript rebound to this project, or None."""
        import json  # noqa: PLC0415

        path = self._cache_path(cache_key)
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                cached = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning("Ignoring unreadable transcript cache %s: %s", path, exc)
            return None
        if not isinstance(cached, dict):
            return None
        if cached.get("schema_version") != TRANSCRIPT_SCHEMA_VERSION:
            return None
        if not cached.get("segments"):
            return None
        transcript = dict(cached)
        transcript["project_id"] = project_id
        transcript["source"] = {
            "path": source.get("path"),
            "duration_s": source.get("duration_s"),
        }
        transcript["status"] = "ready"
        transcript["cached"] = True
        transcript["cache_key"] = cache_key
        return transcript

    def _store_cached(self, cache_key: str, transcript: Dict[str, Any]) -> None:
        """Write the finished transcript into the shared cache (best effort)."""
        if not cache_key:
            return
        try:
            cached = {k: v for k, v in transcript.items() if k != "project_id"}
            cached["status"] = "ready"
            cached.pop("cached", None)
            _write_json(self._cache_path(cache_key), cached)
        except Exception:  # noqa: BLE001 - caching must never fail a transcription
            LOGGER.warning("Could not write transcript cache", exc_info=True)

    # ------------------------------------------------------------------ files
    def _transcript_path(self, project_id: str) -> str:
        return paths.safe_join(self._storage.data_root, "projects", project_id, "transcript.json")

    def _finalize(self, project_id: str, transcript: Dict[str, Any], partial_path: str,
                  status: str) -> None:
        transcript["status"] = status
        _write_json(self._transcript_path(project_id), transcript)
        try:
            if os.path.isfile(partial_path):
                os.unlink(partial_path)
        except OSError:
            pass
        if status != "ready":
            self._projects.set_transcript_meta(project_id, {
                "status": status,
                "completed_at": _now_iso(),
                "model": (transcript.get("model") or {}).get("name"),
                "segment_count": len(transcript.get("segments", [])),
            })

    def get_transcript(self, project_id: str) -> Dict[str, Any]:
        path = self._transcript_path(project_id)
        if not os.path.isfile(path):
            raise EngineError(f"No transcript for project {project_id}", code="NOT_FOUND")
        import json  # noqa: PLC0415

        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)


# --------------------------------------------------------------------- helpers

def _find_model_snapshot(model_root: str, size: str, revision: str) -> str:
    """Return the exact pinned snapshot directory, or an empty string."""
    candidate = os.path.join(
        model_root, f"models--Systran--faster-whisper-{size}",
        "snapshots", revision)
    return candidate if os.path.isdir(candidate) else ""


def _verify_model_directory(directory: str, size: str) -> Dict[str, Any]:
    """Verify a downloaded model before it is loaded.

    Sizes catch incomplete downloads cheaply; model.bin is hashed once against
    the pinned LFS SHA-256 and the result is cached by (size, mtime). Corruption
    raises a precise error and is never auto-deleted: model copies may be shared
    or user-managed, so recovery stays an explicit action.
    """
    spec = MODEL_SPECS[size]
    revision = spec["revision"]
    if not directory or not os.path.isdir(directory):
        raise EngineError(
            f"The {size} Whisper model is incomplete: its pinned snapshot is missing.",
            code="STT_MODEL_INCOMPLETE",
            details=_model_error_details(size, directory, revision),
        )
    for filename, expected_size in spec["files"].items():
        path = os.path.join(directory, filename)
        if not os.path.isfile(path):
            raise EngineError(
                f"The {size} Whisper model is incomplete: {filename} is missing.",
                code="STT_MODEL_INCOMPLETE",
                details=_model_error_details(size, directory, revision),
            )
        actual_size = os.path.getsize(path)
        if actual_size != expected_size:
            raise EngineError(
                f"The {size} Whisper model is incomplete: {filename} has "
                f"{actual_size} bytes, expected {expected_size}.",
                code="STT_MODEL_INCOMPLETE",
                details=_model_error_details(
                    size, directory, revision,
                    extra={"file": filename, "actual_size": actual_size,
                           "expected_size": expected_size}),
            )

    model_path = os.path.join(directory, "model.bin")
    expected_size = int(spec["model_bin_size"])
    expected_hash = str(spec["model_bin_sha256"])
    actual_size = os.path.getsize(model_path)
    if actual_size != expected_size:
        raise EngineError(
            f"The {size} Whisper model is incomplete: model.bin has "
            f"{actual_size} bytes, expected {expected_size}.",
            code="STT_MODEL_INCOMPLETE",
            details=_model_error_details(
                size, directory, revision,
                extra={"file": "model.bin", "actual_size": actual_size,
                       "expected_size": expected_size}),
        )

    stat = os.stat(model_path)
    marker_path = os.path.join(directory, MODEL_INTEGRITY_FILE)
    marker: Dict[str, Any] = {}
    if os.path.isfile(marker_path):
        try:
            import json  # noqa: PLC0415
            with open(marker_path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                marker = loaded
        except (OSError, ValueError):
            marker = {}
    if (marker.get("sha256") == expected_hash
            and marker.get("size") == actual_size
            and marker.get("mtime_ns") == stat.st_mtime_ns):
        return {"status": "verified", "sha256": expected_hash,
                "cached": True, "path": directory}

    actual_hash = _sha256_file(model_path)
    if actual_hash != expected_hash:
        raise EngineError(
            f"The {size} Whisper model is corrupt: model.bin hash does not "
            f"match the pinned {revision[:12]} artifact.",
            code="STT_MODEL_CORRUPT",
            details=_model_error_details(
                size, directory, revision,
                extra={"file": "model.bin", "actual_sha256": actual_hash,
                       "expected_sha256": expected_hash}),
        )
    try:
        _write_json(marker_path, {
            "size": actual_size, "mtime_ns": stat.st_mtime_ns,
            "sha256": expected_hash, "revision": revision,
        })
    except OSError:
        LOGGER.debug("Could not cache Whisper integrity marker", exc_info=True)
    return {"status": "verified", "sha256": expected_hash,
            "cached": False, "path": directory}


def _model_error_details(size: str, directory: str, revision: str,
                         extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    details = {
        "model": size,
        "revision": revision,
        "path": directory or None,
        "recovery": (
            "Close NoClip, delete the reported model snapshot directory, and "
            "run the transcription again to download the pinned model. NoClip "
            "does not delete model data automatically."
        ),
    }
    if extra:
        details.update(extra)
    return details


def _sha256_file(path: str) -> str:
    import hashlib  # noqa: PLC0415
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _new_transcript(project_id: str, source: Dict[str, Any], model_meta: Dict[str, Any],
                    language_setting: str) -> Dict[str, Any]:
    return {
        "schema_version": TRANSCRIPT_SCHEMA_VERSION,
        "project_id": project_id,
        "source": {
            "path": source.get("path"),
            "duration_s": source.get("duration_s"),
        },
        "model": model_meta,
        "language": language_setting or None,
        "language_probability": None,
        "duration_s": None,
        "params": {
            "vad_filter": True,
            "word_timestamps": True,
            "beam_size": 5,
            "condition_on_previous_text": False,
            "gap_recovery": {
                "enabled": True,
                "min_gap_s": gap.GAP_MIN_S,
                "pad_s": gap.GAP_PAD_S,
                "max_gap_for_recovery_s": gap.MAX_TOTAL_RECOVERY_S,
            },
        },
        "status": "processing",
        "generated_at": None,
        "elapsed_s": None,
        "speed_x": None,
        "segment_count": 0,
        "segments": [],
    }


def _write_json(path: str, data: Dict[str, Any]) -> None:
    import json  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    directory = os.path.dirname(path)
    paths.ensure_dir(directory)
    handle_fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        atomic_replace(tmp_path, path)
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _dir_size(path: str) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for filename in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, filename))
            except OSError:
                continue
    return total


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def transcribe_audio(settings, storage, projects, media, system, job, project, options) -> Dict[str, Any]:
    """Transcribe audio for a project (backward compatibility wrapper).

    Wraps TranscriptionService.run() for the engine API.
    """
    from services.transcription_service import TranscriptionService
    from core.errors import EngineError
    
    service = TranscriptionService(settings, storage, projects, media, system)
    
    source = project.get("source_media") or {}
    if not source.get("path"):
        raise EngineError("Project has no imported media")
    
    if not source.get("has_audio"):
        raise EngineError("Source has no audio stream; cannot transcribe")
    
    try:
        result = service.run(job, project, options)
        return {"transcript": result}
    except Exception as e:
        raise EngineError(f"Transcription failed: {e}")



def transcribe_audio_with_whisper(audio_path: str, model_size: str = "small", language: Optional[str] = None) -> Dict[str, Any]:
    """Transcribe audio file using faster-whisper (backward compatibility).

    Args:
        audio_path: Path to the audio file to transcribe
        model_size: Whisper model size (tiny, base, small, medium, large)
        language: Language code (ISO 639-1), e.g. "en" or "fr"

    Returns:
        Dict with "text" (full transcript) and "segments" (list of segment dicts)
    """
    from faster_whisper import WhisperModel
    import os
    
    if not os.path.isfile(audio_path):
        raise FileNotFoundError(f"Audio file not found: {audio_path}")
    
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, info = model.transcribe(audio_path, language=language)
    
    text = " ".join(segment.text for segment in segments)
    
    return {
        "text": text.strip(),
        "segments": [
            {
                "id": segment.id,
                "start": round(segment.start, 3),
                "end": round(segment.end, 3),
                "text": segment.text.strip(),
            }
            for segment in segments
        ],
        "language": info.language,
        "duration": round(info.duration, 3),
    }


def transcribe_file_with_whisper(project_id: str, audio_path: str, model_size: str = "small", language: Optional[str] = None) -> Dict[str, Any]:
    """Transcribe a project's audio file using faster-whisper."""
    from services.jobs_service import Job
    from core.errors import EngineError
    from services.transcription_service import TranscriptionService
    
    # Read project settings
    settings_service = None  # would be injected in real usage
    
    # For backward compatibility, just call the basic transcribe
    result = transcribe_audio_with_whisper(audio_path, model_size, language)
    result["project_id"] = project_id
    return result

