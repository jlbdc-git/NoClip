"""Phase 7 — campaign profiles.

A campaign is the reusable publishing profile a clip is checked against:
platform, target duration, hashtags, disclosures, branding and the
**authorization** of the underlying footage. Everything lives in
`<data_root>/campaigns/campaigns.json` (schema v1, atomic writes) — one file,
no database, consistent with the phase's local-first posture.

Design notes:
- Attach/detach is recorded on BOTH sides: the campaign lists `project_ids`
  and the project's `project.json` gains a `campaign_id`. A project belongs
  to at most one campaign; the compliance engine resolves the profile from
  the project, which is where a clip lives.
- Deleting a campaign detaches its projects first (the project keeps its
  clips, edits and renders — only the profile link goes).
- Text fields are bounded and campaign names run through the same filename
  sanitiser as project names.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError, NotFoundError

LOGGER = logging.getLogger("engine.campaigns")

CAMPAIGNS_SCHEMA_VERSION = 1

PLATFORMS = ("tiktok", "youtube_shorts", "instagram_reels", "facebook_reels",
             "x", "linkedin", "generic")

AUTHORIZATIONS = ("own", "licensed", "authorized", "unknown")

#: UNKNOWN is the honest default for imported footage nobody has vouched for.
DEFAULT_AUTHORIZATION = "unknown"

_NAME_MAX = 80
_HASHTAG_MAX = 12
_HASHTAG_RE = re.compile(r"^#[A-Za-z0-9_]{1,49}$")

_UPDATEABLE = {"name", "platform", "durations", "hashtags", "disclosure",
               "branding", "authorization", "notes", "captions_required"}


def _now_iso() -> str:
    """UTC timestamp matching project.json's format.

    This machine's wall clock advances in ~0.5 ms quanta, so back-to-back
    calls can return the IDENTICAL timestamp regardless of format string —
    ordering must never rely on created_at being unique (see
    list_campaigns, which tie-breaks by store position).
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_campaign_id() -> str:
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    return f"c{stamp}-{secrets.token_hex(3)}"


def _clean_hashtag(raw: str) -> str:
    tag = str(raw or "").strip()
    if not tag:
        raise InvalidParamsError("hashtags must be non-empty strings")
    if not tag.startswith("#"):
        tag = f"#{tag}"
    if not _HASHTAG_RE.match(tag):
        raise InvalidParamsError(
            f"Invalid hashtag '{tag[:50]}': use # followed by letters, "
            "numbers or underscores (max 49 chars)")
    return tag


