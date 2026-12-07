"""Real-workspace end-to-end smoke for the one-click pipeline + review hub.

Drives the REAL engine objects (the same handlers the RPC loop calls) against
the real workspace data root and a real, already-imported video. No GUI is
needed; prints stage-by-stage progress so an operator can follow along.

  python smoke_oneclick_real.py <source_mp4> [max_clips]

NOT part of the automated suite never runs it: it writes real projects into
the real workspace, loads real local models and takes minutes by design.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # engine root

import engine as engine_mod  # noqa: E402
from core import paths as core_paths  # noqa: E402

DATA_ROOT = Path(core_paths.default_data_root())


def worker_loop(source_mp4: str, max_clips: int) -> int:
    ctx = engine_mod.EngineContext(str(DATA_ROOT))
    try:
        # The real engine process warms the STT stack on its MAIN thread at
        # startup (engine.py main) — the queue worker never imports lazily.
        engine_mod.warm_up_stt_imports()
        engine_mod.warm_up_vision_imports()
        ctx.queue.start()

        started = engine_mod.h_oneclick_start(
            {
                "name": "Smoke-OneClick",
                "source_path": source_mp4,
                "max_clips": max_clips,
                "scorer": "heuristic",
            },
            ctx,
        )
        job = started["jobs"][0]
        project = started["project"]
        print(f"[smoke] project={project['id']} job={job['id']}", flush=True)

        terminal = {"completed", "failed", "cancelled"}
        final = None
        deadline = time.monotonic() + 60 * 40  # transcription + renders take a while
        while time.monotonic() < deadline:
            payload = engine_mod.h_queue_list({}, ctx)
            row = next(
                (q for q in payload.get("jobs", []) if q.get("id") == job["id"]),
                None,
            )
            if row is None:
                print("[smoke] job row vanished from the queue listing", flush=True)
                return 1
            print(
                f"[smoke] {row.get('status')} "
                f"{float(row.get('progress_pct') or 0):.0f}% "
                f"{row.get('message', '')}",
                flush=True,
            )
            if row.get("status") in terminal:
                final = row
                break
            time.sleep(10)
        if final is None:
            print("[smoke] timed out waiting for the pipeline", flush=True)
            return 1
        if final["status"] != "completed":
            print(f"[smoke] pipeline ended {final['status']}: {final.get('error')}",
                  flush=True)
            return 1

        result = final.get("result") or {}
        print("[smoke] pipeline result:", json.dumps(result, indent=2), flush=True)

        # The review hub must show the freshly rendered clips, and a review
        # decision must persist through the hub store.
        hub = engine_mod.h_review_hub({}, ctx)
        fresh = [i for i in hub["items"] if i.get("project_id") == project["id"]]
        print(f"[smoke] hub rows for the new project: {len(fresh)}", flush=True)
        for item in fresh:
            print(
                f"[smoke] hub {item['id']} status={item['hub_status']} "
                f"score={(item.get('clip_info') or {}).get('score')}",
                flush=True,
            )
        if not fresh:
            print("[smoke] FAIL: no hub rows for the produced project", flush=True)
            return 1

        decision = engine_mod.h_reviewhub_decide(
            {"render_id": fresh[0]["id"], "decision": "approved", "reviewer": "smoke"},
            ctx,
        )
        print(f"[smoke] recorded decision: {decision['decision']['decision']}",
              flush=True)
        hub2 = engine_mod.h_review_hub({}, ctx)
        again = next(
            i for i in hub2["items"] if i["id"] == fresh[0]["id"])
        if again["hub_status"] != "approved":
            print(f"[smoke] FAIL: decision not reflected ({again['hub_status']})",
                  flush=True)
            return 1
        print("[smoke] PASS: pipeline + hub + decisions all behave", flush=True)
        return 0
    finally:
        ctx.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: python smoke_oneclick_real.py <source.mp4> [max_clips]")
        raise SystemExit(2)
    raise SystemExit(worker_loop(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2))
