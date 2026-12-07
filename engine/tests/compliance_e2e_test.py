"""Phase 7 E2E - campaigns + compliance over a REAL engine subprocess.

Drives the actual engine the Flutter app spawns: every check here talks RPC
over stdio to a child process whose ffprobe does real work. The verdicts are
earned against facts on disk, and the pass/warning paths against real encoded
files are covered by test_compliance_service (real libx264 encodes there).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time

ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE_ENTRY = os.path.join(ENGINE_DIR, "engine.py")

PASSED = []
FAILED = []


def check(name: str, condition, detail: str = "") -> bool:
    if condition:
        PASSED.append(name)
        print(f"  [PASS] {name}" + (f" - {detail}" if detail else ""))
        return True
    FAILED.append(name)
    print(f"  [FAIL] {name}" + (f" - {detail}" if detail else ""))
    return False


class EngineClient:
    """Same shape as the smoke test's client: one reader thread owns stdout."""

    def __init__(self, bootstrap_root: str):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        self.proc = subprocess.Popen(
            [sys.executable, "-u", ENGINE_ENTRY, "--data-root", bootstrap_root],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=env,
        )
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
            if isinstance(message, dict) and "event" not in message:
                with self._cv:
                    self._responses[str(message.get("id"))] = message
                    self._cv.notify_all()

    def call(self, method: str, params: dict | None = None,
             timeout: float = 60) -> dict:
        request_id = f"p7-{method}-{time.monotonic_ns()}"
        request = {"v": 1, "id": request_id, "method": method,
                   "params": params or {}}
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        with self._cv:
            while request_id not in self._responses:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"timed out waiting for {method}")
                self._cv.wait(remaining)
            return self._responses.pop(request_id)

    def close(self) -> int:
        try:
            self.call("shutdown", timeout=5)
        except Exception:
            self.proc.kill()
        return self.proc.wait(timeout=10)


