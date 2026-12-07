"""Durable publication ledger: the local record of what was sent to YouTube.

The engine could upload a render but kept no record of the result, so a
published clip was indistinguishable from an unrendered one and the review hub
reported a hardcoded ``published: None``. This service is the missing half:
every upload creates one record that survives restarts, and that record owns
the YouTube video id, the channel, the metadata that was actually sent and the
publication state.

Local state stays authoritative. YouTube is a destination, never the source of
truth: a record is written here BEFORE the upload starts and updated only from
what YouTube itself reports back.

Storage: ``<data_root>/published/<project_id>/publications.json``, written
atomically so an interrupted upload cannot leave a half-written ledger.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError, NotFoundError

LOGGER = logging.getLogger("engine.publications")

LEDGER_VERSION = 1

#: States a publication can be in. These mirror the publishing spec and the
#: UI; anything not listed here is a bug and is refused.
STATES = (
    "DRAFT",        # metadata being prepared, nothing sent
    "QUEUED",       # an upload job owns it
    "AUTH_REQUIRED",  # grant missing/expired; the user must reconnect
    "UPLOADING",    # bytes are moving
    "UPLOADED",     # YouTube accepted the file (a real video id exists)
    "PROCESSING",   # YouTube is transcoding
    "SCHEDULED",    # accepted, private, and publicly due at publish_at
    "PUBLISHED",    # processed and live at its privacy setting
    "FAILED",
    "RETRYING",
    "CANCELLED",
)

TERMINAL_STATES = ("PUBLISHED", "CANCELLED")

#: Legal transitions. Deliberately small: in particular PUBLISHED is terminal,
#: because re-publishing the same record would duplicate a video on the
#: channel. Regenerating an asset starts a NEW record.
ALLOWED_TRANSITIONS: Dict[str, frozenset] = {
    "DRAFT": frozenset({"QUEUED", "AUTH_REQUIRED", "FAILED", "CANCELLED"}),
    "QUEUED": frozenset({"UPLOADING", "AUTH_REQUIRED", "FAILED", "CANCELLED",
                         "RETRYING"}),
    "AUTH_REQUIRED": frozenset({"QUEUED", "FAILED", "CANCELLED"}),
    "UPLOADING": frozenset({"UPLOADED", "FAILED", "RETRYING", "CANCELLED"}),
    "UPLOADED": frozenset({"PROCESSING", "SCHEDULED", "PUBLISHED", "FAILED"}),
    "PROCESSING": frozenset({"PUBLISHED", "SCHEDULED", "FAILED", "RETRYING"}),
    # A scheduled video is still private on YouTube. It becomes PUBLISHED
    # only after the published instant has passed and YouTube agrees.
    "SCHEDULED": frozenset({"PUBLISHED", "FAILED"}),
    "PUBLISHED": frozenset(),
    "FAILED": frozenset({"RETRYING", "QUEUED", "CANCELLED"}),
    "RETRYING": frozenset({"QUEUED", "UPLOADING", "FAILED", "CANCELLED"}),
    "CANCELLED": frozenset(),
}

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _is_future(value: str) -> bool:
    """True when an RFC 3339 instant (with Z or offset) is still ahead."""
    text = str(value or "").strip()
    if not text:
        return False
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed > datetime.now(timezone.utc)


def _prune(value: Any, depth: int = 0) -> Any:
    """Mimic a secret-scrubbing pass: never store token-ish keys in the ledger.

    The ledger is plain JSON on disk. Access/refresh tokens must never reach
    it, even by accident through an upstream payload, so any mapping key that
    looks like a credential is dropped while the record is built.
    """
    if depth > 6:
        return None
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if ("token" in lowered or "secret" in lowered
                    or "password" in lowered or "authorization" in lowered):
                continue
            out[str(key)] = _prune(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_prune(item, depth + 1) for item in value[:50]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, str) and len(value) > 2000:
            return value[:2000]
        return value
    return str(value)[:200]


class PublicationService:
    """Per-project publication records with a guarded state machine."""

    def __init__(self, settings_service):
        self._settings = settings_service

    # ----------------------------------------------------------------- paths
    @property
    def data_root(self) -> str:
        return self._settings.data_root

    def _project_dir(self, project_id: str) -> str:
        if not isinstance(project_id, str) or not _PROJECT_ID_RE.match(project_id):
            raise InvalidParamsError("project_id is not a valid project id")
        return paths.safe_join(self.data_root, "published", project_id)

    def ledger_path(self, project_id: str) -> str:
        return os.path.join(self._project_dir(project_id), "publications.json")

    # ------------------------------------------------------------------ io
    def _load(self, project_id: str) -> Dict[str, Any]:
        path = self.ledger_path(project_id)
        if not os.path.isfile(path):
            return {"version": LEDGER_VERSION, "project_id": project_id,
                    "items": []}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            # A corrupt ledger must not take the app hostage. Keep the broken
            # file for forensics and start a clean one.
            LOGGER.error("Publication ledger unreadable (%s): %s", path, exc)
            try:
                os.replace(path, path + ".corrupt")
            except OSError:
                pass
            return {"version": LEDGER_VERSION, "project_id": project_id,
                    "items": []}
        if not isinstance(loaded, dict) or not isinstance(loaded.get("items"), list):
            return {"version": LEDGER_VERSION, "project_id": project_id,
                    "items": []}
        return loaded

    def _save(self, project_id: str, document: Dict[str, Any]) -> None:
        directory = os.path.dirname(self.ledger_path(project_id))
        paths.ensure_dir(directory)
        payload = {"version": LEDGER_VERSION, "project_id": project_id,
                   "items": document.get("items") or []}
        handle_fd, tmp_path = tempfile.mkstemp(
            dir=directory, prefix=".publications-", suffix=".tmp")
        try:
            with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, ensure_ascii=False,
                          sort_keys=True)
                handle.write("\n")
            os.replace(tmp_path, self.ledger_path(project_id))
        except OSError as exc:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise EngineError(f"Could not write the publication ledger: {exc}",
                              code="PUBLICATION_WRITE_FAILED") from exc

    # --------------------------------------------------------------- reads
    def list_for_project(self, project_id: str) -> Dict[str, Any]:
        document = self._load(project_id)
        items = sorted(document.get("items") or [],
                       key=lambda item: item.get("updated_at") or "",
                       reverse=True)
        return {"project_id": project_id, "items": items,
                "ledger": self.ledger_path(project_id)}

    def get(self, project_id: str, publication_id: str) -> Dict[str, Any]:
        for item in self._load(project_id).get("items") or []:
            if item.get("id") == publication_id:
                return item
        raise NotFoundError(f"Unknown publication: {publication_id}")

    def find_by_render(self, project_id: str,
                       render_id: str) -> Optional[Dict[str, Any]]:
        for item in self._load(project_id).get("items") or []:
            if item.get("render_id") == render_id:
                return item
        return None

    def summary_for_render(self, project_id: str,
                           render_id: str) -> Optional[Dict[str, Any]]:
        """Compact form for the review hub; None when never published."""
        record = self.find_by_render(project_id, render_id)
        if not record:
            return None
        video_id = record.get("video_id")
        return {
            "id": record.get("id"),
            "state": record.get("state"),
            "video_id": video_id,
            "url": f"https://youtu.be/{video_id}" if video_id else None,
            "title": record.get("title"),
            "channel_title": record.get("channel_title"),
            "published_at": record.get("published_at"),
            "publish_at": record.get("publish_at"),
            "thumbnail_state": record.get("thumbnail_state"),
            "updated_at": record.get("updated_at"),
            "error": (record.get("error") or {}).get("message"),
        }

    # -------------------------------------------------------------- writes
    @staticmethod
    def _metadata_fingerprint(metadata: Dict[str, Any]) -> str:
        canonical = json.dumps(metadata or {}, sort_keys=True,
                               ensure_ascii=False, default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def create(self, project_id: str, render_id: str,
               metadata: Optional[Dict[str, Any]] = None,
               asset_path: Optional[str] = None,
               asset_id: Optional[str] = None,
               thumbnail_asset_id: Optional[str] = None,
               thumbnail_path: Optional[str] = None,
               publish_at: Optional[str] = None,
               review_status: str = "",
               origin: str = "manual",
               workflow_id: Optional[str] = None) -> Dict[str, Any]:
        """Create (or reuse) the record for one render.

        Reuse is deliberate: pressing Publish twice must not create two
        records and therefore two videos. A record that already reached
        PUBLISHED is returned as-is and the caller is told it is terminal; a
        failed or cancelled record is replaced by a fresh attempt.
        """
        if not render_id:
            raise InvalidParamsError("render_id is required")
        meta = _prune(dict(metadata or {}))
        fingerprint = self._metadata_fingerprint(meta)
        document = self._load(project_id)
        items: List[Dict[str, Any]] = document.get("items") or []
        for item in items:
            if item.get("render_id") != render_id:
                continue
            if item.get("state") in ("FAILED", "CANCELLED"):
                continue
            item["metadata_fingerprint"] = fingerprint
            if workflow_id:
                item["workflow_id"] = workflow_id
            item["updated_at"] = _now_iso()
            self._save(project_id, document)
            return item
        now = _now_iso()
        record = {
            "id": f"pub-{uuid.uuid4().hex[:12]}",
            "project_id": project_id,
            "render_id": render_id,
            "asset_path": asset_path or "",
            "asset_id": asset_id or None,
            "state": "DRAFT",
            "video_id": None,
            "channel_id": None,
            "channel_title": None,
            "title": str((meta.get("title") or ""))[:100],
            "privacy_status": ("private" if publish_at else
                               str(meta.get("privacyStatus") or "private").lower()),
            "metadata": meta,
            "metadata_fingerprint": fingerprint,
            "publish_at": publish_at or None,
            "review_status": str(review_status or ""),
            "origin": str(origin or "manual"),
            "workflow_id": workflow_id or None,
            "thumbnail_asset_id": thumbnail_asset_id or None,
            "thumbnail_path": thumbnail_path or "",
            "thumbnail_state": "pending" if thumbnail_path else "none",
            "thumbnail_error": None,
            "thumbnail_uploaded_at": None,
            "session_url": None,
            "job_id": None,
            "attempt": 0,
            "created_at": now,
            "updated_at": now,
            "upload_started_at": None,
            "uploaded_at": None,
            "processing_at": None,
            "scheduled_for": None,
            "published_at": None,
            "url": None,
            "error": None,
        }
        items.append(record)
        document["items"] = items
        self._save(project_id, document)
        return record

    def transition(self, project_id: str, publication_id: str,
                   state: str, **fields: Any) -> Dict[str, Any]:
        """Move one record to `state`, refusing impossible transitions."""
        if state not in STATES:
            raise InvalidParamsError(f"Unknown publication state: {state}")
        document = self._load(project_id)
        items: List[Dict[str, Any]] = document.get("items") or []
        for index, item in enumerate(items):
            if item.get("id") != publication_id:
                continue
            current = str(item.get("state") or "DRAFT")
            if state != current and state not in ALLOWED_TRANSITIONS[current]:
                raise EngineError(
                    f"Cannot move a publication from {current} to {state}",
                    code="PUBLICATION_STATE_MISMATCH")
            updated = dict(item)
            updated["state"] = state
            updated["updated_at"] = _now_iso()
            for key, value in fields.items():
                if key in ("id", "project_id", "created_at", "state"):
                    continue
                updated[key] = _prune(value)
            if state == "UPLOADING" and not updated.get("upload_started_at"):
                updated["upload_started_at"] = updated["updated_at"]
                updated["attempt"] = int(updated.get("attempt") or 0) + 1
            if state == "UPLOADED" and not updated.get("uploaded_at"):
                updated["uploaded_at"] = updated["updated_at"]
            if updated.get("video_id"):
                # One clickable location, derived from the confirmed id.
                updated["url"] = f"https://youtu.be/{updated['video_id']}"
            if state == "PROCESSING" and not updated.get("processing_at"):
                updated["processing_at"] = updated["updated_at"]
            if state == "PUBLISHED" and not updated.get("published_at"):
                updated["published_at"] = updated["updated_at"]
            if state in ("PUBLISHED", "UPLOADED", "PROCESSING", "SCHEDULED"):
                updated["error"] = None
            items[index] = updated
            document["items"] = items
            self._save(project_id, document)
            return updated
        raise NotFoundError(f"Unknown publication: {publication_id}")

    def fail(self, project_id: str, publication_id: str, code: str,
             message: str) -> Dict[str, Any]:
        """Record a failure with its machine code and human detail."""
        return self.transition(
            project_id, publication_id, "FAILED",
            error={"code": str(code or "UNKNOWN"), "message": str(message)[:600]})

    def record_upload(self, project_id: str, render_id: str,
                      upload_result: Dict[str, Any],
                      metadata: Optional[Dict[str, Any]] = None,
                      channel: Optional[Dict[str, Any]] = None,
                      publish_at: Optional[str] = None,
                      session_url: Optional[str] = None) -> Dict[str, Any]:
        """Persist a CONFIRMED upload (YouTube returned a video id).

        Refuses to claim UPLOADED without a video id: an upload that produced
        no id did not happen, and recording it as such would be a fake success.
        """
        video_id = str((upload_result or {}).get("video_id") or "").strip()
        if not video_id:
            raise EngineError(
                "Upload returned no video id; not recording a publication",
                code="PUBLICATION_NO_VIDEO_ID")
        record = self.create(project_id, render_id, metadata)
        if record.get("state") == "PUBLISHED":
            raise EngineError(
                "This render is already published; publishing it again would "
                "duplicate the video", code="PUBLICATION_STATE_MISMATCH")
        current = str(record.get("state") or "DRAFT")
        if current in ("DRAFT", "AUTH_REQUIRED", "FAILED", "RETRYING"):
            current = self.transition(project_id, record["id"], "QUEUED")["state"]
        if current == "QUEUED":
            self.transition(project_id, record["id"], "UPLOADING")
        elif current != "UPLOADING":
            raise EngineError(
                f"An upload cannot be recorded from state {current}",
                code="PUBLICATION_STATE_MISMATCH")
        return self.transition(
            project_id, record["id"], "UPLOADED",
            video_id=video_id,
            session_url=(upload_result or {}).get("session_url") or session_url,
            bytes_sent=(upload_result or {}).get("bytes_sent"),
            channel_id=(channel or {}).get("id"),
            channel_title=(channel or {}).get("title"),
            publish_at=publish_at or record.get("publish_at"),
        )

    def apply_processing_state(self, project_id: str, publication_id: str,
                               probe: Dict[str, Any]) -> Dict[str, Any]:
        """Fold a YouTube processing probe into the ledger.

        PROCESSED does not automatically mean visible. A video scheduled for
        the future is private until its publishAt instant, so it becomes
        SCHEDULED, not PUBLISHED; only a due (or absent) publishAt marks it
        live. This is the distinction the publishing spec insists on.
        """
        state = str((probe or {}).get("state") or "")
        record = self.get(project_id, publication_id)
        if state == "failed":
            return self.fail(project_id, publication_id, "YT_VIDEO_NOT_READY",
                             str((probe or {}).get("detail")
                                 or "YouTube rejected the upload"))
        if state == "processed":
            publish_at = str((probe or {}).get("publishAt")
                             or record.get("publish_at") or "")
            if publish_at and _is_future(publish_at):
                return self.transition(
                    project_id, publication_id, "SCHEDULED",
                    publish_at=publish_at, scheduled_for=publish_at)
            fields: Dict[str, Any] = {"publish_at": publish_at or None}
            privacy = str((probe or {}).get("privacyStatus") or "")
            if privacy:
                fields["privacy_status"] = privacy
            return self.transition(project_id, publication_id, "PUBLISHED",
                                   **fields)
        if record.get("state") in ("UPLOADED", "RETRYING"):
            return self.transition(project_id, publication_id, "PROCESSING")
        # "processing" and "timeout" are both non-terminal: say nothing new.
        return record

    def attach_session(self, project_id: str, publication_id: str,
                       session_url: str) -> Dict[str, Any]:
        """Remember where YouTube is holding this upload, before it finishes."""
        return self.transition(project_id, publication_id, "UPLOADING",
                               session_url=session_url)

    def set_job(self, project_id: str, publication_id: str,
                job_id: str) -> Dict[str, Any]:
        record = self.get(project_id, publication_id)
        return self.transition(project_id, publication_id,
                               str(record.get("state") or "QUEUED"),
                               job_id=job_id)

    def thumbnail_state(self, project_id: str, publication_id: str,
                        state: str, **fields: Any) -> Dict[str, Any]:
        """Record the thumbnail's own outcome, separate from the video's."""
        if state not in ("none", "pending", "uploaded", "failed"):
            raise InvalidParamsError(f"Unknown thumbnail state: {state}")
        record = self.get(project_id, publication_id)
        return self.transition(project_id, publication_id,
                               str(record.get("state") or "DRAFT"),
                               thumbnail_state=state, **fields)

    def cancel(self, project_id: str, publication_id: str) -> Dict[str, Any]:
        """Cancel a publication that has not been accepted by YouTube.

        Past acceptance the video exists remotely; cancelling locally would
        lie about it. Those records must be deleted on YouTube instead, which
        this build deliberately does not do.
        """
        record = self.get(project_id, publication_id)
        state = str(record.get("state") or "DRAFT")
        if state not in ("DRAFT", "QUEUED", "AUTH_REQUIRED", "UPLOADING",
                         "RETRYING", "FAILED"):
            raise EngineError(
                f"Cannot cancel a {state} publication; YouTube already "
                "accepted it. Use processing reconciliation instead.",
                code="PUBLICATION_STATE_MISMATCH")
        return self.transition(project_id, publication_id, "CANCELLED")

    # ------------------------------------------------------------ recovery
    def recover_interrupted(self) -> Dict[str, Any]:
        """Mark records left mid-flight by a crash/exit as RETRYING.

        Called once at engine start. Without it a record stuck in UPLOADING
        would look live forever, and the UI would show "Uploading 43%" for a
        process that no longer exists.
        """
        recovered: List[Dict[str, Any]] = []
        #: Uploaded records whose processing outcome was never confirmed. They
        #: keep their video id and state (re-uploading would duplicate the
        #: video); they only need a status poll, so they are reported apart.
        needs_poll: List[Dict[str, Any]] = []
        published_root = os.path.join(self.data_root, "published")
        if not os.path.isdir(published_root):
            return {"recovered": recovered, "needs_poll": needs_poll}
        for project_id in sorted(os.listdir(published_root)):
            if project_id.startswith("_") or not _PROJECT_ID_RE.match(project_id):
                continue  # _archive holds ledgers of deleted projects
            if not os.path.isfile(os.path.join(published_root, project_id,
                                               "publications.json")):
                continue
            try:
                document = self._load(project_id)
            except EngineError:
                continue
            changed = False
            items: List[Dict[str, Any]] = document.get("items") or []
            for index, item in enumerate(items):
                if item.get("state") in ("UPLOADED", "PROCESSING", "SCHEDULED"):
                    needs_poll.append({"project_id": project_id,
                                       "id": item.get("id"),
                                       "video_id": item.get("video_id"),
                                       "state": item.get("state")})
                    continue
                if item.get("state") not in ("UPLOADING", "QUEUED", "RETRYING"):
                    continue
                updated = dict(item)
                updated["state"] = "RETRYING"
                updated["updated_at"] = _now_iso()
                updated["error"] = {
                    "code": "INTERRUPTED",
                    "message": "The app closed while this upload was in "
                               "flight; nothing was confirmed by YouTube. "
                               "Retry to send it again.",
                }
                items[index] = updated
                recovered.append({"project_id": project_id,
                                  "id": updated.get("id"),
                                  "video_id": updated.get("video_id")})
                changed = True
            if changed:
                document["items"] = items
                try:
                    self._save(project_id, document)
                except EngineError as exc:
                    LOGGER.error("Could not mark interrupted publications in "
                                 "%s: %s", project_id, exc)
        if recovered or needs_poll:
            LOGGER.info(
                "Publication recovery: %d interrupted upload(s) set to "
                "RETRYING, %d upload(s) awaiting a processing poll",
                len(recovered), len(needs_poll))
        return {"recovered": recovered, "needs_poll": needs_poll}
