#!/usr/bin/env python3
"""Verify the BUILT PACKAGE, not the source tree.

    python tools/verify_package.py [--source VIDEO] [--keep]

What it proves:

1. Layout - `LATEST_APPLICATION` carries its own executable, engine, CPython,
   FFmpeg and models, and none of the removed video-generation modules.
2. Isolation - the package engine runs under the package's own interpreter with
   a PATH that has no system Python/FFmpeg, and resolves FFmpeg, models and the
   workspace inside the package.
3. Function - a real project is imported, transcribed with the bundled Whisper
   model, clipped, discovered, reframed and rendered to a playable 1080x1920 MP4
   that passes post-render QC.
4. Lifecycle - deleting the project physically removes the project folder, the
   imported media and the render.

Exit code 0 only when every check passes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = Path(os.environ.get("NOCLIP_ACCEPTANCE_PACKAGE",
                              ROOT / "LATEST_APPLICATION")).resolve()
FORBIDDEN_MODULES = (
    "engine/services/create_video_service.py",
    "engine/services/story_service.py",
    "engine/services/story_director.py",
    "engine/services/visual_system.py",
    "engine/write_service.py",
    "engine/fix_engine.py",
    "engine/fix_tts_timing.py",
    "engine/replace_handler.py",
    "engine/debug_mix.py",
)

PASSED = 0
FAILED: List[str] = []


def check(name: str, ok: Any, detail: str = "") -> bool:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  ok   {name}" + (f"  [{detail}]" if detail else ""), flush=True)
        return True
    FAILED.append(name)
    print(f"  FAIL {name}" + (f"  [{detail}]" if detail else ""), flush=True)
    return False


def section(title: str) -> None:
    print(f"\n{'-' * 70}\n{title}\n{'-' * 70}", flush=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class PackageEngine:
    """Stdio RPC client for the PACKAGED interpreter + PACKAGED engine."""

    def __init__(self, package: Path, workspace: Path):
        python = package / "runtime" / "python" / "python.exe"
        engine = package / "engine" / "engine.py"
        # A deliberately hostile environment: no developer venv, no system
        # Python, no FFmpeg on PATH. Anything the engine still needs must come
        # from the package itself.
        env = {
            "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
            "windir": os.environ.get("windir", r"C:\Windows"),
            "TEMP": os.environ.get("TEMP", tempfile.gettempdir()),
            "TMP": os.environ.get("TMP", tempfile.gettempdir()),
            "USERPROFILE": os.environ.get("USERPROFILE", str(Path.home())),
            "PATH": os.pathsep.join([
                str(package / "runtime" / "bin"),
                str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"),
            ]),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONHOME": str(package / "runtime" / "python"),
            "PYTHONNOUSERSITE": "1",
            # The package must use its own workspace, its own media tools and
            # its own models - never the source tree's.
            "NOCLIP_ROOT": str(package),
            "NOCLIP_DATA_ROOT": str(workspace),
        }
        self.proc = subprocess.Popen(
            [str(python), "-u", str(engine), "--data-root", str(workspace)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(package),
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self._responses: Dict[str, dict] = {}
        self._stderr: List[str] = []
        self._cv = threading.Condition()
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and "event" not in message:
                with self._cv:
                    self._responses[str(message.get("id"))] = message
                    self._cv.notify_all()

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self._stderr.append(line.rstrip())

    def call(self, method: str, params: Optional[dict] = None,
             timeout: float = 120) -> dict:
        request_id = f"pkg-{method}-{time.monotonic_ns()}"
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(
            {"v": 1, "id": request_id, "method": method, "params": params or {}}))
        self.proc.stdin.write("\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        with self._cv:
            while time.monotonic() < deadline:
                if request_id in self._responses:
                    return self._responses.pop(request_id)
                self._cv.wait(0.2)
        raise TimeoutError(f"{method} timed out after {timeout}s")

    def wait_job(self, job: dict, timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        last = job
        while time.monotonic() < deadline:
            last = self.call("jobs.get", {"id": job["id"]}, timeout=30)["result"]["job"]
            if last["status"] in ("completed", "failed", "cancelled"):
                return last
            time.sleep(0.5)
        return last

    def stop(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def stderr_tail(self, count: int = 12) -> str:
        return " | ".join(self._stderr[-count:])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default=str(ROOT / "test_assets" / "golden_test_video.mp4"))
    parser.add_argument("--keep", action="store_true", help="keep the test project")
    args = parser.parse_args()

    print("=== NOCLIP PACKAGED APPLICATION VERIFICATION ===")
    print(f"package: {PACKAGE}")

    section("1  Layout: the package is self-contained")
    exe = PACKAGE / "NoClip.exe"
    engine = PACKAGE / "engine" / "engine.py"
    python = PACKAGE / "runtime" / "python" / "python.exe"
    ffmpeg = PACKAGE / "runtime" / "bin" / "ffmpeg.exe"
    ffprobe = PACKAGE / "runtime" / "bin" / "ffprobe.exe"
    for path in (exe, engine, python, ffmpeg, ffprobe, PACKAGE / "VERSION.txt"):
        check(f"present: {path.relative_to(PACKAGE)}", path.is_file())
    for model in ("stt", "vision"):
        check(f"bundled model folder: {model}",
              (PACKAGE / "workspace" / "models" / model).is_dir())
    if FAILED:
        print("\npackage is incomplete; stopping")
        return 1

    built = ROOT / "build" / "windows" / "x64" / "runner" / "Release" / "NoClip.exe"
    check("package EXE matches the fresh Flutter build",
          built.is_file() and sha256(built) == sha256(exe))
    check("package carries VERSION.txt from this build",
          "NoClip.exe SHA256" in (PACKAGE / "VERSION.txt").read_text(
              encoding="utf-8", errors="replace"))

    section("2  No removed video-generation code in the package")
    present = [rel for rel in FORBIDDEN_MODULES if (PACKAGE / rel).exists()]
    check("abandoned modules absent", not present, ", ".join(present))
    services = PACKAGE / "engine" / "services"
    check("services folder holds only the clipping engine",
          services.is_dir() and not any(
              "create_video" in p.name or p.name.startswith("story")
              for p in services.glob("*.py")))

    section("3  Isolation: hostile environment, package-only tools")
    removed: List[str] = []
    for name in ("PYTHONPATH", "PYTHONSTARTUP", "VIRTUAL_ENV", "AI_CLIPPER_PYTHON",
                 "AI_CLIPPER_FFMPEG"):
        if name in os.environ:
            removed.append(name)
            os.environ.pop(name, None)
    check("developer Python variables are not forwarded", True,
          ", ".join(removed) if removed else "none were set")

    workspace = PACKAGE / "workspace"
    client = PackageEngine(PACKAGE, workspace)
    try:
        info = client.call("system.info", timeout=180)
        if not check("packaged engine answered engine.info", info.get("ok") is True,
                     client.stderr_tail()):
            return 1
        result = info["result"]
        data_root = str((result.get("storage") or {}).get("data_root") or "")
        check("engine workspace is the package workspace",
              data_root and Path(data_root).resolve() == workspace.resolve(), data_root)
        check("engine runs on the bundled CPython 3.10",
              str((result.get("os") or {}).get("python") or "").startswith("3.10"),
              str((result.get("os") or {}).get("python")))
        ffmpeg_info = client.call("ffmpeg.check", timeout=180)["result"]
        resolved = str((ffmpeg_info.get("ffmpeg") or {}).get("path") or "")
        check("FFmpeg resolves inside the package",
              resolved and Path(resolved).resolve().is_relative_to(PACKAGE.resolve()),
              resolved or str(ffmpeg_info)[:120])
        resolved_probe = str((ffmpeg_info.get("ffprobe") or {}).get("path") or "")
        check("FFprobe resolves inside the package",
              resolved_probe and Path(resolved_probe).resolve().is_relative_to(PACKAGE.resolve()),
              resolved_probe or "missing")
        required_filters = (
            "trim", "atrim", "setpts", "asetpts", "concat", "null", "anull",
            "ass", "drawtext", "scale", "setsar", "split", "overlay", "gblur",
            "colorlevels", "hue", "highpass", "afftdn", "loudnorm", "aresample",
            "volume", "anullsrc", "blackdetect", "crop", "transpose", "pad",
        )
        available: set[str] = set()
        if resolved:
            listing = subprocess.run(
                [resolved, "-hide_banner", "-filters"],
                capture_output=True, text=True, timeout=120,
            )
            for line in (listing.stdout or "").splitlines():
                fields = line.split()
                if len(fields) >= 2 and fields[0] in ("T.", "..", "TS", ".S"):
                    available.add(fields[1])
        missing = [name for name in required_filters if name not in available]
        check("FFmpeg carries every filter the pipeline uses", not missing,
              ", ".join(missing) if missing else f"{len(required_filters)} filters")
        stt = client.call("stt.info", timeout=180)["result"]
        models_dir = str(stt.get("models_dir") or "")
        names = {str(m.get("name")) for m in stt.get("downloaded_models") or []}
        check("bundled speech model is visible to the packaged engine",
              stt.get("import_ok") is True
              and any("faster-whisper-small" in name for name in names)
              and models_dir and Path(models_dir).resolve().is_relative_to(PACKAGE.resolve()),
              f"{models_dir} models={sorted(names)[:4]}")
        vision = client.call("vision.info", timeout=180)["result"]
        model_path = str(vision.get("model_path") or "")
        check("bundled face model is present and hash-verified",
              vision.get("import_ok") is True and vision.get("model_present") is True
              and vision.get("sha256_verified") is True
              and model_path and Path(model_path).resolve().is_relative_to(PACKAGE.resolve()),
              model_path)

        section("4  Function: a real clip from a real video")
        # Resolve against the caller's cwd: the engine runs with cwd=PACKAGE,
        # so a relative --source would otherwise be looked up inside the
        # package and fail before the real pipeline starts.
        source = Path(args.source).expanduser().resolve()
        if not check("test source exists", source.is_file(), str(source)):
            return 1
        project = client.call("projects.create", {"name": "Package Verify"})["result"]["project"]
        pid = project["id"]
        media = client.call("media.import",
                            {"project_id": pid, "source_path": str(source), "copy": True},
                            timeout=600)["result"]
        check("media imported with video and audio",
              (media.get("video") or {}).get("width", 0) > 0 and media.get("has_audio") is True,
              f"{(media.get('video') or {}).get('width')}x"
              f"{(media.get('video') or {}).get('height')}")

        started = client.call("jobs.start",
                              {"type": "transcribe", "project_id": pid,
                               "options": {"model": "small"}}, timeout=120)
        job = client.wait_job(started["result"]["job"], 1800)
        check("packaged transcription completed", job["status"] == "completed",
              str(job.get("error") or job["status"]))
        transcript = client.call("transcript.get", {"project_id": pid})["result"]["transcript"]
        words = sum(len(s.get("words") or []) for s in transcript.get("segments") or [])
        check("transcript has timed words", words > 20, f"{words} words")

        started = client.call("jobs.start",
                              {"type": "discover", "project_id": pid,
                               "options": {"scorer": "heuristic"}}, timeout=120)
        job = client.wait_job(started["result"]["job"], 900)
        check("packaged clip discovery completed", job["status"] == "completed",
              str(job.get("error") or job["status"]))
        doc = client.call("clips.get", {"project_id": pid})["result"]["clips"]
        kept = [c for c in doc.get("candidates") or [] if c.get("kept")]
        check("clips discovered", bool(kept), f"{len(kept)} kept")
        if not kept:
            return 1

        target = kept[0]["id"]
        client.call("clips.update", {"project_id": pid,
                                     "updates": [{"id": target, "selected": True}]})
        started = client.call("render.start",
                              {"project_id": pid, "clip_id": target,
                               "options": {"captions": True, "caption_preset": "clean",
                                           "reframe": "auto"}}, timeout=120)
        job = client.wait_job(started["result"]["job"], 1800)
        check("packaged render completed", job["status"] == "completed",
              str(job.get("error") or job["status"]))
        if job["status"] != "completed":
            return 1

        renders = client.call("renders.list", {"project_id": pid})["result"]["renders"]
        check("one render listed", len(renders) == 1, str(len(renders)))
        meta = client.call("render.get", {"project_id": pid,
                                          "render_id": renders[0]["id"]})["result"]["render"]
        out = Path(meta["output"]["path"])
        check("render written inside the package workspace",
              out.is_file() and out.resolve().is_relative_to(PACKAGE.resolve()), str(out))
        probe = subprocess.run(
            [str(ffprobe), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,codec_name",
             "-show_entries", "format=duration,size", "-of", "json", str(out)],
            capture_output=True, text=True, timeout=180)
        data = json.loads(probe.stdout or "{}")
        stream = (data.get("streams") or [{}])[0]
        check("output is 1080x1920 portrait",
              stream.get("width") == 1080 and stream.get("height") == 1920,
              f"{stream.get('width')}x{stream.get('height')} {stream.get('codec_name')}")
        check("output has real size and duration",
              float((data.get("format") or {}).get("duration") or 0) > 3.0
              and int((data.get("format") or {}).get("size") or 0) > 200000,
              f"{(data.get('format') or {}).get('duration')}s "
              f"{(data.get('format') or {}).get('size')}B")
        audio = subprocess.run(
            [str(ffprobe), "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name,channels", "-of", "json", str(out)],
            capture_output=True, text=True, timeout=180)
        a_stream = ((json.loads(audio.stdout or "{}").get("streams")) or [{}])[0]
        check("output has an audio track", bool(a_stream.get("codec_name")),
              json.dumps(a_stream))
        check("post-render QC passed on the package",
              bool((meta.get("qc") or {}).get("passed")),
              str((meta.get("qc") or {}).get("summary"))[:120])
        if args.keep:
            keep_dir = ROOT / ".e2e" / "package"
            keep_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out, keep_dir / "package_render.mp4")
            print(f"  ... kept {keep_dir / 'package_render.mp4'}")

        section("5  Lifecycle: deletion removes every generated file")
        project_dir = workspace / "projects" / pid
        sources_dir = workspace / "sources" / pid
        output_dir = workspace / "output" / pid
        client.call("projects.delete", {"id": pid}, timeout=120)
        check("project folder removed", not project_dir.exists(), str(project_dir))
        check("imported media removed", not sources_dir.exists(), str(sources_dir))
        check("rendered output removed", not output_dir.exists(), str(output_dir))
        check("the user's original video is untouched", source.is_file())
        remaining = client.call("projects.list")["result"]["projects"]
        check("project no longer listed", not any(p["id"] == pid for p in remaining))
    finally:
        client.stop()

    print("\n" + "=" * 70)
    print(f"RESULT: {PASSED} passed, {len(FAILED)} failed")
    for name in FAILED:
        print(f"  FAILED  {name}")
    print("=" * 70)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
