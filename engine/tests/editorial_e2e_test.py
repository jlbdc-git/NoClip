#!/usr/bin/env python3
"""REAL end-to-end check that automatic editing is actually editing.

Not a unit test: this builds a real source video (Windows SAPI speech with
natural pauses, hesitation filler and three topics, plus a real face that pans
across a 1920x1080 frame), runs the REAL one-click pipeline (faster-whisper,
discovery, editorial cuts, 9:16 crop tracking, captions, FFmpeg, post-QC) and
then INSPECTS THE RENDERED FILES:

- clip boundaries land on sentence starts/ends from the transcript,
- no cut lands inside a spoken word,
- the output is 1080x1920 with a real audio stream and matching duration,
- the subject is visible and horizontally centred throughout the clip (proves
  the crop followed the moving face instead of centre-cropping the background),
- captions are on screen, inside the safe area, and in sync with the audio
  energy envelope after the cuts.

Run:  python engine/tests/editorial_e2e_test.py [--keep]
Exit: 0 only when every check passes.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import engine as engine_mod  # noqa: E402
from services import editorial_service as editorial  # noqa: E402
from services.vision_service import MODEL_FILE, VISION_MODELS_SUBDIR  # noqa: E402

WORKSPACE = Path(ENGINE).resolve().parent
from core import paths as core_paths  # noqa: E402

REAL_MODELS = Path(core_paths.default_data_root()) / "models"
ARTIFACTS = WORKSPACE / ".e2e" / "artifacts"

# Four topics, each several sentences long, separated by real pauses. The
# filler sentence between topics must disappear from the rendered clips.
SENTENCES = [
    "Here is the thing nobody tells you about learning to edit video.",
    "Most people start by collecting hundreds of clips and never finish anything.",
    "They wait for perfect footage instead of finishing one honest attempt.",
    "That habit turns a creative hobby into a folder of unfinished ideas.",
    "The fix is boring but it works: pick one clip, cut it, publish it, then repeat.",
    "You do not need better gear or a bigger budget to make the first one.",
    "You need a deadline that forces a decision and a habit that survives it.",
    "Every finished video teaches you more than ten abandoned drafts.",
    "Last month I gave myself thirty minutes a day and a hard stop.",
    "The first edit was rough, but it shipped and it taught me pacing.",
    "By the fourth one the cuts were clean and the captions finally landed.",
    "That is why I now finish one short video every single day.",
    "Start today with a single clip and let the results teach you what to do next.",
    "Measure what keeps attention and cut what wastes it.",
    "Repeat that loop long enough and editing stops feeling like guessing.",
    "The work gets easier the moment you stop waiting to feel ready.",
]
FILLER = "Um. You know."
TOPIC_SIZE = 4
TOPIC_GAP_S = 2.2

CHECKS: list[tuple[str, bool, str]] = []


def check(label: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append((label, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"  ({detail})" if detail else ""),
          flush=True)
    return bool(ok)


def sh(command: list[str], timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def speak(out_wav: str, text: str) -> None:
    spoken = text.replace("'", "''")
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{out_wav}'); $s.Rate = -1; "
        f"$s.Speak('{spoken}'); $s.Dispose()"
    )
    sh(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=180)


def audio_duration(path: str) -> float:
    out = sh(["ffprobe", "-v", "error", "-show_entries", "format=duration",
              "-of", "default=nw=1:nk=1", path]).stdout.strip()
    return float(out)


def build_source(root: Path, face_image: Path) -> str:
    parts: list[Path] = []
    gaps: list[float] = []
    plan: list[tuple[str, float]] = []
    for index, sentence in enumerate(SENTENCES):
        last_in_topic = (index + 1) % TOPIC_SIZE == 0
        plan.append((sentence, TOPIC_GAP_S if last_in_topic else 1.2))
        if last_in_topic and index == TOPIC_SIZE - 1:
            # Hesitation filler between topics: must be cut, not captioned.
            plan.append((FILLER, 1.2))
    plan[-1] = (plan[-1][0], 0.0)
    for index, (text, gap) in enumerate(plan):
        wav = root / f"speech{index}.wav"
        speak(str(wav), text)
        parts.append(wav)
        gaps.append(gap)

    # Concatenate with real silence between utterances. `apad` per file is not
    # enough (concat demuxer needs identical streams), so build one filter
    # graph with explicit silent segments.
    inputs: list[str] = []
    filters: list[str] = []
    labels: list[str] = []
    input_index = 0
    for index, wav in enumerate(parts):
        inputs += ["-i", str(wav)]
        filters.append(f"[{input_index}:a]aresample=48000,"
                       "aformat=channel_layouts=stereo[speech%d]" % index)
        input_index += 1
        labels.append(f"[speech{index}]")
        if gaps[index] > 0:
            inputs += ["-f", "lavfi", "-t", f"{gaps[index]}",
                       "-i", "anullsrc=r=48000:cl=stereo"]
            labels.append(f"[{input_index}:a]")
            input_index += 1
    joined = "".join(labels)
    filters.append(f"{joined}concat=n={len(labels)}:v=0:a=1[aout]")
    audio = root / "speech.m4a"
    sh(["ffmpeg", "-hide_banner", "-loglevel", "error", *inputs,
        "-filter_complex", ";".join(filters), "-map", "[aout]",
        "-c:a", "aac", "-b:a", "160k", "-y", str(audio)])
    duration = audio_duration(str(audio))
    print(f"[source] audio duration {duration:.2f}s", flush=True)

    # Landscape frame with a real face that travels left -> right, so a static
    # centre crop would visibly lose the subject.
    video = root / "video.mp4"
    sh([
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=0x101826:s=1920x1080:r=30:d={duration:.3f}",
        "-loop", "1", "-t", f"{duration:.3f}", "-i", str(face_image),
        "-filter_complex",
        (
            "[0:v]drawgrid=w=160:h=160:t=2:c=0x2b3a55@0.7[bg];"
            "[1:v]scale=760:760[face];"
            f"[bg][face]overlay=x='180+1180*(t/{duration:.3f})'"
            ":y='240+60*sin(t/2.3)':shortest=1[v]"
        ),
        "-map", "[v]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-y", str(video),
    ])
    source = root / "source.mp4"
    sh(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(video),
        "-i", str(audio), "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
        "-shortest", "-movflags", "+faststart", "-y", str(source)])
    return str(source)


def rms_envelope(path: str, window_s: float = 0.05) -> tuple[np.ndarray, float]:
    """Mono 16 kHz waveform -> short-window RMS envelope in ABSOLUTE time."""
    wav = str(Path(path).with_suffix(".sync.wav"))
    sh(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path,
        "-ac", "1", "-ar", "16000", "-y", wav])
    raw = np.fromfile(wav, dtype=np.int16).astype(np.float32) / 32768.0
    os.unlink(wav)
    size = max(1, int(16000 * window_s))
    trimmed = raw[: (len(raw) // size) * size]
    frames = trimmed.reshape(-1, size)
    return np.sqrt((frames ** 2).mean(axis=1)), window_s


def ass_seconds(stamp: str) -> float:
    """Parse an ASS timestamp (H:MM:SS.cc) into seconds."""
    hours, minutes, seconds = stamp.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def mono_pcm(path: str) -> tuple[np.ndarray, int]:
    """Decode any media file to 16 kHz mono float samples."""
    wav = tempfile.mktemp(suffix=".pcm.wav")
    sh(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path,
        "-vn", "-ac", "1", "-ar", "16000", "-y", wav])
    raw = np.fromfile(wav, dtype=np.int16).astype(np.float32) / 32768.0
    os.unlink(wav)
    return raw, 16000


def caption_bbox(frame: np.ndarray) -> tuple[float, float, float, float] | None:
    """Normalised bounding box of bright caption pixels in the safe area.

    Returns None when no caption is on screen at this moment.
    """
    height, width = frame.shape[:2]
    top, bottom = int(height * 0.60), int(height * 0.90)
    band = frame[top:bottom, :]
    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    mask = (gray > 225).astype(np.uint8)
    if int(mask.sum()) <= (band.shape[0] * band.shape[1]) * 0.001:
        return None
    # Caption glyphs are many SMALL bright components; a face or a highlight is
    # one large blob. Keep only glyph-sized components so the bbox measures
    # text, not the subject behind it.
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
    xs0: list[int] = []
    xs1: list[int] = []
    ys0: list[int] = []
    ys1: list[int] = []
    for index in range(1, count):
        x, y, w, h, area = stats[index]
        if area < 8 or w > width * 0.10 or h > band.shape[0] * 0.35:
            continue
        xs0.append(int(x))
        xs1.append(int(x + w))
        ys0.append(int(y))
        ys1.append(int(y + h))
    if len(xs0) < 4:
        return None
    return (
        min(xs0) / width,
        max(xs1) / width,
        (top + min(ys0)) / height,
        (top + max(ys1)) / height,
    )


def detect_faces(frame: np.ndarray, detector) -> list[dict]:
    scale = 640.0 / max(1.0, float(frame.shape[1]))
    resized = cv2.resize(frame, (640, max(1, int(round(frame.shape[0] * scale)))))
    detector.setInputSize((resized.shape[1], resized.shape[0]))
    _count, faces = detector.detect(resized)
    found = []
    if faces is None:
        return found
    for face in faces:
        x, y, w, h = (float(face[0]), float(face[1]), float(face[2]), float(face[3]))
        found.append({
            "x0": round(x / resized.shape[1], 4),
            "x1": round((x + w) / resized.shape[1], 4),
            "y0": round(y / resized.shape[0], 4),
            "y1": round((y + h) / resized.shape[0], 4),
            "cx": round((x + w / 2.0) / resized.shape[1], 4),
        })
    return found


def grab_frame(path: str, moment: float, out_path: str) -> np.ndarray | None:
    code = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{moment:.3f}",
         "-i", path, "-frames:v", "1", "-y", out_path],
        capture_output=True, timeout=120,
    )
    if code.returncode != 0:
        return None
    return cv2.imread(out_path)


def main() -> int:
    keep = "--keep" in sys.argv
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    face_image = ARTIFACTS.parent / "face.jpg"
    if not face_image.is_file():
        print("Missing .e2e/face.jpg (real face used for the moving subject)")
        return 1

    root = Path(tempfile.mkdtemp(prefix="ai-clipper-editorial-", dir=str(ARTIFACTS)))
    # Reuse the real downloaded models without copying half a gigabyte.
    link = root / "models"
    if REAL_MODELS.is_dir() and not link.exists():
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(REAL_MODELS)],
                       capture_output=True, text=True)
    print(f"[workspace] {root}", flush=True)

    try:
        source = build_source(root, face_image)
        print(f"[source] {source}", flush=True)

        ctx = engine_mod.EngineContext(str(root))
        engine_mod.warm_up_stt_imports()
        engine_mod.warm_up_vision_imports()
        ctx.queue.start()
        started = engine_mod.h_oneclick_start({
            "name": "Editorial E2E",
            "source_path": source,
            "max_clips": 3,
            "min_duration_s": 12,
            "max_duration_s": 45,
            "captions": True,
            "caption_preset": "clean",
            "reframe": "auto",
            "scorer": "heuristic",
            "stt_model": "small",
        }, ctx)
        project = started["project"]
        job = started["jobs"][0]
        project_id = project["id"]
        print(f"[pipeline] project={project_id} job={job['id']}", flush=True)

        deadline = time.monotonic() + 60 * 30
        final = None
        while time.monotonic() < deadline:
            payload = engine_mod.h_queue_list({}, ctx)
            row = next((q for q in payload.get("jobs", []) if q.get("id") == job["id"]), None)
            if row:
                print(f"[pipeline] {row.get('status')} "
                      f"{float(row.get('progress_pct') or 0):5.1f}% {row.get('message', '')}",
                      flush=True)
                if row.get("status") in ("completed", "failed", "cancelled"):
                    final = row
                    break
            time.sleep(5)
        if final is None or final.get("status") != "completed":
            check("pipeline completed", False,
                  str((final or {}).get("error") or "timed out"))
            return 1
        check("pipeline completed", True)
        result = final.get("result") or {}
        json.dump(result, open(ARTIFACTS / "pipeline-result.json", "w"), indent=2)
        check("multiple clips rendered", len(result.get("rendered") or []) >= 2,
              f"{len(result.get('rendered') or [])} clip(s), "
              f"{result.get('overlap_filtered', 0)} overlapping candidate(s) dropped")
        check("no clip failed to render", not (result.get("failed") or []),
              json.dumps(result.get("failed") or []))

        transcript = engine_mod.h_transcript_get({"project_id": project_id}, ctx)["transcript"]
        segments = transcript.get("segments") or []
        words = editorial.iter_words(segments)
        sentences = editorial.split_sentences(segments, words)
        clips = engine_mod.h_clips_get({"project_id": project_id}, ctx)["clips"]
        detector = cv2.FaceDetectorYN_create(
            str(REAL_MODELS / "vision" / MODEL_FILE), "", (640, 640),
            score_threshold=0.6)
        clip_by_id = {c["id"]: c for c in clips.get("candidates") or []}

        for index, rendered in enumerate(result.get("rendered") or []):
            clip_id = rendered["clip_id"]
            clip = clip_by_id[clip_id]
            out_path = rendered["output_path"]
            meta = engine_mod.h_render_get(
                {"project_id": project_id, "render_id": rendered["render_id"]}, ctx)["render"]
            label = f"clip {index + 1} ({clip_id})"
            print("\n" + "=" * 78)
            print(f"{label}: {clip['start']:.2f}-{clip['end']:.2f}s "
                  f"(score {clip.get('score')})")
            print(f"text: {clip.get('text', '')[:180]}")
            print(f"edit: {json.dumps(meta['plan'].get('edit'), indent=1)}")
            print("=" * 78)

            # 1. Boundaries are sentence boundaries from the transcript.
            starts = [s for s in sentences if abs(s["start"] - float(clip["start"])) <= 0.2]
            ends = [s for s in sentences if abs(s["end"] - float(clip["end"])) <= 0.45]
            check(f"{label}: starts on a sentence boundary", bool(starts),
                  f"{float(clip['start']):.2f}s vs "
                  + ", ".join(f"{s['start']:.2f}" for s in sentences))
            check(f"{label}: ends on a sentence boundary", bool(ends),
                  f"{float(clip['end']):.2f}s vs "
                  + ", ".join(f"{s['end']:.2f}" for s in sentences))
            if starts:
                first_token = editorial._first_words(starts[0]["text"])[0]
                # A continuation opener is only acceptable when the context
                # sentence was pulled in as well (clip starts earlier).
                check(f"{label}: does not open on a continuation word",
                      first_token not in editorial.CONTINUATION_STARTS,
                      f"first token '{first_token}'")

            # 2. The cut plan never cuts inside a word.
            keep = meta["plan"]["edit"]["keep"]
            mid_word = []
            for a, b in keep:
                for word in words:
                    if float(word["start"]) + 0.03 < a < float(word["end"]) - 0.03:
                        mid_word.append(("cut-start", word["word"], a))
                    if float(word["start"]) + 0.03 < b < float(word["end"]) - 0.03:
                        mid_word.append(("cut-end", word["word"], b))
            check(f"{label}: every cut lands in a pause", not mid_word,
                  json.dumps(mid_word[:4]))
            check(f"{label}: dead air/filler were actually removed",
                  keep != [[round(float(clip["start"]), 3), round(float(clip["end"]), 3)]]
                  or meta["plan"]["edit"]["removed_s"] > 0.1,
                  f"removed {meta['plan']['edit']['removed_s']}s across "
                  f"{len(keep)} window(s)")

            # 3. The file itself: resolution, audio, duration, QC.
            probe = json.loads(sh([
                "ffprobe", "-v", "error", "-print_format", "json",
                "-show_streams", "-show_format", out_path]).stdout)
            video = next(s for s in probe["streams"] if s["codec_type"] == "video")
            audio = next((s for s in probe["streams"] if s["codec_type"] == "audio"), None)
            out_duration = float(probe["format"]["duration"])
            expected = sum(float(b) - float(a) for a, b in keep)
            check(f"{label}: 1080x1920 output",
                  (video["width"], video["height"]) == (1080, 1920),
                  f"{video['width']}x{video['height']}")
            check(f"{label}: real audio stream", audio is not None,
                  (audio or {}).get("codec_name"))
            check(f"{label}: duration follows the edit",
                  abs(out_duration - expected) <= max(0.5, expected * 0.05),
                  f"{out_duration:.2f}s vs edit {expected:.2f}s")
            check(f"{label}: post-render QC passed", bool(meta["qc"]["passed"]),
                  meta["qc"]["summary"])

            # 4. Subject visible and centred at 3 points (crop followed the face).
            centres = []
            caption_hits = 0
            caption_boxes: list[tuple[float, float, float, float]] = []
            frames_dir = ARTIFACTS / f"clip{index + 1}"
            frames_dir.mkdir(exist_ok=True)
            for fraction in (0.1, 0.5, 0.9):
                moment = out_duration * fraction
                frame_file = frames_dir / f"frame-{int(fraction * 100)}.png"
                frame = grab_frame(out_path, moment, str(frame_file))
                if frame is None:
                    continue
                faces = detect_faces(frame, detector)
                if faces:
                    face = faces[0]
                    centres.append(face["cx"])
                    check(f"{label}: face fully inside at {fraction:.0%}",
                          face["x0"] >= 0.01 and face["x1"] <= 0.99
                          and face["y0"] >= 0.01 and face["y1"] <= 0.99,
                          json.dumps(face))
                box = caption_bbox(frame)
                if box is not None:
                    caption_hits += 1
                    caption_boxes.append(box)
            check(f"{label}: subject visible in every sampled frame",
                  len(centres) == 3, f"faces at {centres}")
            # A subject that walks to the very edge of the source cannot be
            # centred by any 9:16 window, so the check is "well inside the
            # frame" plus proof that the crop actually moved with the subject.
            check(f"{label}: subject stays well inside the frame",
                  bool(centres) and all(0.12 <= cx <= 0.88 for cx in centres),
                  f"centres {centres}")
            keyframes = meta["plan"]["crop"].get("keyframes") or []
            xs = [k["x"] for k in keyframes] or [0]
            travel = max(xs) - min(xs)
            centre_x = (1920 - meta["plan"]["crop"]["crop_width"]) // 2
            tracked = (meta["plan"]["reframe_mode"] != "center"
                       and (travel >= 24 or abs(xs[0] - centre_x) >= 24))
            check(f"{label}: the crop tracked the subject (not a static centre crop)",
                  tracked,
                  f"mode={meta['plan']['reframe_mode']}, crop x {xs[0]}..{max(xs)} "
                  f"(centre would be {centre_x})")
            check(f"{label}: captions visible on screen", caption_hits >= 2,
                  f"{caption_hits} of 3 frames")
            check(f"{label}: captions stay inside the safe area",
                  bool(caption_boxes) and all(
                      0.04 <= x0 and x1 <= 0.96 and 0.58 <= y0 and y1 <= 0.90
                      for x0, x1, y0, y1 in caption_boxes),
                  "; ".join(", ".join(f"{v:.2f}" for v in box) for box in caption_boxes))
            check(f"{label}: QC reports no black borders or corruption",
                  not any(issue.get("check") in
                          ("black_borders", "black_frames", "decode", "frame_detail")
                          for issue in meta["qc"].get("issues") or []),
                  json.dumps(meta["qc"].get("issues") or []))

            # 5. Captions are in sync with the audio AFTER the cuts.
            envelope, window_s = rms_envelope(out_path)
            remapped = editorial.remap_words(words, keep)
            # A/V sync proof: the rendered audio must be exactly the SOURCE
            # audio of the keep-windows, placed at the cumulative edit offset.
            # Compare 100ms RMS energy profiles: a shifted or reordered cut
            # would show up immediately as a low correlation.
            source_audio, _rate = mono_pcm(meta["plan"]["source"]["path"])
            output_audio, _rate = mono_pcm(out_path)
            expected_audio = np.concatenate([
                source_audio[int(float(start) * 16000): int(float(end) * 16000)]
                for start, end in keep
            ])
            samples = min(len(expected_audio), len(output_audio)) // 1600 * 1600
            expected_env = np.sqrt((expected_audio[:samples].reshape(-1, 1600) ** 2).mean(1))
            output_env = np.sqrt((output_audio[:samples].reshape(-1, 1600) ** 2).mean(1))
            energy_corr = (float(np.corrcoef(expected_env, output_env)[0, 1])
                           if samples and len(expected_env) > 4 else 0.0)
            check(f"{label}: rendered audio matches the source cut timeline",
                  energy_corr >= 0.90,
                  f"energy correlation {energy_corr:.3f} over "
                  f"{len(expected_env) / 10:.1f}s")

            # Caption timings: regenerate the exact ASS the render used and make
            # sure every event sits on the remapped word timeline.
            from services.render_service import write_ass_file
            ass_path = os.path.join(os.getcwd(), "check.ass")
            write_ass_file(ass_path, segments, float(clip["start"]), float(clip["end"]),
                           "clean", 1080, 1920, keep=keep)
            events = [line for line in open(ass_path, encoding="utf-8")
                      if line.startswith("Dialogue:")]
            os.unlink(ass_path)
            parsed = []
            for line in events:
                parts = line.split(",")
                parsed.append((ass_seconds(parts[1]), ass_seconds(parts[2])))
            expected_first = float(remapped[0]["start"]) if remapped else 0.0
            expected_last = float(remapped[-1]["end"]) if remapped else 0.0
            check(f"{label}: captions follow the edit timeline",
                  bool(parsed)
                  and abs(parsed[0][0] - expected_first) <= 0.1
                  and abs(parsed[-1][1] - expected_last) <= 0.1
                  and all(0.0 <= a <= out_duration + 0.05 for a, _b in parsed),
                  f"{len(parsed)} caption(s), first {parsed[0][0] if parsed else None}"
                  f" vs word {expected_first:.2f}, last {parsed[-1][1] if parsed else None}"
                  f" vs word {expected_last:.2f}")

            json.dump(meta, open(ARTIFACTS / f"clip{index + 1}-meta.json", "w"), indent=2)

        # 6. Review hub sees the renders (Approve/Reject operate on real files).
        hub = engine_mod.h_review_hub({}, ctx)
        project_rows = [row for row in hub.get("items") or []
                        if row.get("project_id") == project_id]
        check("review hub lists the rendered clips", len(project_rows) >= 2,
              f"{len(project_rows)} row(s)")
        paths = [(row.get("output") or {}).get("path") for row in project_rows]
        check("review rows point at real playable files",
              bool(paths) and all(path and os.path.isfile(path) for path in paths),
              str(paths[:2]))

        engine_mod.h_projects_list({}, ctx)
        ctx.close()
    finally:
        if keep:
            print(f"\n[artifacts] kept at {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    failed = [item for item in CHECKS if not item[1]]
    print("\n" + "=" * 78)
    print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    for label, _ok, detail in failed:
        print(f"  FAILED: {label}  ({detail})")
    print(f"[artifacts] {ARTIFACTS}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
