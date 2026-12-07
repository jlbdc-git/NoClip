#!/usr/bin/env python3
"""Phase 4 render end-to-end test.

Generates a real LANDSCAPE source video, imports it, injects a transcript
with per-word timings, then runs the real render.start job through the real
engine subprocess (real FFmpeg, real libass captions, real QC).

Assertions are made against the actual output file on disk - the pixel
dimensions, the burned-in caption (compared frame-by-frame against a
caption-free render), and the QC verdict. Nothing is mocked.

Run:  python engine/tests/render_e2e_test.py
Exit: 0 on success, 1 on any failure.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from smoke_test import EngineClient, check, FAILURES  # noqa: E402
import smoke_test  # noqa: E402

SOURCE_DURATION = 12
CLIP_START = 2.0
CLIP_END = 10.0

WORDS = [
    "Today", "we", "measure", "one", "thing", "that", "actually", "matters",
    "Everything", "else", "is", "just", "noise", "in", "your", "dashboard",
    "Start", "small", "and", "let", "the", "numbers", "change", "your", "mind",
]


def make_source(path: str) -> bool:
    """A real 1280x720 landscape clip with a moving element and tone audio."""
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i",
             f"testsrc=duration={SOURCE_DURATION}:size=1280x720:rate=25",
             "-f", "lavfi", "-i", f"sine=frequency=330:duration={SOURCE_DURATION}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", "-movflags", "+faststart", "-y", path],
            check=True, capture_output=True, timeout=300,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  could not build the synthetic source: {exc}")
        return False


def write_transcript(project_dir: str, project_id: str) -> list:
    """Write transcript.json + project.json with per-word timings."""
    step = (CLIP_END - CLIP_START) / len(WORDS)
    words = [{
        "word": token,
        "start": round(CLIP_START + index * step, 3),
        "end": round(CLIP_START + (index + 1) * step - 0.02, 3),
        "probability": 0.95,
    } for index, token in enumerate(WORDS)]
    segments = [{
        "id": 0, "start": 0.0, "end": float(SOURCE_DURATION),
        "text": " ".join(WORDS), "speaker": None, "words": words,
    }]
    with open(os.path.join(project_dir, "transcript.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema_version": 1, "status": "ready", "language": "en",
                   "duration_s": float(SOURCE_DURATION), "segments": segments}, handle)
    project_path = os.path.join(project_dir, "project.json")
    with open(project_path, "r", encoding="utf-8") as handle:
        project = json.load(handle)
    project["transcript"] = {"status": "ready", "segment_count": 1}
    with open(project_path, "w", encoding="utf-8") as handle:
        json.dump(project, handle)
    return words


def wait_for_job(client: EngineClient, job: dict, timeout: float = 600) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.call("jobs.get", {"id": job["id"]}, timeout=15)["result"]["job"]
        if job["status"] in ("completed", "failed", "cancelled"):
            return job
        time.sleep(0.4)
    return job


def probe_output(path: str) -> dict:
    """ffprobe the rendered file (independent of the engine's own probe)."""
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,duration,nb_frames",
         "-show_entries", "format=duration", "-of", "json", path],
        capture_output=True, text=True, timeout=120,
    )
    return json.loads(proc.stdout or "{}")


def integrated_loudness(path: str) -> float | None:
    """Integrated loudness (LUFS) measured by FFmpeg's EBU R128 filter."""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", path,
         "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace", timeout=300,
    )
    matches = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", proc.stderr or "")
    if not matches:
        return None
    return float(matches[-1])


def frame_signature(path: str, at_s: float) -> bytes:
    """Raw greyscale bytes of a single frame, for caption pixel comparison."""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{at_s}",
         "-i", path, "-frames:v", "1", "-pix_fmt", "gray",
         "-f", "rawvideo", "-"],
        capture_output=True, timeout=180,
    )
    return proc.stdout


def caption_pixel_difference(with_captions: str, without_captions: str,
                             at_s: float) -> int:
    """Count differing pixels between the caption and no-caption renders."""
    left = frame_signature(with_captions, at_s)
    right = frame_signature(without_captions, at_s)
    if not left or not right or len(left) != len(right):
        return -1
    return sum(1 for a, b in zip(left, right) if a != b)


