"""Local transcript-analysis LLM (Phase 3): Qwen3 via llama-cpp-python.

Model policy (docs/MODELS.md checklist):
- Repo: Qwen/Qwen3-0.6B-GGUF (official Qwen org), file Qwen3-0.6B-Q8_0.gguf.
- Licence: Apache-2.0 (code and weights; verified from the HF repo card).
- Integrity: sha256 pinned below and verified after download; the value and
  download metadata are recorded in <data_root>/models/llm/manifest.json.
- Runtime: llama-cpp-python (MIT), CPU build - optional, installed via
  engine/requirements-llm.txt. The engine fully works without it (the
  heuristic scorer is the default); the LLM scorer is an enhancement.

Windows notes (same lesson as faster-whisper in Phase 2): importing
llama_cpp loads native DLLs and MUST happen on the MAIN thread at engine
startup - never lazily from an RPC worker thread.
"""
from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
import threading
import time
import urllib.request
from typing import Any, Callable, Dict, Optional

from core import paths
from core.errors import EngineError
from rpc import sanitize_text

LOGGER = logging.getLogger("engine.llm")

MODEL_REPO = "Qwen/Qwen3-0.6B-GGUF"
MODEL_FILE = "Qwen3-0.6B-Q8_0.gguf"
MODEL_SHA256 = "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031"
MODEL_SIZE_BYTES = 639446688
MODEL_LICENCE = "Apache-2.0"
MODEL_URL = f"https://huggingface.co/{MODEL_REPO}/resolve/main/{MODEL_FILE}"
MANIFEST_VERSION = 1

LLM_MODELS_SUBDIR = os.path.join("models", "llm")

_IM_START = "<|im_start|>"
_IM_END = "<|im_end|>"
_THINK_SKIP = "<think>\n\n</think>\n\n"
_STOP_STRINGS = [_IM_END, "<|endoftext|>"]

# ----------------------------------------------------------------------------
# One import of the LLM stack, performed on the MAIN thread at engine startup.
# Handlers must never import llama_cpp lazily (Windows stdin deadlock).
# ----------------------------------------------------------------------------
_LLM_IMPORT_LOCK = threading.Lock()
_LLM_IMPORT_STATE: Dict[str, Any] = {"done": False, "module": None, "error": None}


def warm_up_llm_imports() -> None:
    """Import llama_cpp once on the calling (main) thread. Safe to re-call."""
    with _LLM_IMPORT_LOCK:
        if _LLM_IMPORT_STATE["done"]:
            return
        try:
            import llama_cpp  # noqa: F401, PLC0415

            _LLM_IMPORT_STATE["module"] = llama_cpp
            LOGGER.info("LLM stack ready (llama-cpp-python %s)", llama_cpp.__version__)
        except Exception as exc:  # optional dependency: not installed / broken
            _LLM_IMPORT_STATE["error"] = f"{exc.__class__.__name__}: {exc}"
            LOGGER.info("LLM stack unavailable: %s", _LLM_IMPORT_STATE["error"])
        finally:
            _LLM_IMPORT_STATE["done"] = True


def _llm_module() -> Optional[Any]:
    """The imported llama_cpp module, importing it now if startup missed it."""
    if not _LLM_IMPORT_STATE["done"]:
        warm_up_llm_imports()
    return _LLM_IMPORT_STATE["module"]


# ----------------------------------------------------------------------------
# Lenient JSON extraction (pure functions - unit tested without llama_cpp).
# ----------------------------------------------------------------------------
def strip_think_blocks(text: str) -> str:
    """Remove Qwen3 <think>...</think> blocks and stray tags."""
    out = text
    while "<think>" in out and "</think>" in out:
        start = out.index("<think>")
        end = out.index("</think>", start) + len("</think>")
        out = out[:start] + out[end:]
    return out.replace("<think>", "").replace("</think>", "").strip()


def extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Parse the first JSON object in text; returns None when none parses."""
    cleaned = strip_think_blocks(text)
    start = cleaned.find("{")
    while start != -1:
        try:
            obj, _end = json.JSONDecoder().raw_decode(cleaned[start:])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        start = cleaned.find("{", start + 1)
    return None


class LlamaService:
    """Model lifecycle: ensure (download+verify) -> load -> score -> unload.

    Only one heavy model is ever resident; callers use it inside a job and
    release it afterwards. The module import happened on the main thread.
    """

    def __init__(self, settings_service, storage_service):
        self._settings = settings_service
        self._storage = storage_service
        self._model = None

    # ------------------------------------------------------------------ paths
    def _llm_dir(self) -> str:
        return os.path.join(self._storage.data_root, *LLM_MODELS_SUBDIR.split("/"))

    def model_path(self) -> str:
        return paths.safe_join(self._llm_dir(), MODEL_FILE)

    def _manifest_path(self) -> str:
        return paths.safe_join(self._llm_dir(), "manifest.json")

    # ------------------------------------------------------------------- info
    def info(self) -> Dict[str, Any]:
        module = _llm_module()
        path = self.model_path()
        present = os.path.isfile(path)
        manifest = self._read_manifest()
        size = os.path.getsize(path) if present else 0
        return {
            "import_ok": module is not None,
            "import_error": _LLM_IMPORT_STATE["error"],
            "llama_cpp_version": getattr(module, "__version__", None),
            "repo": MODEL_REPO,
            "model_file": MODEL_FILE,
            "licence": MODEL_LICENCE,
            "download_url": MODEL_URL,
            "expected_size_bytes": MODEL_SIZE_BYTES,
            "model_present": present,
            "model_size_bytes": size or None,
            "size_matches": bool(present and size == MODEL_SIZE_BYTES),
            "sha256_verified": bool(manifest and manifest.get("sha256") == MODEL_SHA256),
            "model_path": path,
            "install_hint": "python -m pip install -r engine/requirements-llm.txt",
        }

    # ---------------------------------------------------------------- download
    def _read_manifest(self) -> Optional[Dict[str, Any]]:
        path = self._manifest_path()
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def _write_manifest(self, extra: Dict[str, Any]) -> None:
        paths.ensure_dir(self._llm_dir())
        manifest = {
            "schema_version": MANIFEST_VERSION,
            "repo": MODEL_REPO,
            "file": MODEL_FILE,
            "sha256": MODEL_SHA256,
            "size_bytes": MODEL_SIZE_BYTES,
            "licence": MODEL_LICENCE,
            "url": MODEL_URL,
            **extra,
        }
        tmp = self._manifest_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2)
        os.replace(tmp, self._manifest_path())

    def _sha256_of_file(self, path: str, progress: Optional[Callable[[float], None]] = None) -> str:
        digest = hashlib.sha256()
        done = 0
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done / max(1, os.path.getsize(path)))
        return digest.hexdigest()

    def ensure_model(self, progress: Optional[Callable[[float], None]] = None) -> str:
        """Return the model path, downloading + verifying when necessary."""
        target = self.model_path()
        if os.path.isfile(target) and os.path.getsize(target) == MODEL_SIZE_BYTES:
            if progress:
                progress(1.0)
            return target
        if os.path.isfile(target) and os.path.getsize(target) != MODEL_SIZE_BYTES:
            os.unlink(target)  # corrupt/partial - redownload

        paths.ensure_dir(self._llm_dir())
        part = target + ".part"
        done = os.path.getsize(part) if os.path.isfile(part) else 0
        request = urllib.request.Request(MODEL_URL)
        if done:
            request.add_header("Range", f"bytes={done}-")
            LOGGER.info("Resuming LLM download at %d bytes", done)
        LOGGER.info("Downloading %s (%d bytes) from %s", MODEL_FILE, MODEL_SIZE_BYTES, MODEL_URL)
        started = time.perf_counter()
        with urllib.request.urlopen(request, timeout=60) as response, open(part, "ab" if done else "wb") as out:
            total = int(response.headers.get("Content-Length") or 0) + done
            while True:
                chunk = response.read(1024 * 512)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(min(1.0, done / total))
        if os.path.getsize(part) != MODEL_SIZE_BYTES:
            raise EngineError(
                f"Downloaded model has unexpected size {os.path.getsize(part)} (expected {MODEL_SIZE_BYTES})",
                code="MODEL_DOWNLOAD_FAILED",
            )
        digest = self._sha256_of_file(part)
        if digest != MODEL_SHA256:
            os.unlink(part)
            raise EngineError(
                "Downloaded model failed sha256 verification - deleted. Retry the discovery.",
                code="MODEL_CHECKSUM_MISMATCH",
                details={"expected": MODEL_SHA256, "got": digest},
            )
        os.replace(part, target)
        self._write_manifest({"verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        LOGGER.info("Model downloaded and verified in %.1fs", time.perf_counter() - started)
        if progress:
            progress(1.0)
        return target

    # -------------------------------------------------------------- inference
    def load_model(self):
        """Construct the Llama instance (job thread: file loading + compute init)."""
        module = _llm_module()
        if module is None:
            raise EngineError(
                "llama-cpp-python is not installed. Fix: "
                "python -m pip install -r engine/requirements-llm.txt",
                code="LLM_UNAVAILABLE",
                details={"import_error": _LLM_IMPORT_STATE["error"]},
            )
        path = self.ensure_model()
        threads = max(2, (os.cpu_count() or 4) - 2)
        LOGGER.info("Loading LLM '%s' on CPU (%d threads)...", MODEL_FILE, threads)
        self._model = module.Llama(
            model_path=path,
            n_ctx=4096,
            n_threads=threads,
            verbose=False,
        )
        LOGGER.info("LLM loaded")
        return self._model

    def unload(self) -> None:
        self._model = None
        gc.collect()
        LOGGER.info("LLM unloaded")

    @staticmethod
    def build_prompt(text: str) -> str:
        """Qwen3 chat template with thinking disabled (empty <think> prefill)."""
        system = (
            "You are a strict clip scorer for short-form video. Reply with ONLY a "
            'compact JSON object: {"score": <0-100 integer>, "reason": "<max 12 words>"}. '
            "No markdown, no extra text."
        )
        user = (
            "Rate how engaging this clip is for TikTok/Shorts "
            "(0 = boring, 100 = must-watch). Transcript:\n\"\"\"\n"
            f"{text[:1200]}\n\"\"\"\nJSON:"
        )
        return (
            f"{_IM_START}system\n{system} /no_think{_IM_END}\n"
            f"{_IM_START}user\n{user}{_IM_END}\n"
            f"{_IM_START}assistant\n{_THINK_SKIP}"
        )

    def score_text(self, text: str) -> Dict[str, Any]:
        """Score one candidate transcript span. Returns {score, reason, raw?}."""
        if self._model is None:
            raise EngineError("LLM model is not loaded", code="LLM_NOT_LOADED")
        out = self._model.create_completion(
            prompt=self.build_prompt(text),
            max_tokens=140,
            temperature=0.1,
            top_p=0.8,
            stop=_STOP_STRINGS,
        )
        raw = (out.get("choices") or [{}])[0].get("text", "")
        # Token text is untrusted: a tokenizer can split a multi-byte
        # character across two tokens and hand back a lone surrogate, which
        # cannot be encoded. Sanitise before it reaches a document or a
        # protocol message.
        raw = sanitize_text(raw, limit=4000)
        obj = extract_json_object(raw)
        if obj is None:
            raise EngineError(
                "LLM reply was not valid JSON", code="LLM_BAD_REPLY", details={"raw": raw[:200]}
            )
        try:
            score = float(obj.get("score"))
        except (TypeError, ValueError) as exc:
            raise EngineError(
                "LLM reply missing numeric score", code="LLM_BAD_REPLY", details={"raw": raw[:200]}
            ) from exc
        score = max(0.0, min(100.0, score))
        reason = sanitize_text(obj.get("reason") or "", limit=200)
        return {"score": score, "reason": reason}
