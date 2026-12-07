"""Controlled network access for the research engine (Milestone C).

Nothing in the research pipeline fetches a URL directly. Every external
request passes this module, which enforces:

- http/https only, no credentials in the URL, no exotic ports;
- a provider allow-list (API hosts) for search calls;
- DNS resolution + rejection of loopback/private/link-local/CGNAT/reserved
  addresses, for the start URL and for every redirect hop;
- a redirect budget, with each hop re-validated the same way;
- response size caps and content-type allow-lists;
- timeouts, no proxies, no cookies, no credential forwarding.

A page is untrusted data. `extract_html` parses it with the standard library
`HTMLParser` and never executes scripts. `<script>`/`<style>`/`<noscript>`
bodies are dropped, and only visible text is returned.

Residual risk: a hostile DNS server could answer differently between our
lookup and urllib's own connection (DNS rebinding). We validate before the
request and re-validate the final URL afterwards, and we never forward
cookies/auth headers, which removes the useful impact of such a race. There
is no socket pinning in this build.
"""
from __future__ import annotations

import html as html_module
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from core.errors import EngineError

MAX_URL_LENGTH = 2048
ALLOWED_SCHEMES = ("http", "https")
ALLOWED_PORTS = (80, 443)
REDIRECT_LIMIT = 3
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
HARD_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT = 10.0
MAX_EXCERPT_CHARS = 40_000

CONTENT_TYPE_ALLOWLIST = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/json",
    "application/xml",
    "text/xml",
    "application/rss+xml",
    "application/atom+xml",
)

USER_AGENT = ("NoClipResearch/1.0 (+local desktop research; "
              "respects robots and provider terms)")

_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "metadata",
    "metadata.google.internal",
    "instance-data",
    "169.254.169.254",
}


class UrlError(EngineError):
    default_code = "URL_BLOCKED"


class FetchError(EngineError):
    default_code = "FETCH_FAILED"


# ---------------------------------------------------------------------------
# URL + address validation
# ---------------------------------------------------------------------------

def validate_url(url: str, *, allow_http: bool = True) -> Dict[str, Any]:
    """Parse and sanity-check a URL; raises UrlError with a stable code."""
    if not isinstance(url, str):
        raise UrlError("A URL must be text", code="URL_INVALID")
    text = url.strip()
    if not text:
        raise UrlError("A URL is required", code="URL_INVALID")
    if len(text) > MAX_URL_LENGTH:
        raise UrlError("URL is longer than the allowed maximum",
                       code="URL_INVALID")
    if any(ord(ch) < 0x20 for ch in text):
        raise UrlError("URL contains control characters", code="URL_INVALID")
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise UrlError(f"Malformed URL: {exc}", code="URL_INVALID") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UrlError(f"Refused URL scheme: {scheme or '(none)'}",
                       code="URL_SCHEME_BLOCKED")
    if scheme == "http" and not allow_http:
        raise UrlError("Only https URLs are allowed here",
                       code="URL_SCHEME_BLOCKED")
    if parts.username or parts.password:
        raise UrlError("URLs with embedded credentials are refused",
                       code="URL_CREDENTIALS_BLOCKED")
    try:
        host = parts.hostname or ""
        port = parts.port
    except ValueError as exc:
        raise UrlError(f"Malformed URL port: {exc}", code="URL_INVALID") from exc
    host = host.strip().rstrip(".").lower()
    if not host:
        raise UrlError("URL has no host", code="URL_INVALID")
    if host in _BLOCKED_HOSTNAMES:
        raise UrlError("That host is not reachable from research",
                       code="URL_HOST_BLOCKED")
    if port is not None and port not in ALLOWED_PORTS:
        raise UrlError("Only standard web ports (80/443) are allowed",
                       code="URL_PORT_BLOCKED")
    # Literal addresses are judged synchronously: no DNS lookup can turn
    # 127.0.0.1 or [::1] into a public host.
    literal = host.strip("[]")
    try:
        ipaddress.ip_address(literal)
    except ValueError:
        literal = ""
    if literal and not _ip_is_public(literal):
        raise UrlError("Refused to contact a private/local address",
                       code="URL_PRIVATE_ADDRESS")
    effective_port = port or (443 if scheme == "https" else 80)
    return {
        "url": text,
        "scheme": scheme,
        "host": host,
        "port": effective_port,
    }


