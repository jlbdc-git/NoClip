"""Milestone E — real YouTube creator analytics on the existing NoClip stores.

The publication ledger stays the source of truth for which videos NoClip sent.
This service only reads that ledger, enriches it with YouTube Data API metadata
and YouTube Analytics API reports, and stores immutable/upserted metric
snapshots under <data_root>/analytics/youtube/.

No access or refresh token is ever written here. Tokens come from the existing
DPAPI vault through YoutubeService and stay in memory for the duration of one
synchronization.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.parse
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import paths
from core.errors import EngineError, InvalidParamsError
from services.youtube_service import (
    cap_string,
    effective_endpoints,
    http_json_call,
)

LOGGER = logging.getLogger("engine.creator_analytics")

STORE_VERSION = 1
STORE_NAME = "analytics.json"
PERIOD_DAYS = (7, 28, 90, 365)
MAX_SYNC_DAYS = 731
VIDEO_BATCH = 50
VIDEO_DAY_BATCH = 20
RETENTION_VIDEOS = 3

CORE_GROUPS: Dict[str, List[str]] = {
    "engagement": ["views", "likes", "comments", "shares"],
    "watch": ["estimatedMinutesWatched", "averageViewDuration",
              "averageViewPercentage"],
    "subscribers": ["subscribersGained", "subscribersLost"],
}

SUMMABLE = {"views", "likes", "comments", "shares", "estimatedMinutesWatched",
            "subscribersGained", "subscribersLost", "estimatedRevenue"}
WEIGHTED_BY_VIEWS = {"averageViewDuration", "averageViewPercentage"}

METRIC_LABELS = {
    "views": "Views",
    "likes": "Likes",
    "comments": "Comments",
    "shares": "Shares",
    "estimatedMinutesWatched": "Watch time",
    "averageViewDuration": "Average view duration",
    "averageViewPercentage": "Average percentage viewed",
    "subscribersGained": "Subscribers gained",
    "subscribersLost": "Subscribers lost",
    "estimatedRevenue": "Estimated revenue",
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _parse_date(value: Any, label: str) -> date:
    text = str(value or "").strip()
    if not _DATE_RE.match(text):
        raise InvalidParamsError(f"{label} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise InvalidParamsError(f"{label} is not a real date") from None


def _date_text(value: date) -> str:
    return value.isoformat()


def _num(value: Any) -> Optional[float]:
    """Strict API number parsing; None is unavailable, never zero."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clean_metric(value: float) -> float:
    if abs(value - round(value)) < 1e-9:
        return int(round(value))
    return round(value, 4)


def _period(days: int, custom_start: str = "", custom_end: str = ""
            ) -> Tuple[date, date, date, date]:
    """Current and immediately previous equivalent date windows."""
    if custom_start or custom_end:
        if not custom_start or not custom_end:
            raise InvalidParamsError(
                "custom_start and custom_end must be supplied together")
        start = _parse_date(custom_start, "custom_start")
        end = _parse_date(custom_end, "custom_end")
        if end < start:
            raise InvalidParamsError("custom_end must be on or after custom_start")
        if (end - start).days > 3650:
            raise InvalidParamsError("Custom range is too large")
    else:
        if days not in PERIOD_DAYS:
            raise InvalidParamsError(
                f"days must be one of {list(PERIOD_DAYS)} or use a custom range")
        end = _today()
        start = end - timedelta(days=days - 1)
    length = (end - start).days + 1
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=length - 1)
    return start, end, previous_start, previous_end


def _snapshot_id(kind: str, channel_id: str, video_id: str,
                 start: str, end: str) -> str:
    payload = "|".join((kind, channel_id, video_id, start, end))
    return "snap-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _atomic_write(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    paths.ensure_dir(directory)
    handle_fd, tmp = tempfile.mkstemp(dir=directory, prefix=".analytics-",
                                     suffix=".tmp")
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False,
                      sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise EngineError(f"Could not write analytics data: {exc}",
                          code="ANALYTICS_WRITE_FAILED") from exc


class AnalyticsApiError(EngineError):
    def __init__(self, message: str, code: str, status: int = 0,
                 detail: str = ""):
        super().__init__(message, code=code)
        self.status = status
        self.detail = detail


