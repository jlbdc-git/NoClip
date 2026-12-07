"""Face detection + 9:16 reframe planning (Phase 4).

Detector: YuNet face_detection_yunet_2023mar.onnx from opencv_zoo
(MIT, Shiqi Yu et al.). Integrity: size + sha256 pinned here and verified
after download; recorded in models/vision/manifest.json.

The .onnx is stored in Git LFS, so the raw/jsDelivr paths only return the
131-byte LFS pointer. The content is fetched from GitHub's LFS media host
and checked against the LFS object id (sha256).

Windows note: importing cv2 loads native DLLs - like the STT/LLM stacks it
MUST happen on the MAIN thread at engine startup (warm_up_vision_imports),
never lazily inside an RPC worker thread.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import EngineError

LOGGER = logging.getLogger("engine.vision")

MODEL_REPO = "opencv/opencv_zoo"
MODEL_FILE = "face_detection_yunet_2023mar.onnx"
MODEL_SIZE_BYTES = 232589
# sha256 = the Git LFS object id declared by the repo's .onnx pointer file.
MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
# Git LFS content host (raw/jsDelivr paths only serve the 131-byte pointer).
MODEL_URL = (
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
    "models/face_detection_yunet/" + MODEL_FILE
)
MODEL_FALLBACK_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
    + MODEL_FILE + "?download=1"
)
MODEL_LICENCE = "MIT"

VISION_MODELS_SUBDIR = os.path.join("models", "vision")
MANIFEST_VERSION = 1

_vision_import_lock = threading.Lock()
_vision_import_state: Dict[str, Any] = {"done": False, "module": None, "error": None}


def warm_up_vision_imports() -> None:
    """Import cv2 once on the calling (main) thread. Safe to re-call."""
    with _vision_import_lock:
        if _vision_import_state["done"]:
            return
        try:
            import cv2  # noqa: PLC0415

            _vision_import_state["module"] = cv2
            LOGGER.info("Vision stack ready (opencv %s)", cv2.__version__)
        except Exception as exc:
            _vision_import_state["error"] = f"{exc.__class__.__name__}: {exc}"
            LOGGER.info("Vision stack unavailable: %s", _vision_import_state["error"])
        finally:
            _vision_import_state["done"] = True


def _cv2() -> Optional[Any]:
    """The imported cv2 module, importing it now if startup missed it."""
    if not _vision_import_state["done"]:
        LOGGER.warning("Vision stack not warmed up at startup; importing on demand")
        warm_up_vision_imports()
    return _vision_import_state["module"]


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class VisionService:
    """Model download/verify + face tracking + reframe crop planning."""

    def __init__(self, settings_service, storage_service):
        self._settings = settings_service
        self._storage = storage_service

    # ------------------------------------------------------------------ paths
    def _vision_dir(self) -> str:
        return os.path.join(self._storage.data_root, *VISION_MODELS_SUBDIR.split("/"))

    def model_path(self) -> str:
        return paths.safe_join(self._vision_dir(), MODEL_FILE)

    def _manifest_path(self) -> str:
        return paths.safe_join(self._vision_dir(), "manifest.json")

    # ------------------------------------------------------------------- info
    def info(self) -> Dict[str, Any]:
        module = _cv2()
        path = self.model_path()
        present = os.path.isfile(path)
        manifest = self._read_manifest()
        return {
            "import_ok": module is not None,
            "import_error": _vision_import_state["error"],
            "opencv_version": getattr(module, "__version__", None),
            "repo": MODEL_REPO,
            "model_file": MODEL_FILE,
            "licence": MODEL_LICENCE,
            "download_url": MODEL_URL,
            "expected_size_bytes": MODEL_SIZE_BYTES,
            "model_present": present,
            "model_size_bytes": os.path.getsize(path) if present else None,
            "size_matches": bool(present and os.path.getsize(path) == MODEL_SIZE_BYTES),
            "sha256": MODEL_SHA256,
            "sha256_verified": bool(manifest and manifest.get("sha256") == MODEL_SHA256),
            "model_path": path,
            "install_hint": "python -m pip install -r engine/requirements-vision.txt",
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

    def _write_manifest(self) -> None:
        paths.ensure_dir(self._vision_dir())
        manifest = {
            "schema_version": MANIFEST_VERSION,
            "repo": MODEL_REPO,
            "file": MODEL_FILE,
            "sha256": MODEL_SHA256,
            "size_bytes": MODEL_SIZE_BYTES,
            "licence": MODEL_LICENCE,
            "url": MODEL_URL,
            "verified_at": _now_iso(),
        }
        tmp = self._manifest_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2)
        os.replace(tmp, self._manifest_path())

    @staticmethod
    def _sha256(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def ensure_model(self, progress: Optional[Any] = None) -> str:
        """Return the model path, downloading + verifying when necessary."""
        target = self.model_path()
        if os.path.isfile(target) and os.path.getsize(target) == MODEL_SIZE_BYTES:
            return target
        if os.path.isfile(target):
            os.unlink(target)
        paths.ensure_dir(self._vision_dir())
        last_error: Optional[Exception] = None
        for url in (MODEL_URL, MODEL_FALLBACK_URL):
            try:
                LOGGER.info("Downloading %s from %s", MODEL_FILE, url)
                request = urllib.request.Request(url, headers={"User-Agent": "ai-clipper"})
                with urllib.request.urlopen(request, timeout=60) as response:
                    data = response.read()
                if len(data) != MODEL_SIZE_BYTES:
                    hint = " (Git LFS pointer returned instead of the model?)" \
                        if data.startswith(b"version https://git-lfs") else ""
                    raise EngineError(
                        f"Downloaded detector has unexpected size {len(data)}{hint}",
                        code="MODEL_DOWNLOAD_FAILED",
                    )
                digest = self._sha256(data)
                if digest != MODEL_SHA256:
                    raise EngineError(
                        "Downloaded detector failed sha256 verification",
                        code="MODEL_CHECKSUM_MISMATCH",
                        details={"expected": MODEL_SHA256, "got": digest},
                    )
                tmp = target + ".part"
                with open(tmp, "wb") as handle:
                    handle.write(data)
                os.replace(tmp, target)
                self._write_manifest()
                if progress:
                    progress(1.0)
                return target
            except Exception as exc:  # try the next mirror
                last_error = exc
                LOGGER.warning("Download from %s failed: %s", url, exc)
        raise EngineError(
            f"Could not download the face detector: {last_error}",
            code="MODEL_DOWNLOAD_FAILED",
        )

    # ---------------------------------------------------------------- tracking
    def load_detector(self):
        module = _cv2()
        if module is None:
            # Be precise: "not installed" is wrong when the import simply has
            # not been warmed up on the main thread yet, and a misleading error
            # sends the user to install a package they already have.
            if not _vision_import_state["done"]:
                message = ("The vision stack has not been initialised on the main "
                           "thread yet (engine warm-up). Restart the engine.")
            else:
                message = ("opencv-python could not be imported. Fix: "
                           "python -m pip install -r engine/requirements-vision.txt")
            raise EngineError(
                message,
                code="VISION_UNAVAILABLE",
                details={"import_error": _vision_import_state["error"],
                         "warmed_up": bool(_vision_import_state["done"])},
            )
        path = self.ensure_model()
        detector = module.FaceDetectorYN_create(path, "", (320, 320), score_threshold=0.6)
        LOGGER.info("YuNet detector loaded")
        return detector

    @staticmethod
    def sample_timestamps(duration_s: float, interval_s: float = 1.0,
                          max_samples: int = 400) -> List[float]:
        interval_s = max(0.25, float(interval_s))
        count = int(max(1, min(max_samples, duration_s / interval_s)))
        return [round(duration_s * (i + 0.5) / count, 2) for i in range(count)]

    def detect_faces_at(self, detector: Any, source_path: str,
                        timestamps: List[float]) -> List[Dict[str, Any]]:
        """Sample frames and detect every face in each one.

        Returns one entry per sampled frame:
        ``{t, cx_norm, cy_norm, faces, boxes, span}`` where ``boxes`` holds
        normalised boxes and ``span`` the horizontal extent of the group. The
        crop planner needs the boxes (not just a mean centre) to compose two
        speakers instead of cutting one of them in half.
        """
        module = _cv2()
        assert module is not None
        capture = module.VideoCapture(source_path)
        if not capture.isOpened():
            raise EngineError(f"Could not open video: {source_path}", code="NOT_FOUND")
        samples: List[Dict[str, Any]] = []
        try:
            fps = capture.get(module.CAP_PROP_FPS) or 25.0
            width = float(capture.get(module.CAP_PROP_FRAME_WIDTH) or 1.0)
            height = float(capture.get(module.CAP_PROP_FRAME_HEIGHT) or 1.0)
            for timestamp in timestamps:
                frame_index = int(float(timestamp) * fps)
                capture.set(module.CAP_PROP_POS_FRAMES, frame_index)
                ok, frame = capture.read()
                if not ok or frame is None:
                    continue
                # Fixed-width analysis pass: YuNet is scale-sensitive and the
                # source may be 4K; the aspect ratio is preserved. 640px keeps
                # a face from a wide shot large enough to detect reliably.
                analysis_width = 640
                scale = analysis_width / max(1.0, width)
                resized = module.resize(
                    frame, (analysis_width, max(1, int(round(height * scale)))))
                frame_h, frame_w = resized.shape[0], resized.shape[1]
                detector.setInputSize((frame_w, frame_h))
                _count, faces = detector.detect(resized)
                boxes: List[Dict[str, float]] = []
                if faces is not None:
                    for face in faces:
                        fx, fy, fw, fh = (float(face[0]), float(face[1]),
                                          float(face[2]), float(face[3]))
                        if fw <= 0 or fh <= 0:
                            continue
                        # YuNet appends its own score to the detection row.
                        # Keeping it lets the planner tell a real face from a
                        # pattern the detector half-recognised, instead of
                        # treating every box as equally trustworthy.
                        score = 1.0
                        if len(face) > 14:
                            try:
                                score = float(face[14])
                            except (TypeError, ValueError):
                                score = 1.0
                        boxes.append({
                            "cx": round((fx + fw / 2.0) / max(1.0, frame_w), 4),
                            "cy": round((fy + fh / 2.0) / max(1.0, frame_h), 4),
                            "w": round(fw / max(1.0, frame_w), 4),
                            "h": round(fh / max(1.0, frame_h), 4),
                            "confidence": round(max(0.0, min(1.0, score)), 4),
                        })
                centres = [box["cx"] for box in boxes]
                verticals = [box["cy"] for box in boxes]
                span = [min(centres), max(centres)] if centres else None
                samples.append({
                    "t": round(float(timestamp), 3),
                    "cx_norm": round(sum(centres) / len(centres), 4) if centres else None,
                    "cy_norm": round(sum(verticals) / len(verticals), 4) if verticals else None,
                    "faces": len(boxes),
                    "boxes": boxes,
                    "span": span,
                })
        finally:
            capture.release()
        return samples

    # ------------------------------------------------- content framing (no face)
    def detect_content_focus(self, source_path: str, timestamps: List[float],
                             analysis_width: int = 320) -> Optional[Dict[str, Any]]:
        """Where the detailed part of the picture sits, when no face is found.

        This is the RELIABLE fallback for footage the face detector cannot
        read: over-the-shoulder tutorials, whiteboards, product shots, hands,
        wide shots with a tiny speaker. Instead of blind centring it measures
        where the picture actually has structure (Sobel edge energy, smoothed
        over time) and frames that.

        A single static focus is returned on purpose: a busy frame must not
        produce a drifting crop. When the energy is diffuse (a texture, a
        wall, a panning landscape) the window would not capture meaningfully
        more detail than a centred one, so None is returned and the caller
        keeps the centre crop.
        """
        module = _cv2()
        if module is None:
            raise EngineError(
                "opencv-python is not installed. Fix: "
                "python -m pip install -r engine/requirements-vision.txt",
                code="VISION_UNAVAILABLE",
            )
        import numpy as np  # ships with opencv; imported here so cv2 stays optional

        capture = module.VideoCapture(source_path)
        if not capture.isOpened():
            raise EngineError(f"Could not open video: {source_path}", code="NOT_FOUND")
        total: Optional[Any] = None
        used = 0
        try:
            fps = capture.get(module.CAP_PROP_FPS) or 25.0
            for timestamp in timestamps:
                capture.set(module.CAP_PROP_POS_FRAMES, int(float(timestamp) * fps))
                ok, frame = capture.read()
                if not ok or frame is None:
                    continue
                height, width = frame.shape[0], frame.shape[1]
                scale = float(analysis_width) / max(1.0, float(width))
                resized = module.resize(
                    frame, (analysis_width, max(1, int(round(height * scale)))))
                gray = module.cvtColor(resized, module.COLOR_BGR2GRAY)
                gray = module.GaussianBlur(gray, (5, 5), 0)
                gx = module.Sobel(gray, module.CV_32F, 1, 0, ksize=3)
                gy = module.Sobel(gray, module.CV_32F, 0, 1, ksize=3)
                magnitude = module.magnitude(gx, gy)
                # Blur the energy map so a single sharp edge cannot win.
                magnitude = module.blur(magnitude, (9, 9))
                total = magnitude if total is None else total + magnitude
                used += 1
        finally:
            capture.release()
        if total is None or used == 0:
            return None

        energy = np.asarray(total, dtype=np.float64)
        frame_h, frame_w = energy.shape[0], energy.shape[1]
        # Ignore the outer 4% strip: letterboxing, UI chrome and vignettes
        # would otherwise pull the focus to an edge.
        margin_x = max(1, int(frame_w * 0.04))
        margin_y = max(1, int(frame_h * 0.04))
        energy[:margin_y, :] = 0.0
        energy[-margin_y:, :] = 0.0
        energy[:, :margin_x] = 0.0
        energy[:, -margin_x:] = 0.0
        columns = energy.sum(axis=0)
        rows = energy.sum(axis=1)
        if columns.sum() <= 0 or rows.sum() <= 0:
            return None

        cy = float((rows * np.arange(frame_h)).sum() / rows.sum()) / frame_h

        # Which 9:16 window captures the most detail? Slide the window over the
        # column energy instead of using the centroid: a diffuse background
        # pulls a centroid toward the middle, while the window that maximises
        # detail lands on the actual subject.
        crop_ratio = min(1.0, (frame_h * 9.0 / 16.0) / float(frame_w))
        window = max(4, int(round(crop_ratio * frame_w)))
        best_centre, focused = _best_window(columns, window, frame_w)
        cx = best_centre / float(frame_w)
        centred = _window_share(columns, frame_w / 2.0, window, frame_w)

        # Column spread: a flat histogram means structure everywhere (texture,
        # wallpaper) rather than one subject, which the share test below rejects.
        spread = 0.0
        if used > 1:
            spread = float(np.std(columns) / max(1e-6, float(columns.mean())))

        if focused < 0.40 or focused <= centred * 1.08 or abs(cx - 0.5) < 0.04:
            return None
        return {
            "cx_norm": round(max(0.0, min(1.0, cx)), 4),
            "cy_norm": round(max(0.0, min(1.0, cy)), 4),
            "frames": used,
            "window_share": round(focused, 3),
            "centre_share": round(centred, 3),
            "spread": round(spread, 3),
        }


def _best_window(columns: Any, window: int, frame_w: int,
                 step: int = 2) -> tuple:
    """Centre (px) of the window capturing the most column energy, and its
    share of the total energy. Ties fall back to the centred window."""
    total = float(sum(columns))
    if total <= 0 or window >= frame_w:
        return frame_w / 2.0, 1.0
    cumulative = [0.0]
    for value in columns:
        cumulative.append(cumulative[-1] + float(value))
    best_centre = frame_w / 2.0
    best_energy = -1.0
    half = window / 2.0
    centre = half
    while centre <= frame_w - half + 0.001:
        lo = int(round(centre - half))
        hi = int(round(centre + half))
        energy = cumulative[hi] - cumulative[lo]
        # Prefer more energy; on a tie prefer staying near the centre.
        if energy > best_energy + 1e-6 or (
                abs(energy - best_energy) <= 1e-6
                and abs(centre - frame_w / 2.0) < abs(best_centre - frame_w / 2.0)):
            best_energy = energy
            best_centre = centre
        centre += step
    return best_centre, best_energy / total


def _window_share(columns: Any, centre_px: float, window: int, frame_w: int) -> float:
    """Fraction of column energy inside a window centred at `centre_px`."""
    total = float(sum(columns))
    if total <= 0:
        return 0.0
    half = window / 2.0
    lo = int(max(0, min(frame_w - 1, round(centre_px - half))))
    hi = int(max(lo + 1, min(frame_w, round(centre_px + half))))
    return float(sum(columns[lo:hi])) / total

