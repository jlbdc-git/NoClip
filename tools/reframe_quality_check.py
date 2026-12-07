"""Render the reframing matrix through the real engine and inspect the result.

For each source clip this runs the ordinary pipeline - import, transcribe,
discover, render - at the default ``reframe: auto``, then reports which
composition mode the planner chose, why, and the geometry of the file it
produced. Frames are extracted for physical inspection.

    python tools/reframe_quality_check.py [--keep]

Nothing here writes into an existing project: each clip gets a fresh one.
"""
import json
import os
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE_ROOT = os.environ.get("NOCLIP_ENGINE_ROOT") or os.path.join(ROOT, "engine")
MEDIA = os.path.join(ROOT, ".e2e", "reframe", "media")
OUT = os.path.join(ROOT, ".e2e", "reframe", "out")


class Engine:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(ENGINE_ROOT, "engine.py"),
             "--data-root", ROOT],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1)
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

    def call(self, method, params=None, timeout=900):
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

    def wait_job(self, job_id, timeout=600):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            job = self.call("jobs.get", {"id": job_id})["job"]
            if job.get("status") in ("completed", "failed", "cancelled"):
                return job
            time.sleep(0.5)
        raise TimeoutError(job_id)


def ffprobe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,nb_frames",
         "-show_entries", "format=duration", "-of", "json", path],
        capture_output=True, text=True).stdout
    data = json.loads(out or "{}")
    stream = (data.get("streams") or [{}])[0]
    return {"width": stream.get("width"), "height": stream.get("height"),
            "duration": float((data.get("format") or {}).get("duration") or 0)}


def frame(src, at, dest):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", "%.2f" % at, "-i", src,
         "-frames:v", "1", "-vf", "scale=360:-2", dest], check=False)
    return os.path.isfile(dest)


def main():
    os.makedirs(OUT, exist_ok=True)
    clips = sorted(f for f in os.listdir(MEDIA) if f.endswith(".mp4"))
    # --legacy points the harness at a checkout of the pre-change engine (see
    # tools/make_legacy_engine.py), so the before/after comparison runs the
    # real old code over the same media rather than a re-implementation of it.
    legacy = "--legacy" in sys.argv
    suffix = "_legacy" if legacy else ""

    print("engine:", ENGINE_ROOT, flush=True)
    engine = Engine()
    engine.call("ping")
    report = []
    try:
        for name in clips:
            source = os.path.join(MEDIA, name)
            label = name[:-4]
            print("\n===", label, flush=True)
            project = engine.call("projects.create",
                                  {"name": "reframe-" + label + suffix})["project"]
            pid = project["id"]
            engine.call("media.import", {"project_id": pid,
                                         "source_path": source})
            job = engine.call("jobs.start",
                              {"type": "transcribe", "project_id": pid})["job"]
            engine.wait_job(job["id"])
            # These sources are deliberately short and some carry no speech at
            # all (screen content, animation), so clip discovery has nothing to
            # score. The composition decision is made during the render from the
            # picture itself, so the harness writes one whole-length clip in the
            # engine's own clips.json format and renders it. Everything after
            # this point is the ordinary render path.
            info = ffprobe(source)
            duration = max(2.0, info["duration"] - 0.2)
            clip = {"id": "c001", "start": 0.0, "end": duration,
                    "duration_s": duration, "text": "reframe quality check",
                    "keep": [[0.0, duration]], "score": 0.0,
                    "selected": True}
            document = {"schema_version": 1, "project_id": pid,
                        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "candidates": [clip], "stats": {"candidates": 1}}
            with open(os.path.join(ROOT, "projects", pid, "clips.json"),
                      "w", encoding="utf-8") as handle:
                json.dump(document, handle, indent=2)
            print("   clip %s %.1fs" % (clip["id"], duration), flush=True)
            job = engine.call("render.start",
                              {"project_id": pid, "clip_id": clip["id"]})["job"]
            done = engine.wait_job(job["id"], timeout=900)
            if done.get("status") != "completed":
                print("   render failed:", done.get("message"), flush=True)
                report.append({"clip": label, "mode": "failed"})
                continue
            renders = engine.call("renders.list",
                                  {"project_id": pid})["renders"]
            render = renders[0]
            produced = (render.get("output") or {}).get("path") or ""
            if not produced or not os.path.isfile(produced):
                print("   render record has no file", flush=True)
                report.append({"clip": label, "mode": "missing"})
                continue
            info = ffprobe(produced)
            mode = (render.get("plan") or {}).get("reframe_mode")
            probe = {"clip": label, "project": pid, "render": produced,
                     "mode": mode, "width": info["width"],
                     "height": info["height"],
                     "duration": round(info["duration"], 2),
                     "compositions": (render.get("plan") or {}).get("compositions")}
            for at, tag in ((1.0, "t1"), (info["duration"] * 0.6, "t6")):
                dest = os.path.join(OUT, "%s_%s%s.png" % (label, tag, suffix))
                if frame(produced, at, dest):
                    probe.setdefault("frames", []).append(dest)
            print("   mode=%s %sx%s" % (mode, info["width"], info["height"]),
                  flush=True)
            report.append(probe)
    finally:
        engine.proc.kill()
    with open(os.path.join(OUT, "report%s.json" % suffix), "w",
              encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
    print("\n=== SUMMARY ===")
    for row in report:
        print("  %-20s %s" % (row["clip"], row.get("mode")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
