"""Publishing orchestration shared by manual publishing and auto-posting.

One implementation for the whole chain: validate the metadata, check the
review authority, resolve the project's own render/thumbnail assets, create
the ledger record, run the upload, then keep YouTube's own answers (video id,
processing, schedule) in that record.

Keeping this out of the RPC handlers matters because auto-posting used to call
``YoutubeService.publish`` directly: those videos reached YouTube but never
appeared in the publication ledger, the project or the dashboard. Every upload
now goes through ``start_publication``.

Nothing here trusts local optimism: UPLOADED only exists once YouTube returned
a video id, SCHEDULED only once processing completed with a future publishAt,
and a retry first asks the server whether the previous session was accepted.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

from core.errors import EngineError, InvalidParamsError, NotFoundError
from services.youtube_service import YoutubeService

LOGGER = logging.getLogger("engine.publish")


# ----------------------------------------------------------------- helpers
def review_status(ctx: Any, project_id: str, render_id: str,
                  origin: str = "clip") -> Dict[str, Any]:
    """The canonical decision that governs this render.

    A joined edit render is the project cut, so only the project record counts;
    a standalone clip must have its own decision. Nothing is inferred from the
    other record, which is what keeps the two views from contradicting.
    """
    try:
        if origin == "editor":
            return ctx.reviews.project_record(project_id) or {}
        return ctx.reviews.get(project_id, "clip", render_id) or {}
    except NotFoundError:
        return {}


def _find_asset(ctx: Any, project_id: str, asset_id: str) -> Dict[str, Any]:
    try:
        return ctx.assets.get(project_id, asset_id)
    except NotFoundError:
        raise InvalidParamsError(f"Unknown asset for this project: {asset_id}") from None


def _asset_for_path(ctx: Any, project_id: str, path: str) -> Optional[Dict[str, Any]]:
    try:
        document = ctx.assets.list(project_id, reconcile=True)
    except Exception:  # a missing registry must not block a publish
        LOGGER.exception("Asset lookup failed for %s", project_id)
        return None
    wanted = os.path.normcase(os.path.realpath(path))
    for asset in document.get("assets") or []:
        candidate = asset.get("path") or ""
        if candidate and os.path.normcase(os.path.realpath(candidate)) == wanted:
            return asset
    return None


def validate_publication(ctx: Any, project_id: str, render_id: str,
                         metadata: Optional[Dict[str, Any]],
                         thumbnail_asset_id: Optional[str] = None,
                         ) -> Dict[str, Any]:
    """Dry validation for the UI: everything that would block an upload."""
    record = ctx.render.get_render(project_id, render_id)
    origin = str(record.get("origin") or "clip")
    path = (record.get("output") or {}).get("path") or ""
    blockers = []
    if not path or not os.path.isfile(path):
        blockers.append("The render output file is missing on disk.")
    check = YoutubeService._validate_metadata(metadata or {})
    approval = review_status(ctx, project_id, render_id, origin)
    approved = str(approval.get("status") or "") == "approved"
    if not approved:
        blockers.append(
            "This output is not approved. Approve it in Review & Approval, or "
            "publish with an explicit override.")
    thumbnail = None
    if thumbnail_asset_id:
        try:
            asset = _find_asset(ctx, project_id, thumbnail_asset_id)
            thumbnail = YoutubeService.validate_thumbnail(asset.get("path") or "")
            thumbnail["asset_id"] = thumbnail_asset_id
        except EngineError as exc:
            blockers.append(str(exc))
    status = ctx.youtube.status()
    if not status.get("configured"):
        blockers.append("No YouTube OAuth client is configured.")
    elif status.get("status") != "connected":
        blockers.append("YouTube is not connected.")
    return {
        "render_id": render_id,
        "project_id": project_id,
        "approved": approved,
        "review_status": str(approval.get("status") or "pending"),
        "metadata": {"snippet": check["snippet"], "status": check["status"]},
        "publish_at": check["publish_at"],
        "warnings": list(check["warnings"]),
        "unsupported": list(check["unsupported"]),
        "thumbnail": thumbnail,
        "blockers": blockers,
        "can_publish": not blockers,
        "connected": status.get("status") == "connected",
        "configured": bool(status.get("configured")),
    }


def _run_upload(ctx: Any, project_id: str, publication_id: str, record: Dict[str, Any],
                metadata: Dict[str, Any]) -> None:
    """Upload bytes and fold the confirmed result into the ledger."""
    path = str(record.get("asset_path") or "")
    try:
        ctx.publications.transition(project_id, publication_id, "UPLOADING")
        result = ctx.youtube.upload_render(
            record.get("_job"), path, metadata,
            on_session=lambda url: ctx.publications.attach_session(
                project_id, publication_id, url))
        stored = ctx.publications.record_upload(
            project_id, record.get("render_id") or "", result, metadata,
            ctx.youtube.channel(),
            publish_at=record.get("publish_at"),
            session_url=result.get("session_url"))
        ctx.publications.transition(project_id, stored["id"], "PROCESSING")
        _maybe_thumbnail(ctx, project_id, stored)
    except EngineError as exc:
        try:
            current = ctx.publications.get(project_id, publication_id)
            if current.get("state") in ("QUEUED", "UPLOADING", "RETRYING"):
                ctx.publications.fail(
                    project_id, publication_id,
                    exc.code or "YT_UPLOAD_FAILED", str(exc))
        except Exception:  # the ledger must never mask the real error
            LOGGER.exception("Could not record publish failure")
        raise


def _maybe_thumbnail(ctx: Any, project_id: str, record: Dict[str, Any]) -> None:
    """Try the thumbnail independently: a failure never fails the video."""
    path = str(record.get("thumbnail_path") or "")
    video_id = str(record.get("video_id") or "")
    if not path or not video_id:
        return
    try:
        ctx.youtube.set_thumbnail(video_id, path)
        ctx.publications.thumbnail_state(
            project_id, record["id"], "uploaded",
            thumbnail_uploaded_at=_now_iso(), thumbnail_error=None)
    except EngineError as exc:
        try:
            ctx.publications.thumbnail_state(
                project_id, record["id"], "failed",
                thumbnail_error={"code": exc.code, "message": str(exc)[:400]})
        except Exception:
            LOGGER.exception("Could not record thumbnail failure")


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _start_job(ctx: Any, project_id: str, publication_id: str,
               record: Dict[str, Any], metadata: Dict[str, Any],
               message: str = "Publishing to YouTube") -> Dict[str, Any]:
    job = ctx.jobs.start(
        "youtube_publish", project_id,
        lambda j: _run_upload(ctx, project_id, publication_id,
                              dict(record, _job=j), metadata),
        message=message)
    # set_job would need the job id before the worker starts, which it already
    # may have; recording it after start is enough for cancel.
    try:
        ctx.publications.set_job(project_id, publication_id, job["id"])
    except Exception:
        LOGGER.exception("Could not record the publish job id")
    return job


def _approved(ctx: Any, project_id: str, render_id: str, origin: str) -> Dict[str, Any]:
    return review_status(ctx, project_id, render_id, origin)


# -------------------------------------------------------------------- start
def start_publication(ctx: Any, project_id: str, render_id: str,
                      metadata: Optional[Dict[str, Any]] = None,
                      confirm_unapproved: bool = False,
                      thumbnail_asset_id: Optional[str] = None,
                      origin: str = "manual",
                      workflow_id: Optional[str] = None) -> Dict[str, Any]:
    """Validate, record and queue one publication. Returns job + record."""
    if not isinstance(confirm_unapproved, bool):
        raise InvalidParamsError("confirm_unapproved must be a boolean")
    record = ctx.render.get_render(project_id, render_id)
    render_origin = str(record.get("origin") or "clip")
    path = (record.get("output") or {}).get("path")
    if not path or not os.path.isfile(path):
        raise NotFoundError("The render output file is missing on disk")

    status = ctx.youtube.status()
    if not status.get("configured"):
        raise EngineError(
            "Add a YouTube OAuth client in Settings before publishing",
            code="YT_NOT_CONFIGURED")
    if status.get("status") != "connected":
        raise EngineError("YouTube is not connected", code="YT_NOT_CONNECTED")

    # Validate the raw user metadata exactly once; the ledger keeps the raw
    # snapshot (what the user chose, including publishAt) and the upload path
    # validates it again at the point of use.
    raw_meta = dict(metadata or {})
    meta = YoutubeService._validate_metadata(raw_meta)
    approval = _approved(ctx, project_id, render_id, render_origin)
    approved = str(approval.get("status") or "") == "approved"
    if not approved and not confirm_unapproved:
        raise EngineError(
            "This output is not approved. Approve it in Review & Approval, or "
            "confirm publishing an unapproved cut explicitly.",
            code="PUBLICATION_NOT_APPROVED",
            details={"review_status": str(approval.get("status") or "pending")})

    thumbnail_path = ""
    if thumbnail_asset_id:
        asset = _find_asset(ctx, project_id, thumbnail_asset_id)
        if asset.get("status") == "missing":
            raise InvalidParamsError(
                "That thumbnail asset is missing on disk")
        thumbnail_path = str(asset.get("path") or "")
        YoutubeService.validate_thumbnail(thumbnail_path)

    existing = ctx.publications.find_by_render(project_id, render_id)
    if existing and existing.get("state") not in ("FAILED", "RETRYING",
                                                  "CANCELLED"):
        if existing.get("state") == "PUBLISHED":
            raise EngineError(
                "This render is already published to YouTube; publishing it "
                "again would create a duplicate video",
                code="PUBLICATION_STATE_MISMATCH")
        raise EngineError(
            f"This render already has a publication in state "
            f"{existing.get('state')}. Check it in Publishing instead of "
            "starting another upload.",
            code="PUBLICATION_STATE_MISMATCH",
            details={"publication_id": existing.get("id")})
    if existing and existing.get("state") in ("FAILED", "RETRYING"):
        # Reuse the record: the original attempt (and its session) must not
        # disappear just because the first try failed.
        return retry_publication(ctx, project_id, existing["id"],
                                 confirm_unapproved=confirm_unapproved)

    asset = _asset_for_path(ctx, project_id, str(path))
    publication = ctx.publications.create(
        project_id, render_id, raw_meta, str(path),
        asset_id=(asset or {}).get("id"),
        thumbnail_asset_id=thumbnail_asset_id,
        thumbnail_path=thumbnail_path,
        publish_at=meta.get("publish_at"),
        review_status=str(approval.get("status") or "pending"),
        origin=origin, workflow_id=workflow_id)
    publication_id = publication["id"]
    ctx.publications.transition(project_id, publication_id, "QUEUED")
    job = _start_job(ctx, project_id, publication_id, publication, raw_meta)
    return {"job": job, "publication_id": publication_id,
            "publication": ctx.publications.get(project_id, publication_id)}


# ------------------------------------------------------------------- retry
def retry_publication(ctx: Any, project_id: str, publication_id: str,
                      confirm_unapproved: bool = False) -> Dict[str, Any]:
    """Reconcile an uncertain attempt, then resume it without a duplicate."""
    record = ctx.publications.get(project_id, publication_id)
    state = str(record.get("state") or "")
    if state not in ("FAILED", "RETRYING"):
        raise EngineError(
            f"Only a failed or interrupted publication can be retried, not "
            f"{state}", code="PUBLICATION_STATE_MISMATCH")
    if record.get("video_id"):
        # YouTube already has this video; there is nothing to re-upload.
        return {"reconciled": "accepted", "publication": record}
    approval = _approved(ctx, project_id, str(record.get("render_id") or ""),
                         "editor" if record.get("origin") == "editor" else "clip")
    if (str(approval.get("status") or "") != "approved"
            and not confirm_unapproved):
        raise EngineError(
            "This output is not approved; approve it before retrying.",
            code="PUBLICATION_NOT_APPROVED")

    path = str(record.get("asset_path") or "")
    if not os.path.isfile(path):
        raise NotFoundError("The render output file is missing on disk")
    size = os.path.getsize(path)
    session_url = str(record.get("session_url") or "")
    if session_url:
        probe = ctx.youtube.session_status(session_url, size)
        if probe.get("state") == "done" and probe.get("video_id"):
            stored = ctx.publications.record_upload(
                project_id, str(record.get("render_id") or ""),
                {"video_id": probe["video_id"], "session_url": session_url},
                record.get("metadata") or {}, ctx.youtube.channel(),
                publish_at=record.get("publish_at"), session_url=session_url)
            ctx.publications.transition(project_id, stored["id"], "PROCESSING")
            _maybe_thumbnail(ctx, project_id, stored)
            return {"reconciled": "already_accepted",
                    "publication": ctx.publications.get(project_id, publication_id)}
        if probe.get("state") == "active":
            LOGGER.info("Retrying publication %s; session still alive at %s",
                        publication_id, probe.get("offset"))
        elif probe.get("state") == "gone":
            LOGGER.info("Publication %s session was discarded by YouTube; a "
                        "fresh upload is safe", publication_id)

    raw_meta = dict(record.get("metadata") or {})
    YoutubeService._validate_metadata(raw_meta)
    ctx.publications.transition(project_id, publication_id, "QUEUED")
    job = _start_job(ctx, project_id, publication_id, record, raw_meta,
                     message="Retrying publish to YouTube")
    return {"reconciled": "retry_started", "job": job,
            "publication_id": publication_id,
            "publication": ctx.publications.get(project_id, publication_id)}


# --------------------------------------------------------------- thumbnail
def upload_thumbnail(ctx: Any, project_id: str, publication_id: str,
                     asset_id: Optional[str] = None) -> Dict[str, Any]:
    """Upload/retry the custom thumbnail without touching the video."""
    record = ctx.publications.get(project_id, publication_id)
    video_id = str(record.get("video_id") or "")
    if not video_id:
        raise EngineError(
            "This publication has no YouTube video id yet; there is nothing "
            "to attach a thumbnail to",
            code="PUBLICATION_STATE_MISMATCH")
    path = str(record.get("thumbnail_path") or "")
    if asset_id:
        asset = _find_asset(ctx, project_id, asset_id)
        if asset.get("status") == "missing":
            raise InvalidParamsError("That thumbnail asset is missing on disk")
        path = str(asset.get("path") or "")
        ctx.publications.thumbnail_state(
            project_id, publication_id, "pending",
            thumbnail_asset_id=asset_id, thumbnail_path=path,
            thumbnail_error=None)
    if not path:
        raise InvalidParamsError("No thumbnail is attached to this publication")
    try:
        ctx.youtube.set_thumbnail(video_id, path)
    except EngineError as exc:
        ctx.publications.thumbnail_state(
            project_id, publication_id, "failed",
            thumbnail_error={"code": exc.code, "message": str(exc)[:400]})
        raise
    updated = ctx.publications.thumbnail_state(
        project_id, publication_id, "uploaded",
        thumbnail_uploaded_at=_now_iso(), thumbnail_error=None)
    return {"publication": updated, "video_id": video_id}


# -------------------------------------------------------------------- polls
def poll_publication(ctx: Any, project_id: str, publication_id: str,
                     timeout_s: float = 60.0, interval_s: float = 5.0) -> Dict[str, Any]:
    record = ctx.publications.get(project_id, publication_id)
    video_id = record.get("video_id")
    if not video_id:
        raise EngineError(
            "This publication has no YouTube video id yet; it was never "
            "accepted by YouTube", code="PUBLICATION_STATE_MISMATCH")
    probe = ctx.youtube.poll_processing_status(
        str(video_id), timeout_s, interval_s)
    return ctx.publications.apply_processing_state(
        project_id, publication_id, probe)


def cancel_publication(ctx: Any, project_id: str, publication_id: str) -> Dict[str, Any]:
    record = ctx.publications.get(project_id, publication_id)
    job_id = str(record.get("job_id") or "")
    updated = ctx.publications.cancel(project_id, publication_id)
    if job_id:
        try:
            ctx.jobs.cancel(job_id)
        except Exception:  # already finished; the ledger is the truth
            pass
    return {"publication": updated}


def list_for_render(ctx: Any, project_id: str, render_id: str) -> Dict[str, Any]:
    return ctx.publications.list_for_project(project_id) | {
        "render_id": render_id,
        "item": ctx.publications.summary_for_render(project_id, render_id),
    }
