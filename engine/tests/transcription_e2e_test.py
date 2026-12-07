#!/usr/bin/env python3
"""Phase 2 end-to-end transcription test with REAL speech.

Generates a spoken sentence with Windows SAPI (PowerShell System.Speech),
wraps it in an mp4 with ffmpeg, drives the real engine subprocess through
import -> transcribe (faster-whisper 'tiny' model, downloaded on first run)
-> transcript, and asserts the transcript actually contains the spoken words.

Run:  python engine/tests/transcription_e2e_test.py
Exit: 0 on success. Requires: ffmpeg, internet for the first model download.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import smoke_test  # noqa: E402
from smoke_test import EngineClient, check  # noqa: E402

SENTENCE = (
    "Hello, this is a test of the AI Clipper transcription pipeline. "
    "The quick brown fox jumps over the lazy dog."
)
EXPECTED_WORDS = ("fox", "dog", "transcription")


def generate_speech_wav(out_path: str, text: str | None = None) -> None:
    """Speak `text` (default: SENTENCE) to a wav via Windows SAPI.

    Single quotes are doubled because the text is embedded in a PowerShell
    single-quoted string literal.
    """
    spoken = (text or SENTENCE).replace("'", "''")
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{out_path}'); "
        "$s.Rate = 0; "
        f"$s.Speak('{spoken}'); "
        "$s.Dispose()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        check=True, capture_output=True, timeout=120,
    )


def main() -> int:
    print("=== AI Clipper Phase 2 transcription E2E test (real speech) ===")
    with tempfile.TemporaryDirectory(prefix="ai-clipper-e2e-") as bootstrap:
        wav = os.path.join(bootstrap, "speech.wav")
        mp4 = os.path.join(bootstrap, "speech.mp4")

        print("\n-- generating real speech with Windows SAPI")
        generate_speech_wav(wav)
        check("speech wav generated", os.path.getsize(wav) > 10000,
              f"{os.path.getsize(wav)} bytes")

        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc=duration=15:size=320x240:rate=15",
             "-i", wav,
             "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", "-y", mp4],
            check=True, capture_output=True, timeout=120,
        )
        check("speech mp4 built", os.path.isfile(mp4))

        client = EngineClient(bootstrap)
        try:
            print("\n-- project + import")
            project = client.call("projects.create", {"name": "E2E Speech"},
                                  timeout=15)["result"]["project"]
            imported = client.call("media.import", {
                "project_id": project["id"], "source_path": mp4, "copy": True,
            }, timeout=120)
            media = imported["result"]["media"]
            check("media imported", imported["ok"] is True and media["has_audio"] is True,
                  f"duration={media.get('duration_s')}s")

            print("\n-- transcription (tiny model; downloads on first run)")
            started = client.call("jobs.start", {
                "type": "transcribe", "project_id": project["id"],
                "options": {"model": "tiny"},
            }, timeout=30)
            job = started["result"]["job"]
            check("transcription job started", started["ok"] is True)

            deadline = time.monotonic() + 900
            last_status = None
            while time.monotonic() < deadline:
                job = client.call("jobs.get", {"id": job["id"]}, timeout=15)["result"]["job"]
                if job["status"] != last_status:
                    print(f"    [{job['status']:>9}] {job['progress_pct']:5.1f}%  {job['message']}")
                    last_status = job["status"]
                if job["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(1.5)

            check("transcription completed", job["status"] == "completed",
                  f"status={job['status']} error={job.get('error')}")
            if job["status"] != "completed":
                return 1

            result = job["result"]
            print(
                f"    device={result['device']} compute={result['compute_type']} "
                f"elapsed={result['elapsed_s']}s speed={result.get('speed_x')}x"
            )
            check("result reports segments", result["segments"] > 0)
            check("result reports language", bool(result["language"]))
            check("result reports device", result["device"] in ("cpu", "cuda"))

            print("\n-- transcript content")
            transcript = client.call("transcript.get", {"project_id": project["id"]},
                                     timeout=30)["result"]["transcript"]
            check("transcript status ready", transcript.get("status") == "ready")
            check("transcript has segments", len(transcript.get("segments", [])) > 0)
            text = " ".join(seg["text"] for seg in transcript["segments"]).lower()
            found = [word for word in EXPECTED_WORDS if word in text]
            check("spoken words recognized", len(found) >= 2,
                  f"found {found} in: {text[:160]}…")
            check("word timings present", any(
                seg.get("words") for seg in transcript["segments"]))
            check("model metadata recorded", bool((transcript.get("model") or {}).get("name")))

            project_after = client.call("projects.get", {"id": project["id"]},
                                        timeout=15)["result"]["project"]
            check("project transcript meta ready",
                  (project_after.get("transcript") or {}).get("status") == "ready")

            print("\n-- library")
            library = client.call("media.library", timeout=15)["result"]
            check("library shows the source", any(
                item["project_id"] == project["id"] for item in library["items"]))
        finally:
            try:
                if client.proc.poll() is None:
                    client.close()
            except Exception:
                pass

    print(f"\n=== RESULT: {smoke_test.PASS} passed, {smoke_test.FAIL} failed ===")
    if smoke_test.FAILURES:
        print("Failed checks:", ", ".join(smoke_test.FAILURES))
    return 0 if smoke_test.FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
