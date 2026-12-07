#!/usr/bin/env python3
"""REAL-VIDEO quality benchmark for the one-click pipeline.

This is NOT a unit test. It takes real footage, runs the REAL product path
(import -> faster-whisper -> clip discovery -> editorial cut plan -> 9:16
reframe + face tracking -> captions -> audio treatment -> FFmpeg -> post-QC)
and then INSPECTS the rendered MP4 itself:

  * frames at 0/25/50/75/100% (plus a dense window for motion),
  * face visibility and framing safety (head/chin/side cut off),
  * caption presence and safe-area compliance,
  * sharpness (blur from an extreme upscale is the #1 real-world defect),
  * frozen / black frames,
  * camera jitter and oscillation,
  * integrated loudness and true peak of the rendered audio.

Every clip gets an honest 0-10 score per dimension and a verdict:

  9.0+   PUBLISH READY
  8.0+   MINOR MANUAL EDIT
  7.0+   NEEDS REVIEW
  <7.0   REJECT

Usage:
    python engine/tests/real_video_quality_test.py                 # all test_assets/*
    python engine/tests/real_video_quality_test.py --video x.mp4   # one file
    python engine/tests/real_video_quality_test.py --clips 3 --keep

Exit code 0 only when every clip is at least "needs review" and no hard
technical defect was found.
"""
from __future__ import annotations

import argparse
import json
import os
import re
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
from services.vision_service import MODEL_FILE  # noqa: E402

WORKSPACE = Path(ENGINE).resolve().parent
from core import paths as core_paths  # noqa: E402

REAL_MODELS = Path(core_paths.default_data_root()) / "models"
TEST_ASSETS = WORKSPACE / "test_assets"
ARTIFACTS = WORKSPACE / ".e2e" / "artifacts" / "real-video"

VERDICTS = ((9.0, "PUBLISH READY"), (8.0, "MINOR MANUAL EDIT"),
            (7.0, "NEEDS REVIEW"), (0.0, "REJECT"))


# --------------------------------------------------------------------------- io
def sh(command, timeout=900):
    return subprocess.run(command, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def probe(path):
    out = sh(["ffprobe", "-v", "error", "-show_entries",
              "format=duration,size:stream=codec_type,codec_name,width,height,"
              "r_frame_rate,channels", "-of", "json", str(path)]).stdout
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return {}
    video = next((s for s in data.get("streams", [])
                  if s.get("codec_type") == "video"), {})
    audio = next((s for s in data.get("streams", [])
                  if s.get("codec_type") == "audio"), {})
    return {
        "duration_s": float((data.get("format") or {}).get("duration") or 0),
        "size_bytes": int((data.get("format") or {}).get("size") or 0),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name"),
        "audio_channels": int(audio.get("channels") or 0),
    }


def grab(path, moment, out_path):
    sh(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, moment):.3f}",
        "-i", str(path), "-frames:v", "1", "-y", str(out_path)], timeout=120)
    return cv2.imread(str(out_path))


# ------------------------------------------------------------------- detectors
def make_detector():
    model = REAL_MODELS / "vision" / MODEL_FILE
    if not model.is_file():
        return None
    return cv2.FaceDetectorYN_create(str(model), "", (640, 640), score_threshold=0.6)


def faces_in(frame, detector):
    """Normalised faces (x0,y0,x1,y1,cx,cy,w,h) for one BGR frame."""
    if detector is None or frame is None:
        return []
    scale = 640.0 / max(1.0, float(frame.shape[1]))
    resized = cv2.resize(frame, (640, max(1, int(round(frame.shape[0] * scale)))))
    detector.setInputSize((resized.shape[1], resized.shape[0]))
    found, rows = detector.detect(resized)
    if rows is None:
        return []
    height, width = resized.shape[:2]
    out = []
    for row in rows:
        x, y, w, h = (float(row[0]), float(row[1]), float(row[2]), float(row[3]))
        out.append({
            "x0": round(max(0.0, x / width), 4), "y0": round(max(0.0, y / height), 4),
            "x1": round(min(1.0, (x + w) / width), 4),
            "y1": round(min(1.0, (y + h) / height), 4),
            "cx": round((x + w / 2.0) / width, 4),
            "cy": round((y + h / 2.0) / height, 4),
            "w": round(w / width, 4), "h": round(h / height, 4),
            "score": round(float(row[-1]), 3),
        })
    # YuNet returns implausible boxes on busy/blurred frames (e.g. one box
    # spanning two people). A real face is roughly upright, not enormous, and
    # confidently detected; anything else would turn into a fake framing
    # defect, so it is discarded.
    out = [
        f for f in out
        if f["score"] >= 0.75 and f["h"] <= 0.60 and f["w"] > 0.0
        and 0.45 <= (f["w"] / max(1e-6, f["h"])) <= 1.9
    ]
    out.sort(key=lambda f: -f["w"] * f["h"])
    return out


