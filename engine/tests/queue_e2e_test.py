#!/usr/bin/env python3
"""BATCH QUEUE end-to-end test (Phase 6): real renders, real timing.

The unit tests cover the queue's bookkeeping with fake runners and the smoke
test covers the JSON-RPC surface. This proves the queue really drives the
production pipeline:

    enqueue real render jobs over a real imported project
    -> PAUSE a long multi-segment job while FFmpeg is encoding it
    -> RESUME it and watch a second attempt finish for real
    -> CANCEL a queued job before it ever starts (no output file appears)
    -> RETRY that cancelled job and watch it render for real
    -> REORDER pending jobs while paused and observe the real run order
    -> a job for a clip that does not exist FAILS alone; the others finish
    -> kill the engine with work still queued; a NEW engine process picks it up
    -> throughput measured as media seconds / wall-clock seconds

Nothing is mocked: real engine subprocess, real FFmpeg, real mp4 outputs that
are probed afterwards with ffprobe.

Run:  python engine/tests/queue_e2e_test.py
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
import smoke_test  # noqa: E402

SOURCE_S = 24
#: Four topic windows with a silence gap after each: the EDL built from these
#: renders four segments and joins them, which is long enough to interrupt.
EDL_WINDOWS = [(0.0, 6.5), (7.5, 14.0), (15.0, 22.0), (22.2, 24.0)]
CLIP_SEGMENTS = [
    (0.0, 6.5, "Start small enough that you never have to force it later on"),
    (7.5, 14.0, "Measure the boring part weekly and let the numbers change you"),
    (15.0, 22.0, "Showing up daily is the real secret sauce nobody talks about"),
    (22.2, 24.0, "Start today"),
]
TERMINAL = ("completed", "failed", "cancelled")


# --------------------------------------------------------------- media build
def build_source(mp4: str) -> bool:
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", f"testsrc=duration={SOURCE_S}:size=1280x720:rate=15",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={SOURCE_S}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", "-movflags", "+faststart", "-y", mp4],
            check=True, capture_output=True, timeout=300)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  could not build the source: {exc}")
        return False


def write_transcript(project_dir: str) -> None:
    """A deterministic transcript with per-word timings (captions need them)."""
    segments = []
    for index, (start, end, text) in enumerate(CLIP_SEGMENTS):
        tokens = text.split()
        step = (end - start) / max(1, len(tokens))
        words = [{
            "word": token,
            "start": round(start + w_index * step, 3),
            "end": round(start + (w_index + 1) * step - 0.03, 3),
            "probability": 0.95,
        } for w_index, token in enumerate(tokens)]
        segments.append({"id": index, "start": start, "end": end,
                         "text": text, "speaker": None, "words": words})
    with open(os.path.join(project_dir, "transcript.json"), "w",
              encoding="utf-8") as handle:
        json.dump({"schema_version": 1, "status": "ready", "language": "en",
                   "duration_s": SOURCE_S, "segments": segments}, handle)
    project_json = os.path.join(project_dir, "project.json")
    with open(project_json, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    data["transcript"] = {"status": "ready", "segment_count": len(segments)}
    with open(project_json, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def probe(path: str) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,width,height", "-show_entries", "format=duration",
         "-of", "json", path],
        capture_output=True, text=True, timeout=180)
    try:
        return json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return {}


def video_stream(probe_result: dict) -> dict:
    for stream in probe_result.get("streams", []):
        if stream.get("codec_type") == "video":
            return stream
    return {}


def wait_queue_job(client: EngineClient, job_id: str, timeout: float = 600) -> dict:
    deadline = time.monotonic() + timeout
    job: dict = {}
    while time.monotonic() < deadline:
        job = client.call("queue.get", {"id": job_id}, timeout=15)["result"]["job"]
        if job["status"] in TERMINAL:
            return job
        time.sleep(0.25)
    return job


def wait_for_status(client: EngineClient, job_id: str, status: str,
                    timeout: float = 120) -> dict:
    deadline = time.monotonic() + timeout
    job: dict = {}
    while time.monotonic() < deadline:
        job = client.call("queue.get", {"id": job_id}, timeout=15)["result"]["job"]
        if job["status"] == status or job["status"] in TERMINAL:
            return job
        time.sleep(0.05)
    return job


# ------------------------------------------------------------------- flow
def prepare_project(client: EngineClient, bootstrap: str, source: str) -> tuple:
    """Create a project, import the media and run a real clip discovery."""
    pid = client.call("projects.create",
                      {"name": "Queue E2E"}, timeout=20)["result"]["project"]["id"]
    client.call("media.import",
                {"project_id": pid, "source_path": source, "copy": True},
                timeout=300)
    write_transcript(os.path.join(bootstrap, "projects", pid))
    started = client.call("jobs.start", {
        "type": "discover", "project_id": pid, "options": {"scorer": "heuristic"},
    }, timeout=20)
    check("discovery job started", started.get("ok") is True, str(started.get("error")))
    job = started["result"]["job"]
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        job = client.call("jobs.get", {"id": job["id"]}, timeout=15)["result"]["job"]
        if job["status"] in TERMINAL:
            break
        time.sleep(0.3)
    check("clip discovery completed", job["status"] == "completed",
          f"{job['status']} {job.get('error') or ''}")
    document = client.call("clips.get", {"project_id": pid},
                           timeout=20)["result"]["clips"]
    candidates = [c for c in document["candidates"] if c["kept"]]
    check("discovery produced kept clips", bool(candidates),
          f"{len(candidates)} kept of {len(document['candidates'])}")
    return pid, candidates


def render_params(clip: dict, **extra) -> dict:
    params = {"clip_id": clip["id"], "caption_preset": "clean",
              "reframe": "center", "media_seconds": clip["duration_s"]}
    params.update(extra)
    return params


def main() -> int:
    print("=== AI Clipper batch queue E2E test (Phase 6) ===")
    with tempfile.TemporaryDirectory(prefix="ai-clipper-queue-e2e-") as bootstrap:
        source = os.path.join(bootstrap, "source.mp4")
        if not build_source(source):
            print("FFmpeg could not build the test source; cannot continue.")
            return 1

        client = EngineClient(bootstrap)
        try:
            print("\n-- stage 1: a real project with real clips")
            pid, candidates = prepare_project(client, bootstrap, source)
            if not candidates:
                print("no clips to render; cannot continue.")
                return 1
            long_clip = max(candidates, key=lambda c: c["duration_s"])
            short_clip = min(candidates, key=lambda c: c["duration_s"])

            print("\n-- stage 2: pause a job that is mid-encode")
            # A four-segment edit render is long enough to interrupt while
            # FFmpeg is still working on it.
            client.call("edit.apply", {
                "project_id": pid,
                "operations": [{"op": "add", "args": {
                    "clip_id": f"c{index}", "start": start, "end": end}}
                    for index, (start, end) in enumerate(EDL_WINDOWS)],
            }, timeout=30)
            edit_total = client.call("edit.get", {"project_id": pid},
                                     timeout=20)["result"]["edl"]["total_duration_s"]
            check("EDL covers the planned windows",
                  abs(edit_total - sum(e - s for s, e in EDL_WINDOWS)) < 0.01,
                  f"{edit_total}s of {SOURCE_S}s source")

            paused = client.call("queue.enqueue", {
                "type": "edit_render", "project_id": pid,
                "params": {"media_seconds": edit_total},
            }, timeout=20)["result"]["jobs"][0]
            running = wait_for_status(client, paused["id"], "running", timeout=30)
            check("the queued edit render started on its own",
                  running["status"] == "running", running["status"])
            time.sleep(1.5)  # let FFmpeg get properly under way
            pause_reply = client.call("queue.pause", {"id": paused["id"]}, timeout=15)
            check("pause accepted while encoding",
                  pause_reply.get("ok") is True, str(pause_reply.get("error") or ""))
            paused_job = wait_for_status(client, paused["id"], "paused", timeout=90)
            check("a paused job stops in the paused state (not cancelled)",
                  paused_job["status"] == "paused",
                  f"{paused_job['status']} {paused_job.get('message')}")
            check("the paused job produced no output yet",
                  not paused_job["result"].get("output", {}).get("path"),
                  str(paused_job["result"].get("output", {}).get("path") or ""))
            check("work time spent before the pause is kept",
                  paused_job["work_s"] > 0.0, f"{paused_job['work_s']}s")

            print("\n-- stage 3: resume runs it for real")
            resumed = client.call("queue.resume", {"id": paused["id"]}, timeout=15)
            check("resume accepted", resumed.get("ok") is True,
                  str(resumed.get("error") or ""))
            finished = wait_queue_job(client, paused["id"], timeout=900)
            check("the resumed job completed", finished["status"] == "completed",
                  f"{finished['status']} {finished.get('error') or ''}")
            check("the resumed job is attempt 2", finished["attempts"] == 2,
                  f"attempts={finished['attempts']}")
            out_path = finished["result"].get("output", {}).get("path", "")
            check("the resumed render wrote a real mp4",
                  bool(out_path) and os.path.isfile(out_path)
                  and os.path.getsize(out_path) > 50_000,
                  f"{os.path.basename(out_path)} "
                  f"{os.path.getsize(out_path) if out_path else 0} bytes")
            if out_path:
                probed = probe(out_path)
                stream = video_stream(probed)
                check("the joined render is a real 1080x1920 file",
                      (stream.get("width"), stream.get("height")) == (1080, 1920),
                      f"{stream.get('width')}x{stream.get('height')}")
                duration = float(probed.get("format", {}).get("duration") or 0)
                check("the joined render contains every enabled segment",
                      abs(duration - edit_total) < max(1.0, edit_total * 0.1),
                      f"{duration:.2f}s vs {edit_total:.2f}s expected")
            check("the resumed render passed QC",
                  finished["result"].get("qc", {}).get("passed") is True,
                  finished["result"].get("qc", {}).get("summary", ""))
            check("the media duration came from the real EDL",
                  abs(finished["media_s"] - edit_total) < 0.01,
                  f"{finished['media_s']}s vs EDL {edit_total}s")
            check("measured throughput is a real multiple of realtime",
                  finished["speed_x"] is not None and finished["speed_x"] > 0,
                  f"{finished['media_s']}s media / {finished['work_s']}s work "
                  f"= {finished['speed_x']}x realtime")

            print("\n-- stage 4: cancel a queued job before it starts")
            client.call("queue.set_paused", {"paused": True}, timeout=10)
            doomed = client.call("queue.enqueue", {
                "type": "render", "project_id": pid,
                "params": render_params(short_clip),
            }, timeout=20)["result"]["jobs"][0]
            cancelled = client.call("queue.cancel", {"id": doomed["id"]}, timeout=15)
            check("cancel accepted", cancelled.get("ok") is True,
                  str(cancelled.get("error") or ""))
            check("a queued job cancels immediately",
                  cancelled["result"]["job"]["status"] == "cancelled",
                  cancelled["result"]["job"]["status"])
            check("cancelling before the start consumed no attempt",
                  cancelled["result"]["job"]["attempts"] == 0
                  and cancelled["result"]["job"]["work_s"] == 0.0,
                  f"attempts={cancelled['result']['job']['attempts']} "
                  f"work={cancelled['result']['job']['work_s']}s")
            check("a cancelled job records no output",
                  not cancelled["result"]["job"]["result"].get("path"),
                  str(cancelled["result"]["job"]["result"].get("path") or ""))

            print("\n-- stage 5: retry re-runs the cancelled job for real")
            retried = client.call("queue.retry", {"id": doomed["id"]}, timeout=15)
            check("retry accepted", retried.get("ok") is True,
                  str(retried.get("error") or ""))
            check("a retried job clears its cancel flag",
                  retried["result"]["job"]["cancel_requested"] is False)
            client.call("queue.set_paused", {"paused": False}, timeout=10)
            retry_job = wait_queue_job(client, doomed["id"], timeout=600)
            check("the retried job rendered for real",
                  retry_job["status"] == "completed",
                  f"{retry_job['status']} {retry_job.get('error') or ''}")
            retry_path = retry_job["result"].get("path", "")
            check("the retried render produced a file on disk",
                  bool(retry_path) and os.path.isfile(retry_path)
                  and os.path.getsize(retry_path) > 50_000,
                  os.path.basename(retry_path))
            check("the retried job counts its first real attempt",
                  retry_job["attempts"] == 1,
                  f"attempts={retry_job['attempts']}")

            print("\n-- stage 6: one bad job never blocks the good ones")
            client.call("queue.set_paused", {"paused": True}, timeout=10)
            bad = client.call("queue.enqueue", {
                "type": "render", "project_id": pid,
                "params": {"clip_id": "no-such-clip"},
            }, timeout=20)["result"]["jobs"][0]
            batch = client.call("queue.enqueue", {
                "items": [
                    {"type": "render", "project_id": pid,
                     "params": render_params(short_clip)},
                    {"type": "render", "project_id": pid,
                     "params": render_params(long_clip)},
                ],
            }, timeout=20)["result"]["jobs"]
            batch_ids = [job["id"] for job in batch]
            client.call("queue.set_paused", {"paused": False}, timeout=10)
            bad_job = wait_queue_job(client, bad["id"])
            check("the unresolvable job failed on its own",
                  bad_job["status"] == "failed"
                  and bad_job["error_code"] == "NOT_FOUND",
                  f"{bad_job['status']} {bad_job.get('error') or ''}")
            for job_id in batch_ids:
                job = wait_queue_job(client, job_id, timeout=600)
                check("the other queued renders still finished",
                      job["status"] == "completed",
                      f"{job['status']} {job.get('error') or ''}")

            print("\n-- stage 7: reorder changes the real run order")
            client.call("queue.set_paused", {"paused": True}, timeout=10)
            ordered = client.call("queue.enqueue", {
                "items": [
                    {"type": "render", "project_id": pid,
                     "params": render_params(long_clip)},
                    {"type": "render", "project_id": pid,
                     "params": render_params(short_clip)},
                ],
            }, timeout=20)["result"]["jobs"]
            first_id, second_id = ordered[0]["id"], ordered[1]["id"]
            moved = client.call("queue.reorder",
                                {"id": second_id, "position": 0}, timeout=15)
            check("reorder accepted", moved.get("ok") is True,
                  str(moved.get("error") or ""))
            pending_ids = [job["id"] for job in moved["result"]["jobs"]]
            check("the moved job is now next to run",
                  pending_ids[0] == second_id, str(pending_ids))
            start_order: list = []
            client.call("queue.set_paused", {"paused": False}, timeout=10)
            deadline = time.monotonic() + 900
            while time.monotonic() < deadline:
                listing = client.call("queue.list", timeout=15)["result"]
                running_id = listing["running_id"]
                if running_id and (not start_order or start_order[-1] != running_id):
                    start_order.append(running_id)
                if all(job["status"] in TERMINAL for job in listing["jobs"]):
                    break
                time.sleep(0.1)
            check("the reordered job really ran first",
                  start_order[:2] == [second_id, first_id],
                  f"run order {start_order[:3]}")
            for job_id in (first_id, second_id):
                job = wait_queue_job(client, job_id, timeout=600)
                check("reordered render completed", job["status"] == "completed",
                      f"{job['status']} {job.get('error') or ''}")

            print("\n-- stage 8: queue throughput and the resource panel")
            stats = client.call("queue.stats", timeout=60)["result"]
            measured = stats["stats"]
            check("completed media time was measured",
                  measured["completed_media_s"] > 0,
                  f"{measured['completed_media_s']}s of source video")
            check("completed work time was measured",
                  measured["completed_work_s"] > 0,
                  f"{measured['completed_work_s']}s of wall clock")
            check("throughput is source seconds per wall-clock second",
                  measured["speed_x"] is not None
                  and abs(measured["speed_x"]
                          - round(measured["completed_media_s"]
                                  / measured["completed_work_s"], 2)) < 0.05,
                  f"{measured['speed_x']}x realtime over "
                  f"{measured['speed_samples']} finished job(s)")
            check("failures are counted, not hidden",
                  measured["counts"]["failed"] >= 1,
                  str(measured["counts"]))
            panel = stats.get("system", {})
            check("the resource panel reports CPU and RAM",
                  panel.get("cpu", {}).get("cores_logical") is not None
                  and panel.get("ram", {}).get("total_mb") is not None,
                  f"cpu {panel.get('cpu', {}).get('usage_pct')}% / "
                  f"ram {panel.get('ram', {}).get('usage_pct')}%")
            check("the resource panel reports GPUs and storage",
                  isinstance(panel.get("gpus"), list)
                  and bool(panel.get("storage", {}).get("volumes")),
                  f"{len(panel.get('gpus', []))} gpu(s), "
                  f"{len(panel.get('storage', {}).get('volumes', []))} volume(s)")
            check("the queue database path is reported",
                  os.path.isfile(stats.get("db_path", "")),
                  stats.get("db_path", ""))

            print("\n-- stage 9: an engine restart picks the queue back up")
            client.call("queue.set_paused", {"paused": True}, timeout=10)
            survivor = client.call("queue.enqueue", {
                "type": "render", "project_id": pid,
                "params": render_params(short_clip),
            }, timeout=20)["result"]["jobs"][0]["id"]
            before = client.call("queue.list", timeout=15)["result"]
            before_statuses = {job["id"]: job["status"] for job in before["jobs"]}
            renders_before = len(client.call(
                "renders.list", {"project_id": pid}, timeout=20)["result"]["renders"])

            code = client.close()
            check("engine shut down cleanly", code == 0, f"exit={code}")
            client = EngineClient(bootstrap)
            client.wait_for_event("engine.ready", timeout=30)
            after = client.call("queue.list", timeout=30)["result"]
            after_statuses = {job["id"]: job["status"] for job in after["jobs"]}
            check("every job came back from SQLite unchanged",
                  after_statuses == before_statuses,
                  f"{len(after_statuses)} jobs reloaded")
            check("the queue is still paused after the restart",
                  after["queue_paused"] is True)
            check("measured throughput survived the restart",
                  after["stats"]["completed_work_s"] > 0
                  and after["stats"]["completed_media_s"] > 0,
                  f"{after['stats']['completed_media_s']}s media / "
                  f"{after['stats']['completed_work_s']}s work")

            print("\n-- stage 10: the reloaded queue finishes real work")
            client.call("queue.set_paused", {"paused": False}, timeout=10)
            survivor_job = wait_queue_job(client, survivor, timeout=600)
            check("the job queued before the restart now renders",
                  survivor_job["status"] == "completed",
                  f"{survivor_job['status']} {survivor_job.get('error') or ''}")
            renders_after = len(client.call(
                "renders.list", {"project_id": pid}, timeout=20)["result"]["renders"])
            check("the restart added a real render to the library",
                  renders_after == renders_before + 1,
                  f"{renders_before} -> {renders_after}")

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