class CreatorAnalyticsService:
    """YouTube channel analytics with a durable, idempotent local store."""

    def __init__(self, settings, youtube, jobs, publications, projects,
                 research, assets):
        self.settings = settings
        self.youtube = youtube
        self.jobs = jobs
        self.publications = publications
        self.projects = projects
        self.research = research
        self.assets = assets
        self.store_path = os.path.join(
            settings.data_root, "analytics", "youtube", STORE_NAME)
        self.dashboard_cache_path = os.path.join(
            settings.data_root, "analytics", "youtube", "dashboard.json")
        self._lock = threading.RLock()
        self._sync_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._status_cache: Tuple[float, Dict[str, Any]] = (0.0, {})
        self._scheduler: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._mark_interrupted()

    # ---------------------------------------------------------------- storage
    def _load(self) -> Dict[str, Any]:
        try:
            with open(self.store_path, encoding="utf-8") as handle:
                loaded = json.load(handle)
        except FileNotFoundError:
            loaded = {}
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.error("Analytics store unreadable (%s): %s",
                         self.store_path, exc)
            try:
                os.replace(self.store_path, self.store_path + ".corrupt")
            except OSError:
                pass
            loaded = {}
        if not isinstance(loaded, dict):
            loaded = {}
        return {
            "schema_version": STORE_VERSION,
            "channel": loaded.get("channel") or {},
            "videos": loaded.get("videos") if isinstance(
                loaded.get("videos"), dict) else {},
            "snapshots": loaded.get("snapshots") if isinstance(
                loaded.get("snapshots"), dict) else {},
            "sync": loaded.get("sync") if isinstance(
                loaded.get("sync"), dict) else {},
            "updated_at": loaded.get("updated_at"),
        }

    def _save(self, document: Dict[str, Any]) -> None:
        document["schema_version"] = STORE_VERSION
        document["updated_at"] = _now_iso()
        _atomic_write(self.store_path, document)

    def _mark_interrupted(self) -> None:
        with self._lock:
            document = self._load()
            sync = dict(document.get("sync") or {})
            if sync.get("state") == "running":
                sync.update({
                    "state": "failed",
                    "last_error": {
                        "code": "INTERRUPTED",
                        "message": "The app closed while analytics was syncing. "
                                   "Saved snapshots are intact; sync again.",
                    },
                    "last_finished_at": _now_iso(),
                    "next_retry_at": _now_iso(),
                })
                document["sync"] = sync
                try:
                    self._save(document)
                except EngineError:
                    LOGGER.exception("Could not mark interrupted analytics sync")

    # ------------------------------------------------------------ publication
    def _ledger_videos(self) -> List[Dict[str, Any]]:
        """Read every publication ledger without creating a second authority.

        A published video outlives its local project. Project deletion copies
        the ledger to `published/_archive/`; those records stay visible to the
        performance loop instead of disappearing with the project folder.
        """
        root = os.path.join(self.settings.data_root, "published")
        found: Dict[str, Dict[str, Any]] = {}
        if not os.path.isdir(root):
            return []

        def ingest(path: str, fallback_project_id: str,
                   overwrite: bool) -> None:
            try:
                with open(path, encoding="utf-8") as handle:
                    document = json.load(handle)
            except (OSError, json.JSONDecodeError):
                return
            project_id = str(
                document.get("project_id") or fallback_project_id)
            for item in (document.get("items") or []):
                if not isinstance(item, dict):
                    continue
                video_id = str(item.get("video_id") or "").strip()
                if not video_id:
                    continue
                state = str(item.get("state") or "")
                if state not in ("UPLOADED", "PROCESSING", "SCHEDULED",
                                 "PUBLISHED"):
                    continue
                if video_id in found and not overwrite:
                    continue
                found[video_id] = {
                    "video_id": video_id,
                    "project_id": project_id,
                    "publication_id": str(item.get("id") or ""),
                    "render_id": str(item.get("render_id") or ""),
                    "title": str(item.get("title") or ""),
                    "published_at": item.get("published_at"),
                    "ledger_state": state,
                    "channel_id": item.get("channel_id"),
                    "channel_title": item.get("channel_title"),
                    "url": item.get("url"),
                }

        for project_id in sorted(os.listdir(root)):
            if project_id.startswith("_") or not os.path.isdir(
                    os.path.join(root, project_id)):
                continue
            path = os.path.join(root, project_id, "publications.json")
            if os.path.isfile(path):
                ingest(path, project_id, True)

        archive = os.path.join(root, "_archive")
        if os.path.isdir(archive):
            for filename in sorted(os.listdir(archive)):
                if not filename.endswith(".json"):
                    continue
                path = os.path.join(archive, filename)
                if os.path.isfile(path):
                    ingest(path, "", False)
        return list(found.values())

    # ------------------------------------------------------------------- API
    def _token(self) -> str:
        if not self.youtube.configured():
            raise AnalyticsApiError(
                "No YouTube OAuth client is configured. Add your Google "
                "desktop client in Settings first.",
                "YT_NOT_CONFIGURED")
        try:
            return self.youtube.access_token_for_read()
        except EngineError as exc:
            code = ("ANALYTICS_AUTH_REQUIRED"
                    if exc.code == "SECRET_SCOPE_MISMATCH" else exc.code)
            raise AnalyticsApiError(str(exc), code) from exc

    @staticmethod
    def _classify(status: int, payload: Dict[str, Any]) -> AnalyticsApiError:
        error = payload.get("error") if isinstance(payload, dict) else None
        detail = ""
        reason = ""
        if isinstance(error, dict):
            detail = str(error.get("message") or "")
            errors = error.get("errors") or []
            if errors and isinstance(errors[0], dict):
                reason = str(errors[0].get("reason") or "")
        if status == 401:
            return AnalyticsApiError(
                "YouTube authorization expired or was revoked; reconnect.",
                "ANALYTICS_AUTH_REQUIRED", status, detail)
        if status == 403 and reason in ("quotaExceeded", "rateLimitExceeded",
                                        "userRateLimitExceeded"):
            return AnalyticsApiError(
                "YouTube API quota or rate limit reached. Try again later.",
                "ANALYTICS_RATE_LIMITED", status, detail)
        if status == 403:
            return AnalyticsApiError(
                "YouTube refused this read. The connected grant may be missing "
                "the analytics read permission; reconnect the channel.",
                "ANALYTICS_PERMISSION_REQUIRED", status, detail)
        if status == 429:
            return AnalyticsApiError(
                "YouTube rate-limited the request. Try again later.",
                "ANALYTICS_RATE_LIMITED", status, detail)
        if status == 404:
            return AnalyticsApiError(
                "YouTube has no record for this resource.", "ANALYTICS_NOT_FOUND",
                status, detail)
        if status >= 500:
            return AnalyticsApiError(
                f"YouTube is temporarily unavailable (HTTP {status}).",
                "ANALYTICS_TEMPORARY", status, detail)
        return AnalyticsApiError(
            f"YouTube API request failed (HTTP {status}).",
            "ANALYTICS_API_ERROR", status, detail or str(error or ""))

    def _get(self, url: str, token: str, timeout: float = 30.0) -> Dict[str, Any]:
        resp = http_json_call(url, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }, timeout=timeout)
        if resp["status"] != 200:
            raise self._classify(resp["status"], resp.get("json") or {})
        return resp.get("json") or {}

    def _channel_metadata(self, token: str) -> Dict[str, Any]:
        params = urllib.parse.urlencode({
            "part": "snippet,statistics",
            "mine": "true",
        })
        endpoint = effective_endpoints()["channel"]
        data = self._get(f"{endpoint}?{params}", token)
        items = data.get("items") or []
        if not items:
            raise AnalyticsApiError(
                "The connected account has no YouTube channel.",
                "ANALYTICS_NO_CHANNEL")
        item = items[0]
        snippet = item.get("snippet") or {}
        stats = item.get("statistics") or {}
        thumbs = snippet.get("thumbnails") or {}
        thumb = ""
        for key in ("medium", "default", "high"):
            candidate = (thumbs.get(key) or {}).get("url")
            if candidate:
                thumb = str(candidate)
                break
        return {
            "id": cap_string(str(item.get("id") or ""), 64),
            "title": cap_string(str(snippet.get("title") or ""), 160),
            "custom_url": cap_string(str(snippet.get("customUrl") or ""), 160),
            "thumbnail": thumb,
            "public_views": _num(stats.get("viewCount")),
            "public_subscribers": _num(stats.get("subscriberCount")),
            "public_videos": _num(stats.get("videoCount")),
            "hidden_subscribers": stats.get("hiddenSubscriberCount") is True,
        }

    def _video_metadata(self, token: str,
                        ids: List[str]) -> Tuple[Dict[str, Dict[str, Any]],
                                                   List[str]]:
        found: Dict[str, Dict[str, Any]] = {}
        missing: List[str] = []
        endpoint = effective_endpoints()["video"]
        for start in range(0, len(ids), VIDEO_BATCH):
            batch = ids[start:start + VIDEO_BATCH]
            params = urllib.parse.urlencode({
                "part": "snippet,status,statistics",
                "id": ",".join(batch),
                "maxResults": str(len(batch)),
            })
            try:
                data = self._get(f"{endpoint}?{params}", token)
            except AnalyticsApiError as exc:
                if exc.code in ("ANALYTICS_AUTH_REQUIRED",
                                "ANALYTICS_PERMISSION_REQUIRED",
                                "ANALYTICS_RATE_LIMITED"):
                    raise
                missing.extend(batch)
                continue
            for item in data.get("items") or []:
                video_id = str(item.get("id") or "")
                snippet = item.get("snippet") or {}
                status = item.get("status") or {}
                stats = item.get("statistics") or {}
                thumbs = snippet.get("thumbnails") or {}
                thumb = ""
                for key in ("medium", "default", "high"):
                    candidate = (thumbs.get(key) or {}).get("url")
                    if candidate:
                        thumb = str(candidate)
                        break
                found[video_id] = {
                    "video_id": video_id,
                    "title": cap_string(str(snippet.get("title") or ""), 200),
                    "description": cap_string(
                        str(snippet.get("description") or ""), 500),
                    "published_at": snippet.get("publishedAt"),
                    "channel_id": snippet.get("channelId"),
                    "channel_title": snippet.get("channelTitle"),
                    "thumbnail": thumb,
                    "privacy_status": status.get("privacyStatus"),
                    "upload_status": status.get("uploadStatus"),
                    "public_views": _num(stats.get("viewCount")),
                    "public_likes": _num(stats.get("likeCount")),
                    "public_comments": _num(stats.get("commentCount")),
                    "public_favorite": _num(stats.get("favoriteCount")),
                }
            for video_id in batch:
                if video_id not in found:
                    missing.append(video_id)
        return found, missing

    def _analytics_query(self, token: str, *, metrics: List[str],
                         dimensions: str, start: date, end: date,
                         filters: str = "", sort: str = "") -> Dict[str, Any]:
        params = {
            "ids": "channel==MINE",
            "startDate": _date_text(start),
            "endDate": _date_text(end),
            "metrics": ",".join(metrics),
            "dimensions": dimensions,
        }
        if filters:
            params["filters"] = filters
        if sort:
            params["sort"] = sort
        url = effective_endpoints()["analytics"] + "?" + urllib.parse.urlencode(
            params)
        return self._get(url, token, timeout=60.0)

    @staticmethod
    def _rows(data: Dict[str, Any]) -> List[Dict[str, Any]]:
        headers = [
            str((header or {}).get("name") or "")
            for header in (data.get("columnHeaders") or [])
            if isinstance(header, dict)
        ]
        rows = data.get("rows") or []
        if not headers or not isinstance(rows, list):
            return []
        parsed: List[Dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, list):
                continue
            record: Dict[str, Any] = {}
            for index, name in enumerate(headers):
                if index < len(row):
                    record[name] = row[index]
            parsed.append(record)
        return parsed

    def _metric_groups(self, token: str, *, dimensions: str, start: date,
                       end: date, filters: str = ""
                       ) -> Tuple[Dict[str, Dict[str, float]], Dict[str, str]]:
        """Return merged rows and per-metric availability notes.

        Metrics are grouped so one unavailable metric or entitlement does not
        discard the metrics that are available.
        """
        merged: Dict[str, Dict[str, float]] = {}
        availability: Dict[str, str] = {}
        for group, metrics in CORE_GROUPS.items():
            try:
                data = self._analytics_query(
                    token, metrics=metrics, dimensions=dimensions,
                    start=start, end=end, filters=filters,
                    sort=("day" if dimensions.startswith("day") else ""))
            except AnalyticsApiError as exc:
                if exc.code in ("ANALYTICS_AUTH_REQUIRED",
                                "ANALYTICS_RATE_LIMITED"):
                    raise
                for metric in metrics:
                    availability[metric] = "unsupported"
                LOGGER.info("Analytics metric group %s unavailable: %s",
                            group, exc)
                continue
            metric_names = {str((h or {}).get("name")): (h or {}).get("dataType")
                            for h in (data.get("columnHeaders") or [])
                            if isinstance(h, dict)}
            for metric in metrics:
                if metric not in metric_names:
                    availability[metric] = "unsupported"
                else:
                    availability[metric] = "available"
            for row in self._rows(data):
                dimensions_key = "|".join(
                    str(row.get(name) or "")
                    for name in dimensions.split(","))
                target = merged.setdefault(dimensions_key, {})
                for metric in metrics:
                    value = _num(row.get(metric))
                    if value is not None:
                        target[metric] = value
        return merged, availability

    # ------------------------------------------------------------------ sync
    def _set_sync(self, document: Dict[str, Any], **fields: Any) -> None:
        sync = dict(document.get("sync") or {})
        sync.update(fields)
        document["sync"] = sync
        self._status_cache = (0.0, {})

    def sync(self, job=None, *, days: int = MAX_SYNC_DAYS,
             include_retention: bool = True) -> Dict[str, Any]:
        """Synchronize channel/video analytics. One run at a time."""
        if not self._sync_lock.acquire(blocking=False):
            raise EngineError("Analytics synchronization is already running.",
                              code="ANALYTICS_ALREADY_RUNNING")
        try:
            return self._sync_locked(job, days=days,
                                     include_retention=include_retention)
        finally:
            self._sync_lock.release()

    def _sync_locked(self, job, *, days: int,
                     include_retention: bool) -> Dict[str, Any]:
        started = _now_iso()
        with self._lock:
            document = self._load()
            self._set_sync(document, state="running", last_started_at=started,
                           last_error=None, job_id=getattr(job, "id", None),
                           retry_count=0, next_retry_at=None)
            self._save(document)
        try:
            token = self._token()
            channel = self._channel_metadata(token)
            if not channel.get("id"):
                raise AnalyticsApiError("YouTube returned no channel id.",
                                        "ANALYTICS_NO_CHANNEL")
            channel_id = str(channel["id"])
            with self._lock:
                document = self._load()
                old = dict(document.get("channel") or {})
                merged_channel = {**old, **channel,
                                  "id": channel_id,
                                  "metadata_checked_at": _now_iso()}
                document["channel"] = merged_channel
                self._save(document)

            ledger = self._ledger_videos()
            video_ids = [item["video_id"] for item in ledger]
            if job:
                job.update(progress=8.0,
                           message=f"Reading {len(video_ids)} published video(s)...")
            metadata, missing = self._video_metadata(token, video_ids)
            now = _now_iso()
            with self._lock:
                document = self._load()
                videos = dict(document.get("videos") or {})
                for item in ledger:
                    vid = item["video_id"]
                    existing = dict(videos.get(vid) or {})
                    info = metadata.get(vid) or {}
                    record = {
                        **existing,
                        **{k: v for k, v in item.items() if v is not None},
                        **{k: v for k, v in info.items() if v is not None},
                        "video_id": vid,
                        "channel_id": channel_id,
                        "last_seen_at": now if vid in metadata else existing.get(
                            "last_seen_at"),
                    }
                    if vid in metadata:
                        record["availability"] = "available"
                        record["unavailable_reason"] = None
                    else:
                        record["availability"] = "unavailable"
                        record["unavailable_reason"] = (
                            "YouTube returned no item for this video. It may be "
                            "deleted, private to another account, or restricted.")
                        record["last_missing_at"] = now
                    videos[vid] = record
                document["videos"] = videos
                self._save(document)

            end = _today()
            start = end - timedelta(days=max(7, min(MAX_SYNC_DAYS, days)) - 1)
            if job:
                job.update(progress=25.0,
                           message="Fetching daily channel analytics...")
            channel_rows, channel_avail = self._metric_groups(
                token, dimensions="day", start=start, end=end)
            metric_unavailable = sorted(
                [m for m, s in channel_avail.items() if s != "available"])
            self._store_channel_days(channel_id, channel_rows, channel_avail,
                                     start, end)

            video_avail: Dict[str, str] = {}
            video_synced = 0
            available_video_ids = [vid for vid in video_ids if vid in metadata]
            if available_video_ids:
                if job:
                    job.update(progress=45.0,
                               message="Fetching per-video analytics...")
                for offset in range(0, len(available_video_ids),
                                    VIDEO_DAY_BATCH):
                    batch = available_video_ids[offset:
                                                offset + VIDEO_DAY_BATCH]
                    batch_rows, batch_avail = self._metric_groups(
                        token, dimensions="day,video", start=start, end=end,
                        filters="video==" + ",".join(batch))
                    for metric, state in batch_avail.items():
                        if state != "available":
                            video_avail[metric] = "unsupported"
                    self._store_video_days(channel_id, batch, batch_rows,
                                           batch_avail, start, end)
                    video_synced += len(batch)
                    if job:
                        pct = 45.0 + 35.0 * min(1.0, (offset + len(batch))
                                                / len(available_video_ids))
                        job.update(progress=pct,
                                   message=f"Video analytics {video_synced}/"
                                           f"{len(available_video_ids)}...")

            if include_retention:
                if job:
                    job.update(progress=82.0,
                               message="Checking audience retention...")
                self._sync_retention(token, channel_id, end)

            finished = _now_iso()
            with self._lock:
                document = self._load()
                self._set_sync(
                    document,
                    state=("partial" if metric_unavailable or missing else
                           "success"),
                    last_success_at=finished,
                    last_finished_at=finished,
                    last_error=None,
                    job_id=None,
                    videos_total=len(video_ids),
                    videos_synced=video_synced,
                    videos_unavailable=len(missing),
                    metrics_unavailable=metric_unavailable,
                    video_metrics_unavailable=sorted(video_avail),
                    period={"start": _date_text(start), "end": _date_text(end)},
                    retry_count=0,
                    next_retry_at=None,
                )
                self._save(document)
            if job:
                job.update(progress=100.0,
                           message=f"Analytics synced: {len(video_ids)} video(s)")
            return self.status()
        except AnalyticsApiError as exc:
            LOGGER.warning("Analytics sync failed: %s", exc)
            self._record_failure(exc)
            raise
        except Exception as exc:  # noqa: BLE001 - persist a useful failure
            LOGGER.exception("Analytics sync crashed")
            wrapped = EngineError(f"{exc.__class__.__name__}: {exc}",
                                  code="ANALYTICS_INTERNAL_ERROR")
            self._record_failure(wrapped)
            raise wrapped from exc

    def _record_failure(self, exc: EngineError) -> None:
        with self._lock:
            document = self._load()
            retry_count = int((document.get("sync") or {}).get("retry_count") or 0)
            retry_count += 1
            delay_min = min(60, 2 ** min(retry_count, 5))
            next_retry = (datetime.now(timezone.utc) + timedelta(
                minutes=delay_min)).replace(microsecond=0).isoformat()
            self._set_sync(
                document, state=("auth_required" if getattr(exc, "code", "") in
                                 ("ANALYTICS_AUTH_REQUIRED", "YT_GRANT_REVOKED",
                                  "YT_NOT_CONNECTED", "ANALYTICS_PERMISSION_REQUIRED")
                                 else "failed"),
                last_finished_at=_now_iso(),
                last_error={"code": getattr(exc, "code", "ANALYTICS_ERROR"),
                            "message": str(exc)},
                retry_count=retry_count,
                next_retry_at=next_retry,
                job_id=None)
            try:
                self._save(document)
            except EngineError:
                LOGGER.exception("Could not persist analytics failure")

    def _store_channel_days(self, channel_id: str, rows: Dict[str, Dict[str, float]],
                            availability: Dict[str, str], start: date,
                            end: date) -> None:
        with self._lock:
            document = self._load()
            snapshots = dict(document.get("snapshots") or {})
            for key, metrics in rows.items():
                day = key.split("|")[0]
                if not _DATE_RE.match(day):
                    continue
                snap_id = _snapshot_id("channel_day", channel_id, "", day, day)
                old = dict(snapshots.get(snap_id) or {})
                merged = {**(old.get("metrics") or {})}
                for metric, value in metrics.items():
                    if value is not None:
                        merged[metric] = _clean_metric(value)
                snapshots[snap_id] = {
                    **old,
                    "id": snap_id,
                    "kind": "channel_day",
                    "channel_id": channel_id,
                    "video_id": None,
                    "date": day,
                    "start_date": day,
                    "end_date": day,
                    "metrics": merged,
                    "availability": {
                        **(old.get("availability") or {}),
                        **{m: ("available" if m in metrics else s)
                           for m, s in availability.items()},
                    },
                    "collected_at": _now_iso(),
                }
            document["snapshots"] = snapshots
            document["period"] = {"start": _date_text(start),
                                  "end": _date_text(end)}
            self._save(document)

    def _store_video_days(self, channel_id: str, ids: List[str],
                          rows: Dict[str, Dict[str, float]],
                          availability: Dict[str, str], start: date,
                          end: date) -> None:
        with self._lock:
            document = self._load()
            snapshots = dict(document.get("snapshots") or {})
            for key, metrics in rows.items():
                parts = key.split("|")
                if len(parts) != 2 or parts[1] not in ids:
                    continue
                day, video_id = parts
                if not _DATE_RE.match(day):
                    continue
                snap_id = _snapshot_id("video_day", channel_id, video_id,
                                       day, day)
                old = dict(snapshots.get(snap_id) or {})
                merged = {**(old.get("metrics") or {})}
                for metric, value in metrics.items():
                    if value is not None:
                        merged[metric] = _clean_metric(value)
                snapshots[snap_id] = {
                    **old,
                    "id": snap_id,
                    "kind": "video_day",
                    "channel_id": channel_id,
                    "video_id": video_id,
                    "date": day,
                    "start_date": day,
                    "end_date": day,
                    "metrics": merged,
                    "availability": {
                        **(old.get("availability") or {}),
                        **{m: ("available" if m in metrics else s)
                           for m, s in availability.items()},
                    },
                    "collected_at": _now_iso(),
                }
            document["snapshots"] = snapshots
            document["period"] = {"start": _date_text(start),
                                  "end": _date_text(end)}
            self._save(document)

    # ------------------------------------------------------------- retention
    def retention(self, video_id: str, days: int = 28,
                  refresh: bool = False) -> Dict[str, Any]:
        if not video_id:
            raise InvalidParamsError("video_id is required")
        end = _today()
        start = end - timedelta(days=max(1, min(365, days)) - 1)
        if not refresh:
            cached = self._find_snapshot("retention", video_id,
                                         _date_text(start), _date_text(end))
            if cached:
                return cached
        token = self._token()
        try:
            data = self._analytics_query(
                token,
                metrics=["audienceWatchRatio", "relativeRetentionPerformance"],
                dimensions="elapsedVideoTimeRatio", start=start, end=end,
                filters=f"video=={video_id}")
        except AnalyticsApiError as exc:
            if exc.code == "ANALYTICS_API_ERROR":
                return {"kind": "retention", "video_id": video_id,
                        "start_date": _date_text(start),
                        "end_date": _date_text(end),
                        "availability": "unsupported",
                        "detail": "The API does not expose retention for this "
                                  "video/report.",
                        "points": []}
            raise
        points = []
        for row in self._rows(data):
            elapsed = _num(row.get("elapsedVideoTimeRatio"))
            ratio = _num(row.get("audienceWatchRatio"))
            relative = _num(row.get("relativeRetentionPerformance"))
            if elapsed is None:
                continue
            points.append({"elapsed_ratio": elapsed,
                           "audience_watch_ratio": ratio,
                           "relative_retention": relative})
        snapshot = {
            "id": _snapshot_id("retention", str(
                (self._load().get("channel") or {}).get("id") or ""),
                                video_id, _date_text(start),
                               _date_text(end)),
            "kind": "retention",
            "video_id": video_id,
            "start_date": _date_text(start),
            "end_date": _date_text(end),
            "availability": "available" if points else "no_data",
            "points": points,
            "collected_at": _now_iso(),
            "metric": "audienceWatchRatio",
        }
        with self._lock:
            document = self._load()
            document.setdefault("snapshots", {})[snapshot["id"]] = snapshot
            self._save(document)
        return snapshot

    def _sync_retention(self, token: str, channel_id: str, end: date) -> None:
        """Best effort for the most-viewed recent videos; failures are noted."""
        start = end - timedelta(days=27)
        candidates = self._video_totals(channel_id, start, end)
        top = sorted((v for v in candidates if v.get("metrics", {}).get("views")),
                     key=lambda v: v["metrics"]["views"], reverse=True)
        for video in top[:RETENTION_VIDEOS]:
            try:
                self.retention(str(video["video_id"]), days=28, refresh=True)
            except EngineError as exc:
                LOGGER.info("Retention unavailable for %s: %s",
                            video.get("video_id"), exc)

    # -------------------------------------------------------------- read/agg
    def _snapshots(self, document: Dict[str, Any], kind: str) -> List[Dict]:
        return [snapshot for snapshot in
                (document.get("snapshots") or {}).values()
                if isinstance(snapshot, dict) and snapshot.get("kind") == kind]

    def _find_snapshot(self, kind: str, video_id: str, start: str,
                       end: str) -> Optional[Dict[str, Any]]:
        document = self._load()
        snap_id = _snapshot_id(kind, str((document.get("channel") or {}).get(
            "id") or ""), video_id, start, end)
        return (document.get("snapshots") or {}).get(snap_id)

    @staticmethod
    def _aggregate(rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
        """Sum additive metrics; weight averages by views; track availability."""
        metrics: Dict[str, float] = {}
        availability: Dict[str, str] = {}
        duration_total = 0.0
        percentage_total = 0.0
        weighted_views = 0.0
        count = 0
        for snapshot in rows:
            count += 1
            values = snapshot.get("metrics") or {}
            for metric in SUMMABLE:
                value = _num(values.get(metric))
                if value is not None:
                    metrics[metric] = metrics.get(metric, 0.0) + value
            view_value = _num(values.get("views"))
            duration = _num(values.get("averageViewDuration"))
            percentage = _num(values.get("averageViewPercentage"))
            if view_value is not None:
                weighted_views += view_value
                if duration is not None:
                    duration_total += duration * view_value
                if percentage is not None:
                    percentage_total += percentage * view_value
            for metric, state in (snapshot.get("availability") or {}).items():
                if state != "available":
                    availability[metric] = state
        if weighted_views > 0:
            if duration_total:
                metrics["averageViewDuration"] = round(
                    duration_total / weighted_views, 2)
            if percentage_total:
                metrics["averageViewPercentage"] = round(
                    percentage_total / weighted_views, 4)
        for metric in SUMMABLE | WEIGHTED_BY_VIEWS:
            if metric not in metrics:
                availability.setdefault(metric, "unavailable")
        return {
            "metrics": {key: _clean_metric(value)
                        for key, value in metrics.items()},
            "availability": availability,
            "observed_days": count,
        }

    def _channel_totals(self, document: Dict[str, Any], start: date,
                        end: date) -> Dict[str, Any]:
        start_s, end_s = _date_text(start), _date_text(end)
        rows = [
            row for row in self._snapshots(document, "channel_day")
            if start_s <= str(row.get("date") or "") <= end_s
        ]
        return self._aggregate(rows)

    def _video_totals(self, channel_id: str, start: date,
                      end: date) -> List[Dict[str, Any]]:
        document = self._load()
        start_s, end_s = _date_text(start), _date_text(end)
        videos = document.get("videos") or {}
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for snapshot in self._snapshots(document, "video_day"):
            video_id = str(snapshot.get("video_id") or "")
            day = str(snapshot.get("date") or "")
            if video_id and start_s <= day <= end_s:
                grouped.setdefault(video_id, []).append(snapshot)
        totals: List[Dict[str, Any]] = []
        for video_id, rows in grouped.items():
            meta = dict(videos.get(video_id) or {})
            aggregated = self._aggregate(rows)
            totals.append({
                "video_id": video_id,
                **meta,
                "metrics": aggregated["metrics"],
                "video_availability": meta.get("availability"),
                "availability": aggregated["availability"],
                "observed_days": aggregated["observed_days"],
            })
        for video_id, meta in videos.items():
            if video_id not in grouped:
                totals.append({
                    "video_id": video_id,
                    **dict(meta),
                    "metrics": {},
                    "video_availability": meta.get("availability"),
                    "availability": {"views": "unavailable"},
                    "observed_days": 0,
                })
        return totals

    def _previous(self, document: Dict[str, Any], start: date,
                  end: date) -> Dict[str, Any]:
        return self._channel_totals(document, start, end)

    @staticmethod
    def _change(current: Optional[float], previous: Optional[float]) -> Dict[str, Any]:
        if current is None or previous is None:
            return {"value": None, "pct": None,
                    "reason": "No comparable value for the previous period."}
        delta = current - previous
        pct = (delta / previous * 100.0) if previous else None
        return {"value": _clean_metric(delta),
                "pct": (round(pct, 1) if pct is not None else None),
                "reason": None if previous else
                "Previous value was zero; percentage change is undefined."}

    def dashboard(self, period_days: int = 28, custom_start: str = "",
                  custom_end: str = "") -> Dict[str, Any]:
        start, end, prev_start, prev_end = _period(
            int(period_days or 28), custom_start, custom_end)
        document = self._load()
        channel = document.get("channel") or {}
        current = self._channel_totals(document, start, end)
        previous = self._channel_totals(document, prev_start, prev_end)
        videos = self._video_totals(channel.get("id") or "", start, end)
        previous_videos = {
            row["video_id"]: row for row in
            self._video_totals(channel.get("id") or "", prev_start, prev_end)
        }
        project_names = {
            str(p.get("id")): str(p.get("title") or p.get("name") or p.get("id"))
            for p in (self.projects.list_projects() or [])
        }
        topics = self._project_topics()
        categories = self._project_categories()
        video_rows = []
        for row in videos:
            prev = previous_videos.get(row["video_id"]) or {}
            current_views = _num((row.get("metrics") or {}).get("views"))
            previous_views = _num((prev.get("metrics") or {}).get("views"))
            views = current_views or 0
            engagement = None
            if views:
                engagement = round((
                    float((row.get("metrics") or {}).get("likes") or 0)
                    + float((row.get("metrics") or {}).get("comments") or 0)
                    + float((row.get("metrics") or {}).get("shares") or 0)
                ) / views * 100.0, 2)
            video_rows.append({
                **row,
                "project_name": project_names.get(str(row.get("project_id")),
                                                  row.get("project_id") or ""),
                "topic": topics.get(str(row.get("project_id"))),
                "category": categories.get(str(row.get("project_id"))),
                "engagement_rate": engagement,
                "growth": self._change(current_views, previous_views),
                "previous_views": previous_views,
            })
        groups = self._groups(video_rows)
        insights = self._insights(video_rows, groups, start, end, current,
                                  previous)
        trends = self._trends(document, start, end)
        retention = None
        top = next((row for row in sorted(
            video_rows, key=lambda item: (item.get("metrics") or {}).get(
                "views") or 0, reverse=True) if (row.get("metrics") or {}).get(
                    "views")), None)
        if top:
            retention = self._find_snapshot("retention", top["video_id"],
                                             _date_text(end - timedelta(days=27)),
                                             _date_text(end))
        sync = document.get("sync") or {}
        payload = {
            "channel": channel,
            "period": {
                "days": None if custom_start else int(period_days),
                "start": _date_text(start), "end": _date_text(end),
                "previous_start": _date_text(prev_start),
                "previous_end": _date_text(prev_end),
                "label": (f"{_date_text(start)} to {_date_text(end)}"
                          if custom_start else f"Last {period_days} days"),
            },
            "overview": {
                "channel_total": {
                    key: current["metrics"].get(key)
                    for key in ("views", "likes", "comments", "shares",
                                "estimatedMinutesWatched", "averageViewDuration",
                                "averageViewPercentage", "subscribersGained",
                                "subscribersLost")
                },
                "availability": current["availability"],
                "previous": {
                    key: previous["metrics"].get(key)
                    for key in ("views", "likes", "comments", "shares",
                                "estimatedMinutesWatched", "averageViewDuration",
                                "averageViewPercentage", "subscribersGained",
                                "subscribersLost")
                },
                "change": {
                    key: self._change(current["metrics"].get(key),
                                      previous["metrics"].get(key))
                    for key in ("views", "likes", "comments", "shares",
                                "estimatedMinutesWatched", "averageViewDuration",
                                "subscribersGained", "subscribersLost")
                },
                "published_videos": len(video_rows),
                "observed_days": current["observed_days"],
                "lifetime_public": {
                    "views": channel.get("public_views"),
                    "subscribers": (None if channel.get("hidden_subscribers")
                                    else channel.get("public_subscribers")),
                    "videos": channel.get("public_videos"),
                },
                "source": "YouTube Analytics API (period) + Data API (lifetime)",
            },
            "videos": video_rows,
            "projects": groups["projects"],
            "topics": groups["topics"],
            "categories": groups["categories"],
            "periods": groups["periods"],
            "trends": trends,
            "insights": insights,
            "retention": retention,
            "sync": sync,
            "empty": not video_rows and current["observed_days"] == 0,
            "generated_at": _now_iso(),
        }
        _atomic_write(self.dashboard_cache_path, payload)
        return payload

    def _project_topics(self) -> Dict[str, str]:
        topics: Dict[str, str] = {}
        try:
            projects = self.projects.list_projects() or []
        except Exception:  # noqa: BLE001
            return topics
        for project in projects:
            project_id = str(project.get("id") or "")
            if not project_id:
                continue
            try:
                document = self.research.get(project_id)
            except Exception:  # noqa: BLE001 - analytics is best effort
                continue
            records = document.get("topics") or []
            if records:
                topics[project_id] = str(records[0].get("title") or "")
        return topics

    def _project_categories(self) -> Dict[str, str]:
        """Use the project's existing content preset as its category.

        NoClip has no separate category field, so this reuses the established
        framing preset rather than inventing a taxonomy.
        """
        categories: Dict[str, str] = {}
        try:
            projects = self.projects.list_projects() or []
        except Exception:  # noqa: BLE001
            return categories
        for project in projects:
            project_id = str(project.get("id") or "")
            if not project_id:
                continue
            try:
                detail = self.projects.get(project_id)
            except Exception:  # noqa: BLE001
                continue
            framing = detail.get("framing") or {}
            preset = str(framing.get("content_preset") or "general")
            categories[project_id] = preset
        return categories

    @staticmethod
    def _groups(videos: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
        def group(key: str) -> List[Dict[str, Any]]:
            buckets: Dict[str, Dict[str, Any]] = {}
            for video in videos:
                label = str(video.get(key) or "Unassigned")
                bucket = buckets.setdefault(label, {
                    "label": label, "video_ids": [], "views": 0,
                    "likes": 0, "comments": 0, "shares": 0,
                    "watch_minutes": 0, "projects": set(),
                })
                bucket["video_ids"].append(video["video_id"])
                metrics = video.get("metrics") or {}
                for target, source in (("views", "views"), ("likes", "likes"),
                                       ("comments", "comments"),
                                       ("shares", "shares")):
                    bucket[target] += float(metrics.get(source) or 0)
                bucket["watch_minutes"] += float(
                    metrics.get("estimatedMinutesWatched") or 0)
                if video.get("project_id"):
                    bucket["projects"].add(str(video["project_id"]))
            results = []
            for bucket in buckets.values():
                bucket["projects"] = sorted(bucket["projects"])
                bucket["videos"] = len(bucket["video_ids"])
                bucket["engagement_rate"] = (
                    round((bucket["likes"] + bucket["comments"]
                           + bucket["shares"]) / bucket["views"] * 100.0, 2)
                    if bucket["views"] else None)
                results.append(bucket)
            return sorted(results, key=lambda row: row["views"], reverse=True)

        def by_period() -> List[Dict[str, Any]]:
            buckets: Dict[str, Dict[str, Any]] = {}
            for video in videos:
                published = str(video.get("published_at") or "")
                label = published[:7] if len(published) >= 7 else "Undated"
                bucket = buckets.setdefault(label, {
                    "label": label, "video_ids": [], "views": 0,
                    "likes": 0, "comments": 0, "shares": 0,
                    "watch_minutes": 0, "projects": set(),
                })
                bucket["video_ids"].append(video["video_id"])
                metrics = video.get("metrics") or {}
                for target in ("views", "likes", "comments", "shares"):
                    bucket[target] += float(metrics.get(target) or 0)
                bucket["watch_minutes"] += float(
                    metrics.get("estimatedMinutesWatched") or 0)
                if video.get("project_id"):
                    bucket["projects"].add(str(video["project_id"]))
            results = []
            for bucket in buckets.values():
                bucket["projects"] = sorted(bucket["projects"])
                bucket["videos"] = len(bucket["video_ids"])
                bucket["engagement_rate"] = (
                    round((bucket["likes"] + bucket["comments"]
                           + bucket["shares"]) / bucket["views"] * 100.0, 2)
                    if bucket["views"] else None)
                results.append(bucket)
            return sorted(results, key=lambda row: row["label"], reverse=True)

        return {"projects": group("project_name"), "topics": group("topic"),
                "categories": group("category"),
                "periods": by_period()}

    def _trends(self, document: Dict[str, Any], start: date,
                end: date) -> List[Dict[str, Any]]:
        rows = [row for row in self._snapshots(document, "channel_day")
                if _date_text(start) <= str(row.get("date") or "") <=
                _date_text(end)]
        by_day: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            day = str(row.get("date") or "")
            if not day:
                continue
            bucket = by_day.setdefault(day, {"date": day, "views": 0,
                                             "likes": 0, "comments": 0,
                                             "shares": 0,
                                             "watch_minutes": 0})
            metrics = row.get("metrics") or {}
            for key, source in (("views", "views"), ("likes", "likes"),
                                ("comments", "comments"),
                                ("shares", "shares")):
                bucket[key] += float(metrics.get(source) or 0)
            bucket["watch_minutes"] += float(
                metrics.get("estimatedMinutesWatched") or 0)
        return [by_day[key] for key in sorted(by_day)]

    def _insights(self, videos: List[Dict[str, Any]],
                  groups: Dict[str, List[Dict[str, Any]]], start: date,
                  end: date, current: Dict[str, Any],
                  previous: Dict[str, Any]) -> List[Dict[str, Any]]:
        period = f"{_date_text(start)} to {_date_text(end)}"
        insights: List[Dict[str, Any]] = []
        visible = [v for v in videos if (v.get("metrics") or {}).get("views")]
        if len(visible) < 2:
            return [{
                "id": "insufficient-videos", "title": "Insufficient video data",
                "detail": "At least two videos with views in this period are "
                          "needed to compare performance.",
                "period": period, "calculation": "Count of videos with views.",
                "evidence": {"video_ids": [v["video_id"] for v in visible]},
                "confidence": "insufficient_data",
            }]
        total_views = sum(float((v.get("metrics") or {}).get("views") or 0)
                          for v in visible)
        avg_engagement = sum(
            float(v.get("engagement_rate") or 0) * float(
                (v.get("metrics") or {}).get("views") or 0)
            for v in visible) / total_views if total_views else 0
        top = max(visible, key=lambda v: (v.get("metrics") or {}).get(
            "views") or 0)
        insights.append({
            "id": "top-views",
            "title": f"Most viewed: {top.get('title') or top['video_id']}",
            "detail": (f"{int((top.get('metrics') or {}).get('views') or 0):,} "
                       "views in the selected period."),
            "period": period,
            "calculation": "Largest sum of views for one video in the period.",
            "evidence": {"video_ids": [top["video_id"]],
                         "project_ids": [top.get("project_id")] if
                         top.get("project_id") else []},
            "confidence": "high",
        })
        strong = [v for v in visible
                  if (v.get("engagement_rate") or 0) > avg_engagement * 1.5
                  and float((v.get("metrics") or {}).get("views") or 0) >= 10]
        if strong:
            best = max(strong, key=lambda v: v.get("engagement_rate") or 0)
            insights.append({
                "id": "strong-engagement",
                "title": f"Strong engagement: {best.get('title') or best['video_id']}",
                "detail": (f"Engagement {best.get('engagement_rate')}% vs the "
                           f"{round(avg_engagement, 2)}% view-weighted average. "
                           "This is a comparison, not a cause."),
                "period": period,
                "calculation": "(likes + comments + shares) / views × 100, "
                               "compared with the view-weighted average.",
                "evidence": {"video_ids": [v["video_id"] for v in strong[:5]],
                             "project_ids": [best.get("project_id")] if
                             best.get("project_id") else []},
                "confidence": "medium",
            })
        losing = []
        for video in visible:
            growth = video.get("growth") or {}
            previous_value = video.get("previous_views")
            if previous_value and previous_value >= 10 and growth.get("pct") is not None \
                    and growth["pct"] <= -50:
                losing.append(video)
        if losing:
            insights.append({
                "id": "losing-momentum",
                "title": f"{len(losing)} video(s) lost at least half their views",
                "detail": ("Current-period views are at most 50% of the "
                           "previous equivalent period for these videos."),
                "period": period,
                "calculation": "(current views - previous views) / previous "
                               "views × 100 ≤ -50; previous views ≥ 10.",
                "evidence": {"video_ids": [v["video_id"] for v in losing[:5]]},
                "confidence": "medium",
            })
        current_avd = _num((current.get("metrics") or {}).get(
            "averageViewDuration"))
        previous_avd = _num((previous.get("metrics") or {}).get(
            "averageViewDuration"))
        if previous_avd is not None and previous_avd > 0:
            change = (current_avd - previous_avd) / previous_avd * 100
            if abs(change) >= 10:
                insights.append({
                    "id": "average-view-duration-change",
                    "title": "Average view duration changed",
                    "detail": f"{round(change, 1)}% versus the previous period.",
                    "period": period,
                    "calculation": "View-weighted averageViewDuration change.",
                    "evidence": {}, "confidence": "medium",
                })
        topic_rows = [row for row in groups.get("topics") or []
                      if row.get("label") not in ("Unassigned", "None")]
        if topic_rows and total_views:
            best_topic = topic_rows[0]
            insights.append({
                "id": "topic-performance",
                "title": f"Topic with most views: {best_topic['label']}",
                "detail": (f"{int(best_topic['views']):,} views across "
                           f"{best_topic['videos']} linked video(s)."),
                "period": period,
                "calculation": "Sum of linked video views grouped by the "
                               "project's first saved research topic.",
                "evidence": {"video_ids": best_topic["video_ids"][:5],
                             "project_ids": best_topic["projects"][:5]},
                "confidence": "medium",
            })
        return insights

    # --------------------------------------------------------------- startup
    def status(self) -> Dict[str, Any]:
        with self._status_lock:
            cached_at, cached = self._status_cache
            if cached and time.time() - cached_at < 30:
                return dict(cached)
            document = self._load()
            channel = document.get("channel") or {}
            sync = document.get("sync") or {}
            configured = bool(self.youtube.configured())
            connected = False
            status_detail = ""
            if configured:
                try:
                    yt = self.youtube.status()
                    connected = yt.get("status") == "connected"
                    status_detail = str(yt.get("detail") or "")
                except EngineError as exc:
                    status_detail = str(exc)
            elif channel.get("id"):
                # Historical data remains readable after a disconnect.
                connected = False
            result = {
                "configured": configured,
                "connected": connected,
                "status_detail": status_detail,
                "channel": channel,
                "sync": sync,
                "videos_tracked": len(document.get("videos") or {}),
                "snapshots": len(document.get("snapshots") or {}),
                "store": self.store_path,
                "permissions": {
                    "analytics_read": "yt-analytics.readonly",
                    "video_read": "youtube.readonly",
                    "upload": "youtube.upload",
                    "monetary": False,
                },
            }
            self._status_cache = (time.time(), result)
            return result

    def start_sync(self, *, auto: bool = False) -> Dict[str, Any]:
        """Start one background sync; never occupies the heavy-job slot."""
        document = self._load()
        sync = document.get("sync") or {}
        if self._sync_lock.locked() or sync.get("state") == "running":
            return {"started": False, "reason": "already_running",
                    "status": self.status()}
        if not self.youtube.configured():
            raise EngineError(
                "Connect a YouTube channel before syncing analytics.",
                code="YT_NOT_CONFIGURED")
        # Mark the durable state before dispatch: a very fast failure must not
        # be overwritten by a late "running" write from this caller.
        with self._lock:
            document = self._load()
            if (document.get("sync") or {}).get("state") == "running":
                return {"started": False, "reason": "already_running",
                        "status": self.status()}
            self._set_sync(document, state="running", job_id=None,
                           last_started_at=_now_iso(), last_error=None,
                           next_retry_at=None)
            self._save(document)
        try:
            job = self.jobs.start_background(
                "analytics_sync", "_youtube_analytics",
                lambda running: self.sync(running, days=MAX_SYNC_DAYS),
                message="Syncing YouTube analytics...", category="analytics")
        except EngineError:
            with self._lock:
                document = self._load()
                self._set_sync(document, state="failed", job_id=None,
                               last_error={"code": "ANALYTICS_DISPATCH_FAILED",
                                           "message": "The background sync could "
                                                      "not be started."})
                self._save(document)
            raise
        with self._lock:
            document = self._load()
            if (document.get("sync") or {}).get("state") == "running":
                self._set_sync(document, job_id=job["id"])
                self._save(document)
        return {"started": True, "job": job, "status": self.status()}

    def start_scheduler(self) -> None:
        if self._scheduler is not None:
            return
        self._scheduler = threading.Thread(target=self._scheduler_loop,
                                           name="analytics-sync", daemon=True)
        self._scheduler.start()

    def stop_scheduler(self) -> None:
        self._stop.set()

    def _scheduler_loop(self) -> None:
        # Initial retry shortly after startup, then every 30 seconds.
        time.sleep(8)
        while not self._stop.is_set():
            try:
                self._maybe_auto_sync()
            except Exception:  # noqa: BLE001 - a scheduler must not die
                LOGGER.exception("Analytics scheduler pass failed")
            self._stop.wait(30)

    def _maybe_auto_sync(self) -> None:
        document = self._load()
        sync = document.get("sync") or {}
        if not self.youtube.configured():
            return
        if self._sync_lock.locked() or sync.get("state") == "running":
            return
        if sync.get("state") in ("auth_required",):
            return
        retry_at = str(sync.get("next_retry_at") or "")
        if retry_at:
            try:
                if datetime.fromisoformat(retry_at) > datetime.now(timezone.utc):
                    return
            except ValueError:
                pass
        last = str(sync.get("last_success_at") or "")
        if last:
            try:
                last_dt = datetime.fromisoformat(last)
                if (datetime.now(timezone.utc) - last_dt).total_seconds() < 6 * 3600:
                    return
            except ValueError:
                pass
        # Don't auto-start when no channel was ever connected.
        try:
            if self.youtube.status().get("status") != "connected":
                return
        except EngineError:
            return
        self.start_sync(auto=True)
