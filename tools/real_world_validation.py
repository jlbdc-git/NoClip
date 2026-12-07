"""Real-world validation: run genuine footage through the product pipeline.

This is the repeatable procedure the baseline freeze depends on. For every
source in the validation set it drives the SAME path a user takes in the app:

    oneclick.start  (import -> transcribe -> discover -> select -> render)
    -> post-render QC as the product reports it
    -> an independent face audit of the rendered 9:16 file
    -> a review decision through the real review hub

Nothing is stubbed: the transcription, clip discovery, reframing, caption
burn-in, audio handling and QC all come from the engine under test.

    python tools/real_world_validation.py            # whole set
    python tools/real_world_validation.py --only two_person
    python tools/real_world_validation.py --engine-root LATEST_APPLICATION/engine

Outputs land in ``.e2e/rw``: ``report.json``, ``frames/<category>_*.jpg`` and a
printed summary. Each render is scored on the things a viewer notices -
subject inclusion, crop position/centring, blurred-fill choice, captions,
audio, duration, resolution, black frames.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE_ROOT = os.environ.get("NOCLIP_ENGINE_ROOT") or os.path.join(ROOT, "engine")
RW = os.path.join(ROOT, ".e2e", "rw")
MEDIA = os.path.join(RW, "media")
FRAMES = os.path.join(RW, "frames")
REPORT = os.path.join(RW, "report.json")

#: Real footage that already lives in the repository (no download needed).
LOCAL = [
    ("single_person", ".e2e/nat/src/science_speaks.webm"),
    ("single_person_archival", ".e2e/nat/src/barbara.webm"),
]

MAX_SECONDS = 45


class Engine:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(ENGINE_ROOT, "engine.py"),
             "--data-root", ROOT],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=open(os.path.join(RW, "engine_stderr.log"), "a",
                        encoding="utf-8"),
            text=True, bufsize=1)
        self.results = {}
        self.cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if "event" in message:
                continue
            with self.cond:
                self.results[str(message.get("id"))] = message
                self.cond.notify_all()

    def call(self, method, params=None, timeout=1800):
        rid = "r-%d" % time.monotonic_ns()
        self.proc.stdin.write(json.dumps(
            {"v": 1, "id": rid, "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        end = time.monotonic() + timeout
        with self.cond:
            while rid not in self.results:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(method)
                self.cond.wait(left)
            message = self.results.pop(rid)
        if "error" in message:
            raise RuntimeError("%s -> %s" % (method, message["error"]))
        return message.get("result") or {}

    def wait_job(self, job_id, timeout=3600, method="queue.get"):
        """Poll a QUEUE job (one-click runs through the persistent queue)."""
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            job = self.call(method, {"id": job_id})["job"]
            if job.get("status") in ("completed", "failed", "cancelled", "error"):
                return job
            message = job.get("message") or ""
            if message != last:
                print("    … %s" % message[:110], flush=True)
                last = message
            time.sleep(1.5)
        raise TimeoutError(job_id)


def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,width,height", "-show_entries", "format=duration",
         "-of", "json", path], capture_output=True, text=True).stdout
    data = json.loads(out or "{}")
    video = next((s for s in data.get("streams") or []
                  if s.get("codec_type") == "video"), {})
    audio = next((s for s in data.get("streams") or []
                  if s.get("codec_type") == "audio"), None)
    return {"width": video.get("width"), "height": video.get("height"),
            "duration": round(float((data.get("format") or {}).get("duration") or 0), 2),
            "has_audio": bool(audio)}


def prepare_local():
    """Trim the in-repo real footage to the same shape as the downloads."""
    os.makedirs(MEDIA, exist_ok=True)
    for category, rel in LOCAL:
        target = os.path.join(MEDIA, category + ".mp4")
        if os.path.isfile(target):
            continue
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-i", os.path.join(ROOT, rel),
            "-t", str(MAX_SECONDS), "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-b:a", "128k", target], check=True)
        print("prepared", target, flush=True)


def _vision():
    """Load the engine's detector exactly as the engine does."""
    sys.path.insert(0, ENGINE_ROOT)
    from services.vision_service import (VisionService,  # noqa: PLC0415
                                        warm_up_vision_imports)
    warm_up_vision_imports()
    import cv2  # noqa: PLC0415
    model = os.path.join(ROOT, "models", "vision",
                         "face_detection_yunet_2023mar.onnx")
    detector = cv2.FaceDetectorYN_create(model, "", (320, 320),
                                         score_threshold=0.6)
    return VisionService, detector


