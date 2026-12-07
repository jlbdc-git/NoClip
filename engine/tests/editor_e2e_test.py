#!/usr/bin/env python3
"""EDITOR end-to-end test (Phase 5): build a real cut and render it for real.

The unit tests cover EDL bookkeeping and the smoke test covers the JSON-RPC
surface. This proves the editor produces a genuine, correct video:

    build EDL (add / split / disable / reorder / manual crop / overlay / gain)
    -> REAL ffmpeg render of every enabled segment
    -> real concat join
    -> independent verification with ffprobe + per-pixel frame comparison
       + audio RMS measurement
    -> the same EDL reloaded by a BRAND NEW engine process (persistence)

The comparison render ("control") is the same cut with the overlay removed and
the gain restored, so any frame difference is caused by the overlay alone and
any audio difference is caused by the gain alone.

Nothing is mocked: real engine subprocess, real FFmpeg, real pixels, real audio.

Run:  python engine/tests/editor_e2e_test.py
Exit: 0 on success, 1 on any failure.
"""
from __future__ import annotations

import array
import json
import math
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from smoke_test import EngineClient, check, FAILURES  # noqa: E402
import smoke_test  # noqa: E402

SOURCE_S = 20
SEG_A = (0.0, 3.0)        # enabled, manual crop, -12 dB, text overlay
SEG_B = (8.0, 12.0)       # split at 10s; the 8-10s half stays, 10-12s disabled
OVERLAY_TEXT = "EDITOR E2E"
GAIN_DB = -12.0


# --------------------------------------------------------------- media build
def build_source(mp4: str) -> bool:
    """A landscape 1280x720 clip with a steady tone, so audio RMS is stable."""
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", f"testsrc=duration={SOURCE_S}:size=1280x720:rate=15",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={SOURCE_S}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", "-movflags", "+faststart", "-y", mp4],
            check=True, capture_output=True, timeout=300)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  could not build the source: {exc}")
        return False


def write_transcript(project_dir: str, duration: float) -> None:
    """A deterministic transcript over the whole source (editor inputs only)."""
    words = []
    start = 0.0
    while start < duration - 0.5:
        words.append({"word": "measured", "start": round(start, 3),
                      "end": round(start + 0.45, 3), "probability": 0.95})
        start += 0.9
    with open(os.path.join(project_dir, "transcript.json"), "w",
              encoding="utf-8") as handle:
        json.dump({"schema_version": 1, "status": "ready", "language": "en",
                   "duration_s": duration,
                   "segments": [{"id": 0, "start": 0.0, "end": duration,
                                 "text": "measured", "speaker": None,
                                 "words": words}]}, handle)
    project_json = os.path.join(project_dir, "project.json")
    with open(project_json, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    data["transcript"] = {"status": "ready", "segment_count": 1}
    with open(project_json, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


# ------------------------------------------------------------- measurement
def probe(path: str) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,width,height", "-show_entries", "format=duration",
         "-of", "json", path],
        capture_output=True, text=True, timeout=180)
    return json.loads(result.stdout or "{}")


def frame_at(path: str, at_s: float, png: str) -> bool:
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-ss", f"{at_s:.3f}", "-i", path, "-frames:v", "1", png],
            check=True, capture_output=True, timeout=180)
        return os.path.isfile(png) and os.path.getsize(png) > 0
    except Exception as exc:  # noqa: BLE001
        print(f"  frame grab failed at {at_s}s: {exc}")
        return False


def pixel_diff(a_png: str, b_png: str, threshold: int = 40) -> dict:
    """Compare two frames: how many pixels differ and where they sit."""
    import cv2  # noqa: PLC0415  (optional dep, imported only when needed)
    import numpy as np  # noqa: PLC0415

    a = cv2.imread(a_png, cv2.IMREAD_COLOR)
    b = cv2.imread(b_png, cv2.IMREAD_COLOR)
    if a is None or b is None or a.shape != b.shape:
        return {"pixels": 0, "rows": [], "frame_height": 0}
    diff = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
    mask = diff > threshold
    rows = np.where(mask.any(axis=1))[0]
    return {
        "pixels": int(mask.sum()),
        "rows": [int(rows.min()), int(rows.max())] if rows.size else [],
        "frame_height": int(a.shape[0]),
    }


