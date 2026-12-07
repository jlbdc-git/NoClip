#!/usr/bin/env python3
"""Phase 10 benchmark suite.

Measures REAL timings against the real engine subprocess — no synthetic
numbers. It exercises:

  * engine boot (launch -> first healthy RPC response)
  * cheap RPC latency (engine.info ping loop)
  * project lifecycle (create -> list -> get -> delete)
  * queue lifecycle (enqueue -> list -> cancel)
  * analytics computation over a synthetic project batch
  * FFmpeg pipeline floor (if ffmpeg.exe is on PATH): a real tiny
    transcode is timed so render-cost baselines exist.

Each benchmark prints p50/p95/max over N repetitions and the suite exits
0 so it can run in CI/quick checks. Results are also written to
<data_root>/analytics/benchmark.json for the dashboard.

Run:  python engine/tests/benchmark.py [--reps N] [--json PATH]
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # so "tests.smoke_test" import resolves
from tests.smoke_test import EngineClient  # noqa: E402

ENGINE_ENTRY = HERE.parent / "engine.py"


def now_fn() -> float:
    return time.perf_counter()


def summarize(samples_ms: list[float]) -> dict:
    samples_ms = sorted(samples_ms)
    n = len(samples_ms)
    p95 = samples_ms[min(n - 1, int(round(0.95 * (n - 1))))]
    return {
        "n": n,
        "min_ms": round(samples_ms[0], 2),
        "p50_ms": round(statistics.median(samples_ms), 2),
        "p95_ms": round(p95, 2),
        "max_ms": round(samples_ms[-1], 2),
        "mean_ms": round(statistics.fmean(samples_ms), 2),
    }


def bench_engine_boot(bootstrap_root: str) -> dict:
    """Time engine launch until the first successful RPC response."""
    start = now_fn()
    client = EngineClient(bootstrap_root)
    try:
        resp = client.call("engine.info", timeout=90)
        assert resp.get("ok"), resp
    except Exception:
        client.close()
        raise
    boot_ms = (now_fn() - start) * 1000.0
    shutdown_ms = 0.0
    try:
        s0 = now_fn()
        client.call("shutdown", timeout=30)
        shutdown_ms = (now_fn() - s0) * 1000.0
    finally:
        code = client.proc.wait(timeout=15)
    assert code == 0, f"engine exited with {code}"
    return {"boot_ms": round(boot_ms, 1), "shutdown_ms": round(shutdown_ms, 1)}


def bench_cheap_rpc(client: EngineClient, reps: int) -> dict:
    samples = []
    for _ in range(reps):
        t0 = now_fn()
        resp = client.call("engine.info", timeout=15)
        dt = (now_fn() - t0) * 1000.0
        assert resp.get("ok"), resp
        samples.append(dt)
    return summarize(samples)


def bench_project_lifecycle(client: EngineClient, reps: int) -> dict:
    samples = []
    names = []
    for i in range(reps):
        t0 = now_fn()
        created = client.call("projects.create",
                              {"name": f"benchmark-run-{i}"}, timeout=15)
        assert created.get("ok"), created
        _pid = created["result"]["project"]["id"]
        lst = client.call("projects.list", None, timeout=15)
        assert lst.get("ok"), lst
        got = client.call("projects.get", {"id": _pid}, timeout=15)
        assert got.get("ok"), got
        deleted = client.call("projects.delete", {"id": _pid}, timeout=15)
        assert deleted.get("ok"), deleted
        names.append(_pid)
        samples.append((now_fn() - t0) * 1000.0)
    return summarize(samples)


def bench_queue_lifecycle(client: EngineClient, reps: int, project_id: str) -> dict:
    samples = []
    for i in range(reps):
        t0 = now_fn()
        add = client.call("queue.enqueue", {
            "type": "discover",
            "project_id": project_id,
            "params": {"render_id": f"bench-{i}",
                       "metadata": {"title": f"bench-{i}"}}},
                          timeout=15)
        assert add.get("ok"), add
        _jid = add["result"]["jobs"][0]["id"]
        lst = client.call("queue.list", None, timeout=15)
        assert lst.get("ok"), lst
        # Cancel if still cancellable (a worker may already have consumed the
        # job or advanced it; that is fine — we only measure add+list latency).
        try:
            client.call("queue.cancel", {"id": _jid}, timeout=15)
        except Exception:
            pass
        samples.append((now_fn() - t0) * 1000.0)
    return summarize(samples)


def bench_analytics(client: EngineClient, reps: int) -> dict:
    """Analytics recompute cost after some real project churn."""
    samples = []
    for _ in range(reps):
        t0 = now_fn()
        resp = client.call("analytics.get", None, timeout=120)
        dt = (now_fn() - t0) * 1000.0
        assert resp.get("ok"), resp
        samples.append(dt)
    return summarize(samples)


def bench_ffmpeg_floor() -> dict:
    """If ffmpeg exists: time a real 1-second 480p transcode (pipeline floor)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return {"available": False}
    with tempfile.TemporaryDirectory(prefix="ai-clipper-bench-") as tmp:
        out = str(Path(tmp) / "out.mp4")
        generated = str(Path(tmp) / "in.avi")
        t0 = now_fn()
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "color=c=black:s=480x854:d=1:r=12",
             "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
             generated],
            check=True, timeout=120)
        testclip_ms = (now_fn() - t0) * 1000.0
        t0 = now_fn()
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-i", generated, "-c:v", "libx264", "-preset", "veryfast",
             out],
            check=True, timeout=120)
        transcode_ms = (now_fn() - t0) * 1000.0
    return {"available": True,
            "tiny_generate_ms": round(testclip_ms, 1),
            "1s_854x480_transcode_ms": round(transcode_ms, 1)}


