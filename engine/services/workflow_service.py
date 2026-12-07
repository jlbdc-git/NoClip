"""Durable workflow orchestration over NoClip's existing creator services.

A workflow is a persisted, project-scoped plan of stages. It never owns a
second project, research, ranking, render, review, publication or analytics
store: every stage calls the service that already owns that data and records
only references/results here.

Execution model:
- one scheduler thread plus two advance workers (network waits overlap);
- heavy work is dispatched to the existing queue or heavy-job lane;
- every dispatch id and stage outcome is persisted before/while waiting;
- restart recovery turns interrupted stages back into resumable pending work;
- a stage is never repeated if its persisted result is already usable.

Storage: <data_root>/workflows/templates.json and
<data_root>/workflows/<project_id>/workflows.json, both written atomically.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from core import paths
from core.errors import EngineError, InvalidParamsError, NotFoundError

LOGGER = logging.getLogger("engine.workflows")

SCHEMA_VERSION = 1

WORKFLOW_STATUSES = (
    "DRAFT", "READY", "QUEUED", "RUNNING", "WAITING_FOR_APPROVAL",
    "PAUSED", "FAILED", "COMPLETED", "CANCELLED",
)
STAGE_STATUSES = (
    "PENDING", "RUNNING", "SUCCEEDED", "FAILED", "SKIPPED",
    "WAITING_FOR_APPROVAL", "CANCELLED",
)

STAGE_IDS = (
    "research", "ranking", "production", "render", "qc", "review",
    "publish", "analytics",
)
STAGE_NAMES = {
    "research": "Content Research",
    "ranking": "Ranking Studio",
    "production": "Production Planning",
    "render": "Video Rendering",
    "qc": "Quality Control",
    "review": "Review & Approval",
    "publish": "YouTube Publishing",
    "analytics": "Creator Analytics",
}

ORIENTATIONS = ("vertical", "landscape")
CONTENT_PRESETS = (
    "general", "talking_head", "two_person", "group_crowd", "animation",
    "gameplay", "screen_recording", "landscape",
)
FORMATS = ("top5", "top10", "top20", "custom", "tier")
PRIVACY = ("private", "unlisted", "public")

MAX_STAGE_HISTORY = 80
MAX_WORKFLOW_HISTORY = 200
JOB_POLL_S = 0.35
QUEUE_WAIT_TIMEOUT_S = 3 * 60 * 60
PUBLISH_POLL_TIMEOUT_S = 30 * 60
ANALYTICS_WAIT_TIMEOUT_S = 15 * 60


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"


def _atomic_json(path: str, payload: Dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".workflow-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        # Windows may deny the replace while another engine thread has the old
        # file open for a read. The temporary file is complete, so retry the
        # atomic swap briefly instead of losing the workflow update.
        last_error = None
        for attempt in range(12):
            try:
                os.replace(tmp, path)
                last_error = None
                break
            except PermissionError as exc:
                last_error = exc
                time.sleep(0.025 * (attempt + 1))
        if last_error is not None:
            raise last_error
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.isfile(path):
        return None
    last_error = None
    # os.replace is atomic for the new file, but Windows can briefly deny a
    # concurrent reader while the replacement is in progress. A missing or
    # corrupt file is different from a transient share violation; retry the
    # latter instead of reporting the workflow as deleted.
    for attempt in range(6):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else None
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.03 * (attempt + 1))
        except (OSError, json.JSONDecodeError) as exc:
            last_error = exc
            break
    LOGGER.error("Unreadable workflow file %s: %s", path, last_error)
    return None


def _secret_key(key: Any) -> bool:
    lowered = str(key).lower()
    return any(word in lowered for word in
               ("token", "secret", "password", "authorization", "client_secret",
                "refresh_", "access_"))


def _reject_credentials(value: Any, label: str = "config") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if _secret_key(key):
                raise InvalidParamsError(
                    f"{label} must not contain credentials ({key})")
            _reject_credentials(item, label)
    elif isinstance(value, list):
        for item in value:
            _reject_credentials(item, label)


def _text(value: Any, limit: int = 2000) -> str:
    return str(value or "").strip()[:limit]


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    return bool(value)


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise InvalidParamsError(f"Expected a number, got {value!r}") from None
    if parsed < low or parsed > high:
        raise InvalidParamsError(f"Value must be {low}-{high}")
    return parsed


def _default_config() -> Dict[str, Any]:
    return {
        "research": {
            "enabled": True,
            "query": "",
            "provider": "",
            "capability": "web_search",
            "limit": 10,
            "topic_id": "",
            "topic_title": "",
            "search_id": "",
            "min_results": 1,
            "register_sources": True,
        },
        "ranking": {
            "enabled": True,
            "ranking_id": "",
            "title": "",
            "topic_id": "",
            "format": "top10",
            "entry_count": 10,
            "orientation": "vertical",
            "criteria": [
                {"name": "Overall", "weight": 1.0,
                 "description": "Your overall judgment."},
            ],
            "discover": True,
            "discover_limit": 20,
            "suggest_order": True,
        },
        "production": {
            "enabled": True,
            "generate_script": True,
            "generate_plan": True,
        },
        "render": {
            "enabled": True,
            "narration": True,
            "captions": True,
            "content_preset": "general",
        },
        "qc": {
            "enabled": True,
            "require_pass": True,
        },
        "review": {
            "enabled": True,
            "required": True,
        },
        "publish": {
            "enabled": True,
            "title": "",
            "description": "",
            "tags": [],
            "category_id": "22",
            "privacy": "private",
            "publish_at": "",
            "thumbnail_asset_id": "",
        },
        "analytics": {
            "enabled": True,
            "required": False,
            "sync": True,
        },
    }


def _merge_config(raw: Any) -> Dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise InvalidParamsError("Workflow config must be an object")
    _reject_credentials(raw)
    unknown = sorted(set(raw) - set(STAGE_IDS))
    if unknown:
        raise InvalidParamsError(
            f"Unknown workflow stage(s): {', '.join(unknown)}")
    cfg = _default_config()
    for stage in STAGE_IDS:
        supplied = raw.get(stage) or {}
        if not isinstance(supplied, dict):
            raise InvalidParamsError(f"{stage} config must be an object")
        unknown_fields = sorted(set(supplied) - set(cfg[stage]))
        if unknown_fields:
            raise InvalidParamsError(
                f"Unknown {stage} option(s): {', '.join(unknown_fields)}")
        cfg[stage].update(copy.deepcopy(supplied))

    research = cfg["research"]
    research["enabled"] = _bool(research["enabled"], True)
    research["query"] = _text(research["query"], 400)
    research["provider"] = _text(research["provider"], 80)
    research["capability"] = _text(research["capability"], 40) or "web_search"
    if research["capability"] not in (
            "web_search", "news_search", "video_search"):
        raise InvalidParamsError("Unsupported research capability")
    research["limit"] = _int(research["limit"], 10, 1, 20)
    research["min_results"] = _int(research["min_results"], 1, 0, 40)
    research["topic_id"] = _text(research["topic_id"], 64)
    research["topic_title"] = _text(research["topic_title"], 300)
    research["search_id"] = _text(research["search_id"], 64)
    research["register_sources"] = _bool(research["register_sources"], True)

    ranking = cfg["ranking"]
    ranking["enabled"] = _bool(ranking["enabled"], True)
    ranking["ranking_id"] = _text(ranking["ranking_id"], 64)
    ranking["title"] = _text(ranking["title"], 300)
    ranking["topic_id"] = _text(ranking["topic_id"], 64)
    ranking["format"] = _text(ranking["format"], 20) or "top10"
    if ranking["format"] not in FORMATS:
        raise InvalidParamsError(f"format must be one of {list(FORMATS)}")
    ranking["entry_count"] = _int(ranking["entry_count"], 10, 1, 100)
    ranking["orientation"] = _text(ranking["orientation"], 20) or "vertical"
    if ranking["orientation"] not in ORIENTATIONS:
        raise InvalidParamsError("orientation must be vertical or landscape")
    criteria = ranking["criteria"]
    if not isinstance(criteria, list) or not criteria:
        raise InvalidParamsError("At least one ranking criterion is required")
    clean_criteria = []
    for item in criteria[:20]:
        if not isinstance(item, dict):
            raise InvalidParamsError("Each criterion must be an object")
        name = _text(item.get("name"), 120)
        if not name:
            raise InvalidParamsError("A criterion needs a name")
        try:
            weight = float(item.get("weight", 1.0))
        except (TypeError, ValueError):
            raise InvalidParamsError("Criterion weight must be a number") from None
        if weight <= 0 or weight > 100:
            raise InvalidParamsError("Criterion weight must be 0-100")
        clean_criteria.append({
            "name": name, "weight": weight,
            "description": _text(item.get("description"), 500),
        })
    ranking["criteria"] = clean_criteria
    ranking["discover"] = _bool(ranking["discover"], True)
    ranking["discover_limit"] = _int(ranking["discover_limit"], 20, 1, 40)
    ranking["suggest_order"] = _bool(ranking["suggest_order"], True)

    production = cfg["production"]
    production["enabled"] = _bool(production["enabled"], True)
    production["generate_script"] = _bool(production["generate_script"], True)
    production["generate_plan"] = _bool(production["generate_plan"], True)

    render = cfg["render"]
    render["enabled"] = _bool(render["enabled"], True)
    render["narration"] = _bool(render["narration"], True)
    render["captions"] = _bool(render["captions"], True)
    render["content_preset"] = _text(render["content_preset"], 40) or "general"
    if render["content_preset"] not in CONTENT_PRESETS:
        raise InvalidParamsError("Unknown content preset")

    qc = cfg["qc"]
    qc["enabled"] = _bool(qc["enabled"], True)
    qc["require_pass"] = _bool(qc["require_pass"], True)

    review = cfg["review"]
    review["enabled"] = _bool(review["enabled"], True)
    review["required"] = _bool(review["required"], True)

    publish = cfg["publish"]
    publish["enabled"] = _bool(publish["enabled"], True)
    publish["title"] = _text(publish["title"], 100)
    publish["description"] = _text(publish["description"], 5000)
    tags = publish["tags"]
    if not isinstance(tags, list):
        raise InvalidParamsError("tags must be a list")
    publish["tags"] = [_text(tag, 60) for tag in tags[:30] if _text(tag, 60)]
    publish["category_id"] = _text(publish["category_id"], 4) or "22"
    if not publish["category_id"].isdigit():
        raise InvalidParamsError("category_id must be numeric")
    publish["privacy"] = _text(publish["privacy"], 20) or "private"
    if publish["privacy"] not in PRIVACY:
        raise InvalidParamsError(f"privacy must be one of {list(PRIVACY)}")
    publish["publish_at"] = _text(publish["publish_at"], 80)
    publish["thumbnail_asset_id"] = _text(publish["thumbnail_asset_id"], 64)
    if publish["enabled"] and not review["enabled"]:
        raise InvalidParamsError(
            "Publishing cannot be enabled while Review & Approval is disabled")

    analytics = cfg["analytics"]
    analytics["enabled"] = _bool(analytics["enabled"], True)
    analytics["required"] = _bool(analytics["required"], False)
    analytics["sync"] = _bool(analytics["sync"], True)
    return cfg


DEFAULT_TEMPLATES = (
    {
        "id": "tpl-full-pipeline",
        "name": "Research → publish",
        "description": "Full evidence-first ranking video with human approval "
                       "before YouTube publishing and analytics registration.",
        "builtin": True,
        "config": _default_config(),
    },
    {
        "id": "tpl-render-only",
        "name": "Research → approved render",
        "description": "Research, rank, render and require approval; stops "
                       "before YouTube publishing.",
        "builtin": True,
        "config": {**_default_config(),
                   "publish": {**_default_config()["publish"], "enabled": False}},
    },
    {
        "id": "tpl-existing-ranking",
        "name": "Existing ranking → publish",
        "description": "Skip research and use a ranking you already prepared.",
        "builtin": True,
        "config": {**_default_config(),
                   "research": {**_default_config()["research"], "enabled": False}},
    },
)


class WorkflowService:
    """Persist and execute project-scoped creator workflows."""

    def __init__(self, settings, projects, research, research_engine, rankings,
                 reviews, publications, youtube, analytics, jobs, queue,
                 publish_start: Optional[Callable[..., Dict[str, Any]]] = None,
                 publish_validate: Optional[Callable[..., Dict[str, Any]]] = None,
                 publish_poll: Optional[Callable[..., Dict[str, Any]]] = None,
                 publish_retry: Optional[Callable[..., Dict[str, Any]]] = None,
                 assets=None):
        self._settings = settings
        self._projects = projects
        self.research = research
        self.research_engine = research_engine
        self.rankings = rankings
        self.reviews = reviews
        self.assets = assets
        self.publications = publications
        self.youtube = youtube
        self.analytics = analytics
        self.jobs = jobs
        self.queue = queue
        self._publish_start = publish_start
        self._publish_validate = publish_validate
        self._publish_poll = publish_poll
        self._publish_retry = publish_retry
        self._lock = threading.RLock()
        self._active: set[str] = set()
        self._stop = threading.Event()
        self._scheduler: Optional[threading.Thread] = None
        self._executor = ThreadPoolExecutor(max_workers=2,
                                            thread_name_prefix="workflow")
        self._event_sink: Optional[Callable[[str, Dict[str, Any]], None]] = None
        self._last_emit: Dict[str, float] = {}
        self._recover_interrupted()

    # ---------------------------------------------------------------- paths
    @property
    def root(self) -> str:
        return os.path.join(self._settings.data_root, "workflows")

    def _templates_path(self) -> str:
        return os.path.join(self.root, "templates.json")

    def _project_dir(self, project_id: str) -> str:
        if not paths.valid_project_id(project_id):
            raise InvalidParamsError("Invalid project id")
        return paths.safe_join(self.root, project_id)

    def _workflows_path(self, project_id: str) -> str:
        return os.path.join(self._project_dir(project_id), "workflows.json")

    # --------------------------------------------------------------- wiring
    def set_event_sink(self, sink: Callable[[str, Dict[str, Any]], None]) -> None:
        self._event_sink = sink

    def _emit(self, workflow: Dict[str, Any], force: bool = True) -> None:
        sink = self._event_sink
        if sink is None:
            return
        key = str(workflow.get("id") or "")
        now = time.monotonic()
        if not force and now - self._last_emit.get(key, 0) < 0.75:
            return
        self._last_emit[key] = now
        try:
            sink("workflow.update", {
                "project_id": workflow.get("project_id"),
                "workflow": self._public(workflow),
            })
        except Exception:  # an event must never break persisted execution
            LOGGER.exception("workflow event emit failed")

    # ------------------------------------------------------------- templates
    def _seed_templates(self) -> Dict[str, Any]:
        now = _now_iso()
        items = []
        for item in DEFAULT_TEMPLATES:
            items.append({
                "id": item["id"], "name": item["name"],
                "description": item["description"], "builtin": True,
                "config": copy.deepcopy(item["config"]),
                "created_at": now, "updated_at": now,
            })
        document = {"schema_version": SCHEMA_VERSION, "items": items,
                    "updated_at": now}
        _atomic_json(self._templates_path(), document)
        return document

    def _load_templates(self) -> Dict[str, Any]:
        document = _read_json(self._templates_path())
        if not document or not isinstance(document.get("items"), list):
            return self._seed_templates()
        return document

    def _save_templates(self, document: Dict[str, Any]) -> None:
        document["schema_version"] = SCHEMA_VERSION
        document["updated_at"] = _now_iso()
        _atomic_json(self._templates_path(), document)

    def list_templates(self) -> Dict[str, Any]:
        document = self._load_templates()
        items = sorted(document.get("items") or [],
                       key=lambda item: (not bool(item.get("builtin")),
                                         str(item.get("name") or "").lower()))
        return {"templates": items, "count": len(items)}

    def _template(self, template_id: str) -> Dict[str, Any]:
        if not template_id:
            raise InvalidParamsError("template_id is required")
        for item in self._load_templates().get("items") or []:
            if str(item.get("id")) == template_id:
                return item
        raise NotFoundError(f"Unknown workflow template: {template_id}")

    def save_template(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise InvalidParamsError("Template payload must be an object")
        name = _text(payload.get("name"), 120)
        if not name:
            raise InvalidParamsError("A template needs a name")
        config = _merge_config(payload.get("config"))
        description = _text(payload.get("description"), 600)
        document = self._load_templates()
        template_id = _text(payload.get("id"), 80)
        existing = None
        if template_id:
            existing = next((item for item in document["items"]
                             if str(item.get("id")) == template_id), None)
            if existing is None:
                raise NotFoundError(f"Unknown workflow template: {template_id}")
            if existing.get("builtin"):
                raise EngineError(
                    "Built-in templates are read-only. Duplicate it instead.",
                    code="BUILTIN_TEMPLATE")
            existing.update({"name": name, "description": description,
                             "config": config, "updated_at": _now_iso()})
            result = existing
        else:
            template_id = _new_id("tpl")
            result = {
                "id": template_id, "name": name, "description": description,
                "builtin": False, "config": config,
                "created_at": _now_iso(), "updated_at": _now_iso(),
            }
            document["items"].append(result)
        self._save_templates(document)
        return {"template": copy.deepcopy(result)}

    def duplicate_template(self, template_id: str,
                           name: str = "") -> Dict[str, Any]:
        source = self._template(template_id)
        document = self._load_templates()
        new_name = _text(name or f"{source.get('name')} copy", 120)
        created = {
            "id": _new_id("tpl"), "name": new_name,
            "description": source.get("description") or "",
            "builtin": False, "config": copy.deepcopy(source.get("config") or {}),
            "created_at": _now_iso(), "updated_at": _now_iso(),
        }
        document["items"].append(created)
        self._save_templates(document)
        return {"template": copy.deepcopy(created)}

    def delete_template(self, template_id: str) -> Dict[str, Any]:
        document = self._load_templates()
        target = next((item for item in document["items"]
                       if str(item.get("id")) == template_id), None)
        if target is None:
            raise NotFoundError(f"Unknown workflow template: {template_id}")
        if target.get("builtin"):
            raise EngineError(
                "Built-in templates cannot be deleted.",
                code="BUILTIN_TEMPLATE")
        document["items"] = [item for item in document["items"]
                             if str(item.get("id")) != template_id]
        self._save_templates(document)
        return {"deleted": True, "id": template_id}

    # --------------------------------------------------------- workflow store
    def _load_project(self, project_id: str) -> Dict[str, Any]:
        path = self._workflows_path(project_id)
        document = _read_json(path)
        if not document or not isinstance(document.get("items"), list):
            return {"schema_version": SCHEMA_VERSION, "project_id": project_id,
                    "items": []}
        document.setdefault("project_id", project_id)
        document.setdefault("schema_version", SCHEMA_VERSION)
        return document

    def _save_project(self, project_id: str, document: Dict[str, Any]) -> None:
        document["schema_version"] = SCHEMA_VERSION
        document["project_id"] = project_id
        document["updated_at"] = _now_iso()
        _atomic_json(self._workflows_path(project_id), document)

    def _find(self, document: Dict[str, Any], workflow_id: str) -> Dict[str, Any]:
        for item in document.get("items") or []:
            if str(item.get("id")) == workflow_id:
                return item
        raise NotFoundError(f"Unknown workflow: {workflow_id}")

    def _get(self, project_id: str, workflow_id: str) -> Dict[str, Any]:
        return self._find(self._load_project(project_id), workflow_id)

    def _update(self, project_id: str, workflow_id: str,
                callback: Callable[[Dict[str, Any]], Any]) -> Dict[str, Any]:
        with self._lock:
            document = self._load_project(project_id)
            workflow = self._find(document, workflow_id)
            callback(workflow)
            workflow["updated_at"] = _now_iso()
            workflow["progress"] = self._progress(workflow)
            self._save_project(project_id, document)
            self._emit(workflow)
            return copy.deepcopy(workflow)

    def _history(self, workflow: Dict[str, Any], event: str,
                 message: str = "", stage: str = "", data: Any = None) -> None:
        workflow.setdefault("execution_history", []).append({
            "at": _now_iso(), "event": event, "message": message,
            "stage": stage or None, "status": workflow.get("status"),
            "data": data,
        })
        workflow["execution_history"] = workflow["execution_history"][-MAX_WORKFLOW_HISTORY:]

    def _stage(self, workflow: Dict[str, Any], stage_id: str) -> Dict[str, Any]:
        for stage in workflow.get("stages") or []:
            if str(stage.get("id")) == stage_id:
                return stage
        raise NotFoundError(f"Unknown workflow stage: {stage_id}")

    @staticmethod
    def _progress(workflow: Dict[str, Any]) -> Dict[str, Any]:
        stages = workflow.get("stages") or []
        enabled = [stage for stage in stages if stage.get("required") or
                   not (stage.get("config") or {}).get("enabled") is False]
        finished = [stage for stage in stages
                    if stage.get("status") in ("SUCCEEDED", "SKIPPED")]
        return {
            "total_stages": len(stages),
            "finished_stages": len(finished),
            "percent": (round(100.0 * len(finished) / len(stages), 1)
                        if stages else 0.0),
            "current_stage": workflow.get("current_stage"),
        }

    def _new_stages(self, config: Dict[str, Any]) -> List[Dict[str, Any]]:
        stages = []
        previous = None
        for stage_id in STAGE_IDS:
            cfg = copy.deepcopy(config.get(stage_id) or {})
            enabled = bool(cfg.get("enabled", True))
            required = enabled
            if stage_id == "analytics":
                required = enabled and bool(cfg.get("required", False))
            elif stage_id == "review":
                required = enabled and bool(cfg.get("required", True))
            stage = {
                "id": stage_id,
                "name": STAGE_NAMES[stage_id],
                "status": "PENDING" if enabled else "SKIPPED",
                "required": required,
                "enabled": enabled,
                "dependencies": [previous] if previous else [],
                "config": cfg,
                "result": {},
                "error": None,
                "attempts": 0,
                "retry_history": [],
                "started_at": None,
                "finished_at": None,
                "message": ("Disabled by template" if not enabled else "Pending"),
            }
            stages.append(stage)
            previous = stage_id
        return stages

    def _public(self, workflow: Dict[str, Any]) -> Dict[str, Any]:
        out = copy.deepcopy(workflow)
        out["progress"] = self._progress(workflow)
        out.setdefault("stages", [])
        return out

    # ----------------------------------------------------------------- CRUD
    def list(self, project_id: str = "") -> Dict[str, Any]:
        if project_id:
            self._projects.get(project_id)
            items = self._load_project(project_id).get("items") or []
        else:
            items = []
            if os.path.isdir(self.root):
                for name in sorted(os.listdir(self.root)):
                    if not paths.valid_project_id(name):
                        continue
                    directory = os.path.join(self.root, name)
                    if not os.path.isdir(directory):
                        continue
                    items.extend(self._load_project(name).get("items") or [])
        items = sorted(items, key=lambda item: item.get("updated_at") or "",
                       reverse=True)
        return {"workflows": [self._public(item) for item in items],
                "count": len(items)}

    def get(self, project_id: str, workflow_id: str) -> Dict[str, Any]:
        workflow = self._get(project_id, workflow_id)
        return {"workflow": self._public(workflow),
                "artifacts": self._artifacts(project_id, workflow)}

    def create(self, project_id: str, name: str,
               template_id: str = "",
               config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self._projects.get(project_id)
        template = self._template(template_id) if template_id else None
        if template is None and config is None:
            raise InvalidParamsError("Choose a template or supply a config")
        merged = _merge_config(config if config is not None
                               else template.get("config"))
        title = _text(name, 200) or _text((template or {}).get("name"), 200)
        if not title:
            raise InvalidParamsError("A workflow needs a name")
        workflow_id = _new_id("wf")
        now = _now_iso()
        workflow = {
            "id": workflow_id,
            "project_id": project_id,
            "name": title,
            "template_id": (template or {}).get("id"),
            "template_name": (template or {}).get("name"),
            "template_snapshot": copy.deepcopy(merged),
            "status": "DRAFT",
            "current_stage": None,
            "config": merged,
            "stages": self._new_stages(merged),
            "stage_config": {sid: copy.deepcopy(merged[sid])
                             for sid in STAGE_IDS},
            "error": None,
            "retry_history": [],
            "execution_history": [],
            "created_at": now,
            "updated_at": now,
            "started_at": None,
            "finished_at": None,
            "progress": {},
        }
        self._history(workflow, "created",
                      f"Created from {workflow.get('template_name') or 'custom config'}")
        with self._lock:
            document = self._load_project(project_id)
            document["items"].append(workflow)
            self._save_project(project_id, document)
        self._emit(workflow)
        return {"workflow": self._public(workflow)}

    def update(self, project_id: str, workflow_id: str,
               payload: Dict[str, Any]) -> Dict[str, Any]:
        def mutate(workflow: Dict[str, Any]) -> None:
            if workflow.get("status") not in ("DRAFT", "READY"):
                raise EngineError(
                    "Only a draft workflow can be edited. Duplicate it for a "
                    "new run.", code="WORKFLOW_NOT_EDITABLE")
            if "name" in payload:
                name = _text(payload.get("name"), 200)
                if not name:
                    raise InvalidParamsError("A workflow needs a name")
                workflow["name"] = name
            if "config" in payload:
                config = _merge_config(payload.get("config"))
                workflow["config"] = config
                workflow["stages"] = self._new_stages(config)
                workflow["stage_config"] = {
                    stage["id"]: stage["config"]
                    for stage in workflow["stages"]
                }
                workflow["status"] = "DRAFT"
                workflow["current_stage"] = None
        return {"workflow": self._public(
            self._update(project_id, workflow_id, mutate))}

    def delete(self, project_id: str, workflow_id: str) -> Dict[str, Any]:
        with self._lock:
            document = self._load_project(project_id)
            workflow = self._find(document, workflow_id)
            if workflow.get("status") in ("QUEUED", "RUNNING",
                                          "WAITING_FOR_APPROVAL"):
                raise EngineError("Cancel the workflow before deleting it",
                                  code="WORKFLOW_ACTIVE")
            document["items"] = [item for item in document["items"]
                                 if str(item.get("id")) != workflow_id]
            self._save_project(project_id, document)
        return {"deleted": True, "id": workflow_id}

    # -------------------------------------------------------------- control
    def start(self, project_id: str, workflow_id: str,
              background: bool = True) -> Dict[str, Any]:
        workflow = self._get(project_id, workflow_id)
        if workflow.get("status") in ("QUEUED", "RUNNING",
                                      "WAITING_FOR_APPROVAL"):
            return {"workflow": self._public(workflow), "started": False}
        if workflow.get("status") == "PAUSED":
            return self.resume(project_id, workflow_id, background=background)
        if workflow.get("status") not in ("DRAFT", "READY"):
            raise EngineError(
                f"A {workflow.get('status')} workflow cannot be started; "
                "retry it instead.", code="WORKFLOW_NOT_STARTABLE")

        def mutate(current: Dict[str, Any]) -> None:
            current["status"] = "QUEUED"
            current["error"] = None
            current["started_at"] = current.get("started_at") or _now_iso()
            current["finished_at"] = None
            current["current_stage"] = next(
                (stage["id"] for stage in current["stages"]
                 if stage.get("status") not in ("SUCCEEDED", "SKIPPED")), None)
            self._history(current, "queued", "Workflow queued")
        updated = self._update(project_id, workflow_id, mutate)
        if background:
            self._dispatch(project_id, workflow_id)
        return {"workflow": self._public(updated), "started": True}

    def run_now(self, project_id: str, workflow_id: str) -> Dict[str, Any]:
        """Synchronous execution for tests and explicit local diagnostics."""
        workflow = self._get(project_id, workflow_id)
        if workflow.get("status") == "PAUSED":
            self.resume(project_id, workflow_id, background=False)
        elif workflow.get("status") in ("DRAFT", "READY"):
            self.start(project_id, workflow_id, background=False)
        elif workflow.get("status") == "WAITING_FOR_APPROVAL":
            self.resume(project_id, workflow_id, background=False)
        self._execute(project_id, workflow_id)
        return self.get(project_id, workflow_id)

    def pause(self, project_id: str, workflow_id: str) -> Dict[str, Any]:
        workflow = self._get(project_id, workflow_id)
        if workflow.get("status") not in ("QUEUED", "RUNNING",
                                          "WAITING_FOR_APPROVAL"):
            raise EngineError(
                f"A {workflow.get('status')} workflow cannot be paused",
                code="WORKFLOW_NOT_PAUSABLE")
        stage = workflow.get("current_stage")
        stage_record = self._stage(workflow, stage) if stage else None
        render_job = str(((stage_record or {}).get("result") or {}).get(
            "render_job_id") or "")
        if render_job:
            try:
                self.queue.pause(render_job)
            except Exception:
                LOGGER.info("Could not pause render job %s", render_job)

        def mutate(current: Dict[str, Any]) -> None:
            current["status"] = "PAUSED"
            current["error"] = {
                "code": "PAUSED",
                "message": "Paused by user. Resume when ready.",
                "retry_safe": True,
                "requires_user_action": "Resume the workflow.",
                "stage": current.get("current_stage"),
                "artifacts_preserved": True,
            }
            self._history(current, "paused", "Workflow paused",
                          stage=current.get("current_stage") or "")
        return {"workflow": self._public(
            self._update(project_id, workflow_id, mutate))}

    def resume(self, project_id: str, workflow_id: str,
               background: bool = True) -> Dict[str, Any]:
        workflow = self._get(project_id, workflow_id)
        if workflow.get("status") == "WAITING_FOR_APPROVAL":
            decision = self._review_state(workflow)
            if decision != "approved":
                return {"workflow": self._public(workflow),
                        "resumed": False,
                        "reason": f"Review is {decision}; approval is required."}
        if workflow.get("status") not in ("PAUSED", "WAITING_FOR_APPROVAL"):
            raise EngineError(
                f"A {workflow.get('status')} workflow is not paused",
                code="WORKFLOW_NOT_PAUSED")

        stage = workflow.get("current_stage")
        stage_record = self._stage(workflow, stage) if stage else None
        render_job = str(((stage_record or {}).get("result") or {}).get(
            "render_job_id") or "")
        if render_job:
            try:
                job = self.queue.get(render_job)
                if job.get("status") == "paused":
                    self.queue.resume(render_job)
            except Exception:
                LOGGER.info("Render job %s is not resumable", render_job)

        def mutate(current: Dict[str, Any]) -> None:
            current["status"] = "QUEUED"
            current["error"] = None
            self._history(current, "resumed", "Workflow resumed",
                          stage=current.get("current_stage") or "")
        updated = self._update(project_id, workflow_id, mutate)
        if background:
            self._dispatch(project_id, workflow_id)
        return {"workflow": self._public(updated), "resumed": True}

    def cancel(self, project_id: str, workflow_id: str) -> Dict[str, Any]:
        workflow = self._get(project_id, workflow_id)
        if workflow.get("status") in ("COMPLETED", "CANCELLED"):
            return {"workflow": self._public(workflow), "cancelled": False}
        stage_id = workflow.get("current_stage")
        stage = self._stage(workflow, stage_id) if stage_id else {}
        result = stage.get("result") or {}
        if result.get("render_job_id"):
            try:
                self.queue.cancel(str(result["render_job_id"]))
            except Exception:
                LOGGER.info("Render job already finished")
        if result.get("publication_id"):
            try:
                record = self.publications.get(
                    project_id, str(result["publication_id"]))
                if record.get("state") in ("QUEUED", "AUTH_REQUIRED"):
                    self.publications.cancel(project_id, record["id"])
            except Exception:
                LOGGER.info("Publication cannot be cancelled locally")

        def mutate(current: Dict[str, Any]) -> None:
            current["status"] = "CANCELLED"
            current["finished_at"] = _now_iso()
            if stage_id:
                current_stage = self._stage(current, stage_id)
                if current_stage.get("status") in ("PENDING", "RUNNING",
                                                   "WAITING_FOR_APPROVAL"):
                    current_stage["status"] = "CANCELLED"
            current["error"] = {
                "code": "CANCELLED", "message": "Cancelled by user",
                "retry_safe": False, "requires_user_action": None,
                "artifacts_preserved": True, "stage": stage_id,
            }
            self._history(current, "cancelled", "Workflow cancelled",
                          stage=stage_id or "")
        return {"workflow": self._public(
            self._update(project_id, workflow_id, mutate)),
            "cancelled": True}

    def retry(self, project_id: str, workflow_id: str,
              stage_id: str = "", background: bool = True) -> Dict[str, Any]:
        workflow = self._get(project_id, workflow_id)
        if workflow.get("status") not in ("FAILED", "PAUSED"):
            raise EngineError(
                f"A {workflow.get('status')} workflow cannot be retried",
                code="WORKFLOW_NOT_RETRYABLE")
        target = stage_id or workflow.get("current_stage")
        failed_stage = next(
            (stage for stage in workflow["stages"]
             if stage.get("status") == "FAILED" and
             (not target or stage.get("id") == target)), None)
        if failed_stage is None and target:
            failed_stage = self._stage(workflow, target)
            if failed_stage.get("status") not in ("FAILED", "PENDING"):
                raise EngineError("That stage has not failed",
                                  code="WORKFLOW_NOT_RETRYABLE")
        if failed_stage is None:
            raise EngineError("No failed stage to retry",
                              code="WORKFLOW_NOT_RETRYABLE")

        reset_ids = [failed_stage["id"]]
        if failed_stage["id"] == "qc":
            reset_ids = ["render", "qc"]
        if failed_stage["id"] == "review":
            reset_ids = ["review"]
        if failed_stage["id"] == "publish":
            reset_ids = ["publish"]

        def mutate(current: Dict[str, Any]) -> None:
            for stage in current["stages"]:
                if stage["id"] in reset_ids:
                    stage["status"] = "PENDING"
                    stage["error"] = None
                    stage["attempts"] = int(stage.get("attempts") or 0) + 1
                    stage.setdefault("retry_history", []).append({
                        "at": _now_iso(), "attempt": stage["attempts"],
                        "previous_error": (stage.get("error") or {}).get("message"),
                    })
                    stage["finished_at"] = None
                    stage["message"] = "Queued for retry"
                    if stage["id"] == "render":
                        # Keep the old output on disk for audit, but do not
                        # mistake it for the new attempt.
                        stage["result"] = {}
            current["status"] = "QUEUED"
            current["error"] = None
            current["finished_at"] = None
            current["current_stage"] = failed_stage["id"]
            current.setdefault("retry_history", []).append({
                "at": _now_iso(), "stage": failed_stage["id"],
                "attempt": int(failed_stage.get("attempts") or 0),
            })
            self._history(current, "retried",
                          f"Retrying {STAGE_NAMES.get(failed_stage['id'], failed_stage['id'])}",
                          stage=failed_stage["id"])
        updated = self._update(project_id, workflow_id, mutate)
        if background:
            self._dispatch(project_id, workflow_id)
        return {"workflow": self._public(updated)}

    # --------------------------------------------------------------- worker
    def start_scheduler(self) -> None:
        if self._scheduler is not None:
            return
        self._stop.clear()
        self._scheduler = threading.Thread(
            target=self._scheduler_loop, name="workflow-scheduler", daemon=True)
        self._scheduler.start()

    def stop_scheduler(self) -> None:
        self._stop.set()
        if self._scheduler is not None:
            self._scheduler.join(timeout=3)
            self._scheduler = None
        self._executor.shutdown(wait=False)

    def _scheduler_loop(self) -> None:
        while not self._stop.is_set():
            try:
                with self._lock:
                    projects = []
                    if os.path.isdir(self.root):
                        for name in os.listdir(self.root):
                            if paths.valid_project_id(name) and os.path.isdir(
                                    os.path.join(self.root, name)):
                                projects.append(name)
                for project_id in projects:
                    if self._stop.is_set():
                        break
                    document = self._load_project(project_id)
                    for workflow in document.get("items") or []:
                        status = workflow.get("status")
                        if status in ("QUEUED", "RUNNING"):
                            self._dispatch(project_id, str(workflow["id"]))
                        elif status == "WAITING_FOR_APPROVAL":
                            self._watch_approval(project_id, workflow)
            except Exception:
                LOGGER.exception("Workflow scheduler pass failed")
            self._stop.wait(0.75)

    def _dispatch(self, project_id: str, workflow_id: str) -> None:
        key = f"{project_id}:{workflow_id}"
        with self._lock:
            if key in self._active or self._stop.is_set():
                return
            self._active.add(key)
        try:
            self._executor.submit(self._execute, project_id, workflow_id)
        except Exception:
            with self._lock:
                self._active.discard(key)
            raise

    def _watch_approval(self, project_id: str,
                        workflow: Dict[str, Any]) -> None:
        if not workflow.get("current_stage"):
            return
        stage = self._stage(workflow, workflow["current_stage"])
        if stage.get("id") != "review":
            return
        decision = self._review_state(workflow)
        if decision == "approved":
            def mutate(current: Dict[str, Any]) -> None:
                current["status"] = "QUEUED"
                review_stage = self._stage(current, "review")
                review_stage["status"] = "PENDING"
                review_stage["message"] = "Approval recorded"
                self._history(current, "approved",
                              "Canonical review approved; continuing",
                              stage="review")
            self._update(project_id, workflow["id"], mutate)
            self._dispatch(project_id, workflow["id"])
        elif decision in ("rejected", "needs_revision"):
            def mutate(current: Dict[str, Any]) -> None:
                review_stage = self._stage(current, "review")
                review_stage["status"] = "FAILED"
                review_stage["error"] = {
                    "code": "REVIEW_REJECTED",
                    "message": f"Canonical review is {decision}.",
                    "retry_safe": False,
                    "requires_user_action": "Revise/re-render and request a "
                                            "new review.",
                    "artifacts_preserved": True,
                    "stage": "review",
                }
                current["status"] = "FAILED"
                current["error"] = review_stage["error"]
                current["finished_at"] = _now_iso()
                self._history(current, "review_rejected",
                              f"Review decision: {decision}", stage="review")
            self._update(project_id, workflow["id"], mutate)

    def _execute(self, project_id: str, workflow_id: str) -> None:
        key = f"{project_id}:{workflow_id}"
        try:
            for _ in range(32):
                if self._stop.is_set():
                    return
                workflow = self._get(project_id, workflow_id)
                status = workflow.get("status")
                if status in ("PAUSED", "WAITING_FOR_APPROVAL", "FAILED",
                              "CANCELLED", "COMPLETED"):
                    return
                if status == "QUEUED":
                    def mutate(current: Dict[str, Any]) -> None:
                        current["status"] = "RUNNING"
                        current["error"] = None
                        self._history(current, "running", "Execution started")
                    workflow = self._update(project_id, workflow_id, mutate)
                stage = next((item for item in workflow["stages"]
                              if item.get("status") not in ("SUCCEEDED",
                                                            "SKIPPED")), None)
                if stage is None:
                    self._complete(project_id, workflow_id)
                    return
                if stage.get("status") == "CANCELLED":
                    return
                if stage.get("status") == "FAILED":
                    return
                for dep in stage.get("dependencies") or []:
                    dep_stage = self._stage(workflow, dep)
                    if dep_stage.get("status") not in ("SUCCEEDED", "SKIPPED"):
                        self._fail(project_id, workflow_id, stage["id"],
                                   "STAGE_DEPENDENCY_FAILED",
                                   f"Dependency {dep} has not succeeded.",
                                   retry_safe=True)
                        return

                def mark_running(current: Dict[str, Any]) -> None:
                    current["current_stage"] = stage["id"]
                    current["status"] = "RUNNING"
                    current_stage = self._stage(current, stage["id"])
                    current_stage["status"] = "RUNNING"
                    current_stage["started_at"] = (
                        current_stage.get("started_at") or _now_iso())
                    current_stage["finished_at"] = None
                    current_stage["attempts"] = int(
                        current_stage.get("attempts") or 0) + 1
                    current_stage["message"] = "Running"
                    self._history(current, "stage_started",
                                  f"Started {current_stage['name']}",
                                  stage=stage["id"])
                workflow = self._update(project_id, workflow_id, mark_running)
                stage = self._stage(workflow, stage["id"])

                try:
                    outcome = self._run_stage(project_id, workflow, stage)
                except EngineError as exc:
                    outcome = {
                        "status": "failed", "code": exc.code,
                        "message": str(exc), "retry_safe": True,
                        "requires_user_action": "Review the error and retry.",
                        "details": exc.details,
                    }
                except Exception as exc:  # noqa: BLE001
                    LOGGER.exception("Workflow stage crashed")
                    outcome = {
                        "status": "failed", "code": "WORKFLOW_STAGE_CRASH",
                        "message": f"{exc.__class__.__name__}: {exc}",
                        "retry_safe": True,
                        "requires_user_action": "Review the error and retry.",
                    }
                if self._apply_outcome(project_id, workflow_id, stage["id"],
                                       outcome):
                    return
        except Exception:
            LOGGER.exception("Workflow execution failed")
            try:
                self._fail(project_id, workflow_id, "", "WORKFLOW_CRASH",
                           "The workflow worker crashed; retry is safe.",
                           retry_safe=True)
            except Exception:
                LOGGER.exception("Could not persist workflow crash")
        finally:
            with self._lock:
                self._active.discard(key)

    def _apply_outcome(self, project_id: str, workflow_id: str,
                       stage_id: str, outcome: Dict[str, Any]) -> bool:
        status = str(outcome.get("status") or "failed")

        def mutate(current: Dict[str, Any]) -> None:
            stage = self._stage(current, stage_id)
            stage["message"] = str(outcome.get("message") or status)
            stage["result"] = {**(stage.get("result") or {}),
                               **(outcome.get("result") or {})}
            if status in ("succeeded", "skipped"):
                stage["status"] = ("SUCCEEDED" if status == "succeeded"
                                   else "SKIPPED")
                stage["finished_at"] = _now_iso()
                stage["error"] = None
                self._history(current, status,
                              str(outcome.get("message") or status),
                              stage=stage_id,
                              data=outcome.get("result"))
            elif status == "waiting":
                stage["status"] = "WAITING_FOR_APPROVAL"
                current["status"] = "WAITING_FOR_APPROVAL"
                current["error"] = None
                self._history(current, "waiting_for_approval",
                              str(outcome.get("message") or
                                  "Waiting for canonical approval"),
                              stage=stage_id,
                              data=outcome.get("result"))
            elif status == "paused":
                stage["status"] = "PENDING"
                current["status"] = "PAUSED"
                current["error"] = {
                    "code": str(outcome.get("code") or "ACTION_REQUIRED"),
                    "message": str(outcome.get("message") or "Action required"),
                    "retry_safe": bool(outcome.get("retry_safe", True)),
                    "requires_user_action": outcome.get("requires_user_action"),
                    "artifacts_preserved": True,
                    "stage": stage_id,
                    "details": outcome.get("details"),
                }
                self._history(current, "paused_for_input",
                              current["error"]["message"], stage=stage_id)
            elif status == "cancelled":
                stage["status"] = "CANCELLED"
                current["status"] = "CANCELLED"
                current["finished_at"] = _now_iso()
                self._history(current, "stage_cancelled",
                              "Stage cancelled", stage=stage_id)
            else:
                stage["status"] = "FAILED"
                stage["finished_at"] = _now_iso()
                stage["error"] = {
                    "code": str(outcome.get("code") or "STAGE_FAILED"),
                    "message": str(outcome.get("message") or "Stage failed"),
                    "retry_safe": bool(outcome.get("retry_safe", True)),
                    "requires_user_action": outcome.get("requires_user_action"),
                    "artifacts_preserved": True,
                    "stage": stage_id,
                    "details": outcome.get("details"),
                }
                current["status"] = "FAILED"
                current["error"] = stage["error"]
                current["finished_at"] = _now_iso()
                self._history(current, "stage_failed",
                              stage["error"]["message"], stage=stage_id,
                              data=stage["error"].get("details"))
        updated = self._update(project_id, workflow_id, mutate)
        return updated.get("status") in ("PAUSED", "WAITING_FOR_APPROVAL",
                                         "FAILED", "CANCELLED", "COMPLETED")

    def _complete(self, project_id: str, workflow_id: str) -> None:
        def mutate(current: Dict[str, Any]) -> None:
            for stage in current["stages"]:
                if stage.get("status") in ("PENDING", "RUNNING"):
                    if stage.get("enabled"):
                        raise EngineError(
                            f"Mandatory stage {stage['id']} did not complete",
                            code="MANDATORY_STAGE_INCOMPLETE")
                    stage["status"] = "SKIPPED"
            current["status"] = "COMPLETED"
            current["current_stage"] = None
            current["finished_at"] = _now_iso()
            current["error"] = None
            self._history(current, "completed", "All stages finished")
        self._update(project_id, workflow_id, mutate)

    def _fail(self, project_id: str, workflow_id: str, stage_id: str,
              code: str, message: str, retry_safe: bool = True) -> None:
        def mutate(current: Dict[str, Any]) -> None:
            current["status"] = "FAILED"
            current["finished_at"] = _now_iso()
            error = {
                "code": code, "message": message, "retry_safe": retry_safe,
                "requires_user_action": "Review the failure and retry.",
                "artifacts_preserved": True, "stage": stage_id or None,
            }
            current["error"] = error
            if stage_id:
                stage = self._stage(current, stage_id)
                stage["status"] = "FAILED"
                stage["error"] = error
                stage["finished_at"] = _now_iso()
            self._history(current, "failed", message, stage=stage_id)
        self._update(project_id, workflow_id, mutate)

    # -------------------------------------------------------------- recovery
    def _recover_interrupted(self) -> None:
        root = self.root
        if not os.path.isdir(root):
            return
        for name in sorted(os.listdir(root)):
            if not paths.valid_project_id(name):
                continue
            directory = os.path.join(root, name)
            if not os.path.isdir(directory):
                continue
            try:
                document = self._load_project(name)
            except Exception:
                continue
            changed = False
            for workflow in document.get("items") or []:
                if workflow.get("status") not in ("RUNNING", "QUEUED"):
                    continue
                for stage in workflow.get("stages") or []:
                    if stage.get("status") == "RUNNING":
                        stage["status"] = "PENDING"
                        stage["message"] = "Recovered after engine restart"
                        stage.setdefault("retry_history", []).append({
                            "at": _now_iso(),
                            "reason": "Engine restarted during this stage",
                        })
                        changed = True
                workflow["status"] = "QUEUED"
                workflow["error"] = None
                self._history(workflow, "recovered",
                              "Workflow recovered after engine restart",
                              stage=workflow.get("current_stage") or "")
                changed = True
            if changed:
                self._save_project(name, document)
                LOGGER.info("Recovered interrupted workflows for %s", name)

    # ------------------------------------------------------------- artifacts
    def _review_state(self, workflow: Dict[str, Any]) -> str:
        render_id = ""
        for stage in workflow.get("stages") or []:
            if stage.get("id") == "render":
                render_id = str((stage.get("result") or {}).get("render_id") or "")
        if not render_id:
            return "missing"
        try:
            record = self.reviews.get(workflow["project_id"], "clip", render_id)
        except Exception:
            return "missing"
        return str((record or {}).get("status") or "pending")

    def _artifacts(self, project_id: str,
                   workflow: Dict[str, Any]) -> Dict[str, Any]:
        stages = {stage["id"]: stage for stage in workflow.get("stages") or []}
        render_result = (stages.get("render") or {}).get("result") or {}
        publish_result = (stages.get("publish") or {}).get("result") or {}
        ranking_id = ""
        for stage_id in ("ranking", "production", "render"):
            ranking_id = ranking_id or str(
                ((stages.get(stage_id) or {}).get("result") or {}).get(
                    "ranking_id") or "")
        artifacts: Dict[str, Any] = {
            "research": None, "ranking": None, "render": render_result or None,
            "review": None, "publication": None, "analytics": None,
        }
        try:
            artifacts["research"] = self.research.summary(project_id)
        except Exception:
            pass
        if ranking_id:
            try:
                artifacts["ranking"] = self.rankings.get(project_id, ranking_id)
            except Exception:
                artifacts["ranking"] = {"id": ranking_id, "unavailable": True}
        render_id = str(render_result.get("render_id") or "")
        if render_id:
            try:
                artifacts["review"] = self.reviews.get(project_id, "clip",
                                                       render_id)
            except Exception:
                pass
        publication_id = str(publish_result.get("publication_id") or "")
        if publication_id:
            try:
                artifacts["publication"] = self.publications.get(
                    project_id, publication_id)
            except Exception:
                pass
        try:
            artifacts["analytics"] = self.analytics.status()
        except Exception:
            pass
        return artifacts

    # ------------------------------------------------------------- summary
    def summary(self) -> Dict[str, Any]:
        data = self.list()
        counts = {status: 0 for status in WORKFLOW_STATUSES}
        projects = set()
        for workflow in data["workflows"]:
            counts[str(workflow.get("status"))] = counts.get(
                str(workflow.get("status")), 0) + 1
            projects.add(workflow.get("project_id"))
        return {
            "counts": counts,
            "total": len(data["workflows"]),
            "active": sum(counts.get(name, 0)
                          for name in ("RUNNING", "WAITING_FOR_APPROVAL")),
            "awaiting_approval": counts.get("WAITING_FOR_APPROVAL", 0),
            "queued": counts.get("QUEUED", 0),
            "failed": counts.get("FAILED", 0),
            "completed": counts.get("COMPLETED", 0),
            "projects": len(projects),
            "recent": data["workflows"][:12],
        }

    # -------------------------------------------------------------- utilities
    def _checkpoint(self, project_id: str, workflow_id: str, stage_id: str,
                    *, message: str = "", result: Optional[Dict[str, Any]] = None,
                    force: bool = True) -> None:
        def mutate(current: Dict[str, Any]) -> None:
            stage = self._stage(current, stage_id)
            if message:
                stage["message"] = message
            if result:
                stage["result"] = {**(stage.get("result") or {}), **result}
        with self._lock:
            document = self._load_project(project_id)
            workflow = self._find(document, workflow_id)
            mutate(workflow)
            workflow["updated_at"] = _now_iso()
            workflow["progress"] = self._progress(workflow)
            self._save_project(project_id, document)
            self._emit(workflow, force=force)

    def _message(self, project_id: str, workflow_id: str, stage_id: str,
                 message: str) -> None:
        try:
            self._checkpoint(project_id, workflow_id, stage_id,
                             message=message, force=False)
        except Exception:
            LOGGER.debug("Could not checkpoint workflow message", exc_info=True)

    def _job(self, origin: str, job_id: str) -> Dict[str, Any]:
        if origin == "queue":
            return self.queue.get(job_id)
        return self.jobs.get(job_id)

    def _wait_job(self, project_id: str, workflow_id: str, stage_id: str,
                  origin: str, job_id: str,
                  timeout: float = QUEUE_WAIT_TIMEOUT_S) -> Dict[str, Any]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            workflow = self._get(project_id, workflow_id)
            status = workflow.get("status")
            if status == "PAUSED":
                return {"status": "paused"}
            if status == "CANCELLED":
                return {"status": "cancelled"}
            try:
                job = self._job(origin, job_id)
            except NotFoundError:
                return {"status": "lost",
                        "message": "The dispatched job no longer exists."}
            state = str(job.get("status") or "")
            if state in ("completed", "failed", "cancelled", "paused"):
                if state == "paused" and workflow.get("status") != "PAUSED":
                    # A queue pause from another caller is allowed to settle;
                    # do not spin forever waiting on it.
                    time.sleep(JOB_POLL_S)
                    continue
                return {**job, "_origin": origin}
            progress = job.get("progress_pct")
            task = str(job.get("message") or "Working...")
            if isinstance(progress, (int, float)):
                task = f"{task} ({progress:.0f}%)"
            self._message(project_id, workflow_id, stage_id, task)
            time.sleep(JOB_POLL_S)
        return {"status": "timeout",
                "message": "The background job did not finish in time."}

    @staticmethod
    def _find_search(document: Dict[str, Any], search_id: str = "",
                     job_id: str = "") -> Optional[Dict[str, Any]]:
        searches = document.get("searches") or []
        for search in searches:
            if search_id and str(search.get("id")) == search_id:
                return search
        for search in searches:
            if job_id and str(search.get("job_id") or "") == job_id:
                return search
        return None

    def _normalise_suggestion(self, result: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "proposal": list(result.get("proposal") or []),
            "unscored": list(result.get("unscored") or []),
            "note": str(result.get("note") or ""),
        }

    def _metadata_for(self, project_id: str, workflow: Dict[str, Any],
                      ranking: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        publish = (workflow.get("config") or {}).get("publish") or {}
        ranking_title = str((ranking or {}).get("title") or "")
        title = str(publish.get("title") or ranking_title or
                    workflow.get("name") or "NoClip video")[:100]
        description = str(publish.get("description") or "")
        if not description:
            description = (
                f"{ranking_title or workflow.get('name')}\n\n"
                "Produced with NoClip. The ranking and its order are editorial "
                "judgments; saved evidence is linked in the project's research "
                "records."
            )
        metadata = {
            "title": title,
            "description": description[:5000],
            "tags": list(publish.get("tags") or []),
            "categoryId": str(publish.get("category_id") or "22"),
            "privacyStatus": str(publish.get("privacy") or "private"),
        }
        if publish.get("publish_at"):
            metadata["publishAt"] = publish["publish_at"]
        return metadata

    # ---------------------------------------------------------------- stages
    def _run_stage(self, project_id: str, workflow: Dict[str, Any],
                   stage: Dict[str, Any]) -> Dict[str, Any]:
        stage_id = str(stage.get("id"))
        if stage_id == "research":
            return self._stage_research(project_id, workflow, stage)
        if stage_id == "ranking":
            return self._stage_ranking(project_id, workflow, stage)
        if stage_id == "production":
            return self._stage_production(project_id, workflow, stage)
        if stage_id == "render":
            return self._stage_render(project_id, workflow, stage)
        if stage_id == "qc":
            return self._stage_qc(project_id, workflow, stage)
        if stage_id == "review":
            return self._stage_review(project_id, workflow, stage)
        if stage_id == "publish":
            return self._stage_publish(project_id, workflow, stage)
        if stage_id == "analytics":
            return self._stage_analytics(project_id, workflow, stage)
        return {"status": "failed", "code": "UNKNOWN_STAGE",
                "message": f"Unknown stage: {stage_id}", "retry_safe": False}

    # Research --------------------------------------------------------------
    def _stage_research(self, project_id: str, workflow: Dict[str, Any],
                        stage: Dict[str, Any]) -> Dict[str, Any]:
        cfg = stage.get("config") or {}
        result = stage.get("result") or {}
        if not cfg.get("enabled", True):
            return {"status": "skipped", "message": "Research disabled"}
        search_id = str(result.get("search_id") or cfg.get("search_id") or "")
        job_id = str(result.get("job_id") or "")
        topic_id = str(result.get("topic_id") or cfg.get("topic_id") or "")
        document = self.research.get(project_id)
        search = self._find_search(document, search_id, job_id)

        if search is not None and search.get("status") == "running" and job_id:
            waited = self._wait_job(project_id, workflow["id"], "research",
                                    "jobs", job_id)
            if waited.get("status") in ("paused", "cancelled"):
                return waited
            document = self.research.get(project_id)
            search = self._find_search(document, search_id, job_id)

        if search is None or search.get("status") not in ("completed", "partial"):
            query = str(cfg.get("query") or "").strip()
            if not search_id and not query:
                return {
                    "status": "paused", "code": "RESEARCH_CONFIG_REQUIRED",
                    "message": "This workflow has no research query or stored "
                               "search. Add one, then resume.",
                    "requires_user_action": "Enter a research query or select "
                                            "an existing completed search.",
                    "retry_safe": True,
                }
            if not topic_id:
                title = str(cfg.get("topic_title") or query or "Workflow research")
                topic = self.research.add(project_id, "topics", {
                    "title": title[:300],
                    "summary": "Created by Workflow Automation from the "
                               "configured research query.",
                })
                topic_id = str(topic["id"])
                self._checkpoint(project_id, workflow["id"], "research",
                                 result={"topic_id": topic_id})
            started = self.research_engine.start_search({
                "project_id": project_id,
                "query": query,
                "provider": cfg.get("provider") or None,
                "capability": cfg.get("capability") or "web_search",
                "limit": int(cfg.get("limit") or 10),
                "topic_id": topic_id,
            })
            search_id = str(started.get("search_id") or "")
            job_id = str((started.get("job") or {}).get("id") or "")
            if not search_id:
                document = self.research.get(project_id)
                found = self._find_search(document, "", job_id)
                search_id = str((found or {}).get("id") or "")
            self._checkpoint(project_id, workflow["id"], "research",
                             result={"search_id": search_id,
                                     "job_id": job_id,
                                     "topic_id": topic_id},
                             message="Research search dispatched")
            waited = self._wait_job(project_id, workflow["id"], "research",
                                    "jobs", job_id)
            if waited.get("status") in ("paused", "cancelled"):
                return waited
            if waited.get("status") in ("failed", "lost", "timeout"):
                return {
                    "status": "failed", "code": "RESEARCH_JOB_FAILED",
                    "message": str(waited.get("error") or waited.get("message")
                                   or "The research job failed."),
                    "retry_safe": True,
                    "requires_user_action": "Check research provider keys/"
                                            "network, then retry.",
                    "details": {"job_id": job_id},
                }
            document = self.research.get(project_id)
            search = self._find_search(document, search_id, job_id)

        if search is None:
            return {"status": "failed", "code": "SEARCH_NOT_FOUND",
                    "message": "The research search record was not persisted.",
                    "retry_safe": True}
        results = list(search.get("results") or [])
        minimum = int(cfg.get("min_results") or 1)
        if len(results) < minimum:
            return {
                "status": "paused", "code": "INSUFFICIENT_RESEARCH",
                "message": f"Research returned {len(results)} result(s); this "
                           f"workflow requires at least {minimum}.",
                "requires_user_action": "Add a source/candidate manually or "
                                        "change the research configuration.",
                "retry_safe": True,
                "details": {"search_id": search.get("id"),
                            "result_count": len(results),
                            "errors": search.get("errors") or []},
            }

        sources_added = 0
        if cfg.get("register_sources", True):
            for item in results:
                url = str(item.get("url") or "").strip()
                if not url:
                    continue
                try:
                    self.research.add_source(project_id, {
                        "title": item.get("title"),
                        "url": url,
                        "publisher": item.get("publisher"),
                        "author": item.get("author"),
                        "published_at": item.get("published_at"),
                        "description": item.get("description"),
                        "source_type": item.get("content_type"),
                        "provider": item.get("provider") or search.get("provider"),
                        "query": search.get("query"),
                        "search_id": search.get("id"),
                        "retrieved_at": item.get("retrieved_at"),
                    }, dedupe=True)
                    sources_added += 1
                except Exception:
                    LOGGER.warning("Could not register workflow source %s",
                                   url, exc_info=True)
        return {
            "status": "succeeded",
            "message": f"Research complete: {len(results)} result(s), "
                       f"{sources_added} source(s) registered",
            "result": {
                "search_id": search.get("id"),
                "topic_id": topic_id or cfg.get("topic_id"),
                "query": search.get("query"),
                "result_count": len(results),
                "sources_registered": sources_added,
                "provider_errors": search.get("errors") or [],
                "completed_at": search.get("finished_at"),
            },
        }

    # Ranking ---------------------------------------------------------------
    def _stage_ranking(self, project_id: str, workflow: Dict[str, Any],
                       stage: Dict[str, Any]) -> Dict[str, Any]:
        cfg = stage.get("config") or {}
        result = stage.get("result") or {}
        if not cfg.get("enabled", True):
            return {"status": "skipped", "message": "Ranking disabled"}
        ranking_id = str(result.get("ranking_id") or cfg.get("ranking_id") or "")
        ranking = None
        if ranking_id:
            ranking = self.rankings.get(project_id, ranking_id)
        if ranking is None:
            topic_id = str(cfg.get("topic_id") or result.get("topic_id") or "")
            if not topic_id:
                research_stage = self._stage(workflow, "research")
                topic_id = str((research_stage.get("result") or {}).get(
                    "topic_id") or "")
            if not topic_id:
                return {
                    "status": "paused", "code": "TOPIC_REQUIRED",
                    "message": "A ranking needs a saved research topic. Add "
                               "one or run a configured research stage first.",
                    "requires_user_action": "Select or create a research topic.",
                    "retry_safe": True,
                }
            title = str(cfg.get("title") or workflow.get("name") or
                        "Workflow ranking")[:300]
            ranking = self.rankings.create(project_id, {
                "title": title,
                "topic_id": topic_id,
                "format": cfg.get("format") or "top10",
                "entry_count": int(cfg.get("entry_count") or 10),
                "orientation": cfg.get("orientation") or "vertical",
                "criteria": cfg.get("criteria") or [],
            })
            ranking_id = str(ranking["id"])
            self._checkpoint(project_id, workflow["id"], "ranking",
                             result={"ranking_id": ranking_id,
                                     "topic_id": topic_id},
                             message="Ranking created")

        if cfg.get("discover", True) and not ranking.get("candidates"):
            search_id = str(result.get("search_id") or "")
            try:
                discovered = self.rankings.discover(
                    project_id, ranking_id, search_id or None,
                    int(cfg.get("discover_limit") or 20))
                ranking = discovered.get("ranking") or ranking
            except EngineError as exc:
                if exc.code == "NO_RESEARCH_RESULTS":
                    return {
                        "status": "paused", "code": "NO_RESEARCH_RESULTS",
                        "message": str(exc),
                        "requires_user_action": "Run a completed research "
                                                "search or add candidates.",
                        "retry_safe": True,
                    }
                raise
        if not ranking.get("candidates"):
            return {
                "status": "paused", "code": "NO_CANDIDATES",
                "message": "No eligible content ideas are attached to this "
                           "ranking. Workflow will not invent them.",
                "requires_user_action": "Add candidates in Ranking Studio, "
                                        "then resume.",
                "retry_safe": True,
                "details": {"ranking_id": ranking_id},
            }

        if not ranking.get("order"):
            if not cfg.get("suggest_order", True):
                return {
                    "status": "paused", "code": "ORDER_REQUIRED",
                    "message": "The ranking has no order and automatic "
                               "suggestion is disabled.",
                    "requires_user_action": "Set the order in Ranking Studio.",
                    "retry_safe": True,
                    "details": {"ranking_id": ranking_id},
                }
            suggested = self.rankings.suggest_order(project_id, ranking_id,
                                                    apply=True)
            proposal = list(suggested.get("proposal") or [])
            if not proposal:
                return {
                    "status": "paused", "code": "SCORES_REQUIRED",
                    "message": "Candidates have no complete criterion scores, "
                               "so no defensible order can be suggested.",
                    "requires_user_action": "Score the candidates in Ranking "
                                            "Studio and set the order, then "
                                            "resume. No scores were invented.",
                    "retry_safe": True,
                    "details": {"ranking_id": ranking_id,
                                "unscored": suggested.get("unscored") or [],
                                "note": suggested.get("note")},
                }
            ranking = suggested.get("ranking") or self.rankings.get(
                project_id, ranking_id)

        view = self.rankings.get(project_id, ranking_id)
        validation = view.get("validation") or {}
        if validation.get("errors"):
            return {
                "status": "paused", "code": "RANKING_INCOMPLETE",
                "message": "The ranking is not production-ready: " +
                           " ".join(validation["errors"][:4]),
                "requires_user_action": "Finish the ranking in Ranking Studio, "
                                        "then resume.",
                "retry_safe": True,
                "details": {"ranking_id": ranking_id,
                            "errors": validation.get("errors") or [],
                            "warnings": validation.get("warnings") or []},
            }
        return {
            "status": "succeeded",
            "message": f"Ranking ready: {len(view.get('order') or [])} ordered "
                       f"entr(y/ies)",
            "result": {
                "ranking_id": ranking_id,
                "order": list(view.get("order") or []),
                "candidate_count": len(view.get("candidates") or []),
                "warnings": validation.get("warnings") or [],
            },
        }

    # Production ------------------------------------------------------------
    def _stage_production(self, project_id: str, workflow: Dict[str, Any],
                          stage: Dict[str, Any]) -> Dict[str, Any]:
        cfg = stage.get("config") or {}
        ranking_id = str((stage.get("result") or {}).get("ranking_id") or "")
        if not ranking_id:
            ranking_stage = self._stage(workflow, "ranking")
            ranking_id = str((ranking_stage.get("result") or {}).get(
                "ranking_id") or "")
        if not ranking_id:
            return {"status": "failed", "code": "RANKING_REQUIRED",
                    "message": "No ranking is available for production.",
                    "retry_safe": True}
        ranking = self.rankings.get(project_id, ranking_id)

        render_cfg = (workflow.get("config") or {}).get("render") or {}
        preset = render_cfg.get("content_preset")
        if preset:
            try:
                project = self._projects.get(project_id)
                framing = dict(project.get("framing") or {})
                if framing.get("content_preset") != preset:
                    framing["content_preset"] = preset
                    self._projects.update(project_id, {"framing": framing})
            except Exception:
                LOGGER.warning("Could not apply workflow content preset",
                               exc_info=True)

        # Imported media is registered by reconciliation, not by the import
        # call. Reconcile before planning so a real source file is available
        # to the existing plan generator instead of being reported missing.
        try:
            self.assets.reconcile(project_id)
        except Exception:
            LOGGER.warning("Could not reconcile assets before planning",
                           exc_info=True)

        if cfg.get("generate_script", True) and not (
                ranking.get("script") or {}).get("sections"):
            ranking = self.rankings.generate_script(project_id, ranking_id)
        if cfg.get("generate_plan", True) and not (
                ranking.get("plan") or {}).get("segments"):
            ranking = self.rankings.generate_plan(project_id, ranking_id)
        script = ranking.get("script") or {}
        plan = ranking.get("plan") or {}
        if not script.get("sections"):
            return {"status": "failed", "code": "SCRIPT_REQUIRED",
                    "message": "No production script exists.",
                    "retry_safe": True,
                    "requires_user_action": "Generate the narrative in "
                                            "Ranking Studio and retry."}
        if not plan.get("segments"):
            return {"status": "failed", "code": "PLAN_REQUIRED",
                    "message": "No production plan exists.", "retry_safe": True}
        missing = [segment for segment in plan.get("segments") or []
                   if segment.get("requires_user_input")]
        if missing:
            return {
                "status": "failed", "code": "MISSING_MEDIA",
                "message": f"{len(missing)} production segment(s) have no "
                           "project visual asset. No unrelated footage was "
                           "substituted.",
                "retry_safe": True,
                "requires_user_action": "Add/import project media or assign "
                                        "visuals in Ranking Studio, then retry.",
                "details": {"segments": [s.get("id") for s in missing]},
            }
        return {
            "status": "succeeded",
            "message": f"Plan ready: {len(script['sections'])} script section(s), "
                       f"{len(plan['segments'])} segment(s)",
            "result": {
                "ranking_id": ranking_id,
                "script_sections": len(script["sections"]),
                "plan_segments": len(plan["segments"]),
                "estimated_duration_s": plan.get("total_duration_s"),
                "visual_source": plan.get("visual_source"),
            },
        }

    # Render ----------------------------------------------------------------
    def _stage_render(self, project_id: str, workflow: Dict[str, Any],
                      stage: Dict[str, Any]) -> Dict[str, Any]:
        cfg = stage.get("config") or {}
        result = stage.get("result") or {}
        if not cfg.get("enabled", True):
            return {"status": "skipped", "message": "Rendering disabled"}
        ranking_id = str(result.get("ranking_id") or "")
        if not ranking_id:
            production = self._stage(workflow, "production")
            ranking_id = str((production.get("result") or {}).get(
                "ranking_id") or "")
        if not ranking_id:
            return {"status": "failed", "code": "RANKING_REQUIRED",
                    "message": "No ranking is available to render.",
                    "retry_safe": True}
        existing_render = str(result.get("render_id") or "")
        existing_path = str(result.get("path") or "")
        if existing_render and existing_path and os.path.isfile(existing_path):
            return {
                "status": "succeeded",
                "message": "Render already completed; reused persisted output",
                "result": {"render_id": existing_render,
                           "ranking_id": ranking_id,
                           "path": existing_path},
            }

        job_id = str(result.get("render_job_id") or "")
        job = None
        if job_id:
            try:
                job = self.queue.get(job_id)
            except Exception:
                job = None
        if job is None:
            job = self.queue.enqueue(
                "ranking_render", project_id,
                {"ranking_id": ranking_id,
                 "options": {
                     "narration": bool((workflow.get("config") or {}).get(
                         "render", {}).get("narration", True)),
                     "captions": bool((workflow.get("config") or {}).get(
                         "render", {}).get("captions", True)),
                 }},
                message=f"Workflow render: {workflow.get('name')}",
                category="rendering")
            job_id = str(job["id"])
            self._checkpoint(project_id, workflow["id"], "render",
                             result={"render_job_id": job_id,
                                     "ranking_id": ranking_id},
                             message="Render queued")
            self.queue.wake()
        else:
            self._checkpoint(project_id, workflow["id"], "render",
                             result={"render_job_id": job_id},
                             message="Resuming render job")
        if job.get("status") == "paused":
            try:
                self.queue.resume(job_id)
            except Exception:
                pass

        waited = self._wait_job(project_id, workflow["id"], "render",
                                "queue", job_id)
        if waited.get("status") in ("paused", "cancelled"):
            return waited
        if waited.get("status") == "timeout":
            return {"status": "failed", "code": "RENDER_TIMEOUT",
                    "message": waited.get("message") or "Render timed out",
                    "retry_safe": True,
                    "details": {"render_job_id": job_id}}
        if waited.get("status") == "failed":
            return {"status": "failed", "code": waited.get("error_code") or
                    "RENDER_FAILED",
                    "message": waited.get("error") or "Rendering failed",
                    "retry_safe": True,
                    "details": {"job_id": job_id}}
        if waited.get("status") != "completed":
            return {"status": "failed", "code": "RENDER_LOST",
                    "message": waited.get("message") or
                               "The render job no longer exists.",
                    "retry_safe": True}
        job_result = dict(waited.get("result") or {})
        render_id = str(job_result.get("render_id") or "")
        if not render_id:
            try:
                ranking = self.rankings.get(project_id, ranking_id)
                render_id = str(ranking.get("render_id") or "")
                job_result.update(ranking.get("render") or {})
            except Exception:
                render_id = ""
        path = str(job_result.get("path") or "")
        if not render_id or not path or not os.path.isfile(path):
            return {"status": "failed", "code": "RENDER_OUTPUT_MISSING",
                    "message": "The render job finished without a usable output "
                               "file.",
                    "retry_safe": True}
        return {
            "status": "succeeded",
            "message": f"Render complete: {render_id}",
            "result": {
                **job_result,
                "render_job_id": job_id,
                "ranking_id": ranking_id,
                "render_id": render_id,
                "path": path,
            },
        }

    # QC --------------------------------------------------------------------
    def _stage_qc(self, project_id: str, workflow: Dict[str, Any],
                  stage: Dict[str, Any]) -> Dict[str, Any]:
        cfg = stage.get("config") or {}
        if not cfg.get("enabled", True):
            return {"status": "skipped", "message": "QC disabled"}
        render_stage = self._stage(workflow, "render")
        render = render_stage.get("result") or {}
        qc = render.get("qc") or {}
        if not qc:
            return {"status": "failed", "code": "QC_REPORT_MISSING",
                    "message": "The render has no QC report.",
                    "retry_safe": True,
                    "requires_user_action": "Re-render and inspect the output."}
        passed = bool(qc.get("passed"))
        if cfg.get("require_pass", True) and not passed:
            return {
                "status": "failed", "code": "QC_FAILED",
                "message": str(qc.get("summary") or "QC failed"),
                "retry_safe": False,
                "requires_user_action": "Inspect the QC issues, fix the "
                                        "production, and retry from render.",
                "details": qc,
            }
        return {"status": "succeeded",
                "message": str(qc.get("summary") or "QC passed"),
                "result": {"qc": qc, "render_id": render.get("render_id")}}

    # Review ----------------------------------------------------------------
    def _stage_review(self, project_id: str, workflow: Dict[str, Any],
                      stage: Dict[str, Any]) -> Dict[str, Any]:
        cfg = stage.get("config") or {}
        if not cfg.get("enabled", True):
            return {"status": "skipped", "message": "Review gate disabled"}
        render_result = self._stage(workflow, "render").get("result") or {}
        render_id = str(render_result.get("render_id") or "")
        if not render_id:
            return {"status": "failed", "code": "RENDER_REQUIRED",
                    "message": "No rendered output is available for review.",
                    "retry_safe": True}
        record = self.reviews.get(project_id, "clip", render_id)
        if record is None:
            record = self.reviews.decide(
                project_id, "clip", render_id, "pending", "NoClip workflow",
                "Rendered workflow output awaiting human approval.",
                source="workflow")
        status = str(record.get("status") or "pending")
        if status == "approved":
            return {
                "status": "succeeded",
                "message": "Canonical review approved",
                "result": {"render_id": render_id, "review": record},
            }
        if status in ("rejected", "needs_revision"):
            return {
                "status": "failed", "code": "REVIEW_REJECTED",
                "message": f"The canonical review is {status}.",
                "retry_safe": False,
                "requires_user_action": "Revise and re-render; the previous "
                                        "output remains available.",
                "details": {"render_id": render_id,
                            "note": record.get("note")},
            }
        return {
            "status": "waiting",
            "message": "Waiting for approval in Review & Approval",
            "result": {"render_id": render_id, "review": record,
                       "review_status": status},
        }

    # Publish ---------------------------------------------------------------
    def _stage_publish(self, project_id: str, workflow: Dict[str, Any],
                       stage: Dict[str, Any]) -> Dict[str, Any]:
        cfg = stage.get("config") or {}
        result = stage.get("result") or {}
        if not cfg.get("enabled", True):
            return {"status": "skipped", "message": "Publishing disabled"}
        render_result = self._stage(workflow, "render").get("result") or {}
        render_id = str(render_result.get("render_id") or "")
        if not render_id:
            return {"status": "failed", "code": "RENDER_REQUIRED",
                    "message": "No rendered output exists to publish.",
                    "retry_safe": True}
        review = self.reviews.get(project_id, "clip", render_id)
        if str((review or {}).get("status") or "pending") != "approved":
            return {
                "status": "paused", "code": "APPROVAL_REQUIRED",
                "message": "Workflow publishing requires canonical approval. "
                           "No override is available inside a workflow.",
                "requires_user_action": "Approve the output in Review & "
                                        "Approval, then resume.",
                "retry_safe": True,
            }
        try:
            yt = self.youtube.status()
        except EngineError as exc:
            return {"status": "paused", "code": exc.code,
                    "message": str(exc),
                    "requires_user_action": "Reconnect YouTube in Publishing.",
                    "retry_safe": True}
        if not yt.get("configured"):
            return {"status": "paused", "code": "YT_NOT_CONFIGURED",
                    "message": "No YouTube OAuth client is configured.",
                    "requires_user_action": "Add a Google desktop OAuth client "
                                            "in Settings, then resume.",
                    "retry_safe": True}
        if yt.get("status") != "connected":
            return {"status": "paused", "code": "YT_NOT_CONNECTED",
                    "message": "YouTube is not connected.",
                    "requires_user_action": "Reconnect the channel in "
                                            "Publishing, then resume.",
                    "retry_safe": True}

        publication_id = str(result.get("publication_id") or "")
        if publication_id:
            return self._continue_publication(project_id, workflow, stage,
                                              publication_id)

        # Crash safety: the ledger is authoritative. If an upload was already
        # created for this render before the workflow checkpoint, continue it
        # instead of creating a duplicate publication.
        try:
            existing = self.publications.find_by_render(project_id, render_id)
        except Exception:
            existing = None
        if existing and str(existing.get("state")) not in (
                "FAILED", "RETRYING", "CANCELLED"):
            publication_id = str(existing.get("id") or "")
            self._checkpoint(project_id, workflow["id"], "publish",
                             result={"publication_id": publication_id,
                                     "render_id": render_id,
                                     "recovered": True},
                             message="Recovered existing publication record")
            return self._continue_publication(project_id, workflow, stage,
                                              publication_id)

        if self._publish_start is None or self._publish_validate is None:
            return {"status": "failed", "code": "PUBLISHER_UNAVAILABLE",
                    "message": "Publishing integration is unavailable.",
                    "retry_safe": True}
        ranking = None
        try:
            ranking_id = str(render_result.get("ranking_id") or "")
            ranking = self.rankings.get(project_id, ranking_id)
        except Exception:
            ranking = None
        metadata = self._metadata_for(project_id, workflow, ranking)
        thumbnail = str(cfg.get("thumbnail_asset_id") or "") or None
        try:
            validation = self._publish_validate(
                project_id, render_id, metadata, thumbnail)
        except EngineError as exc:
            return {"status": "failed", "code": exc.code,
                    "message": str(exc), "retry_safe": True}
        blockers = list(validation.get("blockers") or [])
        if blockers:
            auth_block = any("OAuth" in item or "connected" in item
                             for item in blockers)
            return {
                "status": "paused" if auth_block else "failed",
                "code": "YT_AUTH_REQUIRED" if auth_block else
                        "PUBLISH_VALIDATION_FAILED",
                "message": "; ".join(blockers),
                "requires_user_action": ("Connect/reconnect YouTube." if
                                        auth_block else
                                        "Fix the publishing validation issue."),
                "retry_safe": True,
                "details": validation,
            }
        try:
            started = self._publish_start(
                project_id, render_id, metadata, workflow["id"], thumbnail)
        except EngineError as exc:
            auth = exc.code in ("YT_NOT_CONNECTED", "YT_NOT_CONFIGURED",
                                "AUTH_REQUIRED")
            return {
                "status": "paused" if auth else "failed",
                "code": exc.code, "message": str(exc),
                "requires_user_action": ("Reconnect YouTube." if auth else
                                        "Inspect the publication error."),
                "retry_safe": True,
            }
        publication_id = str(started.get("publication_id") or "")
        job_id = str((started.get("job") or {}).get("id") or "")
        self._checkpoint(project_id, workflow["id"], "publish",
                         result={"publication_id": publication_id,
                                 "publish_job_id": job_id,
                                 "render_id": render_id,
                                 "metadata": metadata},
                         message="Upload dispatched")
        if job_id:
            waited = self._wait_job(project_id, workflow["id"], "publish",
                                    "jobs", job_id)
            if waited.get("status") in ("paused", "cancelled"):
                return waited
            if waited.get("status") == "failed":
                return self._publication_failure(
                    project_id, publication_id,
                    str(waited.get("error_code") or "UPLOAD_FAILED"),
                    str(waited.get("error") or "Upload failed"))
        return self._continue_publication(project_id, workflow, stage,
                                          publication_id)

    def _publication_failure(self, project_id: str, publication_id: str,
                             code: str, message: str) -> Dict[str, Any]:
        auth = code in ("YT_NOT_CONNECTED", "YT_NOT_CONFIGURED",
                        "AUTH_REQUIRED", "SECRET_SCOPE_MISMATCH")
        return {
            "status": "paused" if auth else "failed",
            "code": code, "message": message,
            "requires_user_action": ("Reconnect YouTube." if auth else
                                    "Open Publishing to inspect/retry safely."),
            "retry_safe": True,
            "details": {"publication_id": publication_id},
        }

    def _continue_publication(self, project_id: str, workflow: Dict[str, Any],
                              stage: Dict[str, Any],
                              publication_id: str) -> Dict[str, Any]:
        deadline = time.time() + PUBLISH_POLL_TIMEOUT_S
        while time.time() < deadline:
            current = self._get(project_id, workflow["id"])
            if current.get("status") == "PAUSED":
                return {"status": "paused"}
            if current.get("status") == "CANCELLED":
                return {"status": "cancelled"}
            try:
                record = self.publications.get(project_id, publication_id)
            except Exception:
                return {"status": "failed", "code": "PUBLICATION_LOST",
                        "message": "The publication record no longer exists.",
                        "retry_safe": False}
            state = str(record.get("state") or "").upper()
            if state in ("PUBLISHED", "SCHEDULED"):
                return {
                    "status": "succeeded",
                    "message": f"Publication {state.lower()}",
                    "result": {
                        "publication_id": publication_id,
                        "state": state,
                        "video_id": record.get("video_id"),
                        "url": record.get("url"),
                        "publish_at": record.get("publish_at"),
                        "workflow_id": workflow["id"],
                    },
                }
            if state in ("FAILED", "CANCELLED"):
                error = record.get("error") or {}
                return self._publication_failure(
                    project_id, publication_id,
                    str(error.get("code") or state),
                    str(error.get("message") or f"Publication is {state}"))
            if state == "AUTH_REQUIRED":
                return {"status": "paused", "code": "YT_AUTH_REQUIRED",
                        "message": "YouTube authentication is required.",
                        "requires_user_action": "Reconnect YouTube, then resume.",
                        "retry_safe": True,
                        "details": {"publication_id": publication_id}}
            if state in ("UPLOADED", "PROCESSING") and self._publish_poll:
                self._message(project_id, workflow["id"], "publish",
                              "Waiting for YouTube processing...")
                try:
                    self._publish_poll(project_id, publication_id)
                except EngineError as exc:
                    return self._publication_failure(
                        project_id, publication_id, exc.code, str(exc))
                time.sleep(1.0)
                continue
            if state in ("QUEUED", "UPLOADING", "RETRYING"):
                job_id = str(record.get("job_id") or "")
                if job_id:
                    waited = self._wait_job(project_id, workflow["id"],
                                            "publish", "jobs", job_id)
                    if waited.get("status") in ("paused", "cancelled"):
                        return waited
                else:
                    time.sleep(1.0)
                continue
            time.sleep(1.0)
        return {
            "status": "paused", "code": "PUBLICATION_STILL_PROCESSING",
            "message": "YouTube is still processing the upload.",
            "requires_user_action": "Resume to poll the publication again.",
            "retry_safe": True,
            "details": {"publication_id": publication_id},
        }

    # Analytics -------------------------------------------------------------
    def _stage_analytics(self, project_id: str, workflow: Dict[str, Any],
                         stage: Dict[str, Any]) -> Dict[str, Any]:
        cfg = stage.get("config") or {}
        result = stage.get("result") or {}
        if not cfg.get("enabled", True):
            return {"status": "skipped", "message": "Analytics disabled"}
        publication = (self._stage(workflow, "publish").get("result") or {})
        publication_id = str(publication.get("publication_id") or
                             result.get("publication_id") or "")
        video_id = str(publication.get("video_id") or "")
        association = {
            "project_id": project_id,
            "publication_id": publication_id or None,
            "video_id": video_id or None,
            "workflow_id": workflow["id"],
            "ranking_id": str((self._stage(workflow, "ranking").get("result")
                               or {}).get("ranking_id") or "") or None,
            "research_topic_id": str((self._stage(workflow, "research").get(
                "result") or {}).get("topic_id") or "") or None,
        }
        try:
            status = self.analytics.status()
        except Exception as exc:
            status = {"configured": False, "connected": False,
                      "detail": str(exc)}
        if not status.get("configured") or not status.get("connected"):
            reason = ("YouTube analytics is not connected; the publication and "
                      "workflow association was recorded, but no data was "
                      "invented.")
            if cfg.get("required", False):
                return {
                    "status": "paused", "code": "ANALYTICS_AUTH_REQUIRED",
                    "message": reason,
                    "requires_user_action": "Connect YouTube analytics, then "
                                            "resume.",
                    "retry_safe": True, "result": association,
                }
            return {"status": "skipped", "message": reason,
                    "result": {**association, "sync_state": "unavailable"}}
        if not cfg.get("sync", True):
            return {"status": "succeeded",
                    "message": "Association recorded; automatic sync disabled",
                    "result": {**association, "sync_requested": False,
                               "analytics": status}}
        try:
            started = self.analytics.start_sync()
        except EngineError as exc:
            auth = "AUTH" in exc.code or "CONNECT" in exc.code
            if auth and not cfg.get("required", False):
                return {"status": "skipped", "message": str(exc),
                        "result": {**association,
                                   "sync_state": "auth_required"}}
            return {"status": "paused" if auth else "failed",
                    "code": exc.code, "message": str(exc),
                    "requires_user_action": ("Reconnect YouTube." if auth else
                                            "Inspect Analytics and retry."),
                    "retry_safe": True, "result": association}
        job_id = str((started.get("job") or {}).get("id") or "")
        if job_id:
            waited = self._wait_job(project_id, workflow["id"], "analytics",
                                    "jobs", job_id,
                                    timeout=ANALYTICS_WAIT_TIMEOUT_S)
            if waited.get("status") in ("paused", "cancelled"):
                return waited
            if waited.get("status") in ("failed", "timeout", "lost"):
                failure = self.analytics.status().get("sync") or {}
                error = failure.get("last_error") or {}
                code = str(error.get("code") or "ANALYTICS_SYNC_FAILED")
                if "AUTH" in code and not cfg.get("required", False):
                    return {"status": "skipped",
                            "message": str(error.get("message") or code),
                            "result": {**association,
                                       "sync_state": "auth_required"}}
                return {"status": "failed", "code": code,
                        "message": str(error.get("message") or
                                       "Analytics synchronization failed."),
                        "retry_safe": True,
                        "requires_user_action": "Inspect Analytics quota/auth "
                                                "state, then retry.",
                        "result": association}
        final = self.analytics.status()
        sync = final.get("sync") or {}
        state = str(sync.get("state") or "unknown")
        if state in ("success", "partial"):
            return {"status": "succeeded",
                    "message": f"Analytics synchronized ({state})",
                    "result": {**association, "sync_state": state,
                               "analytics": final}}
        if state == "running":
            return {"status": "paused", "code": "ANALYTICS_STILL_RUNNING",
                    "message": "Analytics synchronization is still running.",
                    "requires_user_action": "Resume to check again.",
                    "retry_safe": True, "result": association}
        error = sync.get("last_error") or {}
        code = str(error.get("code") or "ANALYTICS_SYNC_FAILED")
        if "AUTH" in code and not cfg.get("required", False):
            return {"status": "skipped",
                    "message": str(error.get("message") or code),
                    "result": {**association, "sync_state": "auth_required"}}
        return {"status": "failed", "code": code,
                "message": str(error.get("message") or
                               "Analytics did not synchronize."),
                "retry_safe": True, "result": association}