def sharpness(frame):
    """Variance of the Laplacian: high-frequency energy, scale-normalised."""
    if frame is None:
        return 0.0
    resized = cv2.resize(frame, (480, int(480 * frame.shape[0] / frame.shape[1])))
    gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    return round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2)


def caption_band(margin_v=260, font_size=54):
    """Vertical band (normalised) where the ASS style actually draws text.

    Measuring a fixed 0.55-0.95 band catches white shirts and street lights.
    The style puts its baseline `margin_v` px from the bottom of the 1920px
    frame and grows upward by about 1.15x the font size per line, so only that
    strip is inspected.
    """
    line = 1.18 * font_size
    bottom_px = margin_v - 0.35 * font_size
    top_px = margin_v + 2.15 * line
    return (max(0.0, 1.0 - top_px / 1920.0), min(1.0, 1.0 - bottom_px / 1920.0),
            line / 1920.0)


def caption_present(frame, band=None):
    """True when bright, achromatic text-like pixels sit in the caption band.

    Presence only. Exact glyph geometry is measured from the ASS layout by the
    renderer's own QC; guessing it from pixels misfires on bright artwork.
    """
    if frame is None:
        return False
    top_frac, bottom_frac, _line = band or caption_band()
    height = frame.shape[0]
    band = frame[int(height * top_frac):int(height * bottom_frac), :]
    if band.size == 0:
        return False
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    mask = (hsv[:, :, 2] > 228) & (hsv[:, :, 1] < 40)
    return bool(mask.sum() > band.shape[0] * band.shape[1] * 0.004)


def caption_bbox(frame, band=None):
    """Normalised bbox of bright glyph-like components inside the caption band."""
    if frame is None:
        return None
    top_frac, bottom_frac, line_frac = band or caption_band()
    height, width = frame.shape[:2]
    top, bottom = int(height * top_frac), int(height * bottom_frac)
    band = frame[top:bottom, :]
    if band.size == 0:
        return None
    # Captions are BRIGHT and ACHROMATIC (white text); bright saturated artwork,
    # street lights and white shirts with colour cast are not. Filtering on
    # saturation is what keeps a cartoon vault or a sunset from reading as
    # overflowing text.
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 2] > 225) & (hsv[:, :, 1] < 42)).astype(np.uint8)
    if int(mask.sum()) <= band.shape[0] * band.shape[1] * 0.0008:
        return None
    count, _labels, stats, _c = cv2.connectedComponentsWithStats(mask, 8)
    xs0, xs1, ys0, ys1 = [], [], [], []
    min_h = max(3, int(line_frac * height * 0.30))
    max_h = max(min_h + 1, int(line_frac * height * 1.60))
    for index in range(1, count):
        x, y, w, h, area = stats[index]
        # Glyph-sized only: a shirt or a light is one large blob.
        if area < 8 or h < min_h or h > max_h or w > width * 0.14:
            continue
        xs0.append(int(x)); xs1.append(int(x + w))
        ys0.append(int(y)); ys1.append(int(y + h))
    if len(xs0) < 6:
        return None
    # Glyphs on a caption line share one x-height; bright artwork does not.
    heights = [y1 - y0 for y0, y1 in zip(ys0, ys1)]
    median = float(np.median(heights))
    if median <= 0:
        return None
    consistent = sum(1 for h in heights if abs(h - median) <= median * 0.45)
    if consistent < len(heights) * 0.7:
        return None
    box = {
        "x0": round(min(xs0) / width, 4), "x1": round(max(xs1) / width, 4),
        "y0": round((top + min(ys0)) / height, 4),
        "y1": round((top + max(ys1)) / height, 4),
    }
    # Text is a wide but bounded block; a scattered field of highlights that
    # spans the whole width is not a caption.
    width_span = box["x1"] - box["x0"]
    if width_span < 0.06 or width_span > 0.94:
        return None
    if abs((box["x0"] + box["x1"]) / 2.0 - 0.5) > 0.22:
        return None
    return box


