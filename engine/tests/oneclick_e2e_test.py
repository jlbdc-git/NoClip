#!/usr/bin/env python3
"""The full ONE-CLICK product workflow, end to end, with real speech.

This is the test the product promise actually depends on:

    real spoken video -> oneclick.start -> real Whisper transcript ->
    real clip discovery -> real 9:16 render with captions -> real QC ->
    review hub -> approve -> process a SECOND video without touching the first.

Speech is synthesised locally with Windows SAPI (no network, no paid service),
so the transcript, the clip boundaries and the renders are produced by the
real pipeline rather than by a fixture.

The Whisper model is cached under the workspace after the first run. The test
uses `tiny` to keep CPU time reasonable; it SKIPS (exit 77) when faster-whisper
or SAPI are unavailable.

Run:  python engine/tests/oneclick_e2e_test.py
Exit: 0 on success, 1 on any failure, 77 when the environment cannot run it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from smoke_test import (  # noqa: E402
    EngineClient, check, fetch_public_domain_face, FAILURES,
)
import smoke_test  # noqa: E402

MAX_CLIPS = 2
STT_MODEL = os.environ.get("AI_CLIPPER_E2E_STT_MODEL", "tiny")

#: Long enough that clip discovery has real material to work with, with clear
#: sentence boundaries and a couple of distinct topics.
SCRIPT_TEXT = (
    "Most people never finish the video they started. "
    "They record for hours and then stare at a timeline full of noise. "
    "The problem is not effort, it is that they never choose the one moment worth keeping. "
    "Here is the method that changed how I work. "
    "First, record one honest attempt instead of ten polished rehearsals. "
    "Second, cut everything that does not move the story forward. "
    "Third, keep only the clip that makes a stranger stop scrolling. "
    "That last step is the whole trick, because attention is the only currency that matters. "
    "If you do this every week, you end up with fifty clips instead of fifty unfinished projects. "
    "Start today, measure weekly, and let the numbers change your mind for good."
)


def synthesise_speech(text: str, out_path: str) -> bool:
    """Real speech via Windows SAPI (local, offline)."""
    escaped = text.replace("'", "''")
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = 0; "
        f"$s.SetOutputToWaveFile('{out_path}'); "
        f"$s.Speak('{escaped}'); "
        "$s.Dispose();"
    )
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=300,
        )
        return completed.returncode == 0 and os.path.isfile(out_path) \
            and os.path.getsize(out_path) > 100_000
    except Exception as exc:  # noqa: BLE001
        print(f"  speech synthesis unavailable: {exc}")
        return False


def audio_duration(path: str) -> float:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=60,
        )
        return float(proc.stdout.strip() or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def make_video(face: str | None, speech: str, out_path: str, duration: float) -> bool:
    """Landscape source with the real speech track and (optionally) a face."""
    try:
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i",
            f"color=c=0x2b2f33:size=1280x720:rate=25:duration={duration:.2f}",
        ]
        if face:
            command += ["-loop", "1", "-i", face]
            command += ["-i", speech]
            # The speaker drifts slowly from left to right, so the crop has to
            # follow rather than sit in the middle.
            overlay = (
                "[1:v]scale=360:-1[face];"
                "[0:v][face]overlay="
                "x='60+(t/" f"{max(1.0, duration):.2f})*780':y=180:shortest=1,"
                "format=yuv420p[v]"
            )
            command += ["-filter_complex", overlay, "-map", "[v]", "-map", "2:a"]
        else:
            command += ["-i", speech]
            command += ["-map", "0:v", "-map", "1:a"]
        command += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "128k", "-shortest",
            "-movflags", "+faststart", "-y", out_path,
        ]
        subprocess.run(command, check=True, capture_output=True, timeout=600)
        return os.path.isfile(out_path)
    except Exception as exc:  # noqa: BLE001
        print(f"  could not build the source video: {exc}")
        return False


def wait_pipeline(client: EngineClient, job_id: str, timeout: float = 1800) -> dict:
    """Poll queue.get (autoproduce jobs live in the queue, not jobs.list)."""
    deadline = time.monotonic() + timeout
    last_message = ""
    while time.monotonic() < deadline:
        payload = client.call("queue.get", {"id": job_id}, timeout=20)
        job = payload["result"]["job"]
        message = str(job.get("message") or "")
        if message != last_message:
            print(f"    [{job.get('status')} {float(job.get('progress_pct') or 0):.0f}%] {message}")
            last_message = message
        if job["status"] in ("completed", "failed", "cancelled"):
            return job
        time.sleep(1.0)
    return job


def run_oneclick(client: EngineClient, name: str, source: str, options: dict) -> dict:
    started = client.call("oneclick.start", {
        "name": name,
        "source_path": source,
        "max_clips": MAX_CLIPS,
        "stt_model": STT_MODEL,
        "language": "en",
        **options,
    }, timeout=120)
    if not started.get("ok"):
        return {"error": started.get("error")}
    job = started["result"]["jobs"][0]
    return {"job": job, "project": started["result"]["project"]}


def main() -> int:
    print("=== AI Clipper ONE-CLICK end-to-end test ===")
    try:
        import faster_whisper  # noqa: F401, PLC0415
    except Exception as exc:  # noqa: BLE001
        print(f"  faster-whisper unavailable ({exc}) - skipping")
        return 77

    with tempfile.TemporaryDirectory(prefix="ai-clipper-oneclick-e2e-") as bootstrap:
        speech = os.path.join(bootstrap, "speech.wav")
        if not synthesise_speech(SCRIPT_TEXT, speech):
            print("  no speech available - skipping (environment limitation)")
            return 77
        duration = audio_duration(speech)
        check("real speech track produced", duration > 20.0, f"{duration:.1f}s")

        face = fetch_public_domain_face(bootstrap)
        source = os.path.join(bootstrap, "longform.mp4")
        check("long-form source built with real audio",
              make_video(face, speech, source, duration),
              f"{duration:.1f}s {'with' if face else 'without'} a face")

        stderr_path = os.path.join(bootstrap, "engine-stderr.log")
        client = EngineClient(bootstrap, stderr=open(stderr_path, "w", encoding="utf-8"))
        try:
            client.call("storage.ensure", timeout=30)

            print("\n-- video A: one click, no other input")
            first = run_oneclick(client, "Video A", source, {
                "captions": True, "caption_preset": "clean",
                "reframe": "face", "scorer": "heuristic",
                "min_duration_s": 8, "max_duration_s": 40,
            })
            check("oneclick.start accepted video A", "job" in first,
                  str(first.get("error") or ""))
            job_a = wait_pipeline(client, first["job"]["id"])
            check("pipeline A completed", job_a["status"] == "completed",
                  f"{job_a['status']} {job_a.get('error') or ''}")
            result_a = job_a.get("result") or {}
            check("transcription stage completed",
                  (result_a.get("stages") or {}).get("transcribe") == "completed")
            check("discovery stage completed",
                  (result_a.get("stages") or {}).get("discover") == "completed")
            clips_found = int(result_a.get("clips_found") or 0)
            check("real clips were discovered", clips_found >= 1, f"{clips_found} candidates")
            rendered = result_a.get("rendered") or []
            check("clips were rendered", len(rendered) >= 1, f"{len(rendered)} rendered")
            check("one-click picked sensible clip count",
                  len(rendered) <= MAX_CLIPS, f"{len(rendered)} <= {MAX_CLIPS}")
            check("no clip render failed", (result_a.get("failed") or []) == [],
                  json.dumps(result_a.get("failed") or []))

            project_a = first["project"]["id"]
            renders_a = client.call("renders.list", {"project_id": project_a},
                                    timeout=30)["result"]["renders"]
            check("renders are recorded for review",
                  len(renders_a) >= len(rendered), f"{len(renders_a)} records")
            for record in renders_a[:len(rendered)]:
                meta = client.call("render.get", {
                    "project_id": project_a, "render_id": record["id"],
                }, timeout=30)["result"]["render"]
                check(f"render {record['id']} passed QC",
                      meta["qc"]["passed"] is True, meta["qc"]["summary"])
                check(f"render {record['id']} is real 1080x1920",
                      meta["output"]["width"] == 1080
                      and meta["output"]["height"] == 1920,
                      f"{meta['output'].get('width')}x{meta['output'].get('height')}")
                check(f"render {record['id']} contains a face or documented fallback",
                      meta["plan"]["reframe_mode"] in ("face", "content", "center"),
                      meta["plan"]["reframe_mode"])

            print("\n-- review center + approval")
            hub = client.call("reviewhub.list", {}, timeout=60)["result"]["items"]
            mine = [item for item in hub if item.get("project_id") == project_a]
            check("review hub lists the new clips", len(mine) >= 1, f"{len(mine)} items")
            if mine:
                render_id = str(mine[0].get("id") or "")
                check("hub item carries the real render id", bool(render_id), render_id)
                decide = client.call("reviewhub.decide", {
                    "render_id": render_id, "decision": "approved",
                    "reviewer": "e2e", "note": "looks good",
                }, timeout=60)
                check("approving a clip succeeds", decide.get("ok") is True,
                      str(decide.get("error") or ""))
                hub_after = client.call("reviewhub.list", {}, timeout=60)["result"]["items"]
                approved = [i for i in hub_after if str(i.get("id")) == render_id]
                check("approval is persisted on the hub item",
                      bool(approved) and approved[0].get("hub_status") == "approved",
                      str(approved[0].get("hub_status")) if approved else "missing")

            print("\n-- video B: start another, video A must survive")
            second = run_oneclick(client, "Video B", source, {
                "captions": True, "caption_preset": "bold",
                "reframe": "face", "scorer": "heuristic",
                "min_duration_s": 8, "max_duration_s": 40,
            })
            check("oneclick.start accepted video B", "job" in second,
                  str(second.get("error") or ""))
            job_b = wait_pipeline(client, second["job"]["id"])
            check("pipeline B completed", job_b["status"] == "completed",
                  f"{job_b['status']} {job_b.get('error') or ''}")
            project_b = second["project"]["id"]
            check("video B is a separate project", project_b != project_a,
                  f"{project_a} vs {project_b}")
            renders_a_after = client.call("renders.list", {"project_id": project_a},
                                          timeout=30)["result"]["renders"]
            check("video A renders still exist after video B",
                  len(renders_a_after) == len(renders_a),
                  f"{len(renders_a_after)} vs {len(renders_a)}")
            check("video A renders were not overwritten",
                  all(os.path.isfile(str((r.get("output") or {}).get("path") or ""))
                      for r in renders_a_after))
            renders_b = client.call("renders.list", {"project_id": project_b},
                                    timeout=30)["result"]["renders"]
            check("video B produced its own renders", len(renders_b) >= 1,
                  f"{len(renders_b)} renders")

            print("\n-- timing / throughput (measured, not estimated)")
            for job, label in ((job_a, "A"), (job_b, "B")):
                work = job.get("work_s")
                media = job.get("media_s")
                speed = job.get("speed_x")
                check(f"pipeline {label} reports measured work time",
                      isinstance(work, (int, float)) and work > 0, f"work={work}s")
                if isinstance(media, (int, float)) and media and isinstance(work, (int, float)):
                    print(f"    pipeline {label}: media={media:.1f}s work={work:.1f}s "
                          f"speed={speed}x")

            exit_code = client.close()
            check("graceful shutdown exits 0", exit_code == 0, f"exit={exit_code}")
        finally:
            try:
                if client.proc.poll() is None:
                    client.proc.kill()
                    client.proc.wait(timeout=10)
            except Exception:
                pass
            if smoke_test.FAIL:
                with open(stderr_path, "r", encoding="utf-8", errors="replace") as handle:
                    print("\n  engine stderr tail:\n" + handle.read()[-2000:])

    print(f"\n=== RESULT: {smoke_test.PASS} passed, {smoke_test.FAIL} failed ===")
    if FAILURES:
        print("Failed checks: " + ", ".join(FAILURES))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
