"""Research provider abstraction (Milestone C).

A provider is a controlled tool with declared capabilities, a fixed API host,
its own timeout budget, a per-provider rate limiter and a normalizer that
produces the SAME result shape regardless of vendor:

```
{provider, capability, external_id, title, url, canonical_url, publisher,
 author, published_at, retrieved_at, content_type, description, language,
 metadata{}}
```

Missing fields stay None and are reported as `unavailable`; nothing is
fabricated. `retrieved_at` (when we fetched it) is always separate from
`published_at` (when the publisher says it was published).

Providers never receive a raw user URL for search. Page retrieval is done by
`SafeFetcher` in `net_guard`, not by a provider SDK.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.errors import EngineError
from services import net_guard

LOGGER = logging.getLogger("engine.research.providers")

CAPABILITIES = ("web_search", "news_search", "video_search", "page_retrieval",
                "metadata")

CAPABILITY_LABELS = {
    "web_search": "Web search",
    "news_search": "News / articles",
    "video_search": "Video discovery",
    "page_retrieval": "Page retrieval",
    "metadata": "Metadata extraction",
}


class ProviderError(EngineError):
    """A classified provider failure; `kind` is stable and UI-friendly."""

    default_code = "PROVIDER_ERROR"

    def __init__(self, message: str, *, kind: str = "error",
                 retryable: bool = False, provider: str = "",
                 details: Optional[Dict[str, Any]] = None):
        super().__init__(message, code=f"PROVIDER_{kind.upper()}",
                         details={"kind": kind, "retryable": retryable,
                                  "provider": provider, **(details or {})})
        self.kind = kind
        self.retryable = retryable
        self.provider = provider


@dataclass
class Usage:
    """Per-process usage counters. Honest: only calls we actually made."""

    calls: int = 0
    failures: int = 0
    last_call_at: Optional[str] = None
    last_error: Optional[str] = None
    day: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"calls": self.calls, "failures": self.failures,
                "last_call_at": self.last_call_at,
                "last_error": self.last_error,
                "day": self.day or _utc_day()}


@dataclass
class RateLimiter:
    """Token-free fixed window: at most `per_minute` calls and `min_interval_s`.

    Deterministic and dependency-free. A refusal is classified
    `rate_limited` and never retried automatically.
    """

    per_minute: int = 30
    min_interval_s: float = 1.0
    _calls: List[float] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def acquire(self, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            cutoff = now - 60.0
            self._calls = [t for t in self._calls if t >= cutoff]
            if self._calls and now - self._calls[-1] < self.min_interval_s:
                wait = round(self.min_interval_s - (now - self._calls[-1]), 2)
                raise ProviderError(
                    f"Rate limit: wait about {wait}s before another request",
                    kind="rate_limited")
            if len(self._calls) >= self.per_minute:
                raise ProviderError(
                    f"Rate limit: {self.per_minute} requests per minute reached",
                    kind="rate_limited")
            self._calls.append(now)


def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Credentials:
    """Minimal interface the registry needs; implemented by ResearchSecrets."""

    def get(self, provider: str) -> Optional[str]:  # pragma: no cover
        raise NotImplementedError


class ResearchProvider:
    name = ""
    label = ""
    homepage = ""
    capabilities: Tuple[str, ...] = ()
    #: Fixed API hosts. A provider can only talk to these.
    api_hosts: Tuple[str, ...] = ()
    requires_key = False
    rate_limit = 30
    min_interval = 1.0

    def __init__(self, credentials: Optional[Credentials] = None,
                 fetcher: Optional[net_guard.SafeFetcher] = None,
                 clock: Optional[Any] = None):
        self._credentials = credentials
        self._fetcher = fetcher or net_guard.SafeFetcher()
        self._clock = clock or time.monotonic
        self._sleep = time.sleep
        self.limiter = RateLimiter(per_minute=self.rate_limit,
                                   min_interval_s=self.min_interval)
        self.usage = Usage()

    # ------------------------------------------------------------- interface
    def configured(self) -> bool:
        if not self.requires_key:
            return True
        return bool(self._credentials and self._credentials.get(self.name))

    def status(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "homepage": self.homepage,
            "capabilities": list(self.capabilities),
            "unsupported": [c for c in CAPABILITIES
                            if c not in self.capabilities],
            "configured": self.configured(),
            "requires_key": self.requires_key,
            "detail": (None if self.configured() else
                       f"{self.label} needs an API key before it can be used."),
            "usage": self.usage.to_dict(),
            "rate_limit": {"per_minute": self.rate_limit,
                           "min_interval_s": self.min_interval},
        }

    def search(self, query: str, capability: str = "web_search",
               limit: int = 10) -> List[Dict[str, Any]]:
        raise ProviderError(f"{self.label} cannot search",
                            kind="unsupported", provider=self.name)

    def retrieve(self, url: str) -> Dict[str, Any]:
        raise ProviderError(f"{self.label} cannot retrieve pages",
                            kind="unsupported", provider=self.name)

    # ---------------------------------------------------------------- shared
    def _begin(self) -> None:
        if not self.configured():
            raise ProviderError(
                f"{self.label} is not configured",
                kind="not_configured", provider=self.name)
        self.limiter.acquire(now=self._clock())
        self.usage.calls += 1
        if self.usage.day != _utc_day():
            self.usage.day = _utc_day()
            self.usage.calls = 1

    def _finish_error(self, exc: ProviderError) -> None:
        self.usage.failures += 1
        self.usage.last_error = str(exc)[:300]

    def _json_request(self, url: str, *, method: str = "GET",
                      payload: Optional[Dict[str, Any]] = None,
                      headers: Optional[Dict[str, str]] = None,
                      timeout: float = 10.0,
                      retries: int = 2) -> Dict[str, Any]:
        """Bounded request with classified errors and safe retries."""
        body = None
        all_headers = dict(headers or {})
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            all_headers["Content-Type"] = "application/json"
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self._fetcher.fetch(
                    url, method=method, body=body, headers=all_headers,
                    timeout=timeout, max_bytes=512 * 1024,
                    allowed_content_types=("application/json", "text/json"))
                try:
                    parsed = json.loads(response["text"])
                except (ValueError, TypeError) as exc:
                    raise ProviderError(
                        f"{self.label} returned unreadable JSON",
                        kind="bad_response", retryable=True,
                        provider=self.name) from exc
                if not isinstance(parsed, dict):
                    raise ProviderError(
                        f"{self.label} returned an unexpected payload",
                        kind="bad_response", provider=self.name)
                self.usage.last_call_at = _now_iso()
                self.usage.last_error = None
                return parsed
            except net_guard.FetchError as exc:
                retryable = exc.code in ("TIMEOUT", "NETWORK_ERROR") or (
                    exc.code == "HTTP_ERROR"
                    and int((exc.details or {}).get("status") or 0) >= 500)
                kind = {
                    "TIMEOUT": "timeout",
                    "NETWORK_ERROR": "network",
                    "HTTP_ERROR": ("rate_limited"
                                   if int((exc.details or {}).get("status") or 0) == 429
                                   else "http"),
                    "CONTENT_TYPE_BLOCKED": "bad_response",
                    "RESPONSE_TOO_LARGE": "bad_response",
                }.get(exc.code, "error")
                refused = ProviderError(
                    f"{self.label}: {exc}", kind=kind,
                    retryable=retryable and attempt < retries + 1,
                    provider=self.name, details=exc.details)
                if retryable and attempt < retries + 1:
                    self._sleep(0.6 * attempt)
                    continue
                raise refused from exc


# ---------------------------------------------------------------------------
# Wikipedia — real, key-free, official MediaWiki API
# ---------------------------------------------------------------------------

class WikipediaProvider(ResearchProvider):
    name = "wikipedia"
    label = "Wikipedia (MediaWiki API)"
    homepage = "https://www.wikipedia.org/"
    capabilities = ("web_search", "page_retrieval", "metadata")
    api_hosts = ("en.wikipedia.org",)
    requires_key = False
    rate_limit = 30
    min_interval = 1.0

    SEARCH_URL = ("https://en.wikipedia.org/w/api.php?action=query&list=search"
                  "&format=json&formatversion=2&srnamespace=0&srprop=snippet")
    SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/"

    def search(self, query: str, capability: str = "web_search",
               limit: int = 10) -> List[Dict[str, Any]]:
        if capability not in ("web_search",):
            raise ProviderError(
                f"Wikipedia does not support {capability}",
                kind="unsupported", provider=self.name)
        query = (query or "").strip()
        if len(query) < 2:
            raise ProviderError("Search term is too short", kind="bad_request",
                                provider=self.name)
        limit = max(1, min(int(limit), 20))
        self._begin()
        try:
            url = (f"{self.SEARCH_URL}&srsearch="
                   f"{urllib.parse.quote(query)}&srlimit={limit}")
            payload = self._json_request(url)
        except ProviderError as exc:
            self._finish_error(exc)
            raise
        rows = (((payload.get("query") or {}).get("search")) or [])
        retrieved_at = _now_iso()
        results: List[Dict[str, Any]] = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            page_id = row.get("pageid")
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            snippet = re.sub(r"<[^>]+>", "", str(row.get("snippet") or ""))
            snippet = _unescape(snippet)
            results.append({
                "provider": self.name,
                "capability": capability,
                "external_id": str(page_id) if page_id is not None else None,
                "title": title[:500],
                "url": (f"https://en.wikipedia.org/?curid={page_id}"
                        if page_id is not None else
                        "https://en.wikipedia.org/wiki/"
                        + urllib.parse.quote(title.replace(" ", "_"))),
                "canonical_url": None,
                "publisher": "Wikipedia",
                "author": None,
                "published_at": None,          # not provided by this endpoint
                "retrieved_at": retrieved_at,
                "content_type": "article",
                "description": snippet[:1000] or None,
                "language": "en",
                "metadata": {
                    "source": "MediaWiki search",
                    "published_at_unavailable": True,
                    "note": ("Wikipedia does not expose an article publication "
                             "date here; last-edit timestamps are not "
                             "publication dates."),
                },
            })
        return results

    def retrieve(self, url: str) -> Dict[str, Any]:
        parts = urllib.parse.urlsplit(url)
        if not net_guard.host_matches(parts.hostname or "", self.api_hosts):
            raise ProviderError("Not a Wikipedia URL", kind="unsupported",
                                provider=self.name)
        self._begin()
        title = ""
        curid = urllib.parse.parse_qs(parts.query).get("curid")
        if curid:
            payload = self._json_request(
                "https://en.wikipedia.org/w/api.php?action=query&prop=extracts"
                "|pageimages&exintro=1&explaintext=1&piprop=original"
                "&format=json&formatversion=2&pageids=" + curid[0])
            pages = ((payload.get("query") or {}).get("pages")) or []
            page = pages[0] if pages else {}
            title = str(page.get("title") or "")
        else:
            title = urllib.parse.unquote(parts.path.split("/wiki/")[-1])
        if not title:
            raise ProviderError("Wikipedia article not identified",
                                kind="bad_response", provider=self.name)
        try:
            summary = self._json_request(
                self.SUMMARY_URL + urllib.parse.quote(title.replace(" ", "_")),
                retries=1)
        except ProviderError as exc:
            self._finish_error(exc)
            raise
        return {
            "title": summary.get("title") or title,
            "description": summary.get("description"),
            "author": None,
            "publisher": "Wikipedia",
            "published_at": None,
            "canonical_url_candidate": (
                ((summary.get("content_urls") or {}).get("desktop") or {})
                .get("page")),
            "language": summary.get("lang") or "en",
            "text": str(summary.get("extract") or "")[:net_guard.MAX_EXCERPT_CHARS],
            "retrieved_at": _now_iso(),
            "license": "CC BY-SA 4.0 (Wikipedia text)",
            "rights_status": "LICENSED",
            "rights_basis": "Wikipedia article text is CC BY-SA 4.0; "
                            "attribution and share-alike are required.",
        }


def _unescape(value: str) -> str:
    import html as html_module
    return html_module.unescape(value)


# ---------------------------------------------------------------------------
# Exa — official keyed search API (semantic web + news)
# ---------------------------------------------------------------------------

class ExaProvider(ResearchProvider):
    name = "exa"
    label = "Exa"
    homepage = "https://exa.ai/"
    capabilities = ("web_search", "news_search")
    api_hosts = ("api.exa.ai",)
    requires_key = True
    rate_limit = 20
    min_interval = 1.0

    SEARCH_URL = "https://api.exa.ai/search"

    def search(self, query: str, capability: str = "web_search",
               limit: int = 10) -> List[Dict[str, Any]]:
        if capability not in self.capabilities:
            raise ProviderError(f"Exa does not support {capability} here",
                                kind="unsupported", provider=self.name)
        query = (query or "").strip()
        if len(query) < 2:
            raise ProviderError("Search term is too short", kind="bad_request",
                                provider=self.name)
        limit = max(1, min(int(limit), 20))
        self._begin()
        key = self._credentials.get(self.name) if self._credentials else None
        payload: Dict[str, Any] = {
            "query": query,
            "numResults": limit,
            "type": "auto",
            "contents": {"text": {"maxCharacters": 400}},
        }
        if capability == "news_search":
            payload["category"] = "news"
        try:
            body = self._json_request(
                self.SEARCH_URL, method="POST", payload=payload,
                headers={"x-api-key": str(key)},
                timeout=15.0)
        except ProviderError as exc:
            self._finish_error(exc)
            raise
        results: List[Dict[str, Any]] = []
        for row in (body.get("results") or [])[:limit]:
            if not isinstance(row, dict):
                continue
            url = str(row.get("url") or "").strip()
            if not url:
                continue
            published = row.get("publishedDate")
            results.append({
                "provider": self.name,
                "capability": capability,
                "external_id": row.get("id"),
                "title": str(row.get("title") or "").strip()[:500] or None,
                "url": url,
                "canonical_url": None,
                "publisher": _domain(url),
                "author": (str(row.get("author"))[:300]
                           if row.get("author") else None),
                "published_at": _normalize_date(published),
                "retrieved_at": _now_iso(),
                "content_type": "news" if capability == "news_search" else "article",
                "description": (str(row.get("text") or "")[:1000] or None),
                "language": None,
                "metadata": {
                    "source": "Exa search",
                    "score": row.get("score"),
                    "published_at_unavailable": published is None,
                },
            })
        return results


def _domain(url: str) -> str:
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _normalize_date(value: Any) -> Optional[str]:
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class ProviderRegistry:
    """Owns provider instances, status and capability dispatch."""

    def __init__(self, credentials: Optional[Credentials] = None,
                 fetcher: Optional[net_guard.SafeFetcher] = None,
                 providers: Optional[Iterable[ResearchProvider]] = None):
        self._providers: List[ResearchProvider] = list(providers or [
            WikipediaProvider(credentials, fetcher),
            ExaProvider(credentials, fetcher),
        ])

    def get(self, name: str) -> ResearchProvider:
        for provider in self._providers:
            if provider.name == name:
                return provider
        raise ProviderError(f"Unknown research provider: {name}",
                            kind="unknown_provider")

    def all(self) -> List[ResearchProvider]:
        return list(self._providers)

    def status(self) -> Dict[str, Any]:
        providers = [p.status() for p in self._providers]
        capabilities: Dict[str, List[str]] = {}
        for capability in CAPABILITIES:
            capabilities[capability] = [
                p.name for p in self._providers
                if capability in p.capabilities and p.configured()]
        return {
            "providers": providers,
            "capabilities": capabilities,
            "usable": [p.name for p in self._providers if p.configured()],
            "offline_safe": True,
            "note": ("Research needs a configured provider. Local clipping, "
                     "review and rendering work without one."),
        }

    def for_capability(self, capability: str,
                       name: Optional[str] = None) -> List[ResearchProvider]:
        if name:
            provider = self.get(name)
            if capability not in provider.capabilities:
                raise ProviderError(
                    f"{provider.label} does not support {capability}",
                    kind="unsupported", provider=provider.name)
            if not provider.configured():
                raise ProviderError(
                    f"{provider.label} is not configured",
                    kind="not_configured", provider=provider.name)
            return [provider]
        usable = [p for p in self._providers
                  if capability in p.capabilities and p.configured()]
        if not usable:
            raise ProviderError(
                f"No configured provider supports {capability}",
                kind="not_configured")
        return usable