def _ip_is_public(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    # IPv4-mapped IPv6 (::ffff:127.0.0.1) must be judged by its v4 address.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if (address.is_private or address.is_loopback or address.is_link_local
            or address.is_multicast or address.is_reserved
            or address.is_unspecified or not address.is_global):
        return False
    return True


def resolve_public(host: str, port: int,
                   resolver: Optional[Callable[..., Any]] = None
                   ) -> List[str]:
    """Resolve a host and require EVERY answer to be a public address."""
    resolver = resolver or socket.getaddrinfo
    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError(f"DNS lookup failed for {host}: {exc.strerror or exc}",
                         code="NETWORK_ERROR") from exc
    except OSError as exc:
        raise FetchError(f"DNS lookup failed for {host}: {exc}",
                         code="NETWORK_ERROR") from exc
    addresses: List[str] = []
    for info in infos:
        sockaddr = info[4]
        address = str(sockaddr[0])
        if not _ip_is_public(address):
            raise UrlError(
                f"Refused to contact a private/local address ({host} → "
                f"{address})", code="URL_PRIVATE_ADDRESS")
        addresses.append(address)
    if not addresses:
        raise FetchError(f"{host} did not resolve to any address",
                         code="NETWORK_ERROR")
    return sorted(set(addresses))


def validate_target(url: str, *, allow_http: bool = True,
                    resolver: Optional[Callable[..., Any]] = None
                    ) -> Dict[str, Any]:
    """Full validation: URL shape + DNS + public addresses."""
    parts = validate_url(url, allow_http=allow_http)
    addresses = resolve_public(parts["host"], parts["port"], resolver)
    return {**parts, "addresses": addresses}


def host_matches(host: str, allowed: Iterable[str]) -> bool:
    host = host.strip().rstrip(".").lower()
    for entry in allowed:
        entry = entry.strip().rstrip(".").lower()
        if host == entry or host.endswith("." + entry):
            return True
    return False


# ---------------------------------------------------------------------------
# Bounded HTTP fetching
# ---------------------------------------------------------------------------