def rms_dbfs(path: str, start: float, length: float) -> float | None:
    """RMS of a window of the file's audio, in dBFS (via a real decode)."""
    wav = path + f".{int(start * 100)}.wav"
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
             "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", path,
             "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", wav],
            check=True, capture_output=True, timeout=180)
        with open(wav, "rb") as handle:
            raw = handle.read()
    except Exception as exc:  # noqa: BLE001
        print(f"  audio decode failed: {exc}")
        return None
    finally:
        if os.path.isfile(wav):
            os.unlink(wav)
    if not raw:
        return None
    samples = array.array("h")
    samples.frombytes(raw[:len(raw) - (len(raw) % 2)])
    if not samples:
        return None
    rms = math.sqrt(sum(float(s) * s for s in samples) / len(samples))
    if rms <= 0:
        return None
    return 20.0 * math.log10(rms / 32768.0)


def wait_job(client: EngineClient, job: dict, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    last = job
    while time.monotonic() < deadline:
        last = client.call("jobs.get", {"id": job["id"]}, timeout=15)["result"]["job"]
        if last["status"] in ("completed", "failed", "cancelled"):
            return last
        time.sleep(0.5)
    return last


# ------------------------------------------------------------------- flow
def make_edl(client: EngineClient, pid: str) -> None:
    """Create the cut: two windows, one split, one half disabled, plus the
    manual crop, caption preset, gain and text overlay on the first window."""
    client.call("edit.apply", {"project_id": pid, "operations": [
        {"op": "add", "args": {"clip_id": "a", "start": SEG_A[0], "end": SEG_A[1]}},
        {"op": "add", "args": {"clip_id": "b", "start": SEG_B[0], "end": SEG_B[1]}},
    ]}, timeout=30)
    client.call("edit.apply", {"project_id": pid, "operations": [
        {"op": "split", "args": {"segment_id": "s002", "at": 10.0}},
    ]}, timeout=30)
    client.call("edit.apply", {"project_id": pid, "operations": [
        {"op": "enabled", "args": {"segment_id": "s003", "enabled": False}},
        {"op": "crop", "args": {"segment_id": "s001", "mode": "manual",
                                "x_norm": 0.25, "zoom": 1.6}},
        {"op": "captions", "args": {"segment_id": "s001", "enabled": True,
                                    "preset": "clean"}},
        {"op": "gain", "args": {"segment_id": "s001", "gain_db": GAIN_DB}},
        {"op": "overlay_add", "args": {"segment_id": "s001", "overlay": {
            "text": OVERLAY_TEXT, "x": 120, "y": 180, "size": 72,
            "color": "white"}}},
    ]}, timeout=30)


def render_cut(client: EngineClient, pid: str) -> tuple[bool, str]:
    """Render the current EDL for real. Returns (ok, joined_path)."""
    started = client.call("edit.render.start", {"project_id": pid}, timeout=30)
    if started.get("ok") is not True:
        return False, str(started.get("error") or {})
    job = wait_job(client, started["result"]["job"], 900)
    if job["status"] != "completed":
        print(f"  render job {job['status']}: {job.get('error') or job.get('message')}")
        return False, ""
    renders = client.call("renders.list", {"project_id": pid},
                          timeout=30)["result"]["renders"]
    editors = [r for r in renders if r.get("origin") == "editor"]
    if not editors:
        return False, ""
    meta = client.call("render.get", {"project_id": pid,
                                      "render_id": editors[0]["id"]},
                       timeout=30)["result"]["render"]
    return True, meta.get("output", {}).get("path", "")


def main() -> int:
    print("=== AI Clipper EDITOR e2e test (real edit -> render -> verify) ===")
    with tempfile.TemporaryDirectory(prefix="ai-clipper-editor-") as bootstrap:
        client = EngineClient(bootstrap)
        try:
            client.call("storage.ensure", timeout=20)

            print("\n-- stage 1: real landscape source + import")
            source = os.path.join(bootstrap, "editor-src.mp4")
            check("editor source built", build_source(source))
            project = client.call("projects.create", {"name": "Editor E2E"},
                                  timeout=20)["result"]["project"]
            pid = project["id"]
            imported = client.call("media.import", {
                "project_id": pid, "source_path": source, "copy": True}, timeout=180)
            media = imported["result"]["media"]
            check("imported landscape source with audio",
                  (media.get("video") or {}).get("width") == 1280
                  and media.get("has_audio") is True,
                  f"{(media.get('video') or {}).get('width')}x"
                  f"{(media.get('video') or {}).get('height')}")
            write_transcript(os.path.join(bootstrap, "projects", pid),
                             float(media.get("duration_s") or SOURCE_S))

            print("\n-- stage 2: build the EDL (add / split / disable / crop /"
                  " overlay / gain)")
            built = client.call("edit.get", {"project_id": pid},
                                timeout=30)["result"]["edl"]
            check("edit starts empty", built["segments"] == [])
            make_edl(client, pid)
            ok, joined = render_cut(client, pid)
            check("edit render job produced a file", ok and os.path.isfile(joined),
                  os.path.basename(joined or ""))

            print("\n-- stage 3: the cut is exactly what was asked for")
            edl = client.call("edit.get", {"project_id": pid},
                              timeout=30)["result"]["edl"]
            check("three segments, one disabled",
                  edl["segment_count"] == 3 and edl["enabled_count"] == 2
                  and edl["total_duration_s"] == 5.0,
                  f"{edl['enabled_count']}/{edl['segment_count']} enabled, "
                  f"{edl['total_duration_s']}s")
            kept = next(s for s in edl["segments"] if s["enabled"])
            check("manual crop, gain and overlay persisted",
                  kept["crop"] == {"mode": "manual", "x_norm": 0.25, "zoom": 1.6}
                  and kept["audio_gain_db"] == GAIN_DB
                  and kept["overlays"][0]["text"] == OVERLAY_TEXT
                  and kept["overlays"][0]["y"] == 180,
                  str(kept["overlays"]))

            print("\n-- stage 4: the joined file is real video")
            info = probe(joined)
            video = next((s for s in info.get("streams", [])
                          if s.get("codec_type") == "video"), {})
            audio = [s for s in info.get("streams", [])
                     if s.get("codec_type") == "audio"]
            check("joined output is genuinely 1080x1920",
                  video.get("width") == 1080 and video.get("height") == 1920,
                  f"{video.get('width')}x{video.get('height')}")
            check("joined output still carries audio", len(audio) == 1,
                  f"{len(audio)} audio stream(s)")
            duration = float(info.get("format", {}).get("duration") or 0)
            check("joined duration equals the enabled segments (3s + 2s)",
                  abs(duration - 5.0) <= 0.5, f"{duration:.2f}s")

            print("\n-- stage 4b: the review preview is a real extracted frame")
            thumb = client.call("media.thumbnail",
                                {"path": joined, "at_s": 1.5, "width": 360},
                                timeout=180)
            thumb_path = (thumb.get("result", {}).get("thumbnail") or {}).get("path", "")
            check("media.thumbnail extracted a JPEG preview frame",
                  thumb.get("ok") is True and os.path.isfile(thumb_path)
                  and os.path.getsize(thumb_path) > 500,
                  f"{os.path.basename(thumb_path)} "
                  f"{os.path.getsize(thumb_path) if thumb_path else 0} B")
            outside = client.call("media.thumbnail",
                                  {"path": os.path.abspath(__file__), "at_s": 0},
                                  timeout=30)
            check("media.thumbnail refuses paths outside the workspace",
                  outside.get("ok") is False
                  and outside["error"]["code"] == "INVALID_PARAMS",
                  str(outside.get("error") or {}))

            print("\n-- stage 5: control render (same cut, no overlay, no gain)")
            client.call("edit.apply", {"project_id": pid, "operations": [
                {"op": "overlay_remove", "args": {"segment_id": "s001", "index": 0}},
                {"op": "gain", "args": {"segment_id": "s001", "gain_db": 0.0}},
            ]}, timeout=30)
            control_edl = client.call("edit.get", {"project_id": pid},
                                      timeout=30)["result"]["edl"]
            check("removing the overlay changed the cut, not its length",
                  control_edl["total_duration_s"] == 5.0)
            ok2, control = render_cut(client, pid)
            check("control render produced a file", ok2 and os.path.isfile(control),
                  os.path.basename(control or ""))

            print("\n-- stage 6: the overlay is really burned into the pixels")
            at = 1.5  # inside the overlay segment, well before the second cut
            got_a = frame_at(joined, at, os.path.join(bootstrap, "a.png"))
            got_b = frame_at(control, at, os.path.join(bootstrap, "b.png"))
            check("frames extracted from both renders", got_a and got_b)
            if got_a and got_b:
                diff = pixel_diff(os.path.join(bootstrap, "a.png"),
                                  os.path.join(bootstrap, "b.png"))
                check("overlay changes thousands of pixels",
                      diff["pixels"] > 5000, f"{diff['pixels']} differing pixels")
                rows = diff["rows"]
                check("the difference is confined to the overlay band",
                      bool(rows) and rows[0] < diff["frame_height"] * 0.30
                      and rows[1] < diff["frame_height"] * 0.45,
                      f"rows {rows} of {diff['frame_height']}")

            print("\n-- stage 7: the -12 dB gain is really in the audio")
            loud = rms_dbfs(joined, 0.0, 2.5)
            quiet = rms_dbfs(control, 0.0, 2.5)
            check("both files decoded audio for the measurement",
                  loud is not None and quiet is not None,
                  f"{loud if loud is None else round(loud, 2)} / "
                  f"{quiet if quiet is None else round(quiet, 2)} dBFS")
            if loud is not None and quiet is not None:
                delta = loud - quiet
                check("gain applied to the audio (about -12 dB)",
                      abs(delta - GAIN_DB) <= 1.5, f"{delta:+.2f} dB measured")

            print("\n-- stage 8: review is recorded and honest")
            client.call("review.decide", {"project_id": pid,
                                          "decision": "approved",
                                          "reviewer": "e2e",
                                          "note": "cut looks right"}, timeout=30)
            review = client.call("review.get", {"project_id": pid},
                                 timeout=30)["result"]["review"]
            check("approval recorded with reviewer and note",
                  review["status"] == "approved" and review["decided_by"] == "e2e"
                  and review["history"][-1]["note"] == "cut looks right")
            check("compliance is still honestly not evaluated",
                  review["compliance"]["status"] == "not_evaluated")
            check("an approved edit still cannot publish yet",
                  bool(review["render_blockers"]))

            print("\n-- stage 9: the EDL survives an engine restart")
            code = client.close()
            check("engine shut down cleanly", code == 0, f"exit={code}")
            client = EngineClient(bootstrap)
            reloaded = client.call("edit.get", {"project_id": pid},
                                   timeout=30)["result"]["edl"]
            check("segments reloaded from disk unchanged",
                  [s["id"] for s in reloaded["segments"]]
                  == ["s001", "s002", "s003"]
                  and reloaded["total_duration_s"] == 5.0,
                  str([(s["id"], s["enabled"]) for s in reloaded["segments"]]))
            check("review verdict survived the restart",
                  reloaded["review"]["status"] == "approved"
                  and reloaded["review"]["decided_by"] == "e2e")
            check("undo history survived the restart",
                  reloaded["can_undo"] is True)

            print("\n-- shutdown")
            code = client.close()
            check("graceful shutdown exits 0", code == 0, f"exit={code}")
        finally:
            try:
                if client.proc.poll() is None:
                    client.proc.kill()
                    client.proc.wait(timeout=10)
            except Exception:
                pass

    print(f"\n=== RESULT: {smoke_test.PASS} passed, {smoke_test.FAIL} failed ===")
    if FAILURES:
        print("Failed checks: " + ", ".join(FAILURES))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())