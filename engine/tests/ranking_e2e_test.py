#!/usr/bin/env python3
"""RANKING STUDIO end-to-end test (Milestone D).

Real engine subprocess, real imported video, real research records, real SAPI
narration, real FFmpeg renders, real QC and the canonical review store:

    project -> research topic/source/evidence -> ranking -> candidates ->
    scores -> order -> narrative edit -> production plan -> render ->
    independent ffprobe verification -> review -> restart persistence ->
    publish eligibility.

No ranking fact is fabricated: every claim in the script is a saved evidence
record, and the printed labels show which ones are verified.

Run:  python engine/tests/ranking_e2e_test.py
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


def build_source(mp4: str) -> bool:
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i",
             f"testsrc=duration={SOURCE_S}:size=1280x720:rate=15",
             "-f", "lavfi", "-i", f"sine=frequency=330:duration={SOURCE_S}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", "-movflags", "+faststart", "-y", mp4],
            check=True, capture_output=True, timeout=300)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  could not build the source: {exc}")
        return False


def write_transcript(project_dir: str, duration: float) -> None:
    words = []
    start = 0.0
    while start < duration - 0.5:
        words.append({"word": "measured", "start": round(start, 3),
                      "end": round(start + 0.45, 3), "probability": 0.95})
        start += 0.9
    with open(os.path.join(project_dir, "transcript.json"), "w",
              encoding="utf-8") as handle:
        json.dump({"schema_version": 1, "status": "ready", "language": "en",
                   "duration_s": duration,
                   "segments": [{"id": 0, "start": 0.0, "end": duration,
                                 "text": "measured", "speaker": None,
                                 "words": words}]}, handle)
    project_json = os.path.join(project_dir, "project.json")
    with open(project_json, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    data["transcript"] = {"status": "ready", "segment_count": 1}
    with open(project_json, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def probe(path: str) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,width,height", "-show_entries", "format=duration",
         "-of", "json", path], capture_output=True, text=True, timeout=180)
    return json.loads(result.stdout or "{}")


def wait_job(client: EngineClient, job: dict, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    last = job
    while time.monotonic() < deadline:
        last = client.call("jobs.get", {"id": job["id"]},
                           timeout=15)["result"]["job"]
        if last["status"] in ("completed", "failed", "cancelled"):
            return last
        time.sleep(1.0)
    return last


def main() -> int:
    print("=== RANKING STUDIO e2e (real research -> script -> render) ===")
    with tempfile.TemporaryDirectory(prefix="nclip-ranking-e2e-") as bootstrap:
        client = EngineClient(bootstrap)
        try:
            client.call("storage.ensure", timeout=20)

            print("\n-- stage 1: real project media + transcript")
            source = os.path.join(bootstrap, "ranking-src.mp4")
            check("source built", build_source(source))
            project = client.call("projects.create", {"name": "Ranking E2E"},
                                  timeout=20)["result"]["project"]
            pid = project["id"]
            imported = client.call("media.import", {
                "project_id": pid, "source_path": source, "copy": True
            }, timeout=180)["result"]
            check("media imported", imported.get("has_audio") is True,
                  str(imported.get("duration_s")))
            write_transcript(os.path.join(bootstrap, "projects", pid),
                             float(imported.get("duration_s") or SOURCE_S))

            print("\n-- stage 2: real research records")
            topic = client.call("research.add", {
                "project_id": pid, "kind": "topics",
                "title": "Battery recycling",
                "summary": "Which chemistries are recycled, and how well?",
            }, timeout=30)["result"]["item"]
            source_record = client.call("research.source.add", {
                "project_id": pid,
                "url": "https://en.wikipedia.org/wiki/Battery_recycling",
                "title": "Battery recycling", "publisher": "Wikipedia",
                "source_type": "article", "rights_status": "PUBLIC_DOMAIN",
                "rights_basis": "CC BY-SA 4.0", "retrieved_at":
                    "2026-11-07T00:00:00Z", "retrieval_status": "fetched",
                "retrieved_text": ("Lead-acid batteries are the most recycled. "
                                   "Lithium-ion recycling is growing."),
            }, timeout=30)["result"]["item"]
            evidence = []
            for claim, quote, verification in [
                ("Lead-acid batteries are the most recycled.",
                 "Lead-acid batteries are the most recycled.", "SUPPORTED"),
                ("Lithium-ion recycling is growing.",
                 "Lithium-ion recycling is growing.", "SUPPORTED"),
                ("Every battery is recycled today.",
                 "This sentence is not in the retrieved source.", "UNVERIFIED"),
            ]:
                evidence.append(client.call("research.add", {
                    "project_id": pid, "kind": "evidence",
                    "topic_id": topic["id"], "claim": claim, "quote": quote,
                    "source_ids": [source_record["id"]],
                    "verification": verification, "confidence": "medium",
                }, timeout=30)["result"]["item"])
            check("two claims carry verified quotes, one does not",
                  evidence[0]["quote_verified"] is True
                  and evidence[1]["quote_verified"] is True
                  and evidence[2]["quote_verified"] is False)

            print("\n-- stage 3: ranking workspace, candidates and evidence")
            ranking = client.call("rankings.create", {
                "project_id": pid, "title": "Battery recycling ranked",
                "topic_id": topic["id"], "format": "custom",
                "entry_count": 3, "orientation": "vertical",
                "criteria": [
                    {"name": "Evidence", "weight": 2.0},
                    {"name": "Scale", "weight": 1.0},
                ],
            }, timeout=30)["result"]["ranking"]
            rid = ranking["id"]
            criteria = {c["name"]: c["id"] for c in ranking["criteria"]}
            names = ["Lead-acid battery", "Lithium-ion battery",
                     "Nickel-cadmium battery"]
            candidates = []
            for index, name in enumerate(names):
                view = client.call("rankings.candidate.add", {
                    "project_id": pid, "ranking_id": rid, "name": name,
                    "description": f"A saved research candidate: {name}.",
                    "evidence_ids": [evidence[index]["id"]],
                    "source_ids": [source_record["id"]],
                }, timeout=30)["result"]["ranking"]
                candidates.append(view["candidates"][-1]["id"])
            check("three candidates created with evidence",
                  len(candidates) == 3)
            for index, candidate_id in enumerate(candidates):
                client.call("rankings.candidate.update", {
                    "project_id": pid, "ranking_id": rid,
                    "candidate_id": candidate_id,
                    "scores": {criteria["Evidence"]: 9 - index,
                               criteria["Scale"]: 7 - index},
                }, timeout=30)
            ordered = client.call("rankings.order", {
                "project_id": pid, "ranking_id": rid, "order": candidates,
            }, timeout=30)["result"]["ranking"]
            check("order saved with weights",
                  ordered["order"] == candidates
                  and ordered["positions"][0]["rank"] == 1)
            suggestion = client.call("rankings.suggest", {
                "project_id": pid, "ranking_id": rid,
            }, timeout=30)["result"]
            check("suggestion proposes the scored order without applying it",
                  suggestion["proposal"] == candidates
                  and suggestion["applied"] is False)

            print("\n-- stage 4: narrative (with a real edit) and plan")
            scripted = client.call("rankings.script", {
                "project_id": pid, "ranking_id": rid,
            }, timeout=30)["result"]["ranking"]
            sections = scripted["script"]["sections"]
            entry = next(s for s in sections if s["kind"] == "entry")
            check("narrative has a verified evidence label",
                  entry["label"] == "evidence_supported"
                  and entry["facts"][0]["quote_verified"] is True)
            unverified = next(s for s in sections
                             if s.get("rank") == 3)
            check("unverified evidence is never stated as fact",
                  unverified["label"] == "unverified"
                  and "Every battery is recycled today."
                  not in unverified["narration"])
            edited = client.call("rankings.script.update", {
                "project_id": pid, "ranking_id": rid,
                "section_id": entry["id"],
                "narration": "Number 1, and the evidence still points the "
                             "same way after this edit.",
            }, timeout=30)["result"]["ranking"]
            target = next(s for s in edited["script"]["sections"]
                          if s["id"] == entry["id"])
            check("script edit keeps the citations",
                  target["edited"] is True
                  and target["facts"] == entry["facts"])
            planned = client.call("rankings.plan", {
                "project_id": pid, "ranking_id": rid,
            }, timeout=30)["result"]["ranking"]
            plan = planned["plan"]
            check("production plan has a segment per narrative section",
                  len(plan["segments"]) == len(
                      planned["script"]["sections"]))
            check("plan uses the project's real media",
                  all(not s["requires_user_input"]
                      for s in plan["segments"]))
            check("captions are a real sidecar, not a fake burn",
                  plan["captions"]["mode"] == "sidecar_srt"
                  and plan["captions"]["burned"] is False)
            client.call("rankings.plan.update", {
                "project_id": pid, "ranking_id": rid,
                "segment_id": plan["segments"][0]["id"],
                "duration_s": 3.5, "transition": "fade",
            }, timeout=30)

            print("\n-- stage 5: REAL render (FFmpeg + SAPI narration)")
            job = client.call("rankings.render.start", {
                "project_id": pid, "ranking_id": rid,
            }, timeout=30)["result"]["job"]
            check("ranking render job started", bool(job.get("id")))
            done = wait_job(client, job, timeout=900)
            check("ranking render completed", done["status"] == "completed",
                  json.dumps(done.get("error") or done.get("result"))[:300])
            rendered = client.call("rankings.get", {
                "project_id": pid, "ranking_id": rid,
            }, timeout=30)["result"]["ranking"]
            check("ranking records a render id", bool(rendered["render_id"]))
            output = rendered["render"]["path"]
            check("rendered file exists on disk", os.path.isfile(output),
                  output)

            print("\n-- stage 6: independent verification of the file")
            info = probe(output)
            video = next((s for s in info.get("streams", [])
                          if s.get("codec_type") == "video"), {})
            audio = [s for s in info.get("streams", [])
                     if s.get("codec_type") == "audio"]
            duration = float(info.get("format", {}).get("duration") or 0)
            check("output is genuinely 1080x1920",
                  video.get("width") == 1080 and video.get("height") == 1920,
                  f"{video.get('width')}x{video.get('height')}")
            check("output carries narration audio", len(audio) == 1,
                  f"{len(audio)} audio stream(s)")
            check("output duration is real", duration > 20,
                  f"{duration:.2f}s")
            check("narration was synthesized",
                  rendered["render"]["narration_status"] == "synthesized",
                  str(rendered["render"]["narration_status"]))
            srt = os.path.splitext(output)[0] + ".srt"
            check("caption sidecar written", os.path.isfile(srt)
                  and os.path.getsize(srt) > 50, srt)
            assets = client.call("assets.list", {"project_id": pid},
                                 timeout=30)["result"]["assets"]
            types = {a["type"] for a in assets}
            check("render and captions registered in the asset registry",
                  "render_output" in types and "caption" in types,
                  str(sorted(types)))
            renders = client.call("renders.list", {"project_id": pid},
                                  timeout=30)["result"]["renders"]
            ranking_render = [r for r in renders
                              if (r.get("id") or "").startswith("rk-")]
            check("ranking render is in the canonical render list",
                  len(ranking_render) == 1
                  and ranking_render[0]["origin"] == "ranking",
                  str([(r.get("id"), r.get("origin")) for r in renders]))

            print("\n-- stage 7: canonical review + publish eligibility")
            unapproved = client.call("publish.validate", {
                "project_id": pid, "render_id": rendered["render_id"],
                "metadata": {"title": "Battery recycling ranked"},
            }, timeout=30)["result"]
            check("publish validation refuses an unapproved ranking",
                  any("not approved" in b for b in unapproved["blockers"]),
                  str(unapproved["blockers"]))
            reviewed = client.call("rankings.review", {
                "project_id": pid, "ranking_id": rid,
                "decision": "approved", "reviewer": "Ada",
                "note": "Evidence and narration checked.",
            }, timeout=30)["result"]["ranking"]
            check("review stored via the canonical store",
                  reviewed["review"]["status"] == "approved"
                  and reviewed["review"]["reviewer"] == "Ada")
            approved = client.call("publish.validate", {
                "project_id": pid, "render_id": rendered["render_id"],
                "metadata": {"title": "Battery recycling ranked"},
            }, timeout=30)["result"]
            check("approved ranking passes the review gate",
                  approved["approved"] is True, str(approved["blockers"]))
            check("publish still needs YouTube, honestly",
                  any("YouTube" in b for b in approved["blockers"]),
                  str(approved["blockers"]))

            print("\n-- stage 7b: a real 16:9 landscape delivery")
            wide = client.call("rankings.create", {
                "project_id": pid, "title": "Battery recycling wide",
                "topic_id": topic["id"], "format": "custom",
                "entry_count": 1, "orientation": "landscape",
            }, timeout=30)["result"]["ranking"]
            wide_id = wide["id"]
            wide_view = client.call("rankings.candidate.add", {
                "project_id": pid, "ranking_id": wide_id,
                "name": "Lead-acid battery",
                "evidence_ids": [evidence[0]["id"]],
                "source_ids": [source_record["id"]],
            }, timeout=30)["result"]["ranking"]
            wide_candidate = wide_view["candidates"][0]["id"]
            wide_criterion = wide_view["criteria"][0]["id"]
            client.call("rankings.candidate.update", {
                "project_id": pid, "ranking_id": wide_id,
                "candidate_id": wide_candidate,
                "scores": {wide_criterion: 8.0},
            }, timeout=30)
            client.call("rankings.order", {
                "project_id": pid, "ranking_id": wide_id,
                "order": [wide_candidate],
            }, timeout=30)
            client.call("rankings.script", {
                "project_id": pid, "ranking_id": wide_id,
            }, timeout=30)
            client.call("rankings.plan", {
                "project_id": pid, "ranking_id": wide_id,
            }, timeout=30)
            wide_job = client.call("rankings.render.start", {
                "project_id": pid, "ranking_id": wide_id,
            }, timeout=30)["result"]["job"]
            wide_done = wait_job(client, wide_job, timeout=600)
            check("landscape ranking render completed",
                  wide_done["status"] == "completed",
                  json.dumps(wide_done.get("error") or {})[:300])
            wide_rank = client.call("rankings.get", {
                "project_id": pid, "ranking_id": wide_id,
            }, timeout=30)["result"]["ranking"]
            wide_info = probe(wide_rank["render"]["path"])
            wide_video = next((s for s in wide_info.get("streams", [])
                               if s.get("codec_type") == "video"), {})
            check("landscape output is honestly 1920x1080",
                  wide_video.get("width") == 1920
                  and wide_video.get("height") == 1080,
                  f"{wide_video.get('width')}x{wide_video.get('height')}")
            check("landscape QC passed",
                  wide_rank["render"]["qc_passed"] is True)
            check("landscape metadata says it is a derived delivery",
                  "blurred backdrop" in str(
                      wide_rank["render"].get("landscape_delivery")),
                  str(wide_rank["render"].get("landscape_delivery"))[:200])
        finally:
            client.close()

        print("\n-- stage 8: persistence across a brand new engine")
        client2 = EngineClient(bootstrap)
        try:
            stored = client2.call("rankings.get", {
                "project_id": pid, "ranking_id": rid,
            }, timeout=30)["result"]["ranking"]
            check("ranking survives a restart", stored["title"]
                  == "Battery recycling ranked"
                  and stored["review"]["status"] == "approved")
            check("edited narrative survives a restart",
                  any(s["edited"] for s in stored["script"]["sections"]))
            check("render path still exists after restart",
                  os.path.isfile(stored["render"]["path"]))
            check("research evidence and source still present",
                  client2.call("research.get", {"project_id": pid},
                               timeout=30)["result"]["research"]["counts"]
                  ["evidence"] == 3)
        finally:
            client2.close()

    total = smoke_test.PASS + smoke_test.FAIL
    print("\n%d/%d checks passed" % (smoke_test.PASS, total))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())