def main() -> int:
    print("=== AI Clipper Phase 7 E2E (campaigns + compliance, real engine) ===\n")
    tmp = tempfile.TemporaryDirectory(prefix="ai-clipper-p7-")
    workspace = os.path.join(tmp.name, "workspace")
    client = None
    try:
        client = EngineClient(tmp.name)
        pong = client.call("ping")
        check("engine spawned and answered ping",
              pong["result"]["pong"] is True)

        # ------------------------------------------------ campaigns over RPC
        print("\n-- campaign CRUD over RPC")
        created = client.call("campaign.create", {
            "name": "Launch Push", "platform": "tiktok",
            "durations": [21.0, 34.0],
            "hashtags": ["#launch", "#devtools"],
            "disclosure": "Paid partnership with ACME",
            "branding": {"handle": "@acme", "color": "#FF5500"},
            "authorization": "own", "notes": "Q4",
            "captions_required": False,
        })
        campaign = created["result"]["campaign"]
        check("campaign.create returns a full profile",
              campaign["platform"] == "tiktok"
              and campaign["hashtags"] == ["#launch", "#devtools"]
              and campaign["authorization"] == "own",
              campaign["id"])
        bad = client.call("campaign.create", {"name": "X", "platform": "myspace"})
        check("campaign.create rejects an unknown platform",
              bad.get("ok") is False
              and bad.get("error", {}).get("code") == "INVALID_PARAMS",
              str(bad.get("error", {}).get("code")))
        listing = client.call("campaign.list")
        check("campaign.list sees the campaign",
              any(c["id"] == campaign["id"]
                  for c in listing["result"]["campaigns"]))
        updated = client.call("campaign.update", {
            "id": campaign["id"],
            "updates": {"durations": [30.0], "hashtags": ["#fresh"]}})
        check("campaign.update applies changes",
              updated["result"]["campaign"]["durations"] == [30.0]
              and updated["result"]["campaign"]["hashtags"] == ["#fresh"])

        # ------------------------------------------------- project + attach
        print("\n-- project attachment semantics")
        project = client.call("projects.create", {"name": "Compliance E2E"})[
            "result"]["project"]
        attached = client.call("campaign.attach", {
            "id": campaign["id"], "project_id": project["id"]})
        check("campaign.attach links both sides",
              project["id"] in attached["result"]["campaign"]["project_ids"])
        second = client.call("campaign.create", {"name": "Second",
                                                 "authorization": "own"})[
            "result"]["campaign"]
        moved = client.call("campaign.attach", {
            "id": second["id"], "project_id": project["id"]})
        check("re-attach moves the project to the new campaign",
              project["id"] in moved["result"]["campaign"]["project_ids"]
              and project["id"] not in client.call(
                  "campaign.get",
                  {"id": campaign["id"]})["result"]["campaign"]["project_ids"])
        back = client.call("campaign.attach", {
            "id": campaign["id"], "project_id": project["id"]})
        check("re-attach back to the first campaign",
              project["id"] in back["result"]["campaign"]["project_ids"])

        # -------------------------------------------- compliance before render
        print("\n-- compliance before any render: honest failure")
        early = client.call("compliance.run", {"project_id": project["id"]})
        early_doc = early["result"]["compliance"]
        check("compliance.run without a render reports failed",
              early_doc["verdict"] == "failed", early_doc["verdict"])
        names = [c["name"] for c in early_doc["checks"]]
        check("checks include render_present and human_review",
              "render_present" in names and "human_review" in names,
              str(names))
        check("publish_ready is false", early_doc["publish_ready"] is False)
        review = client.call("review.get", {"project_id": project["id"]})
        check("review.get carries the real verdict",
              review["result"]["review"]["compliance"]["status"] == "failed",
              review["result"]["review"]["compliance"]["status"])

        print("\n-- overrides need author + reason")
        no_reason = client.call("compliance.override", {
            "project_id": project["id"], "decision": "allow_publish",
            "author": "e2e", "reason": ""})
        check("override without a reason is rejected",
              no_reason.get("ok") is False,
              str(no_reason.get("error", {}).get("code")))
        allowed = client.call("compliance.override", {
            "project_id": project["id"], "decision": "allow_publish",
            "author": "e2e", "reason": "own footage, will re-render later"})
        check("allow override records author + machine verdict",
              allowed["result"]["compliance"]["publish_ready"] is True
              and allowed["result"]["compliance"]["override"]["machine_verdict"]
              == "failed")
        blocked = client.call("compliance.override", {
            "project_id": project["id"], "decision": "block_publish",
            "author": "dana", "reason": "second thoughts"})
        check("block override flips publish_ready back",
              blocked["result"]["compliance"]["publish_ready"] is False)
        history = blocked["result"]["compliance"]["override_history"]
        check("override history accumulates", len(history) == 2,
              str(len(history)))

        # -------------------------------------------- persistence + validation
        print("\n-- stored verdict survives a fresh read")
        fresh = client.call("compliance.get", {"project_id": project["id"]})
        check("compliance.get returns the stored verdict + override",
              fresh["result"]["compliance"]["verdict"] == "failed"
              and fresh["result"]["compliance"]["override"]["decision"]
              == "block_publish")

        print("\n-- detach + delete keep both sides honest")
        client.call("campaign.detach", {"id": campaign["id"],
                                        "project_id": project["id"]})
        after_detach = client.call("projects.get", {"id": project["id"]})
        check("detach cleared the project link",
              not after_detach["result"]["project"].get("campaign_id"))
        gone = client.call("campaign.delete", {"id": second["id"]})
        check("campaign.delete reports the removal",
              gone["result"]["removed"] == 1)

        print("\n-- validation over the wire")
        no_project = client.call("compliance.run", {})
        check("compliance.run requires project_id",
              no_project.get("ok") is False
              and no_project.get("error", {}).get("code") == "INVALID_PARAMS")
        unknown = client.call("compliance.run", {"project_id": "p-nope"})
        check("unknown project is NOT_FOUND",
              unknown.get("ok") is False
              and unknown.get("error", {}).get("code") == "NOT_FOUND")
        unknown_campaign = client.call("campaign.get", {"id": "c-nope"})
        check("unknown campaign is NOT_FOUND",
              unknown_campaign.get("ok") is False
              and unknown_campaign.get("error", {}).get("code") == "NOT_FOUND")

    finally:
        if client is not None:
            client.close()
        tmp.cleanup()

    print(f"\n=== RESULT: {len(PASSED)} passed, {len(FAILED)} failed ===")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