def face_audit(path, service, detector, duration):
    """Measure what the rendered file actually shows."""
    timestamps = [round(duration * (i + 0.5) / 8.0, 2) for i in range(8)]
    samples = service.detect_faces_at(detector, path, timestamps)
    with_faces = [s for s in samples if s["faces"]]
    boxes = [box for s in with_faces for box in s["boxes"]]
    trusted = [b for b in boxes if b.get("confidence", 1.0) >= 0.6]
    sliced = [b for b in trusted
              if b["cx"] - b["w"] / 2 <= 0.02 or b["cx"] + b["w"] / 2 >= 0.98
              or b["cy"] - b["h"] / 2 <= 0.005]
    offsets = [abs(s["cx_norm"] - 0.5) for s in with_faces if s["cx_norm"] is not None]
    return {
        "samples": len(samples),
        "face_frames": len(with_faces),
        "face_fraction": round(len(with_faces) / max(1, len(samples)), 2),
        "mean_faces": round(sum(s["faces"] for s in samples) / max(1, len(samples)), 2),
        "max_faces": max([s["faces"] for s in samples] or [0]),
        "sliced_boxes": len(sliced),
        "mean_face_height": round(max([b["h"] for b in trusted] or [0]), 3),
        "mean_centre_offset": round(sum(offsets) / len(offsets), 3) if offsets else None,
    }


def grab_frames(path, category, render_id, duration):
    out = []
    os.makedirs(FRAMES, exist_ok=True)
    for tag, at in (("t1", 1.0), ("t5", max(1.0, duration * 0.5)),
                    ("t9", max(1.5, duration - 0.6))):
        dest = os.path.join(FRAMES, "%s_%s_%s.jpg" % (category, render_id, tag))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.2f" % at,
                        "-i", path, "-frames:v", "1", "-vf", "scale=270:-2",
                        "-q:v", "5", dest], check=False)
        if os.path.isfile(dest):
            out.append(dest)
    return out


def audit_render(engine, project_id, record, category, service, detector, manifest):
    path = record.get("output_path") or ""
    renders = engine.call("renders.list", {"project_id": project_id})["renders"]
    full = next((r for r in renders
                 if r.get("id") == record.get("render_id")), {})
    qc = full.get("qc") or {}
    info = probe(path)
    duration = info["duration"] or 1.0
    audit = face_audit(path, service, detector, duration)
    mode = record.get("reframe_mode") or (full.get("plan") or {}).get("reframe_mode")
    licence = manifest.get(category, {})
    row = {
        "category": category,
        "source": licence.get("title") or licence.get("source"),
        "licence": licence.get("license"),
        "render_id": record.get("render_id"),
        "clip_id": record.get("clip_id"),
        "output": path,
        "reframe_mode": mode,
        "resolution": "%sx%s" % (info["width"], info["height"]),
        "duration_s": duration,
        "audio_present": bool((qc.get("audio") or {}).get("present")),
        "audio_duration_s": (qc.get("audio") or {}).get("duration_s"),
        "caption_events": (qc.get("captions") or {}).get("events"),
        "caption_layout": (qc.get("captions") or {}).get("layout"),
        "blackdetect_hard_failures": qc.get("hard_failures") or [],
        "decode_errors": qc.get("decode_errors"),
        "qc_passed": bool(qc.get("passed")),
        "qc_summary": qc.get("summary"),
        "qc_issues": qc.get("issues") or [],
        "edit": qc.get("edit") or {},
        "faces": audit,
        "frames": grab_frames(path, category, str(record.get("render_id")), duration),
    }
    # A crop of a scene with people should still show a face; a fit is fine
    # either way because the whole frame is visible.
    source_had_faces = bool(licence.get("faces_expected", True))
    defects = []
    # Edge-clipping only means something when the picture is cropped. A "fit"
    # render shows the whole frame over a blurred backdrop, so nothing is cut
    # and an off-centre face is normal.
    if mode == "crop":
        if source_had_faces and audit["face_frames"] == 0:
            defects.append("crop contains no detectable face")
        if audit["sliced_boxes"] > 0:
            defects.append("%d face(s) touching the frame edge" % audit["sliced_boxes"])
    if not row["qc_passed"]:
        defects.append("post-render QC failed")
    if not row["audio_present"]:
        defects.append("no audio stream")
    if info["width"] != 1080 or info["height"] != 1920:
        defects.append("wrong output resolution")
    row["defects"] = defects
    return row