def main() -> int:
    parser = argparse.ArgumentParser(description="AI Clipper engine benchmark")
    parser.add_argument("--reps", type=int, default=10,
                        help="Repetitions per RPC benchmark (default 10)")
    parser.add_argument("--json", default=None,
                        help="Optional path to also write the JSON results")
    args = parser.parse_args()
    reps = max(1, args.reps)

    print("=== AI Clipper engine benchmark (Phase 10) ===")
    results: dict = {}

    with tempfile.TemporaryDirectory(prefix="ai-clipper-bench-") as bootstrap:
        boot = bench_engine_boot(bootstrap)
        results["engine_boot"] = boot
        print(f"engine_boot: boot={boot['boot_ms']}ms, "
              f"graceful_shutdown={boot['shutdown_ms']}ms (1 run)")

        client = EngineClient(bootstrap)
        try:
            # Seed 8 real projects so list/analytics have real data to process.
            pids = []
            for i in range(8):
                created = client.call("projects.create",
                                      {"name": f"Benchmark seed {i}"}, timeout=15)
                assert created.get("ok"), created
                pids.append(created["result"]["project"]["id"])

            results["cheap_rpc_latency"] = bench_cheap_rpc(client, reps)
            r = results["cheap_rpc_latency"]
            print(f"cheap_rpc_latency (engine.info): p50={r['p50_ms']}ms "
                  f"p95={r['p95_ms']}ms max={r['max_ms']}ms (n={r['n']})")

            results["project_lifecycle"] = bench_project_lifecycle(
                client, max(3, reps // 2))
            r = results["project_lifecycle"]
            print(f"project_lifecycle (create+list+get+delete): "
                  f"p50={r['p50_ms']}ms p95={r['p95_ms']}ms (n={r['n']})")

            results["queue_lifecycle"] = bench_queue_lifecycle(
                client, max(3, reps // 2), pids[0])
            r = results["queue_lifecycle"]
            print(f"queue_lifecycle (add+list+cancel): "
                  f"p50={r['p50_ms']}ms p95={r['p95_ms']}ms (n={r['n']})")

            results["analytics_recompute"] = bench_analytics(client, reps)
            r = results["analytics_recompute"]
            print(f"analytics_recompute (analytics.get): "
                  f"p50={r['p50_ms']}ms p95={r['p95_ms']}ms (n={r['n']})")
        finally:
            code = client.close()
            assert code == 0, f"engine exited with {code}"

    results["ffmpeg_pipeline_floor"] = bench_ffmpeg_floor()
    ff = results["ffmpeg_pipeline_floor"]
    if ff["available"]:
        print(f"ffmpeg_floor: generate={ff['tiny_generate_ms']}ms, "
              f"transcode(1s 854x480)={ff['1s_854x480_transcode_ms']}ms")
    else:
        print("ffmpeg_floor: ffmpeg not found on PATH - skipping")

    destination = args.json
    if not destination:
        data_root = Path(tempfile.gettempdir())
        destination = str(data_root / "ai-clipper-benchmark.json")
    Path(destination).write_text(json.dumps(
        {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
         "results": results}, indent=2), encoding="utf-8")
    print(f"results written to {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