def borders(frame):
    """Detect real letterbox/pillarbox bars: near-black, flat rows/cols at edges.

    A night sky is dark but NOT flat, and a bar must appear on both opposite
    edges. Requiring both is what stops real footage from being flagged.
    """
    empty = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
    if frame is None:
        return empty
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
    row_mean, row_std = gray.mean(axis=1), gray.std(axis=1)
    col_mean, col_std = gray.mean(axis=0), gray.std(axis=0)

    def bar(means, stds):
        count = 0
        for mean, std in zip(means, stds):
            if mean < 9.0 and std < 1.4:
                count += 1
            else:
                break
        return round(count / len(means), 4)

    found = {"top": bar(row_mean, row_std),
             "bottom": bar(row_mean[::-1], row_std[::-1]),
             "left": bar(col_mean, col_std),
             "right": bar(col_mean[::-1], col_std[::-1])}
    if not ((found["top"] > 0.02 and found["bottom"] > 0.02)
            or (found["left"] > 0.02 and found["right"] > 0.02)):
        return empty
    return found


def loudness(path):
    """Integrated LUFS + true peak from FFmpeg's EBU R128 meter."""
    out = sh(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
              "-af", "ebur128=peak=true", "-f", "null", "-"], timeout=600)
    text = out.stderr or ""
    summary = text[text.rfind("Summary:"):] if "Summary:" in text else text
    integrated = re.search(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", summary)
    peak = re.search(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", summary)
    lra = re.search(r"LRA:\s*(-?\d+(?:\.\d+)?)\s*LU", summary)
    return {
        "integrated_lufs": float(integrated.group(1)) if integrated else None,
        "true_peak_dbfs": float(peak.group(1)) if peak else None,
        "lra": float(lra.group(1)) if lra else None,
    }


# ------------------------------------------------------------------ inspection
def inspect_clip(out_path, source_path, clip, meta, detector, tmp_dir, label):
    """Measure the rendered file itself and return a findings dict."""
    info = probe(out_path)
    duration = info.get("duration_s") or 0.0
    findings = {"label": label, "path": str(out_path), "info": info,
                "issues": [], "frames": [], "score": {}}

    def issue(kind, detail, severe=False):
        findings["issues"].append({"kind": kind, "detail": detail, "severe": severe})

    if (info["width"], info["height"]) != (1080, 1920):
        issue("resolution", f"{info['width']}x{info['height']}", True)

    # Caption band from the preset that was actually burned, not a guess.
    from services.render_service import CAPTION_PRESETS
    plan_captions = (meta.get("plan") or {}).get("captions") or {}
    preset = CAPTION_PRESETS.get(str(plan_captions.get("preset") or "clean"),
                                 CAPTION_PRESETS["clean"])
    band = caption_band(int(preset.get("margin_v") or 260),
                        int(preset.get("font_size") or 54))

    # --- frame samples: 0/25/50/75/100% of the clip -----------------------
    moments = [0.02, 0.25, 0.50, 0.75, 0.98]
    sharp_values, face_series, captions_seen = [], [], 0
    for fraction in moments:
        moment = max(0.0, min(duration - 0.05, duration * fraction))
        frame = grab(out_path, moment, tmp_dir / f"{label}_{int(fraction*100)}.png")
        if frame is None:
            issue("frame", f"could not decode frame at {moment:.2f}s", True)
            continue
        faces = faces_in(frame, detector)
        caption = caption_present(frame, band)
        bar = borders(frame)
        sharp = sharpness(frame)
        sharp_values.append(sharp)
        if caption:
            captions_seen += 1
        biggest = faces[0] if faces else None
        if biggest:
            face_series.append({"t": round(moment, 2), "cx": biggest["cx"],
                                "cy": biggest["cy"], "h": biggest["h"],
                                "y0": biggest["y0"], "y1": biggest["y1"],
                                "x0": biggest["x0"], "x1": biggest["x1"]})
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        entry = {
            "t": round(moment, 2), "fraction": fraction, "sharpness": sharp,
            "faces": len(faces),
            "face": ({k: biggest[k] for k in ("x0", "y0", "x1", "y1", "cx", "cy", "w", "h")}
                     if biggest else None),
            "caption": caption, "borders": bar,
            "mean_luma": round(float(gray.mean()), 1),
            "luma_std": round(float(gray.std()), 1),
        }
        findings["frames"].append(entry)

        # A dark night shot is content; a BLANK frame is flat. Requiring both a
        # near-black mean and almost no variation is what tells them apart -
        # mean luma alone flagged a real moonlit close-up as a fatal defect.
        if entry["mean_luma"] < 9.0 and entry["luma_std"] < 4.0:
            issue("black_frame",
                  f"{moment:.2f}s flat black (luma {entry['mean_luma']}, "
                  f"std {entry['luma_std']})", True)
        max_bar = max(bar.values())
        if max_bar > 0.04:
            issue("borders", f"{moment:.2f}s bar {max_bar:.2%}", max_bar > 0.12)
        # Geometry: the caption band vs the detected face box. No pixel
        # guessing - a face that reaches into the caption strip will have text
        # drawn over it whatever the artwork behind it looks like.
        if biggest and biggest["y1"] > band[0] + 0.005:
            issue("caption_over_face",
                  f"{moment:.2f}s face reaches to y={biggest['y1']:.2f}, "
                  f"caption band starts at {band[0]:.2f}")

    # --- framing safety over the sampled faces ----------------------------
    if face_series:
        top_cut = [f for f in face_series if f["y0"] <= 0.005]
        chin_cut = [f for f in face_series if f["y1"] >= 0.995]
        side_cut = [f for f in face_series if f["x0"] <= 0.004 or f["x1"] >= 0.996]
        tiny = [f for f in face_series if f["h"] < 0.07]
        huge = [f for f in face_series if f["h"] > 0.85]
        if top_cut:
            issue("head_cut", f"{len(top_cut)}/{len(face_series)} samples touch the top edge", True)
        if chin_cut:
            issue("chin_cut", f"{len(chin_cut)}/{len(face_series)} samples touch the bottom edge")
        if side_cut:
            issue("subject_cut", f"{len(side_cut)}/{len(face_series)} samples touch a side edge", True)
        if tiny:
            issue("subject_tiny", f"{len(tiny)}/{len(face_series)} samples have a tiny face")
        if huge:
            issue("subject_huge", f"{len(huge)}/{len(face_series)} samples are over-cropped")
    findings["faces_found"] = len(face_series)

    # --- jitter / oscillation on the face centre --------------------------
    if len(face_series) >= 4:
        deltas = [face_series[i + 1]["cx"] - face_series[i]["cx"]
                  for i in range(len(face_series) - 1)]
        reversals = sum(1 for i in range(len(deltas) - 1)
                        if deltas[i] * deltas[i + 1] < 0 and abs(deltas[i]) > 0.04)
        findings["camera"] = {
            "cx_series": [f["cx"] for f in face_series],
            "max_step": round(max(abs(d) for d in deltas), 3),
            "reversals": reversals,
        }
        if reversals >= 3:
            issue("jitter", f"{reversals} direction reversals across the clip")

    # --- frozen frames ----------------------------------------------------
    mid_a = grab(out_path, max(0.0, duration * 0.5),
                 tmp_dir / f"{label}_fz_a.png")
    mid_b = grab(out_path, max(0.0, duration * 0.5) + 0.2,
                 tmp_dir / f"{label}_fz_b.png")
    if mid_a is not None and mid_b is not None and mid_a.shape == mid_b.shape:
        diff = float(np.abs(mid_a.astype(np.int16) - mid_b.astype(np.int16)).mean())
        findings["frozen_diff"] = round(diff, 2)
        if diff < 0.35:
            issue("frozen", f"0.2s apart frames differ by only {diff:.2f}", True)

    # --- captions ---------------------------------------------------------
    findings["captions_seen"] = captions_seen
    plan = meta.get("plan") or {}
    caption_events = int((plan.get("captions") or {}).get("events") or 0)
    findings["caption_events"] = caption_events
    if (plan.get("captions") or {}).get("enabled") and caption_events == 0:
        issue("captions_missing", "captions enabled but no events were written", True)
    if caption_events > 0 and captions_seen == 0:
        issue("captions_invisible",
              f"{caption_events} events but no caption pixels in any sampled frame")

    # --- sharpness vs the upscale factor ---------------------------------
    plan_source = plan.get("source") or {}
    src_w = int(plan_source.get("width") or 0)
    src_h = int(plan_source.get("height") or 0)
    # In fit mode the whole picture is scaled to 1080 wide; only a real crop
    # magnifies by 1080/crop_width.
    crop_w = (src_w if plan.get("reframe_mode") == "fit"
              else int(round(min(src_w, src_h * 9.0 / 16.0))))
    upscale = round(1080.0 / max(1, crop_w), 2)
    findings["upscale_factor"] = upscale
    findings["sharpness_values"] = sharp_values
    findings["sharpness_median"] = round(float(np.median(sharp_values)), 2) if sharp_values else 0.0
    if upscale >= 2.5 and findings["sharpness_median"] < 60:
        issue("soft_picture",
              f"{upscale}x upscale from {crop_w}px, sharpness {findings['sharpness_median']}")

    # --- audio ------------------------------------------------------------
    audio = loudness(out_path)
    findings["audio"] = audio
    if not info.get("audio_codec"):
        issue("audio_missing", "no audio stream", True)
    else:
        lufs = audio.get("integrated_lufs")
        peak = audio.get("true_peak_dbfs")
        if lufs is None:
            issue("audio_unmeasured", "could not measure loudness")
        elif not -19.0 <= lufs <= -9.0:
            issue("audio_loudness", f"{lufs:.1f} LUFS is outside the platform range", True)
        elif not -16.5 <= lufs <= -12.0:
            issue("audio_loudness", f"{lufs:.1f} LUFS is off the -14 target")
        if peak is not None and peak > -0.5:
            issue("audio_peak", f"true peak {peak:.1f} dBFS is too hot")

    # --- edit / duration --------------------------------------------------
    edit = plan.get("edit") or {}
    expected = float((meta.get("clip") or {}).get("duration_s")
                     or clip.get("duration_s") or 0)
    findings["edit"] = {
        "keep": edit.get("keep"), "cuts": edit.get("cuts"),
        "removed_s": edit.get("removed_s"), "applied": edit.get("applied"),
        "expected_s": round(expected, 2), "actual_s": round(duration, 2),
    }
    if expected and abs(duration - expected) > max(0.8, expected * 0.08):
        issue("duration", f"{duration:.2f}s rendered vs {expected:.2f}s planned", True)
    findings["qc"] = meta.get("qc") or {}
    if not findings["qc"].get("passed", True):
        issue("post_qc", "post-render QC failed: "
              + ", ".join(findings["qc"].get("hard_failures") or []), True)
    # Caption geometry comes from the renderer's own ASS layout measurement, not
    # from guessing at pixels - bright artwork is not a caption.
    layout = ((findings["qc"].get("captions") or {}).get("layout") or {})
    for item in layout.get("issues") or []:
        check = str(item.get("check") or "caption")
        issue(check, str(item.get("detail") or ""),
              check in (layout.get("hard_failures") or []))
    findings["reframe_mode"] = plan.get("reframe_mode")
    findings["track_points"] = (meta.get("plan") or {}).get("track_points")
    return findings


def score_clip(findings, clip):
    """Honest 0-10 subscores from the measurements above."""
    severe = any(i["severe"] for i in findings["issues"])
    frames = findings["frames"]
    with_face = [f for f in frames if f["face"]]
    caption_frames = [f for f in frames if f["caption"]]

    # FRAMING: face visible, safely inside, reasonable size, stable.
    framing = 10.0
    if frames and not with_face:
        framing = 3.0
    else:
        if len(with_face) < len(frames):
            framing -= 2.5 * (1 - len(with_face) / max(1, len(frames)))
        for f in with_face:
            face = f["face"]
            if face["y0"] <= 0.01:
                framing -= 3.0
            if face["y1"] >= 0.99:
                framing -= 1.5
            if face["x0"] <= 0.005 or face["x1"] >= 0.995:
                framing -= 3.0
            if face["h"] < 0.08:
                framing -= 2.0
            if face["h"] > 0.8:
                framing -= 2.0
        reversals = (findings.get("camera") or {}).get("reversals", 0)
        if reversals >= 3:
            framing -= 1.5
    framing = max(0.0, min(10.0, framing))

    # CAPTIONS: written, visible on screen, and inside the safe area.
    captions = 10.0
    if findings["caption_events"] == 0:
        captions = 0.0
    elif not caption_frames:
        captions = 2.0
    else:
        layout = ((findings.get("qc") or {}).get("captions") or {}).get("layout") or {}
        for item in layout.get("issues") or []:
            captions -= 3.0
        captions = max(0.0, captions)

    # AUDIO: measured loudness and peak.
    audio = findings["audio"]
    lufs = audio.get("integrated_lufs")
    peak = audio.get("true_peak_dbfs")
    if lufs is None:
        audio_score = 4.0
    else:
        audio_score = 10.0 - min(6.0, abs(lufs + 14.0) * 1.2)
        if peak is not None and peak > -0.5:
            audio_score -= 3.0
    audio_score = max(0.0, min(10.0, audio_score))

    # VISUAL: sharpness, borders, black/frozen frames.
    visual = 10.0
    median = findings["sharpness_median"]
    if findings["upscale_factor"] >= 2.0:
        visual -= min(4.0, (findings["upscale_factor"] - 2.0) * 1.2)
    if median < 40:
        visual -= 3.0
    elif median < 80:
        visual -= 1.5
    for item in findings["issues"]:
        if item["kind"] in ("black_frame", "frozen", "borders", "resolution", "soft_picture"):
            visual -= 3.0 if item["severe"] else 1.5
    visual = max(0.0, min(10.0, visual))

    # BOUNDARIES / PACING / CONTEXT come from the editorial block if present.
    editorial_block = clip.get("editorial") or {}
    components = editorial_block.get("components") or {}

    def comp(name, default=6.0):
        value = components.get(name)
        return max(0.0, min(10.0, float(value) / 10.0)) if value is not None else default

    def edge(name):
        # `start`/`end` are top-level editorial fields, not score components;
        # reading them from `components` silently scored every clip 6/10.
        value = editorial_block.get(name)
        if value is None:
            value = components.get(name)
        return max(0.0, min(10.0, float(value) / 10.0)) if value is not None else 6.0

    boundaries = (edge("start") + edge("end")) / 2.0
    # PACING is what the VIEWER hears: the editorial ratio is measured on the
    # untouched window, but the render removes those pauses. Scoring the source
    # ratio made a clip that ships tight look dead because it used to be slow.
    raw_silence = float(editorial_block.get("silence_ratio") or 0.0)
    planned = float(findings["edit"].get("expected_s") or 0.0)
    removed = float(findings["edit"].get("removed_s") or 0.0)
    kept = max(1.0, planned - removed)
    residual = max(0.0, raw_silence * planned - removed)
    pacing = max(0.0, min(10.0, (100.0 - (residual / kept) * 150.0) / 10.0))
    hook = comp("hook", 5.0)
    context = comp("standalone", comp("focus", 6.0))
    if not clip.get("editorial"):
        hook = boundaries = pacing = context = 5.0

    naturalness = 10.0
    if severe:
        naturalness -= 3.0
    cuts = findings["edit"].get("cuts") or 0
    duration = max(1.0, findings["info"].get("duration_s") or 1.0)
    if cuts / (duration / 60.0) > 12:      # more than 12 cuts per minute
        naturalness -= 2.0
    if (findings["edit"].get("removed_s") or 0) / max(1.0, duration) > 0.45:
        naturalness -= 2.0
    naturalness = max(0.0, min(10.0, naturalness))

    scores = {"HOOK": hook, "CONTEXT": context, "BOUNDARIES": boundaries,
              "PACING": pacing, "FRAMING": framing, "CAPTIONS": captions,
              "AUDIO": audio_score, "VISUAL": visual, "NATURALNESS": naturalness}
    weights = {"HOOK": 1.3, "CONTEXT": 1.5, "BOUNDARIES": 1.2, "PACING": 1.0,
               "FRAMING": 1.6, "CAPTIONS": 1.0, "AUDIO": 1.1, "VISUAL": 1.0,
               "NATURALNESS": 0.9}
    total = sum(scores[k] * weights[k] for k in scores) / sum(weights.values())
    if severe:
        total = min(total, 6.9)      # a hard defect can never look publish ready
    scores["OVERALL"] = round(total, 1)
    for key in list(scores):
        if key != "OVERALL":
            scores[key] = round(scores[key], 1)
    for threshold, verdict in VERDICTS:
        if total >= threshold:
            scores["VERDICT"] = verdict
            break
    return scores


# ---------------------------------------------------------------------- runner
def run_one(video: Path, args, detector, report):
    print("\n" + "=" * 78)
    print(f"VIDEO: {video.name}")
    print("=" * 78, flush=True)
    root = Path(tempfile.mkdtemp(prefix=f"real-{video.stem[:14]}-", dir=str(ARTIFACTS)))
    link = root / "models"
    if REAL_MODELS.is_dir() and not link.exists():
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(REAL_MODELS)],
                       capture_output=True, text=True) if os.name == "nt" else \
            link.symlink_to(REAL_MODELS, target_is_directory=True)

    ctx = engine_mod.EngineContext(str(root))
    engine_mod.warm_up_stt_imports()
    engine_mod.warm_up_vision_imports()
    ctx.queue.start()
    started = engine_mod.h_oneclick_start({
        "name": f"Real {video.stem[:20]}",
        "source_path": str(video),
        "max_clips": args.clips,
        "min_duration_s": 15,
        "max_duration_s": 60,
        "captions": True,
        "caption_preset": "clean",
        "reframe": "auto",
        "scorer": args.scorer,
        "stt_model": args.model,
    }, ctx)
    project_id = started["project"]["id"]
    job_id = started["jobs"][0]["id"]
    print(f"[pipeline] project={project_id} job={job_id}", flush=True)

    began = time.monotonic()
    final = None
    last = ""
    while time.monotonic() - began < args.timeout:
        payload = engine_mod.h_queue_list({}, ctx)
        row = next((q for q in payload.get("jobs", []) if q.get("id") == job_id), None)
        if row:
            line = f"{row.get('status')} {float(row.get('progress_pct') or 0):5.1f}% {row.get('message', '')}"
            if line != last:
                print(f"[pipeline] {line}", flush=True)
                last = line
            if row.get("status") in ("completed", "failed", "cancelled"):
                final = row
                break
        time.sleep(3)
    elapsed = round(time.monotonic() - began, 1)

    entry = {"video": video.name, "project_id": project_id, "elapsed_s": elapsed,
             "status": (final or {}).get("status"), "clips": []}
    result = (final or {}).get("result") or {}
    entry["pipeline"] = {
        "clips_found": result.get("clips_found"),
        "rejected_candidates": result.get("rejected_candidates"),
        "overlap_filtered": result.get("overlap_filtered"),
        "selected_count": result.get("selected_count"),
        "rendered": len(result.get("rendered") or []),
        "failed": result.get("failed") or [],
    }
    if not final or final.get("status") != "completed":
        entry["error"] = str((final or {}).get("error") or "timed out")
        print(f"[pipeline] FAILED: {entry['error']}", flush=True)
        report["videos"].append(entry)
        return entry

    clips = engine_mod.h_clips_get({"project_id": project_id}, ctx)["clips"]
    by_id = {c["id"]: c for c in clips.get("candidates") or []}
    tmp_dir = root / "frames"
    tmp_dir.mkdir(exist_ok=True)
    for index, rendered in enumerate(result.get("rendered") or []):
        clip = by_id.get(rendered["clip_id"], {})
        meta = engine_mod.h_render_get(
            {"project_id": project_id, "render_id": rendered["render_id"]}, ctx)["render"]
        label = f"c{index + 1:02d}"
        print(f"\n--- {label}: {clip.get('start', 0):.2f}-{clip.get('end', 0):.2f}s "
              f"score {clip.get('score')}", flush=True)
        text = (clip.get("text") or "").strip()
        print(f"    {text[:200]}", flush=True)
        findings = inspect_clip(Path(rendered["output_path"]), video, clip, meta,
                                detector, tmp_dir, label)
        scores = score_clip(findings, clip)
        findings["scores"] = scores
        findings["text"] = text[:600]
        findings["clip_id"] = rendered["clip_id"]
        findings["start"] = clip.get("start")
        findings["end"] = clip.get("end")
        entry["clips"].append(findings)
        print(f"    OVERALL {scores['OVERALL']}/10  {scores['VERDICT']}", flush=True)
        print("    " + "  ".join(f"{k}={v}" for k, v in scores.items()
                                 if k not in ("OVERALL", "VERDICT")), flush=True)
        for item in findings["issues"]:
            print(f"    ! {item['kind']}: {item['detail']}"
                  + ("  [FATAL]" if item["severe"] else ""), flush=True)
        if args.keep:
            keep_dir = ARTIFACTS / video.stem / label
            keep_dir.mkdir(parents=True, exist_ok=True)
            for png in tmp_dir.glob(f"{label}_*.png"):
                subprocess.run(["cp", str(png), str(keep_dir / png.name)])
    report["videos"].append(entry)
    return entry