def manual_render(engine, project_id, source, info):
    """One whole-length clip through the normal render path (no speech case)."""
    duration = max(2.0, (info.get("duration") or 3.0) - 0.2)
    clip = {"id": "c001", "start": 0.0, "end": duration,
            "duration_s": duration, "text": "validation whole clip",
            "keep": [[0.0, duration]], "score": 0.0, "selected": True}
    document = {"schema_version": 1, "project_id": project_id,
                "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "candidates": [clip], "stats": {"candidates": 1}}
    path = os.path.join(ROOT, "projects", project_id, "clips.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2)
    job = engine.call("jobs.start", {"type": "render", "project_id": project_id,
                                    "options": {"clip_id": "c001",
                                                "captions": True,
                                                "reframe": "auto"}})["job"]
    done = engine.wait_job(job["id"], method="jobs.get")
    if done.get("status") != "completed":
        print("   manual render failed:", done.get("message"), flush=True)
        return []
    renders = engine.call("renders.list", {"project_id": project_id})["renders"]
    newest = renders[0] if renders else None
    if not newest:
        return []
    print("   manual whole-clip render (no speech): %s" % newest.get("id"), flush=True)
    return [{"render_id": newest.get("id"), "clip_id": "c001",
             "output_path": (newest.get("output") or {}).get("path"),
             "reframe_mode": (newest.get("plan") or {}).get("reframe_mode"),
             "manual": True}]


def main():
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1]
    os.makedirs(FRAMES, exist_ok=True)
    prepare_local()
    manifest_path = os.path.join(RW, "manifest.json")
    manifest = {}
    if os.path.isfile(manifest_path):
        with open(manifest_path, encoding="utf-8") as handle:
            data = json.load(handle)
        for item in data.get("items") or []:
            manifest[item["category"]] = item
    local_titles = {
        "single_person": {"title": "NIOSH \"Women in Science\" interview (local)",
                          "license": "US Government work (public domain)"},
        "single_person_archival": {"title": "Mrs. Barbara Frith interview (local)",
                                   "license": "in-repo test fixture"},
    }
    manifest.update(local_titles)
    # Categories whose source has no faces at all: a crop that shows none is
    # correct there, not a defect.
    for category in ("no_face", "wide_establishing", "gameplay", "cartoon"):
        manifest.setdefault(category, {})

    sources = sorted(f for f in os.listdir(MEDIA) if f.endswith(".mp4"))
    if only:
        sources = [s for s in sources if s[:-4] == only]
    print("engine:", ENGINE_ROOT, "| sources:", len(sources), flush=True)

    service_cls, detector = _vision()
    service = service_cls.__new__(service_cls)  # detector helpers only
    engine = Engine()
    engine.call("ping")
    report = []
    try:
        for name in sources:
            category = name[:-4]
            source = os.path.join(MEDIA, name)
            info = probe(source)
            faces_expected = category not in ("no_face", "wide_establishing",
                                              "gameplay", "cartoon")
            entry = dict(manifest.get(category) or {})
            entry["faces_expected"] = faces_expected
            manifest[category] = entry
            print("\n=== %s  (%s, %.1fs, audio=%s)" % (
                category, "%sx%s" % (info["width"], info["height"]),
                info["duration"], info["has_audio"]), flush=True)
            started = engine.call("oneclick.start", {
                "name": "rw-" + category,
                "source_path": source,
                "max_clips": 2,
                "min_duration_s": 5,
                "max_duration_s": 30,
                "reframe": "auto",
                "captions": True,
                "caption_preset": "clean",
            })
            project_id = started["project"]["id"]
            job = engine.wait_job(started["jobs"][0]["id"])
            stopped = None if job.get("status") == "completed" else job.get("message")
            result = job.get("result") or {}
            rendered = result.get("rendered") or []
            clips_found = result.get("clips_found")
            selected_count = result.get("selected_count")
            if stopped:
                print("   pipeline stopped:", stopped, flush=True)
            print("   clips_found=%s selected=%s rendered=%s failed=%s" % (
                clips_found, selected_count, len(rendered),
                len(result.get("failed") or [])), flush=True)
            if not rendered:
                # Footage with no speech (screen recordings, music-only clips)
                # has nothing for clip discovery to score; a user sees "no
                # usable clips". To still exercise reframing/captions/audio we
                # render the whole file through the ordinary render path.
                rendered = manual_render(engine, project_id, source, info)
                if not rendered:
                    report.append({"category": category, "status": "no_clips",
                                   "stages": result.get("stages"),
                                   "pipeline": stopped,
                                   "clips_found": clips_found})
                    continue
            rows = []
            for record in rendered:
                row = audit_render(engine, project_id, record, category,
                                   service, detector, manifest)
                decision = "approved" if not row["defects"] else "rejected"
                engine.call("reviewhub.decide", {
                    "render_id": row["render_id"], "decision": decision,
                    "reviewer": "validator",
                    "note": "; ".join(row["defects"]) or "clean render"})
                row["review"] = decision
                print("   %s mode=%-6s %s %.1fs qc=%s faces=%s/%s %s" % (
                    row["render_id"], row["reframe_mode"], row["resolution"],
                    row["duration_s"], "pass" if row["qc_passed"] else "FAIL",
                    row["faces"]["face_frames"], row["faces"]["samples"],
                    ("DEFECTS: " + "; ".join(row["defects"])) if row["defects"] else "ok"),
                    flush=True)
                rows.append(row)
            report.append({"category": category, "status": "ok",
                           "project": project_id,
                           "clips_found": clips_found,
                           "selected": selected_count,
                           "manual": any(r.get("manual") for r in rendered),
                           "pipeline": stopped,
                           "renders": rows,
                           "stages": result.get("stages")})
    finally:
        engine.proc.kill()
    # Merge into an existing report so a `--only` re-run does not wipe the
    # results of the categories validated earlier in the same session.
    merged = {}
    if os.path.isfile(REPORT):
        try:
            with open(REPORT, encoding="utf-8") as handle:
                for block in json.load(handle):
                    merged[block.get("category")] = block
        except (OSError, json.JSONDecodeError):
            merged = {}
    for block in report:
        merged[block.get("category")] = block
    report = [merged[key] for key in sorted(merged)]
    with open(REPORT, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)

    print("\n=== SUMMARY ===")
    approved = rejected = 0
    for block in report:
        if block.get("status") != "ok":
            print("  %-22s %s" % (block["category"], block.get("status")))
            continue
        for row in block["renders"]:
            approved += row["review"] == "approved"
            rejected += row["review"] == "rejected"
            print("  %-22s %-22s %-6s %5.1fs %s" % (
                block["category"], row["render_id"][:22], row["reframe_mode"],
                row["duration_s"],
                "ok" if not row["defects"] else " / ".join(row["defects"])))
    print("\nclips approved: %d   rejected: %d" % (approved, rejected))
    return 0


if __name__ == "__main__":
    sys.exit(main())
