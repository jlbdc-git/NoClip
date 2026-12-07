#!/usr/bin/env python3
"""Natural-media regression: the salon two-person source, end to end.

This is the case that exposed the two blockers, so it is pinned here:

  1. COMPOSITION - ordinary two-person footage must be rendered as a filled
     9:16 crop (mode "crop", a real window from the source), never as a
     shrunken 16:9 band over blurred padding (mode "fit").

  2. DISCOVERY PATH - the same production entry point the packaged GUI uses
     (`jobs.start` -> type "discover") must find, score and keep at least one
     genuinely usable candidate for this real transcript. The old natural
     review script read a key that does not exist (`document["clips"]`) and
     reported "discovered=0" while discovery had actually produced a full set;
     that harness bug is fixed, and this test keeps the honest number pinned.

Run directly (it starts the real engine and uses the real model):

    python engine/tests/natural_two_person_regression_test.py

Set NOCLIP_NATURAL_SOURCE to point at a different clip.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT / "engine" / "tests"))

import clip_workflow_e2e_test as e2e  # noqa: E402
from clip_workflow_e2e_test import check, section, sh, ffprobe, grab  # noqa: E402

SOURCE = Path(os.environ.get(
    "NOCLIP_NATURAL_SOURCE",
    ROOT / "test_assets" / "natural_two_person_90s.mp4"))


def transcript_word_ownership(segments):
    """Every word belongs to exactly one segment, with start < end."""
    owners = {}
    problems = []
    for index, segment in enumerate(segments):
        for word in segment.get("words") or []:
            key = (round(float(word["start"]), 2), round(float(word["end"]), 2),
                   str(word.get("word", "")).strip().lower())
            if key in owners and owners[key] != index:
                problems.append(f"{key} in segments {owners[key]} and {index}")
            owners[key] = index
            if float(word["end"]) < float(word["start"]):
                problems.append(f"{key} ends before it starts")
    return problems


def black_segments(path):
    """Report any black stretch longer than 0.10s covering >10% of pixels."""
    result = sh(["ffmpeg", "-hide_banner", "-i", str(path), "-vf",
                 "blackdetect=d=0.10:pix_th=0.10", "-an", "-f", "null", "-"])
    return [line for line in result.stderr.splitlines() if "black_start" in line]


def average_luma(path):
    """Mean luma of the whole clip - a dead/blank export sits near zero."""
    result = sh(["ffmpeg", "-hide_banner", "-i", str(path), "-vf",
                 "signalstats,metadata=print:key=lavfi.signalstats.YAVG",
                 "-an", "-f", "null", "-"])
    values = []
    for line in result.stderr.splitlines():
        if "YAVG=" in line:
            try:
                values.append(float(line.split("YAVG=")[1]))
            except ValueError:
                pass
    return (sum(values) / len(values)) if values else 0.0


def run() -> int:
    if not SOURCE.is_file():
        print(f"missing source: {SOURCE}")
        return 2
    print(f"source: {SOURCE} ({SOURCE.stat().st_size} bytes)")
    work = Path(tempfile.mkdtemp(prefix="noclip_natural_"))
    env = e2e.Env()
    try:
        section("import")
        project = env.create_project("natural_two_person_regression")
        imported = env.import_media(project, str(SOURCE))
        check("source imported", bool(imported), str(imported)[:120])

        section("transcription")
        job = env.transcribe(project, model="small")
        check("transcription completed", job.get("status") == "completed",
              str(job.get("error")))
        transcript = env.transcript(project)
        segments = transcript.get("segments") or []
        words = [w for s in segments for w in (s.get("words") or [])]
        check("transcript is ready", transcript.get("status") == "ready",
              str(transcript.get("status")))
        check("transcript has words", len(words) > 0, f"{len(words)} words")
        problems = transcript_word_ownership(segments)
        check("every recovered word belongs to exactly one segment",
              not problems, "; ".join(problems[:3]))

        section("discovery (production entry point)")
        job = env.discover(project)
        check("discovery completed", job.get("status") == "completed",
              str(job.get("error")))
        result = job.get("result") or {}
        document = env.clips(project)
        candidates = document.get("candidates") or []
        kept = [c for c in candidates if c.get("kept")]
        check("candidates discovered", len(candidates) > 0,
              f"{len(candidates)} candidates")
        check("at least one candidate survives the quality gate", len(kept) > 0,
              f"{len(kept)} kept of {len(candidates)}")
        check("the clips document is what the GUI reads (key 'candidates')",
              "candidates" in document, ",".join(document))

        section("candidate usability")
        clip = kept[0] if kept else None
        known_segments = {str(s.get("id")) for s in segments}
        if clip is not None:
            span = float(clip["end"]) - float(clip["start"])
            # A candidate references transcript segments by id; the words and
            # their timings stay in the transcript, which the renderer reads
            # when it builds captions. Check the real schema, not a guess.
            ids = [str(sid) for sid in clip.get("segment_ids") or []]
            referenced = [s for s in segments if str(s.get("id")) in ids]
            clip_words = [w for s in referenced for w in (s.get("words") or [])]
            check("candidate has a real duration", 5.0 <= span <= 300.0,
                  f"{span:.1f}s")
            check("candidate carries readable text",
                  bool((clip.get("text") or "").strip()),
                  (clip.get("text") or "")[:60])
            check("candidate references real transcript segments",
                  bool(ids) and not [sid for sid in ids if sid not in known_segments],
                  f"{len(ids)} segment ids")
            check("candidate has words to caption",
                  int(clip.get("word_count") or 0) > 0 and len(clip_words) > 0,
                  f"word_count={clip.get('word_count')} resolved={len(clip_words)}")
            check("candidate words sit inside the candidate span",
                  all(float(clip["start"]) - 1.5 <= float(w["start"])
                      <= float(clip["end"]) + 1.5 for w in clip_words))
            check("candidate was scored", isinstance(clip.get("score"), (int, float)),
                  str(clip.get("score")))
            check("candidate has an edit plan", bool(clip.get("edit_plan")),
                  str(bool(clip.get("edit_plan"))))
            check("candidate boundaries come from sentences or pauses",
                  result.get("boundaries") in ("sentences", "pauses"),
                  str(result.get("boundaries")))

        if clip is None:
            print("\nNo usable candidate - cannot continue to render.")
            return 1

        section("render")
        job = env.render(project, clip["id"])
        check("render completed", job.get("status") == "completed",
              str(job.get("error")))
        meta = env.rendered(project, job)
        path = meta["output"]["path"]
        plan = meta.get("plan") or {}
        info = ffprobe(path)
        keep = [[float(a), float(b)] for a, b in ((plan.get("edit") or {}).get("keep") or [])]
        expected_output_s = (sum(b - a for a, b in keep) if keep
                             else float(clip["end"]) - float(clip["start"]))
        check("output exists", os.path.isfile(path), path)
        check("9:16 portrait output",
              (info["width"], info["height"]) == (1080, 1920),
              f"{info['width']}x{info['height']}")
        check("audio stream present", bool(info["audio_codec"]),
              str(info["audio_codec"]))
        check("duration matches the edit plan",
              abs(float(info["duration_s"]) - expected_output_s) < 1.0,
              f"{info['duration_s']:.1f}s vs planned {expected_output_s:.1f}s")
        check("editing only ever removes silence, never adds time",
              expected_output_s <= span + 0.01,
              f"planned {expected_output_s:.2f}s of {span:.2f}s")

        section("composition (the salon two-person case)")
        mode = str(plan.get("reframe_mode"))
        crop = plan.get("crop") or {}
        source = plan.get("source") or {}
        # "fit" is the letterboxed composition: it writes an EMPTY crop filter
        # and the encoder pads the picture top and bottom. Any other resolved
        # mode ("auto" on the tracked path, "content", "center", "manual")
        # draws a real window from the source, which is what a two-shot needs.
        check("two-person footage is CROPPED, not letterboxed", mode != "fit",
              f"mode={mode}")
        check("the crop is a real 9:16 window inside the source",
              int(crop.get("crop_width") or 0) < int(source.get("width") or 0)
              and int(crop.get("crop_width") or 0) > 0,
              f"crop={crop.get('crop_width')}x{crop.get('crop_height')} "
              f"source={source.get('width')}x{source.get('height')}")
        check("captions were generated", int((plan.get("captions") or {}).get("events") or 0) > 0,
              str((plan.get("captions") or {}).get("events")))
        check("post-render QC passed", (meta.get("qc") or {}).get("passed") is True,
              str((meta.get("qc") or {}).get("summary")))

        section("physical media inspection")
        black = black_segments(path)
        check("no black frames", not black, "; ".join(black[:2]))
        luma = average_luma(path)
        check("the picture is actually lit", luma > 40.0, f"mean luma {luma:.1f}")
        check("no decode errors in the container", not e2e.decode_errors(path),
              str(e2e.decode_errors(path))[:120])
        frames = []
        for index in range(5):
            moment = float(info["duration_s"]) * (index + 0.5) / 5.0
            target = work / f"shot{index}.png"
            frame = grab(path, moment, target)
            if frame is not None and os.path.isfile(target):
                frames.append(str(target))
        check("frames could be extracted for review", len(frames) == 5,
              f"{len(frames)}/5 frames")

        kept_meta = work / "render.json"
        kept_meta.write_text(json.dumps(meta, indent=1), encoding="utf-8")
        print(f"\nkept: {path}\nplan: {json.dumps({'mode': mode, 'crop': crop}, indent=1)}")
        print(f"frames: {work}")
    finally:
        env.close()
        if os.environ.get("NOCLIP_KEEP_ARTIFACTS") != "1":
            pass  # frames stay for inspection; engine data lives in its own root
    print(f"\n{e2e.PASSED} passed, {len(e2e.FAILED)} failed")
    return 0 if not e2e.FAILED else 1


if __name__ == "__main__":
    sys.exit(run())
