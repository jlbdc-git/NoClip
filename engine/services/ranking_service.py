"""Ranking Studio: evidence-backed ranking videos (Milestone D).

The store is per project: `projects/<id>/rankings.json`. It is deliberately
*not* another project database and *not* another renderer:

- candidates and their evidence reference the existing research records
  (`research.json`) by id; nothing is copied and no claim is invented;
- the order is the user's, with a suggested order derived only from the scores
  they entered;
- the script is a deterministic projection of the approved order and the saved
  evidence, labelled so a subjective judgment can never look like a fact;
- the production plan maps each segment onto the project's real media, and
  rendering replays it through the existing editor/render pipeline;
- review and publication use the existing canonical review store and publish
  ledger.

Honesty rules that are enforced here rather than merely documented:

- a candidate discovered from research is marked `research` and stores the
  provider result it came from; it is never given a description the provider
  did not supply;
- evidence links are validated against the project's research store;
- a narration sentence only states a claim as fact when the linked evidence
  carries a verified quote (`quote_verified`); otherwise the section is
  labelled unverified and the sentence says so;
- a missing visual asset is `requires_user_input`, never a stock image the
  engine pretends to have.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import secrets
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core import paths
from core.fs import atomic_replace
from core.errors import EngineError, InvalidParamsError, NotFoundError

LOGGER = logging.getLogger("engine.rankings")

RANKING_SCHEMA_VERSION = 1
RANKING_FORMATS = ("top5", "top10", "top20", "custom", "tier")
FORMAT_ENTRIES = {"top5": 5, "top10": 10, "top20": 20}
ORIENTATIONS = ("vertical", "landscape")
CRITERION_MAX = 8
CANDIDATE_MAX = 50
SECTION_KINDS = ("hook", "intro", "entry", "transition", "comparison",
                 "conclusion", "cta")
TRANSITIONS = ("cut", "fade", "slide")
MAX_ORDER = 25

#: Deterministic narration speed used only to *estimate* a duration before a
#: real voice-over exists. The UI says "estimated"; measured durations replace
#: it as soon as SAPI has really spoken the line.
WORDS_PER_SECOND = 2.55

_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_id(prefix: str) -> str:
    return f"{prefix}-{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"


def _collapse(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _as_text(value: Any, limit: int = 2000) -> str:
    return _collapse(value)[:limit]


def _estimate_duration(text: str) -> float:
    words = len([w for w in str(text or "").split() if w.strip()])
    return round(max(2.0, min(45.0, words / WORDS_PER_SECOND)), 2)


class RankingService:
    def __init__(self, storage_service, projects_service, research_service,
                 assets_service=None, reviews_service=None, editor_service=None,
                 render_service=None, ffmpeg_service=None):
        self._storage = storage_service
        self._projects = projects_service
        self._research = research_service
        self._assets = assets_service
        self._reviews = reviews_service
        self._editor = editor_service
        self._render = render_service
        self._ffmpeg = ffmpeg_service

    # ------------------------------------------------------------------ store
    @property
    def projects_dir(self) -> str:
        return os.path.join(self._storage.data_root, "projects")

    def _path(self, project_id: str) -> str:
        return paths.safe_join(self._project_dir(project_id), "rankings.json")

    def _project_dir(self, project_id: str) -> str:
        return paths.safe_join(self.projects_dir, project_id)

    def _load(self, project_id: str) -> Dict[str, Any]:
        self._projects.get(project_id)
        path = self._path(project_id)
        if not os.path.isfile(path):
            return {"schema_version": RANKING_SCHEMA_VERSION,
                    "project_id": project_id, "rankings": []}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                document = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise EngineError(
                f"rankings.json is unreadable: {exc}",
                code="STORAGE") from exc
        if not isinstance(document, dict):
            raise EngineError("rankings.json is corrupt", code="STORAGE")
        document.setdefault("schema_version", RANKING_SCHEMA_VERSION)
        document.setdefault("project_id", project_id)
        document.setdefault("rankings", [])
        return document

    def _save(self, project_id: str, document: Dict[str, Any]) -> None:
        path = self._path(project_id)
        paths.ensure_dir(os.path.dirname(path))
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".json.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(document, handle, indent=2, ensure_ascii=False)
            # Readers on Windows can hold the destination open; use the shared
            # bounded retry rather than failing a render on a transient lock.
            atomic_replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _find(self, document: Dict[str, Any], ranking_id: str) -> Dict[str, Any]:
        for ranking in document.get("rankings") or []:
            if ranking.get("id") == ranking_id:
                return ranking
        raise NotFoundError(f"Unknown ranking: {ranking_id}")

    def _store(self, project_id: str, ranking: Dict[str, Any]) -> Dict[str, Any]:
        """Replace one ranking in the store and return its public view."""
        ranking["updated_at"] = _now_iso()
        document = self._load(project_id)
        for index, item in enumerate(document["rankings"]):
            if item.get("id") == ranking["id"]:
                document["rankings"][index] = ranking
                break
        else:
            raise NotFoundError(f"Unknown ranking: {ranking['id']}")
        self._save(project_id, document)
        return self.public(project_id, ranking)

    # ---------------------------------------------------------------- helpers
    def _research_doc(self, project_id: str) -> Dict[str, Any]:
        return self._research.get(project_id)

    @staticmethod
    def _criterion_id(name: str, used: set) -> str:
        base = "cr-" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
                        or secrets.token_hex(2))
        candidate = base[:40]
        index = 2
        while candidate in used:
            candidate = f"{base[:36]}-{index}"
            index += 1
        used.add(candidate)
        return candidate

    def _clean_criteria(self, raw: Any, *, existing: Optional[List[Dict[str, Any]]] = None
                        ) -> List[Dict[str, Any]]:
        if raw is None:
            return copy.deepcopy(existing or [])
        if not isinstance(raw, list):
            raise InvalidParamsError("criteria must be a list")
        if len(raw) > CRITERION_MAX:
            raise InvalidParamsError(f"At most {CRITERION_MAX} criteria")
        known = {str(c.get("id")) for c in (existing or []) if isinstance(c, dict)}
        used: set = set()
        out: List[Dict[str, Any]] = []
        names: set = set()
        for item in raw:
            if not isinstance(item, dict):
                raise InvalidParamsError("each criterion must be an object")
            name = _as_text(item.get("name"), 80)
            if not name:
                raise InvalidParamsError("a criterion needs a name")
            if name.lower() in names:
                raise InvalidParamsError(f"duplicate criterion: {name}")
            names.add(name.lower())
            try:
                weight = float(item.get("weight", 1.0))
            except (TypeError, ValueError):
                raise InvalidParamsError("criterion weight must be a number") from None
            if not 0.0 <= weight <= 100.0:
                raise InvalidParamsError("criterion weight must be between 0 and 100")
            criterion_id = str(item.get("id") or "").strip()
            if not criterion_id or criterion_id not in known:
                criterion_id = self._criterion_id(name, used)
            else:
                used.add(criterion_id)
            out.append({
                "id": criterion_id,
                "name": name,
                "weight": round(weight, 2),
                "description": _as_text(item.get("description"), 400),
            })
        if not out:
            raise InvalidParamsError("A ranking needs at least one criterion")
        if sum(c["weight"] for c in out) <= 0:
            raise InvalidParamsError("At least one criterion must have a weight above 0")
        return out

    @staticmethod
    def _clean_evidence_ids(research: Dict[str, Any], raw: Any) -> List[str]:
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise InvalidParamsError("evidence_ids must be a list")
        known = {str(e.get("id")) for e in research.get("evidence") or []}
        ids = [str(v) for v in raw]
        missing = [v for v in ids if v not in known]
        if missing:
            raise InvalidParamsError(
                f"Unknown evidence for this project: {', '.join(missing)}")
        return list(dict.fromkeys(ids))

    @staticmethod
    def _clean_source_ids(research: Dict[str, Any], raw: Any) -> List[str]:
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise InvalidParamsError("source_ids must be a list")
        known = {str(s.get("id")) for s in research.get("sources") or []}
        ids = [str(v) for v in raw]
        missing = [v for v in ids if v not in known]
        if missing:
            raise InvalidParamsError(
                f"Unknown source for this project: {', '.join(missing)}")
        return list(dict.fromkeys(ids))

    def _candidate_verification(self, ranking: Dict[str, Any],
                                research: Dict[str, Any]) -> None:
        evidence_by_id = {str(e.get("id")): e
                          for e in research.get("evidence") or []}
        for candidate in ranking.get("candidates") or []:
            records = [evidence_by_id[i] for i in candidate.get("evidence_ids") or []
                       if i in evidence_by_id]
            conflicts: List[str] = []
            for record in records:
                for conflict in record.get("conflicts") or []:
                    text = str(conflict).strip()
                    if text and text not in conflicts:
                        conflicts.append(text)
            states = {str(r.get("verification") or "UNVERIFIED").upper()
                      for r in records}
            if "REJECTED" in states:
                state = "REJECTED"
            elif "CONFLICTED" in states or conflicts:
                state = "CONFLICTED"
            elif states and states <= {"SUPPORTED", "CORROBORATED"}:
                state = "SUPPORTED"
            elif states:
                state = "UNVERIFIED"
            else:
                state = "UNVERIFIED"
            candidate["verification"] = state
            candidate["conflicts"] = conflicts
            missing: List[str] = []
            if not candidate.get("description"):
                missing.append("No description")
            if not records:
                missing.append("No evidence attached")
            if not candidate.get("source_ids"):
                missing.append("No saved source attached")
            for record in records:
                if not record.get("quote_verified"):
                    missing.append("A claim has no verified quote")
                    break
            candidate["missing_info"] = list(dict.fromkeys(missing))

    def _weighted(self, ranking: Dict[str, Any],
                  candidate: Dict[str, Any]) -> Optional[float]:
        criteria = ranking.get("criteria") or []
        scores = candidate.get("scores") or {}
        if not criteria:
            return None
        total = 0.0
        weight_sum = 0.0
        for criterion in criteria:
            value = scores.get(str(criterion.get("id")))
            if value is None:
                return None
            weight = float(criterion.get("weight") or 0.0)
            total += weight * float(value)
            weight_sum += weight
        if weight_sum <= 0:
            return None
        return round(total / weight_sum, 2)

    def _facts_for(self, candidate: Dict[str, Any],
                   research: Dict[str, Any]) -> List[Dict[str, Any]]:
        evidence_by_id = {str(e.get("id")): e
                          for e in research.get("evidence") or []}
        facts: List[Dict[str, Any]] = []
        for evidence_id in candidate.get("evidence_ids") or []:
            record = evidence_by_id.get(str(evidence_id))
            if not record:
                continue
            verification = str(record.get("verification") or "UNVERIFIED").upper()
            quote_verified = bool(record.get("quote_verified"))
            label = ("evidence_supported"
                     if verification in ("SUPPORTED", "CORROBORATED")
                     and quote_verified else "unverified")
            facts.append({
                "evidence_id": str(evidence_id),
                "text": _as_text(record.get("claim"), 600),
                "quote": _as_text(record.get("quote"), 600),
                "quote_verified": quote_verified,
                "verification": verification,
                "source_ids": [str(s) for s in record.get("source_ids") or []],
                "label": label,
            })
        return facts

    # ------------------------------------------------------------- validation
    def _validation(self, ranking: Dict[str, Any],
                    research: Dict[str, Any]) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []
        criteria = ranking.get("criteria") or []
        candidates = ranking.get("candidates") or []
        order = ranking.get("order") or []
        by_id = {str(c.get("id")): c for c in candidates}
        if not criteria:
            errors.append("Add at least one ranking criterion.")
        if not ranking.get("topic_id"):
            errors.append("Select the researched topic this ranking is about.")
        elif str(ranking.get("topic_id")) not in {
                str(t.get("id")) for t in research.get("topics") or []}:
            errors.append("The selected research topic no longer exists.")
        if not candidates:
            errors.append("Add or discover at least one candidate.")
        if not order:
            errors.append("Set the ranking order.")
        else:
            if any(str(cid) not in by_id for cid in order):
                errors.append("The order references a candidate that was removed.")
            if len(order) != int(ranking.get("entry_count") or 0):
                errors.append(
                    f"The order has {len(order)} of "
                    f"{ranking.get('entry_count')} requested entries.")
            if len(set(order)) != len(order):
                errors.append("The order contains the same candidate twice.")
            for cid in order:
                candidate = by_id.get(str(cid))
                if not candidate:
                    continue
                if self._weighted(ranking, candidate) is None:
                    errors.append(
                        f"{candidate.get('name')} is missing a score for at "
                        "least one criterion.")
                if not candidate.get("evidence_ids"):
                    warnings.append(
                        f"{candidate.get('name')} has no evidence attached; "
                        "its position is a subjective judgment.")
                facts = self._facts_for(candidate, research)
                if any(f["label"] == "unverified" for f in facts):
                    warnings.append(
                        f"{candidate.get('name')} has an unverified claim; the "
                        "script will not state it as fact.")
        script = ranking.get("script") or {}
        if not script.get("sections"):
            warnings.append("No narrative has been generated yet.")
        plan = ranking.get("plan") or {}
        if not plan.get("segments"):
            warnings.append("No production plan has been generated yet.")
        else:
            missing = [s for s in plan["segments"]
                       if s.get("requires_user_input")]
            if missing:
                warnings.append(
                    f"{len(missing)} segment(s) need a visual asset from you.")
        source = (self._projects.get(str(ranking.get("project_id"))) or {}).get(
            "source_media") or {}
        if not source.get("path") or not os.path.isfile(str(source.get("path"))):
            errors.append("The project has no source media on disk to render from.")
        return {"errors": errors, "warnings": list(dict.fromkeys(warnings)),
                "ready_to_render": not errors}

    # ----------------------------------------------------------------- public
    def public(self, project_id: str, ranking: Dict[str, Any]) -> Dict[str, Any]:
        research = self._research_doc(project_id)
        self._candidate_verification(ranking, research)
        out = copy.deepcopy(ranking)
        out["project_id"] = project_id
        for candidate in out.get("candidates") or []:
            candidate["weighted_score"] = self._weighted(out, candidate)
            candidate["facts"] = self._facts_for(candidate, research)
        order = out.get("order") or []
        by_id = {str(c.get("id")): c for c in out.get("candidates") or []}
        positions = []
        for index, cid in enumerate(order):
            candidate = by_id.get(str(cid))
            if not candidate:
                continue
            positions.append({
                "rank": index + 1,
                "candidate_id": str(cid),
                "name": candidate.get("name"),
                "weighted_score": candidate.get("weighted_score"),
                "tier": self._tier_for(out, index),
                "explanation": (out.get("explanations") or {}).get(str(cid), ""),
            })
        out["positions"] = positions
        validation = self._validation(out, research)
        out["validation"] = validation
        out["counts"] = {
            "candidates": len(out.get("candidates") or []),
            "ranked": len(positions),
            "evidence": sum(len(c.get("evidence_ids") or [])
                            for c in out.get("candidates") or []),
        }
        review = {}
        render_id = str(out.get("render_id") or "")
        if render_id and self._reviews is not None:
            try:
                review = self._reviews.get(project_id, "clip", render_id) or {}
            except Exception:  # a missing review is simply pending
                review = {}
        out["review"] = {
            "status": str(review.get("status") or "pending"),
            "reviewer": review.get("decided_by"),
            "note": review.get("note"),
            "revision": review.get("revision") or 0,
        }
        return out

    def _tier_for(self, ranking: Dict[str, Any], index: int) -> Optional[str]:
        if ranking.get("format") != "tier":
            return None
        labels = ranking.get("tier_labels") or []
        count = len(ranking.get("order") or [])
        if not labels or not count:
            return None
        slot = min(len(labels) - 1, int(index * len(labels) / count))
        return str(labels[slot])

    # ------------------------------------------------------------------- CRUD
    def list(self, project_id: str) -> Dict[str, Any]:
        document = self._load(project_id)
        items = []
        for ranking in document.get("rankings") or []:
            items.append({
                "id": ranking.get("id"),
                "title": ranking.get("title"),
                "format": ranking.get("format"),
                "orientation": ranking.get("orientation"),
                "entry_count": ranking.get("entry_count"),
                "stage": ranking.get("stage") or "draft",
                "candidates": len(ranking.get("candidates") or []),
                "order": len(ranking.get("order") or []),
                "render_id": ranking.get("render_id"),
                "updated_at": ranking.get("updated_at"),
            })
        items.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
        return {"project_id": project_id, "rankings": items,
                "count": len(items), "schema_version": RANKING_SCHEMA_VERSION}

    def get(self, project_id: str, ranking_id: str) -> Dict[str, Any]:
        document = self._load(project_id)
        return self.public(project_id, self._find(document, ranking_id))

    def create(self, project_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        self._projects.get(project_id)
        research = self._research_doc(project_id)
        title = _as_text(payload.get("title"), 300)
        if not title:
            raise InvalidParamsError("A ranking needs a title")
        topic_id = str(payload.get("topic_id") or "").strip()
        if topic_id and topic_id not in {str(t.get("id"))
                                          for t in research.get("topics") or []}:
            raise InvalidParamsError(f"Unknown topic: {topic_id}")
        fmt = str(payload.get("format") or "top10").lower()
        if fmt not in RANKING_FORMATS:
            raise InvalidParamsError(
                f"format must be one of {list(RANKING_FORMATS)}")
        entry_count = FORMAT_ENTRIES.get(fmt)
        if entry_count is None:
            try:
                raw_count = payload.get("entry_count")
                entry_count = 10 if raw_count is None else int(raw_count)
            except (TypeError, ValueError):
                raise InvalidParamsError("entry_count must be a number") from None
        if not 1 <= int(entry_count) <= MAX_ORDER:
            raise InvalidParamsError(f"entry_count must be 1-{MAX_ORDER}")
        orientation = str(payload.get("orientation") or "vertical").lower()
        if orientation not in ORIENTATIONS:
            raise InvalidParamsError(
                f"orientation must be one of {list(ORIENTATIONS)}")
        criteria_raw = payload.get("criteria")
        if criteria_raw is None:
            criteria_raw = [{"name": "Overall", "weight": 1.0,
                             "description": "Your overall judgment."}]
        criteria = self._clean_criteria(criteria_raw)
        tier_labels = [str(v) for v in (payload.get("tier_labels") or [])
                       if str(v).strip()] if fmt == "tier" else []
        if fmt == "tier" and not tier_labels:
            tier_labels = ["S", "A", "B", "C", "D"]
        now = _now_iso()
        ranking = {
            "id": _new_id("rk"),
            "project_id": project_id,
            "topic_id": topic_id,
            "title": title,
            "format": fmt,
            "orientation": orientation,
            "entry_count": int(entry_count),
            "tier_labels": tier_labels,
            "criteria": criteria,
            "candidates": [],
            "order": [],
            "explanations": {},
            "script": {},
            "plan": {},
            "render_id": None,
            "render": None,
            "stage": "draft",
            "created_at": now,
            "updated_at": now,
        }
        document = self._load(project_id)
        document["rankings"].append(ranking)
        self._save(project_id, document)
        return self.public(project_id, ranking)

    def update(self, project_id: str, ranking_id: str,
               payload: Dict[str, Any]) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        research = self._research_doc(project_id)
        changed = False
        if "title" in payload:
            title = _as_text(payload.get("title"), 300)
            if not title:
                raise InvalidParamsError("A ranking needs a title")
            ranking["title"] = title
            changed = True
        if "topic_id" in payload:
            topic_id = str(payload.get("topic_id") or "").strip()
            if topic_id and topic_id not in {str(t.get("id"))
                                              for t in research.get("topics") or []}:
                raise InvalidParamsError(f"Unknown topic: {topic_id}")
            ranking["topic_id"] = topic_id
            changed = True
        if "format" in payload:
            fmt = str(payload.get("format") or "").lower()
            if fmt not in RANKING_FORMATS:
                raise InvalidParamsError(
                    f"format must be one of {list(RANKING_FORMATS)}")
            ranking["format"] = fmt
            if fmt in FORMAT_ENTRIES:
                ranking["entry_count"] = FORMAT_ENTRIES[fmt]
            if fmt == "tier" and not ranking.get("tier_labels"):
                ranking["tier_labels"] = ["S", "A", "B", "C", "D"]
            changed = True
        if "entry_count" in payload:
            try:
                count = int(payload.get("entry_count"))
            except (TypeError, ValueError):
                raise InvalidParamsError("entry_count must be a number") from None
            if not 1 <= count <= MAX_ORDER:
                raise InvalidParamsError(f"entry_count must be 1-{MAX_ORDER}")
            ranking["entry_count"] = count
            ranking["order"] = (ranking.get("order") or [])[:count]
            changed = True
        if "orientation" in payload:
            orientation = str(payload.get("orientation") or "").lower()
            if orientation not in ORIENTATIONS:
                raise InvalidParamsError(
                    f"orientation must be one of {list(ORIENTATIONS)}")
            ranking["orientation"] = orientation
            changed = True
        if "criteria" in payload:
            ranking["criteria"] = self._clean_criteria(
                payload.get("criteria"), existing=ranking.get("criteria"))
            # Scores keyed by a removed criterion are dropped, not reinterpreted.
            known = {c["id"] for c in ranking["criteria"]}
            for candidate in ranking.get("candidates") or []:
                candidate["scores"] = {
                    k: v for k, v in (candidate.get("scores") or {}).items()
                    if k in known}
            changed = True
        if "tier_labels" in payload:
            labels = [str(v).strip() for v in (payload.get("tier_labels") or [])
                      if str(v).strip()]
            if len(labels) > 8:
                raise InvalidParamsError("At most 8 tier labels")
            ranking["tier_labels"] = labels
            changed = True
        if "explanations" in payload:
            explanations = payload.get("explanations") or {}
            if not isinstance(explanations, dict):
                raise InvalidParamsError("explanations must be an object")
            ranking["explanations"] = {
                str(k): _as_text(v, 1000) for k, v in explanations.items()}
            changed = True
        if not changed:
            raise InvalidParamsError("Nothing to update")
        return self._store(project_id, ranking)

    def delete(self, project_id: str, ranking_id: str) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        document["rankings"] = [r for r in document["rankings"]
                                if r.get("id") != ranking_id]
        self._save(project_id, document)
        return {"deleted": ranking_id, "title": ranking.get("title")}

    # ------------------------------------------------------------- candidates
    def add_candidate(self, project_id: str, ranking_id: str,
                      payload: Dict[str, Any]) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        research = self._research_doc(project_id)
        name = _as_text(payload.get("name"), 200)
        if not name:
            raise InvalidParamsError("A candidate needs a name")
        if len(ranking.get("candidates") or []) >= CANDIDATE_MAX:
            raise InvalidParamsError(f"At most {CANDIDATE_MAX} candidates")
        origin = str(payload.get("origin") or "manual").lower()
        if origin not in ("manual", "research"):
            raise InvalidParamsError("origin must be manual|research")
        candidate = {
            "id": _new_id("c"),
            "name": name,
            "description": _as_text(payload.get("description"), 1500),
            "origin": origin,
            "attributes": {str(k): _as_text(v, 400)
                           for k, v in (payload.get("attributes") or {}).items()} if
                          isinstance(payload.get("attributes"), dict) else {},
            "source_ids": self._clean_source_ids(
                research, payload.get("source_ids")),
            "evidence_ids": self._clean_evidence_ids(
                research, payload.get("evidence_ids")),
            "discovered_from": payload.get("discovered_from") or None,
            "notes": _as_text(payload.get("notes"), 1000),
            "scores": {},
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        ranking.setdefault("candidates", []).append(candidate)
        ranking["stage"] = "draft"
        return self._store(project_id, ranking)

    def update_candidate(self, project_id: str, ranking_id: str,
                         candidate_id: str,
                         payload: Dict[str, Any]) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        research = self._research_doc(project_id)
        candidate = next((c for c in ranking.get("candidates") or []
                          if str(c.get("id")) == candidate_id), None)
        if candidate is None:
            raise NotFoundError(f"Unknown candidate: {candidate_id}")
        if "name" in payload:
            name = _as_text(payload.get("name"), 200)
            if not name:
                raise InvalidParamsError("A candidate needs a name")
            candidate["name"] = name
        if "description" in payload:
            candidate["description"] = _as_text(payload.get("description"), 1500)
        if "notes" in payload:
            candidate["notes"] = _as_text(payload.get("notes"), 1000)
        if "attributes" in payload:
            attributes = payload.get("attributes") or {}
            if not isinstance(attributes, dict):
                raise InvalidParamsError("attributes must be an object")
            candidate["attributes"] = {str(k): _as_text(v, 400)
                                       for k, v in attributes.items()}
        if "source_ids" in payload:
            candidate["source_ids"] = self._clean_source_ids(
                research, payload.get("source_ids"))
        if "evidence_ids" in payload:
            candidate["evidence_ids"] = self._clean_evidence_ids(
                research, payload.get("evidence_ids"))
        if "scores" in payload:
            scores = payload.get("scores") or {}
            if not isinstance(scores, dict):
                raise InvalidParamsError("scores must be an object")
            known = {c["id"] for c in ranking.get("criteria") or []}
            cleaned: Dict[str, Optional[float]] = {}
            for key, value in scores.items():
                if str(key) not in known:
                    raise InvalidParamsError(f"Unknown criterion: {key}")
                if value is None or value == "":
                    cleaned[str(key)] = None
                    continue
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise InvalidParamsError("A score must be a number") from None
                if not 0.0 <= number <= 10.0:
                    raise InvalidParamsError("Scores must be between 0 and 10")
                cleaned[str(key)] = round(number, 2)
            candidate["scores"] = cleaned
        candidate["updated_at"] = _now_iso()
        ranking["stage"] = "draft"
        return self._store(project_id, ranking)

    def delete_candidate(self, project_id: str, ranking_id: str,
                         candidate_id: str) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        before = len(ranking.get("candidates") or [])
        ranking["candidates"] = [c for c in ranking.get("candidates") or []
                                 if str(c.get("id")) != candidate_id]
        if len(ranking["candidates"]) == before:
            raise NotFoundError(f"Unknown candidate: {candidate_id}")
        ranking["order"] = [cid for cid in ranking.get("order") or []
                            if str(cid) != candidate_id]
        ranking.get("explanations", {}).pop(candidate_id, None)
        ranking["stage"] = "draft"
        return self._store(project_id, ranking)

    def discover(self, project_id: str, ranking_id: str,
                 search_id: Optional[str] = None,
                 limit: int = 20) -> Dict[str, Any]:
        """Add candidates from a *stored* research search.

        Nothing is fetched here: the search already ran through the provider
        and its real results are in `research.json`. A result becomes a
        candidate with its provider title/snippet and the URL it came from; it
        is `UNVERIFIED` until the user saves a source and attaches evidence.
        """
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        research = self._research_doc(project_id)
        searches = [s for s in research.get("searches") or []
                    if str(s.get("status")) in ("completed", "partial")]
        if search_id:
            searches = [s for s in searches if str(s.get("id")) == search_id]
        elif ranking.get("topic_id"):
            searches = [s for s in searches
                        if str(s.get("topic_id") or "") == str(ranking["topic_id"])
                        ] or searches
        if not searches:
            raise EngineError(
                "No completed research search is available. Run a search in "
                "Content Research first; Ranking Studio never invents results.",
                code="NO_RESEARCH_RESULTS")
        searches.sort(key=lambda s: s.get("finished_at") or s.get("started_at") or "",
                      reverse=True)
        search = searches[0]
        sources_by_url = {str(s.get("url")): s for s in research.get("sources") or []}
        existing = {str(c.get("name") or "").strip().lower()
                    for c in ranking.get("candidates") or []}
        added = []
        skipped = 0
        for result in (search.get("results") or [])[:max(1, min(int(limit), 40))]:
            name = _as_text(result.get("title"), 200)
            if not name or name.lower() in existing:
                skipped += 1
                continue
            url = str(result.get("url") or "")
            source = sources_by_url.get(url)
            candidate = {
                "id": _new_id("c"),
                "name": name,
                "description": _as_text(
                    result.get("description") or result.get("snippet"), 1500),
                "origin": "research",
                "attributes": {},
                "source_ids": [source["id"]] if source else [],
                "evidence_ids": [],
                "discovered_from": {
                    "search_id": search.get("id"),
                    "query": search.get("query"),
                    "provider": result.get("provider") or search.get("provider"),
                    "url": url,
                    "publisher": result.get("publisher"),
                    "position": len(added) + 1,
                },
                "notes": "",
                "scores": {},
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            }
            if not source:
                candidate["notes"] = ("Discovered from a search result; save "
                                      "the source and attach evidence to "
                                      "verify it.")
            ranking.setdefault("candidates", []).append(candidate)
            existing.add(name.lower())
            added.append(candidate["id"])
            if len(ranking["candidates"]) >= CANDIDATE_MAX:
                break
        ranking["stage"] = "draft"
        view = self._store(project_id, ranking)
        return {"ranking": view, "added": added,
                "skipped": skipped, "search": {
                    "id": search.get("id"), "query": search.get("query"),
                    "provider": search.get("provider")}}

    # ----------------------------------------------------------- order/scores
    def set_order(self, project_id: str, ranking_id: str,
                  order: List[str]) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        if not isinstance(order, list):
            raise InvalidParamsError("order must be a list of candidate ids")
        known = {str(c.get("id")) for c in ranking.get("candidates") or []}
        ids = [str(v) for v in order]
        missing = [v for v in ids if v not in known]
        if missing:
            raise InvalidParamsError(f"Unknown candidate(s): {', '.join(missing)}")
        if len(set(ids)) != len(ids):
            raise InvalidParamsError("The order cannot contain duplicates")
        limit = int(ranking.get("entry_count") or len(ids))
        if len(ids) > limit:
            raise InvalidParamsError(
                f"The order can hold at most {limit} entries")
        ranking["order"] = ids
        ranking["stage"] = "ranked"
        return self._store(project_id, ranking)

    def suggest_order(self, project_id: str, ranking_id: str,
                      apply: bool = False) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        research = self._research_doc(project_id)
        pool = []
        unscored = []
        for candidate in ranking.get("candidates") or []:
            score = self._weighted(ranking, candidate)
            if score is None:
                unscored.append(candidate.get("name"))
                continue
            pool.append((score, str(candidate.get("id")),
                         candidate.get("name")))
        pool.sort(key=lambda item: (-item[0], item[2] or ""))
        proposal = [item[1] for item in pool][:int(ranking.get("entry_count")
                                                   or len(pool))]
        note = ("Ordered only by the scores you entered and your weights. "
                "This is a suggestion, not an objective result.")
        if unscored:
            note += (f" {len(unscored)} candidate(s) have no complete score "
                     "and were left out.")
        if apply:
            ranking["order"] = proposal
            ranking["stage"] = "ranked"
            return {"ranking": self._store(project_id, ranking),
                    "proposal": proposal, "unscored": unscored,
                    "note": note, "applied": True}
        return {"proposal": proposal, "unscored": unscored,
                "note": note, "applied": False,
                "ranking": self.public(project_id, ranking),
                "evidence_hint": self._validation(ranking, research)["warnings"]}

    # ---------------------------------------------------------------- script
    def _section(self, kind: str, title: str, narration: str,
                 facts: List[Dict[str, Any]], source_ids: List[str],
                 visual_direction: str, *, candidate_id: Optional[str] = None,
                 rank: Optional[int] = None,
                 label: Optional[str] = None) -> Dict[str, Any]:
        if label is None:
            if facts and all(f["label"] == "evidence_supported" for f in facts):
                label = "evidence_supported"
            elif facts:
                label = "unverified"
            else:
                label = "subjective"
        return {
            "id": _new_id("ns"),
            "kind": kind,
            "title": title,
            "candidate_id": candidate_id,
            "rank": rank,
            "narration": narration,
            "facts": facts,
            "source_ids": list(dict.fromkeys(source_ids)),
            "visual_direction": visual_direction,
            "duration_s": _estimate_duration(narration),
            "label": label,
            "edited": False,
        }

    def generate_script(self, project_id: str, ranking_id: str
                        ) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        research = self._research_doc(project_id)
        validation = self._validation(ranking, research)
        blocking = [e for e in validation["errors"]
                    if not e.startswith("No narrative")
                    and not e.startswith("No production")
                    and "source media" not in e]
        if blocking:
            raise InvalidParamsError(
                "Cannot generate a script yet: " + " ".join(blocking))
        candidates = {str(c.get("id")): c
                      for c in ranking.get("candidates") or []}
        order = [str(cid) for cid in ranking.get("order") or []]
        if not order:
            raise InvalidParamsError("Set the ranking order first")
        topic = next((t for t in research.get("topics") or []
                      if str(t.get("id")) == str(ranking.get("topic_id"))), None)
        topic_title = (topic or {}).get("title") or ranking.get("title")
        criteria = ", ".join(c.get("name") or "" for c in
                             ranking.get("criteria") or [])
        sections: List[Dict[str, Any]] = []
        sections.append(self._section(
            "hook", "Opening hook",
            f"Which {topic_title} actually deserves the top spot? "
            f"Here are the {len(order)} we ranked, and exactly what the "
            "evidence supports.",
            [], [], "Fast title card with the ranking title and entry count.",
            label="subjective"))
        sections.append(self._section(
            "intro", "Introduction",
            f"This ranking uses {criteria}. The scores, the weights and the "
            "final order are ours. Where a fact is stated, it links to a saved "
            "source; where it is not, we say so.",
            [], [], "Show the criteria and weights on screen.",
            label="subjective"))
        for index, candidate_id in enumerate(order):
            candidate = candidates.get(candidate_id)
            if not candidate:
                continue
            rank = index + 1
            facts = self._facts_for(candidate, research)
            verified = [f for f in facts if f["label"] == "evidence_supported"]
            unverified = [f for f in facts if f["label"] == "unverified"]
            name = candidate.get("name")
            tier = self._tier_for(ranking, index)
            position = f"{tier} tier, number {rank}" if tier else f"Number {rank}"
            parts = [f"{position}: {name}."]
            if candidate.get("description"):
                parts.append(_as_text(candidate["description"], 300))
            if verified:
                parts.append(f"Verified: {verified[0]['text']}")
            elif unverified:
                parts.append(
                    "We found a related claim, but its quote is not verified "
                    "in the saved source, so we do not state it as fact.")
            else:
                parts.append(
                    "We found no verified evidence for this entry, so its "
                    "place reflects a subjective judgment.")
            if candidate.get("conflicts"):
                parts.append(
                    "The saved evidence conflicts on this entry: "
                    + "; ".join(candidate["conflicts"][:2]))
            sections.append(self._section(
                "entry", f"#{rank} {name}", " ".join(parts), facts,
                list(candidate.get("source_ids") or []),
                candidate.get("notes") or
                f"Full-frame visual for {name}, with the rank and name as "
                "lower-third text.",
                candidate_id=candidate_id, rank=rank,
                label=("evidence_supported" if verified else
                       ("unverified" if unverified else "subjective"))))
            if index < len(order) - 1:
                next_candidate = candidates.get(order[index + 1]) or {}
                sections.append(self._section(
                    "transition", f"Transition to #{rank + 1}",
                    f"Next: {next_candidate.get('name')}, at number {rank + 1}.",
                    [], [], "Short motion transition; keep the rank visible.",
                    label="subjective"))
        top = candidates.get(order[0]) if order else None
        second = candidates.get(order[1]) if len(order) > 1 else None
        if top and second:
            top_facts = self._facts_for(top, research)
            second_facts = self._facts_for(second, research)
            top_verified = sum(1 for f in top_facts
                               if f["label"] == "evidence_supported")
            second_verified = sum(1 for f in second_facts
                                  if f["label"] == "evidence_supported")
            comparison = (
                f"{top.get('name')} takes the top spot with "
                f"{top_verified} verified claim(s) attached, against "
                f"{second_verified} for {second.get('name')}. The order also "
                "reflects the scores you entered, so it is an interpretation, "
                "not a measured fact.")
            comparison_label = ("evidence_supported"
                                if top_verified and second_verified else
                                "subjective")
            sections.append(self._section(
                "comparison", "Top two compared", comparison,
                top_facts[:1] + second_facts[:1],
                list(top.get("source_ids") or []) +
                list(second.get("source_ids") or []),
                "Split-screen comparison of the top two entries.",
                label=comparison_label))
        sections.append(self._section(
            "conclusion", "Conclusion",
            "That's the ranking. The order follows the criteria and weights "
            "above; it is our judgment, not an objective truth. Every factual "
            "statement is linked to a saved source.",
            [], [], "Recap card with the top three ranks.",
            label="subjective"))
        sections.append(self._section(
            "cta", "Call to action",
            "If you disagree, tell us which entry should move — and bring a "
            "source. Subscribe for the next evidence-backed ranking.",
            [], [], "End card with the channel handle.", label="subjective"))
        ranking["script"] = {
            "generated_by": "deterministic-template",
            "generated_at": _now_iso(),
            "sections": sections,
            "total_duration_s": round(sum(s["duration_s"] for s in sections), 2),
            "labels": {
                "evidence_supported": "A claim that matches a verified quote "
                                      "in a saved source.",
                "unverified": "A saved claim whose quote is not verified.",
                "subjective": "The author's judgment; not a factual claim.",
            },
        }
        ranking["stage"] = "scripted"
        return self._store(project_id, ranking)

    def update_script_section(self, project_id: str, ranking_id: str,
                              section_id: str,
                              payload: Dict[str, Any]) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        sections = (ranking.get("script") or {}).get("sections") or []
        section = next((s for s in sections
                        if str(s.get("id")) == section_id), None)
        if section is None:
            raise NotFoundError(f"Unknown script section: {section_id}")
        if "narration" in payload:
            narration = _as_text(payload.get("narration"), 4000)
            if not narration:
                raise InvalidParamsError("A section needs narration text")
            section["narration"] = narration
            section["duration_s"] = _estimate_duration(narration) \
                if not section.get("duration_source") else section["duration_s"]
            section["edited"] = True
        if "title" in payload:
            section["title"] = _as_text(payload.get("title"), 200)
            section["edited"] = True
        if "visual_direction" in payload:
            section["visual_direction"] = _as_text(
                payload.get("visual_direction"), 1000)
            section["edited"] = True
        # Facts, source ids and labels are NOT writable: an edit cannot invent
        # a citation or upgrade an unverified claim to a fact.
        script = ranking["script"]
        script["total_duration_s"] = round(
            sum(float(s.get("duration_s") or 0) for s in sections), 2)
        script["edited_at"] = _now_iso()
        ranking["stage"] = "scripted"
        return self._store(project_id, ranking)

    # ------------------------------------------------------------------ plan
    def _default_visual(self, project_id: str) -> Optional[Dict[str, Any]]:
        if self._assets is None:
            return None
        try:
            document = self._assets.list(project_id, reconcile=True)
        except Exception:
            return None
        for asset in document.get("assets") or []:
            if asset.get("status") != "ready":
                continue
            if asset.get("type") in ("imported_media", "original_video"):
                return asset
        return None

    def generate_plan(self, project_id: str, ranking_id: str
                      ) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        research = self._research_doc(project_id)
        script = ranking.get("script") or {}
        if not script.get("sections"):
            raise InvalidParamsError("Generate (or edit) the narrative first")
        visual = self._default_visual(project_id)
        source = (self._projects.get(project_id) or {}).get("source_media") or {}
        segments: List[Dict[str, Any]] = []
        cursor = 0.0
        for index, section in enumerate(script["sections"]):
            duration = float(section.get("duration_s") or 2.0)
            candidate = next((c for c in ranking.get("candidates") or []
                              if str(c.get("id")) ==
                              str(section.get("candidate_id"))), None)
            requires_input = visual is None
            segment = {
                "id": f"ps{index + 1:03d}",
                "section_id": section.get("id"),
                "kind": section.get("kind"),
                "rank": section.get("rank"),
                "candidate_id": section.get("candidate_id"),
                "title": section.get("title"),
                "narration": section.get("narration"),
                "facts": section.get("facts") or [],
                "source_ids": section.get("source_ids") or [],
                "duration_s": round(duration, 2),
                "visual_asset_id": (visual or {}).get("id"),
                "visual_path": (visual or {}).get("path"),
                "visual_kind": (visual or {}).get("type"),
                "requires_user_input": requires_input,
                "scene_description": section.get("visual_direction") or "",
                "transition": "fade" if section.get("kind") in
                              ("intro", "comparison", "conclusion") else "cut",
                "captions": True,
                "audio": {
                    "narration": bool(section.get("narration")),
                    "music_asset_id": None,
                    "instructions": "Narration over a quiet music bed.",
                },
                "attribution": (
                    f"Evidence: {len(section.get('facts') or [])} saved "
                    "claim(s)" if section.get("facts") else ""),
                "source_offset_s": round(cursor % max(1.0, float(
                    source.get("duration_s") or 1.0)), 2),
                "_candidate_name": (candidate or {}).get("name"),
            }
            cursor += duration
            segments.append(segment)
        ranking["plan"] = {
            "generated_at": _now_iso(),
            "format": ranking.get("format"),
            "orientation": ranking.get("orientation") or "vertical",
            "segments": segments,
            "total_duration_s": round(
                sum(float(s["duration_s"]) for s in segments), 2),
            "visual_source": "project_media" if visual else "missing",
            "narration": {
                "status": "not_generated",
                "voice": "Microsoft Zira Desktop",
                "detail": "Narration audio is synthesized at render time.",
            },
            "captions": {"mode": "sidecar_srt", "burned": False},
        }
        ranking["stage"] = "planned"
        return self._store(project_id, ranking)

    def update_plan_segment(self, project_id: str, ranking_id: str,
                            segment_id: str,
                            payload: Dict[str, Any]) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        plan = ranking.get("plan") or {}
        segments = plan.get("segments") or []
        segment = next((s for s in segments
                        if str(s.get("id")) == segment_id), None)
        if segment is None:
            raise NotFoundError(f"Unknown plan segment: {segment_id}")
        allowed = {"duration_s", "transition", "scene_description", "captions",
                   "visual_asset_id", "music_asset_id"}
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise InvalidParamsError(
                f"Cannot set field(s) {', '.join(unknown)} on a plan segment")
        if "duration_s" in payload:
            try:
                duration = float(payload.get("duration_s"))
            except (TypeError, ValueError):
                raise InvalidParamsError("duration_s must be a number") from None
            if not 1.0 <= duration <= 60.0:
                raise InvalidParamsError("duration_s must be 1-60 seconds")
            segment["duration_s"] = round(duration, 2)
        if "transition" in payload:
            transition = str(payload.get("transition") or "")
            if transition not in TRANSITIONS:
                raise InvalidParamsError(
                    f"transition must be one of {list(TRANSITIONS)}")
            segment["transition"] = transition
        if "scene_description" in payload:
            segment["scene_description"] = _as_text(
                payload.get("scene_description"), 1000)
        if "captions" in payload:
            segment["captions"] = bool(payload.get("captions"))
        if "visual_asset_id" in payload:
            asset_id = str(payload.get("visual_asset_id") or "").strip()
            if asset_id:
                if self._assets is None:
                    raise EngineError("Asset registry unavailable", code="INTERNAL")
                asset = self._assets.get(project_id, asset_id)
                if asset.get("type") not in (
                        "imported_media", "original_video", "generated_video",
                        "image", "render_output"):
                    raise InvalidParamsError(
                        "The visual asset must be a media file from this project")
                segment["visual_asset_id"] = asset_id
                segment["visual_path"] = asset.get("path")
                segment["visual_kind"] = asset.get("type")
                segment["requires_user_input"] = False
            else:
                segment["visual_asset_id"] = None
                segment["visual_path"] = None
                segment["visual_kind"] = None
                segment["requires_user_input"] = True
        if "music_asset_id" in payload:
            asset_id = str(payload.get("music_asset_id") or "").strip()
            if asset_id and self._assets is not None:
                asset = self._assets.get(project_id, asset_id)
                if asset.get("type") not in ("audio", "supporting_file"):
                    raise InvalidParamsError(
                        "Music must be an audio asset from this project")
                segment.setdefault("audio", {})["music_asset_id"] = asset_id
            else:
                segment.setdefault("audio", {})["music_asset_id"] = None
        plan["total_duration_s"] = round(
            sum(float(s.get("duration_s") or 0) for s in segments), 2)
        ranking["plan"] = plan
        return self._store(project_id, ranking)

    # ---------------------------------------------------------------- review
    def review(self, project_id: str, ranking_id: str, decision: str,
               reviewer: str, note: str = "",
               expected_revision: Optional[int] = None) -> Dict[str, Any]:
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        render_id = str(ranking.get("render_id") or "")
        if not render_id:
            raise EngineError("Render the ranking before reviewing it",
                              code="RENDER_REQUIRED")
        if self._reviews is None:
            raise EngineError("Review store unavailable", code="INTERNAL")
        record = self._reviews.decide(
            project_id, "clip", render_id, decision, reviewer, note,
            expected_revision=expected_revision, source="ranking")
        ranking["review_status"] = record.get("status")
        ranking["stage"] = ("approved" if record.get("status") == "approved"
                            else ("rejected" if record.get("status") == "rejected"
                                  else "rendered"))
        return self._store(project_id, ranking)

    # ---------------------------------------------------------------- render
    def render(self, job, project: Dict[str, Any],
               ranking_id: str,
               options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Render the ranking through the existing editor/render pipeline."""
        options = dict(options or {})
        include_narration = bool(options.get("narration", True))
        include_captions = bool(options.get("captions", True))
        project_id = project["id"]
        document = self._load(project_id)
        ranking = self._find(document, ranking_id)
        research = self._research_doc(project_id)
        validation = self._validation(ranking, research)
        plan = ranking.get("plan") or {}
        if not plan.get("segments"):
            raise EngineError("Generate the production plan before rendering",
                              code="PLAN_REQUIRED")
        if not ranking.get("script", {}).get("sections"):
            raise EngineError("Generate the narrative before rendering",
                              code="SCRIPT_REQUIRED")
        source = (project.get("source_media") or {}).get("path")
        if not source or not os.path.isfile(str(source)):
            raise EngineError("Project has no source media on disk",
                              code="INVALID_SOURCE")
        if self._editor is None:
            raise EngineError("Editor unavailable", code="INTERNAL")

        ranking["stage"] = "rendering"
        ranking["render_error"] = None
        self._save(project_id, document)
        job.update(progress=2.0,
                   message="Preparing ranking narration and segments...")

        work_dir = paths.ensure_dir(paths.safe_join(
            self._storage.data_root, "cache", "rankings", project_id,
            ranking_id))
        source_duration = float((project.get("source_media") or {}).get(
            "duration_s") or 0.0)
        if source_duration <= 0:
            try:
                source_duration = float(
                    self._ffmpeg.probe(str(source)).get("duration_s") or 0.0)
            except Exception:
                source_duration = 0.0
        if source_duration <= 0:
            raise EngineError("The source media duration cannot be measured",
                              code="INVALID_SOURCE")

        segments_plan = plan.get("segments") or []
        total = len(segments_plan)
        narration_files: List[str] = []
        narration_failures: List[str] = []
        cursor = 0.0
        edl_segments: List[Dict[str, Any]] = []
        timeline: List[Dict[str, Any]] = []
        for index, segment in enumerate(segments_plan):
            job.check_cancel()
            job.update(progress=4.0 + 16.0 * index / max(1, total),
                       message=f"Narration {index + 1}/{total}...")
            text = str(segment.get("narration") or "").strip()
            duration = float(segment.get("duration_s") or 2.0)
            audio_path = None
            if text and include_narration:
                audio_path, measured, error = self._synthesize(
                    work_dir, index, text)
                if error:
                    narration_failures.append(
                        f"{segment.get('id')}: {error}")
                elif measured:
                    duration = max(1.2, min(60.0, measured + 0.35))
                    narration_files.append(audio_path)
            # The visual window cycles through the project's real source so a
            # ranking can be longer than the source without inventing footage.
            remaining = duration
            offset = float(segment.get("source_offset_s") or cursor) % source_duration
            first = True
            chunks = []
            start = offset
            while remaining > 0.5:
                if start >= source_duration - 0.01:
                    start = 0.0
                take = min(remaining, source_duration - start)
                if take < 0.5:
                    break
                chunks.append((start, start + take))
                remaining -= take
                start = 0.0
            for chunk_start, chunk_end in chunks:
                if chunk_end - chunk_start < 0.5:
                    continue
                overlays = []
                if first:
                    overlays = self._overlays(segment)
                edl_segments.append({
                    "id": f"rk{len(edl_segments) + 1:03d}",
                    "clip_id": segment.get("id"),
                    "source_start": round(chunk_start, 3),
                    "source_end": round(chunk_end, 3),
                    "enabled": True,
                    "continuous": True,
                    "crop": {"mode": "auto", "x_norm": 0.5, "zoom": 1.0},
                    "captions": {"enabled": False, "preset": "clean"},
                    "overlays": overlays,
                    "audio_gain_db": 0.0,
                    "score": None,
                })
                first = False
            timeline.append({"segment_id": segment.get("id"),
                             "duration_s": round(duration, 2)})
            cursor = (cursor + duration) % source_duration

        job.update(progress=22.0, message="Rendering ranking segments...")
        render_id = f"rk-{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"
        paths.ensure_dir(paths.safe_join(self._storage.data_root, "output",
                                         project_id))
        meta = self._editor.render_segments(
            job, project, edl_segments, origin="ranking",
            render_id=render_id,
            meta_extra={"ranking_id": ranking_id,
                        "ranking_title": ranking.get("title"),
                        "orientation": plan.get("orientation") or "vertical"})
        output = (meta.get("output") or {}).get("path")
        if not output or not os.path.isfile(output):
            raise EngineError("The ranking render produced no file",
                              code="RENDER_FAILED")

        job.update(progress=90.0, message="Narration and delivery...")
        narration_status = "not_generated"
        audio_output = None
        if narration_files:
            audio_path = self._concat_audio(work_dir, narration_files)
            if audio_path:
                audio_output = self._replace_audio(output, audio_path)
                narration_status = "synthesized"
            else:
                narration_failures.append("Narration audio could not be joined.")
        elif narration_failures:
            narration_status = "failed"

        orientation = str(plan.get("orientation") or "vertical")
        if orientation == "landscape":
            output = self._landscape(output, work_dir)
            meta["output"]["path"] = output
            meta["output"]["width"] = 1920
            meta["output"]["height"] = 1080
            meta["output"]["landscape_delivery"] = True

        srt_path = (self._write_srt(plan.get("segments") or [], output)
                    if include_captions else None)
        if srt_path:
            plan["captions"] = {"mode": "sidecar_srt", "burned": False,
                                "path": srt_path}
        elif not include_captions:
            plan["captions"] = {"mode": "disabled", "burned": False}

        probe = self._ffmpeg.probe(output)
        video = probe.get("video") or {}
        duration = float(probe.get("duration_s") or 0.0)
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        expected = sum(float(t.get("duration_s") or 0) for t in timeline)
        qc_issues = []
        if (width, height) != ((1920, 1080) if orientation == "landscape"
                               else (1080, 1920)):
            qc_issues.append(f"{width}x{height} is the wrong delivery size")
        if duration <= 0 or abs(duration - expected) > max(2.0, expected * 0.1):
            qc_issues.append(
                f"duration {duration:.2f}s vs expected {expected:.2f}s")
        meta["qc"] = {
            "passed": not qc_issues,
            "summary": f"{width}x{height}, {duration:.1f}s, "
                       f"{len(edl_segments)} visual segment(s)",
            "issues": [{"check": "ranking_delivery", "detail": i}
                       for i in qc_issues],
        }
        meta["status"] = "completed" if not qc_issues else "qc_failed"
        meta["output"]["size_bytes"] = os.path.getsize(output)
        meta["output"]["duration_s"] = round(duration, 2)
        meta["narration"] = {
            "status": narration_status,
            "voice": plan.get("narration", {}).get("voice"),
            "failures": narration_failures[:8],
        }
        meta["captions"] = plan.get("captions")
        if plan.get("orientation") == "landscape":
            meta["plan"] = {
                "orientation": "landscape",
                "landscape_delivery": (
                    "1920x1080 delivery composed from the vertical master with "
                    "a blurred backdrop; not a native 16:9 reframe."),
            }
        self._write_render_meta(project_id, meta, render_id)

        plan["narration"] = {
            "status": narration_status,
            "voice": plan.get("narration", {}).get("voice"),
            "failures": narration_failures[:8],
        }
        plan["rendered_at"] = _now_iso()
        ranking["plan"] = plan
        ranking["render_id"] = render_id
        ranking["render"] = {
            "path": output,
            "width": width,
            "height": height,
            "duration_s": round(duration, 2),
            "size_bytes": os.path.getsize(output),
            "origin": "ranking",
            "qc_passed": not qc_issues,
            "narration_status": narration_status,
            "landscape_delivery": (meta.get("plan") or {}).get(
                "landscape_delivery"),
        }
        ranking["stage"] = "rendered" if not qc_issues else "render_failed"
        ranking["render_error"] = ("; ".join(qc_issues) if qc_issues else None)
        self._save(project_id, document)

        if self._assets is not None:
            try:
                self._assets.register(
                    project_id, output, "render_output", origin="ranking",
                    related_to=render_id,
                    metadata={"ranking_id": ranking_id,
                              "orientation": orientation})
                if srt_path:
                    self._assets.register(
                        project_id, srt_path, "caption", origin="ranking",
                        related_to=render_id,
                        metadata={"ranking_id": ranking_id,
                                  "burned": False})
            except Exception:  # registration never turns a good render into a failure
                LOGGER.exception("Ranking asset registration failed")

        job.update(progress=100.0,
                   message=f"Done: {render_id} ({meta['qc']['summary']})")
        return {
            "ranking_id": ranking_id,
            "render_id": render_id,
            "status": meta["status"],
            "path": output,
            "width": width,
            "height": height,
            "duration_s": round(duration, 2),
            "qc": meta["qc"],
            "narration": meta["narration"],
            "captions": plan.get("captions"),
        }

    # -------------------------------------------------------- media helpers
    def _overlays(self, segment: Dict[str, Any]) -> List[Dict[str, Any]]:
        overlays: List[Dict[str, Any]] = []
        rank = segment.get("rank")
        name = _as_text(segment.get("_candidate_name") or
                        (segment.get("title") or "").split(" ", 1)[-1], 60)
        if rank:
            overlays.append({"text": f"#{rank}", "x": 70, "y": 240,
                             "size": 130, "color": "white"})
            overlays.append({"text": name, "x": 70, "y": 420,
                             "size": 64, "color": "white"})
        elif segment.get("kind") in ("hook", "intro", "conclusion", "cta"):
            overlays.append({
                "text": _as_text(segment.get("title"), 50),
                "x": 70, "y": 260, "size": 72, "color": "white"})
        fact = next((f for f in segment.get("facts") or []
                     if f.get("label") == "evidence_supported"), None)
        if fact:
            overlays.append({
                "text": _as_text(fact.get("text"), 110),
                "x": 70, "y": 540, "size": 34, "color": "#F2D675"})
        return overlays

    def _synthesize(self, work_dir: str, index: int, text: str
                    ) -> Tuple[Optional[str], float, Optional[str]]:
        """Synthesize one narration line with the Windows SAPI voice.

        Returns (path, measured_seconds, error). A failure is reported, never
        silently replaced by a fake audio file.
        """
        out_path = os.path.join(work_dir, f"voice-{index:03d}.wav")
        text_path = os.path.join(work_dir, f"voice-{index:03d}.txt")
        script_path = os.path.join(work_dir, "sapi.ps1")
        try:
            with open(text_path, "w", encoding="utf-8") as handle:
                handle.write(text)
            if not os.path.isfile(script_path):
                with open(script_path, "w", encoding="utf-8") as handle:
                    handle.write(
                        "param([string]$TextPath,[string]$OutPath)\n"
                        "Add-Type -AssemblyName System.Speech\n"
                        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
                        "try { $s.SelectVoice('Microsoft Zira Desktop') } catch { }\n"
                        "$s.SetOutputToWaveFile($OutPath)\n"
                        "$s.Speak([IO.File]::ReadAllText($TextPath))\n"
                        "$s.Dispose()\n")
            # The packaged engine runs with a deliberately stripped PATH (no
            # developer tools). PowerShell is a Windows system component, so
            # resolve its real location instead of relying on PATH.
            powershell = os.path.join(
                os.environ.get("SystemRoot", r"C:\Windows"),
                "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
            if not os.path.isfile(powershell):
                powershell = "powershell"
            completed = subprocess.run(
                [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", script_path, "-TextPath", text_path,
                 "-OutPath", out_path],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=180)
            if (completed.returncode != 0 or not os.path.isfile(out_path)
                    or os.path.getsize(out_path) < 1000):
                detail = (completed.stderr or "").strip()[-300:]
                return None, 0.0, detail or "SAPI produced no audio"
            duration = float(self._ffmpeg.probe(out_path).get("duration_s") or 0)
            return out_path, duration, None
        except Exception as exc:  # noqa: BLE001 - narration is best effort
            LOGGER.warning("Narration synthesis failed: %s", exc)
            return None, 0.0, str(exc)

    def _concat_audio(self, work_dir: str,
                      files: List[str]) -> Optional[str]:
        if not files:
            return None
        list_path = os.path.join(work_dir, "narration.txt")
        with open(list_path, "w", encoding="utf-8") as handle:
            for path in files:
                safe = path.replace("\\", "/").replace("'", r"'\''")
                handle.write(f"file '{safe}'\n")
        output = os.path.join(work_dir, "narration.wav")
        completed = subprocess.run(
            [self._ffmpeg.ffmpeg_path(), "-hide_banner", "-loglevel", "error",
             "-f", "concat", "-safe", "0", "-i", list_path,
             "-c", "copy", "-y", output],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=600)
        if completed.returncode != 0 or not os.path.isfile(output):
            LOGGER.warning("Narration concat failed: %s",
                           (completed.stderr or "")[-400:])
            return None
        return output

    def _replace_audio(self, video: str, audio: str) -> Optional[str]:
        temp = video + ".mux.mp4"
        completed = subprocess.run(
            [self._ffmpeg.ffmpeg_path(), "-hide_banner", "-loglevel", "error",
             "-i", video, "-i", audio, "-map", "0:v:0", "-map", "1:a:0",
             "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
             "-movflags", "+faststart", "-y", temp],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=900)
        if completed.returncode != 0 or not os.path.isfile(temp):
            LOGGER.warning("Narration mux failed: %s",
                           (completed.stderr or "")[-400:])
            return None
        os.replace(temp, video)
        return video

    def _landscape(self, video: str, work_dir: str) -> str:
        temp = os.path.join(work_dir, "landscape.mp4")
        filter_graph = (
            "[0:v]scale=1920:1080:force_original_aspect_ratio=increase,"
            "crop=1920:1080,gblur=sigma=26[bg];"
            "[0:v]scale=-2:1080[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2[out]")
        command = [self._ffmpeg.ffmpeg_path(), "-hide_banner", "-loglevel",
                   "error", "-i", video, "-filter_complex", filter_graph,
                   "-map", "[out]", "-map", "0:a?",
                   *self._ffmpeg.video_encoder_args(crf=20), "-c:a", "aac",
                   "-b:a", "192k", "-movflags", "+faststart", "-y", temp]
        completed = subprocess.run(command, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace",
                                   timeout=1800)
        if completed.returncode != 0 or not os.path.isfile(temp):
            raise EngineError(
                "Landscape delivery failed: " +
                (completed.stderr or "")[-400:], code="RENDER_FAILED")
        os.replace(temp, video)
        return video

    def _write_srt(self, segments: List[Dict[str, Any]], output: str
                   ) -> Optional[str]:
        """Write captions from the real narration text and measured timings."""
        cues: List[Tuple[float, float, str]] = []
        clock = 0.0
        for segment in segments:
            text = _as_text(segment.get("narration"), 4000)
            duration = float(segment.get("duration_s") or 0.0)
            if text:
                words = text.split()
                chunks, current = [], []
                for word in words:
                    current.append(word)
                    if len(" ".join(current)) >= 42:
                        chunks.append(" ".join(current))
                        current = []
                if current:
                    chunks.append(" ".join(current))
                if chunks:
                    per = duration / len(chunks)
                    for index, chunk in enumerate(chunks):
                        cues.append((clock + per * index,
                                     clock + per * (index + 1), chunk))
            clock += duration
        if not cues:
            return None
        path = os.path.splitext(output)[0] + ".srt"
        lines = []
        for index, (start, end, text) in enumerate(cues, 1):
            lines.append(str(index))
            lines.append(f"{_srt_time(start)} --> {_srt_time(max(end, start + 0.4))}")
            lines.append(text)
            lines.append("")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
        return path

    def _write_render_meta(self, project_id: str, meta: Dict[str, Any],
                           render_id: str) -> None:
        out_dir = paths.safe_join(self._storage.data_root, "output", project_id)
        paths.ensure_dir(out_dir)
        path = os.path.join(out_dir, f"{render_id}.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, path)


def _srt_time(seconds: float) -> str:
    whole = max(0, int(round(seconds)))
    return f"{whole // 3600:02d}:{(whole % 3600) // 60:02d}:{whole % 60:02d},000"
