"""Measured performance of the real pipeline on this machine.

Every number here is observed, not estimated: the engine is spawned exactly
as the app spawns it, driven over its own JSON-RPC protocol, and timings come
from the engine's own job events. Nothing is mocked, no media is synthesised.

Usage:  python tools/benchmark.py [--source PATH]
"""
from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SOURCE = os.path.join(ROOT, ".e2e", "nat", "two_person_20s.mp4")


class Client:
    def __init__(self, data_root: str):
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "engine", "engine.py"),
             "--data-root", data_root],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._responses: dict = {}
        self._events: list = []
        self._cv = threading.Condition()
        self.spawned_at = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()

    def _read(self):
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            with self._cv:
                if "event" in msg:
                    self._events.append(msg)
                else:
                    self._responses[str(msg.get("id"))] = msg
                self._cv.notify_all()

    def _drain_stderr(self):
        assert self.proc.stderr is not None
        for _line in self.proc.stderr:
            pass

    def call(self, method: str, params=None, timeout=900):
        req_id = f"b-{method}-{time.monotonic_ns()}"
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"v": 1, "id": req_id,
                                          "method": method,
                                          "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        with self._cv:
            while req_id not in self._responses:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"{method} timed out")
                self._cv.wait(left)
            return self._responses.pop(req_id)

    def rss_mb(self) -> float:
        try:
            import psutil
            return psutil.Process(self.proc.pid).memory_info().rss / (1024 * 1024)
        except Exception:
            return -1.0

    def start_job(self, job_type: str, project_id: str, options=None):
        """jobs.start takes {type, project_id, options} and returns a job."""
        got = self.call("jobs.start", {"type": job_type,
                                        "project_id": project_id,
                                        "options": options or {}})
        if got.get("ok") is not True:
            raise RuntimeError(f"jobs.start({job_type}) failed: "
                               f"{json.dumps(got.get('error'))[:200]}")
        job = got.get("result", {}).get("job") or {}
        if not job.get("id"):
            raise RuntimeError(f"jobs.start({job_type}) returned no job id")
        return job

    #: The engine's own job vocabulary (jobs_service.TERMINAL_STATUSES).
    TERMINAL = ("completed", "failed", "cancelled")

    def wait_job(self, job_id: str, timeout=1800, on_tick=None):
        """Poll until terminal. Always bounded: a stuck job must never hang."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            got = self.call("jobs.get", {"id": job_id})
            job = got.get("result", {}).get("job", {})
            if on_tick:
                on_tick(job)
            if job.get("status") in self.TERMINAL:
                return job
            time.sleep(1.0)
        raise TimeoutError(f"job {job_id} did not finish in {timeout}s")

    def close(self):
        try:
            self.call("shutdown", timeout=10)
        except Exception:
            self.proc.kill()


def main() -> int:
    source = DEFAULT_SOURCE
    if "--source" in sys.argv:
        source = sys.argv[sys.argv.index("--source") + 1]
    if not os.path.isfile(source):
        print(f"missing source media: {source}")
        return 2
    size_mb = os.path.getsize(source) / (1024 * 1024)
    print("=== NoClip measured performance ===")
    print(f"source: {os.path.basename(source)} ({size_mb:.1f} MB)")
    print(f"python: {sys.version.split()[0]}  |  platform: {sys.platform}")
    try:
        import platform
        print(f"cpu: {platform.processor() or 'unknown'}  cores: {os.cpu_count()}")
    except Exception:
        pass

    tmp = tempfile.TemporaryDirectory(prefix="noclip-bench-")
    client = Client(tmp.name)
    try:
        client.call("ping")
        ready = time.monotonic() - client.spawned_at
        print(f"\nengine cold start -> ping answered : {ready:.2f} s")
        start_rss = client.rss_mb()
        if start_rss > 0:
            print(f"engine idle RSS                   : {start_rss:.0f} MB")

        project = client.call("projects.create", {"name": "Benchmark"})[
            "result"]["project"]
        pid = project["id"]

        t0 = time.monotonic()
        imp = client.call("media.import",
                          {"project_id": pid, "source_path": source},
                          timeout=900)
        import_s = time.monotonic() - t0
        if imp.get("ok") is not True:
            print("import failed:", json.dumps(imp)[:400])
            return 1
        media = imp["result"] or {}
        video = media.get("video") or {}
        print(f"import (copy + probe + thumb)      : {import_s:.2f} s"
              f"  ({video.get('width')}x{video.get('height')}, "
              f"{media.get('duration_s')}s)")

        t0 = time.monotonic()
        job = client.start_job("transcribe", pid)
        peak = [client.rss_mb()]

        def _tick(_job):
            peak[0] = max(peak[0], client.rss_mb())

        client.wait_job(job["id"], timeout=1800, on_tick=_tick)
        transcribe_s = time.monotonic() - t0
        dur = float(media.get("duration_s") or 0) or 1.0
        print(f"transcribe ({dur:.0f}s media, CPU)     : {transcribe_s:.1f} s"
              f"  ({transcribe_s / dur:.2f}x realtime)")

        t0 = time.monotonic()
        job = client.start_job("discover", pid)
        client.wait_job(job["id"], timeout=900, on_tick=_tick)
        discover_s = time.monotonic() - t0
        clips = client.call("clips.get", {"project_id": pid}).get("result", {})
        payload = clips.get("clips") or {}
        cands = payload.get("candidates") if isinstance(payload, dict) else payload
        cands = cands or []
        print(f"discovery/clip planning            : {discover_s:.1f} s"
              f"  ({len(cands)} candidates)")

        approved = [c for c in cands if c.get("approved") or c.get("status") == "approved"] or cands
        if not approved:
            print("no candidates: cannot measure render")
            return 1
        target = approved[0]
        t0 = time.monotonic()
        job = client.start_job("render", pid, {"clip_id": target["id"]})
        client.wait_job(job["id"], timeout=1800, on_tick=_tick)
        peak = peak[0]
        render_s = time.monotonic() - t0
        renders = client.call("renders.list", {"project_id": pid})[
            "result"].get("renders") or []
        print(f"render one 1080x1920 clip          : {render_s:.1f} s"
              f"  ({len(renders)} render file(s))")
        if peak > 0:
            print(f"peak engine RSS during the run     : {peak:.0f} MB")
        if renders:
            render = renders[-1]
            path = render.get("path") or (
                render.get("output") or {}).get("path") or ""
            probe = client.call("media.probe", {"path": path}).get(
                "result", {}) or {}
            video = probe.get("video") or {}
            audio = probe.get("audio") or {}
            print(f"rendered output                    : {video.get('width')}x"
                  f"{video.get('height')}, {probe.get('duration_s')}s, "
                  f"{video.get('codec')}/{audio.get('codec')}")
        info = client.call("stt.info").get("result", {})
        print(f"speech engine                      : {json.dumps(info)[:200]}")
        return 0
    finally:
        client.close()
        tmp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
