#!/usr/bin/env python3
"""Phase 3 LLM end-to-end test: REAL local Qwen3 clip scoring.

Uses the official Qwen/Qwen3-0.6B-GGUF Q8_0 model (Apache-2.0, sha256-pinned)
via llama-cpp-python on CPU. Verifies the whole chain: model download +
checksum verification -> manifest -> llama.cpp load -> JSON scores -> unload.

Run:  python engine/tests/llm_e2e_test.py
Exit: 0 on success. Requires: internet for the first model download (~610 MB)
and engine/requirements-llm.txt installed.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import smoke_test  # noqa: E402
from smoke_test import EngineClient, check  # noqa: E402


def transcript_fixture():
    texts = [
        "Why do most people quit? They never start small enough to build a real habit.",
        "Practice works when you measure it; today we start with one honest weekly test.",
        "Nobody talks about the boring part: showing up daily is the real secret sauce.",
        "So start today, measure weekly, and let the numbers change your mind for good.",
        "Here is the part everyone skips: tracking one number changed everything for me.",
        "So pick your metric tonight, write it down, and let tomorrow prove it works.",
    ]
    durations = [12.0, 14.0, 15.0, 13.0, 14.0, 13.0]
    gaps = [0.9, 0.1, 0.9, 0.9, 0.1, 0.0]
    segments = []
    cursor = 0.0
    for index, duration in enumerate(durations):
        segments.append({
            "id": index, "start": round(cursor, 3), "end": round(cursor + duration, 3),
            "text": texts[index], "speaker": None, "words": [],
        })
        cursor += duration + gaps[index]
    return {"schema_version": 1, "status": "ready", "language": "en",
            "duration_s": cursor, "segments": segments}


def main() -> int:
    print("=== AI Clipper Phase 3 LLM scoring E2E (real Qwen3) ===")
    with tempfile.TemporaryDirectory(prefix="ai-clipper-llm-") as bootstrap:
        stderr_path = os.path.join(bootstrap, "engine-stderr.log")
        stderr_file = open(stderr_path, "w", encoding="utf-8")
        client = EngineClient(bootstrap, stderr=stderr_file)
        try:
            print("\n-- llm.info before download")
            info = client.call("llm.info", timeout=15)["result"]
            check("llama_cpp importable", info["import_ok"] is True,
                  f"llama-cpp-python {info.get('llama_cpp_version')}")
            check("model not present yet", info["model_present"] is False)
            check("licence recorded", info["licence"] == "Apache-2.0")

            print("\n-- project + synthetic ready transcript")
            project = client.call("projects.create", {"name": "LLM E2E"}, timeout=15)["result"]["project"]
            project_dir = os.path.join(bootstrap, "projects", project["id"])
            fixture = transcript_fixture()
            with open(os.path.join(project_dir, "transcript.json"), "w", encoding="utf-8") as handle:
                json.dump(fixture, handle)
            project_json_path = os.path.join(project_dir, "project.json")
            with open(project_json_path, "r", encoding="utf-8") as handle:
                project_json = json.load(handle)
            project_json["transcript"] = {"status": "ready", "segment_count": len(fixture["segments"])}
            with open(project_json_path, "w", encoding="utf-8") as handle:
                json.dump(project_json, handle)

            print("\n-- discovery with the real LLM scorer")
            started = client.call("jobs.start", {
                "type": "discover", "project_id": project["id"],
                "options": {"scorer": "llm", "llm_weight": 0.6},
            }, timeout=30)
            check("discovery job started", started.get("ok") is True, str(started.get("error")))
            job = started["result"]["job"]

            download_events = 0
            deadline = time.monotonic() + 1200
            last_status = None
            while time.monotonic() < deadline:
                job = client.call("jobs.get", {"id": job["id"]}, timeout=15)["result"]["job"]
                if job["status"] != last_status:
                    print(f"    [{job['status']:>9}] {job['progress_pct']:5.1f}%  {job['message']}")
                    last_status = job["status"]
                if "Downloading" in (job.get("message") or ""):
                    download_events += 1
                if job["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(1.5)

            check("discovery completed", job["status"] == "completed",
                  f"{job['status']} {job.get('error') or ''}")
            if job["status"] != "completed":
                return 1
            check("download progress was streamed", download_events > 0,
                  f"{download_events} progress updates")
            result = job["result"]
            check("candidates produced", result["candidates"] > 0, str(result))

            print("\n-- verify model integrity + real LLM output")
            info_after = client.call("llm.info", timeout=15)["result"]
            check("model present after run", info_after["model_present"] is True)
            check("sha256 verified", info_after["sha256_verified"] is True,
                  info_after["model_path"])
            check("model size matches publisher", info_after["size_matches"] is True)

            document = client.call("clips.get", {"project_id": project["id"]}, timeout=15)["result"]["clips"]
            check("document says scorer=llm", document["scorer"] == "llm")
            scored = [c for c in document["candidates"] if c.get("llm")]
            check("candidates carry real LLM scores", len(scored) > 0,
                  f"{len(scored)}/{len(document['candidates'])}")
            if scored:
                sample = scored[0]
                check("llm score in range", 0 <= sample["llm"]["score"] <= 100,
                      f"score={sample['llm']['score']}")
                check("llm reason present", bool(sample["llm"]["reason"]),
                      str(sample["llm"]["reason"])[:80])
                check("combined score present", 0 <= sample["score"] <= 100)
                check("llm model metadata recorded", bool((document.get("llm") or {}).get("file")))
            check("disclaimer present", "not a virality guarantee" in document.get("disclaimer", ""))
            print(f"    stats: {document['stats']}")
        finally:
            try:
                if client.proc.poll() is None:
                    client.close()
            except Exception:
                pass
            stderr_file.close()
            try:
                with open(stderr_path, "r", encoding="utf-8") as handle:
                    tail = handle.read()[-2000:]
                if tail.strip():
                    print("\n-- engine stderr tail")
                    print(tail)
            except OSError:
                pass

    print(f"\n=== RESULT: {smoke_test.PASS} passed, {smoke_test.FAIL} failed ===")
    if smoke_test.FAILURES:
        print("Failed checks:", ", ".join(smoke_test.FAILURES))
    return 0 if smoke_test.FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
