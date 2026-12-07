"""Controlled autonomous creator planning over NoClip's existing services.

The autonomous layer owns goals, opportunity evaluation, policy limits, plan
audit and monitoring. It does not own a second research, ranking, render,
review, publication or analytics store:

- research uses ResearchEngine/ResearchService;
- candidates and scores use RankingService;
- execution uses WorkflowService and its durable queue/recovery;
- content approval uses the canonical ReviewService;
- publishing and analytics stay inside the workflow's existing stages.

Storage: <data_root>/autonomy/{goals,plans,activity}.json, atomically written.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError, NotFoundError

LOGGER = logging.getLogger("engine.autonomy")

SCHEMA_VERSION = 1
MAX_ACTIVITY = 300
MAX_PLANS = 200
RESEARCH_WAIT_S = 180.0
PLAN_STATUSES = (
    "PROPOSED", "RESEARCHING", "PLANNING", "AWAITING_PLAN_APPROVAL",
    "RUNNING", "WAITING_FOR_APPROVAL", "PAUSED", "FAILED", "COMPLETED",
    "CANCELLED",
)
AUTONOMY_LEVELS = {
    1: {
        "name": "Assisted",
        "description": "NoClip recommends topics and plans; you start execution.",
        "auto_research": False,
        "auto_start": False,
        "auto_retry": False,
    },
    2: {
        "name": "Supervised automation",
        "description": "NoClip researches and prepares a workflow; you approve the plan and the rendered output.",
        "auto_research": True,
        "auto_start": False,
        "auto_retry": False,
    },
    3: {
        "name": "Conditional autonomy",
        "description": "NoClip researches, plans and executes within limits, then stops at the content approval gate.",
        "auto_research": True,
        "auto_start": True,
        "auto_retry": True,
    },
    4: {
        "name": "Extended autonomy",
        "description": "NoClip may also apply safe retries within policy; canonical content approval is still required.",
        "auto_research": True,
        "auto_start": True,
        "auto_retry": True,
    },
}
SAFE_RETRY_CODES = {
    "RESEARCH_JOB_FAILED", "RENDER_TIMEOUT", "RENDER_FAILED",
    "RENDER_OUTPUT_MISSING", "WORKFLOW_STAGE_CRASH",
    "WORKFLOW_CRASH",
}
_TERMINAL = {"FAILED", "COMPLETED", "CANCELLED"}
_PRIORITY_WEIGHTS = {
    "Goal relevance": 0.35,
    "Evidence quality": 0.30,
    "Production feasibility": 0.20,
    "Content diversity": 0.15,
    "Historical performance": 0.15,
}
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"


def _atomic_json(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".autonomy-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError) as exc:
        LOGGER.error("Unreadable autonomy file %s: %s", path, exc)
        return None


def _text(value: Any, limit: int = 1000) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _text_list(value: Any, limit: int = 40) -> List[str]:
    if isinstance(value, str):
        value = [item.strip() for item in value.split(",")]
    if not isinstance(value, list):
        return []
    result: List[str] = []
    for item in value[:limit]:
        text = _text(item, 120)
        if text and text not in result:
            result.append(text)
    return result


def _secret_key(key: Any) -> bool:
    lowered = str(key).lower()
    if lowered in {"token", "password", "secret", "authorization",
                   "client_secret", "refresh_token", "access_token",
                   "api_key", "apikey"}:
        return True
    return lowered.endswith(("_token", "_secret", "_password", "_api_key",
                             "_apikey", "_credential", "_credentials"))


def _reject_credentials(value: Any, label: str = "goals") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if _secret_key(key):
                raise InvalidParamsError(
                    f"{label} must not contain credentials ({key})")
            _reject_credentials(item, label)
    elif isinstance(value, list):
        for item in value:
            _reject_credentials(item, label)


def _int(value: Any, default: int, low: int, high: int, label: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise InvalidParamsError(f"{label} must be a number") from None
    if parsed < low or parsed > high:
        raise InvalidParamsError(f"{label} must be {low}-{high}")
    return parsed


def _tokens(value: Any) -> set[str]:
    text = _text(value, 2000).lower()
    return {word for word in re.findall(r"[a-z0-9][a-z0-9'-]{2,}", text)
            if word not in {"the", "and", "for", "with", "from", "this", "that",
                            "your", "you", "into", "about", "how", "what",
                            "video", "videos", "content"}}


def _overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / float(len(left | right))


def _default_goals() -> Dict[str, Any]:
    return {
        "enabled": True,
        "niche": "",
        "audience": "",
        "language": "en",
        "formats": ["top5"],
        "preferred_duration_s": 60,
        "publishing_frequency": "weekly",
        "platforms": ["youtube"],
        "tone": "informative",
        "prioritize": [],
        "avoid": [],
        "quality_requirements": "",
        "research_requirements": {
            "min_sources": 1,
            "min_evidence": 0,
            "require_verified_claims": False,
        },
        "resources": {
            "allow_rendering": True,
            "max_concurrent_jobs": 1,
        },
        "autonomy_level": 1,
        "publish_after_approval": False,
        "policy": {
            "max_retries": 1,
            "daily_research_limit": 3,
            "daily_production_limit": 2,
            "max_concurrent_jobs": 1,
            "auto_retry_safe": True,
            "publishing_authorization": "canonical",
        },
    }


def _merge_goals(current: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    merged = _default_goals()
    for key, value in (current or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key].update(value)
        else:
            merged[key] = value
    for key, value in (payload or {}).items():
        if key in ("research_requirements", "resources", "policy") and \
                isinstance(value, dict):
            merged[key] = {**merged.get(key, {}), **value}
        else:
            merged[key] = value
    return merged


def _clean_goals(raw: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    _reject_credentials(raw)
    merged = _merge_goals(current, raw)
    level = _int(merged.get("autonomy_level"), 1, 1, 4, "autonomy_level")
    research = merged.get("research_requirements") or {}
    resources = merged.get("resources") or {}
    policy = merged.get("policy") or {}
    authorization = _text(policy.get("publishing_authorization") or
                          "canonical", 40).lower()
    if authorization != "canonical":
        raise InvalidParamsError(
            "Only canonical approval publishing is supported. A workflow "
            "cannot bypass Review & Approval.")
    goals = {
        "enabled": merged.get("enabled", True) is not False,
        "niche": _text(merged.get("niche"), 300),
        "audience": _text(merged.get("audience"), 300),
        "language": _text(merged.get("language") or "en", 40),
        "formats": _text_list(merged.get("formats"), 8) or ["top5"],
        "preferred_duration_s": _int(
            merged.get("preferred_duration_s"), 60, 10, 3600,
            "preferred_duration_s"),
        "publishing_frequency": _text(
            merged.get("publishing_frequency") or "weekly", 80),
        "platforms": _text_list(merged.get("platforms"), 8) or ["youtube"],
        "tone": _text(merged.get("tone") or "informative", 120),
        "prioritize": _text_list(merged.get("prioritize"), 30),
        "avoid": _text_list(merged.get("avoid"), 30),
        "quality_requirements": _text(merged.get("quality_requirements"), 2000),
        "research_requirements": {
            "min_sources": _int(research.get("min_sources"), 1, 0, 20,
                                "min_sources"),
            "min_evidence": _int(research.get("min_evidence"), 0, 0, 20,
                                 "min_evidence"),
            "require_verified_claims": (
                research.get("require_verified_claims") is True),
        },
        "resources": {
            "allow_rendering": resources.get("allow_rendering") is not False,
            "max_concurrent_jobs": _int(
                resources.get("max_concurrent_jobs"), 1, 1, 4,
                "max_concurrent_jobs"),
        },
        "autonomy_level": level,
        "publish_after_approval": merged.get("publish_after_approval") is True,
        "policy": {
            "max_retries": _int(policy.get("max_retries"), 1, 0, 5,
                                "max_retries"),
            "daily_research_limit": _int(
                policy.get("daily_research_limit"), 3, 0, 24,
                "daily_research_limit"),
            "daily_production_limit": _int(
                policy.get("daily_production_limit"), 2, 0, 12,
                "daily_production_limit"),
            "max_concurrent_jobs": _int(
                policy.get("max_concurrent_jobs"), 1, 1, 4,
                "max_concurrent_jobs"),
            "auto_retry_safe": policy.get("auto_retry_safe") is not False,
            "publishing_authorization": "canonical",
        },
    }
    return goals


class AutonomousService:
    """Creator goals, opportunity planning and controlled workflow execution."""

    def __init__(self, settings, projects, workflows, research, research_engine,
                 rankings, reviews, publications, analytics, assets, jobs):
        self.settings = settings
        self.projects = projects
        self.workflows = workflows
        self.research = research
        self.research_engine = research_engine
        self.rankings = rankings
        self.reviews = reviews
        self.publications = publications
        self.analytics = analytics
        self.assets = assets
        self.jobs = jobs
        self._lock = threading.RLock()
        self._activity_lock = threading.Lock()
        self._threads: Dict[str, threading.Thread] = {}
        self._pending_starts: Dict[str, bool] = {}
        self._stop = threading.Event()
        self._closing = False
        self._ensure()
        self._recover()

    def close(self) -> None:
        """Stop plan workers and wait for their final activity writes.

        Plan threads are daemons so a normal process exit cannot hang, but a
        caller that removes the workspace immediately after closing the engine
        (tests, portable shutdown) must not race a late activity.json write.
        """
        with self._lock:
            self._closing = True
            self._stop.set()
            threads = list(self._threads.values())
        deadline = time.monotonic() + 15.0
        for thread in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)
        # Activity writes take the same lock, so acquiring it after the joins
        # proves no write is in flight when the caller removes the workspace.
        with self._activity_lock:
            pass

    def has_live_threads(self) -> bool:
        with self._lock:
            return any(thread.is_alive() for thread in self._threads.values())

    # ----------------------------------------------------------------- paths
    @property
    def root(self) -> str:
        return os.path.join(self.settings.data_root, "autonomy")

    def _goals_path(self) -> str:
        return os.path.join(self.root, "goals.json")

    def _plans_path(self) -> str:
        return os.path.join(self.root, "plans.json")

    def _activity_path(self) -> str:
        return os.path.join(self.root, "activity.json")

    def _ensure(self) -> None:
        os.makedirs(self.root, exist_ok=True)
        if not os.path.isfile(self._goals_path()):
            _atomic_json(self._goals_path(), {
                "schema_version": SCHEMA_VERSION,
                "goals": _default_goals(), "updated_at": _now_iso(),
            })
        if not os.path.isfile(self._plans_path()):
            _atomic_json(self._plans_path(), {
                "schema_version": SCHEMA_VERSION, "items": [],
                "updated_at": _now_iso(),
            })
        if not os.path.isfile(self._activity_path()):
            _atomic_json(self._activity_path(), {
                "schema_version": SCHEMA_VERSION, "items": [],
                "updated_at": _now_iso(),
            })

    def _load_goals(self) -> Dict[str, Any]:
        document = _read_json(self._goals_path()) or {}
        raw = document.get("goals")
        if not isinstance(raw, dict):
            raw = _default_goals()
        return _clean_goals(raw, {})

    def _save_goals(self, goals: Dict[str, Any]) -> None:
        _atomic_json(self._goals_path(), {
            "schema_version": SCHEMA_VERSION, "goals": goals,
            "updated_at": _now_iso(),
        })

    def _load_plans(self) -> Dict[str, Any]:
        document = _read_json(self._plans_path()) or {}
        if not isinstance(document.get("items"), list):
            document = {"schema_version": SCHEMA_VERSION, "items": [],
                        "updated_at": _now_iso()}
        document.setdefault("schema_version", SCHEMA_VERSION)
        return document

    def _save_plans(self, document: Dict[str, Any]) -> None:
        document["schema_version"] = SCHEMA_VERSION
        document["updated_at"] = _now_iso()
        _atomic_json(self._plans_path(), document)

    def _activity(self) -> Dict[str, Any]:
        document = _read_json(self._activity_path()) or {}
        if not isinstance(document.get("items"), list):
            document = {"schema_version": SCHEMA_VERSION, "items": [],
                        "updated_at": _now_iso()}
        return document

    def _record(self, kind: str, message: str, **fields: Any) -> Dict[str, Any]:
        entry = {
            "id": _new_id("act"),
            "type": kind,
            "message": _text(message, 800),
            "at": _now_iso(),
            **{key: value for key, value in fields.items() if value is not None},
        }
        with self._activity_lock:
            document = self._activity()
            document["items"].insert(0, entry)
            document["items"] = document["items"][:MAX_ACTIVITY]
            document["schema_version"] = SCHEMA_VERSION
            document["updated_at"] = _now_iso()
            _atomic_json(self._activity_path(), document)
        return entry

    def activity(self, limit: int = 100) -> Dict[str, Any]:
        items = self._activity().get("items") or []
        return {"activity": items[:max(1, min(int(limit or 100), MAX_ACTIVITY))],
                "count": len(items)}

    # ----------------------------------------------------------------- goals
    def goals(self) -> Dict[str, Any]:
        goals = self._load_goals()
        return {
            "goals": goals,
            "level": {
                "value": goals["autonomy_level"],
                **AUTONOMY_LEVELS[goals["autonomy_level"]],
            },
            "levels": [
                {"value": value, **meta}
                for value, meta in sorted(AUTONOMY_LEVELS.items())
            ],
            "publishing": {
                "authorization": "canonical",
                "message": "Publishing always requires canonical approval. "
                           "Autonomy cannot bypass Review & Approval.",
            },
        }

    def save_goals(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise InvalidParamsError("goals must be an object")
        goals = _clean_goals(payload, self._load_goals())
        self._save_goals(goals)
        self._record("goals_saved", "Creator goals saved",
                     level=goals["autonomy_level"])
        return self.goals()

    # ---------------------------------------------------------------- plans
    @staticmethod
    def _plan_public(plan: Dict[str, Any]) -> Dict[str, Any]:
        out = json.loads(json.dumps(plan, ensure_ascii=False))
        return out

    def _find(self, document: Dict[str, Any], plan_id: str) -> Dict[str, Any]:
        for item in document.get("items") or []:
            if str(item.get("id")) == plan_id:
                return item
        raise NotFoundError(f"Unknown autonomy plan: {plan_id}")

    def _get(self, plan_id: str) -> Dict[str, Any]:
        return self._find(self._load_plans(), plan_id)

    def _update(self, plan_id: str, **fields: Any) -> Dict[str, Any]:
        with self._lock:
            document = self._load_plans()
            plan = self._find(document, plan_id)
            for key, value in fields.items():
                if value is not None:
                    plan[key] = value
            plan["updated_at"] = _now_iso()
            self._save_plans(document)
            return plan

    def _update_from_automation(self, plan_id: str,
                                **fields: Any) -> Dict[str, Any]:
        """Write workflow progress without overwriting a user stop.

        Pause/cancel share the plan record with the workflow loop. A step can
        finish at the same moment the user pauses; the user's intent must win.
        Cancelling is the only transition allowed to replace a paused state.
        """
        with self._lock:
            document = self._load_plans()
            plan = self._find(document, plan_id)
            current = str(plan.get("status") or "")
            requested = str(fields.get("status") or "")
            if current in ("PAUSED", "CANCELLED") and requested != "CANCELLED":
                return plan
            for key, value in fields.items():
                if value is not None:
                    plan[key] = value
            plan["updated_at"] = _now_iso()
            self._save_plans(document)
            return plan

    def _append_correction(self, plan_id: str,
                           correction: Dict[str, Any]) -> None:
        with self._lock:
            document = self._load_plans()
            plan = self._find(document, plan_id)
            plan.setdefault("corrections", []).append(correction)
            plan["updated_at"] = _now_iso()
            self._save_plans(document)

    def _count_today(self, project_id: str, with_workflow: bool = False) -> int:
        prefix = _today()
        return sum(
            1 for item in self._load_plans().get("items") or []
            if str(item.get("project_id")) == project_id
            and str(item.get("created_at") or "").startswith(prefix)
            and (not with_workflow or item.get("workflow_id"))
        )

    def _active_count(self) -> int:
        return sum(1 for item in self._load_plans().get("items") or []
                   if item.get("status") in (
                       "RESEARCHING", "PLANNING", "RUNNING"))

    def _sync_plan(self, plan: Dict[str, Any]) -> Dict[str, Any]:
        workflow_id = str(plan.get("workflow_id") or "")
        if not workflow_id:
            return plan
        project_id = str(plan.get("project_id") or "")
        try:
            workflow = self.workflows.get(project_id, workflow_id)["workflow"]
        except Exception as exc:
            monitor = {
                "workflow_id": workflow_id,
                "status": "UNAVAILABLE",
                "error": {"code": "WORKFLOW_LOST", "message": str(exc)},
            }
            if plan.get("status") not in _TERMINAL:
                plan["status"] = "FAILED"
                plan["error"] = {
                    "code": "WORKFLOW_LOST",
                    "message": "The workflow record no longer exists.",
                    "retry_safe": False,
                    "requires_user_action": "Inspect the project and create a "
                                            "new plan if needed.",
                }
            plan["monitor"] = monitor
            return plan
        status = str(workflow.get("status") or "")
        monitor = {
            "workflow_id": workflow_id,
            "status": status,
            "current_stage": workflow.get("current_stage"),
            "progress": workflow.get("progress") or {},
            "error": workflow.get("error"),
            "render_id": None,
            "review_status": None,
        }
        render_stage = next((stage for stage in workflow.get("stages") or []
                             if stage.get("id") == "render"), {})
        render_id = str((render_stage.get("result") or {}).get("render_id") or "")
        if render_id:
            monitor["render_id"] = render_id
            try:
                review = self.reviews.get(project_id, "clip", render_id) or {}
                monitor["review_status"] = review.get("status")
            except Exception:
                pass
        plan["monitor"] = monitor
        if status == "WAITING_FOR_APPROVAL":
            plan["status"] = "WAITING_FOR_APPROVAL"
        elif status == "PAUSED":
            if plan.get("status") != "AWAITING_PLAN_APPROVAL":
                plan["status"] = "PAUSED"
        elif status == "FAILED":
            plan["status"] = "FAILED"
            plan["error"] = workflow.get("error")
        elif status == "COMPLETED":
            plan["status"] = "COMPLETED"
            plan["error"] = None
        elif status == "CANCELLED":
            plan["status"] = "CANCELLED"
        elif status in ("QUEUED", "RUNNING") and plan.get("status") not in (
                "AWAITING_PLAN_APPROVAL",):
            plan["status"] = "RUNNING"
        return plan

    def _sync_all(self) -> Dict[str, Any]:
        with self._lock:
            document = self._load_plans()
            changed = False
            for plan in document.get("items") or []:
                before = json.dumps(plan, sort_keys=True, default=str)
                self._sync_plan(plan)
                if json.dumps(plan, sort_keys=True, default=str) != before:
                    changed = True
            if changed:
                self._save_plans(document)
            return document

    def list_plans(self, project_id: str = "") -> Dict[str, Any]:
        if project_id:
            self.projects.get(project_id)
        document = self._sync_all()
        items = [item for item in document.get("items") or []
                 if not project_id or item.get("project_id") == project_id]
        items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
        return {"plans": [self._plan_public(item) for item in items],
                "count": len(items)}

    def get_plan(self, plan_id: str) -> Dict[str, Any]:
        plan = self._sync_plan(self._get(plan_id))
        project_id = str(plan.get("project_id") or "")
        artifacts: Dict[str, Any] = {}
        workflow_id = str(plan.get("workflow_id") or "")
        if workflow_id:
            try:
                artifacts = self.workflows.get(project_id, workflow_id).get(
                    "artifacts") or {}
            except Exception:
                artifacts = {}
        return {"plan": self._plan_public(plan), "artifacts": artifacts}

    def create_plan(self, project_id: str, query: str = "",
                    provider: str = "", auto_run: Optional[bool] = None,
                    name: str = "") -> Dict[str, Any]:
        self.projects.get(project_id)
        goals = self._load_goals()
        if not goals.get("enabled", True):
            raise EngineError("Autonomous planning is disabled in Creator Goals.",
                              code="AUTONOMY_DISABLED")
        level = int(goals["autonomy_level"])
        meta = AUTONOMY_LEVELS[level]
        if auto_run is None:
            auto_run = bool(meta["auto_research"])
        if auto_run:
            self._check_limits(project_id, goals)
        text = _text(query or " ".join(
            [goals.get("niche") or ""] + (goals.get("prioritize") or [])), 400)
        title = _text(name, 200) or f"Autonomous plan: {text or 'creator goals'}"
        now = _now_iso()
        plan = {
            "id": _new_id("ap"),
            "project_id": project_id,
            "name": title,
            "query": text,
            "provider": _text(provider, 100),
            "autonomy_level": level,
            "autonomy_name": meta["name"],
            "status": "PROPOSED",
            "goals_snapshot": goals,
            "opportunities": [],
            "selected_candidate": None,
            "topic_id": None,
            "search_id": None,
            "ranking_id": None,
            "workflow_id": None,
            "monitor": None,
            "error": None,
            "retry_count": 0,
            "corrections": [],
            "decisions": [],
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            document = self._load_plans()
            document["items"].insert(0, plan)
            document["items"] = document["items"][:MAX_PLANS]
            self._save_plans(document)
        self._record("plan_created", f"Plan created: {title}",
                     plan_id=plan["id"], project_id=project_id, level=level)
        if auto_run:
            start = level >= 3
            self._start(plan["id"], start_workflow=start)
        return {"plan": self._plan_public(plan)}

    def _check_limits(self, project_id: str,
                      goals: Dict[str, Any]) -> None:
        policy = goals.get("policy") or {}
        research_limit = int(policy.get("daily_research_limit") or 0)
        production_limit = int(policy.get("daily_production_limit") or 0)
        if research_limit and self._count_today(project_id) >= research_limit:
            raise EngineError(
                f"Daily research limit reached ({research_limit}).",
                code="AUTONOMY_RESEARCH_LIMIT")
        if production_limit and self._count_today(
                project_id, with_workflow=True) >= production_limit:
            raise EngineError(
                f"Daily production limit reached ({production_limit}).",
                code="AUTONOMY_PRODUCTION_LIMIT")
        limit = int((goals.get("policy") or {}).get("max_concurrent_jobs") or 1)
        if self._active_count() >= limit:
            raise EngineError(
                f"Maximum concurrent autonomous work ({limit}) is already "
                "running.", code="AUTONOMY_CONCURRENCY_LIMIT")

    def _start(self, plan_id: str, start_workflow: bool) -> None:
        with self._lock:
            if self._closing:
                return
            current = self._threads.get(plan_id)
            if current is not None and current.is_alive():
                self._pending_starts[plan_id] = start_workflow
                return
            thread = threading.Thread(
                target=self._run_plan_thread,
                args=(plan_id, start_workflow),
                name=f"autonomy-{plan_id[:12]}", daemon=True)
            self._threads[plan_id] = thread
            thread.start()

    def run_plan(self, plan_id: str) -> Dict[str, Any]:
        plan = self._get(plan_id)
        if plan.get("status") == "CANCELLED":
            raise EngineError("This plan was cancelled.", code="PLAN_CANCELLED")
        if plan.get("workflow_id"):
            self._start_workflow_only(plan_id)
        else:
            plan = self._update(plan_id, status="RESEARCHING", error=None)
            self._record("plan_run", "Manual execution started",
                         plan_id=plan_id, project_id=plan.get("project_id"))
            self._start(plan_id, start_workflow=True)
        return self.get_plan(plan_id)

    def approve_plan(self, plan_id: str, reviewer: str = "user") -> Dict[str, Any]:
        plan = self._get(plan_id)
        if plan.get("status") != "AWAITING_PLAN_APPROVAL":
            raise EngineError(
                "This plan is not waiting for plan approval.",
                code="PLAN_NOT_AWAITING_APPROVAL")
        self._append_decision(plan_id, "plan_approved", reviewer,
                              "Autonomous plan approved")
        self._start_workflow_only(plan_id)
        return self.get_plan(plan_id)

    def _append_decision(self, plan_id: str, decision: str, reviewer: str,
                         note: str) -> None:
        with self._lock:
            document = self._load_plans()
            plan = self._find(document, plan_id)
            plan.setdefault("decisions", []).append({
                "decision": decision, "reviewer": _text(reviewer, 100) or "user",
                "note": _text(note, 500), "at": _now_iso(),
            })
            plan["updated_at"] = _now_iso()
            self._save_plans(document)
        self._record(decision, f"Plan {decision.replace('_', ' ')}",
                     plan_id=plan_id, reviewer=reviewer)

    def _start_workflow_only(self, plan_id: str) -> None:
        plan = self._get(plan_id)
        workflow_id = str(plan.get("workflow_id") or "")
        if not workflow_id:
            raise EngineError("This plan has no workflow yet.",
                              code="PLAN_WORKFLOW_REQUIRED")
        self._update(plan_id, status="RUNNING", error=None)
        self._start(plan_id, start_workflow=False)
        self._record("workflow_run", "Autonomous workflow started",
                     plan_id=plan_id, project_id=plan.get("project_id"),
                     workflow_id=workflow_id)

    def pause_plan(self, plan_id: str) -> Dict[str, Any]:
        plan = self._get(plan_id)
        workflow_id = str(plan.get("workflow_id") or "")
        if workflow_id:
            try:
                self.workflows.pause(plan["project_id"], workflow_id)
            except EngineError as exc:
                if exc.code != "WORKFLOW_NOT_PAUSABLE":
                    raise
        if plan.get("status") not in _TERMINAL:
            self._update(plan_id, status="PAUSED")
        self._record("plan_paused", "Autonomous plan paused", plan_id=plan_id)
        return self.get_plan(plan_id)

    def resume_plan(self, plan_id: str) -> Dict[str, Any]:
        plan = self._sync_plan(self._get(plan_id))
        if plan.get("status") in ("COMPLETED", "CANCELLED"):
            raise EngineError("A completed/cancelled plan cannot be resumed.",
                              code="PLAN_TERMINAL")
        if plan.get("workflow_id"):
            try:
                workflow = self.workflows.get(
                    plan["project_id"], plan["workflow_id"])["workflow"]
                if workflow.get("status") == "FAILED" and bool(
                        (workflow.get("error") or {}).get("retry_safe", True)):
                    self.workflows.retry(plan["project_id"],
                                         plan["workflow_id"],
                                         background=False)
            except Exception:
                LOGGER.info("Could not prepare workflow retry for %s",
                            plan_id, exc_info=True)
            self._start_workflow_only(plan_id)
        else:
            self.run_plan(plan_id)
        self._record("plan_resumed", "Autonomous plan resumed", plan_id=plan_id)
        return self.get_plan(plan_id)

    def cancel_plan(self, plan_id: str) -> Dict[str, Any]:
        plan = self._get(plan_id)
        workflow_id = str(plan.get("workflow_id") or "")
        if workflow_id:
            try:
                self.workflows.cancel(plan["project_id"], workflow_id)
            except Exception:
                LOGGER.info("Could not cancel workflow %s", workflow_id,
                            exc_info=True)
        self._update(plan_id, status="CANCELLED", error={
            "code": "CANCELLED", "message": "Cancelled by user.",
            "retry_safe": True,
            "requires_user_action": "Create a new plan to continue.",
        })
        self._record("plan_cancelled", "Autonomous plan cancelled",
                     plan_id=plan_id, project_id=plan.get("project_id"))
        return self.get_plan(plan_id)

    def review_plan(self, plan_id: str, decision: str,
                    reviewer: str = "user", note: str = "") -> Dict[str, Any]:
        plan = self._sync_plan(self._get(plan_id))
        workflow_id = str(plan.get("workflow_id") or "")
        if not workflow_id:
            raise EngineError("This plan has no rendered workflow to review.",
                              code="PLAN_WORKFLOW_REQUIRED")
        workflow = self.workflows.get(plan["project_id"], workflow_id)["workflow"]
        render_stage = next((stage for stage in workflow.get("stages") or []
                             if stage.get("id") == "render"), {})
        render_id = str((render_stage.get("result") or {}).get("render_id") or "")
        if not render_id:
            raise EngineError("This plan has no rendered output yet.",
                              code="RENDER_REQUIRED")
        record = self.reviews.decide(
            plan["project_id"], "clip", render_id, decision, reviewer, note,
            source="autonomous")
        self._append_decision(plan_id, f"content_{record.get('status')}",
                              reviewer, note)
        if record.get("status") == "approved":
            self._update(plan_id, status="RUNNING", error=None)
            self._start(plan_id, start_workflow=False)
        elif record.get("status") in ("rejected", "needs_revision"):
            self._update(plan_id, status="FAILED", error={
                "code": "REVIEW_REJECTED",
                "message": f"Canonical review is {record.get('status')}.",
                "retry_safe": False,
                "requires_user_action": "Revise the content and create a new "
                                        "review; the previous render remains.",
                "artifacts_preserved": True,
                "stage": "review",
            })
        return self.get_plan(plan_id)

    def _run_plan_thread(self, plan_id: str, start_workflow: bool) -> None:
        try:
            current = self._get(plan_id)
            if current.get("workflow_id") and \
                    current.get("status") == "RUNNING":
                self._run_workflow_loop(plan_id)
            else:
                self._execute_plan(plan_id, start_workflow)
        except EngineError as exc:
            self._fail_plan(plan_id, exc.code, str(exc),
                            bool(getattr(exc, "details", {}).get(
                                "retry_safe", True)))
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("Autonomous plan crashed")
            self._fail_plan(plan_id, "PLAN_CRASH",
                            f"{exc.__class__.__name__}: {exc}", True)
        finally:
            with self._lock:
                self._threads.pop(plan_id, None)
                pending = self._pending_starts.pop(plan_id, None)
                closing = self._closing
            if pending is not None and not closing:
                self._start(plan_id, pending)

    def _execute_plan(self, plan_id: str, start_workflow: bool) -> None:
        plan = self._get(plan_id)
        if plan.get("status") == "CANCELLED":
            return
        goals = plan.get("goals_snapshot") or self._load_goals()
        project_id = str(plan["project_id"])
        query = str(plan.get("query") or "").strip()
        if not query:
            self._fail_plan(plan_id, "GOAL_QUERY_REQUIRED",
                            "Set a niche or research query in Creator Goals.",
                            True)
            return
        self._update(plan_id, status="RESEARCHING", error=None)
        self._record("research_started", f"Research started: {query}",
                     plan_id=plan_id, project_id=project_id)
        existing_search = None
        search_id = str(plan.get("search_id") or "")
        topic_id = str(plan.get("topic_id") or "")
        if search_id and topic_id:
            existing_search = next(
                (item for item in self.research.get(project_id).get(
                    "searches") or []
                 if str(item.get("id")) == search_id and
                 item.get("status") in ("completed", "partial")
                 and item.get("results")), None)
        if existing_search is not None:
            search = existing_search
        else:
            search, topic_id = self._run_research(
                project_id, plan_id, query,
                str(plan.get("provider") or ""), goals)
        current = self._get(plan_id)
        if current.get("status") == "CANCELLED":
            return
        self._update(plan_id, search_id=search.get("id"), topic_id=topic_id,
                     status="PLANNING")
        self._record("research_completed",
                     f"Research completed with {len(search.get('results') or [])} result(s)",
                     plan_id=plan_id, project_id=project_id,
                     search_id=search.get("id"))
        opportunities = self._opportunities(project_id, plan_id, goals, search,
                                            topic_id)
        if self._get(plan_id).get("status") == "PAUSED":
            self._record("plan_paused_after_research",
                         "Plan paused after research; resume to continue",
                         plan_id=plan_id, project_id=project_id,
                         search_id=search.get("id"))
            return
        if not opportunities:
            self._update(plan_id, opportunities=[])
            self._fail_plan(
                plan_id, "NO_ELIGIBLE_CONTENT",
                "Research produced no eligible, evidence-backed opportunity "
                "for these goals. No candidate was invented.", True)
            return
        self._update(plan_id, opportunities=opportunities)
        self._record("opportunities_ranked",
                     f"Ranked {len(opportunities)} opportunity(ies)",
                     plan_id=plan_id, project_id=project_id)
        selected = [item for item in opportunities if item.get("eligible")]
        if not selected:
            self._fail_plan(plan_id, "NO_ELIGIBLE_CONTENT",
                            "No opportunity satisfies the configured evidence "
                            "and production requirements.", True)
            return
        ranking = self._build_ranking(project_id, plan_id, goals, topic_id,
                                      selected)
        workflow = self._build_workflow(project_id, plan_id, goals, ranking)
        workflow_id = str(workflow["id"])
        self._update(plan_id, ranking_id=ranking["id"],
                     workflow_id=workflow_id,
                     selected_candidate=selected[0]["id"],
                     status=("RUNNING" if start_workflow
                             else "AWAITING_PLAN_APPROVAL"))
        self._record("workflow_created",
                     f"Workflow prepared with ranking {ranking['id']}",
                     plan_id=plan_id, project_id=project_id,
                     workflow_id=workflow_id)
        if start_workflow:
            self._run_workflow_loop(plan_id)
        else:
            self._record("plan_awaiting_approval",
                         "Autonomous plan is awaiting plan approval",
                         plan_id=plan_id, project_id=project_id,
                         workflow_id=workflow_id)

    def _fail_plan(self, plan_id: str, code: str, message: str,
                   retry_safe: bool) -> None:
        plan = self._get(plan_id)
        if plan.get("status") == "CANCELLED":
            return
        self._update(plan_id, status="FAILED", error={
            "code": code, "message": message, "retry_safe": retry_safe,
            "requires_user_action": (
                "Adjust Creator Goals or add project media/evidence, then "
                "create a new plan."),
            "artifacts_preserved": True,
        })
        self._record("plan_failed", message, plan_id=plan_id, code=code,
                     project_id=plan.get("project_id"))

    # --------------------------------------------------------------- research
    def _run_research(self, project_id: str, plan_id: str, query: str,
                      provider: str, goals: Dict[str, Any]) -> tuple[Dict[str, Any], str]:
        topic = self.research.add(project_id, "topics", {
            "title": query[:300],
            "summary": "Created by the Autonomous Creator planner from Creator "
                       "Goals. Search results are provider data, not verified "
                       "claims.",
        })
        topic_id = str(topic["id"])
        started = self.research_engine.start_search({
            "project_id": project_id,
            "query": query,
            "provider": provider or None,
            "capability": "web_search",
            "limit": 20,
            "topic_id": topic_id,
        })
        job_id = str((started.get("job") or {}).get("id") or "")
        search_id = str(started.get("search_id") or "")
        if not search_id and job_id:
            deadline = time.time() + RESEARCH_WAIT_S
            while time.time() < deadline:
                if self._get(plan_id).get("status") == "CANCELLED":
                    raise EngineError("Research cancelled.", code="PLAN_CANCELLED")
                document = self.research.get(project_id)
                for search in document.get("searches") or []:
                    if str(search.get("job_id") or "") == job_id:
                        search_id = str(search.get("id") or "")
                        break
                if search_id:
                    break
                time.sleep(0.25)
        if not search_id:
            raise EngineError("Research did not create a persisted search.",
                              code="RESEARCH_SEARCH_MISSING")
        deadline = time.time() + RESEARCH_WAIT_S
        search = None
        while time.time() < deadline:
            if self._get(plan_id).get("status") == "CANCELLED":
                raise EngineError("Research cancelled.", code="PLAN_CANCELLED")
            document = self.research.get(project_id)
            search = next((item for item in document.get("searches") or []
                           if str(item.get("id")) == search_id), None)
            if search and search.get("status") in (
                    "completed", "partial", "failed", "cancelled"):
                break
            job = self.jobs.get(job_id) if job_id else {}
            if job.get("status") in ("failed", "lost", "cancelled", "timeout"):
                break
            time.sleep(0.25)
        if not search:
            raise EngineError("The research search record was not persisted.",
                              code="RESEARCH_SEARCH_MISSING")
        if search.get("status") == "failed" or not search.get("results"):
            errors = search.get("errors") or []
            detail = "; ".join(str(item.get("message") or item)
                               for item in errors[:3])
            raise EngineError(
                "Research returned no usable provider results" +
                (f": {detail}" if detail else "."),
                code="NO_RESEARCH_RESULTS")
        sources_added = 0
        for result in search.get("results") or []:
            url = str(result.get("url") or "").strip()
            if not url:
                continue
            try:
                self.research.add_source(project_id, {
                    "title": result.get("title"),
                    "url": url,
                    "publisher": result.get("publisher"),
                    "author": result.get("author"),
                    "published_at": result.get("published_at"),
                    "description": result.get("description"),
                    "source_type": result.get("content_type"),
                    "provider": result.get("provider") or search.get("provider"),
                    "query": search.get("query"),
                    "search_id": search.get("id"),
                    "retrieved_at": result.get("retrieved_at"),
                }, dedupe=True)
                sources_added += 1
            except Exception:
                LOGGER.warning("Could not register autonomous source %s", url,
                               exc_info=True)
        minimum = int((goals.get("research_requirements") or {}).get(
            "min_sources") or 0)
        if sources_added < minimum:
            raise EngineError(
                f"Research registered {sources_added} source(s); Creator Goals "
                f"require at least {minimum}.", code="INSUFFICIENT_RESEARCH")
        return search, topic_id

    # ------------------------------------------------------------ opportunity
    def _historical(self, project_id: str) -> Dict[str, Any]:
        try:
            status = self.analytics.status()
        except Exception as exc:
            return {"available": False, "reason": str(exc), "topics": []}
        if not status.get("configured") or not status.get("connected"):
            return {
                "available": False,
                "reason": "Creator Analytics is not connected; historical "
                          "performance is not used and confidence is reduced.",
                "topics": [],
            }
        try:
            dashboard = self.analytics.dashboard(90)
        except Exception as exc:
            return {"available": False,
                    "reason": f"Analytics could not be read: {exc}",
                    "topics": []}
        return {
            "available": True,
            "reason": "YouTube Analytics topic totals for the last 90 days.",
            "topics": dashboard.get("topics") or [],
            "insights": dashboard.get("insights") or [],
        }

    def _opportunities(self, project_id: str, plan_id: str,
                       goals: Dict[str, Any], search: Dict[str, Any],
                       topic_id: str) -> List[Dict[str, Any]]:
        document = self.research.get(project_id)
        sources = document.get("sources") or []
        evidence = document.get("evidence") or []
        by_url = {str(source.get("url") or ""): source for source in sources}
        by_id = {str(source.get("id")): source for source in sources}
        media = [asset for asset in self.assets.list(project_id)["assets"]
                 if asset.get("status") == "ready"
                 and asset.get("type") in ("imported_media", "original_video")]
        historical = self._historical(project_id)
        previous_titles = []
        try:
            for ranking in self.rankings.list(project_id).get("rankings") or []:
                previous_titles.append(str(ranking.get("title") or ""))
        except Exception:
            pass
        try:
            for workflow in self.workflows.list(project_id).get("workflows") or []:
                previous_titles.append(str(workflow.get("name") or ""))
        except Exception:
            pass
        previous_tokens = [_tokens(title) for title in previous_titles if title]
        goal_tokens = _tokens(" ".join(
            [goals.get("niche") or "", goals.get("audience") or "",
             goals.get("tone") or ""] + list(goals.get("prioritize") or [])))
        avoid_tokens = _tokens(" ".join(goals.get("avoid") or []))
        candidates: List[Dict[str, Any]] = []
        seen = set()
        for result in search.get("results") or []:
            name = _text(result.get("title"), 240)
            url = str(result.get("url") or "")
            key = (name.lower(), url)
            if not name or key in seen:
                continue
            seen.add(key)
            source = by_url.get(url)
            if source is None and url:
                try:
                    source = self.research.add_source(project_id, {
                        "title": result.get("title"), "url": url,
                        "publisher": result.get("publisher"),
                        "author": result.get("author"),
                        "published_at": result.get("published_at"),
                        "description": result.get("description"),
                        "source_type": result.get("content_type"),
                        "provider": result.get("provider") or search.get("provider"),
                        "query": search.get("query"), "search_id": search.get("id"),
                        "retrieved_at": result.get("retrieved_at"),
                    }, dedupe=True)
                    by_url[url] = source
                    by_id[str(source.get("id"))] = source
                except Exception:
                    source = None
            source_ids = [str(source["id"])] if source else []
            evidence_ids = [str(item["id"]) for item in evidence
                            if any(str(sid) in source_ids
                                   for sid in item.get("source_ids") or [])]
            description = _text(result.get("description") or
                                result.get("snippet"), 1500)
            text = f"{name} {description}"
            tokens = _tokens(text)
            avoid_hit = bool(tokens & avoid_tokens)
            overlap = len(tokens & goal_tokens)
            relevance = min(10.0, overlap * 2.5 + (3.0 if overlap else 0.0))
            evidence_score = min(10.0, len(source_ids) * 3.0 +
                                 sum(1 for eid in evidence_ids
                                     if next((e for e in evidence
                                              if str(e.get("id")) == eid
                                              and e.get("quote_verified")), None)
                                     ) * 4.0)
            feasibility = 10.0 if media else 0.0
            diversity = 10.0
            best_previous = 0.0
            for old in previous_tokens:
                best_previous = max(best_previous, _overlap(tokens, old))
            diversity = max(0.0, 10.0 - best_previous * 8.0)
            historical_component = None
            if historical.get("available"):
                for group in historical.get("topics") or []:
                    group_tokens = _tokens(group.get("label") or "")
                    if _overlap(tokens, group_tokens) >= 0.34:
                        views = float(group.get("views") or 0)
                        historical_component = {
                            "value": round(min(10.0, math.log10(views + 1) * 2.5), 2),
                            "basis": f"{int(views)} observed views for topic "
                                     f"'{group.get('label')}' in 90 days.",
                            "observed": True, "confidence": 0.8,
                            "views": int(views), "label": group.get("label"),
                        }
                        break
            components = {
                "Goal relevance": {
                    "value": round(relevance, 2),
                    "basis": f"{overlap} goal/priority keyword(s) occur in the "
                             "provider title or description.",
                    "observed": bool(overlap), "confidence": 0.7,
                },
                "Evidence quality": {
                    "value": round(evidence_score, 2),
                    "basis": f"{len(source_ids)} saved source(s), "
                             f"{len(evidence_ids)} linked evidence item(s).",
                    "observed": bool(source_ids), "confidence": 0.8,
                },
                "Production feasibility": {
                    "value": feasibility,
                    "basis": (f"{len(media)} ready project visual asset(s)." if media
                              else "No ready project visual asset; production "
                                   "cannot use unrelated footage."),
                    "observed": True, "confidence": 1.0,
                },
                "Content diversity": {
                    "value": round(diversity, 2),
                    "basis": (f"Maximum title/name overlap with recent work: "
                              f"{round(best_previous * 100)}%."
                              if previous_titles else
                              "No prior project ranking/workflow title."),
                    "observed": bool(previous_titles), "confidence": 0.6,
                },
            }
            weights = {"Goal relevance": 0.35, "Evidence quality": 0.30,
                       "Production feasibility": 0.20,
                       "Content diversity": 0.15}
            if historical_component:
                components["Historical performance"] = historical_component
                weights["Historical performance"] = 0.15
            total_weight = sum(weights.values())
            score = sum(components[name]["value"] * weight
                        for name, weight in weights.items()) / total_weight
            confidence = sum(weight for name, weight in weights.items()
                             if components[name].get("observed")) / total_weight
            eligible = (bool(source_ids) and
                        (not goals.get("resources", {}).get(
                            "allow_rendering", True) or bool(media)) and
                        not avoid_hit and
                        relevance > 0.0)
            reason = (
                f"Selected because goal relevance {components['Goal relevance']['value']}/10, "
                f"evidence {components['Evidence quality']['value']}/10, "
                f"feasibility {components['Production feasibility']['value']}/10, "
                f"diversity {components['Content diversity']['value']}/10"
                + (f", history {historical_component['value']}/10"
                   if historical_component else
                   "; historical performance unavailable, so confidence is reduced")
                + "."
            )
            candidates.append({
                "id": _new_id("opp"),
                "name": name,
                "description": description,
                "url": url,
                "source_ids": source_ids,
                "evidence_ids": evidence_ids,
                "search_id": search.get("id"),
                "topic_id": topic_id,
                "score": round(score, 2),
                "confidence": round(confidence, 2),
                "components": components,
                "eligible": eligible,
                "avoided": avoid_hit,
                "reason": (f"Excluded: matches an avoided topic ({', '.join(goals.get('avoid') or [])})."
                           if avoid_hit else reason),
            })
        candidates.sort(key=lambda item: (-item["score"], item["name"]))
        return candidates

    def _build_ranking(self, project_id: str, plan_id: str,
                       goals: Dict[str, Any], topic_id: str,
                       opportunities: List[Dict[str, Any]]) -> Dict[str, Any]:
        chosen = opportunities[:min(8, max(1, len(opportunities)))]
        entry_count = min(5, len(chosen))
        chosen = chosen[:entry_count]
        criteria = [
            {"name": "Goal relevance", "weight": 0.35,
             "description": "Keyword overlap with the configured niche, "
                            "audience and priority topics."},
            {"name": "Evidence quality", "weight": 0.30,
             "description": "Saved sources and verified evidence links."},
            {"name": "Production feasibility", "weight": 0.20,
             "description": "Ready project visual assets."},
            {"name": "Content diversity", "weight": 0.15,
             "description": "Difference from recent project titles."},
        ]
        title = _text(goals.get("niche") or "Autonomous ranking", 300)
        ranking = self.rankings.create(project_id, {
            "title": title,
            "topic_id": topic_id,
            "format": "custom",
            "entry_count": entry_count,
            "orientation": "vertical",
            "criteria": criteria,
        })
        ranking_id = str(ranking["id"])
        criteria_by_name = {str(item["name"]): item["id"]
                            for item in ranking.get("criteria") or []}
        explanations: Dict[str, str] = {}
        created = []
        for opportunity in chosen:
            view = self.rankings.add_candidate(project_id, ranking_id, {
                "name": opportunity["name"],
                "description": opportunity["description"],
                "origin": "research",
                "source_ids": opportunity.get("source_ids") or [],
                "evidence_ids": opportunity.get("evidence_ids") or [],
                "discovered_from": {
                    "search_id": opportunity.get("search_id"),
                    "query": _text(self._get(plan_id).get("query"), 400),
                    "url": opportunity.get("url"),
                    "planner": "autonomous",
                },
                "notes": opportunity.get("reason") or "",
            })
            candidate = next(
                item for item in reversed(view.get("candidates") or [])
                if str(item.get("name")) == opportunity["name"])
            candidate_id = str(candidate["id"])
            scores = {}
            for name, criterion_id in criteria_by_name.items():
                component = (opportunity.get("components") or {}).get(name)
                if component and component.get("value") is not None:
                    scores[criterion_id] = component["value"]
            self.rankings.update_candidate(project_id, ranking_id, candidate_id,
                                           {"scores": scores})
            explanations[candidate_id] = opportunity.get("reason") or ""
            created.append((opportunity["score"], candidate_id))
        # Persist the score order explicitly. This is a planner heuristic, not
        # an objective truth; the ranking explanations say so.
        order = [candidate_id for _score, candidate_id in
                 sorted(created, key=lambda item: (-item[0], item[1]))]
        self.rankings.update(project_id, ranking_id,
                             {"explanations": explanations})
        self.rankings.set_order(project_id, ranking_id, order)
        return self.rankings.get(project_id, ranking_id)

    def _build_workflow(self, project_id: str, plan_id: str,
                        goals: Dict[str, Any], ranking: Dict[str, Any]) -> Dict[str, Any]:
        entry = self._get(plan_id)
        publish = bool(goals.get("publish_after_approval")) and \
            "youtube" in [str(item).lower() for item in goals.get("platforms") or []]
        config = {
            "research": {"enabled": False},
            "ranking": {
                "enabled": True, "ranking_id": ranking["id"],
                "title": ranking.get("title"), "format": ranking.get("format"),
                "entry_count": ranking.get("entry_count"),
                "orientation": ranking.get("orientation"),
                "discover": False, "suggest_order": False,
            },
            "production": {"enabled": True, "generate_script": True,
                           "generate_plan": True},
            "render": {"enabled": bool(goals.get("resources", {}).get(
                "allow_rendering", True)), "narration": True,
                "captions": True, "content_preset": "general"},
            "qc": {"enabled": True, "require_pass": True},
            "review": {"enabled": True, "required": True},
            "publish": {"enabled": publish, "title": ranking.get("title"),
                        "description": (
                            f"Planned autonomously from Creator Goals. {entry.get('query') or ''} "
                            "The ranking and its order are editorial judgments."),
                        "tags": [], "category_id": "22", "privacy": "private",
                        "publish_at": ""},
            "analytics": {"enabled": True, "required": False, "sync": True},
        }
        if not config["render"]["enabled"]:
            config["qc"]["enabled"] = False
            config["review"]["enabled"] = False
            config["publish"]["enabled"] = False
        workflow = self.workflows.create(
            project_id, entry.get("name") or "Autonomous workflow",
            template_id="tpl-existing-ranking", config=config)["workflow"]
        return workflow

    def _run_workflow_loop(self, plan_id: str) -> None:
        plan = self._get(plan_id)
        project_id = str(plan["project_id"])
        workflow_id = str(plan.get("workflow_id") or "")
        goals = plan.get("goals_snapshot") or self._load_goals()
        if not workflow_id:
            return
        while True:
            current = self._get(plan_id)
            if current.get("status") in ("CANCELLED", "PAUSED"):
                return
            result = self.workflows.run_now(project_id, workflow_id)
            workflow = result.get("workflow") or {}
            status = str(workflow.get("status") or "")
            self._sync_plan(self._get(plan_id))
            current = self._get(plan_id)
            if current.get("status") in ("CANCELLED", "PAUSED"):
                return
            if status == "WAITING_FOR_APPROVAL":
                self._update_from_automation(
                    plan_id, status="WAITING_FOR_APPROVAL", error=None)
                self._record("content_awaiting_approval",
                             "Autonomous workflow is waiting for canonical "
                             "content approval", plan_id=plan_id,
                             project_id=project_id, workflow_id=workflow_id)
                return
            if status == "COMPLETED":
                self._update_from_automation(
                    plan_id, status="COMPLETED", error=None)
                self._record("plan_completed",
                             "Autonomous workflow completed", plan_id=plan_id,
                             project_id=project_id, workflow_id=workflow_id)
                return
            if status == "CANCELLED":
                self._update(plan_id, status="CANCELLED")
                return
            if status in ("FAILED", "PAUSED"):
                error = workflow.get("error") or {}
                code = str(error.get("code") or status)
                retry_safe = bool(error.get("retry_safe", True))
                retry_count = int(self._get(plan_id).get("retry_count") or 0)
                max_retries = int((goals.get("policy") or {}).get(
                    "max_retries") or 0)
                can_retry = (
                    status == "FAILED" and retry_safe and
                    code in SAFE_RETRY_CODES and retry_count < max_retries and
                    bool((goals.get("policy") or {}).get("auto_retry_safe", True))
                    and int(plan.get("autonomy_level") or 1) >= 3)
                if can_retry:
                    self._append_correction(plan_id, {
                        "error": {"code": code,
                                  "message": error.get("message")},
                        "proposed": "Retry the safe failed workflow stage",
                        "retry_number": retry_count + 1,
                        "artifact_preserved": True,
                    })
                    self._update_from_automation(
                        plan_id, retry_count=retry_count + 1, status="RUNNING")
                    self._record("safe_retry",
                                 f"Safe retry {retry_count + 1}/{max_retries} "
                                 f"after {code}", plan_id=plan_id,
                                 project_id=project_id, workflow_id=workflow_id)
                    try:
                        self.workflows.retry(project_id, workflow_id,
                                             background=False)
                    except EngineError as exc:
                        self._fail_plan(plan_id, exc.code, str(exc), False)
                        return
                    continue
                self._update_from_automation(plan_id, status=status, error={
                    **(error or {}),
                    "code": code,
                    "retry_safe": retry_safe,
                    "artifacts_preserved": True,
                })
                self._record("plan_stopped",
                             f"Autonomous workflow {status.lower()}: "
                             f"{error.get('message') or code}",
                             plan_id=plan_id, project_id=project_id,
                             workflow_id=workflow_id)
                return
            self._update_from_automation(plan_id, status="RUNNING")
            return

    # ------------------------------------------------------------- dashboard
    def dashboard(self, project_id: str = "") -> Dict[str, Any]:
        goals_payload = self.goals()
        plans_payload = self.list_plans(project_id)
        plans = plans_payload["plans"]
        counts = {status: 0 for status in PLAN_STATUSES}
        for plan in plans:
            counts[str(plan.get("status"))] = counts.get(
                str(plan.get("status")), 0) + 1
        approvals = []
        for plan in plans:
            if plan.get("status") != "WAITING_FOR_APPROVAL":
                continue
            monitor = plan.get("monitor") or {}
            approvals.append({
                "plan_id": plan["id"], "project_id": plan["project_id"],
                "name": plan["name"], "workflow_id": plan.get("workflow_id"),
                "render_id": monitor.get("render_id"),
                "review_status": monitor.get("review_status") or "pending",
                "stage": monitor.get("current_stage"),
            })
        current = plans[0] if plans else None
        return {
            "goals": goals_payload["goals"],
            "level": goals_payload["level"],
            "levels": goals_payload["levels"],
            "publishing": goals_payload["publishing"],
            "plans": plans[:50],
            "plan_count": plans_payload["count"],
            "summary": {**counts, "total": len(plans)},
            "opportunities": (current or {}).get("opportunities") or [],
            "approvals": approvals,
            "learning": self.learning(),
            "activity": self.activity(80)["activity"],
            "limits": self._limits_summary(project_id, goals_payload["goals"]),
            "analytics": self._analytics_status(),
        }

    def _analytics_status(self) -> Dict[str, Any]:
        try:
            status = self.analytics.status()
        except Exception as exc:
            return {"configured": False, "connected": False,
                    "detail": str(exc)}
        return {key: status.get(key) for key in
                ("configured", "connected", "status_detail", "channel",
                 "sync", "videos_tracked", "snapshots")}

    def _limits_summary(self, project_id: str,
                        goals: Dict[str, Any]) -> Dict[str, Any]:
        policy = goals.get("policy") or {}
        return {
            "daily_plans_used": (self._count_today(project_id)
                                 if project_id else None),
            "daily_research_limit": policy.get("daily_research_limit"),
            "daily_production_used": (self._count_today(project_id, True)
                                      if project_id else None),
            "daily_production_limit": policy.get("daily_production_limit"),
            "max_concurrent_jobs": policy.get("max_concurrent_jobs"),
            "active_plans": self._active_count(),
            "max_retries": policy.get("max_retries"),
        }

    def learning(self) -> Dict[str, Any]:
        historical = self._historical("")
        if not historical.get("available"):
            return {
                "available": False,
                "confidence": "low",
                "reason": historical.get("reason"),
                "topics": [], "categories": [], "insights": [],
                "recommendations": [
                    "Connect YouTube Analytics to evaluate actual topic and "
                    "format performance. Autonomous planning continues with "
                    "reduced confidence and no invented metrics.",
                ],
                "distinction": {
                    "observed": "None available.",
                    "calculated": "None.",
                    "interpretation": "Historical performance was not used.",
                    "recommendation": "Connect analytics before drawing "
                                      "performance conclusions.",
                },
            }
        topics = historical.get("topics") or []
        categories = []
        insights = historical.get("insights") or []
        recommendations = []
        if topics:
            top = topics[0]
            recommendations.append(
                f"Observed topic concentration: '{top.get('label')}' has the "
                f"highest recorded views ({int(float(top.get('views') or 0))}). "
                "This is an association, not a forecast.")
        if len(topics) > 1:
            recommendations.append(
                "Use topic diversity as a testable hypothesis: compare a new "
                "topic against the observed leader rather than assuming the "
                "same result will repeat.")
        if not recommendations:
            recommendations.append(
                "Analytics is connected but no topic-level observations were "
                "available for the selected window.")
        return {
            "available": True,
            "confidence": "medium" if topics else "low",
            "reason": historical.get("reason"),
            "topics": topics[:10], "categories": categories,
            "insights": insights[:10], "recommendations": recommendations,
            "distinction": {
                "observed": "YouTube topic totals read from the persisted "
                            "analytics snapshots.",
                "calculated": "Planner scores are heuristic combinations of "
                              "observable inputs.",
                "interpretation": "Recommendations are deterministic text, not "
                                  "an ML prediction.",
                "recommendation": "Treat associations as hypotheses; no "
                                  "future performance is guaranteed.",
            },
        }

    # -------------------------------------------------------------- recovery
    def _recover(self) -> None:
        document = self._load_plans()
        changed = False
        for plan in document.get("items") or []:
            status = str(plan.get("status") or "")
            if status in ("RESEARCHING", "PLANNING") and not plan.get("workflow_id"):
                plan["status"] = "PAUSED"
                plan["error"] = {
                    "code": "AUTONOMY_INTERRUPTED",
                    "message": "The app stopped while the planner was working.",
                    "retry_safe": True,
                    "requires_user_action": "Resume to run the plan again; "
                                            "completed artifacts are preserved.",
                }
                changed = True
            elif plan.get("workflow_id"):
                before = json.dumps(plan, sort_keys=True, default=str)
                self._sync_plan(plan)
                if json.dumps(plan, sort_keys=True, default=str) != before:
                    changed = True
        if changed:
            self._save_plans(document)
            self._record("plans_recovered",
                         "Autonomy plans reconciled after restart")