class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validates every redirect hop and caps the hop count."""

    def __init__(self, resolver: Optional[Callable[..., Any]],
                 max_redirects: int = REDIRECT_LIMIT):
        super().__init__()
        self._resolver = resolver
        self.max_redirects = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # urllib calls this before following; validate the target here so a
        # redirect to 127.0.0.1 never becomes a request.
        validate_target(newurl, allow_http=True, resolver=self._resolver)
        hops = int(req.get_header("X-noclip-hops") or 0)
        if hops + 1 > self.max_redirects:
            raise FetchError("Too many redirects", code="REDIRECT_BLOCKED")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.headers["X-NoClip-Hops"] = str(hops + 1)
            # Never carry request cookies or authorization across hops.
            for header in ("Cookie", "Authorization"):
                new.headers.pop(header, None)
        return new


class SafeFetcher:
    """One bounded GET per call; injectable resolver/opener for tests."""

    def __init__(self, *, resolver: Optional[Callable[..., Any]] = None,
                 opener_factory: Optional[Callable[[Any], Any]] = None):
        self._resolver = resolver
        self._opener_factory = opener_factory

    def _opener(self, redirect_handler: Any) -> Any:
        if self._opener_factory is not None:
            return self._opener_factory(redirect_handler)
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}), redirect_handler)

    def fetch(self, url: str, *, timeout: float = DEFAULT_TIMEOUT,
              max_bytes: int = DEFAULT_MAX_BYTES,
              allowed_content_types: Iterable[str] = CONTENT_TYPE_ALLOWLIST,
              method: str = "GET",
              body: Optional[bytes] = None,
              headers: Optional[Dict[str, str]] = None
              ) -> Dict[str, Any]:
        timeout = max(1.0, min(float(timeout), 30.0))
        max_bytes = max(1, min(int(max_bytes), HARD_MAX_BYTES))
        validated = validate_target(url, resolver=self._resolver)
        request_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/json;"
                      "q=0.8,text/plain;q=0.7,*/*;q=0.1",
            "Accept-Language": "en;q=0.9",
            "X-NoClip-Hops": "0",
        }
        for key, value in (headers or {}).items():
            # Only explicit provider headers; never Cookie/Authorization from
            # a caller that also controls the URL.
            if str(key).lower() in ("cookie", "authorization"):
                continue
            request_headers[str(key)] = str(value)
        request = urllib.request.Request(
            validated["url"],
            data=body,
            headers=request_headers,
            method=method.upper(),
        )
        handler = _SafeRedirectHandler(self._resolver)
        try:
            with self._opener(handler).open(request, timeout=timeout) as response:
                final_url = response.geturl()
                # The final URL may have changed via redirect; re-check it.
                validate_url(final_url)
                content_type = (response.headers.get("Content-Type") or "").lower()
                media_type = content_type.split(";", 1)[0].strip()
                if media_type and media_type not in allowed_content_types:
                    raise FetchError(
                        f"Refused content type: {media_type}",
                        code="CONTENT_TYPE_BLOCKED")
                raw = response.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise FetchError(
                        f"Response larger than {max_bytes} bytes",
                        code="RESPONSE_TOO_LARGE")
                charset = ""
                match = re.search(r"charset=([\w\-]+)", content_type)
                if match:
                    charset = match.group(1).lower()
                try:
                    text = raw.decode(charset or "utf-8", errors="replace")
                except LookupError:
                    text = raw.decode("utf-8", errors="replace")
                return {
                    "requested_url": validated["url"],
                    "final_url": final_url,
                    "status": getattr(response, "status", 200),
                    "content_type": media_type or "application/octet-stream",
                    "charset": charset or "utf-8",
                    "bytes": len(raw),
                    "text": text,
                    "retrieved_at": now_iso(),
                }
        except urllib.error.HTTPError as exc:
            raise FetchError(
                f"HTTP {exc.code} from {validated['host']}",
                code="HTTP_ERROR",
                details={"status": int(exc.code)}) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                raise FetchError(f"Request timed out ({validated['host']})",
                                 code="TIMEOUT") from exc
            raise FetchError(f"Network error: {reason}",
                             code="NETWORK_ERROR") from exc
        except TimeoutError as exc:
            raise FetchError(f"Request timed out ({validated['host']})",
                             code="TIMEOUT") from exc


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# HTML extraction (no execution, no scripts)
# ---------------------------------------------------------------------------

_META_KEYS = {
    "description": ("description", "og:description", "twitter:description"),
    "author": ("author", "article:author", "og:article:author"),
    "publisher": ("og:site_name", "publisher", "application-name"),
    "published_at": ("article:published_time", "datepublished",
                     "date", "publishdate", "pubdate", "og:published_time"),
}


class _TextExtractor(HTMLParser):
    """Collects title, meta tags, canonical link and visible text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts: List[str] = []
        self.meta: Dict[str, str] = {}
        self.canonical: Optional[str] = None
        self.language: Optional[str] = None
        self.blocks: List[str] = []
        self._skip_depth = 0
        self._tag_stack: List[str] = []
        self._current: List[str] = []
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        self._tag_stack.append(tag)
        attributes = {str(k).lower(): (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript", "template", "svg"):
            self._skip_depth += 1
            return
        if tag == "html" and attributes.get("lang") and not self.language:
            self.language = attributes["lang"][:20]
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (attributes.get("property") or attributes.get("name")
                   or attributes.get("itemprop") or "").lower()
            value = attributes.get("content") or ""
            if key and value and key not in self.meta:
                self.meta[key] = value[:2000]
        elif tag == "link":
            rel = (attributes.get("rel") or "").lower()
            href = attributes.get("href") or ""
            if "canonical" in rel and href and not self.canonical:
                self.canonical = href[:MAX_URL_LENGTH]
        elif tag in ("p", "h1", "h2", "h3", "h4", "li", "blockquote", "figcaption"):
            self._flush()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._tag_stack and self._tag_stack[-1] == tag:
            self._tag_stack.pop()
        if tag in ("script", "style", "noscript", "template", "svg"):
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "title":
            self._in_title = False
        elif tag in ("p", "h1", "h2", "h3", "h4", "li", "blockquote", "figcaption"):
            self._flush()

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if data.strip():
            self._current.append(data)

    def _flush(self):
        text = _collapse(" ".join(self._current))
        if text:
            self.blocks.append(text)
        self._current = []

    def close(self):
        super().close()
        self._flush()


def _collapse(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _parse_date(value: Optional[str]) -> Optional[str]:
    """Only keep dates we can actually parse; never invent one."""
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d %B %Y", "%B %d, %Y"):
            try:
                parsed = datetime.strptime(text[:32], fmt)
                break
            except ValueError:
                parsed = None
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_html(body: str, base_url: str = "") -> Dict[str, Any]:
    """Parse a fetched page into metadata + bounded visible text."""
    parser = _TextExtractor()
    try:
        parser.feed(body or "")
        parser.close()
    except Exception:  # malformed markup is untrusted input, never fatal
        pass
    title = _collapse(" ".join(parser.title_parts))[:500]
    description = ""
    author = ""
    publisher = ""
    published_at = None
    for field, keys in _META_KEYS.items():
        for key in keys:
            if key in parser.meta:
                value = _collapse(html_module.unescape(parser.meta[key]))
                if field == "published_at":
                    published_at = _parse_date(value)
                elif field == "description" and not description:
                    description = value[:2000]
                elif field == "author" and not author:
                    author = value[:300]
                elif field == "publisher" and not publisher:
                    publisher = value[:300]
                break
    text = _collapse(" ".join(parser.blocks))[:MAX_EXCERPT_CHARS]
    language = None
    if parser.language:
        language = parser.language.split("-")[0].lower()[:8]
    canonical = None
    if parser.canonical:
        try:
            candidate = urllib.parse.urljoin(base_url or "", parser.canonical)
            canonical = validate_url(candidate)["url"]
        except (UrlError, ValueError):
            canonical = None
    return {
        "title": title or None,
        "description": description or None,
        "author": author or None,
        "publisher": publisher or None,
        "published_at": published_at,
        "canonical_url_candidate": canonical,
        "language": language,
        "text": text,
        "text_chars": len(text),
        "word_count": len(text.split()),
    }


_JSONLD_SCRIPT = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL)


def extract_json_ld(body: str) -> List[Dict[str, Any]]:
    """Parse ld+json blocks as data only. Never evaluated."""
    found: List[Dict[str, Any]] = []
    for raw in _JSONLD_SCRIPT.findall(body or "")[:5]:
        try:
            parsed = json.loads(raw.strip()[:200_000])
        except (ValueError, TypeError):
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if isinstance(item, dict):
                found.append(item)
    return found


def safe_excerpt(text: str, limit: int = 400) -> str:
    """Bounded excerpt for display; never extends or rewrites the text."""
    text = text or ""
    limit = max(20, min(int(limit), 2000))
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut + "…"


def normalize_url_for_dedupe(url: str) -> str:
    """Stable comparison key: case-folded host, no tracking params, no slash.

    This is NEVER used to rewrite the stored original URL.
    """
    parts = urllib.parse.urlsplit(url.strip())
    host = (parts.hostname or "").lower().rstrip(".")
    path = parts.path.rstrip("/") or "/"
    query = [
        (k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith(("utm_", "fbclid", "gclid", "mc_cid", "mc_eid"))
    ]
    netloc = host if parts.port in (None, 80, 443) else f"{host}:{parts.port}"
    return urllib.parse.urlunsplit(
        ((parts.scheme or "https").lower(), netloc, path,
         urllib.parse.urlencode(query), ""))
