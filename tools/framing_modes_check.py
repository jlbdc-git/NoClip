"""Render real clips through every FRAMING STYLE and measure the files.

This is deliberately narrow: it does not re-run the 9-category validation.
It answers only the questions a user would ask of the new setting:

  * does Preserve Full Frame really keep the whole picture (no crop, no
    stretch, no artificial black bars) while still producing a playable 9:16
    file that QC accepts?
  * does Fullscreen Crop really fill the frame, and does it refuse a crop
    that would cut an important face (falling back to full frame with a
    recorded reason) instead of shipping the sliced-face defect?
  * does Smart Auto differ from Preserve, i.e. is the setting wired to the
    renderer rather than being decorative?
  * is the choice persisted on the project and read back by the renderer?

Everything runs through the real engine RPC (oneclick -> render.start), the
real FFmpeg, the real YuNet detector and the real QC. Frames are written to
.e2e/framing/modes/ for visual inspection, and report.json records what was
measured so the numbers can be re-checked without trusting this script.

Usage:
    python tools/framing_modes_check.py [--media NAME[,NAME]] [--preset NAME]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from real_world_validation import (  # noqa: E402
    Engine,
    _vision,
    face_audit,
    prepare_local,
    probe,
)

MODES = ("smart", "preserve", "fullscreen")
OUT = os.path.join(ROOT, ".e2e", "framing", "modes")
MEDIA = os.path.join(ROOT, ".e2e", "rw", "media")
DEFAULT_MEDIA = ("two_person", "single_person")


def log(message):
    print(message, flush=True)


def frame_at(path, at, dest):
    """Extract one frame as PNG so a human can look at exactly what QC saw."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", "%.3f" % at, "-i", path,
         "-frames:v", "1", dest],
        check=True,
    )
    return dest


def pixel_stats(path, at, tag):
    """Measure what is actually on screen at `at` seconds.

    pillar_rows is the honest test for a black side bar: on a row-by-row basis,
    the outer 2% of the image is near-black *while* the content just inside it
    is bright. Dark footage (where the whole frame is dim) therefore cannot be
    mistaken for a pillar, and the blurred backdrop of Preserve Full Frame is
    not counted either, because it sits top/bottom rather than beside content.
    """
    import cv2  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    probe_path = os.path.join(OUT, "_frame_%s.png" % tag)
    frame_at(path, at, probe_path)
    img = cv2.imread(probe_path, cv2.IMREAD_COLOR)
    if img is None:
        return {"decoded": False}
    luma = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    height, width = luma.shape
    outer = max(1, int(width * 0.02))
    inner = max(outer + 1, int(width * 0.10))
    band = luma[int(height * 0.05):int(height * 0.95), :]
    left_bar = (band[:, :outer].mean(axis=1) < 16) & (
        band[:, outer:inner].mean(axis=1) > 60)
    right_bar = (band[:, -outer:].mean(axis=1) < 16) & (
        band[:, -inner:-outer].mean(axis=1) > 60)
    return {
        "decoded": True,
        "width": int(width),
        "height": int(height),
        "black_fraction": round(float((band < 16).mean()), 4),
        "mean_luma": round(float(luma.mean()), 1),
        "left_pillar_rows": round(float(left_bar.mean()), 3),
        "right_pillar_rows": round(float(right_bar.mean()), 3),
        "_array": luma,
    }


def frame_difference(a, b):
    import numpy as np  # noqa: PLC0415

    if a is None or b is None or a.shape != b.shape:
        return None
    return round(float(np.abs(a.astype("int16") - b.astype("int16")).mean()), 2)


def render_once(engine, project_id, clip_id, style, preset, label):
    started = engine.call("render.start", {
        "project_id": project_id,
        "clip_id": clip_id,
        "options": {
            "captions": True,
            "caption_preset": "clean",
            "reframe": style,
            "content_preset": preset,
        },
    })
    job = engine.wait_job(started["job"]["id"], method="jobs.get")
    if job.get("status") != "completed":
        raise RuntimeError("%s render failed: %s" % (label, job.get("message")))
    # renders.list is the authority on which id was written, and render.get
    # returns exactly the record the GUI reads.
    renders = engine.call("renders.list", {"project_id": project_id})["renders"]
    if not renders:
        raise RuntimeError("%s produced no render record" % label)
    return engine.call("render.get", {
        "project_id": project_id,
        "render_id": renders[0]["id"],
    })["render"]


