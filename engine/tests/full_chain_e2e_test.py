#!/usr/bin/env python3
"""FULL-CHAIN cross-phase integration test.

The per-phase tests each prove one stage in isolation. This proves the stages
work *together* on one project with one real media file:

    import -> analysis -> audio extract -> REAL transcription
           -> transcript storage -> clip discovery -> candidate scoring
           -> candidate selection -> 9:16 reframe -> captions -> render
           -> QC -> outputs listed

Nothing is mocked: real engine subprocess, real Windows SAPI speech, real
faster-whisper transcription, real FFmpeg render, real QC.

Run:  python engine/tests/full_chain_e2e_test.py
Exit: 0 on success, 1 on any failure.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from smoke_test import EngineClient, check, FAILURES  # noqa: E402
from transcription_e2e_test import generate_speech_wav  # noqa: E402
import smoke_test  # noqa: E402

# Real spoken content with natural pauses between "topics" so clip discovery
# has genuine silence boundaries to find.
SENTENCES = [
    "Why do most people never finish what they start?",
    "They begin with huge plans and no first step.",
    "Practice matters more than planning when you actually measure it.",
    "Here is the boring part that nobody tells you about progress.",
    "Start today with one honest weekly test.",
    "Let the numbers change your mind for good.",
]


def build_source(mp4: str) -> bool:
    """Real speech + real video, concatenated with real silences."""
    try:
        parts = []
        tmp_dir = os.path.dirname(mp4)
        for index, sentence in enumerate(SENTENCES):
            wav = os.path.join(tmp_dir, f"p{index}.wav")
            generate_speech_wav(wav, text=sentence)
            parts.append(wav)
        concat_list = os.path.join(tmp_dir, "parts.txt")
        with open(concat_list, "w", encoding="utf-8") as handle:
            for wav in parts:
                handle.write(f"file '{wav}'\n")
        audio = os.path.join(tmp_dir, "speech.m4a")
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "concat",
             "-safe", "0", "-i", concat_list,
             # 0.7s of true silence between each sentence
             "-af", "apad=pad_dur=0.7", "-c:a", "aac", "-y", audio],
            check=True, capture_output=True, timeout=300,
        )
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc=duration=40:size=1280x720:rate=15",
             "-i", audio,
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", "-movflags", "+faststart", "-y", mp4],
            check=True, capture_output=True, timeout=300,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  could not build the source: {exc}")
        return False


def wait_job(client: EngineClient, job: dict, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    last = job
    while time.monotonic() < deadline:
        last = client.call("jobs.get", {"id": job["id"]}, timeout=15)["result"]["job"]
        if last["status"] in ("completed", "failed", "cancelled"):
            return last
        time.sleep(0.5)
    return last


def main() -> int:
    print("=== AI Clipper FULL-CHAIN integration test (import -> render) ===")
    with tempfile.TemporaryDirectory(prefix="ai-clipper-fullchain-") as bootstrap:
        client = EngineClient(bootstrap)
        try:
            client.call("storage.ensure", timeout=20)

            print("\n-- stage 1: real media generation (SAPI speech + video)")
            source = os.path.join(bootstrap, "chain.mp4")
            check("full-chain source built", build_source(source))

            print("\n-- stage 2: import + media analysis")
            project = client.call("projects.create", {"name": "Full Chain"},
                                  timeout=20)["result"]["project"]
            pid = project["id"]
            imported = client.call("media.import", {
                "project_id": pid, "source_path": source, "copy": True}, timeout=180)
            media = imported["result"]["media"]
            video = media.get("video") or {}
            check("import ok, LANDSCAPE 1280x720 with audio",
                  video.get("width") == 1280 and video.get("height") == 720
                  and media.get("has_audio") is True,
                  f"{video.get('width')}x{video.get('height')} "
                  f"audio={media.get('has_audio')} dur={media.get('duration_s')}s")
            check("original untouched, copy stored",
                  media.get("copied") is True
                  and os.path.isfile(media["path"]))

            extracted = client.call("media.extract_audio", {"project_id": pid},
                                    timeout=180)
            check("audio extracted to 16k wav",
                  extracted.get("ok") is True
                  and str(extracted["result"].get("audio_path", "")).endswith(".wav"))

            print("\n-- stage 3: REAL transcription (faster-whisper, tiny)")
            started = client.call("jobs.start", {
                "type": "transcribe", "project_id": pid,
                "options": {"model": "tiny"}}, timeout=30)
            check("transcribe job accepted", started.get("ok") is True)
            job = wait_job(client, started["result"]["job"], 1200)
            check("transcription completed", job["status"] == "completed",
                  f"{job['status']} {job.get('error') or job.get('message') or ''}")
            if job["status"] != "completed":
                return 1

            transcript = client.call("transcript.get", {"project_id": pid},
                                     timeout=30)["result"]["transcript"]
            segments = transcript.get("segments") or []
            text = " ".join(str(s.get("text") or "") for s in segments).lower()
            check("transcript stored with segments", len(segments) > 0,
                  f"{len(segments)} segments")
            check("real speech was recognised",
                  any(word in text for word in ("practice", "start", "progress", "people")),
                  f"{text[:90]}...")
            word_count = sum(len(s.get("words") or []) for s in segments)
            check("word-level timings present (needed for captions)",
                  word_count > 0, f"{word_count} timed words")

            print("\n-- stage 4: clip discovery (heuristic, real transcript)")
            disc = client.call("jobs.start", {
                "type": "discover", "project_id": pid,
                "options": {"scorer": "heuristic"}}, timeout=30)
            check("discover job accepted", disc.get("ok") is True)
            djob = wait_job(client, disc["result"]["job"], 300)
            check("discovery completed", djob["status"] == "completed",
                  f"{djob['status']} {djob.get('error') or ''}")

            doc = client.call("clips.get", {"project_id": pid},
                              timeout=30)["result"]["clips"]
            candidates = doc.get("candidates") or []
            check("candidates generated from the real transcript",
                  len(candidates) > 0, f"{len(candidates)} candidates")
            check("all scores within 0-100",
                  all(0 <= c["score"] <= 100 for c in candidates))
            kept = [c for c in candidates if c["kept"]]
            check("kept candidates present after dedup", len(kept) > 0,
                  f"{len(kept)} kept")

            print("\n-- stage 5: candidate selection (override persists)")
            target = kept[0]["id"]
            client.call("clips.update", {
                "project_id": pid,
                "updates": [{"id": target, "selected": True, "score": 91}]}, timeout=30)
            sel = client.call("clips.get", {"project_id": pid},
                              timeout=30)["result"]["clips"]
            chosen = next(c for c in sel["candidates"] if c["id"] == target)
            check("selection + override persisted",
                  chosen["selected"] is True and chosen["score"] == 91.0
                  and chosen["overridden"] is True)

            print("\n-- stage 6: 9:16 render from the selected candidate")
            rend = client.call("render.start", {
                "project_id": pid, "clip_id": target,
                "options": {"captions": True, "caption_preset": "clean",
                            "reframe": "auto"}}, timeout=30)
            check("render.start accepted", rend.get("ok") is True,
                  str(rend.get("error") or ""))
            rjob = wait_job(client, rend["result"]["job"], 900)
            check("render completed", rjob["status"] == "completed",
                  f"{rjob['status']} {rjob.get('error') or rjob.get('message') or ''}")
            if rjob["status"] != "completed":
                return 1

            print("\n-- stage 7: verify the real output independently")
            listing = client.call("renders.list", {"project_id": pid}, timeout=30)
            renders = listing["result"]["renders"]
            check("render listed", len(renders) == 1)
            meta = client.call("render.get", {
                "project_id": pid, "render_id": renders[0]["id"]},
                timeout=30)["result"]["render"]
            out_path = meta["output"]["path"]

            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height,nb_frames",
                 "-show_entries", "format=duration", "-of", "json", out_path],
                capture_output=True, text=True, timeout=120)
            info = json.loads(probe.stdout or "{}")
            stream = (info.get("streams") or [{}])[0]
            check("output is genuinely 1080x1920",
                  stream.get("width") == 1080 and stream.get("height") == 1920,
                  f"{stream.get('width')}x{stream.get('height')}")
            out_dur = float(info.get("format", {}).get("duration") or 0)
            clip_dur = float(meta["clip"]["duration_s"])
            check("output duration matches the selected clip window",
                  abs(out_dur - clip_dur) <= max(1.0, clip_dur * 0.1),
                  f"{out_dur:.2f}s vs clip {clip_dur:.2f}s")
            check("QC passed on the real chain", meta["qc"]["passed"] is True,
                  meta["qc"]["summary"])
            check("captions were generated from the REAL word timings",
                  meta["plan"]["captions"]["events"] > 0,
                  f"{meta['plan']['captions']['events']} caption lines")
            check("landscape source was reframed to 9:16",
                  meta["plan"]["source"]["width"] == 1280
                  and meta["plan"]["crop"]["crop_height"] == 720
                  and meta["plan"]["crop"]["crop_width"] < 1280,
                  f"crop {meta['plan']['crop']['crop_width']}x"
                  f"{meta['plan']['crop']['crop_height']}")

            print("\n-- stage 8: project state reflects the whole chain")
            final = client.call("projects.get", {"id": pid},
                                timeout=30)["result"]["project"]
            check("project shows a ready transcript",
                  final.get("transcript", {}).get("status") == "ready")
            # NOTE: the engine stores this under "render" (singular) while the
            # sibling meta keys are "transcript"/"clips" - an inconsistency worth
            # flagging. The Dart ProjectSummary does not read it yet either, so
            # the UI gets render status from renders.list instead.
            render_meta = final.get("render") or {}
            check("project.json records the render state",
                  render_meta.get("status") in ("ready", "qc_failed")
                  and bool(render_meta.get("last_render_id")),
                  str(render_meta.get("status")))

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