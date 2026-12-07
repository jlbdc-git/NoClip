# Internet Research engine (Milestone C)

NoClip research is a controlled, project-scoped evidence pipeline — not a chat
page. Every external request goes through a provider tool, every result keeps
its provenance, and every claim keeps its sources.

## 1. Existing model (before this milestone)

`projects/<id>/research.json`, schema 1, written only by the user:

| Kind | Fields |
|---|---|
| `topics` | title, summary, status |
| `notes` | topic_id, text |
| `sources` | topic_id, url, title, publisher, retrieved_at, licence, provenance |
| `evidence` | topic_id, source_id, quote, location, note |
| `ideas` | topic_id, title, angle |
| `narratives` | topic_id, title, outline |

It had no provider, search history, rights classification, review state,
verification state or report. The UI said so and created nothing.

## 2. What this milestone adds (schema 2, same file)

Additive fields only; every existing record keeps its values.

- **sources**: `canonical_url` (never replaces `url`), `author`,
  `source_type`, `published_at` (separate from `retrieved_at`), `provider`,
  `description`, `language`, `rights_status` (`USER_OWNED`, `LICENSED`,
  `PUBLIC_DOMAIN`, `PERMISSION_REQUIRED`, `RESTRICTED`, `UNKNOWN`),
  `rights_basis`, `rights_source`, `credibility`, `review_status`
  (pending/approved/rejected), `retrieval_status`
  (not_fetched/fetched/failed/blocked/unsupported), `retrieved_text`,
  `http_status`, `content_type`, `provenance[]`, `metadata{}`.
- **evidence**: `claim`, `source_ids[]`, `quote`, `source_published_at`,
  `verification` (UNVERIFIED/SUPPORTED/CORROBORATED/CONFLICTED/OUTDATED/
  REJECTED), `confidence` (low/medium/high), `conflicts[]`,
  `reviewer_notes`, `origin`, `quote_verified`.
- **ideas**: `rationale`, `source_ids[]`, `evidence_ids[]`, `narrative`,
  `missing_info`, `completeness`, `origin`.
- **searches** (new): query, capability, provider(s), status, results,
  errors, timestamps — the actual search history.
- **reports** (new): title, status (draft/approved), `generated_by`,
  ten `sections`, `source_ids[]`, `evidence_ids[]`, warnings.

Migration is additive and runs once per project at engine start
(`ResearchService.migrate_all`). A schema-1 record gains defaults
(`UNKNOWN` rights, `pending` review, `not_fetched`, `UNVERIFIED`) and keeps
every field it had; free-text A2 provenance stays readable.

## 3. Provider architecture

`engine/services/research_providers.py`

- `ResearchProvider` interface: `search(query, capability, limit)`,
  `retrieve(url)`, `status()`, declared `capabilities`, fixed `api_hosts`,
  rate limiter, usage counters, classified errors, normalized results.
- Capabilities: web search, news/articles, video discovery, page retrieval,
  metadata extraction. Unsupported capabilities are reported as unsupported —
  never faked.
- **Wikipedia** (`wikipedia`): official MediaWiki + REST API, no key. Web
  search, retrieval, metadata. Does not supply a publication date there, so
  `published_at` stays `None` and is marked unavailable (last-edit timestamps
  are not publication dates).
- **Exa** (`exa`): official `api.exa.ai/search`, key in the DPAPI vault.
  Web + news search with `publishedDate` normalized.
- Registry: status per provider (configured, capabilities, usage, rate limit),
  dispatch by capability, and an explicit "no configured provider" error.
- Normalized result: provider, capability, external_id, title, url,
  canonical_url, publisher, author, published_at, retrieved_at, content_type,
  description, language, metadata. Missing values stay `None`.

## 4. Network security model

`engine/services/net_guard.py` is the only way out:

| Rule | Implementation |
|---|---|
| Schemes | http/https only; no `file:`, `javascript:`, `data:` |
| Credentials in URL | refused; no Cookie/Authorization forwarding |
| Ports | 80/443 only |
| Local names | `localhost`, `metadata.google.internal`, etc. refused |
| Addresses | DNS-resolved; **every** answer must be globally routable (no loopback, private, link-local, CGNAT, reserved, IPv4-mapped) |
| Redirects | max 3; each hop re-validated (URL + DNS) before the request |
| Size | 2 MiB default, 8 MiB hard cap |
| Types | html/xhtml/json/xml/plain/RSS/Atom only |
| Timeouts | 10 s default, 30 s cap |
| Content | parsed by `HTMLParser`; scripts/styles/noscript dropped; no JS; JSON-LD parsed as data |
| Logs | URL, status and provider only — never keys or page bodies |

Residual risk: DNS rebinding between our lookup and urllib's connection is
not socket-pinned in this build; no cookies/auth are sent, so a rebound fetch
cannot act as the user. This is documented rather than hidden.

Retrieved text is untrusted data. It is never executed, never used as an
instruction, and never triggers a tool. There is no LLM tool loop in research:
reports are a deterministic projection of saved records.

## 5. Workflow

`projects → topic → search (provider job) → save sources → retrieve source
(metadata + bounded text) → extract claim candidates (exact sentences) →
user sets verification/conflicts → report → save idea`.

- Search and retrieval run on `JobsService.start_background`
  (network-only, max 2, one per type per project) so they never occupy the
  single heavy render slot and never block clipping.
- Cancel keeps partial results; every job reports progress and a project id.
- A failed fetch is recorded on the source (`retrieval_status`, error) and the
  original URL is untouched.
- Report sections: overview, key findings, claims, supporting evidence,
  conflicts, statistics, sources, unverified, content opportunities,
  limitations. Always labelled generated / not independently fact-checked.

## 6. API dependencies and limitations

| Provider | Dependency | Notes |
|---|---|---|
| Wikipedia | none (public API) | CORS-free, server-side only; requests a descriptive User-Agent; 30 req/min floor |
| Exa | `EXA_API_KEY` stored in NoClip | free credits; rate-limited; key never leaves the engine |

No scraping, paywall bypass, CAPTCHA solving or DRM circumvention. Redirects
to private addresses are refused. Media acquisition is out of scope this
milestone; source rights classification ships instead.

Video discovery has no configured provider: it reports unavailable rather than
inventing videos.

## 7. Verification

- Offline/deterministic: `python engine/run_tests.py`
  (`test_research_milestone_c.py`, 61 tests).
- Live provider: `python engine/research_live_check.py "topic"`
  (Wikipedia; add `--provider exa` once a key is stored). This is the only
  step besides the packaged gate that contacts the network, and it is reported
  separately.
- Packaged GUI: `python tools/verify_packaged_gui.py` drives the shipped
  executable through a real Wikipedia search, saving a source, generating a
  report, restarting, and reading the records back. The Exa key is entered on
  the Content Research page (Providers card), stored via DPAPI, and only a
  masked hint is ever shown again.
