"""Canonical per-project research store (Milestone A2 + C).

One file per project, one schema. Milestone C adds the fields the research
engine needs (provenance, retrieval and rights state, evidence verification,
search history, reports) without creating a second database: everything still
lives in `projects/<id>/research.json` and is written atomically.

Schema 2 kinds:
```
topics     [{id, title, summary, status, query, provider, ...}]
notes      [{id, topic_id, text, ...}]
sources    [{id, topic_id, url, canonical_url, title, publisher, author,
             source_type, published_at, retrieved_at, provider, description,
             language, rights_status, rights_basis, rights_source,
             credibility, review_status, retrieval_status, retrieved_text,
             provenance[], metadata{}, ...}]
evidence   [{id, claim, source_ids[], quote, location, verification,
             confidence, conflicts[], reviewer_notes, origin, ...}]
ideas      [{id, title, angle, rationale, source_ids[], evidence_ids[],
             missing_info, completeness, origin, ...}]
narratives [{id, topic_id, title, outline, ...}]
searches   [{id, query, capability, provider(s), status, results[], errors[]}]
reports    [{id, title, sections{}, source_ids[], evidence_ids[], status}]
```

Migration is additive and never rewrites a user value: an older record gains
missing defaults (UNKNOWN rights, pending review, not_fetched) and keeps every
field it already had. The original URL is never replaced by a canonical one.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import InvalidParamsError, NotFoundError
from services import net_guard

LOGGER = logging.getLogger("engine.research")

RESEARCH_SCHEMA_VERSION = 2

RESEARCH_KINDS = ("topics", "notes", "sources", "evidence", "ideas",
                  "narratives", "searches", "reports")

TOPIC_STATUSES = ("open", "researching", "ready", "dropped")

SOURCE_TYPES = ("article", "news", "video", "page", "document", "social",
                "other")

RIGHTS_STATUSES = ("USER_OWNED", "LICENSED", "PUBLIC_DOMAIN",
                   "PERMISSION_REQUIRED", "RESTRICTED", "UNKNOWN")

RETRIEVAL_STATUSES = ("not_fetched", "fetched", "failed", "blocked",
                      "unsupported")

REVIEW_STATUSES = ("pending", "approved", "rejected")

VERIFICATION_STATES = ("UNVERIFIED", "SUPPORTED", "CORROBORATED", "CONFLICTED",
                       "OUTDATED", "REJECTED")

CONFIDENCE_LEVELS = ("low", "medium", "high")

SEARCH_STATUSES = ("running", "completed", "partial", "failed", "cancelled")

REPORT_STATUSES = ("draft", "approved")

#: Free-text / structured fields each kind accepts. Unknown keys are refused
#: rather than silently stored, so a typo cannot masquerade as data.
_FIELDS = {
    "topics": ("title", "summary", "status", "query", "provider", "search_id"),
    "notes": ("topic_id", "text", "source_id", "evidence_id"),
    "sources": ("topic_id", "url", "canonical_url", "title", "publisher",
                "author", "source_type", "published_at", "retrieved_at",
                "provider", "description", "language", "licence",
                "rights_status", "rights_basis", "rights_source",
                "credibility", "review_status", "retrieval_status",
                "http_status", "content_type", "retrieved_text",
                "retrieved_chars", "retrieval_error", "query", "search_id",
                "provenance", "metadata", "notes"),
    "evidence": ("topic_id", "claim", "source_ids", "quote", "location",
                 "source_published_at", "verification", "confidence",
                 "conflicts", "reviewer_notes", "origin", "extracted_from",
                 "quote_verified"),
    "ideas": ("topic_id", "title", "angle", "rationale", "source_ids",
              "evidence_ids", "narrative", "missing_info", "completeness",
              "origin"),
    "narratives": ("topic_id", "title", "outline"),
    "searches": ("topic_id", "query", "capability", "provider", "providers",
                 "status", "result_count", "results", "errors",
                 "started_at", "finished_at", "job_id"),
    "reports": ("topic_id", "title", "status", "generated_by", "sections",
                "source_ids", "evidence_ids", "warnings", "approved_at"),
}

_LIST_FIELDS = {
    "source_ids", "evidence_ids", "providers", "results", "errors",
    "conflicts", "warnings",
}
_DICT_FIELDS = {"metadata", "sections"}
_BOOL_FIELDS = {"quote_verified"}
_INT_FIELDS = {"http_status", "retrieved_chars", "result_count"}
_MAX_FIELD = 4000
_MAX_TEXT = 40_000
_MAX_STRUCTURED = 200_000


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_id(kind: str) -> str:
    prefix = {"topics": "t", "notes": "n", "sources": "s", "evidence": "e",
              "ideas": "i", "narratives": "nr", "searches": "q",
              "reports": "rp"}[kind]
    return f"{prefix}-{secrets.token_hex(4)}"


def _collapse(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _as_string(value: Any, limit: int = _MAX_FIELD) -> str:
    if isinstance(value, (dict, list)):
        raise InvalidParamsError("Expected text, got a structure")
    return str(value)[:limit]


class ResearchService:
    """Topics, notes, sources, evidence, ideas, reports per project."""

    def __init__(self, storage_service, projects_service):
        self._storage = storage_service
        self._projects = projects_service

    # ------------------------------------------------------------------ paths
    @property
    def projects_dir(self) -> str:
        return os.path.join(self._storage.data_root, "projects")

    def _project_dir(self, project_id: str) -> str:
        if not paths.valid_project_id(project_id):
            raise InvalidParamsError("Invalid project id")
        directory = paths.safe_join(self.projects_dir, project_id)
        if not os.path.isdir(directory):
            raise NotFoundError(f"Project not found: {project_id}")
        return directory

    def _path(self, project_id: str) -> str:
        return os.path.join(self._project_dir(project_id), "research.json")

    # -------------------------------------------------------------- migration
    @staticmethod
    def _upgrade_record(kind: str, record: Dict[str, Any]) -> bool:
        changed = False
        if kind == "sources":
            defaults = {"rights_status": "UNKNOWN", "review_status": "pending",
                        "retrieval_status": "not_fetched",
                        "source_type": "other", "provenance": []}
        elif kind == "evidence":
            defaults = {"verification": "UNVERIFIED", "confidence": "low",
                        "source_ids": [], "conflicts": [],
                        "quote_verified": False, "origin": "user"}
        elif kind == "ideas":
            defaults = {"source_ids": [], "evidence_ids": [], "origin": "user"}
        elif kind == "searches":
            defaults = {"results": [], "errors": [], "status": "completed"}
        elif kind == "reports":
            defaults = {"sections": {}, "source_ids": [], "evidence_ids": [],
                        "warnings": [], "status": "draft"}
        else:
            defaults = {}
        for key, value in defaults.items():
            if key not in record:
                record[key] = value
                changed = True
        return changed

    def _upgrade(self, document: Dict[str, Any]) -> bool:
        changed = False
        if document.get("schema_version") != RESEARCH_SCHEMA_VERSION:
            changed = True
        for kind in RESEARCH_KINDS:
            if not isinstance(document.get(kind), list):
                document[kind] = []
                changed = True
            for record in document[kind]:
                if isinstance(record, dict):
                    changed = self._upgrade_record(kind, record) or changed
        document["schema_version"] = RESEARCH_SCHEMA_VERSION
        return changed

    def _load(self, project_id: str) -> Dict[str, Any]:
        path = self._path(project_id)
        document: Dict[str, Any] = {}
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    document = json.load(handle)
            except (OSError, json.JSONDecodeError):
                LOGGER.exception("research.json unreadable for %s", project_id)
                document = {}
        if not isinstance(document, dict):
            document = {}
        self._upgrade(document)
        return document

    def _save(self, project_id: str, document: Dict[str, Any]) -> None:
        document["schema_version"] = RESEARCH_SCHEMA_VERSION
        document["updated_at"] = _now_iso()
        path = self._path(project_id)
        directory = os.path.dirname(path)
        fd, tmp_path = tempfile.mkstemp(dir=directory, suffix=".json.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(document, handle, indent=2, ensure_ascii=False)
            from core.fs import atomic_replace
            atomic_replace(tmp_path, path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def migrate_all(self) -> Dict[str, Any]:
        """Persist additive schema upgrades for every readable project."""
        migrated: List[str] = []
        if not os.path.isdir(self.projects_dir):
            return {"migrated": migrated}
        for name in sorted(os.listdir(self.projects_dir)):
            if not paths.valid_project_id(name):
                continue
            path = os.path.join(self.projects_dir, name, "research.json")
            if not os.path.isfile(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    document = json.load(handle)
                if not isinstance(document, dict):
                    continue
                needs = document.get("schema_version") != RESEARCH_SCHEMA_VERSION
                changed = self._upgrade(document)
                if needs or changed:
                    self._save(name, document)
                    migrated.append(name)
            except Exception:
                LOGGER.exception("Research migration failed for %s", name)
        return {"migrated": migrated}

    # ------------------------------------------------------------------ reads
    def get(self, project_id: str) -> Dict[str, Any]:
        document = self._load(project_id)
        document["project_id"] = project_id
        document["counts"] = {kind: len(document[kind]) for kind in RESEARCH_KINDS}
        document["schema_version"] = RESEARCH_SCHEMA_VERSION
        return document

    # ------------------------------------------------------------- validation
    @staticmethod
    def _validate_url(url: str) -> str:
        text = str(url or "").strip()
        if not text:
            raise InvalidParamsError("A source needs a URL")
        try:
            net_guard.validate_url(text)
        except net_guard.UrlError as exc:
            raise InvalidParamsError(str(exc)) from exc
        return text[:net_guard.MAX_URL_LENGTH]

    @staticmethod
    def _clean(kind: str, payload: Dict[str, Any], *,
               partial: bool = False) -> Dict[str, Any]:
        """Validate a write. `partial` is an update: omitted fields keep their
        stored value and must not be reset to a default."""
        if not isinstance(payload, dict):
            raise InvalidParamsError("payload must be an object")
        allowed = set(_FIELDS[kind])
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise InvalidParamsError(
                f"Cannot set field(s) {', '.join(unknown)} on {kind}")
        cleaned: Dict[str, Any] = {}
        for key, value in payload.items():
            if value is None:
                continue
            if key == "provenance":
                # Milestone A2 stored this as free text; keep accepting that
                # and never rewrite an existing value.
                if isinstance(value, list):
                    encoded = json.dumps(value, ensure_ascii=False)
                    if len(encoded) > _MAX_STRUCTURED:
                        raise InvalidParamsError(
                            f"{kind}.{key} is too large")
                    cleaned[key] = value
                else:
                    cleaned[key] = _as_string(value)
            elif key in _LIST_FIELDS:
                if not isinstance(value, list):
                    raise InvalidParamsError(f"{kind}.{key} must be a list")
                if len(value) > 100:
                    raise InvalidParamsError(f"{kind}.{key} has too many items")
                encoded = json.dumps(value, ensure_ascii=False)
                if len(encoded) > _MAX_STRUCTURED:
                    raise InvalidParamsError(f"{kind}.{key} is too large")
                cleaned[key] = value
            elif key in _DICT_FIELDS:
                if not isinstance(value, dict):
                    raise InvalidParamsError(f"{kind}.{key} must be an object")
                encoded = json.dumps(value, ensure_ascii=False)
                if len(encoded) > _MAX_STRUCTURED:
                    raise InvalidParamsError(f"{kind}.{key} is too large")
                if len(value) > 200:
                    raise InvalidParamsError(f"{kind}.{key} has too many keys")
                cleaned[key] = value
            elif key in _BOOL_FIELDS:
                cleaned[key] = bool(value)
            elif key in _INT_FIELDS:
                try:
                    cleaned[key] = int(value)
                except (TypeError, ValueError) as exc:
                    raise InvalidParamsError(
                        f"{kind}.{key} must be a number") from exc
            elif key == "retrieved_text":
                cleaned[key] = _as_string(value, _MAX_TEXT)
            else:
                cleaned[key] = _as_string(value)

        if kind == "topics":
            if "title" in cleaned or not partial:
                title = str(cleaned.get("title") or "").strip()
                if not title:
                    raise InvalidParamsError("a topic needs a title")
                cleaned["title"] = title[:300]
            if "status" in cleaned:
                status = str(cleaned.get("status"))
                if status not in TOPIC_STATUSES:
                    raise InvalidParamsError(
                        f"topic status must be one of {list(TOPIC_STATUSES)}")
                cleaned["status"] = status
            elif not partial:
                cleaned["status"] = "open"
        if kind == "notes" and ("text" in cleaned or not partial):
            if not str(cleaned.get("text") or "").strip():
                raise InvalidParamsError("a note needs text")
        if kind == "sources":
            if "url" in cleaned:
                cleaned["url"] = ResearchService._validate_url(cleaned["url"])
            rights = cleaned.get("rights_status")
            if rights is not None:
                rights = str(rights).upper()
                if rights not in RIGHTS_STATUSES:
                    raise InvalidParamsError(
                        f"rights_status must be one of {list(RIGHTS_STATUSES)}")
                cleaned["rights_status"] = rights
            elif not partial:
                cleaned["rights_status"] = "UNKNOWN"
            source_type = cleaned.get("source_type")
            if source_type is not None:
                source_type = str(source_type).lower()
                if source_type not in SOURCE_TYPES:
                    raise InvalidParamsError(
                        f"source_type must be one of {list(SOURCE_TYPES)}")
                cleaned["source_type"] = source_type
            elif not partial:
                cleaned["source_type"] = "other"
            review = cleaned.get("review_status")
            if review is not None:
                review = str(review).lower()
                if review not in REVIEW_STATUSES:
                    raise InvalidParamsError(
                        f"review_status must be one of {list(REVIEW_STATUSES)}")
                cleaned["review_status"] = review
            elif not partial:
                cleaned["review_status"] = "pending"
            retrieval = cleaned.get("retrieval_status")
            if retrieval is not None:
                retrieval = str(retrieval).lower()
                if retrieval not in RETRIEVAL_STATUSES:
                    raise InvalidParamsError(
                        f"retrieval_status must be one of "
                        f"{list(RETRIEVAL_STATUSES)}")
                cleaned["retrieval_status"] = retrieval
            elif not partial:
                cleaned["retrieval_status"] = "not_fetched"
        if kind == "evidence":
            if "claim" in cleaned or not partial:
                claim = str(cleaned.get("claim") or "").strip()
                if not claim:
                    raise InvalidParamsError("a claim needs text")
                cleaned["claim"] = claim[:2000]
            verification = cleaned.get("verification")
            if verification is not None:
                verification = str(verification).upper()
                if verification not in VERIFICATION_STATES:
                    raise InvalidParamsError(
                        f"verification must be one of "
                        f"{list(VERIFICATION_STATES)}")
                cleaned["verification"] = verification
            elif not partial:
                cleaned["verification"] = "UNVERIFIED"
            confidence = cleaned.get("confidence")
            if confidence is not None:
                confidence = str(confidence).lower()
                if confidence not in CONFIDENCE_LEVELS:
                    raise InvalidParamsError(
                        f"confidence must be one of "
                        f"{list(CONFIDENCE_LEVELS)}")
                cleaned["confidence"] = confidence
            elif not partial:
                cleaned["confidence"] = "low"
        if kind == "ideas" and ("title" in cleaned or not partial):
            title = str(cleaned.get("title") or "").strip()
            if not title:
                raise InvalidParamsError("an idea needs a title")
            cleaned["title"] = title[:300]
        if kind == "searches":
            status = cleaned.get("status")
            if status is not None:
                status = str(status)
                if status not in SEARCH_STATUSES:
                    raise InvalidParamsError(
                        f"search status must be one of {list(SEARCH_STATUSES)}")
                cleaned["status"] = status
            elif not partial:
                cleaned["status"] = "completed"
        if kind == "reports":
            status = cleaned.get("status")
            if status is not None:
                status = str(status)
                if status not in REPORT_STATUSES:
                    raise InvalidParamsError(
                        "report status must be draft|approved")
                cleaned["status"] = status
            elif not partial:
                cleaned["status"] = "draft"
            if "title" in cleaned or not partial:
                title = str(cleaned.get("title") or "").strip()
                if not title:
                    raise InvalidParamsError("a report needs a title")
                cleaned["title"] = title[:300]
        return cleaned

    # ------------------------------------------------------------- relations
    @staticmethod
    def _existing_ids(document: Dict[str, Any], kind: str) -> set:
        return {str(r.get("id")) for r in document.get(kind) or []
                if isinstance(r, dict)}

    def _check_relations(self, project_id: str, kind: str,
                         cleaned: Dict[str, Any],
                         document: Optional[Dict[str, Any]] = None
                         ) -> Dict[str, Any]:
        document = document if document is not None else self._load(project_id)
        topic_id = cleaned.get("topic_id")
        if topic_id:
            if str(topic_id) not in self._existing_ids(document, "topics"):
                raise InvalidParamsError(f"Unknown topic: {topic_id}")
        source_ids = [str(s) for s in (cleaned.get("source_ids") or [])]
        if source_ids:
            known = self._existing_ids(document, "sources")
            missing = [s for s in source_ids if s not in known]
            if missing:
                raise InvalidParamsError(
                    f"Evidence references unknown source(s): {', '.join(missing)}")
        evidence_ids = [str(e) for e in (cleaned.get("evidence_ids") or [])]
        if evidence_ids:
            known = self._existing_ids(document, "evidence")
            missing = [e for e in evidence_ids if e not in known]
            if missing:
                raise InvalidParamsError(
                    f"Idea references unknown evidence: {', '.join(missing)}")
        return cleaned

    def _quote_verified(self, document: Dict[str, Any],
                        cleaned: Dict[str, Any]) -> bool:
        """A quote is verified only when it appears verbatim in a fetched source.

        No source text means the quote cannot be verified — it is stored as
        the user's assertion (`quote_verified: false`), never as a quotation
        the engine claims to have found.
        """
        quote = _collapse(str(cleaned.get("quote") or ""))
        if not quote:
            return False
        for source_id in cleaned.get("source_ids") or []:
            for source in document.get("sources") or []:
                if str(source.get("id")) != str(source_id):
                    continue
                text = _collapse(str(source.get("retrieved_text") or ""))
                if text and quote.lower() in text.lower():
                    return True
        return False

    # ----------------------------------------------------------------- writes
    def add(self, project_id: str, kind: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if kind not in RESEARCH_KINDS:
            raise InvalidParamsError(f"kind must be one of {list(RESEARCH_KINDS)}")
        cleaned = self._clean(kind, payload)
        document = self._load(project_id)
        cleaned = self._check_relations(project_id, kind, cleaned, document)
        if kind == "evidence":
            cleaned["quote_verified"] = self._quote_verified(document, cleaned)
        timestamp = _now_iso()
        record = {"id": _new_id(kind), **cleaned,
                  "created_at": timestamp, "updated_at": timestamp}
        document[kind].append(record)
        self._save(project_id, document)
        return record

    def add_source(self, project_id: str, payload: Dict[str, Any],
                   *, dedupe: bool = True) -> Dict[str, Any]:
        """Add a source, folding an equivalent URL into the existing record.

        Provenance is merged (never dropped) and the existing record's original
        URL is preserved.
        """
        cleaned = self._clean("sources", payload)
        if not cleaned.get("url"):
            raise InvalidParamsError("a source needs a URL")
        document = self._load(project_id)
        cleaned = self._check_relations(project_id, "sources", cleaned, document)
        if dedupe:
            key = net_guard.normalize_url_for_dedupe(cleaned["url"])
            for source in document["sources"]:
                existing_url = str(source.get("url") or "")
                if not existing_url:
                    continue
                try:
                    existing_key = net_guard.normalize_url_for_dedupe(existing_url)
                except Exception:
                    continue
                if existing_key == key:
                    raw_provenance = source.get("provenance")
                    if isinstance(raw_provenance, list):
                        provenance = list(raw_provenance)
                    elif raw_provenance:
                        # Milestone A2 free-text provenance is preserved.
                        provenance = [{"via": str(raw_provenance)[:200]}]
                    else:
                        provenance = []
                    entry = {
                        "via": cleaned.get("provider") or "manual",
                        "query": cleaned.get("query"),
                        "search_id": cleaned.get("search_id"),
                        "retrieved_at": cleaned.get("retrieved_at"),
                        "at": _now_iso(),
                    }
                    if entry not in provenance:
                        provenance.append(entry)
                    source["provenance"] = provenance[-50:]
                    # Fill only empty fields; never overwrite the user's work.
                    for field in ("title", "publisher", "author", "published_at",
                                  "description", "source_type", "licence"):
                        if not source.get(field) and cleaned.get(field):
                            source[field] = cleaned[field]
                    source["updated_at"] = _now_iso()
                    self._save(project_id, document)
                    return {**source, "deduplicated": True}
        timestamp = _now_iso()
        record = {"id": _new_id("sources"), **cleaned,
                  "created_at": timestamp, "updated_at": timestamp}
        if cleaned.get("provider") or cleaned.get("query"):
            record["provenance"] = [{
                "via": cleaned.get("provider") or "manual",
                "query": cleaned.get("query"),
                "search_id": cleaned.get("search_id"),
                "retrieved_at": cleaned.get("retrieved_at"),
                "at": timestamp,
            }]
        document["sources"].append(record)
        self._save(project_id, document)
        return record

    def update(self, project_id: str, kind: str, item_id: str,
               payload: Dict[str, Any]) -> Dict[str, Any]:
        if kind not in RESEARCH_KINDS:
            raise InvalidParamsError(f"kind must be one of {list(RESEARCH_KINDS)}")
        cleaned = self._clean(kind, payload, partial=True)
        document = self._load(project_id)
        cleaned = self._check_relations(project_id, kind, cleaned, document)
        for record in document[kind]:
            if record.get("id") == item_id:
                record.update(cleaned)
                if kind == "evidence":
                    record["quote_verified"] = self._quote_verified(
                        document, record)
                if kind == "sources" and cleaned.get("url"):
                    # The user edited the URL: its canonical guess is stale.
                    record["canonical_url"] = None
                record["updated_at"] = _now_iso()
                self._save(project_id, document)
                return record
        raise NotFoundError(f"Unknown {kind} item: {item_id}")

    def delete(self, project_id: str, kind: str, item_id: str) -> Dict[str, Any]:
        if kind not in RESEARCH_KINDS:
            raise InvalidParamsError(f"kind must be one of {list(RESEARCH_KINDS)}")
        document = self._load(project_id)
        before = len(document[kind])
        document[kind] = [r for r in document[kind] if r.get("id") != item_id]
        if len(document[kind]) == before:
            raise NotFoundError(f"Unknown {kind} item: {item_id}")
        if kind == "topics":
            # Child records keep their text but lose the dangling link.
            for other in ("notes", "sources", "evidence", "ideas",
                          "narratives", "reports"):
                for record in document[other]:
                    if record.get("topic_id") == item_id:
                        record["topic_id"] = None
        if kind == "sources":
            for record in document["evidence"]:
                ids = [s for s in (record.get("source_ids") or [])
                       if str(s) != item_id]
                record["source_ids"] = ids
                record["quote_verified"] = self._quote_verified(document, record)
        self._save(project_id, document)
        return {"project_id": project_id, "kind": kind, "id": item_id,
                "removed": True}

    def record_search(self, project_id: str, payload: Dict[str, Any]
                      ) -> Dict[str, Any]:
        return self.add(project_id, "searches", payload)

    def update_search(self, project_id: str, search_id: str,
                      payload: Dict[str, Any]) -> Dict[str, Any]:
        return self.update(project_id, "searches", search_id, payload)

    # ------------------------------------------------------------------ stats
    def summary(self, project_id: str) -> Dict[str, int]:
        try:
            document = self._load(project_id)
        except Exception:
            return {kind: 0 for kind in RESEARCH_KINDS}
        return {kind: len(document[kind]) for kind in RESEARCH_KINDS}

    def topics(self, project_id: str) -> List[Dict[str, Any]]:
        return self._load(project_id)["topics"]
