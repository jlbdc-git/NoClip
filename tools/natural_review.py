#!/usr/bin/env python3
"""Run the real pipeline over natural footage and keep the results for review.

This is not an assertion suite (engine/tests covers correctness). It processes a
real video with the real models and leaves the clips, their plans and transcript
on disk so the output can be watched, measured and judged.

    python tools/natural_review.py test_assets/natural/talking_head_90s.mp4

Results land in `.e2e/natural/out/<name>/`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine"
sys.path.insert(0, str(ENGINE))
sys.path.insert(0, str(ENGINE / "tests"))

import clip_workflow_e2e_test as e2e  # noqa: E402


def probe(path: Path) -> dict:
    return e2e.ffprobe(path)


def frames(path: Path, folder: Path, count: int = 5) -> list[Path]:
    info = probe(path)
    duration = float(info.get("duration_s") or 1.0)
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for index in range(count):
        moment = duration * (index + 0.5) / count
        target = folder / f"f{index}.png"
        e2e.sh(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss",
                f"{moment:.3f}", "-i", str(path), "-frames:v", "1",
                "-vf", "scale=270:480", "-y", str(target)])
        out.append(target)
    strip = folder / "strip.png"
    if out:
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
        for image in out:
            args += ["-i", str(image)]
        args += ["-filter_complex", f"hstack=inputs={len(out)}", "-y", str(strip)]
        e2e.sh(args)
    return out + [strip]


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    source = Path(sys.argv[1]).resolve()
    if not source.is_file():
        print(f"missing source: {source}")
        return 2
    name = source.stem
    out_dir = ROOT / ".e2e" / "natural" / "out" / name
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    env = e2e.Env()
    try:
        project = env.create_project(name)
        env.import_media(project, str(source))
        job = env.transcribe(project, model="small")
        if job.get("status") != "completed":
            print("transcription failed:", job.get("error"))
            return 1
        transcript = env.transcript(project)
        segments = transcript.get("segments") or []
        text = " ".join((s.get("text") or "").strip() for s in segments)
        (out_dir / "transcript.json").write_text(
            json.dumps(transcript, indent=1), encoding="utf-8")
        (out_dir / "transcript.txt").write_text(text, encoding="utf-8")

        # Word-level duplication anywhere in the transcript is a defect: the
        # caption and preview text is built from these words.
        doubled = []
        words = [w for s in segments for w in (s.get("words") or [])]
        for a, b in zip(words, words[1:]):
            if (a.get("word", "").strip().lower() == b.get("word", "").strip().lower()
                    and b["start"] - a["start"] < 0.5):
                doubled.append(b.get("word"))
        print(f"segments={len(segments)} words={len(words)} doubled={len(doubled)}")

        job = env.discover(project)
        if job.get("status") != "completed":
            print("discovery failed:", job.get("error"))
            return 1
        # The clips document stores its rows under "candidates" (the key the
        # packaged GUI and the A-H suite both read). This script used to read
        # `document["clips"]`, a key that never exists, so every asset reported
        # "clips discovered=0" even though discovery had produced a full set.
        document = env.clips(project)
        (out_dir / "clips.json").write_text(json.dumps(document, indent=1), encoding="utf-8")
        candidates = document.get("candidates") or []
        rows = [c for c in candidates if c.get("kept")]
        stats = document.get("stats") or {}
        print(f"clips discovered={len(rows)} kept "
              f"(candidates={len(candidates)} filtered={stats.get('filtered_out', 0)} "
              f"quality_rejected={stats.get('rejected_by_quality', 0)} "
              f"boundaries={stats.get('boundaries')})")
        if not rows:
            print("no kept candidate: nothing to review")
            return 1
        # Candidates reference transcript segments by id; the words themselves
        # (and therefore the caption timings) live in the transcript, which the
        # renderer reads at render time. So usability is checked against the
        # real schema: text, span, word count and resolvable segment ids.
        known_segments = {str(s.get("id")) for s in segments}
        unusable = []
        for clip in rows:
            span = float(clip["end"]) - float(clip["start"])
            missing = [sid for sid in map(str, clip.get("segment_ids") or [])
                       if sid not in known_segments]
            if not (clip.get("text_preview") or clip.get("text") or "").strip():
                unusable.append(f"{clip['id']}: empty text")
            elif span < 5.0:
                unusable.append(f"{clip['id']}: only {span:.1f}s")
            elif int(clip.get("word_count") or 0) <= 0:
                unusable.append(f"{clip['id']}: no words in the span")
            elif missing:
                unusable.append(f"{clip['id']}: unknown segment ids {missing[:3]}")
        if unusable:
            print("unusable candidates:", "; ".join(unusable))
            return 1
        for clip in rows:
            print(f"  usable {clip['id']}: {float(clip['end']) - float(clip['start']):.1f}s "
                  f"{(clip.get('text') or '')[:70].replace(chr(10), ' ')}")

        for index, clip in enumerate(rows[:3]):
            job = env.render(project, clip["id"])
            if job.get("status") != "completed":
                print(f"render {clip['id']} failed:", job.get("error"))
                continue
            meta = env.rendered(project, job)
            path = Path(meta["output"]["path"])
            dest = out_dir / f"{clip['id']}.mp4"
            shutil.copy2(path, dest)
            (out_dir / f"{clip['id']}.json").write_text(
                json.dumps(meta, indent=1), encoding="utf-8")
            loud = e2e.loudness(dest)
            info = probe(dest)
            print(f"  {clip['id']}: {info['width']}x{info['height']} "
                  f"{info['duration_s']:.1f}s reframe={meta.get('plan', {}).get('reframe_mode')} "
                  f"lufs={loud.get('integrated_lufs')} qc={(meta.get('qc') or {}).get('passed')}")
            frames(dest, out_dir / f"{clip['id']}_frames")
    finally:
        env.close()
    print(f"results: {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
