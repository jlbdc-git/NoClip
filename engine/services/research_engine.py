"""Research orchestration: providers -> sources -> evidence -> report.

Milestone C's engine-side brain. It never invents a result, a date, a quote or
a trend:

- search results come from a provider and are stored with provider, query and
  retrieval time; missing fields stay None;
- evidence is a claim the user attached to stored sources, with an exact quote
  and a verification state they chose;
- claim *extraction* only proposes exact sentences that already exist in a
  fetched source's stored text;
- reports are a deterministic projection of saved records, labelled as
  generated and not independently fact-checked;
- ideas are suggestions derived from gaps in the saved research, never
  virality predictions.

Research runs on `JobsService.start_background` (network-only), so a slow
search never occupies the heavy render slot.
"""
from __future__ import annotations

import logging
import re
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.errors import EngineError, InvalidParamsError, NotFoundError
from services import net_guard
from services.research_providers import (
    CAPABILITIES,
    ProviderError,
    ProviderRegistry,
)

LOGGER = logging.getLogger("engine.research.engine")

REPORT_SECTIONS = (
    "overview",
    "key_findings",
    "claims",
    "supporting_evidence",
    "conflicts",
    "statistics",
    "sources",
    "unverified",
    "content_opportunities",
    "limitations",
)

_MAX_RESULTS_PER_SEARCH = 40
_MAX_CLAIMS = 10

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_NUMBER = re.compile(r"\b\d[\d.,]*\s?(%|percent|million|billion|thousand|"
                     r"years?|months?|days?)?\b", re.IGNORECASE)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _collapse(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


class ResearchEngine:
    def __init__(self, settings_service, research_service, registry,
                 jobs_service, assets_service=None):
        self._settings = settings_service
        self.research = research_service
        self.registry: ProviderRegistry = registry
        self.jobs = jobs_service
        self.assets = assets_service
        self.fetcher = net_guard.SafeFetcher()

    # ------------------------------------------------------------- providers
    def provider_status(self) -> Dict[str, Any]:
        status = self.registry.status()
        status["capability_labels"] = {
            name: label for name, label in
            (("web_search", "Web search"), ("news_search", "News / articles"),
             ("video_search", "Video discovery"),
             ("page_retrieval", "Page retrieval"),
             ("metadata", "Metadata extraction"))}
        return status

    # ---------------------------------------------------------------- search
    def start_search(self, params: Dict[str, Any]) -> Dict[str, Any]:
        project_id = str(params.get("project_id") or "")
        query = _collapse(str(params.get("query") or ""))
        if not query:
            raise InvalidParamsError("A search query is required")
        if len(query) > 400:
            raise InvalidParamsError("Search query is too long")
        capability = str(params.get("capability") or "web_search").lower()
        if capability not in CAPABILITIES:
            raise InvalidParamsError(
                f"capability must be one of {list(CAPABILITIES)}")
        limit = max(1, min(int(params.get("limit") or 10), 20))
        provider_name = (str(params.get("provider") or "").strip() or None)
        topic_id = str(params.get("topic_id") or "").strip() or None
        self.research.get(project_id)  # existence check before anything else
        providers = self.registry.for_capability(capability, provider_name)
        existing = self.jobs.active_for_project(project_id, "research_search")
        if existing:
            return {"job": existing, "already_running": True,
                    "detail": "A research search is already running for this "
                              "project."}
        started_at = _now_iso()
        record = self.research.record_search(project_id, {
            "query": query,
            "capability": capability,
            "provider": provider_name or "auto",
            "providers": [p.name for p in providers],
            "status": "running",
            "result_count": 0,
            "results": [],
            "errors": [],
            "started_at": started_at,
            "topic_id": topic_id,
        })
        search_id = str(record["id"])

        def runner(job):
            job.update(progress=5, message="Contacting providers…")
            collected: List[Dict[str, Any]] = []
            errors: List[Dict[str, Any]] = []
            cancelled = False
            for index, provider in enumerate(providers):
                try:
                    job.check_cancel()
                except Exception:
                    cancelled = True
                    break
                job.update(
                    progress=5 + int(80 * index / len(providers)),
                    message=f"Searching {provider.label}…")
                try:
                    results = provider.search(query, capability, limit)
                except ProviderError as exc:
                    errors.append({
                        "provider": provider.name,
                        "kind": exc.kind,
                        "message": str(exc),
                        "at": _now_iso(),
                    })
                    LOGGER.info("Provider %s failed: %s", provider.name, exc)
                    continue
                except Exception as exc:  # never lose the whole search
                    LOGGER.exception("Provider %s crashed", provider.name)
                    errors.append({
                        "provider": provider.name,
                        "kind": "internal",
                        "message": f"{exc.__class__.__name__}: {exc}",
                        "at": _now_iso(),
                    })
                    continue
                for result in results:
                    if len(collected) >= _MAX_RESULTS_PER_SEARCH:
                        break
                    collected.append(result)
            status = "completed"
            if cancelled:
                status = "cancelled"
            elif errors and not collected:
                status = "failed"
            elif errors:
                status = "partial"
            try:
                job.check_cancel()
            except Exception:
                status = "cancelled"
            updated = self.research.update_search(project_id, search_id, {
                "status": status,
                "result_count": len(collected),
                "results": collected,
                "errors": errors,
                "finished_at": _now_iso(),
                "job_id": job.id,
            })
            job.update(progress=100,
                       message=(f"{len(collected)} result(s)"
                                + (f", {len(errors)} provider error(s)"
                                   if errors else "")))
            return {"search": updated, "results": collected, "errors": errors}

        job = self.jobs.start_background(
            "research_search", project_id, runner,
            message=f"Research: {query[:80]}", category="research")
        return {"job": job, "search_id": search_id,
                "providers": [p.name for p in providers]}

    # ------------------------------------------------------------ page fetch
    def start_fetch(self, params: Dict[str, Any]) -> Dict[str, Any]:
        project_id = str(params.get("project_id") or "")
        url = str(params.get("url") or "").strip()
        source_id = str(params.get("source_id") or "").strip() or None
        self.research.get(project_id)
        try:
            validated = net_guard.validate_url(url)
        except net_guard.UrlError as exc:
            raise InvalidParamsError(str(exc)) from exc
        if source_id:
            document = self.research.get(project_id)
            if not any(str(s.get("id")) == source_id
                       for s in document.get("sources") or []):
                raise NotFoundError(f"Unknown source: {source_id}")
        existing = self.jobs.active_for_project(project_id, "research_fetch")
        if existing:
            return {"job": existing, "already_running": True}

        def runner(job):
            job.update(progress=10, message="Fetching page…")
            try:
                job.check_cancel()
                extracted = self._retrieve(validated, job)
            except net_guard.UrlError as exc:
                self._mark_fetch_failed(project_id, source_id, str(exc),
                                        "blocked")
                raise
            except net_guard.FetchError as exc:
                self._mark_fetch_failed(project_id, source_id, str(exc),
                                        "failed")
                raise
            except ProviderError as exc:
                self._mark_fetch_failed(project_id, source_id, str(exc),
                                        "unsupported")
                raise
            except Exception as exc:
                self._mark_fetch_failed(
                    project_id, source_id, f"{exc.__class__.__name__}: {exc}",
                    "failed")
                raise
            job.update(progress=80, message="Extracting metadata…")
            updated = None
            if source_id:
                updated = self._apply_extraction(project_id, source_id,
                                                 extracted)
            job.update(progress=100, message="Retrieved")
            return {"fetched": extracted, "source": updated}

        job = self.jobs.start_background(
            "research_fetch", project_id, runner,
            message="Research: retrieve source", category="research")
        return {"job": job, "url": validated["url"]}

    def _retrieve(self, validated: Dict[str, Any], job) -> Dict[str, Any]:
        host = validated["host"]
        if host == "en.wikipedia.org" or host.endswith(".wikipedia.org"):
            provider = self.registry.get("wikipedia")
            result = provider.retrieve(validated["url"])
            result["provider"] = "wikipedia"
            result["final_url"] = result.get("canonical_url_candidate") or \
                validated["url"]
            return result
        response = self.fetcher.fetch(validated["url"])
        job.update(progress=55, message="Parsing page…")
        extracted = net_guard.extract_html(response["text"], response["final_url"])
        ld = net_guard.extract_json_ld(response["text"])
        if ld and not extracted.get("author"):
            for item in ld:
                author = item.get("author")
                if isinstance(author, dict):
                    author = author.get("name")
                if isinstance(author, list) and author:
                    author = author[0]
                    if isinstance(author, dict):
                        author = author.get("name")
                if isinstance(author, str) and author.strip():
                    extracted["author"] = author.strip()[:300]
                    break
        if ld and not extracted.get("published_at"):
            for item in ld:
                value = item.get("datePublished") or item.get("dateCreated")
                if isinstance(value, str):
                    parsed = net_guard._parse_date(value)  # noqa: SLF001
                    if parsed:
                        extracted["published_at"] = parsed
                        break
        extracted.update({
            "provider": None,
            "final_url": response["final_url"],
            "content_type": response["content_type"],
            "http_status": response["status"],
            "bytes": response["bytes"],
            "retrieved_at": response["retrieved_at"],
            "rights_status": "UNKNOWN",
            "rights_basis": ("Publicly accessible is not the same as free to "
                             "reuse; no licence was determined from the page."),
        })
        return extracted

    def _apply_extraction(self, project_id: str, source_id: str,
                          extracted: Dict[str, Any]) -> Dict[str, Any]:
        document = self.research.get(project_id)
        source = next((s for s in document.get("sources") or []
                       if str(s.get("id")) == source_id), None)
        if source is None:
            raise NotFoundError(f"Unknown source: {source_id}")
        patch: Dict[str, Any] = {
            "retrieval_status": "fetched",
            "retrieved_at": extracted.get("retrieved_at") or _now_iso(),
            "retrieved_text": extracted.get("text") or "",
            "retrieved_chars": len(extracted.get("text") or ""),
            "http_status": int(extracted.get("http_status") or 200),
            "content_type": str(extracted.get("content_type") or "")[:100],
        }
        for field in ("title", "publisher", "author", "description", "language"):
            if not source.get(field) and extracted.get(field):
                patch[field] = str(extracted[field])[:2000]
        published = extracted.get("published_at")
        if not source.get("published_at") and published:
            patch["published_at"] = published
        canonical = extracted.get("canonical_url_candidate")
        original_host = urllib.parse.urlsplit(str(source.get("url"))).hostname or ""
        if canonical:
            try:
                canon_host = urllib.parse.urlsplit(canonical).hostname or ""
            except ValueError:
                canon_host = ""
            same_site = (canon_host == original_host
                         or canon_host.endswith("." + original_host)
                         or original_host.endswith("." + canon_host))
            metadata = dict(source.get("metadata") or {})
            metadata["canonical_url_evidence"] = canonical if same_site else None
            metadata["canonical_url_note"] = (
                "Page-declared canonical URL; the original URL is kept "
                "unchanged." if same_site else
                "Page declared a canonical URL on another site; not applied.")
            patch["metadata"] = metadata
            if same_site and not source.get("canonical_url"):
                patch["canonical_url"] = canonical
        if extracted.get("license"):
            patch["licence"] = extracted["license"]
        if extracted.get("rights_status") and source.get("rights_status") in (
                None, "", "UNKNOWN"):
            patch["rights_status"] = extracted["rights_status"]
            patch["rights_basis"] = extracted.get("rights_basis")
            patch["rights_source"] = f"provider:{extracted.get('provider') or 'page'}"
        return self.research.update(project_id, "sources", source_id, patch)

    def _mark_fetch_failed(self, project_id: str, source_id: Optional[str],
                           message: str, status: str) -> None:
        if not source_id:
            return
        try:
            self.research.update(project_id, "sources", source_id, {
                "retrieval_status": status if status in (
                    "failed", "blocked", "unsupported") else "failed",
                "retrieval_error": message[:500],
            })
        except Exception:
            LOGGER.exception("Could not record fetch failure")

    # ---------------------------------------------------------- claim extract
    def extract_claims(self, params: Dict[str, Any]) -> Dict[str, Any]:
        project_id = str(params.get("project_id") or "")
        source_id = str(params.get("source_id") or "").strip()
        document = self.research.get(project_id)
        if source_id:
            sources = [s for s in document.get("sources") or []
                       if str(s.get("id")) == source_id]
            if not sources:
                raise NotFoundError(f"Unknown source: {source_id}")
        else:
            sources = [s for s in document.get("sources") or []
                       if s.get("retrieved_text")]
        limit = max(1, min(int(params.get("limit") or 6), _MAX_CLAIMS))
        candidates: List[Dict[str, Any]] = []
        seen: set = set()
        for source in sources:
            text = str(source.get("retrieved_text") or "")
            if not text:
                continue
            for sentence in _SENTENCE_SPLIT.split(text):
                sentence = _collapse(sentence)
                if not (45 <= len(sentence) <= 320):
                    continue
                if not re.search(r"[A-Za-z]{3,}", sentence):
                    continue
                key = sentence.lower()
                if key in seen:
                    continue
                score = 0
                if _NUMBER.search(sentence):
                    score += 2
                if re.search(r"\b(study|report|according|survey|data|found|"
                             r"estimate|research|percent|%)\b", sentence,
                             re.IGNORECASE):
                    score += 2
                if sentence.endswith((".", "!", "?")):
                    score += 1
                candidates.append({
                    "claim": sentence,
                    "quote": sentence,
                    "source_ids": [str(source.get("id"))],
                    "source_published_at": source.get("published_at"),
                    "location": "retrieved text",
                    "verification": "UNVERIFIED",
                    "confidence": "low",
                    "origin": "extraction",
                    "quote_verified": True,
                    "score": score,
                })
                seen.add(key)
        candidates.sort(key=lambda c: c["score"], reverse=True)
        return {
            "candidates": candidates[:limit],
            "considered_sources": len([s for s in sources
                                       if s.get("retrieved_text")]),
            "note": ("Extracted sentences are proposals, not verified facts. "
                     "They are exact excerpts from the stored page text; the "
                     "user decides the verification state."),
        }

    # --------------------------------------------------------------- report
    def generate_report(self, params: Dict[str, Any]) -> Dict[str, Any]:
        project_id = str(params.get("project_id") or "")
        document = self.research.get(project_id)
        topic_id = str(params.get("topic_id") or "").strip() or None
        topics = [t for t in document.get("topics") or []
                  if not topic_id or str(t.get("id")) == topic_id]
        if topic_id and not topics:
            raise NotFoundError(f"Unknown topic: {topic_id}")
        sources = [s for s in document.get("sources") or []
                   if not topic_id
                   or str(s.get("topic_id") or "") in ("", topic_id)]
        source_by_id = {str(s.get("id")): s for s in sources}
        evidence = [e for e in document.get("evidence") or []
                    if not topic_id
                    or str(e.get("topic_id") or "") in ("", topic_id)]
        ideas = [i for i in document.get("ideas") or []
                 if not topic_id
                 or str(i.get("topic_id") or "") in ("", topic_id)]

        supported_states = ("SUPPORTED", "CORROBORATED")
        key_findings = [e for e in evidence
                        if e.get("verification") in supported_states]
        conflicts = [e for e in evidence
                     if e.get("verification") == "CONFLICTED"
                     or (e.get("conflicts") or [])]
        unverified = [e for e in evidence
                      if e.get("verification") in ("UNVERIFIED", "OUTDATED",
                                                   "REJECTED")]

        def cite(ids) -> str:
            return ", ".join(f"[{s}]" for s in ids or []) or "(no source)"

        overview = {
            "topics": [{"id": t.get("id"), "title": t.get("title"),
                        "summary": t.get("summary"),
                        "status": t.get("status")} for t in topics],
            "counts": {
                "sources": len(sources),
                "evidence": len(evidence),
                "supported": len(key_findings),
                "conflicted": len(conflicts),
                "unverified": len(unverified),
                "ideas": len(ideas),
            },
            "summary": (
                f"{len(sources)} saved source(s) and {len(evidence)} claim(s) "
                f"for {len(topics)} topic(s). "
                f"{len(key_findings)} claim(s) marked supported by the user, "
                f"{len(conflicts)} with conflicting or disputed evidence."),
        }
        findings = [{
            "claim": e.get("claim"),
            "verification": e.get("verification"),
            "confidence": e.get("confidence"),
            "quote": e.get("quote"),
            "quote_verified": bool(e.get("quote_verified")),
            "sources": cite(e.get("source_ids")),
            "source_ids": e.get("source_ids") or [],
        } for e in key_findings]
        claims = [{
            "claim": e.get("claim"),
            "verification": e.get("verification"),
            "confidence": e.get("confidence"),
            "sources": cite(e.get("source_ids")),
            "source_ids": e.get("source_ids") or [],
            "reviewer_notes": e.get("reviewer_notes"),
        } for e in evidence]
        supporting = []
        for e in evidence:
            if e.get("verification") not in supported_states:
                continue
            for sid in e.get("source_ids") or []:
                source = source_by_id.get(str(sid))
                if not source:
                    continue
                supporting.append({
                    "source_id": sid,
                    "claim": e.get("claim"),
                    "excerpt": (e.get("quote")
                                or net_guard.safe_excerpt(
                                    str(source.get("retrieved_text") or ""),
                                    320)),
                    "publisher": source.get("publisher"),
                    "url": source.get("url"),
                    "published_at": source.get("published_at"),
                    "retrieved_at": source.get("retrieved_at"),
                    "rights_status": source.get("rights_status"),
                })
        conflict_rows = [{
            "claim": e.get("claim"),
            "conflicts": e.get("conflicts") or [],
            "reviewer_notes": e.get("reviewer_notes"),
            "sources": cite(e.get("source_ids")),
        } for e in conflicts]

        statistics = []
        for e in evidence:
            quote = str(e.get("quote") or "")
            if not quote or not _NUMBER.search(quote):
                continue
            statistics.append({
                "statement": quote,
                "claim": e.get("claim"),
                "sources": cite(e.get("source_ids")),
                "source_ids": e.get("source_ids") or [],
                "note": "A figure appears in the cited excerpt; it has not "
                        "been independently checked.",
            })
        source_rows = [{
            "id": s.get("id"),
            "title": s.get("title"),
            "url": s.get("url"),
            "publisher": s.get("publisher"),
            "author": s.get("author"),
            "published_at": s.get("published_at"),
            "retrieved_at": s.get("retrieved_at"),
            "source_type": s.get("source_type"),
            "rights_status": s.get("rights_status"),
            "review_status": s.get("review_status"),
            "retrieval_status": s.get("retrieval_status"),
        } for s in sources[:200]]
        opportunities = [{
            "id": i.get("id"),
            "title": i.get("title"),
            "angle": i.get("angle"),
            "rationale": i.get("rationale"),
            "missing_information": i.get("missing_info"),
            "completeness": i.get("completeness"),
            "sources": cite(i.get("source_ids")),
        } for i in ideas]
        if not opportunities:
            for idea in self._idea_proposals(topics, evidence, sources):
                opportunities.append({
                    "title": idea["title"],
                    "angle": idea["angle"],
                    "rationale": idea["why"],
                    "missing_information": "; ".join(idea["missing_information"]),
                    "completeness": idea["completeness"],
                    "sources": "(not saved)",
                })
        limitations = {
            "not_fact_checked": True,
            "statement": ("This report is generated from research records this "
                          "user saved. It is not an independent fact-check, and "
                          "no claim is verified because a model produced it."),
            "counts": overview["counts"],
            "unverified_claims": len(unverified),
            "missing_publication_dates": sum(
                1 for s in sources if not s.get("published_at")),
            "unfetched_sources": sum(
                1 for s in sources
                if s.get("retrieval_status") != "fetched"),
            "single_source_claims": sum(
                1 for e in evidence if len(e.get("source_ids") or []) == 1),
            "provider_coverage": sorted({str(s.get("provider") or "manual")
                                         for s in sources}),
        }
        sections = {
            "overview": overview,
            "key_findings": findings,
            "claims": claims,
            "supporting_evidence": supporting,
            "conflicts": conflict_rows,
            "statistics": statistics,
            "sources": source_rows,
            "unverified": [{
                "claim": e.get("claim"),
                "verification": e.get("verification"),
                "sources": cite(e.get("source_ids")),
            } for e in unverified[:200]],
            "content_opportunities": opportunities,
            "limitations": limitations,
        }
        title = str(params.get("title") or "").strip()
        if not title:
            topic_title = topics[0].get("title") if topics else "Project research"
            title = f"Research report: {topic_title}"[:300]
        warnings = []
        if not evidence:
            warnings.append("No evidence records exist yet; there is nothing "
                            "to substantiate in this report.")
        if not findings:
            warnings.append("No claim has been marked SUPPORTED or "
                            "CORROBORATED by the user.")
        if limitations["unfetched_sources"]:
            warnings.append(
                f"{limitations['unfetched_sources']} source(s) have not been "
                "retrieved; their content was not inspected.")
        report = self.research.add(project_id, "reports", {
            "topic_id": topic_id,
            "title": title,
            "status": "draft",
            "generated_by": "deterministic-template",
            "sections": sections,
            "source_ids": [str(s.get("id")) for s in sources],
            "evidence_ids": [str(e.get("id")) for e in evidence],
            "warnings": warnings,
        })
        return {"report": report}

    # ---------------------------------------------------------------- ideas
    def _idea_proposals(self, topics, evidence, sources) -> List[Dict[str, Any]]:
        proposals: List[Dict[str, Any]] = []
        verified = [e for e in evidence
                    if e.get("verification") in ("SUPPORTED", "CORROBORATED")]
        conflicted = [e for e in evidence
                      if e.get("verification") == "CONFLICTED"]
        unfetched = [s for s in sources
                     if s.get("retrieval_status") != "fetched"]
        for topic in topics[:5]:
            title = str(topic.get("title") or "Untitled topic")
            topic_evidence = [e for e in evidence
                              if str(e.get("topic_id") or "") == str(topic.get("id"))]
            missing: List[str] = []
            if not topic_evidence:
                missing.append("No claim has been recorded for this topic.")
            if not any(e.get("verification") in ("SUPPORTED", "CORROBORATED")
                       for e in topic_evidence):
                missing.append("No claim is supported by saved evidence yet.")
            proposals.append({
                "title": f"What the evidence says about {title}"[:200],
                "topic": title,
                "angle": "Evidence-first explainer: state what is known, what "
                         "is disputed, and what is still missing.",
                "why": ("The project already holds sources for this topic; a "
                        "structured explainer is supported by saved material."),
                "source_ids": [str(s.get("id")) for s in sources
                               if str(s.get("topic_id") or "") == str(topic.get("id"))],
                "evidence_ids": [str(e.get("id")) for e in topic_evidence],
                "missing_information": missing or ["None identified yet."],
                "completeness": ("substantial" if len(topic_evidence) >= 3
                                 and any(e.get("verification") in
                                         ("SUPPORTED", "CORROBORATED")
                                         for e in topic_evidence)
                                 else "partial" if topic_evidence else "thin"),
                "origin": "generated",
                "note": ("A suggestion based on saved records. It is not a "
                         "view-count prediction or a guarantee of interest."),
            })
        if conflicted:
            claim = str(conflicted[0].get("claim") or "")
            if claim:
                proposals.append({
                    "title": f"Why sources disagree: {claim[:90]}"[:200],
                    "topic": "Conflicting evidence",
                    "angle": "Show each side, its source and its date; avoid "
                             "declaring a winner without evidence.",
                    "why": "Saved records already contain a dispute.",
                    "source_ids": conflicted[0].get("source_ids") or [],
                    "evidence_ids": [str(conflicted[0].get("id"))],
                    "missing_information": [
                        "A primary source for the disputed claim."],
                    "completeness": "partial",
                    "origin": "generated",
                    "note": "Based on a user-recorded conflict.",
                })
        if unfetched:
            proposals.append({
                "title": "Source review: what these pages actually say"[:200],
                "topic": "Source verification",
                "angle": "Retrieve and read the saved sources before recording "
                         "claims from their titles.",
                "why": (f"{len(unfetched)} saved source(s) have not been "
                        "retrieved, so their content is unverified."),
                "source_ids": [str(s.get("id")) for s in unfetched],
                "evidence_ids": [],
                "missing_information": ["Retrieved page text for each source."],
                "completeness": "thin",
                "origin": "generated",
                "note": "A research-gap suggestion.",
            })
        return proposals[:6]

    def suggest_ideas(self, params: Dict[str, Any]) -> Dict[str, Any]:
        project_id = str(params.get("project_id") or "")
        topic_id = str(params.get("topic_id") or "").strip() or None
        document = self.research.get(project_id)
        topics = [t for t in document.get("topics") or []
                  if not topic_id or str(t.get("id")) == topic_id]
        sources = [s for s in document.get("sources") or []
                   if not topic_id
                   or str(s.get("topic_id") or "") in ("", topic_id)]
        evidence = [e for e in document.get("evidence") or []
                    if not topic_id
                    or str(e.get("topic_id") or "") in ("", topic_id)]
        proposals = self._idea_proposals(topics, evidence, sources)
        return {
            "proposals": proposals,
            "count": len(proposals),
            "note": ("Suggestions only. No engagement, trend or virality "
                     "metric is estimated here."),
        }