def main() -> int:
    print("=== AI Clipper Phase 4 render end-to-end test ===")
    with tempfile.TemporaryDirectory(prefix="ai-clipper-render-e2e-") as bootstrap:
        stderr_path = os.path.join(bootstrap, "engine-stderr.log")
        client = EngineClient(bootstrap, stderr=open(stderr_path, "w", encoding="utf-8"))
        try:
            client.call("storage.ensure", timeout=20)
            created = client.call("projects.create", {"name": "Render E2E"}, timeout=20)
            check("project created", created.get("ok") is True)
            project = created["result"]["project"]
            project_id = project["id"]

            source = os.path.join(bootstrap, "landscape.mp4")
            check("synthetic landscape source generated", make_source(source))

            imported = client.call("media.import", {
                "project_id": project_id, "source_path": source, "copy": True,
            }, timeout=120)
            check("landscape source imported", imported.get("ok") is True,
                  str(imported.get("error") or ""))
            media_video = imported["result"]["media"].get("video") or {}
            check("source is landscape 1280x720",
                  media_video.get("width") == 1280 and media_video.get("height") == 720,
                  f"{media_video.get('width')}x{media_video.get('height')}")

            words = write_transcript(os.path.join(bootstrap, "projects", project_id),
                                     project_id)
            check("transcript fixture written with word timings", len(words) == len(WORDS))

            # A clip document is needed so render.start can resolve the clip
            # server-side from the stored discovery output.
            clips_dir = os.path.join(bootstrap, "projects", project_id)
            with open(os.path.join(clips_dir, "clips.json"), "w", encoding="utf-8") as handle:
                json.dump({
                    "schema_version": 1, "project_id": project_id,
                    "generated_at": "2026-01-01T00:00:00Z", "scorer": "heuristic",
                    "llm": None, "params": {},
                    "candidates": [{
                        "id": "c001", "start": CLIP_START, "end": CLIP_END,
                        "duration_s": round(CLIP_END - CLIP_START, 2),
                        "score": 91.0, "selected": True, "overridden": False,
                        "note": "", "text": " ".join(WORDS),
                        "text_preview": " ".join(WORDS)[:220],
                    }],
                    "stats": {}, "disclaimer": "Internal ranking - not a virality guarantee",
                }, handle)

            print("\n-- render with burned captions (reframe=face)")
            started = client.call("render.start", {
                "project_id": project_id, "clip_id": "c001",
                "options": {"captions": True, "caption_preset": "clean", "reframe": "face"},
            }, timeout=30)
            check("render.start accepted", started.get("ok") is True,
                  str(started.get("error") or ""))
            job = wait_for_job(client, started["result"]["job"])
            check("render job completed", job["status"] == "completed",
                  f"{job['status']} {job.get('error') or job.get('message') or ''}")
            if job["status"] != "completed":
                print("  engine stderr tail:")
                with open(stderr_path, "r", encoding="utf-8", errors="replace") as handle:
                    print("   " + "".join(handle.readlines()[-15:]).replace("\n", "\n   "))
                return 1

            listing = client.call("renders.list", {"project_id": project_id}, timeout=20)
            renders = listing["result"]["renders"]
            check("renders.list returns exactly one render", len(renders) == 1)
            render_id = renders[0]["id"]
            meta = client.call("render.get", {"project_id": project_id,
                                              "render_id": render_id},
                               timeout=20)["result"]["render"]
            out_path = meta["output"]["path"]
            check("rendered file exists", os.path.isfile(out_path), out_path)

            print("\n-- output inspection (independent ffprobe)")
            probed = probe_output(out_path)
            stream = (probed.get("streams") or [{}])[0]
            check("output really is 1080x1920",
                  stream.get("width") == 1080 and stream.get("height") == 1920,
                  f"{stream.get('width')}x{stream.get('height')}")
            actual_duration = float(probed.get("format", {}).get("duration") or 0)
            expected = CLIP_END - CLIP_START
            check("duration matches the clip window (+/-10%)",
                  abs(actual_duration - expected) <= expected * 0.1,
                  f"{actual_duration:.2f}s vs {expected:.2f}s")
            check("output has real video frames", int(stream.get("nb_frames") or 0) > 0,
                  f"{stream.get('nb_frames')} frames")
            check("QC passed", meta["qc"]["passed"] is True, meta["qc"]["summary"])
            check("QC reports no issues", meta["qc"]["issues"] == [],
                  json.dumps(meta["qc"]["issues"]))

            print("\n-- plan")
            plan = meta["plan"]
            check("plan captured the source geometry",
                  plan["source"]["width"] == 1280 and plan["source"]["height"] == 720,
                  f"{plan['source']['width']}x{plan['source']['height']}")
            # Contract: asking for face reframing must either resolve to a real
            # face track, or fall back for a REASON that is verifiable in this
            # source (no detectable face). testsrc is a colour-bar pattern, so
            # the content/centre fallback is the only honest outcome here.
            resolved = plan["reframe_mode"]
            check("face reframe requested and resolved or documented fallback",
                  resolved in ("face", "content", "center")
                  and (resolved == "face" or plan["track_points"] >= 1),
                  f"requested=face resolved={resolved} "
                  f"track_points={plan['track_points']} "
                  f"(testsrc has no faces; vision fallback chain = face -> content -> center)")
            check("crop filter is 9:16 derived from the source height",
                  plan["crop"]["crop_width"] == 404 and plan["crop"]["crop_height"] == 720,
                  f"crop {plan['crop']['crop_width']}x{plan['crop']['crop_height']}")
            check("crop filter is a real crop= expression",
                  plan["crop"]["filter"].startswith("crop=404:720:"),
                  plan["crop"]["filter"][:60])
            check("caption preset recorded", plan["captions"]["preset"] == "clean")
            check("caption events were generated", plan["captions"]["events"] > 0,
                  f"{plan['captions']['events']} events")
            check("clip window recorded in the render meta",
                  meta["clip"]["duration_s"] == expected
                  and meta["clip_id"] == "c001")

            print("\n-- captions are genuinely burned in")
            # Render the same window again with captions OFF and compare a
            # frame: identical pixels would mean the ASS was never applied.
            plain_started = client.call("render.start", {
                "project_id": project_id, "clip_id": "c001",
                "options": {"captions": False, "reframe": "face"},
            }, timeout=30)
            plain_job = wait_for_job(client, plain_started["result"]["job"])
            check("caption-free control render completed",
                  plain_job["status"] == "completed",
                  f"{plain_job['status']} {plain_job.get('error') or ''}")
            # renders.list is newest-first, so [0] is the caption-free render.
            plain_id = client.call("renders.list", {"project_id": project_id},
                                   timeout=20)["result"]["renders"][0]["id"]
            plain_meta = client.call("render.get", {
                "project_id": project_id, "render_id": plain_id})["result"]["render"]
            plain_path = plain_meta["output"]["path"]
            check("caption-free render has no ASS events",
                  plain_meta["plan"]["captions"]["events"] == 0)
            differing = caption_pixel_difference(out_path, plain_path, at_s=3.0)
            check("caption frame differs from the caption-free frame",
                  differing > 500, f"{differing} differing pixels")

            print("\n-- audio treatment is real")
            check("plan records the audio mode", plan.get("audio_mode") == "clean",
                  str(plan.get("audio_mode")))
            loudness = integrated_loudness(out_path)
            check("clean mode normalises loudness near -14 LUFS",
                  loudness is not None and abs(loudness + 14.0) <= 3.0,
                  f"{loudness} LUFS" if loudness is not None else "unmeasurable")
            bad_audio = client.call("render.start", {
                "project_id": project_id, "clip_id": "c001",
                "options": {"audio_mode": "magic"},
            }, timeout=30)
            check("unknown audio mode rejected",
                  bad_audio.get("ok") is False
                  and bad_audio["error"]["code"] == "INVALID_PARAMS",
                  str(bad_audio.get("error") or ""))

            print("\n-- caption presets and options validation")
            bold = client.call("render.start", {
                "project_id": project_id, "clip_id": "c001",
                "options": {"captions": True, "caption_preset": "bold", "reframe": "center"},
            }, timeout=30)
            bold_job = wait_for_job(client, bold["result"]["job"])
            check("bold preset renders", bold_job["status"] == "completed",
                  f"{bold_job['status']} {bold_job.get('error') or ''}")
            bold_id = client.call("renders.list", {"project_id": project_id},
                                  timeout=20)["result"]["renders"][0]["id"]
            bold_meta = client.call("render.get", {
                "project_id": project_id, "render_id": bold_id})["result"]["render"]
            check("bold preset recorded and rendered",
                  bold_meta["plan"]["captions"]["preset"] == "bold"
                  and bold_meta["qc"]["passed"] is True,
                  bold_meta["qc"]["summary"])
            # The editor offers karaoke; it must render as karaoke, not be
            # silently downgraded to "clean".
            karaoke = client.call("render.start", {
                "project_id": project_id, "clip_id": "c001",
                "options": {"captions": True, "caption_preset": "karaoke",
                            "reframe": "center"},
            }, timeout=30)
            karaoke_job = wait_for_job(client, karaoke["result"]["job"])
            check("karaoke preset renders", karaoke_job["status"] == "completed",
                  f"{karaoke_job['status']} {karaoke_job.get('error') or ''}")
            karaoke_id = client.call("renders.list", {"project_id": project_id},
                                     timeout=20)["result"]["renders"][0]["id"]
            karaoke_meta = client.call("render.get", {
                "project_id": project_id, "render_id": karaoke_id})["result"]["render"]
            check("karaoke preset is not silently downgraded",
                  karaoke_meta["plan"]["captions"]["preset"] == "karaoke"
                  and karaoke_meta["qc"]["passed"] is True,
                  f"preset={karaoke_meta['plan']['captions']['preset']} "
                  f"qc={karaoke_meta['qc']['summary']}")
            karaoke_diff = caption_pixel_difference(
                karaoke_meta["output"]["path"], bold_meta["output"]["path"], at_s=3.0)
            check("karaoke styling is visually distinct from bold",
                  karaoke_diff > 200, f"{karaoke_diff} differing pixels")

            bad_reframe = client.call("render.start", {
                "project_id": project_id, "clip_id": "c001",
                "options": {"reframe": "spiral"},
            }, timeout=30)
            check("unknown reframe mode rejected",
                  bad_reframe.get("ok") is False
                  and bad_reframe["error"]["code"] == "INVALID_PARAMS",
                  str(bad_reframe.get("error") or ""))

            print("\n-- shutdown")
            exit_code = client.close()
            check("graceful shutdown exits 0", exit_code == 0, f"exit={exit_code}")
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