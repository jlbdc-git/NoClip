"""Phase 7 — the compliance engine.

Evaluates a project's rendered output against its campaign profile and
returns one of four verdicts:

  PASSED                 - every hard rule holds, nothing to fix
  WARNING                - publishable, but the profile has soft conflicts
  FAILED                 - a hard rule is broken (no render, dead file,
                           wrong resolution, captions required but absent)
  HUMAN_REVIEW_REQUIRED  - the machine refuses to decide: the Phase 5 review
                           has not approved the cut, or the footage rights
                           are UNKNOWN

Every check is a real measurement or a fact read from disk (ffprobe of the
rendered file, the render's own QC verdict, the stored review decision, the
campaign's authorization field). Nothing is inferred from a progress bar or
a wish.

Severity order when several apply: FAILED > HUMAN_REVIEW_REQUIRED >
WARNING > PASSED. A machine-verifiable failure outranks a pending review,
because fixing the render comes first either way.

Results live in `projects/<id>/compliance.json` (schema v1). A **manual
override** lets a human allow or block publishing despite the machine
verdict; it is recorded with author, timestamp and reason and never changes
what the checks measured — the stored verdict stays, the override sits
beside it.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError

LOGGER = logging.getLogger("engine.compliance")

COMPLIANCE_SCHEMA_VERSION = 1

#: Ordered by severity: VERDICTS[i] is the verdict whose severity is i
#: (failed > human_review_required > warning > passed). The verdict equals
#: VERDICTS[max(check severities)] - keep this tuple and _SEVERITY aligned.
VERDICTS = ("passed", "warning", "human_review_required", "failed")

#: Per-check status vocabulary (the values `checks[].status` may carry).
CHECK_STATUSES = ("pass", "warning", "fail", "human_review")

#: Verdict severity: higher wins when checks disagree.
_SEVERITY = {"pass": 0, "passed": 0,
             "warning": 1,
             "human_review": 2, "human_review_required": 2,
             "fail": 3, "failed": 3}

OVERRIDE_DECISIONS = ("allow_publish", "block_publish")

#: Conservative per-platform length ceilings in seconds. Platforms move
#: these limits; exceeding ours is a WARNING with the number, not a failure.
PLATFORM_DURATION_LIMITS = {
    "tiktok": 600,
    "youtube_shorts": 180,
    "instagram_reels": 90,
    "facebook_reels": 90,
    "x": 140,
    "linkedin": 600,
    "generic": 600,
}

#: Vertical output every render pipeline here produces.
EXPECTED_WIDTH, EXPECTED_HEIGHT = 1080, 1920

_DURATION_TOLERANCE_S = 2.0


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class ComplianceService:
    """Runs the checks and owns `projects/<id>/compliance.json`."""

    def __init__(self, settings_service, projects_service, campaign_service,
                 render_service, ffmpeg_service, editor_service):
        self._settings = settings_service
        self._projects = projects_service
        self._campaigns = campaign_service
        self._render = render_service
        self._ffmpeg = ffmpeg_service
        self._editor = editor_service

    # ------------------------------------------------------------------ paths
    def _doc_path(self, project_id: str) -> str:
        directory = paths.safe_join(self._projects.projects_dir, project_id)
        return os.path.join(directory, "compliance.json")

    # ------------------------------------------------------------- read/write
    def _load(self, project_id: str) -> Optional[Dict[str, Any]]:
        path = self._doc_path(project_id)
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                doc = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise EngineError(f"compliance.json is unreadable: {exc}",
                              code="COMPLIANCE_CORRUPT") from exc
        if not isinstance(doc, dict) or "verdict" not in doc:
            raise EngineError("compliance.json has no verdict",
                              code="COMPLIANCE_CORRUPT")
        return doc

    def _save(self, project_id: str, doc: Dict[str, Any]) -> None:
        path = self._doc_path(project_id)
        paths.ensure_dir(os.path.dirname(path))
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, path)

    # ------------------------------------------------------------------ read
    def get(self, project_id: str) -> Dict[str, Any]:
        """Stored verdict, or the honest not_evaluated state."""
        self._projects.get(project_id)
        doc = self._load(project_id)
        if doc is None:
            return self._not_evaluated()
        return self._public(copy.deepcopy(doc))

    @staticmethod
    def _not_evaluated() -> Dict[str, Any]:
        return {
            "verdict": "not_evaluated",
            "evaluated_at": None,
            "campaign_id": None,
            "render_id": None,
            "checks": [],
            "override": None,
            "publish_ready": False,
            "detail": "No compliance evaluation has been recorded. Run a "
                      "compliance check before treating this as publishable.",
        }

    # -------------------------------------------------------------- evaluate
    def evaluate(self, project_id: str) -> Dict[str, Any]:
        """Run every check against the project's latest completed render."""
        project = self._projects.get(project_id)
        campaign_id = project.get("campaign_id")
        campaign: Optional[Dict[str, Any]] = None
        if campaign_id:
            try:
                campaign = self._campaigns.get(campaign_id)
            except EngineError:
                # The campaign vanished; evaluate with the honest defaults.
                LOGGER.warning("Project %s references missing campaign %s",
                               project_id, campaign_id)
                campaign = None
                campaign_id = None

        checks: List[Dict[str, str]] = []
        render_meta, probe = self._check_render_ready(project_id, checks)
        self._check_resolution(checks, probe)
        self._check_duration(checks, probe, campaign)
        self._check_captions(checks, render_meta, campaign)
        self._check_branding(checks, render_meta, campaign)
        self._check_disclosure(checks, campaign)
        self._check_authorization(checks, campaign)
        self._check_review(checks, project_id)

        # A check status IS its severity (the two scales are aligned on
        # purpose); an unknown status would mean a code bug, not a soft skip.
        verdict = VERDICTS[max(
            _SEVERITY.get(check.get("status", "pass"), 3)
            for check in checks
        )] if checks else "passed"

        doc = {
            "schema_version": COMPLIANCE_SCHEMA_VERSION,
            "project_id": project_id,
            "campaign_id": campaign_id,
            "campaign_name": (campaign or {}).get("name"),
            "render_id": render_meta.get("id") if render_meta else None,
            "verdict": verdict,
            "evaluated_at": _now_iso(),
            "checks": checks,
            "override": None,
        }
        # A previous override stays active across re-evaluations while its
        # conditions hold; the human explicitly lifted the verdict, so a
        # re-run must not silently resurrect it (they can revoke it).
        previous = self._load(project_id)
        if previous and previous.get("override"):
            doc["override"] = previous["override"]

        doc["publish_ready"] = self._publish_ready(doc, checks)
        self._save(project_id, doc)
        LOGGER.info("Compliance %s: %s (%d checks)",
                    project_id, verdict, len(checks))
        return self._public(doc)

    # ---------------------------------------------------------------- checks
    def _latest_completed_render(self, project_id: str) -> Optional[Dict[str, Any]]:
        for record in self._render.list_renders(project_id):
            if record.get("status") == "completed":
                output = record.get("output") or {}
                path = output.get("path")
                if path and os.path.isfile(str(path)):
                    # list_renders() returns summaries that strip the plan's
                    # overlays; compliance needs the FULL metadata, so reload
                    # the complete record through the render service.
                    try:
                        return self._render.get_render(project_id, record["id"])
                    except EngineError:
                        return record
        return None

    def _check_render_ready(self, project_id: str, checks: List[Dict[str, str]]
                            ) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        record = self._latest_completed_render(project_id)
        if record is None:
            checks.append({
                "name": "render_present", "status": "fail",
                "detail": "No completed render with a file on disk. Render the "
                          "clip or edit before evaluating compliance."})
            return None, None
        checks.append({
            "name": "render_present", "status": "pass",
            "detail": f"Render {record.get('id')} exists on disk."})
        qc = record.get("qc") or {}
        if qc.get("passed"):
            checks.append({
                "name": "render_qc", "status": "pass",
                "detail": str(qc.get("summary") or "Render QC passed.")})
        else:
            checks.append({
                "name": "render_qc", "status": "fail",
                "detail": f"Render QC did not pass: "
                          f"{qc.get('summary') or 'no QC summary'}."})
        try:
            probe = self._ffmpeg.probe(record["output"]["path"])
        except EngineError as exc:
            checks.append({
                "name": "probe", "status": "fail",
                "detail": f"ffprobe could not read the render: {exc}"})
            return record, None
        return record, probe

    def _check_resolution(self, checks: List[Dict[str, str]],
                          probe: Optional[Dict[str, Any]]) -> None:
        if not probe:
            return
        video = probe.get("video") or {}
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        if (width, height) == (EXPECTED_WIDTH, EXPECTED_HEIGHT):
            checks.append({
                "name": "resolution", "status": "pass",
                "detail": f"{width}x{height} vertical output."})
        else:
            checks.append({
                "name": "resolution", "status": "fail",
                "detail": f"{width}x{height} is not the required "
                          f"{EXPECTED_WIDTH}x{EXPECTED_HEIGHT} vertical format."})

    def _check_duration(self, checks: List[Dict[str, str]],
                        probe: Optional[Dict[str, Any]],
                        campaign: Optional[Dict[str, Any]]) -> None:
        if not probe:
            return
        duration = float(probe.get("duration_s") or 0.0)
        if duration <= 0:
            checks.append({
                "name": "duration", "status": "fail",
                "detail": "ffprobe reports no usable duration."})
            return
        platform = (campaign or {}).get("platform") or "generic"
        targets = (campaign or {}).get("durations") or []
        limit = PLATFORM_DURATION_LIMITS.get(platform, 600)
        if targets:
            nearest = min(targets, key=lambda t: abs(duration - float(t)))
            if abs(duration - float(nearest)) <= _DURATION_TOLERANCE_S:
                checks.append({
                    "name": "duration", "status": "pass",
                    "detail": f"{duration:.1f}s matches campaign target "
                              f"{float(nearest):.0f}s."})
            elif duration < min(float(t) for t in targets) * 0.5:
                checks.append({
                    "name": "duration", "status": "fail",
                    "detail": f"{duration:.1f}s is far below the campaign "
                              f"targets {[float(t) for t in targets]}: this is "
                              "not the cut the campaign asked for."})
            elif duration <= max(float(t) for t in targets) * 1.15:
                checks.append({
                    "name": "duration", "status": "warning",
                    "detail": f"{duration:.1f}s is outside the campaign targets "
                              f"{[float(t) for t in targets]} but close enough "
                              "to stay publishable."})
            else:
                checks.append({
                    "name": "duration", "status": "fail",
                    "detail": f"{duration:.1f}s is far outside the campaign "
                              f"targets {[float(t) for t in targets]}."})
            return
        if duration <= limit:
            checks.append({
                "name": "duration", "status": "pass",
                "detail": f"{duration:.1f}s within the {platform} limit "
                          f"({limit}s)."})
        else:
            checks.append({
                "name": "duration", "status": "warning",
                "detail": f"{duration:.1f}s exceeds the conservative {platform} "
                          f"limit ({limit}s); trim or verify the platform "
                          "still accepts it."})

    def _check_captions(self, checks: List[Dict[str, str]],
                        render_meta: Optional[Dict[str, Any]],
                        campaign: Optional[Dict[str, Any]]) -> None:
        if not render_meta:
            return
        plan = render_meta.get("plan") or {}
        captions = plan.get("captions") or {}
        enabled = bool(captions.get("enabled"))
        required = bool((campaign or {}).get("captions_required"))
        if enabled:
            detail = f"Captions burned in (preset '{captions.get('preset') or 'clean'}')."
            checks.append({"name": "captions", "status": "pass", "detail": detail})
        elif required:
            checks.append({
                "name": "captions", "status": "fail",
                "detail": "The campaign requires captions but the render has "
                          "none. Re-render with captions enabled."})
        else:
            checks.append({
                "name": "captions", "status": "warning",
                "detail": "No captions. Most platforms favour captioned "
                          "clips; re-render with captions if wanted."})

    def _check_branding(self, checks: List[Dict[str, str]],
                        render_meta: Optional[Dict[str, Any]],
                        campaign: Optional[Dict[str, Any]]) -> None:
        if not render_meta:
            return
        handle = str(((campaign or {}).get("branding") or {}).get("handle") or "")
        if not handle:
            checks.append({
                "name": "branding", "status": "pass",
                "detail": "No branding handle configured in the campaign."})
            return
        overlays = (render_meta.get("plan") or {}).get("overlays") or []
        texts = [str(o.get("text") or "") for o in overlays if isinstance(o, dict)]
        if any(handle.lower() in text.lower() for text in texts):
            checks.append({
                "name": "branding", "status": "pass",
                "detail": f"Handle '{handle}' found in the render overlays."})
        else:
            checks.append({
                "name": "branding", "status": "warning",
                "detail": f"Handle '{handle}' is not in any text overlay; add "
                          "it in the editor if the campaign needs it."})

    def _check_disclosure(self, checks: List[Dict[str, str]],
                          campaign: Optional[Dict[str, Any]]) -> None:
        disclosure = str((campaign or {}).get("disclosure") or "").strip()
        if not disclosure:
            checks.append({
                "name": "disclosure", "status": "pass",
                "detail": "No disclosure declared in the campaign."})
            return
        # A declared disclosure is post metadata; the machine cannot see the
        # future post, so this stays a standing reminder, not a pass/fail.
        checks.append({
            "name": "disclosure", "status": "warning",
            "detail": f"Disclosure declared: \"{disclosure}\". It must be "
                      "included in the post metadata when publishing."})

    def _check_authorization(self, checks: List[Dict[str, str]],
                             campaign: Optional[Dict[str, Any]]) -> None:
        authorization = (campaign or {}).get("authorization") or "unknown"
        if authorization == "own":
            checks.append({
                "name": "authorization", "status": "pass",
                "detail": "Footage recorded by the user (own content)."})
        elif authorization == "licensed":
            checks.append({
                "name": "authorization", "status": "pass",
                "detail": "Footage used under a recorded licence."})
        elif authorization == "authorized":
            checks.append({
                "name": "authorization", "status": "pass",
                "detail": "Footage use authorized by its owner."})
        else:
            checks.append({
                "name": "authorization", "status": "human_review",
                "detail": "Authorization is UNKNOWN: nobody has recorded "
                          "rights for this footage. A human must confirm it "
                          "may be published (set the campaign authorization "
                          "or override here with a reason)."})

    def _check_review(self, checks: List[Dict[str, str]], project_id: str) -> None:
        # get_review() reads the canonical decision store when one is wired in
        # (Milestone A2), so compliance can never see a stale EDL projection.
        review = self._editor.get_review(project_id)
        status = review.get("status")
        if status == "approved":
            who = review.get("decided_by") or "unknown reviewer"
            checks.append({
                "name": "human_review", "status": "pass",
                "detail": f"Cut approved by {who} in the Phase 5 review."})
        else:
            checks.append({
                "name": "human_review", "status": "human_review",
                "detail": f"Review status is '{status or 'not_reviewed'}': a "
                          "human has not approved this cut yet."})

    # -------------------------------------------------------------- override
    def override(self, project_id: str, decision: str, author: str,
                 reason: str) -> Dict[str, Any]:
        """Record a human decision that allows or blocks publishing.

        The measured verdict is kept untouched; the override is stored next
        to it with author + timestamp. Overrides require a reason: a silent
        bypass is how compliance theatre starts.
        """
        if decision not in OVERRIDE_DECISIONS:
            raise InvalidParamsError(
                f"decision must be one of {sorted(OVERRIDE_DECISIONS)}")
        author = str(author or "").strip()
        if not author:
            raise InvalidParamsError("author is required for an override")
        reason = str(reason or "").strip()
        if not reason:
            raise InvalidParamsError("a reason is required for an override")

        self._projects.get(project_id)
        doc = self._load(project_id)
        if doc is None:
            raise EngineError(
                "Run a compliance check before overriding it",
                code="NOT_EVALUATED")
        entry = {
            "decision": decision,
            "author": author[:80],
            "reason": reason[:1000],
            "at": _now_iso(),
            "machine_verdict": doc.get("verdict"),
        }
        doc["override"] = entry
        doc.setdefault("override_history", []).append(entry)
        doc["publish_ready"] = self._publish_ready(doc, doc.get("checks") or [])
        self._save(project_id, doc)
        LOGGER.info("Compliance override %s on %s by %s",
                    decision, project_id, author)
        return self._public(doc)

    # ----------------------------------------------------------------- shape
    @staticmethod
    def _publish_ready(doc: Dict[str, Any], checks: List[Dict[str, Any]]) -> bool:
        """Publishing gate: measured pass/warning, or a human override."""
        override = doc.get("override") or {}
        if override.get("decision") == "allow_publish":
            return True
        if override.get("decision") == "block_publish":
            return False
        if doc.get("verdict") in ("passed", "warning"):
            # passed/warning already imply the human review check held.
            failed = [c for c in checks if c.get("status") == "fail"]
            review_ok = any(
                c.get("name") == "human_review" and c.get("status") == "pass"
                for c in checks)
            return not failed and review_ok
        return False

    def _public(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        public = {
            "project_id": doc.get("project_id"),
            "campaign_id": doc.get("campaign_id"),
            "campaign_name": doc.get("campaign_name"),
            "render_id": doc.get("render_id"),
            "verdict": doc.get("verdict"),
            "evaluated_at": doc.get("evaluated_at"),
            "checks": list(doc.get("checks") or []),
            "override": doc.get("override"),
            "override_history": list(doc.get("override_history") or []),
            "publish_ready": bool(doc.get("publish_ready")),
        }
        if public["verdict"] == "not_evaluated":
            return {**public, "detail": self._not_evaluated()["detail"]}
        return public