def measure(record, style, service, detector):
    plan = record.get("plan") or {}
    qc = record.get("qc") or {}
    path = (record.get("output") or {}).get("path") or ""
    duration = float((record.get("clip") or {}).get("duration_s") or 0)
    at = max(1.0, duration * 0.4)
    stats = pixel_stats(path, at, style)
    array = stats.pop("_array", None)
    audit = face_audit(path, service, detector, max(1.0, duration))
    frames = [frame_at(path, at, os.path.join(OUT, "%s_t40.png" % style))]
    row = {
        "render_id": record.get("id"),
        "path": path,
        "reframe_mode": plan.get("reframe_mode"),
        "framing_style": plan.get("framing_style"),
        "requested": plan.get("requested_reframe"),
        "content_preset": plan.get("content_preset"),
        "fallback_reason": plan.get("fallback_reason"),
        "fallback": plan.get("fallback"),
        "crop": plan.get("crop"),
        "content_rect": plan.get("content_rect"),
        "safety": plan.get("safety"),
        "qc": {"passed": qc.get("passed"), "summary": qc.get("summary"),
               "hard_failures": qc.get("hard_failures"),
               "issues": [i.get("check") for i in (qc.get("issues") or [])]},
        "pixels": stats,
        "faces": audit,
        "frames": frames,
        "_array": array,
    }
    log("  %-10s mode=%-8s crop=%s qc=%s sliced=%s pillar_rows=%.3f/%.3f" % (
        style, row["reframe_mode"], (row["crop"] or {}).get("width"),
        qc.get("passed"), audit.get("sliced_boxes"),
        stats.get("left_pillar_rows") or 0, stats.get("right_pillar_rows") or 0))
    return row


def run_media(engine, service, detector, media_name, preset, checks, report):
    source = os.path.join(MEDIA, media_name + ".mp4")
    if not os.path.isfile(source):
        raise SystemExit("missing media: " + source + " (run tools/fetch_validation_media.py)")
    info = probe(source)
    log("\n=== %s: %sx%s, %.1fs, preset=%s" % (
        media_name, info["width"], info["height"], info["duration"], preset))
    source_faces = face_audit(source, service, detector, max(1.0, info["duration"]))
    log("source faces: max=%s sliced=%s (of %s samples)" % (
        source_faces.get("max_faces"), source_faces.get("sliced_boxes"),
        source_faces.get("samples")))

    entry = {"media": media_name, "source": info, "source_faces": source_faces,
             "modes": {}}
    started = engine.call("oneclick.start", {
        "name": "framing-%s-%s" % (media_name, time.strftime("%H%M%S")),
        "source_path": source,
        "max_clips": 1,
        "min_duration_s": 5,
        "max_duration_s": 20,
        "framing_style": "smart",
        "content_preset": preset,
        "captions": True,
        "caption_preset": "clean",
    })
    project_id = started["project"]["id"]
    job = engine.wait_job(started["jobs"][0]["id"])
    result = job.get("result") or {}
    rendered = result.get("rendered") or []
    entry["project_id"] = project_id
    entry["oneclick"] = {"status": job.get("status"),
                         "clips_found": result.get("clips_found"),
                         "selected": result.get("selected_count"),
                         "rendered": len(rendered)}
    log("oneclick: %s, clips=%s selected=%s rendered=%s" % (
        job.get("status"), result.get("clips_found"),
        result.get("selected_count"), len(rendered)))
    if not rendered:
        raise RuntimeError("%s: oneclick produced no render: %s"
                           % (media_name, job.get("message") or result))

    # The project must carry what the UI wrote...
    project = engine.call("projects.get", {"id": project_id})["project"]
    framing = project.get("framing") or {}
    entry["project_framing"] = framing
    checks.append({
        "media": media_name, "check": "project stores the framing choice",
        "passed": framing.get("style") == "smart"
        and framing.get("content_preset") == preset,
        "detail": framing,
    })

    clip_id = rendered[0].get("clip_id")
    clip_entries = []
    for clip in rendered:
        clip_id = clip.get("clip_id")
        modes = {}
        for style in MODES:
            if style == "smart":
                record = engine.call("render.get", {
                    "project_id": project_id,
                    "render_id": clip["render_id"],
                })["render"]
            else:
                log("rendering %s ..." % style)
                record = render_once(engine, project_id, clip_id, style, preset, style)
            modes[style] = measure(record, style, service, detector)
            # ...and the renderer must read it back when the option is omitted.
            if style == "smart":
                plan = modes[style]
                checks.append({
                    "media": media_name,
                    "check": "renderer uses the project's saved style by default",
                    "passed": plan.get("framing_style") == "smart",
                    "detail": {"framing_style": plan.get("framing_style")},
                })
        clip_entries.append({"clip_id": clip_id, "modes": modes})
    entry["clips"] = clip_entries
    return entry, checks


