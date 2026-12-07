"""One authoritative review-decision store per project (Milestone A2).

Before this service there were two review records that could disagree:

* `projects/hub_reviews.json` - keyed by *render* id, written by the Video
  Review hub (`reviewhub.decide`).
* `edit.json["review"]` - the editor/project-level verdict written by
  `review.decide`.

Both are projections of the same human decision, so they drifted whenever only
one of them was written. This service owns the decision; everything else reads
it:

* `projects/<id>/reviews.json` holds one record per reviewable item, keyed by
  `clip:<render_id>` or `project:<project_id>` (asset-level decisions use
  `asset:<asset_id>` when they arrive in a later milestone).
* The editor's review block and the hub status are *derived* from this store,
  and the legacy stores are migrated into it once, idempotently, without
  deleting what was there.

Design rules:
- A decision is recorded with reviewer, timestamp and note, and appends to a
  revision history. Nothing is silently overwritten: the previous status is in
  the history entry.
- `pending` is a real state (it used to be `not_reviewed`/`ready_review`), so a
  reset is recorded exactly like an approval.
- A caller may pass `expected_revision` to make a decision conditional on the
  revision it saw; a stale decision raises `REVIEW_CONFLICT` instead of
  overwriting a newer one. This is what prevents contradictory decisions from
  two windows.
- Migration is idempotent: a target that already has a canonical record is
  never re-created, and the legacy files are renamed (not deleted) only after
  every entry was migrated or preserved as an orphan.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError, NotFoundError

LOGGER = logging.getLogger("engine.reviews")

REVIEW_SCHEMA_VERSION = 1

#: The canonical vocabulary. `needs_revision` replaces the old `sent_back`
#: and `pending` replaces `not_reviewed` / `ready_review`.
REVIEW_STATUSES = ("pending", "approved", "rejected", "needs_revision")

#: Accept the old words from existing clients/tests and normalise them.
DECISION_ALIASES = {
    "sent_back": "needs_revision",
    "not_reviewed": "pending",
    "ready_review": "pending",
    "pending": "pending",
    "needs_revision": "needs_revision",
    "approved": "approved",
    "rejected": "rejected",
}

#: Canonical -> the legacy spelling the editor/UI still reads.
LEGACY_STATUS = {
    "pending": "not_reviewed",
    "needs_revision": "sent_back",
    "approved": "approved",
    "rejected": "rejected",
}

TARGET_KINDS = ("project", "clip", "asset")

_HUB_LEGACY_FILE = "hub_reviews.json"
_HUB_MIGRATED_FILE = "hub_reviews.migrated.json"
_ORPHANS_FILE = "review_orphans.json"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def normalize_decision(decision: Any) -> str:
    value = str(decision or "").strip().lower()
    if value not in DECISION_ALIASES:
        raise InvalidParamsError(
            f"decision must be one of {list(REVIEW_STATUSES)}")
    return DECISION_ALIASES[value]


def item_key(kind: str, target_id: str) -> str:
    return f"{kind}:{target_id}"


def _write_json(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
        from core.fs import atomic_replace
        atomic_replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        LOGGER.warning("Could not read %s: %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


class ReviewService:
    """Canonical review decisions, stored per project."""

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
        return os.path.join(self._project_dir(project_id), "reviews.json")

    # ------------------------------------------------------------------ io
    def _load(self, project_id: str) -> Dict[str, Any]:
        document = _read_json(self._path(project_id)) or {}
        if not isinstance(document.get("items"), dict):
            document = {"schema_version": REVIEW_SCHEMA_VERSION,
                        "items": {}, "migrations": document.get("migrations") or {}}
        document.setdefault("schema_version", REVIEW_SCHEMA_VERSION)
        document.setdefault("migrations", {})
        return document

    def _save(self, project_id: str, document: Dict[str, Any]) -> None:
        document["schema_version"] = REVIEW_SCHEMA_VERSION
        document["updated_at"] = now_iso()
        _write_json(self._path(project_id), document)

    # -------------------------------------------------------------- decisions
    def decide(self, project_id: str, kind: str, target_id: str,
               decision: str, reviewer: str, note: str = "",
               expected_revision: Optional[int] = None,
               source: str = "user") -> Dict[str, Any]:
        """Record one decision on one item and return its canonical record.

        Repeating the current decision with the same note is a no-op (the hub
        has always been idempotent under a double click); any different
        decision appends a revision.
        """
        if kind not in TARGET_KINDS:
            raise InvalidParamsError(f"kind must be one of {list(TARGET_KINDS)}")
        status = normalize_decision(decision)
        reviewer = str(reviewer or "").strip()
        if not reviewer:
            raise InvalidParamsError("reviewer is required for a review decision")
        if not str(target_id or "").strip():
            raise InvalidParamsError("target_id is required")
        note = str(note or "")[:1000]

        document = self._load(project_id)
        key = item_key(kind, target_id)
        record = document["items"].get(key)
        if record is not None and expected_revision is not None:
            if int(record.get("revision") or 0) != int(expected_revision):
                raise EngineError(
                    "This review was changed by another decision; reload before "
                    "deciding again.",
                    code="REVIEW_CONFLICT",
                    details={"expected": int(expected_revision),
                             "actual": int(record.get("revision") or 0)},
                )
        if record is not None and record.get("status") == status \
                and str(record.get("note") or "") == note \
                and str(record.get("decided_by") or "") == reviewer:
            return record

        previous_status = (record or {}).get("status")
        revision = int((record or {}).get("revision") or 0) + 1
        timestamp = now_iso()
        entry = {
            "status": status,
            "previous_status": previous_status,
            "reviewer": reviewer,
            "at": timestamp,
            "note": note,
            "revision": revision,
            "source": source,
        }
        history: List[Dict[str, Any]] = list((record or {}).get("history") or [])
        history.append(entry)
        new_record = {
            "item_id": key,
            "kind": kind,
            "target_id": target_id,
            "project_id": project_id,
            "status": status,
            "decided_by": reviewer,
            "decided_at": timestamp,
            "note": note,
            "revision": revision,
            "created_at": (record or {}).get("created_at") or timestamp,
            "updated_at": timestamp,
            "history": history,
        }
        # Keep the earliest decision visible without scanning history.
        if record is None:
            new_record["first_decided_by"] = reviewer
            new_record["first_decided_at"] = timestamp
        else:
            new_record["first_decided_by"] = record.get("first_decided_by")
            new_record["first_decided_at"] = record.get("first_decided_at")
        document["items"][key] = new_record
        document.setdefault("migrations", {})[f"{key}:source"] = source
        self._save(project_id, document)
        LOGGER.info("Review %s on %s/%s -> %s (rev %s)",
                    project_id, kind, target_id, status, revision)
        return new_record

    def get(self, project_id: str, kind: str, target_id: str) -> Optional[Dict[str, Any]]:
        return self._load(project_id)["items"].get(item_key(kind, target_id))

    def status(self, project_id: str, kind: str, target_id: str) -> str:
        record = self.get(project_id, kind, target_id)
        return str(record.get("status")) if record else "pending"

    def project_record(self, project_id: str) -> Optional[Dict[str, Any]]:
        return self.get(project_id, "project", project_id)

    def list_for_project(self, project_id: str) -> Dict[str, Any]:
        document = self._load(project_id)
        records = sorted(document["items"].values(),
                         key=lambda item: item.get("updated_at") or "",
                         reverse=True)
        return {"project_id": project_id, "items": records,
                "counts": self.counts(records)}

    @staticmethod
    def counts(records: Iterable[Dict[str, Any]]) -> Dict[str, int]:
        counts = {status: 0 for status in REVIEW_STATUSES}
        total = 0
        for record in records:
            status = str(record.get("status") or "pending")
            counts[status] = counts.get(status, 0) + 1
            total += 1
        counts["total"] = total
        return counts

    def summary(self, project_id: str) -> Dict[str, int]:
        return self.counts(self._load(project_id)["items"].values())

    def all_summaries(self) -> Dict[str, Dict[str, int]]:
        summaries: Dict[str, Dict[str, int]] = {}
        if not os.path.isdir(self.projects_dir):
            return summaries
        for entry in sorted(os.listdir(self.projects_dir)):
            if not os.path.isdir(os.path.join(self.projects_dir, entry)):
                continue
            if not paths.valid_project_id(entry):
                continue
            try:
                summaries[entry] = self.summary(entry)
            except Exception:  # a bad project must not break the dashboard
                LOGGER.exception("Review summary failed for %s", entry)
        return summaries

    def pending_items(self) -> List[Dict[str, Any]]:
        """Every pending/needs-revision decision across projects.

        Read-only view used by the dashboard. Items whose project folder no
        longer exists simply do not appear.
        """
        pending: List[Dict[str, Any]] = []
        if not os.path.isdir(self.projects_dir):
            return pending
        for entry in sorted(os.listdir(self.projects_dir)):
            if not os.path.isdir(os.path.join(self.projects_dir, entry)):
                continue
            if not paths.valid_project_id(entry):
                continue
            try:
                document = self._load(entry)
            except Exception:
                LOGGER.exception("Review list failed for %s", entry)
                continue
            for record in document["items"].values():
                if record.get("status") in ("pending", "needs_revision"):
                    pending.append(record)
        return pending

    # -------------------------------------------------------------- migration
    def migrate_project(self, project_id: str,
                        render_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        """Migrate the project's EDL review and any legacy hub decisions.

        Safe to run any number of times: an existing canonical record wins, and
        a project whose `migrations.edl` flag is set is skipped for the EDL
        part. The EDL block itself is never modified here - it stays readable
        for older builds and is re-projected on the next editor save.
        """
        directory = self._project_dir(project_id)
        document = self._load(project_id)
        migrations = document.setdefault("migrations", {})
        report = {"project_id": project_id, "edl": False, "hub": 0,
                  "skipped_existing": 0}
        changed = False

        if not migrations.get("edl"):
            review = self._edl_review(directory)
            legacy_status = str((review or {}).get("status") or "")
            key = item_key("project", project_id)
            if legacy_status in ("approved", "rejected", "sent_back", "not_reviewed"):
                if key not in document["items"] and legacy_status != "not_reviewed":
                    canonical = DECISION_ALIASES.get(legacy_status, "pending")
                    history = self._legacy_history(review, canonical)
                    document["items"][key] = self._migrated_record(
                        project_id, "project", project_id, canonical,
                        review, history)
                    report["edl"] = True
                    changed = True
                elif key in document["items"]:
                    report["skipped_existing"] += 1
            migrations["edl"] = True
            migrations["edl_migrated_at"] = now_iso()
            changed = True

        for render_id in sorted(set(render_ids or [])):
            key = item_key("clip", render_id)
            if key in document["items"]:
                continue
            legacy = self._legacy_hub_decisions().get(render_id)
            if not isinstance(legacy, dict):
                continue
            canonical = DECISION_ALIASES.get(
                str(legacy.get("status") or legacy.get("decision") or ""),
                "pending")
            history = [{
                "status": canonical, "previous_status": None,
                "reviewer": str(legacy.get("reviewer") or "user"),
                "at": str(legacy.get("at") or now_iso()),
                "note": str(legacy.get("note") or ""),
                "revision": 1, "source": "hub_legacy",
            }]
            document["items"][key] = self._migrated_record(
                project_id, "clip", render_id, canonical, legacy, history)
            report["hub"] += 1
            changed = True

        if changed:
            self._save(project_id, document)
        return report

    @staticmethod
    def _migrated_record(project_id: str, kind: str, target_id: str,
                         canonical: str, legacy: Dict[str, Any],
                         history: List[Dict[str, Any]]) -> Dict[str, Any]:
        reviewer = str(legacy.get("decided_by") or legacy.get("reviewer") or "legacy")
        timestamp = str(legacy.get("decided_at") or legacy.get("at") or now_iso())
        if history and history[-1].get("at") == timestamp and not history[-1].get("status"):
            history[-1]["status"] = canonical
        return {
            "item_id": item_key(kind, target_id),
            "kind": kind,
            "target_id": target_id,
            "project_id": project_id,
            "status": canonical,
            "decided_by": reviewer,
            "decided_at": timestamp,
            "note": str(legacy.get("note") or ""),
            "revision": len(history) or 1,
            "created_at": str(history[0].get("at")) if history else timestamp,
            "updated_at": timestamp,
            "first_decided_by": reviewer,
            "first_decided_at": timestamp,
            "migrated": True,
            "history": history,
        }

    @staticmethod
    def _legacy_history(review: Dict[str, Any], canonical: str) -> List[Dict[str, Any]]:
        history: List[Dict[str, Any]] = []
        for index, entry in enumerate(review.get("history") or [], start=1):
            if not isinstance(entry, dict):
                continue
            status = DECISION_ALIASES.get(str(entry.get("decision") or ""))
            if status is None:
                continue
            history.append({
                "status": status, "previous_status": None,
                "reviewer": str(entry.get("reviewer") or "legacy"),
                "at": str(entry.get("at") or ""),
                "note": str(entry.get("note") or ""),
                "revision": index, "source": "edl_legacy",
            })
        if not history:
            history.append({
                "status": canonical, "previous_status": None,
                "reviewer": "legacy",
                "at": str(review.get("decided_at") or now_iso()),
                "note": str(review.get("note") or ""),
                "revision": 1, "source": "edl_legacy",
            })
        else:
            history[-1]["status"] = canonical
        return history

    def _edl_review(self, directory: str) -> Dict[str, Any]:
        data = _read_json(os.path.join(directory, "edit.json")) or {}
        review = data.get("review")
        return review if isinstance(review, dict) else {}

    def _legacy_hub_path(self) -> str:
        return os.path.join(self.projects_dir, _HUB_LEGACY_FILE)

    def _legacy_hub_decisions(self) -> Dict[str, Any]:
        return _read_json(self._legacy_hub_path()) or {}

    def _orphan_path(self) -> str:
        return os.path.join(self.projects_dir, _ORPHANS_FILE)

    def migrate_all(self) -> Dict[str, Any]:
        """Migrate every project, then the global hub decisions file.

        Returns a report; never raises because one unreadable project must not
        block the engine from starting.
        """
        report: Dict[str, Any] = {"projects": [], "hub_migrated": 0,
                                  "orphans": 0, "skipped": 0,
                                  "legacy_hub_present": False}
        render_index = self._render_index()
        for entry in self._project_ids():
            try:
                result = self.migrate_project(
                    entry, render_ids=[rid for rid, pid in render_index.items()
                                       if pid == entry])
                report["projects"].append(result)
                report["hub_migrated"] += result["hub"]
                report["skipped"] += result["skipped_existing"]
            except Exception:
                LOGGER.exception("Review migration failed for %s", entry)

        legacy_path = self._legacy_hub_path()
        if os.path.isfile(legacy_path):
            report["legacy_hub_present"] = True
            decisions = self._legacy_hub_decisions()
            orphans: Dict[str, Any] = _read_json(self._orphan_path()) or {}
            for render_id, legacy in decisions.items():
                project_id = render_index.get(render_id)
                if not project_id:
                    # Never discard a decision we cannot place: keep it, say so.
                    orphans[render_id] = legacy
                    report["orphans"] += 1
                    continue
                try:
                    document = self._load(project_id)
                    key = item_key("clip", render_id)
                    if key in document["items"]:
                        report["skipped"] += 1
                        continue
                    canonical = DECISION_ALIASES.get(
                        str((legacy or {}).get("status")
                            or (legacy or {}).get("decision") or ""), "pending")
                    history = [{
                        "status": canonical, "previous_status": None,
                        "reviewer": str((legacy or {}).get("reviewer") or "user"),
                        "at": str((legacy or {}).get("at") or now_iso()),
                        "note": str((legacy or {}).get("note") or ""),
                        "revision": 1, "source": "hub_legacy",
                    }]
                    document["items"][key] = self._migrated_record(
                        project_id, "clip", render_id, canonical,
                        legacy if isinstance(legacy, dict) else {}, history)
                    self._save(project_id, document)
                    report["hub_migrated"] += 1
                except Exception:
                    LOGGER.exception("Could not migrate hub decision for %s", render_id)
                    orphans[render_id] = legacy
                    report["orphans"] += 1
            if orphans:
                _write_json(self._orphan_path(), orphans)
            # Renamed, never deleted: the raw legacy decisions stay on disk.
            target = os.path.join(self.projects_dir, _HUB_MIGRATED_FILE)
            try:
                if os.path.exists(target):
                    os.unlink(target)
                os.replace(legacy_path, target)
                report["legacy_hub_archived"] = target
            except OSError:
                LOGGER.warning("Could not archive %s", legacy_path, exc_info=True)
        return report

    def _project_ids(self) -> List[str]:
        if not os.path.isdir(self.projects_dir):
            return []
        return [entry for entry in sorted(os.listdir(self.projects_dir))
                if paths.valid_project_id(entry)
                and os.path.isdir(os.path.join(self.projects_dir, entry))]

    def _render_index(self) -> Dict[str, str]:
        """render_id -> project_id, read from the render metadata on disk."""
        index: Dict[str, str] = {}
        for project_id in self._project_ids():
            output_dir = paths.safe_join(self._storage.data_root, "output", project_id)
            if not os.path.isdir(output_dir):
                continue
            for entry in os.listdir(output_dir):
                if entry.endswith(".json"):
                    index[entry[:-5]] = project_id
        return index

    def project_for_render(self, render_id: str) -> Optional[str]:
        if not render_id:
            return None
        return self._render_index().get(render_id)