def compare_baseline(path: str, report) -> list:
    """Flag real regressions against a recorded baseline run.

    Only things that matter: a video that used to render and now does not, a
    video that produced fewer clips, a clip that got materially worse, and any
    new fatal defect.
    """
    try:
        base = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"baseline unreadable ({exc})"]
    problems = []
    old = {v.get("video"): v for v in base.get("videos") or []}
    for video in report.get("videos") or []:
        name = video.get("video")
        previous = old.get(name)
        if previous is None:
            continue
        before = len(previous.get("clips") or [])
        now = len(video.get("clips") or [])
        if before > 0 and now < before:
            problems.append(f"{name}: {before} -> {now} rendered clip(s)")
        if video.get("status") != "completed" and previous.get("status") == "completed":
            problems.append(f"{name}: status was completed, now {video.get('status')}")
        old_clips = {c.get("label"): c for c in previous.get("clips") or []}
        for clip in video.get("clips") or []:
            was = old_clips.get(clip.get("label"))
            if was and clip["scores"]["OVERALL"] < was["scores"]["OVERALL"] - 1.0:
                problems.append(
                    f"{name} {clip['label']}: score {was['scores']['OVERALL']} -> "
                    f"{clip['scores']['OVERALL']}")
            was_fatal = any(i.get("severe") for i in was.get("issues") or [])
            now_fatal = any(i.get("severe") for i in clip.get("issues") or [])
            if now_fatal and not was_fatal:
                problems.append(f"{name} {clip['label']}: new fatal defect")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", action="append", default=[],
                        help="video to test (repeatable); default: test_assets/*.mp4")
    parser.add_argument("--clips", type=int, default=3)
    parser.add_argument("--model", default="small")
    parser.add_argument("--scorer", default="heuristic", choices=("heuristic", "llm"))
    parser.add_argument("--timeout", type=float, default=60 * 45)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--baseline", default="",
                        help="compare this run against a saved report")
    parser.add_argument("--save-baseline", default="",
                        help="write this run's report to a baseline path")
    args = parser.parse_args()

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    videos = [Path(v) for v in args.video] if args.video else sorted(TEST_ASSETS.glob("*.mp4"))
    if not videos:
        print(f"No videos found in {TEST_ASSETS}")
        return 1

    detector = make_detector()
    report = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "videos": []}
    began = time.monotonic()
    for video in videos:
        try:
            run_one(video, args, detector, report)
        except Exception as exc:  # noqa: BLE001 - one video must not kill the run
            import traceback
            traceback.print_exc()
            report["videos"].append({"video": video.name, "error": str(exc)})
    report["wall_clock_s"] = round(time.monotonic() - began, 1)
    out = ARTIFACTS / "report.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    everything = [c for v in report["videos"] for c in v.get("clips", [])]
    print("\n" + "=" * 78)
    print(f"REAL-VIDEO REPORT  ({len(report['videos'])} video(s), "
          f"{len(everything)} clip(s), {report['wall_clock_s']}s)")
    print("=" * 78)
    for video in report["videos"]:
        print(f"\n{video['video']}: status={video.get('status')} "
              f"found={ (video.get('pipeline') or {}).get('clips_found')} "
              f"selected={ (video.get('pipeline') or {}).get('selected_count')} "
              f"rendered={len(video.get('clips') or [])} "
              f"({video.get('elapsed_s')}s)")
        for clip in video.get("clips") or []:
            scores = clip["scores"]
            print(f"  {clip['label']}  {scores['OVERALL']:>4}/10  {scores['VERDICT']:<18}"
                  f" framing={scores['FRAMING']:<4} captions={scores['CAPTIONS']:<4}"
                  f" visual={scores['VISUAL']:<4} audio={scores['AUDIO']:<4}"
                  f" context={scores['CONTEXT']}")
            for item in clip["issues"]:
                if item["severe"]:
                    print(f"      FATAL {item['kind']}: {item['detail']}")
    print(f"\nReport: {out}")
    if args.save_baseline:
        target = Path(args.save_baseline)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Baseline saved: {target}")
    regressions = compare_baseline(args.baseline, report) if args.baseline else []
    for line in regressions:
        print(f"REGRESSION  {line}")
    if not everything:
        return 1
    worst = min(c["scores"]["OVERALL"] for c in everything)
    fatal = [i for c in everything for i in c["issues"] if i["severe"]]
    ok = worst >= 7.0 and not fatal and not regressions
    print(f"worst={worst}/10  fatal_defects={len(fatal)}  => {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