def evaluate(entry, checks, wiring):
    """Turn one media's measurements into pass/fail safety facts."""
    media = entry["media"]
    source_faces = entry["source_faces"]

    def check(name, passed, detail):
        checks.append({"media": media, "check": name, "passed": bool(passed),
                       "detail": detail})
        log("  %s %s: %s" % ("PASS" if passed else "FAIL", name, detail))

    for clip in entry["clips"]:
        modes = clip["modes"]
        preserve = modes["preserve"]
        full = modes["fullscreen"]
        smart = modes["smart"]

        check("Preserve Full Frame never crops",
              preserve["reframe_mode"] == "fit",
              {"reframe_mode": preserve["reframe_mode"],
               "crop": preserve["crop"]})
        check("Preserve Full Frame keeps every face the source had",
              (preserve["faces"].get("max_faces") or 0)
              >= (source_faces.get("max_faces") or 0),
              {"preserve": preserve["faces"].get("max_faces"),
               "source": source_faces.get("max_faces")})
        check("Preserve Full Frame passes QC",
              preserve["qc"]["passed"] is True, preserve["qc"])
        check("Preserve Full Frame has no artificial side bar",
              max(preserve["pixels"].get("left_pillar_rows") or 0,
                  preserve["pixels"].get("right_pillar_rows") or 0) < 0.4,
              preserve["pixels"])

        for style, row in (("Smart Auto", smart), ("Fullscreen Crop", full)):
            cropped = row["reframe_mode"] in ("face", "content", "center")
            fell_back = row["reframe_mode"] == "fit" and bool(row["fallback_reason"])
            check("%s resolves to a crop or a recorded fallback" % style,
                  cropped or fell_back,
                  {"mode": row["reframe_mode"],
                   "fallback": row["fallback_reason"]})
            check("%s slices no face in the finished file" % style,
                  (row["faces"].get("sliced_boxes") or 0) == 0, row["faces"])
            check("%s passes QC" % style, row["qc"]["passed"] is True, row["qc"])
            if cropped:
                crop = row["crop"] or {}
                rect = row["content_rect"] or {}
                crop_width = crop.get("crop_width")
                xs = [float(k.get("x") or 0)
                      for k in (crop.get("keyframes") or [])]
                inside = bool(crop_width and xs) and all(
                    x >= (rect.get("x") or 0)
                    and x + crop_width <= (rect.get("x") or 0)
                    + (rect.get("width") or 0) for x in xs)
                check("%s stays inside the usable picture (no black pillar)" % style,
                      inside, {"crop": crop, "content_rect": rect})
                check("%s has no hard black side bar" % style,
                      max(row["pixels"].get("left_pillar_rows") or 0,
                          row["pixels"].get("right_pillar_rows") or 0) < 0.2,
                      row["pixels"])
                wiring.append({"media": media, "style": style,
                               "mode": row["reframe_mode"],
                               "diff_vs_preserve": frame_difference(
                                   row["_array"], preserve["_array"])})
            else:
                check("%s records why the crop was rejected" % style,
                      bool(row["fallback_reason"]), row["fallback_reason"])

        # The reproduced sliced-face defect: the planner picked a crop, the
        # drawn path audit rejected it, and the delivered file is whole.
        check("a sliced crop is rejected instead of shipped",
              not (smart.get("safety") or {}).get("sliced_frames")
              or smart["reframe_mode"] == "fit",
              {"safety": smart.get("safety"),
               "mode": smart["reframe_mode"]})
        check("the delivered file shows no sliced face",
              all((m["faces"].get("sliced_boxes") or 0) == 0
                  for m in modes.values()),
              {style: m["faces"].get("sliced_boxes") for style, m in modes.items()})


def main():
    media_arg = None
    if "--media" in sys.argv:
        media_arg = sys.argv[sys.argv.index("--media") + 1]
    preset = "general"
    if "--preset" in sys.argv:
        preset = sys.argv[sys.argv.index("--preset") + 1]
    names = (media_arg.split(",") if media_arg else list(DEFAULT_MEDIA))
    os.makedirs(OUT, exist_ok=True)
    prepare_local()

    service_cls, detector = _vision()
    service = service_cls.__new__(service_cls)  # detector helpers only
    engine = Engine()
    engine.call("ping")
    report = {"preset": preset, "media": [], "checks": [], "wiring": []}

    try:
        for name in names:
            entry, checks = run_media(engine, service, detector, name, preset,
                                      report["checks"], report)
            evaluate(entry, report["checks"], report["wiring"])
            report["media"].append(entry)
            for clip in entry["clips"]:
                for mode in clip["modes"].values():
                    mode.pop("_array", None)

        # Wiring: a setting that never changes a file is decorative. Require at
        # least one accepted crop whose pixels differ from the full picture.
        wiring = report["wiring"]
        report["checks"].append({
            "media": "all",
            "check": "the framing style changes the rendered pixels",
            "passed": any((w.get("diff_vs_preserve") or 0) > 4.0 for w in wiring),
            "detail": wiring,
        })
        log("%s the framing style changes the rendered pixels: %s" % (
            "PASS" if report["checks"][-1]["passed"] else "FAIL", wiring))
    finally:
        report["verdict"] = ("PASS" if report["checks"]
                             and all(c["passed"] for c in report["checks"])
                             else "FAIL")
        with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
        engine.proc.kill()
        log("\nverdict: %s" % report["verdict"])

    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
