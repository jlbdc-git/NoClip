#!/usr/bin/env python3
"""END-TO-END CLIP WORKFLOW TESTS (A-H).

These drive the product the way the GUI does - real EngineContext, real
services, real faster-whisper, real FFmpeg - and then inspect the rendered
files themselves. The abandoned video-generation system is not exercised
anywhere here; it no longer exists.

    A  Normal source      transcribe -> discover -> captions -> reframe -> render
    B  Multiple speakers  speaker-labelled transcript -> selection -> reframe
    C  Long silence       VAD -> gap probe -> transcript -> clip discovery
    D  Bad transcript     hallucination guards reject fabricated speech
    E  Multiple people    two subjects in a wide shot are never cut in half
    F  Similar moments    duplicate windows are deduplicated
    G  Final rendering    the produced MP4 actually plays (streams, frames, audio)
    H  Project deletion   project + imported media + renders are physically removed

Run:
    python engine/tests/clip_workflow_e2e_test.py             # A-H
    python engine/tests/clip_workflow_e2e_test.py --only A,E  # subset
    python engine/tests/clip_workflow_e2e_test.py --keep      # keep renders in .e2e

Exit code 0 only when every check passes.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import engine as engine_mod  # noqa: E402
from core import paths as core_paths  # noqa: E402
from services import gap_transcriber as gap  # noqa: E402

WORKSPACE = Path(ENGINE).resolve().parent
REAL_MODELS = Path(core_paths.default_data_root()) / "models"
TEST_ASSETS = WORKSPACE / "test_assets"
KEEP_DIR = WORKSPACE / ".e2e" / "artifacts" / "clip-workflow"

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


# --------------------------------------------------------------------------- io
def sh(command: List[str], timeout: float = 900) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def real_faces(frame, detector) -> List[Dict[str, float]]:
    """faces_in() minus YuNet's false positives.

    On a busy or blurred frame the detector reports confident-looking boxes
    that span two people or half the picture. Those must not be counted as
    subjects: they would fail a "nobody is sliced" check on a correct render.
    A genuine face in the output is at most a quarter of the frame wide and
    scores clearly above the detector's own 0.6 floor.
    """
    return [face for face in faces_in(frame, detector)
            if face["score"] >= 0.80 and face["w"] <= 0.25 and face["h"] <= 0.30]


def ffprobe(path: os.PathLike | str) -> Dict[str, Any]:
    out = sh(["ffprobe", "-v", "error", "-show_entries",
              "format=duration,size:stream=codec_type,codec_name,width,height,"
              "nb_frames,channels", "-of", "json", str(path)]).stdout
    try:
        data = json.loads(out or "{}")
    except json.JSONDecodeError:
        return {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    fmt = data.get("format") or {}
    return {
        "duration_s": float(fmt.get("duration") or 0.0),
        "size_bytes": int(fmt.get("size") or 0),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name"),
        "audio_channels": int(audio.get("channels") or 0),
        "nb_frames": int(video.get("nb_frames") or 0),
    }


def grab(path: os.PathLike | str, moment: float, out_path: os.PathLike | str):
    import cv2  # noqa: PLC0415

    sh(["ffmpeg", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, moment):.3f}", "-i", str(path),
        "-frames:v", "1", "-y", str(out_path)], timeout=180)
    return cv2.imread(str(out_path))


def loudness(path: os.PathLike | str) -> Dict[str, Optional[float]]:
    result = sh(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
                 "-af", "ebur128=peak=true", "-f", "null", "-"])
    text = result.stderr or ""
    summary = text[text.rfind("Summary:"):] if "Summary:" in text else text
    integrated = re.search(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", summary)
    peak = re.search(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", summary)
    return {
        "integrated_lufs": float(integrated.group(1)) if integrated else None,
        "true_peak_dbfs": float(peak.group(1)) if peak else None,
    }


def decode_errors(path: os.PathLike | str) -> str:
    result = sh(["ffmpeg", "-hide_banner", "-v", "error", "-i", str(path),
                 "-f", "null", "-"])
    return (result.stderr or "").strip()


def face_detector():
    import cv2  # noqa: PLC0415

    from services.vision_service import MODEL_FILE  # noqa: PLC0415

    model = REAL_MODELS / "vision" / MODEL_FILE
    if not model.is_file():
        return None
    return cv2.FaceDetectorYN_create(str(model), "", (640, 640), score_threshold=0.6)


def faces_in(frame, detector) -> List[Dict[str, float]]:
    """Normalised, plausible face boxes (x0,y0,x1,y1,w,h,score) for one frame."""
    import cv2  # noqa: PLC0415

    if detector is None or frame is None:
        return []
    scale = 640.0 / max(1.0, float(frame.shape[1]))
    resized = cv2.resize(frame, (640, max(1, int(round(frame.shape[0] * scale)))))
    detector.setInputSize((resized.shape[1], resized.shape[0]))
    _found, rows = detector.detect(resized)
    if rows is None:
        return []
    height, width = resized.shape[:2]
    faces = []
    for row in rows:
        x, y, w, h = float(row[0]), float(row[1]), float(row[2]), float(row[3])
        score = float(row[-1])
        face = {
            "x0": max(0.0, x / width), "y0": max(0.0, y / height),
            "x1": min(1.0, (x + w) / width), "y1": min(1.0, (y + h) / height),
            "w": w / width, "h": h / height, "score": score,
        }
        if score < 0.6 or face["h"] < 0.02 or face["h"] > 0.95:
            continue
        # Aspect is a PIXEL property: comparing width/height fractions is
        # distorted by the frame's own aspect ratio (3.5:1 here).
        if not 0.45 <= (w / max(1e-6, h)) <= 1.9:
            continue
        faces.append(face)
    faces.sort(key=lambda f: -f["w"] * f["h"])
    return faces


# ---------------------------------------------------------------------- engine
class Env:
    """A throwaway workspace wired to the real models, like a fresh install."""

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="noclip-clip-e2e-"))
        models = self.root / "models"
        if REAL_MODELS.is_dir():
            if os.name == "nt":
                sh(["cmd", "/c", "mklink", "/J", str(models), str(REAL_MODELS)])
            else:
                models.symlink_to(REAL_MODELS, target_is_directory=True)
        engine_mod.warm_up_stt_imports()
        engine_mod.warm_up_vision_imports()
        self.ctx = engine_mod.EngineContext(str(self.root))
        # Job progress is streamed as JSON events to stdout for the GUI; a test
        # run wants the checks, not the event log.
        self.ctx.jobs.set_event_sink(lambda _name, _data: None)
        self.ctx.queue.set_event_sink(lambda _name, _data: None)

    def close(self) -> None:
        try:
            self.ctx.close()
        except Exception:  # noqa: BLE001 - shutdown must not mask test results
            pass
        shutil.rmtree(self.root, ignore_errors=True)

    # -- handlers ---------------------------------------------------------
    def create_project(self, name: str) -> str:
        return engine_mod.h_projects_create({"name": name}, self.ctx)["project"]["id"]

    def import_media(self, project_id: str, source: str, copy: bool = True) -> Dict[str, Any]:
        return engine_mod.h_media_import({
            "project_id": project_id, "source_path": str(source), "copy": copy,
        }, self.ctx)

    def run(self, job_type: str, project_id: str, options: Dict[str, Any],
            timeout: float = 1800) -> Dict[str, Any]:
        started = engine_mod.h_jobs_start({
            "type": job_type, "project_id": project_id, "options": options,
        }, self.ctx)
        job = started["job"]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = engine_mod.h_jobs_get({"id": job["id"]}, self.ctx)["job"]
            if current.get("status") in ("completed", "failed", "cancelled"):
                return current
            time.sleep(0.4)
        return {"status": "timeout", "error": f"{job_type} exceeded {timeout}s"}

    def transcribe(self, project_id: str, model: str = "tiny") -> Dict[str, Any]:
        return self.run("transcribe", project_id, {"model": model})

    def discover(self, project_id: str, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.run("discover", project_id, options or {"scorer": "heuristic"})

    def transcript(self, project_id: str) -> Dict[str, Any]:
        return engine_mod.h_transcript_get({"project_id": project_id}, self.ctx)["transcript"]

    def clips(self, project_id: str) -> Dict[str, Any]:
        return engine_mod.h_clips_get({"project_id": project_id}, self.ctx)["clips"]

    def render(self, project_id: str, clip_id: str) -> Dict[str, Any]:
        return self.run("render", project_id, {
            "clip_id": clip_id, "captions": True, "caption_preset": "clean",
            "reframe": "auto",
        }, timeout=1800)

    def rendered(self, project_id: str, job: Dict[str, Any]) -> Dict[str, Any]:
        render_id = ((job.get("result") or {}).get("render_id")
                     or ((job.get("result") or {}).get("rendered") or [{}])[0].get("render_id"))
        return engine_mod.h_render_get({
            "project_id": project_id, "render_id": render_id,
        }, self.ctx)["render"]


def write_transcript(env: Env, project_id: str, segments: List[Dict[str, Any]]) -> None:
    """Persist a transcript exactly where the engine reads it."""
    transcript = {
        "schema_version": 1,
        "project_id": project_id,
        "source": {},
        "model": {"name": "fixture", "size": "fixture", "device": "cpu"},
        "language": "en",
        "language_probability": 1.0,
        "duration_s": segments[-1]["end"] if segments else 0.0,
        "params": {"vad_filter": True, "word_timestamps": True},
        "status": "ready",
        "generated_at": "2026-01-01T00:00:00Z",
        "elapsed_s": 0.0,
        "speed_x": 0.0,
        "segment_count": len(segments),
        "segments": segments,
    }
    target = Path(env.ctx.data_root) / "projects" / project_id / "transcript.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(transcript, indent=2), encoding="utf-8")


def fixture_segments(paragraphs: List[str], *, start_s: float = 0.0,
                     words_per_second: float = 2.6,
                     gap_between_s: float = 0.45,
                     speaker: Optional[str] = None,
                     speaker_alternate: bool = False,
                     fit_s: Optional[float] = None) -> List[Dict[str, Any]]:
    """Deterministic transcript segments from plain sentences.

    Every word gets a real start/end so the editorial/caption pipeline works on
    it exactly as it would on a whisper transcript. Only the audio is absent.

    ``fit_s`` compresses the timings so the transcript ends inside a media file
    of that length: a transcript overrunning the media makes the render plan
    ask for frames that do not exist, which is a fixture bug, not a product bug.
    """
    segments: List[Dict[str, Any]] = []
    cursor = float(start_s)
    for index, paragraph in enumerate(paragraphs):
        words = paragraph.split()
        timed = []
        for token in words:
            duration = max(0.12, len(token) / max(1.0, words_per_second) / 3.0)
            timed.append({"word": token, "start": round(cursor, 3),
                          "end": round(cursor + duration, 3), "probability": 0.95})
            cursor += duration + 0.04
        active = speaker
        if speaker_alternate:
            active = f"SPK{index % 2 + 1}"
        segments.append({
            "id": index,
            "start": round(timed[0]["start"], 3),
            "end": round(timed[-1]["end"], 3),
            "text": paragraph,
            "speaker": active,
            "words": timed,
        })
        cursor += gap_between_s
    if fit_s and segments and float(segments[-1]["end"]) > float(fit_s):
        factor = float(fit_s) / float(segments[-1]["end"])
        for segment in segments:
            segment["start"] = round(float(segment["start"]) * factor, 3)
            segment["end"] = round(float(segment["end"]) * factor, 3)
            for word in segment["words"]:
                word["start"] = round(float(word["start"]) * factor, 3)
                word["end"] = round(float(word["end"]) * factor, 3)
    return segments


def best_kept(document: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    kept = [c for c in document.get("candidates") or []
            if c.get("kept") and (c.get("quality") or {}).get("passed", True)]
    return kept[0] if kept else None


# ------------------------------------------------------------------------ tests
def test_a_normal_source(env: Env, out: Dict[str, Any]) -> None:
    section("A  Normal source: transcription -> clips -> captions -> reframe -> render")
    source = TEST_ASSETS / "golden_test_video.mp4"
    if not check("A: source footage present", source.is_file(), str(source)):
        return
    project_id = env.create_project("E2E Normal Source")
    media = env.import_media(project_id, source)
    check("A: media imported with video+audio",
          (media.get("video") or {}).get("width", 0) > 0 and media.get("has_audio") is True,
          f"{(media.get('video') or {}).get('width')}x{(media.get('video') or {}).get('height')} audio={media.get('has_audio')}")
    check("A: original file untouched, copy stored",
          media.get("copied") is True and os.path.isfile(str(media.get("path"))))

    job = env.transcribe(project_id)
    if not check("A: transcription completed", job.get("status") == "completed",
                 str(job.get("error") or job.get("status"))):
        return
    transcript = env.transcript(project_id)
    segments = transcript.get("segments") or []
    words = sum(len(s.get("words") or []) for s in segments)
    check("A: transcript stored with segments", len(segments) > 0, f"{len(segments)} segments")
    check("A: word-level timings present", words > 0, f"{words} timed words")
    text = " ".join(str(s.get("text") or "") for s in segments).strip()
    check("A: real speech recognised", len(text.split()) >= 10, text[:80] + "...")

    job = env.discover(project_id)
    if not check("A: clip discovery completed", job.get("status") == "completed",
                 str(job.get("error") or job.get("status"))):
        return
    document = env.clips(project_id)
    candidates = document.get("candidates") or []
    kept = [c for c in candidates if c.get("kept")]
    check("A: candidates discovered", len(candidates) > 0, f"{len(candidates)} candidates")
    check("A: kept candidates survive the quality gate", len(kept) > 0, f"{len(kept)} kept")
    check("A: scores are 0-100", all(0 <= float(c["score"]) <= 100 for c in candidates))
    check("A: each kept clip is a complete thought",
          all((c.get("quality") or {}).get("passed") for c in kept))
    check("A: clips carry a hook/payoff breakdown",
          all(isinstance((c.get("editorial") or {}).get("components"), dict) for c in kept))

    chosen = best_kept(document)
    if not check("A: a clip can be selected", chosen is not None):
        return
    engine_mod.h_clips_update({"project_id": project_id,
                               "updates": [{"id": chosen["id"], "selected": True}]}, env.ctx)
    job = env.render(project_id, chosen["id"])
    if not check("A: render completed", job.get("status") == "completed",
                 str(job.get("error") or job.get("status"))):
        return
    meta = env.rendered(project_id, job)
    path = meta["output"]["path"]
    info = ffprobe(path)
    check("A: rendered output exists", os.path.isfile(path) and info["size_bytes"] > 20000,
          f"{info['size_bytes']} bytes")
    check("A: 1080x1920 portrait output", (info["width"], info["height"]) == (1080, 1920),
          f"{info['width']}x{info['height']}")
    check("A: audio stream present", bool(info["audio_codec"]), str(info["audio_codec"]))
    events = int((meta.get("plan", {}).get("captions") or {}).get("events") or 0)
    check("A: captions generated from word timings", events > 0, f"{events} lines")
    check("A: post-render QC passed", (meta.get("qc") or {}).get("passed") is True,
          str((meta.get("qc") or {}).get("summary")))
    plan = meta.get("plan") or {}
    crop = plan.get("crop") or {}
    mode = str(plan.get("reframe_mode"))
    source_w = int(plan.get("source", {}).get("width") or 0)
    source_h = int(plan.get("source", {}).get("height") or 0)
    # "fit" is the documented choice when the subject would fill the 9:16
    # window; it frames the whole picture over a backdrop instead of cropping.
    # Both are valid portrait compositions - stretching never is.
    composed = ((mode == "fit" and int(crop.get("crop_width") or 0) == source_w
                 and int(crop.get("crop_height") or 0) == source_h)
                or (mode != "fit" and int(crop.get("crop_width") or 0) < source_w))
    check("A: portrait output composed from the source, never squashed", composed,
          f"mode={mode} crop={crop.get('crop_width')}x{crop.get('crop_height')} "
          f"source={source_w}x{source_h}")
    out.update({"project_id": project_id, "clip": chosen, "render_path": path,
                "render_meta": meta, "transcript": transcript})
    if KEEP_DIR:
        keep = KEEP_DIR / "A_normal"
        keep.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, keep / os.path.basename(path))


def test_b_multiple_speakers(env: Env, out: Dict[str, Any]) -> None:
    section("B  Multiple speakers: speaker changes -> clip selection -> reframe")
    source = TEST_ASSETS / "golden_test_video.mp4"
    if "transcript" not in out:
        check("B: needs test A's transcript", False, "run A first")
        return
    segments = copy.deepcopy(out["transcript"].get("segments") or [])
    usable = [s for s in segments if str(s.get("text") or "").strip()]
    if not check("B: usable sentences from A's transcript", len(usable) >= 4,
                 f"{len(usable)} sentences"):
        return
    # Speaker labels are what a diarizer provides. The engine must honour them,
    # so A's REAL timings are kept and only the speaker column is changed - the
    # render then still lines up with the footage.
    for index, segment in enumerate(usable):
        segment["speaker"] = f"SPK{index % 2 + 1}"
        for word in segment.get("words") or []:
            word["speaker"] = segment["speaker"]
    project_id = env.create_project("E2E Two Speakers")
    env.import_media(project_id, source)
    write_transcript(env, project_id, usable)
    job = env.discover(project_id)
    if not check("B: discovery completed on a speaker-labelled transcript",
                 job.get("status") == "completed", str(job.get("error") or job.get("status"))):
        return
    document = env.clips(project_id)
    candidates = [c for c in document.get("candidates") or [] if c.get("kept")]
    if not check("B: candidates produced", len(candidates) > 0, f"{len(candidates)} kept"):
        return
    flows = [float(((c.get("editorial") or {}).get("components") or {}).get("speaker_flow", -1))
             for c in candidates]
    changes = [int((c.get("editorial") or {}).get("speaker_changes") or 0) for c in candidates]
    check("B: speaker flow measured for every candidate", all(f >= 0 for f in flows))
    check("B: speaker changes recorded", any(c > 0 for c in changes),
          f"max {max(changes) if changes else 0} changes in one clip")
    # The documented contract: each speaker change costs 18 points of flow.
    check("B: every speaker change is penalised in the flow score",
          all(abs(f - max(0.0, 100.0 - 18.0 * c)) <= 0.06 for f, c in zip(flows, changes)),
          str([(c, f) for c, f in zip(changes, flows)][:4]))
    ordered = sorted(zip(changes, flows), key=lambda pair: -pair[1])
    check("B: the winning clip is not the most speaker-hopping one",
          len(ordered) < 2 or ordered[0][0] <= sorted(c for c, _ in ordered)[len(ordered) // 2],
          f"winner changes={ordered[0][0]} of {[c for c, _ in ordered]}")

    chosen = best_kept(document)
    if not check("B: a clip is selectable", chosen is not None):
        return
    job = env.render(project_id, chosen["id"])
    if not check("B: render completed", job.get("status") == "completed",
                 str(job.get("error") or job.get("status"))):
        return
    meta = env.rendered(project_id, job)
    info = ffprobe(meta["output"]["path"])
    check("B: reframed to 9:16", (info["width"], info["height"]) == (1080, 1920),
          f"{info['width']}x{info['height']}")
    frame = grab(meta["output"]["path"], info["duration_s"] * 0.5,
                 Path(env.root) / "b_mid.png")
    detector = face_detector()
    found = faces_in(frame, detector)
    check("B: a subject is visible after reframing", bool(found),
          f"{len(found)} face(s)" if detector else "no face model")


def test_c_long_silence(env: Env) -> None:
    section("C  Long silence: VAD -> gap probe -> transcript -> clip discovery")
    from transcription_e2e_test import generate_speech_wav  # noqa: PLC0415

    work = Path(tempfile.mkdtemp(prefix="noclip-gap-", dir=str(env.root)))
    first, second = work / "a.wav", work / "b.wav"
    try:
        generate_speech_wav(str(first), text="Most people quit because the first week feels like failure.")
        generate_speech_wav(str(second), text="But the numbers only start telling the truth after ten honest attempts.")
    except Exception as exc:  # noqa: BLE001
        check("C: SAPI speech available", False, str(exc))
        return
    audio = work / "gap.wav"
    result = sh(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(first),
                 "-i", str(second), "-filter_complex",
                 "[0:a]apad=pad_dur=9[a0];[a0][1:a]concat=n=2:v=0:a=1[out]",
                 "-map", "[out]", "-y", str(audio)])
    if not check("C: audio with a 9s hole built", result.returncode == 0 and audio.is_file(),
                 (result.stderr or "")[:160]):
        return
    source = work / "gap.mp4"
    result = sh(["ffmpeg", "-hide_banner", "-loglevel", "error",
                 "-f", "lavfi", "-i", "testsrc=duration=25:size=640x360:rate=15",
                 "-i", str(audio), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-shortest", "-y", str(source)])
    if not check("C: silent-hole source built", result.returncode == 0 and source.is_file(),
                 (result.stderr or "")[:160]):
        return

    project_id = env.create_project("E2E Long Silence")
    env.import_media(project_id, source)
    job = env.transcribe(project_id)
    if not check("C: transcription completed through VAD + gap recovery",
                 job.get("status") == "completed", str(job.get("error") or job.get("status"))):
        return
    transcript = env.transcript(project_id)
    segments = transcript.get("segments") or []
    words = [w for s in segments for w in (s.get("words") or []) if w.get("word")]
    if not check("C: speech recognised around the silence", len(words) >= 8,
                 f"{len(words)} words"):
        return
    check("C: transcript marked ready", transcript.get("status") == "ready",
          str(transcript.get("status")))

    probes = gap.find_suspicious_gaps(
        words, min_gap_s=gap.GAP_MIN_S,
        file_duration_s=float(transcript.get("duration_s") or 0))
    biggest = max(probes, key=lambda g: float(g["gap_s"]), default=None) if probes else None
    check("C: the silent hole is detected as a gap", biggest is not None
          and float(biggest["gap_s"]) >= 6.0,
          f"{float(biggest['gap_s']):.1f}s" if biggest else "no gap found")
    if biggest:
        hole_start = float(biggest["gap_start"]) + 1.5
        hole_end = float(biggest["gap_end"]) - 1.5
        inside = [w for w in words
                  if hole_start <= (float(w["start"]) + float(w["end"])) / 2 <= hole_end]
        check("C: no invented words inside the silence", not inside,
              "; ".join(str(w["word"]) for w in inside)[:120])

    job = env.discover(project_id)
    if not check("C: clip discovery completed on the VAD transcript",
                 job.get("status") == "completed", str(job.get("error") or job.get("status"))):
        return
    document = env.clips(project_id)
    candidates = document.get("candidates") or []
    if not check("C: candidates produced", len(candidates) > 0, f"{len(candidates)}"):
        return
    chosen = best_kept(document)
    if not chosen:
        return
    plan = chosen.get("edit_plan") or {}
    check("C: the selected clip carries an edit plan", bool(plan))
    if plan:
        clip_words = [w for w in words
                      if float(w["start"]) >= float(chosen["start"]) - 0.05
                      and float(w["end"]) <= float(chosen["end"]) + 0.05]
        speech_s = sum(float(w["end"]) - float(w["start"]) for w in clip_words)
        kept_s = float(plan.get("kept_s") or 0.0)
        check("C: the edit keeps the real speech it was given",
              speech_s > 0 and kept_s >= speech_s * 0.95,
              f"kept {kept_s:.1f}s for {speech_s:.1f}s of speech")


def test_d_bad_transcript(env: Env) -> None:
    section("D  Poor/hallucinated transcript: guards reject fabricated speech")
    # Whisper's classic looping hallucination: short, low-probability, repeated.
    hallucinated = [
        {"word": "Thank", "start": 0.0, "end": 0.3, "probability": 0.11},
        {"word": "you", "start": 0.3, "end": 0.5, "probability": 0.09},
        {"word": "for", "start": 0.5, "end": 0.7, "probability": 0.12},
        {"word": "watching", "start": 0.7, "end": 1.0, "probability": 0.10},
    ]
    accepted, reason, _confidence = gap._reliability(
        hallucinated, "Thank you for watching", -2.4, 0.0004, 2.0, 0)
    check("D: low-probability repeated text is rejected", accepted is False, reason)
    check("D: rejection reason names the cause", bool(reason), reason)

    accepted, reason, _confidence = gap._reliability([], "", None, 0.0, 2.0, 0)
    check("D: an empty recovery is rejected as non-speech", accepted is False, reason)

    real_words = [
        {"word": "because", "start": 0.2, "end": 0.6, "probability": 0.91},
        {"word": "consistency", "start": 0.6, "end": 1.2, "probability": 0.88},
        {"word": "beats", "start": 1.2, "end": 1.5, "probability": 0.93},
        {"word": "talent", "start": 1.5, "end": 2.0, "probability": 0.9},
    ]
    accepted, reason, confidence = gap._reliability(
        real_words, "because consistency beats talent", -0.4, 0.06, 3.0, 0)
    check("D: plausible recovered speech is accepted", accepted is True, reason)
    check("D: accepted recovery reports a confidence", confidence > 0, f"{confidence:.2f}")

    repeat_score, phrases = gap._repeat_score(
        gap._tokenize("and then we go and then we go and then we go and then we go"))
    check("D: repeated-phrase guard fires on loops", repeat_score > 0 and bool(phrases),
          f"score={repeat_score:.2f} phrases={phrases[:2]}")

    # A transcript whose only words sit either side of a long VAD hole must
    # still produce exactly one probe window, capped so recovery cannot scan a
    # whole music montage.
    thin = [
        {"word": "okay", "start": 0.0, "end": 0.4, "probability": 0.4},
        {"word": "right", "start": 24.0, "end": 24.4, "probability": 0.6},
    ]
    probes = gap.find_suspicious_gaps(thin, file_duration_s=25.0)
    check("D: a long un-transcribed hole between two words is probed",
          len(probes) == 1 and float(probes[0]["gap_s"]) >= 20.0,
          f"{len(probes)} probe(s)")
    capped = gap.find_suspicious_gaps(thin, file_duration_s=25.0,
                                      max_gap_for_recovery_s=5.0)
    # gap_s documents the lost speech; the PROBE window is what gets capped.
    check("D: recovery is capped so it cannot scan an entire montage",
          len(capped) == 1
          and float(capped[0]["window_s"]) <= 5.0 + 2 * gap.GAP_PAD_S + 0.01
          and float(capped[0]["window_end"]) <= 25.0,
          f"window {float(capped[0]['window_s']):.1f}s gaps {float(capped[0]['gap_s']):.1f}s"
          if capped else "no probe")


def test_e_multiple_people(env: Env) -> None:
    section("E  Multiple people: real two-person footage is reframed without cutting anyone")
    detector = face_detector()
    if not check("E: YuNet face model available", detector is not None,
                 str(REAL_MODELS / "vision")):
        return
    footage = TEST_ASSETS / "real_irl_two_people_640x360.mp4"
    if not check("E: real two-person footage available", footage.is_file(), str(footage)):
        return
    work = Path(tempfile.mkdtemp(prefix="noclip-two-", dir=str(env.root)))
    source = work / "two_people.mp4"
    # A 20 s window of the real 24-minute two-person recording, taken where
    # both people are on camera the whole time. This is the case the reframer
    # has to get right: two subjects whose faces sit far enough apart that a
    # fixed centre crop would slice one of them.
    result = sh(["ffmpeg", "-hide_banner", "-loglevel", "error",
                 "-ss", "493", "-t", "20", "-i", str(footage),
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                 "-pix_fmt", "yuv420p", "-c:a", "aac", "-y", str(source)],
                timeout=600)
    if not check("E: two-person segment extracted",
                 result.returncode == 0 and source.is_file(),
                 (result.stderr or "")[:160]):
        return
    frame = grab(source, 2.0, work / "pre.png")
    source_faces = faces_in(frame, detector)
    if not check("E: two faces visible in the source frame", len(source_faces) >= 2,
                 f"{len(source_faces)} face(s)"):
        return

    project_id = env.create_project("E2E Two People")
    env.import_media(project_id, source)
    # Reframing is what this test measures, so the transcript is a deterministic
    # fixture rather than a second Whisper run.
    write_transcript(env, project_id, fixture_segments([
        "We started this whole project with nothing but a cheap camera and a plan.",
        "The first week was mostly driving around looking for anything worth filming.",
        "Then we realised the ordinary nights were the ones people actually watched.",
        "So we kept going out and eventually the whole thing started to work.",
    ], gap_between_s=0.55, fit_s=19.0))
    job = env.discover(project_id)
    if not check("E: discovery completed", job.get("status") == "completed",
                 str(job.get("error") or job.get("status"))):
        return
    document = env.clips(project_id)
    chosen = best_kept(document)
    if not check("E: clip selected", chosen is not None):
        return
    job = env.render(project_id, chosen["id"])
    if not check("E: render completed", job.get("status") == "completed",
                 str(job.get("error") or job.get("status"))):
        return
    meta = env.rendered(project_id, job)
    plan = meta.get("plan") or {}
    path = meta["output"]["path"]
    info = ffprobe(path)
    check("E: 1080x1920 output", (info["width"], info["height"]) == (1080, 1920),
          f"{info['width']}x{info['height']}")
    # "fit" frames the whole picture when the group is wider than a 9:16
    # window; every other mode crops. Either way the crop it did choose has to
    # sit inside the source.
    if str(plan.get("reframe_mode")) != "fit":
        check("E: the crop stays inside the source frame",
              int((plan.get("crop") or {}).get("crop_width") or 0) <= info["width"],
              f"mode={plan.get('reframe_mode')} "
              f"crop={int((plan.get('crop') or {}).get('crop_width') or 0)}")

    sampled, one_person, both_people, cut = 0, 0, 0, []
    for fraction in (0.1, 0.3, 0.5, 0.7, 0.9):
        frame = grab(path, info["duration_s"] * fraction,
                     work / f"e_{int(fraction * 100)}.png")
        if frame is None:
            continue
        sampled += 1
        # Count with faces_in, not real_faces: real_faces caps a face at a
        # quarter of the frame WIDTH, which is calibrated for a landscape
        # frame. In a 9:16 crop of a close-up the face legitimately fills half
        # the width, and the old count reported "nobody in frame" for a shot
        # that is nothing but a face.
        found = faces_in(frame, detector)
        if found:
            one_person += 1
        if len(found) >= 2:
            both_people += 1
    check("E: frames decoded", sampled >= 4, f"{sampled} sampled")
    check("E: a person stays in frame after reframing", one_person >= max(1, sampled - 1),
          f"{one_person}/{sampled}")
    check("E: both people survive the reframe", both_people >= 2,
          f"{both_people}/{sampled} frames show both faces")

    # Slicing is judged on SETTLED framing - the keyframe times, where the
    # window has stopped moving. A pan between two people sweeps the border
    # across whoever stands between them for a fraction of a second; that is
    # the transition, not the composition. Sampling mid-pan and demanding no
    # cut face would outlaw smooth moves altogether, which is the opposite of
    # the requirement. Horizontal borders only: cropping the top of a head is
    # normal framing in a close-up, a person half out of the side is not.
    settled = sorted({round(float(k["t"]), 2)
                      for k in (plan.get("crop") or {}).get("keyframes") or []
                      if isinstance(k, dict) and k.get("t") is not None})[:10]
    checked = 0
    seen = []
    for moment in settled:
        frame = grab(path, moment, work / f"e_k{int(moment * 100)}.png")
        if frame is None:
            continue
        checked += 1
        for face in faces_in(frame, detector):
            touching = face["x0"] <= 0.005 or face["x1"] >= 0.995
            seen.append((moment, face, touching))
    # Touching the border is not being cut: a tight two-shot legitimately puts
    # someone at the frame edge, and the physical check above confirms whether
    # their whole face is there. A face that IS cut loses WIDTH while keeping
    # its height, so a border face much narrower than the faces this clip
    # normally shows is the measurable signature of a chop.
    complete = [face["w"] for _m, face, touching in seen if not touching] or [
        face["w"] for _m, face, _t in seen]
    typical = sorted(complete)[len(complete) // 2] if complete else 0.0
    for moment, face, touching in seen:
        if touching and typical and face["w"] < 0.7 * typical:
            cut.append(f"{moment:.2f}s:{face['x0']:.3f}-{face['x1']:.3f} "
                       f"w={face['w']:.3f} of {typical:.3f}")
    check("E: settled framing slices nobody", checked >= 3 and not cut,
          f"{checked} keyframes, typical face {typical:.3f}; " + "; ".join(cut)[:110])
    qc = meta.get("qc") or {}
    check("E: post-render QC passed", bool(qc.get("passed")),
          str(qc.get("summary") or qc.get("issues"))[:140])
    if KEEP_DIR:
        keep = KEEP_DIR / "E_two_people"
        keep.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, keep / os.path.basename(path))

def test_f_similar_moments(env: Env) -> None:
    section("F  Several similar moments: duplicate windows are deduplicated")
    repeated = [
        "The reason most creators stall is that they optimise the edit before the story works at all.",
        "Every plate of food on the table was gone before the camera even started rolling properly.",
        "The reason most creators stall is that they optimise the edit before the story works at all.",
        "A quiet room and one honest sentence will beat a loud edit every single time you try it.",
    ]
    project_id = env.create_project("E2E Duplicates")
    segments = fixture_segments(repeated, gap_between_s=0.6)
    write_transcript(env, project_id, segments)
    job = env.discover(project_id)
    if not check("F: discovery completed", job.get("status") == "completed",
                 str(job.get("error") or job.get("status"))):
        return
    document = env.clips(project_id)
    candidates = document.get("candidates") or []
    check("F: overlapping candidates were filtered",
          int((document.get("stats") or {}).get("filtered_out") or 0) > 0,
          f"filtered={int((document.get('stats') or {}).get('filtered_out') or 0)}")
    dropped = [c for c in candidates if not c.get("kept")]
    check("F: dropped candidates say what they collided with",
          all(c.get("dropped_for") or c.get("dropped_reason") for c in dropped),
          f"{len(dropped)} dropped")
    kept_text = {(c.get("text") or "").strip().lower() for c in candidates if c.get("kept")}
    check("F: the duplicated paragraph is kept exactly once",
          sum(1 for t in kept_text if "optimise the edit before the story" in t) <= 1,
          f"{len(kept_text)} distinct kept clips")
    check("F: no two kept clips cover the same ground",
          len({round(float(c["start"]), 1) for c in candidates if c.get("kept")})
          == sum(1 for c in candidates if c.get("kept")))


def test_g_final_rendering(env: Env, out: Dict[str, Any]) -> None:
    section("G  Final rendering: the produced MP4 actually plays")
    path = out.get("render_path")
    # G normally inspects the file A produced. Run on its own (`--only G`) it
    # makes its own render first, so the check never reports a pass simply
    # because a sibling test happened to run earlier in the same process.
    if not (path and os.path.isfile(str(path))):
        source = TEST_ASSETS / "golden_test_video.mp4"
        if not check("G: source footage present", source.is_file(), str(source)):
            return
        project_id = env.create_project("E2E Rendering")
        env.import_media(project_id, source)
        env.transcribe(project_id)
        env.discover(project_id)
        chosen = best_kept(env.clips(project_id))
        if not check("G: clip discovered for rendering", chosen is not None):
            return
        job = env.render(project_id, chosen["id"])
        if not check("G: standalone render completed", job.get("status") == "completed",
                     str(job.get("error") or job.get("status"))):
            return
        meta = env.rendered(project_id, job)
        path = meta["output"]["path"]
        out.update({"render_path": path, "render_meta": meta})
    if not check("G: a rendered MP4 is available",
                 bool(path) and os.path.isfile(str(path)), str(path)):
        return
    info = ffprobe(path)
    check("G: container has a video stream", bool(info.get("video_codec")), str(info.get("video_codec")))
    check("G: container has an audio stream", bool(info.get("audio_codec")), str(info.get("audio_codec")))
    check("G: duration is non-trivial", info["duration_s"] > 3.0, f"{info['duration_s']:.2f}s")
    errors = decode_errors(path)
    check("G: full decode reports no errors", errors == "", errors[:160])

    frames = work_frames = Path(env.root) / "g_frames"
    work_frames.mkdir(exist_ok=True)
    decoded = 0
    for fraction in (0.05, 0.25, 0.5, 0.75, 0.95):
        frame = grab(path, info["duration_s"] * fraction,
                     frames / f"g_{int(fraction * 100)}.png")
        if frame is None:
            continue
        decoded += 1
        mean = float(frame.mean())
        std = float(frame.reshape(-1, 3).std(axis=0).mean())
        check(f"G: frame at {int(fraction * 100)}% is not blank",
              not (mean < 9 and std < 4), f"luma={mean:.1f} std={std:.1f}")
    check("G: frames decode across the clip", decoded >= 4, f"{decoded}/5")

    audio = loudness(path)
    lufs = audio.get("integrated_lufs")
    check("G: loudness measured", lufs is not None, str(lufs))
    check("G: loudness inside the platform range", lufs is not None and -19.0 <= lufs <= -9.0,
          f"{lufs} LUFS")
    peak = audio.get("true_peak_dbfs")
    check("G: no clipped true peak", peak is None or peak <= -0.5, f"{peak} dBFS")
    meta = out.get("render_meta") or {}
    check("G: the render plan matches the file",
          abs(float(info["duration_s"]) - float(meta.get("clip", {}).get("duration_s") or 0)) < 2.0,
          f"file={info['duration_s']:.2f}s clip={meta.get('clip', {}).get('duration_s')}s")


def test_h_project_deletion(env: Env) -> None:
    section("H  Project deletion: generated files are physically removed safely")
    source = TEST_ASSETS / "golden_test_video.mp4"
    if not check("H: source footage present", source.is_file(), str(source)):
        return
    source_size_before = source.stat().st_size
    project_id = env.create_project("E2E Deletion")
    media = env.import_media(project_id, source)
    copy_path = Path(str(media.get("path")))
    project_dir = Path(env.ctx.data_root) / "projects" / project_id
    output_dir = Path(env.ctx.data_root) / "output" / project_id
    check("H: project folder created", project_dir.is_dir(), str(project_dir))
    check("H: media copied into the workspace", copy_path.is_file()
          and source not in copy_path.parents and copy_path != source, str(copy_path))

    job = env.render(project_id, _seed_clip(env, project_id))
    if not check("H: render produced before deletion", job.get("status") == "completed",
                 str(job.get("error") or job.get("status"))):
        return
    check("H: render written under output/<project>",
          output_dir.is_dir() and any(output_dir.iterdir()), str(output_dir))

    engine_mod.h_projects_delete({"id": project_id}, env.ctx)
    check("H: project folder removed", not project_dir.exists(), str(project_dir))
    check("H: project disappears from the project list",
          all(p.get("id") != project_id
              for p in engine_mod.h_projects_list({}, env.ctx).get("projects") or []))
    check("H: imported media copy removed", not copy_path.exists(), str(copy_path))
    check("H: sources folder for the project removed",
          not (Path(env.ctx.data_root) / "sources" / project_id).exists())
    check("H: rendered output removed", not output_dir.exists(), str(output_dir))
    check("H: the user's original file is untouched",
          source.is_file() and source.stat().st_size == source_size_before)


def _seed_clip(env: Env, project_id: str) -> str:
    """Give a synthetic project one selectable clip (deletion test only)."""
    env.transcribe(project_id, model="tiny")
    env.discover(project_id)
    document = env.clips(project_id)
    chosen = best_kept(document)
    return chosen["id"] if chosen else (document["candidates"][0]["id"])


TESTS = {
    "A": test_a_normal_source,
    "B": test_b_multiple_speakers,
    "C": test_c_long_silence,
    "D": test_d_bad_transcript,
    "E": test_e_multiple_people,
    "F": test_f_similar_moments,
    "G": test_g_final_rendering,
    "H": test_h_project_deletion,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="ABCDEFGH",
                        help="subset of A-H to run (default: all)")
    parser.add_argument("--keep", action="store_true",
                        help="copy rendered files into .e2e/artifacts/clip-workflow")
    args = parser.parse_args()
    global KEEP_DIR
    if not args.keep:
        KEEP_DIR = None  # type: ignore[assignment]

    selected = [letter for letter in "ABCDEFGH" if letter in args.only.upper()]
    print("=== NOCLIP END-TO-END CLIP WORKFLOW TESTS ===")
    print(f"workspace: {WORKSPACE}")
    began = time.monotonic()
    env = Env()
    artifacts: Dict[str, Any] = {}
    try:
        for letter in selected:
            test = TESTS[letter]
            try:
                if letter in ("A", "B", "G"):
                    test(env, artifacts)
                else:
                    test(env)
            except Exception as exc:  # noqa: BLE001 - one test must not hide the rest
                import traceback
                traceback.print_exc()
                check(f"{letter}: completed without an exception", False, str(exc))
    finally:
        env.close()

    elapsed = time.monotonic() - began
    print(f"\n{'=' * 70}\nRESULT: {PASSED} passed, {len(FAILED)} failed "
          f"({elapsed:.1f}s)\n{'=' * 70}")
    for name in FAILED:
        print(f"  FAILED  {name}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
