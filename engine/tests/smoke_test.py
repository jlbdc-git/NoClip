#!/usr/bin/env python3
"""Phase 1 integration smoke test.

Spawns the real engine subprocess exactly like the Flutter app does,
exercises the complete Phase 1 API surface, and verifies graceful shutdown.

Run:  python engine/tests/smoke_test.py
Exit: 0 on success, 1 on any failure. No results are fabricated.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = os.path.dirname(HERE)
ENGINE_ENTRY = os.path.join(ENGINE_DIR, "engine.py")

#: A public-domain portrait (NASA, via Wikimedia Commons) used by the vision
#: tests that need a REAL detectable face. Fetched at test time and cached in
#: the test's temp dir - no binary fixture is committed to the repository.
FACE_FIXTURE_URL = (
    "https://thumb.wikimedia.org/wikipedia/commons/thumb/0/0d/"
    "Neil_Armstrong_pose.jpg/960px-Neil_Armstrong_pose.jpg"
)


PASS = 0
FAIL = 0
FAILURES: list = []


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  [PASS] {name}" + (f" - {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILURES.append(name)
        print(f"  [FAIL] {name}" + (f" - {detail}" if detail else ""))


def fetch_public_domain_face(directory: str) -> str | None:
    """Download the public-domain portrait used by the reframing tests.

    Returns None when there is no network - callers skip rather than fail, so
    an offline machine never reports a false regression. The file is cached
    inside `directory` for the duration of one test run.
    """
    import urllib.request

    path = os.path.join(directory, "public-face.jpg")
    if os.path.isfile(path) and os.path.getsize(path) > 20_000:
        return path
    try:
        request = urllib.request.Request(
            FACE_FIXTURE_URL,
            headers={"User-Agent": "ai-clipper-tests/1.0",
                     "Referer": "https://commons.wikimedia.org/"},
        )
        with urllib.request.urlopen(request, timeout=90) as response:
            data = response.read()
        if len(data) < 20_000 or not data.startswith(b"\xff\xd8"):
            return None
        with open(path, "wb") as handle:
            handle.write(data)
        return path
    except Exception as exc:  # noqa: BLE001 - offline is a skip, not a failure
        print(f"  public-domain face fixture unavailable: {exc}")
        return None


class EngineClient:
    """Minimal client used only by this smoke test.

    A single background reader owns stdout: responses are indexed by id,
    events are collected. This avoids read races between the reader thread
    and call().
    """

    def __init__(self, bootstrap_root: str, stderr=subprocess.DEVNULL):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        self.proc = subprocess.Popen(
            [sys.executable, "-u", ENGINE_ENTRY, "--data-root", bootstrap_root],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self._events: list = []
        self._responses: dict = {}
        self._cv = threading.Condition()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            with self._cv:
                if "event" in message:
                    self._events.append(message)
                else:
                    # id may legitimately be null for unparseable lines
                    self._responses[str(message.get("id"))] = message
                self._cv.notify_all()

    def call(self, method: str, params: dict | None = None, timeout: float = 60) -> dict:
        request_id = f"smoke-{method}-{time.monotonic_ns()}"
        request = {"v": 1, "id": request_id, "method": method, "params": params or {}}
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        return self.wait_response(request_id, timeout=timeout)

    def send_raw(self, raw_line: str) -> str:
        """Write a raw line (for malformed-message tests) and return its request id."""
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw_line + "\n")
        self.proc.stdin.flush()
        return f"raw-{time.monotonic_ns()}"

    def wait_response(self, request_id: str, timeout: float = 60) -> dict:
        deadline = time.monotonic() + timeout
        with self._cv:
            while True:
                if request_id in self._responses:
                    return self._responses.pop(request_id)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"timed out waiting for {request_id}")
                self._cv.wait(remaining)

    def wait_for_event(self, name: str, timeout: float = 10) -> dict | None:
        deadline = time.monotonic() + timeout
        with self._cv:
            while True:
                for event in self._events:
                    if event.get("event") == name:
                        return event
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cv.wait(remaining)

    def close(self) -> int:
        try:
            self.call("shutdown", timeout=5)
        except Exception:
            self.proc.kill()
        return self.proc.wait(timeout=10)


def wait_for_job(client: "EngineClient", job_id: str, timeout: float = 420,
                 poll: float = 0.5) -> dict:
    """Poll a queue job until it reaches a terminal state."""
    deadline = time.monotonic() + timeout
    job: dict = {}
    while time.monotonic() < deadline:
        job = client.call("queue.get", {"id": job_id}, timeout=15)["result"]["job"]
        if job["status"] in ("completed", "failed", "cancelled"):
            return job
        time.sleep(poll)
    return job


def main() -> int:
    print("=== AI Clipper engine smoke test ===")
    if not os.path.isfile(ENGINE_ENTRY):
        print(f"engine.py not found at {ENGINE_ENTRY}")
        return 1

    with tempfile.TemporaryDirectory(prefix="ai-clipper-smoke-") as bootstrap:
        client = EngineClient(bootstrap)
        try:
            print("\n-- lifecycle")
            call = client.call("ping", timeout=15)
            check("ping replies ok", call.get("ok") is True)
            ready = client.wait_for_event("engine.ready", timeout=5)
            check("engine.ready event received", ready is not None)

            info = client.call("engine.info")
            check("engine.info ok", info.get("ok") is True)
            check("protocol v1", info.get("result", {}).get("protocol_version") == 1,
                  f"engine {info.get('result', {}).get('engine_version')}")

            print("\n-- workspace + settings")
            check("structure ensured", client.call("storage.ensure").get("ok") is True)
            stats = client.call("storage.stats")
            check("storage.stats 12 dirs", stats.get("ok") and len(stats["result"]["per_dir"]) == 12)
            check("workspace on disk", os.path.isdir(os.path.join(bootstrap, "projects")))

            updated = client.call("settings.update", {"updates": {"log_level": "DEBUG", "theme": "dark"}})
            check("settings.update ok", updated.get("ok") is True)
            check("theme persisted", updated["result"]["settings"]["theme"] == "dark")
            bad = client.call("settings.update", {"updates": {"log_level": "SCREAMING"}})
            check("invalid setting rejected with error envelope", bad.get("ok") is False
                  and bad["error"]["code"] == "INVALID_SETTING")

            print("\n-- projects")
            created = client.call("projects.create", {"name": "Smoke Test Project"})
            project = created.get("result", {}).get("project", {})
            check("project created", created.get("ok") is True and bool(project.get("id")))
            listing = client.call("projects.list")
            check("project listed", any(p["id"] == project.get("id") for p in listing["result"]["projects"]))
            renamed = client.call("projects.update", {"id": project["id"], "updates": {"name": "Smoke v2"}})
            check("project renamed", renamed["result"]["project"]["name"] == "Smoke v2")

            print("\n-- hardware + ffmpeg")
            sysinfo = client.call("system.info", timeout=30)
            result = sysinfo.get("result", {})
            check("cpu reported", bool(result.get("cpu", {}).get("cores_logical")))
            check("ram reported", bool(result.get("ram", {}).get("total_mb")))
            check("gpu list non-empty", len(result.get("gpus", [])) >= 1,
                  ", ".join(g.get("name") or "?" for g in result.get("gpus", [])))
            check("storage volumes reported", len(result.get("storage", {}).get("volumes", [])) >= 1)

            ffmpeg = client.call("ffmpeg.check", timeout=30)
            ff_found = ffmpeg["result"]["ffmpeg"]["found"]
            fp_found = ffmpeg["result"]["ffprobe"]["found"]
            check("ffmpeg discovered", ff_found, str(ffmpeg["result"]["ffmpeg"].get("version")))
            check("ffprobe discovered", fp_found)

            probe_bad = client.call("media.probe", {"path": "Z:/definitely/missing.mp4"}, timeout=15)
            check("probe missing file -> clean error", probe_bad.get("ok") is False
                  and probe_bad["error"]["code"] in ("NOT_FOUND", "EXTERNAL_TOOL"))

            print("\n-- media + transcript (Phase 2, synthetic video)")
            sample = os.path.join(bootstrap, "sample.mp4")
            # 60s so the transcript windows below fit inside the source and the
            # Phase 4 render QC can genuinely verify the trimmed duration.
            try:
                subprocess.run(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error",
                     "-f", "lavfi", "-i", "testsrc=duration=60:size=320x240:rate=15",
                     "-f", "lavfi", "-i", "sine=frequency=440:duration=60",
                     "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                     "-shortest", "-y", sample],
                    check=True, capture_output=True, timeout=180,
                )
                sample_ok = True
            except Exception:
                sample_ok = False

            if sample_ok:
                imported = client.call("media.import", {
                    "project_id": project["id"], "source_path": sample, "copy": True,
                }, timeout=60)
                media = imported.get("result", {}).get("media", {})
                check("media imported with probe", imported.get("ok") is True
                      and media.get("duration_s") is not None
                      and media.get("has_audio") is True, str(media.get("duration_s")))
                check("copy stored in sources/", media.get("copied") is True)
                renamed_check = client.call("media.import", {
                    "project_id": project["id"], "source_path": sample,
                }, timeout=15)
                check("second import rejected cleanly", renamed_check.get("ok") is False)

                extracted = client.call("media.extract_audio", {"project_id": project["id"]},
                                        timeout=60)
                check("audio extracted (16k wav)", extracted.get("ok") is True
                      and str(extracted["result"].get("audio_path", "")).endswith(".wav"))

                library = client.call("media.library", timeout=15)
                check("media library lists source", any(
                    item["project_id"] == project["id"]
                    for item in library["result"]["items"]
                ))

                missing = client.call("transcript.get", {"project_id": project["id"]}, timeout=15)
                check("transcript.get -> NOT_FOUND before transcription",
                      missing.get("ok") is False and missing["error"]["code"] == "NOT_FOUND")
            else:
                check("synthetic sample generated", False, "ffmpeg lavfi failed")

            stt = client.call("stt.info", timeout=30)
            check("stt.info reports faster-whisper", stt["result"].get("import_ok") is True,
                  f"fw {stt['result'].get('faster_whisper')}, cuda {stt['result'].get('cuda_device_count')}")

            print("\n-- clip discovery (Phase 3, synthetic transcript)")
            seg_texts = [
                "Why do most people quit? They never start small enough to build a real habit.",
                "Practice works when you measure it; today we start with one honest weekly test.",
                "Nobody talks about the boring part: showing up daily is the real secret sauce.",
                "So start today, measure weekly, and let the numbers change your mind for good.",
            ]
            durs = [12.0, 14.0, 15.0, 13.0]
            gaps_after = [0.9, 0.1, 0.9, 0.0]
            cursor = 0.0
            segs = []
            for index, seg_duration in enumerate(durs):
                # Synthesise per-word timings so caption rendering can be
                # exercised for real (captions are built from word timings).
                tokens = seg_texts[index].replace("?", "").replace(".", "").split()
                seg_start = cursor
                step = seg_duration / max(1, len(tokens))
                words = []
                for w_index, token in enumerate(tokens):
                    words.append({
                        "word": token,
                        "start": round(seg_start + w_index * step, 3),
                        "end": round(seg_start + (w_index + 1) * step - 0.02, 3),
                        "probability": 0.95,
                    })
                segs.append({
                    "id": index,
                    "start": round(cursor, 3),
                    "end": round(cursor + seg_duration, 3),
                    "text": seg_texts[index],
                    "speaker": None,
                    "words": words,
                })
                cursor += seg_duration + gaps_after[index]
            project_dir = os.path.join(bootstrap, "projects", project["id"])
            with open(os.path.join(project_dir, "transcript.json"), "w", encoding="utf-8") as handle:
                json.dump({"schema_version": 1, "status": "ready", "language": "en",
                           "duration_s": cursor, "segments": segs}, handle)
            project_json_path = os.path.join(project_dir, "project.json")
            with open(project_json_path, "r", encoding="utf-8") as handle:
                project_json = json.load(handle)
            project_json["transcript"] = {"status": "ready", "segment_count": len(segs)}
            with open(project_json_path, "w", encoding="utf-8") as handle:
                json.dump(project_json, handle)

            started = client.call("jobs.start", {
                "type": "discover", "project_id": project["id"],
                "options": {"scorer": "heuristic"},
            }, timeout=15)
            check("discovery job started", started.get("ok") is True, str(started.get("error")))
            job = started["result"]["job"]
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                job = client.call("jobs.get", {"id": job["id"]}, timeout=10)["result"]["job"]
                if job["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.3)
            check("discovery completed", job["status"] == "completed",
                  f"{job['status']} {job.get('error') or ''}")

            clips = client.call("clips.get", {"project_id": project["id"]}, timeout=15)
            check("clips.get returns document", clips.get("ok") is True)
            document = clips["result"]["clips"]
            check("candidates scored 0-100", bool(document["candidates"]) and all(
                0 <= c["score"] <= 100 for c in document["candidates"]))
            check("kept candidates exist", any(c["kept"] for c in document["candidates"]))
            check("no-virality-guarantee label", "not a virality guarantee" in document.get("disclaimer", ""))
            first_id = document["candidates"][0]["id"]
            updated = client.call("clips.update", {
                "project_id": project["id"],
                "updates": [{"id": first_id, "selected": True, "score": 88}],
            }, timeout=15)
            changed = next(c for c in updated["result"]["clips"]["candidates"]
                           if c["id"] == first_id)
            check("manual override persisted",
                  changed["selected"] is True and changed["score"] == 88.0
                  and changed["overridden"] is True and changed["score_engine"] is not None)

            fresh = client.call("projects.create", {"name": "No Clips Yet"})
            missing_clips = client.call("clips.get", {"project_id": fresh["result"]["project"]["id"]},
                                        timeout=10)
            check("clips.get -> NOT_FOUND before discovery",
                  missing_clips.get("ok") is False and missing_clips["error"]["code"] == "NOT_FOUND")

            llm = client.call("llm.info", timeout=15)
            check("llm.info responds", llm.get("ok") is True,
                  f"import_ok={llm.get('result', {}).get('import_ok')}")
            jobs_listing = client.call("jobs.list", timeout=15)
            check("jobs.list ok", jobs_listing.get("ok") is True)

            print("\n-- vision (Phase 4, face detection model)")
            vision = client.call("vision.info", timeout=60)
            vres = vision.get("result", {})
            check("vision.info responds", vision.get("ok") is True,
                  str(vision.get("error") or ""))
            check("vision reports import state honestly",
                  isinstance(vres.get("import_ok"), bool),
                  f"import_ok={vres.get('import_ok')}")
            check("vision reports licence", vres.get("licence") == "MIT",
                  str(vres.get("licence")))
            check("vision declares the exact model file and size",
                  vres.get("model_file") == "face_detection_yunet_2023mar.onnx"
                  and vres.get("expected_size_bytes") == 232589,
                  f"{vres.get('model_file')} {vres.get('expected_size_bytes')} B")
            check("vision reports model absence honestly",
                  vres.get("model_present") is False
                  and vres.get("sha256_verified") is False,
                  "downloads on first render")

            print("\n-- automatic editing (Phase 4, real ffmpeg render)")
            empty_renders = client.call("renders.list", {"project_id": project["id"]}, timeout=15)
            check("renders.list empty before rendering",
                  empty_renders.get("ok") is True
                  and empty_renders["result"]["renders"] == [])

            render_started = client.call("render.start", {
                "project_id": project["id"], "clip_id": first_id,
                "options": {"captions": True, "caption_preset": "clean",
                            "reframe": "face"},
            }, timeout=20)
            check("render.start accepted", render_started.get("ok") is True,
                  str(render_started.get("error") or ""))
            if render_started.get("ok"):
                rjob = render_started["result"]["job"]
                rdeadline = time.monotonic() + 420
                while time.monotonic() < rdeadline:
                    rjob = client.call("jobs.get", {"id": rjob["id"]}, timeout=10)["result"]["job"]
                    if rjob["status"] in ("completed", "failed", "cancelled"):
                        break
                    time.sleep(0.5)
                check("render job completed", rjob["status"] == "completed",
                      f"{rjob['status']} {rjob.get('error') or rjob.get('message') or ''}")

                listing = client.call("renders.list", {"project_id": project["id"]}, timeout=15)
                renders = listing["result"]["renders"]
                check("renders.list returns the render", len(renders) == 1,
                      f"{len(renders)} render(s)")
                if renders:
                    render_id = renders[0]["id"]
                    detail = client.call("render.get", {"project_id": project["id"],
                                                        "render_id": render_id}, timeout=15)
                    meta = detail.get("result", {}).get("render", {})
                    out_path = meta.get("output", {}).get("path", "")
                    check("render.get returns meta", detail.get("ok") is True and bool(meta))
                    check("render output exists on disk",
                          bool(out_path) and os.path.isfile(out_path),
                          os.path.basename(out_path))
                    check("render produced a real 9:16 mp4",
                          bool(out_path) and out_path.endswith(".mp4")
                          and os.path.getsize(out_path) > 50_000
                          if out_path else False,
                          f"{os.path.getsize(out_path) if out_path else 0} bytes")
                    check("captions burned (ASS events generated)",
                          meta.get("plan", {}).get("captions", {}).get("events", 0) > 0,
                          f"{meta.get('plan', {}).get('captions', {}).get('events')} caption lines")
                    check("QC passed at 1080x1920",
                          meta.get("qc", {}).get("passed") is True,
                          meta.get("qc", {}).get("summary", ""))
                    check("QC summary reports resolution first",
                          str(meta.get("qc", {}).get("summary", "")).startswith("1080x1920"))
                    check("render plan records the crop",
                          bool(meta.get("plan", {}).get("crop", {}).get("filter")),
                          f"reframe_mode={meta.get('plan', {}).get('reframe_mode')}")
                    check("reframe_mode recorded", bool(meta.get("plan", {}).get("reframe_mode")),
                          str(meta.get("plan", {}).get("reframe_mode")))
                    after = client.call("vision.info", timeout=30)["result"]
                    check("YuNet model downloaded and verified after render",
                          after.get("model_present") is True
                          and after.get("size_matches") is True
                          and after.get("sha256_verified") is True,
                          f"{after.get('model_size_bytes')} B sha256_ok="
                          f"{after.get('sha256_verified')}")
                    bad_clip = client.call("render.start", {
                        "project_id": project["id"], "clip_id": "nope",
                    }, timeout=15)
                    check("render.start -> NOT_FOUND for unknown clip",
                          bad_clip.get("ok") is False
                          and bad_clip["error"]["code"] == "NOT_FOUND")
                    bad_preset = client.call("render.start", {
                        "project_id": project["id"], "clip_id": first_id,
                        "options": {"caption_preset": "sparkles"},
                    }, timeout=15)
                    check("render.start rejects unknown caption preset",
                          bad_preset.get("ok") is False)
                    missing_render = client.call("render.get", {
                        "project_id": project["id"], "render_id": "r-nope"}, timeout=15)
                    check("render.get -> NOT_FOUND for unknown id",
                          missing_render.get("ok") is False
                          and missing_render["error"]["code"] == "NOT_FOUND")

            print("\n-- editor + review (Phase 5, real edit and join)")
            if sample_ok:
                pid = project["id"]

                blank_edit = client.call("edit.get", {"project_id": pid}, timeout=15)
                edl0 = blank_edit.get("result", {}).get("edl", {})
                check("edit.get returns an empty edit for a new project",
                      blank_edit.get("ok") is True
                      and edl0.get("segments") == []
                      and edl0.get("can_undo") is False,
                      str(edl0.get("schema_version")))

                empty_trim = client.call("edit.apply", {
                    "project_id": pid,
                    "operations": [{"op": "trim", "args": {"segment_id": "s001",
                                                           "start": 0, "end": 5}}],
                }, timeout=15)
                check("edit.apply on an empty edit -> EDIT_EMPTY",
                      empty_trim.get("ok") is False
                      and empty_trim["error"]["code"] == "EDIT_EMPTY",
                      str(empty_trim.get("error") or {}))

                added = client.call("edit.apply", {
                    "project_id": pid,
                    "operations": [
                        {"op": "add", "args": {"clip_id": first_id,
                                               "start": 0.0, "end": 4.0}},
                        {"op": "add", "args": {"clip_id": first_id,
                                               "start": 20.0, "end": 24.0}},
                    ],
                }, timeout=15)
                edl = added.get("result", {}).get("edl", {})
                check("edit.apply adds segments", added.get("ok") is True
                      and edl.get("segment_count") == 2
                      and edl.get("enabled_count") == 2
                      and edl.get("can_undo") is True,
                      str(added.get("error") or ""))
                check("edit segments carry a duration",
                      [round(s["duration_s"], 2) for s in edl.get("segments", [])]
                      == [4.0, 4.0])

                edited = client.call("edit.apply", {
                    "project_id": pid,
                    "operations": [
                        {"op": "crop", "args": {"segment_id": "s001", "mode": "manual",
                                                "x_norm": 0.25, "zoom": 1.4}},
                        {"op": "gain", "args": {"segment_id": "s001", "gain_db": -6.0}},
                        {"op": "overlay_add", "args": {"segment_id": "s001",
                                                       "overlay": {"text": "SMOKE",
                                                                   "position": "top"}}},
                        {"op": "captions", "args": {"segment_id": "s002",
                                                    "enabled": True,
                                                    "preset": "bold"}},
                    ],
                }, timeout=15)
                seg1 = (edited.get("result", {}).get("edl", {})
                        .get("segments", [{}])[0])
                check("edit.apply records crop, gain, overlay and captions",
                      seg1.get("crop") == {"mode": "manual", "x_norm": 0.25,
                                           "zoom": 1.4}
                      and seg1.get("audio_gain_db") == -6.0
                      and seg1.get("overlays", [{}])[0].get("text") == "SMOKE"
                      and edited["result"]["edl"]["segments"][1]["captions"]
                      == {"enabled": True, "preset": "bold"},
                      str(seg1.get("crop")))

                split = client.call("edit.apply", {
                    "project_id": pid,
                    "operations": [{"op": "split", "args": {"segment_id": "s002",
                                                            "at": 22.0}}],
                }, timeout=15)
                check("edit.split produces two halves",
                      split.get("ok") is True
                      and len(split["result"]["edl"]["segments"]) == 3
                      and [round(s["duration_s"], 2)
                           for s in split["result"]["edl"]["segments"]][-2:]
                      == [2.0, 2.0],
                      str([s["duration_s"] for s in
                           split.get("result", {}).get("edl", {}).get("segments", [])]))

                undone = client.call("edit.undo", {"project_id": pid}, timeout=15)
                check("edit.undo restores the pre-split edit",
                      undone.get("ok") is True
                      and len(undone["result"]["edl"]["segments"]) == 2
                      and undone["result"]["edl"]["can_redo"] is True,
                      str(undone.get("error") or ""))
                redone = client.call("edit.redo", {"project_id": pid}, timeout=15)
                check("edit.redo re-applies the split",
                      redone.get("ok") is True
                      and len(redone["result"]["edl"]["segments"]) == 3)

                moved = client.call("edit.apply", {
                    "project_id": pid,
                    "operations": [
                        {"op": "enabled", "args": {"segment_id": "s003",
                                                   "enabled": False}},
                        {"op": "move", "args": {"segment_id": "s001",
                                                "to_index": 2}},
                    ],
                }, timeout=15)
                check("edit.move + disable reorder the cut",
                      [s["id"] for s in moved["result"]["edl"]["segments"]]
                      == ["s002", "s003", "s001"]
                      and moved["result"]["edl"]["enabled_count"] == 2
                      and moved["result"]["edl"]["total_duration_s"] == 6.0,
                      str([(s["id"], s["enabled"]) for s in moved["result"]["edl"]["segments"]]))

                bad_op = client.call("edit.apply", {
                    "project_id": pid,
                    "operations": [{"op": "explode", "args": {}}],
                }, timeout=15)
                check("edit.apply rejects an unknown operation",
                      bad_op.get("ok") is False
                      and bad_op["error"]["code"] == "INVALID_PARAMS")
                bad_window = client.call("edit.apply", {
                    "project_id": pid,
                    "operations": [{"op": "trim", "args": {"segment_id": "s001",
                                                           "start": 0.0, "end": 999.0}}],
                }, timeout=15)
                check("edit.apply rejects an out-of-range trim",
                      bad_window.get("ok") is False,
                      str(bad_window.get("error") or {}))

                review = client.call("review.get", {"project_id": pid}, timeout=15)
                check("review.get starts not_reviewed",
                      review.get("ok") is True
                      and review["result"]["review"]["status"] == "not_reviewed",
                      str(review.get("error") or ""))
                bad_decision = client.call("review.decide", {
                    "project_id": pid, "decision": "maybe", "reviewer": "smoke",
                }, timeout=15)
                check("review.decide rejects an unknown decision",
                      bad_decision.get("ok") is False)
                no_reviewer = client.call("review.decide", {
                    "project_id": pid, "decision": "approved", "reviewer": "  ",
                }, timeout=15)
                check("review.decide requires a reviewer", no_reviewer.get("ok") is False)

                approved = client.call("review.decide", {
                    "project_id": pid, "decision": "approved",
                    "reviewer": "smoke", "note": "good cut",
                }, timeout=15)
                check("review.decide records approval",
                      approved.get("ok") is True
                      and approved["result"]["edl"]["review"]["status"] == "approved"
                      and approved["result"]["edl"]["review"]["decided_by"] == "smoke",
                      str(approved.get("error") or ""))
                approved_review = client.call("review.get", {"project_id": pid},
                                              timeout=15)["result"]["review"]
                check("compliance is honestly not_evaluated (Phase 7)",
                      approved_review["compliance"]["status"] == "not_evaluated")
                check("approved edit still reports a render blocker",
                      bool(approved_review["render_blockers"]),
                      str(approved_review["render_blockers"]))

                after_approval = client.call("edit.apply", {
                    "project_id": pid,
                    "operations": [{"op": "gain", "args": {"segment_id": "s001",
                                                           "gain_db": -3.0}}],
                }, timeout=15)
                check("editing after approval forces re-review",
                      after_approval["result"]["edl"]["review"]["status"]
                      == "not_reviewed")
                check("superseded verdict is kept in the review history",
                      any(h.get("decision") == "approved"
                          for h in after_approval["result"]["edl"]["review"]["history"]))

                # Re-approve, then render the real cut: two 4s segments joined
                # by the concat demuxer must come out as one 1080x1920 file.
                client.call("review.decide", {
                    "project_id": pid, "decision": "approved", "reviewer": "smoke",
                }, timeout=15)
                edit_render = client.call("edit.render.start", {
                    "project_id": pid,
                }, timeout=20)
                check("edit.render.start accepted",
                      edit_render.get("ok") is True,
                      str(edit_render.get("error") or ""))
                if edit_render.get("ok"):
                    ejob = edit_render["result"]["job"]
                    edeadline = time.monotonic() + 600
                    while time.monotonic() < edeadline:
                        ejob = client.call("jobs.get", {"id": ejob["id"]},
                                           timeout=10)["result"]["job"]
                        if ejob["status"] in ("completed", "failed", "cancelled"):
                            break
                        time.sleep(0.5)
                    check("edit render job completed",
                          ejob["status"] == "completed",
                          f"{ejob['status']} {ejob.get('error') or ejob.get('message') or ''}")
                    rendered_edits = client.call("renders.list", {
                        "project_id": pid}, timeout=15)["result"]["renders"]
                    edit_renders = [r for r in rendered_edits
                                    if r.get("origin") == "editor"]
                    check("renders.list shows the editor render",
                          len(edit_renders) == 1,
                          f"{len(edit_renders)} editor render(s)")
                    if edit_renders:
                        emeta = client.call("render.get", {
                            "project_id": pid,
                            "render_id": edit_renders[0]["id"]},
                            timeout=15)["result"]["render"]
                        epath = emeta.get("output", {}).get("path", "")
                        check("editor render wrote a real joined mp4",
                              bool(epath) and os.path.isfile(epath)
                              and epath.endswith(".mp4")
                              and os.path.getsize(epath) > 50_000,
                              f"{os.path.basename(epath)} "
                              f"{os.path.getsize(epath) if epath else 0} bytes")
                        check("editor render joined the 2 enabled segments in order",
                              len(emeta.get("segments", [])) == 2
                              and [s.get("duration_s") for s in emeta.get("segments", [])]
                              == [2.0, 4.0]
                              and "edited from 6.0s" in emeta.get("qc", {}).get("summary", ""),
                              str([s.get("duration_s") for s in emeta.get("segments", [])]))
                        check("editor render QC passed at 1080x1920",
                              emeta.get("qc", {}).get("passed") is True,
                              emeta.get("qc", {}).get("summary", ""))
                        overlay_plan = [o.get("text") for out in emeta.get("outputs", [])
                                       for o in out.get("plan", {}).get("overlays", [])]
                        check("editor render applied the text overlay",
                              overlay_plan == ["SMOKE"],
                              str(overlay_plan))

                nothing_to_undo = client.call("edit.undo", {
                    "project_id": client.call("projects.create",
                                              {"name": "No Edit"})["result"]["project"]["id"],
                }, timeout=15)
                check("edit.undo on a fresh project -> NOTHING_TO_UNDO",
                      nothing_to_undo.get("ok") is False
                      and nothing_to_undo["error"]["code"] == "NOTHING_TO_UNDO")
                missing_edit = client.call("edit.get", {
                    "project_id": "does-not-exist"}, timeout=15)
                check("edit.get -> NOT_FOUND for an unknown project",
                      missing_edit.get("ok") is False)

            print("\n-- batch processing (Phase 6, persistent queue)")
            data_root = client.call("engine.info", timeout=15)["result"]["data_root"]
            empty_queue = client.call("queue.list", timeout=15)
            check("queue.list responds", empty_queue.get("ok") is True)
            db_path = empty_queue.get("result", {}).get("db_path", "")
            check("queue database is a real file on disk",
                  bool(db_path) and os.path.isfile(db_path),
                  db_path.replace(data_root, "<data_root>"))
            check("queue starts empty", empty_queue["result"]["jobs"] == [])

            # Hold the queue so the ordering checks cannot race the worker.
            client.call("queue.set_paused", {"paused": True}, timeout=10)
            ghost = client.call("queue.enqueue", {
                "type": "render", "project_id": project["id"],
                "params": {"clip_id": "ghost-clip"},
            }, timeout=15)
            check("queue.enqueue accepts a job", ghost.get("ok") is True,
                  str(ghost.get("error") or ""))
            ghost_id = ghost["result"]["jobs"][0]["id"]

            render_ids = []
            if ff_found and fp_found:
                clip = next(c for c in document["candidates"] if c["id"] == first_id)
                batch = client.call("queue.enqueue", {
                    "items": [
                        {"type": "render", "project_id": project["id"],
                         "params": {"clip_id": first_id,
                                    "caption_preset": "clean",
                                    "media_seconds": clip["duration_s"]}},
                        {"type": "render", "project_id": project["id"],
                         "params": {"clip_id": first_id, "reframe": "center",
                                    "media_seconds": clip["duration_s"]}},
                    ],
                }, timeout=15)
                check("queue.enqueue accepts a batch", batch.get("ok") is True
                      and len(batch["result"]["jobs"]) == 2,
                      str(batch.get("error") or ""))
                render_ids = [job["id"] for job in batch["result"]["jobs"]]

            queued = client.call("queue.list", timeout=15)["result"]
            check("paused queue does not start anything",
                  all(job["status"] == "queued" for job in queued["jobs"])
                  and queued["running_id"] is None,
                  str([job["status"] for job in queued["jobs"]]))
            check("queue-level pause is reported", queued["queue_paused"] is True)

            reordered = client.call("queue.reorder",
                                    {"id": ghost_id, "position": 0}, timeout=10)
            check("queue.reorder moves a job to the front",
                  reordered.get("ok") is True
                  and reordered["result"]["jobs"][0]["id"] == ghost_id,
                  str(reordered.get("error") or ""))
            client.call("queue.reorder", {"id": ghost_id, "position": 99},
                        timeout=10)

            client.call("queue.set_paused", {"paused": False}, timeout=10)
            check("queue resumes after unpausing",
                  client.call("queue.list", timeout=15)["result"]["queue_paused"]
                  is False)

            ghost_job = wait_for_job(client, ghost_id)
            check("a job that cannot be resolved fails on its own",
                  ghost_job["status"] == "failed"
                  and ghost_job["error_code"] == "NOT_FOUND",
                  f"{ghost_job['status']} {ghost_job.get('error') or ''}")

            for job_id in render_ids:
                job = wait_for_job(client, job_id)
                check("queued render completed", job["status"] == "completed",
                      f"{job['status']} {job.get('error') or job.get('message') or ''}")
                check("queued render measured real work time",
                      job["work_s"] > 0.0 and job["media_s"] > 0.0,
                      f"{job['work_s']}s work, {job['media_s']}s media")
            if render_ids:
                check("the bad job did not block the good ones",
                      all(wait_for_job(client, jid)["status"] == "completed"
                          for jid in render_ids),
                      "both renders ran after the failure")

            queue_stats = client.call("queue.stats", timeout=30)["result"]
            measured = queue_stats["stats"]
            check("queue reports measured throughput only",
                  measured["speed_x"] is None or measured["speed_x"] > 0,
                  f"{measured['completed_media_s']}s media / "
                  f"{measured['completed_work_s']}s work = "
                  f"{measured['speed_x']}x realtime")
            check("queue counts add up",
                  sum(measured["counts"].values()) == measured["total"],
                  str(measured["counts"]))
            panel = queue_stats.get("system", {})
            check("queue.stats carries the full resource panel",
                  bool(panel.get("cpu", {}).get("cores_logical"))
                  and bool(panel.get("ram", {}).get("total_mb"))
                  and "gpus" in panel and "storage" in panel,
                  f"cpu={panel.get('cpu', {}).get('usage_pct')}% "
                  f"ram={panel.get('ram', {}).get('usage_pct')}% "
                  f"gpus={len(panel.get('gpus', []))}")

            retried = client.call("queue.retry", {"id": ghost_id}, timeout=15)
            check("retry puts a failed job back in the run stream",
                  retried.get("ok") is True
                  and retried["result"]["job"]["status"] in ("queued", "running"),
                  str(retried.get("error") or retried.get("result") or ""))
            retried_job = wait_for_job(client, ghost_id)
            check("retry keeps the attempt count and repeats the failure",
                  retried_job["status"] == "failed"
                  and retried_job["attempts"] == 2,
                  f"attempts={retried_job['attempts']}")

            already = client.call("queue.resume", {"id": ghost_id}, timeout=10)
            check("resume on a non-paused job is rejected",
                  already.get("ok") is False
                  and already["error"]["code"] == "JOB_NOT_PAUSED",
                  str(already.get("error") or ""))
            bad_type = client.call("queue.enqueue",
                                   {"type": "telepathy", "project_id": project["id"]},
                                   timeout=10)
            check("queue.enqueue rejects an unknown job type",
                  bad_type.get("ok") is False)
            missing = client.call("queue.get", {"id": "q-nope"}, timeout=10)
            check("queue.get -> NOT_FOUND for an unknown job",
                  missing.get("ok") is False
                  and missing["error"]["code"] == "NOT_FOUND")

            # Hold the queue first, then add a job: it must stay 'queued' on disk so the
            # restart can be compared against a settled snapshot.
            client.call("queue.set_paused", {"paused": True}, timeout=10)
            survived = client.call("queue.enqueue", {
                "type": "render", "project_id": project["id"],
                "params": {"clip_id": "ghost-clip"},
            }, timeout=15)["result"]["jobs"][0]["id"]

            # Real restart: the queue must come back exactly as it was.
            settle = time.monotonic() + 60
            before = {}
            while time.monotonic() < settle:
                before = client.call("queue.list", timeout=15)["result"]
                if not any(job["status"] == "running" for job in before["jobs"]):
                    break
                time.sleep(0.3)
            before_jobs = {job["id"]: job["status"] for job in before["jobs"]}
            check("the queue is settled before the restart",
                  all(status != "running" for status in before_jobs.values()),
                  str(before_jobs))
            exit_code = client.close()
            check("engine shuts down cleanly before the restart test",
                  exit_code == 0, f"exit={exit_code}")
            client = EngineClient(bootstrap)
            client.wait_for_event("engine.ready", timeout=20)
            after = client.call("queue.list", timeout=15)["result"]
            after_jobs = {job["id"]: job["status"] for job in after["jobs"]}
            check("queue survives an engine restart unchanged",
                  after_jobs == before_jobs and after["queue_paused"] is True,
                  f"{len(after_jobs)} jobs reloaded from SQLite")
            check("the queue is still paused after the restart",
                  after["queue_paused"] is True)
            check("completed history is intact after the restart",
                  sum(after["stats"]["counts"].values()) == len(before_jobs),
                  str(after["stats"]["counts"]))

            client.call("queue.set_paused", {"paused": False}, timeout=10)
            resumed_job = wait_for_job(client, survived)
            check("a queued job resumes after the restart",
                  resumed_job["status"] == "failed"
                  and resumed_job["error_code"] == "NOT_FOUND",
                  f"{resumed_job['status']} {resumed_job.get('error') or ''}")

            cleared = client.call("queue.clear", timeout=15)
            check("queue.clear removes finished jobs",
                  cleared.get("ok") is True and cleared["result"]["removed"] > 0,
                  f"removed={cleared.get('result', {}).get('removed')}")
            check("queue is empty after clearing",
                  client.call("queue.list", timeout=15)["result"]["jobs"] == [])
            protected = client.call("queue.clear", {"statuses": ["queued"]},
                                    timeout=10)
            check("queue.clear refuses to delete queued jobs",
                  protected.get("ok") is False)

            print("\n-- campaigns + compliance (Phase 7, over the wire)")
            camp = client.call("campaign.create", {
                "name": "Smoke Campaign", "platform": "tiktok",
                "hashtags": ["#smoke"], "authorization": "own"}, timeout=10)
            check("campaign.create works", camp.get("ok") is True
                  and camp["result"]["campaign"]["platform"] == "tiktok",
                  str(camp.get("error") or ""))
            smoke_campaign = camp["result"]["campaign"]
            bad_platform = client.call("campaign.create", {
                "name": "X", "platform": "myspace"}, timeout=10)
            check("campaign.create rejects an unknown platform",
                  bad_platform.get("ok") is False)
            smoke_attach = client.call("campaign.attach", {
                "id": smoke_campaign["id"], "project_id": pid}, timeout=10)
            check("campaign.attach links the project",
                  smoke_attach.get("ok") is True
                  and pid in smoke_attach["result"]["campaign"]["project_ids"],
                  str(smoke_attach.get("error") or ""))
            compliance = client.call("compliance.run", {"project_id": pid},
                                     timeout=120)
            comp_doc = compliance["result"]["compliance"]
            # This project's cut was approved in the Phase 5 section and the
            # campaign authorization is 'own', so the machine may PASS it:
            # approved review + own footage + real render = publish-ready.
            check("compliance.run earned a passed verdict",
                  compliance.get("ok") is True
                  and comp_doc["verdict"] == "passed",
                  f"verdict={comp_doc.get('verdict')} "
                  f"checks={len(comp_doc.get('checks') or [])}")
            review_check = next((c for c in comp_doc["checks"]
                                 if c["name"] == "human_review"), {})
            check("the human_review check reflects the approval",
                  review_check.get("status") == "pass",
                  review_check.get("detail", ""))
            override = client.call("compliance.override", {
                "project_id": pid, "decision": "allow_publish",
                "author": "smoke", "reason": "smoke test override"}, timeout=10)
            check("override records author and flips publish_ready",
                  override.get("ok") is True
                  and override["result"]["compliance"]["publish_ready"] is True,
                  str(override.get("error") or ""))
            no_reason = client.call("compliance.override", {
                "project_id": pid, "decision": "allow_publish",
                "author": "smoke", "reason": ""}, timeout=10)
            check("override without a reason is rejected",
                  no_reason.get("ok") is False)

            print("\n-- youtube publishing (Phase 8, over the wire)")
            yt_status = client.call("youtube.status", timeout=10)
            check("youtube.status is none without a grant",
                  yt_status.get("ok") is True
                  and yt_status["result"]["status"] == "none"
                  and "youtube.upload" in yt_status["result"].get("scope", ""),
                  str(yt_status.get("error") or ""))
            disc = client.call("youtube.disconnect", timeout=10)
            check("youtube.disconnect is honest with nothing stored",
                  disc.get("ok") is True
                  and disc["result"]["blob_removed"] is False)
            publish_unknown = client.call("publish.start", {
                "project_id": pid, "render_id": "r-smoke-none"}, timeout=10)
            check("publish.start unknown render is NOT_FOUND",
                  publish_unknown.get("ok") is False
                  and publish_unknown.get("error", {}).get("code") == "NOT_FOUND")
            publish_norid = client.call("publish.start", {
                "project_id": pid}, timeout=10)
            check("publish.start without render_id is INVALID_PARAMS",
                  publish_norid.get("ok") is False
                  and publish_norid.get("error", {}).get("code")
                  == "INVALID_PARAMS")
            connect_bad_port = client.call("youtube.connect.start", {
                "port": 1}, timeout=10)
            check("youtube.connect.start rejects a privileged port",
                  connect_bad_port.get("ok") is False
                  and connect_bad_port.get("error", {}).get("code")
                  == "INVALID_PARAMS")

            print("\n-- automatic posting (Phase 9)")
            ap_status = client.call("autopost.status", timeout=10)
            check("autopost ships OFF in safe mode",
                  ap_status.get("ok") is True
                  and ap_status["result"]["autopost"]["config"]["enabled"] is False
                  and ap_status["result"]["autopost"]["config"]["mode"] == "safe",
                  str(ap_status.get("error") or ""))
            ap_bad_mode = client.call("autopost.configure", {
                "updates": {"mode": "full"}}, timeout=10)
            check("full mode without confirmation is refused over the wire",
                  ap_bad_mode.get("ok") is False
                  and ap_bad_mode.get("error", {}).get("code") == "INVALID_PARAMS")
            ap_cfg = client.call("autopost.configure", {
                "updates": {"enabled": True, "mode": "semi",
                            "limits": {"max_posts_per_day": 2}}}, timeout=10)
            check("autopost.configure applies validated updates",
                  ap_cfg.get("ok") is True
                  and ap_cfg["result"]["autopost"]["enabled"] is True
                  and ap_cfg["result"]["autopost"]["mode"] == "semi"
                  and ap_cfg["result"]["autopost"]["limits"]["max_posts_per_day"] == 2,
                  str(ap_cfg.get("error") or ""))
            ap_enroll = client.call("autopost.enroll", {
                "project_id": pid, "render_id": "r-smoke-none",
                "metadata": {"title": "Smoke autopost"}}, timeout=10)
            check("autopost.enroll stores the enrollment",
                  ap_enroll.get("ok") is True
                  and pid in ap_enroll["result"]["autopost"]["enrollments"],
                  str(ap_enroll.get("error") or ""))
            ap_run = client.call("autopost.run", timeout=30)
            check("autopost.run never publishes when blocked",
                  ap_run.get("ok") is True
                  and ap_run["result"]["autopost"]["started"] == 0
                  and ap_run["result"]["autopost"]["results"][0]["blocked_by"],
                  str(ap_run.get("error") or ""))
            ap_confirm = client.call("autopost.confirm", {
                "project_id": pid}, timeout=10)
            check("autopost.confirm refuses without a verified YouTube grant",
                  ap_confirm.get("ok") is False
                  and ap_confirm.get("error", {}).get("code")
                  == "YT_NOT_CONNECTED")
            ap_unenroll = client.call("autopost.unenroll", {
                "project_id": pid}, timeout=10)
            check("autopost.unenroll removes the enrollment",
                  ap_unenroll.get("ok") is True
                  and pid not in ap_unenroll["result"]["autopost"]["enrollments"],
                  str(ap_unenroll.get("error") or ""))
            ap_off = client.call("autopost.configure", {
                "updates": {"enabled": False}}, timeout=10)
            check("autopost can be switched back OFF",
                  ap_off.get("ok") is True
                  and ap_off["result"]["autopost"]["enabled"] is False)

            print("\n-- analytics (Phase 10)")
            ana = client.call("analytics.get", timeout=15)
            rep = ana.get("result", {}).get("analytics", {})
            check("analytics.get responds",
                  ana.get("ok") is True and bool(rep),
                  str(ana.get("error") or ""))
            check("analytics totals derive from the real stores",
                  rep.get("processing", {}).get("projects", 0) >= 1,
                  f"projects={rep.get('processing', {}).get('projects')}")
            check("analytics no analytics-dir self-count",
                  not any(entry.get("name") == "analytics"
                          for entry in rep.get("storage", {}).get("per_dir", [])))
            check("analytics has generated_at stamp",
                  isinstance(rep.get("generated_at"), str))
            snap_path = os.path.join(data_root, "analytics", "summary.json")
            check("analytics snapshot persisted",
                  os.path.isfile(snap_path))

            print("\n-- diagnostics (full run, includes a real encode)")
            diag = client.call("diag.run", timeout=120)
            checks = {c["name"]: c for c in diag["result"]["checks"]}
            check("all 11 checks ran", len(checks) == 11,
                  f"{len(checks)}: {sorted(checks)}")
            for name in ("engine", "settings", "structure", "storage"):
                check(f"diag.{name} passes", checks.get(name, {}).get("status") == "pass",
                      checks.get(name, {}).get("detail", ""))
            if ff_found and fp_found:
                check("diag.ffmpeg passes", checks["ffmpeg"]["status"] == "pass")
                check("diag.ffmpeg_functional passes (real encode)",
                      checks["ffmpeg_functional"]["status"] == "pass",
                      checks["ffmpeg_functional"]["detail"])
            else:
                check("diag.ffmpeg honest fail when absent", checks["ffmpeg"]["status"] == "fail")
            gpu_status = checks.get("gpu", {}).get("status")
            check("diag.gpu pass-or-warn (no fabrication)", gpu_status in ("pass", "warn"), gpu_status)
            stt_status = checks.get("stt", {}).get("status")
            check("diag.stt pass (faster-whisper importable)", stt_status == "pass",
                  checks.get("stt", {}).get("detail", ""))
            llm_status = checks.get("llm", {}).get("status")
            check("diag.llm pass-or-warn (optional dependency)", llm_status in ("pass", "warn"),
                  checks.get("llm", {}).get("detail", ""))
            vision_status = checks.get("vision", {}).get("status")
            check("diag.vision pass-or-warn (optional dependency)",
                  vision_status in ("pass", "warn"), checks.get("vision", {}).get("detail", ""))

            print("\n-- error handling")
            unknown = client.call("no.such.method", timeout=10)
            check("unknown method -> METHOD_NOT_FOUND", unknown.get("ok") is False
                  and unknown["error"]["code"] == "METHOD_NOT_FOUND")
            raw_id = client.send_raw('{"v": 1, "id": "raw-bad", "method": ')
            # Malformed JSON cannot carry a usable id, so the engine replies with id=null.
            reply = client.wait_response("None", timeout=10)
            check("malformed json -> PARSE_ERROR", reply.get("ok") is False
                  and reply["error"]["code"] == "PARSE_ERROR")

            print("\n-- shutdown")
            exit_code = client.close()
            check("graceful shutdown exits 0", exit_code == 0, f"exit={exit_code}")
        finally:
            try:
                if client.proc.poll() is None:
                    client.proc.kill()
                # Wait for the process to actually exit so its log file
                # handles are released before the temp dir is removed.
                try:
                    client.proc.wait(timeout=10)
                except Exception:
                    pass
            except Exception:
                pass

    print(f"\n=== RESULT: {PASS} passed, {FAIL} failed ===")
    if FAILURES:
        print("Failed checks:", ", ".join(FAILURES))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
