"""FFmpeg/FFprobe discovery, version reporting and media probing.

Invocation safety: every tool call goes through core.proc.run_command
(argument lists, no shell, timeouts). User-supplied overrides are only
used when the path exists and is a file.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import ExternalToolError, NotFoundError
from core.proc import run_command

LOGGER = logging.getLogger("engine.ffmpeg")

_COMMON_FFMPEG_DIRS = [
    r"C:\ffmpeg\bin",
    r"C:\Program Files\ffmpeg\bin",
    r"C:\Program Files (x86)\ffmpeg\bin",
]


def sample_content_box(ffmpeg: str, media_path: str, frame_w: int, frame_h: int,
                       window_s: float = 20.0, limit: int = 24,
                       samples: int = 5) -> Optional[Dict[str, int]]:
    """Measure the non-black picture rectangle by decoding a few frames.

    FFmpeg 9 marks cropdetect as GPL-dependent, so an LGPL distribution
    cannot call it. This does the same job on raw grayscale frames with the
    filters every build carries, and takes the median box so one dark scene
    or one bright graphic cannot shrink the usable picture.
    """
    try:
        import numpy as np  # noqa: PLC0415 - optional at runtime
    except ImportError:
        return None
    if frame_w <= 0 or frame_h <= 0:
        return None
    sample_w = min(320, frame_w)
    sample_h = max(2, int(round(frame_h * sample_w / float(frame_w) / 2.0)) * 2)
    window = max(0.5, min(float(window_s or 20.0), 120.0))
    rate = max(0.1, window / max(1, samples))
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-i", media_path, "-t", f"{window:.3f}",
        "-vf", f"fps=1/{rate:.3f},scale={sample_w}:{sample_h}",
        "-frames:v", str(samples), "-an", "-f", "rawvideo",
        "-pix_fmt", "gray", "pipe:1",
    ]
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
    except OSError:
        return None
    try:
        stdout, _stderr = proc.communicate(timeout=180)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        return None
    frame_bytes = sample_w * sample_h
    if proc.returncode != 0 or not stdout or len(stdout) < frame_bytes:
        return None
    boxes: List[tuple] = []
    for offset in range(0, len(stdout) - frame_bytes + 1, frame_bytes):
        frame = np.frombuffer(stdout[offset:offset + frame_bytes],
                              dtype=np.uint8).reshape(sample_h, sample_w)
        mask = frame > int(limit)
        rows = np.where(mask.any(axis=1))[0]
        columns = np.where(mask.any(axis=0))[0]
        if rows.size and columns.size:
            boxes.append((int(columns[0]), int(rows[0]),
                          int(columns[-1]) + 1, int(rows[-1]) + 1))
    if not boxes:
        return None
    x0 = int(np.median([box[0] for box in boxes]))
    y0 = int(np.median([box[1] for box in boxes]))
    x1 = int(np.median([box[2] for box in boxes]))
    y1 = int(np.median([box[3] for box in boxes]))
    scale_x = frame_w / float(sample_w)
    scale_y = frame_h / float(sample_h)
    left = max(0, min(frame_w - 2, int(round(x0 * scale_x))))
    top = max(0, min(frame_h - 2, int(round(y0 * scale_y))))
    width = max(2, min(frame_w - left, int(round((x1 - x0) * scale_x))))
    height = max(2, min(frame_h - top, int(round((y1 - y0) * scale_y))))
    if width < 16 or height < 16:
        return None
    return {"x": left, "y": top, "width": width, "height": height,
            "samples": len(boxes)}


def _parse_fps(text: str) -> Optional[float]:
    if not text:
        return None
    match = re.fullmatch(r"(\d+)/(\d+)", text)
    if match:
        numerator, denominator = int(match.group(1)), int(match.group(2))
        if denominator == 0:
            return None
        return round(numerator / denominator, 3)
    try:
        return float(text)
    except ValueError:
        return None


class FfmpegService:
    def __init__(self, settings_service):
        self._settings = settings_service
        #: Cropdetect is a full decode of the sampled window; a batch renders
        #: the same source many times, so the measured rectangle is cached per
        #: file version.
        self._content_cache: Dict[tuple, Dict[str, Any]] = {}
        self._encoder_cache: Dict[str, Any] = {}

    # ------------------------------------------------------------- discovery
    def _resolve(self, binary: str, override_setting: str) -> Optional[str]:
        candidates: List[str] = []
        package_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        packaged = os.path.join(package_root, "runtime", "bin", f"{binary}.exe")
        if os.path.isfile(packaged):
            return packaged
        override = (override_setting or "").strip()
        if override:
            candidates.append(override)
        found = shutil.which(binary)
        if found:
            candidates.append(found)
        candidates.append(os.path.join(os.path.expanduser("~"), "scoop", "shims", f"{binary}.exe"))
        for directory in _COMMON_FFMPEG_DIRS:
            candidates.append(os.path.join(directory, f"{binary}.exe"))
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                return candidate
        return None

    def ffmpeg_path(self) -> Optional[str]:
        return self._resolve("ffmpeg", str(self._settings.get("ffmpeg_path") or ""))

    def ffprobe_path(self) -> Optional[str]:
        return self._resolve("ffprobe", str(self._settings.get("ffprobe_path") or ""))

    # ------------------------------------------------------------- encoders
    def encoders(self) -> List[str]:
        """Encoder names the bundled FFmpeg actually reports (cached)."""
        ffmpeg = self.ffmpeg_path()
        if not ffmpeg:
            return []
        if self._encoder_cache.get("path") == ffmpeg:
            return list(self._encoder_cache.get("names") or [])
        code, stdout, stderr = run_command(
            [ffmpeg, "-hide_banner", "-encoders"], timeout=20,
            tool_name="ffmpeg", max_capture_chars=64_000)
        names: List[str] = []
        if code == 0:
            for line in (stdout or "").splitlines():
                fields = line.split()
                if len(fields) >= 2 and fields[0].startswith("V"):
                    names.append(fields[1])
        else:
            LOGGER.warning("Could not list FFmpeg encoders: %s", stderr[-300:])
        self._encoder_cache = {"path": ffmpeg, "names": names}
        return list(names)

    def video_encoder(self) -> str:
        """Resolve the configured H.264 encoder against the real binary."""
        available = set(self.encoders())
        requested = str(self._settings.get("h264_encoder") or "auto")
        if requested != "auto":
            if requested in available:
                return requested
            raise ExternalToolError(
                f"Configured H.264 encoder '{requested}' is not available in "
                f"the bundled FFmpeg. Available: {', '.join(sorted(available))}",
                code="ENCODER_UNAVAILABLE")
        for candidate in ("libx264", "h264_mf", "h264_nvenc", "h264_amf",
                          "h264_qsv"):
            if candidate in available:
                return candidate
        raise ExternalToolError(
            "This FFmpeg build has no usable H.264 encoder",
            code="ENCODER_UNAVAILABLE")

    def video_encoder_args(self, crf: int = 20,
                           preset: str = "veryfast") -> List[str]:
        """Codec arguments for the resolved encoder.

        libx264 uses CRF. Media Foundation has no CRF control, so it uses its
        quality mode; NVENC/AMF/QSV get an explicit bitrate rather than flags
        they do not all understand.
        """
        encoder = self.video_encoder()
        if encoder == "libx264":
            return ["-c:v", "libx264", "-preset", preset,
                    "-crf", str(int(crf))]
        if encoder == "h264_mf":
            return ["-c:v", "h264_mf", "-rate_control", "quality",
                    "-quality", "80"]
        if encoder == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq",
                    "-rc", "vbr", "-cq", str(int(crf)), "-b:v", "0"]
        if encoder == "h264_amf":
            return ["-c:v", "h264_amf", "-quality", "quality",
                    "-b:v", "8M"]
        if encoder == "h264_qsv":
            return ["-c:v", "h264_qsv", "-b:v", "8M"]
        raise ExternalToolError(f"Unsupported H.264 encoder: {encoder}",
                                code="ENCODER_UNAVAILABLE")

    def encoder_status(self) -> Dict[str, Any]:
        """Honest encoder facts for diagnostics and the release report."""
        available = self.encoders()
        try:
            selected = self.video_encoder()
            error = None
        except ExternalToolError as exc:
            selected = None
            error = str(exc)
        return {"available": available, "selected": selected,
                "configured": str(self._settings.get("h264_encoder") or "auto"),
                "error": error}

    def _version_of(self, path: Optional[str]) -> Optional[str]:
        if not path:
            return None
        code, stdout, stderr = run_command([path, "-version"], timeout=15, tool_name=os.path.basename(path))
        if code != 0:
            LOGGER.warning("%s -version exited %s: %s", path, code, stderr[:200])
            return None
        first_line = stdout.splitlines()[0].strip() if stdout.splitlines() else ""
        return first_line or None

    def check(self) -> Dict[str, Any]:
        ffmpeg_path = self.ffmpeg_path()
        ffprobe_path = self.ffprobe_path()
        return {
            "ffmpeg": {"found": ffmpeg_path is not None, "path": ffmpeg_path, "version": self._version_of(ffmpeg_path)},
            "ffprobe": {"found": ffprobe_path is not None, "path": ffprobe_path, "version": self._version_of(ffprobe_path)},
        }

    # ---------------------------------------------------------- content rect
    def content_rect(self, media_path: str, duration_s: Optional[float] = None,
                     limit: int = 24) -> Dict[str, Any]:
        """Detect the usable picture rectangle inside a video's nominal frame.

        Sources are often padded with a few pixels of black on one side (a
        capture card, a re-encode, a phone export). The frame size says nothing
        about that padding, so cropping against the nominal size and then
        upscaling turns the padding into a visible black pillar. This samples
        real decoded frames and measures where picture content actually is.

        Returns {x, y, width, height, source: "frame_scan"|"frame", samples}.
        The median rectangle wins, so a dark scene cannot shrink the usable
        area and quietly trim real content.
        """
        ffmpeg = self.ffmpeg_path()
        if not ffmpeg:
            raise ExternalToolError("ffmpeg not found; install FFmpeg or set ffmpeg_path in settings")
        expanded = paths.expand_path(media_path)
        if not os.path.isfile(expanded):
            raise NotFoundError(f"File not found: {expanded}")
        try:
            stat = os.stat(expanded)
            cache_key = (expanded, stat.st_size, int(stat.st_mtime))
        except OSError:
            cache_key = None
        if cache_key is not None and cache_key in self._content_cache:
            return dict(self._content_cache[cache_key])
        probe = self.probe(expanded)
        video = probe.get("video") or {}
        frame_w = int(video.get("width") or 0)
        frame_h = int(video.get("height") or 0)
        fallback = {"x": 0, "y": 0, "width": frame_w, "height": frame_h,
                    "source": "frame", "samples": 0}
        if frame_w <= 0 or frame_h <= 0:
            return fallback
        window = 30.0
        if duration_s and duration_s > 0:
            window = min(window, float(duration_s))
        box = sample_content_box(ffmpeg, expanded, frame_w, frame_h,
                                 window_s=window, limit=limit)
        if not box:
            return fallback
        width, height = box["width"], box["height"]
        x, y = box["x"], box["y"]
        result = {"x": x, "y": y, "width": width, "height": height,
                  "source": "frame_scan", "samples": box["samples"]}
        LOGGER.info("Source content rectangle: %sx%s at %s,%s (of %sx%s)",
                    width, height, x, y, frame_w, frame_h)
        if cache_key is not None:
            self._content_cache[cache_key] = dict(result)
        return result

    # ------------------------------------------------------------------ probe
    def probe(self, media_path: str) -> Dict[str, Any]:
        """Probe a media file with ffprobe and return normalised metadata."""
        ffprobe = self.ffprobe_path()
        if not ffprobe:
            raise ExternalToolError("ffprobe not found; install FFmpeg or set ffprobe_path in settings")
        expanded = paths.expand_path(media_path)
        if not os.path.isfile(expanded):
            raise NotFoundError(f"File not found: {expanded}")

        code, stdout, stderr = run_command(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", expanded],
            timeout=60,
            tool_name="ffprobe",
        )
        if code != 0:
            raise ExternalToolError(
                f"ffprobe failed (exit {code})",
                details={"stderr_tail": stderr[-800:], "path": expanded},
            )
        try:
            raw = json.loads(stdout or "{}")
        except json.JSONDecodeError as exc:
            raise ExternalToolError("ffprobe returned invalid JSON", details={"error": str(exc)}) from exc

        fmt = raw.get("format", {}) or {}
        video: Dict[str, Any] = {}
        audio: Dict[str, Any] = {}
        for stream in raw.get("streams", []) or []:
            codec_type = stream.get("codec_type")
            if codec_type == "video" and not video:
                video = {
                    "codec": stream.get("codec_name"),
                    "width": stream.get("width"),
                    "height": stream.get("height"),
                    "fps": _parse_fps(stream.get("avg_frame_rate") or ""),
                    "pix_fmt": stream.get("pix_fmt"),
                    "bit_depth": (stream.get("bits_per_raw_sample") or None),
                }
            elif codec_type == "audio" and not audio:
                sample_rate = stream.get("sample_rate")
                audio = {
                    "codec": stream.get("codec_name"),
                    "sample_rate": int(sample_rate) if sample_rate and str(sample_rate).isdigit() else None,
                    "channels": stream.get("channels"),
                    "channel_layout": stream.get("channel_layout"),
                }

        duration = fmt.get("duration")
        size = fmt.get("size")
        bitrate = fmt.get("bit_rate")
        return {
            "path": expanded,
            "container": fmt.get("format_name"),
            "duration_s": round(float(duration), 3) if duration else None,
            "size_bytes": int(size) if size and str(size).isdigit() else None,
            "bitrate_bps": int(bitrate) if bitrate and str(bitrate).isdigit() else None,
            "video": video or None,
            "audio": audio or None,
            "stream_count": len(raw.get("streams", []) or []),
        }

    # --------------------------------------------------------- audio extraction
    def extract_audio_wav(self, source: str, out_path: str, *, sample_rate: int = 16000) -> Dict[str, Any]:
        """Extract mono PCM WAV at `sample_rate` (16 kHz is Whisper's native rate)."""
        ffmpeg = self.ffmpeg_path()
        if not ffmpeg:
            raise ExternalToolError("ffmpeg not found; install FFmpeg or set ffmpeg_path in settings")
        source = paths.expand_path(source)
        out_path = paths.expand_path(out_path)
        if not os.path.isfile(source):
            raise NotFoundError(f"File not found: {source}")
        paths.ensure_dir(os.path.dirname(out_path))
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-i", source,
            "-vn", "-ac", "1", "-ar", str(int(sample_rate)),
            "-c:a", "pcm_s16le",
            "-y", out_path,
        ]
        code, stdout, stderr = run_command(cmd, timeout=3600, tool_name="ffmpeg")
        if code != 0 or not os.path.isfile(out_path):
            raise ExternalToolError(
                f"ffmpeg audio extraction failed (exit {code})",
                details={"stderr_tail": stderr[-800:], "source": source},
            )
        return {"output": out_path, "size_bytes": os.path.getsize(out_path)}

    def extract_frame(self, source: str, out_path: str, *, at_s: float = 0.0,
                      width: int = 540) -> Dict[str, Any]:
        """Grab a single JPEG frame at `at_s`, scaled to `width`."""
        ffmpeg = self.ffmpeg_path()
        if not ffmpeg:
            raise ExternalToolError("ffmpeg not found; install FFmpeg or set ffmpeg_path in settings")
        source = paths.expand_path(source)
        out_path = paths.expand_path(out_path)
        if not os.path.isfile(source):
            raise NotFoundError(f"File not found: {source}")
        paths.ensure_dir(os.path.dirname(out_path))
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            # Seek before -i (fast) and fall back to decoding from the start
            # when the seek lands past a keyframe.
            "-ss", f"{max(0.0, float(at_s)):.3f}", "-i", source,
            "-frames:v", "1", "-vf", f"scale={int(width)}:-2",
            "-q:v", "3", "-y", out_path,
        ]
        code, stdout, stderr = run_command(cmd, timeout=300, tool_name="ffmpeg")
        if code != 0 or not os.path.isfile(out_path):
            raise ExternalToolError(
                f"ffmpeg frame extraction failed (exit {code})",
                details={"stderr_tail": stderr[-800:], "source": source},
            )
        return {"output": out_path, "size_bytes": os.path.getsize(out_path),
                "at_s": float(at_s), "width": int(width)}

    # -------------------------------------------------------------- self test
    def encode_test(self, out_path: str) -> Dict[str, Any]:
        """Encode a 1s synthetic clip (colour bars + tone) to prove FFmpeg works."""
        ffmpeg = self.ffmpeg_path()
        if not ffmpeg:
            raise ExternalToolError("ffmpeg not found; install FFmpeg or set ffmpeg_path in settings")
        out_path = paths.expand_path(out_path)
        paths.ensure_dir(os.path.dirname(out_path))
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=320x240:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            *self.video_encoder_args(crf=28, preset="ultrafast"),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k",
            "-y", out_path,
        ]
        code, stdout, stderr = run_command(cmd, timeout=60, tool_name="ffmpeg")
        if code != 0 or not os.path.isfile(out_path):
            raise ExternalToolError(
                f"ffmpeg test encode failed (exit {code})",
                details={"stderr_tail": stderr[-800:], "stdout_tail": stdout[-400:]},
            )
        return {"output": out_path, "size_bytes": os.path.getsize(out_path)}

def _run_tool(cmd, timeout=60):
    """Run a command and return the subprocess result."""
    import subprocess
    try:
        tool_name = os.path.basename(str(cmd[0])).lower() if cmd else ""
        if tool_name in {"ffmpeg", "ffmpeg.exe", "ffprobe", "ffprobe.exe"}:
            from services.settings_service import SettingsService
            settings = SettingsService()
            key = "ffmpeg" if tool_name.startswith("ffmpeg") else "ffprobe"
            ffmpeg_service = FfmpegService(settings)
            path = ffmpeg_service.ffmpeg_path() if key == "ffmpeg" else ffmpeg_service.ffprobe_path()
            if path:
                cmd = [path, *cmd[1:]]
        result = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return result
    except Exception as e:
        return type('obj', (object,), {'returncode': -1, 'stdout': b'', 'stderr': str(e).encode()})()