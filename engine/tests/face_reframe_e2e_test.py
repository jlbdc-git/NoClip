#!/usr/bin/env python3
"""Phase 4b: real-face automatic reframing end-to-end.

The other render test uses `testsrc`, which has no face, so it can only prove
the documented fallback chain. This test proves the actual product claim:

    a real face moves from the LEFT of a landscape source to the RIGHT,
    the YuNet detector finds it, the crop planner builds a moving 9:16
    window, FFmpeg executes it, and QC confirms the face is inside the
    output at both ends - never cut by the frame edge.

Nothing is mocked: real detector, real FFmpeg, real render job, real QC, and
the final frames are re-detected independently of the engine.

Run:  python engine/tests/face_reframe_e2e_test.py
Exit: 0 on success, 1 on any failure, 77 when the environment cannot run it
      (no network for the face fixture / no opencv).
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

SOURCE_DURATION = 10
CLIP_START = 0.0
CLIP_END = 10.0
LEFT_X = 90
RIGHT_X = 830

WORDS = (
    "First this face is on the left side of the frame and the camera has to "
    "follow it across the whole shot so the speaker never leaves the vertical "
    "video at any point during this demonstration of automatic reframing"
).split()


def make_source(face_path: str, out_path: str) -> bool:
    """Landscape video: the face sits left for 5s, then jumps right."""
    # A mid-grey background keeps the detector honest (no cartoon patterns).
    x_expression = f"if(lt(t,{SOURCE_DURATION / 2}),{LEFT_X},{RIGHT_X})"
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i",
             f"color=c=0x303030:size=1280x720:rate=25:duration={SOURCE_DURATION}",
             "-loop", "1", "-i", face_path,
             "-f", "lavfi", "-i", f"sine=frequency=300:duration={SOURCE_DURATION}",
             "-filter_complex",
             f"[1:v]scale=380:-1[face];"
             f"[0:v][face]overlay=x='{x_expression}':y=170:shortest=1,"
             f"format=yuv420p[v]",
             "-map", "[v]", "-map", "2:a",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-c:a", "aac", "-shortest", "-movflags", "+faststart",
             "-y", out_path],
            check=True, capture_output=True, timeout=300,
        )
        return os.path.isfile(out_path)
    except Exception as exc:  # noqa: BLE001
        print(f"  could not build the moving-face source: {exc}")
        return False


def write_transcript(project_dir: str) -> list:
    step = (CLIP_END - CLIP_START) / len(WORDS)
    words = [{
        "word": token,
        "start": round(CLIP_START + index * step, 3),
        "end": round(CLIP_START + (index + 1) * step - 0.01, 3),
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


def wait_for_job(client: EngineClient, job: dict, timeout: float = 900) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.call("jobs.get", {"id": job["id"]}, timeout=15)["result"]["job"]
        if job["status"] in ("completed", "failed", "cancelled"):
            return job
        time.sleep(0.5)
    return job


def detect_face_cx(path: str, at_s: float, model: str) -> float | None:
    """Independent face centre (0..1) in one frame of the OUTPUT file."""
    import cv2  # noqa: PLC0415

    frame_path = path + f".probe-{at_s}.png"
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{at_s}",
             "-i", path, "-frames:v", "1", "-y", frame_path],
            check=True, capture_output=True, timeout=120,
        )
        frame = cv2.imread(frame_path)
        if frame is None:
            return None
        if not os.path.isfile(model):
            return None
        detector = cv2.FaceDetectorYN_create(model, "", (320, 320), score_threshold=0.6)
        height, width = frame.shape[:2]
        scale = 320.0 / width
        resized = cv2.resize(frame, (320, int(round(height * scale))))
        detector.setInputSize((resized.shape[1], resized.shape[0]))
        count, faces = detector.detect(resized)
        if faces is None or len(faces) == 0:
            return None
        # Largest face wins (the subject, not a background face).
        best = max(faces, key=lambda f: float(f[2]) * float(f[3]))
        return (float(best[0]) + float(best[2]) / 2.0) / float(resized.shape[1])
    except Exception as exc:  # noqa: BLE001
        print(f"  face probe failed: {exc}")
        return None
    finally:
        try:
            os.unlink(frame_path)
        except OSError:
            pass


def main() -> int:
    print("=== AI Clipper real-face reframe end-to-end test ===")
    try:
        import cv2  # noqa: F401, PLC0415
    except Exception as exc:  # noqa: BLE001
        print(f"  opencv unavailable ({exc}) - cannot verify reframing here")
        return 77

    with tempfile.TemporaryDirectory(prefix="ai-clipper-face-e2e-") as bootstrap:
        face = fetch_public_domain_face(bootstrap)
        if face is None:
            print("  no face fixture available - skipping (environment limitation)")
            return 77

        source = os.path.join(bootstrap, "moving-face.mp4")
        if not make_source(face, source):
            return 77

        stderr_path = os.path.join(bootstrap, "engine-stderr.log")
        client = EngineClient(bootstrap, stderr=open(stderr_path, "w", encoding="utf-8"))
        try:
            client.call("storage.ensure", timeout=20)
            project = client.call("projects.create", {"name": "Face Reframe"},
                                  timeout=20)["result"]["project"]
            project_id = project["id"]

            imported = client.call("media.import", {
                "project_id": project_id, "source_path": source, "copy": True,
            }, timeout=120)
            check("moving-face source imported", imported.get("ok") is True,
                  str(imported.get("error") or ""))
            video = (imported.get("result", {}).get("media") or {}).get("video") or {}
            check("source is landscape 1280x720",
                  video.get("width") == 1280 and video.get("height") == 720,
                  f"{video.get('width')}x{video.get('height')}")

            project_dir = os.path.join(bootstrap, "projects", project_id)
            write_transcript(project_dir)
            with open(os.path.join(project_dir, "clips.json"), "w", encoding="utf-8") as handle:
                json.dump({
                    "schema_version": 1, "project_id": project_id,
                    "generated_at": "2026-01-01T00:00:00Z", "scorer": "heuristic",
                    "llm": None, "params": {},
                    "candidates": [{
                        "id": "c001", "start": CLIP_START, "end": CLIP_END,
                        "duration_s": round(CLIP_END - CLIP_START, 2),
                        "score": 90.0, "selected": True, "overridden": False,
                        "note": "", "text": " ".join(WORDS),
                        "text_preview": " ".join(WORDS)[:220],
                    }],
                    "stats": {}, "disclaimer": "Internal ranking - not a virality guarantee",
                }, handle)

            print("\n-- render with face reframing")
            started = client.call("render.start", {
                "project_id": project_id, "clip_id": "c001",
                "options": {"captions": True, "caption_preset": "clean",
                            "reframe": "face", "audio_mode": "clean"},
            }, timeout=60)
            check("render.start accepted", started.get("ok") is True,
                  str(started.get("error") or ""))
            job = wait_for_job(client, started["result"]["job"])
            check("render completed", job["status"] == "completed",
                  f"{job['status']} {job.get('error') or ''}")

            meta = client.call("render.get", {
                "project_id": project_id, "render_id": job["result"]["render_id"],
            })["result"]["render"]
            plan = meta["plan"]
            out_path = meta["output"]["path"]

            print("\n-- the detector really tracked the face")
            check("reframe resolved to a real face track",
                  plan["reframe_mode"] == "face",
                  f"mode={plan['reframe_mode']} points={plan['track_points']}")
            check("face samples were collected", int(plan["track_points"]) >= 4,
                  f"{plan['track_points']} points")
            keyframes = plan["crop"]["keyframes"]
            xs = [int(k["x"]) for k in keyframes]
            check("crop keyframes actually move", len(set(xs)) > 1,
                  f"x offsets {sorted(set(xs))}")
            if len(xs) > 1:
                check("the crop follows the face left-to-right",
                      xs[0] < xs[-1], f"{xs[0]} -> {xs[-1]}")
            crop_width = int(plan["crop"]["crop_width"])
            source_width = int(plan["source"]["width"])
            check("every crop offset stays inside the source",
                  all(0 <= x <= source_width - crop_width for x in xs),
                  f"x range {min(xs)}..{max(xs)} in 0..{source_width - crop_width}")

            print("\n-- QC on the real output")
            check("QC passed", meta["qc"]["passed"] is True, meta["qc"]["summary"])
            check("QC found no issues", meta["qc"]["issues"] == [],
                  json.dumps(meta["qc"]["issues"]))
            frames = meta["qc"].get("frames") or {}
            check("QC detected the face inside the rendered frames",
                  int(frames.get("face_frames") or 0) >= 2,
                  f"{frames.get('face_frames')} of {len(frames.get('samples') or [])} samples")
            check("no face is cut by the frame edge",
                  int(frames.get("cropped_frames") or 0) == 0,
                  f"{frames.get('cropped_frames')} cropped")

            print("\n-- independent re-detection on the output pixels")
            model_path = os.path.join(bootstrap, "models", "vision",
                                      "face_detection_yunet_2023mar.onnx")
            check("face model present on disk", os.path.isfile(model_path), model_path)
            early = detect_face_cx(out_path, 1.0, model_path)
            late = detect_face_cx(out_path, 9.0, model_path)
            check("a face is visible in the output near the start",
                  early is not None, f"cx={early}")
            check("a face is visible in the output near the end",
                  late is not None, f"cx={late}")
            # The output is a 9:16 crop of a moving subject, so the framed face
            # stays near the centre at BOTH ends: that is the whole point of
            # tracking (a centre crop without tracking would lose it entirely).
            if early is not None and late is not None:
                check("the tracked subject stays framed at both ends",
                      abs(early - 0.5) < 0.2 and abs(late - 0.5) < 0.2,
                      f"cx {early:.2f} / {late:.2f} (target ~0.50)")

            exit_code = client.close()
            check("graceful shutdown exits 0", exit_code == 0, f"exit={exit_code}")
        finally:
            try:
                if client.proc.poll() is None:
                    client.proc.kill()
                    client.proc.wait(timeout=10)
            except Exception:
                pass

            with open(stderr_path, "r", encoding="utf-8", errors="replace") as handle:
                tail = handle.read()[-1500:]
            if smoke_test.FAIL and tail.strip():
                print("\n  engine stderr tail:\n" + tail)

    print(f"\n=== RESULT: {smoke_test.PASS} passed, {smoke_test.FAIL} failed ===")
    if FAILURES:
        print("Failed checks: " + ", ".join(FAILURES))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