class CampaignService:
    """CRUD + attach/detach for campaign profiles."""

    def __init__(self, storage_service, projects_service):
        self._storage = storage_service
        self._projects = projects_service
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ paths
    @property
    def campaigns_dir(self) -> str:
        return paths.safe_join(self._storage.data_root, "campaigns")

    @property
    def store_path(self) -> str:
        return os.path.join(self.campaigns_dir, "campaigns.json")

    # ------------------------------------------------------------- read/write
    def _load(self) -> Dict[str, Any]:
        path = self.store_path
        if not os.path.isfile(path):
            return {"schema_version": CAMPAIGNS_SCHEMA_VERSION, "campaigns": []}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise EngineError(f"campaigns.json is unreadable: {exc}",
                              code="CAMPAIGNS_CORRUPT") from exc
        if not isinstance(data, dict) or not isinstance(data.get("campaigns"), list):
            raise EngineError("campaigns.json has no campaign list",
                              code="CAMPAIGNS_CORRUPT")
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        paths.ensure_dir(self.campaigns_dir)
        tmp = self.store_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, self.store_path)

    # ------------------------------------------------------------------- read
    def list_campaigns(self) -> List[Dict[str, Any]]:
        """Newest-first list.

        Sorted by created_at descending. Equal timestamps (the wall clock
        here has ~0.5 ms resolution, so back-to-back creates tie) fall back
        to store position: campaigns.json is written append-only, so a later
        position is a later creation. Ties then resolve newest-first even
        when the clock cannot separate the two stamps.
        """
        out: List[Dict[str, Any]] = []
        for raw in self._load().get("campaigns") or []:
            try:
                out.append(self._public(copy.deepcopy(raw)))
            except EngineError as exc:
                LOGGER.warning("Campaign %s unreadable: %s", raw.get("id"), exc)
                out.append({
                    "id": str(raw.get("id") or "?"),
                    "name": str(raw.get("name") or "?"),
                    "status": "corrupt",
                    "error": str(exc),
                })
        ranked = sorted(
            enumerate(out),
            key=lambda item: (item[1].get("created_at") or "", item[0]))
        return [entry for _, entry in reversed(ranked)]

    def get(self, campaign_id: str) -> Dict[str, Any]:
        campaign = self._find(campaign_id)
        return self._public(copy.deepcopy(campaign))

    def _find(self, campaign_id: str) -> Dict[str, Any]:
        for raw in self._load().get("campaigns") or []:
            if raw.get("id") == campaign_id:
                return raw
        raise NotFoundError(f"Campaign not found: {campaign_id}")

    # ----------------------------------------------------------------- create
    def create(self, name: str, platform: str = "generic",
               durations: Optional[List[float]] = None,
               hashtags: Optional[List[str]] = None,
               disclosure: str = "",
               branding: Optional[Dict[str, Any]] = None,
               authorization: str = DEFAULT_AUTHORIZATION,
               notes: str = "", captions_required: bool = False) -> Dict[str, Any]:
        profile = self._validated_profile(
            name=name, platform=platform, durations=durations,
            hashtags=hashtags, disclosure=disclosure, branding=branding,
            authorization=authorization, notes=notes,
            captions_required=captions_required)
        with self._lock:
            data = self._load()
            campaign = {
                "id": _new_campaign_id(),
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
                "project_ids": [],
                **profile,
            }
            data["campaigns"].append(campaign)
            self._save(data)
        LOGGER.info("Created campaign %s (%s, %s)",
                    campaign["id"], campaign["name"], campaign["platform"])
        return self._public(campaign)

    # ----------------------------------------------------------------- update
    def update(self, campaign_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        unknown = sorted(set(updates) - _UPDATEABLE)
        if unknown:
            raise InvalidParamsError(f"Cannot update field(s): {', '.join(unknown)}")
        with self._lock:
            data = self._load()
            campaign = next((c for c in data["campaigns"]
                             if c.get("id") == campaign_id), None)
            if campaign is None:
                raise NotFoundError(f"Campaign not found: {campaign_id}")
            merged = self._validated_profile(
                name=updates.get("name", campaign.get("name")),
                platform=updates.get("platform", campaign.get("platform")),
                durations=updates.get("durations", campaign.get("durations")),
                hashtags=updates.get("hashtags", campaign.get("hashtags")),
                disclosure=updates.get("disclosure", campaign.get("disclosure")),
                branding=updates.get("branding", campaign.get("branding")),
                authorization=updates.get("authorization",
                                          campaign.get("authorization")),
                notes=updates.get("notes", campaign.get("notes")),
                captions_required=updates.get("captions_required",
                                              campaign.get("captions_required", False)),
            )
            campaign.update(merged)
            campaign["updated_at"] = _now_iso()
            self._save(data)
        return self._public(copy.deepcopy(campaign))

    # ----------------------------------------------------------------- delete
    def delete(self, campaign_id: str) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
            before = len(data["campaigns"])
            campaign = next((c for c in data["campaigns"]
                             if c.get("id") == campaign_id), None)
            if campaign is None:
                raise NotFoundError(f"Campaign not found: {campaign_id}")
            data["campaigns"] = [c for c in data["campaigns"]
                                 if c.get("id") != campaign_id]
            self._save(data)
        for project_id in list(campaign.get("project_ids") or []):
            try:
                project = self._projects.get(project_id)
                if project.get("campaign_id") == campaign_id:
                    self._projects.set_campaign_meta(project_id, None)
            except EngineError:
                # The project is gone or unreadable; the link dies with it.
                LOGGER.warning("Detach skipped for missing project %s", project_id)
        LOGGER.info("Deleted campaign %s (%s)", campaign_id, campaign.get("name"))
        return {"id": campaign_id, "name": campaign.get("name"),
                "detached_projects": len(campaign.get("project_ids") or []),
                "removed": before - len(data["campaigns"])}

    # -------------------------------------------------------- attach / detach
    def attach(self, campaign_id: str, project_id: str) -> Dict[str, Any]:
        """Attach a project to a campaign (one campaign per project).

        Attaching a project that belongs to another campaign detaches it there
        first, so the mapping stays a strict function project → campaign.
        """
        project = self._projects.get(project_id)  # validates the project
        previous = project.get("campaign_id")
        if previous and previous != campaign_id:
            self._detach_id(previous, project_id)
        with self._lock:
            data = self._load()
            campaign = next((c for c in data["campaigns"]
                             if c.get("id") == campaign_id), None)
            if campaign is None:
                raise NotFoundError(f"Campaign not found: {campaign_id}")
            if project_id not in (campaign.get("project_ids") or []):
                campaign.setdefault("project_ids", []).append(project_id)
                campaign["updated_at"] = _now_iso()
                self._save(data)
        self._projects.set_campaign_meta(project_id, campaign_id)
        return self.get(campaign_id)

    def detach(self, campaign_id: str, project_id: str) -> Dict[str, Any]:
        self._projects.get(project_id)  # validates the project
        removed = self._detach_id(campaign_id, project_id)
        if removed:
            self._projects.set_campaign_meta(project_id, None)
        return self.get(campaign_id)

    def _detach_id(self, campaign_id: str, project_id: str) -> bool:
        """Detach without project validation (delete/attach use it)."""
        with self._lock:
            data = self._load()
            campaign = next((c for c in data["campaigns"]
                             if c.get("id") == campaign_id), None)
            if campaign is None:
                return False
            ids = campaign.get("project_ids") or []
            if project_id not in ids:
                return False
            campaign["project_ids"] = [p for p in ids if p != project_id]
            campaign["updated_at"] = _now_iso()
            self._save(data)
        return True

    # ------------------------------------------------------------- validation
    def _validated_profile(self, *, name, platform, durations, hashtags,
                           disclosure, branding, authorization, notes,
                           captions_required
                           ) -> Dict[str, Any]:
        try:
            safe_name = paths.sanitize_filename(str(name or ""))
        except ValueError as exc:
            raise InvalidParamsError(f"Invalid campaign name: {exc}") from exc

        platform = str(platform or "generic")
        if platform not in PLATFORMS:
            raise InvalidParamsError(f"platform must be one of {sorted(PLATFORMS)}")

        if durations in (None, []):
            clean_durations: List[float] = []
        else:
            if not isinstance(durations, list):
                raise InvalidParamsError("durations must be a list of seconds")
            clean_durations = []
            for raw in durations:
                try:
                    value = round(float(raw), 1)
                except (TypeError, ValueError):
                    raise InvalidParamsError(
                        f"durations entry {raw!r} is not a number") from None
                if not 1.0 <= value <= 600.0:
                    raise InvalidParamsError(
                        "durations must be between 1 and 600 seconds")
                clean_durations.append(value)

        if hashtags in (None, []):
            clean_tags: List[str] = []
        else:
            if not isinstance(hashtags, list):
                raise InvalidParamsError("hashtags must be a list of strings")
            clean_tags = [_clean_hashtag(tag) for tag in hashtags[:_HASHTAG_MAX]]
            if len(set(t.lower() for t in clean_tags)) != len(clean_tags):
                raise InvalidParamsError("hashtags must be unique (case-insensitive)")

        branding = branding or {}
        if not isinstance(branding, dict):
            raise InvalidParamsError("branding must be an object")
        clean_branding = {
            "handle": str(branding.get("handle") or "").strip()[:80],
            "color": str(branding.get("color") or "").strip()[:20],
        }
        if branding.get("logo_text"):
            clean_branding["logo_text"] = str(branding["logo_text"])[:80]

        authorization = str(authorization or DEFAULT_AUTHORIZATION)
        if authorization not in AUTHORIZATIONS:
            raise InvalidParamsError(
                f"authorization must be one of {sorted(AUTHORIZATIONS)}")

        return {
            "name": safe_name,
            "platform": platform,
            "durations": clean_durations,
            "hashtags": clean_tags,
            "disclosure": str(disclosure or "")[:200],
            "branding": clean_branding,
            "authorization": authorization,
            "notes": str(notes or "")[:2000],
            "captions_required": bool(captions_required),
        }

    def _public(self, campaign: Dict[str, Any]) -> Dict[str, Any]:
        """Store shape → API shape (never leak internals, add derived fields)."""
        return {
            "id": campaign["id"],
            "name": campaign.get("name"),
            "platform": campaign.get("platform"),
            "durations": campaign.get("durations") or [],
            "hashtags": campaign.get("hashtags") or [],
            "disclosure": campaign.get("disclosure") or "",
            "branding": campaign.get("branding") or {},
            "authorization": campaign.get("authorization") or DEFAULT_AUTHORIZATION,
            "notes": campaign.get("notes") or "",
            "captions_required": bool(campaign.get("captions_required")),
            "project_ids": list(campaign.get("project_ids") or []),
            "created_at": campaign.get("created_at"),
            "updated_at": campaign.get("updated_at"),
        }
