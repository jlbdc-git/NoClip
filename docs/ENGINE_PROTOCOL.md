# Engine Protocol (`clipper-rpc` v1)

Newline-delimited JSON over the engine subprocess's stdin/stdout.
One JSON object per line, UTF-8. **stdout carries protocol messages only** —
all logging goes to stderr and `<data_root>/logs/engine.log`.

Implemented by `engine/rpc.py` (Python) and `lib/engine/protocol.dart` (Dart).

## Envelopes

Request (app → engine):
```json
{"v": 1, "id": "r7", "method": "projects.create", "params": {"name": "My Project"}}
```

Success response:
```json
{"v": 1, "id": "r7", "ok": true, "result": {"project": {"id": "p20261004-...", "name": "My Project"}}}
```

Error response:
```json
{"v": 1, "id": "r7", "ok": false, "error": {"code": "INVALID_PARAMS", "message": "name is required"}}
```

Engine-initiated event:
```json
{"v": 1, "event": "engine.ready", "data": {"engine_version": "0.1.0", "pid": 1234}}
```

### Character encoding

The engine serialises every message with `ensure_ascii=True`, so the wire
format is **pure ASCII** and non-ASCII text travels as `\uXXXX` escapes
(`"caf\u00e9"`). This is deliberate: the same envelope must always be
writable to stdout, and model output can contain unpaired surrogates that no
UTF-8 encoding accepts. Decoders need no special handling — any JSON parser
turns the escapes back into the original string.

Rules:
- `id` is an opaque string; the engine echoes it. For unparseable lines the
  engine replies with `"id": null` and code `PARSE_ERROR`.
- Error `details` (optional) carries structured context (e.g. `stderr_tail`).
- Unknown methods → `METHOD_NOT_FOUND`. Handler crashes → `INTERNAL_ERROR`
  (traceback stays in engine logs).
- Lines longer than 8 MB are rejected.

## Lifecycle

1. Engine starts, bootstraps workspace + logging, then emits `engine.ready`.
2. App awaits `engine.ready` (20 s timeout) → engine considered running.
3. Requests may be pipelined; responses may arrive out of order (engine
   dispatches to a thread pool).
4. App calls `shutdown`; engine flushes and exits 0. If the process dies
   unexpectedly the app restarts it (backoff) and re-fetches state.

## Methods (Phase 1)

| Method | Params | Result (abridged) |
|---|---|---|
| `ping` | – | `{pong, engine_version, uptime_s}` |
| `engine.info` | – | versions, pid, data/bootstrap roots, method list |
| `system.info` | – | `{cpu, ram, gpus[], storage, os, psutil_available}` |
| `settings.get` | – | `{settings, bootstrap_root, settings_path}` |
| `settings.update` | `{updates}` | same as `settings.get`; validates keys/types/choices |
| `storage.ensure` | – | creates the 10 workspace folders |
| `storage.stats` | – | per-folder `{bytes, files}`, total, free disk |
| `storage.open` | `{dir}` | opens whitelisted workspace folder in Explorer |
| `projects.list` | – | `{projects: [...]}` (newest first; corrupt entries flagged) |
| `projects.create` | `{name, notes?}` | `{project}` |
| `projects.get` | `{id}` | `{project}` |
| `projects.update` | `{id, updates}` | `{project}` (name/notes/status only) |
| `projects.delete` | `{id}` | `{deleted, trash_path}` (moved, not destroyed) |
| `projects.import` | `{path}` | `{project, project_id, path, file_count, published_history_restored}`; rejects unsafe, corrupt, incomplete, colliding or oversized archives |
| `ffmpeg.check` | – | `{ffmpeg: {found, path, version}, ffprobe: {...}}` |
| `media.probe` | `{path}` | container, duration, size, bitrate, video/audio streams |
| `diag.run` | `{names?}` | `{checks: [{name, status, detail, data}], summary}` |
| `shutdown` | – | `{stopping: true}`, then exit 0 |

Diagnostics check names: `engine`, `python_deps`, `settings`, `structure`,
`storage`, `ffmpeg`, `ffmpeg_functional`, `gpu`, `stt`. Statuses: `pass`,
`warn`, `fail`.

## Events (Phase 2)

| Event | Data | Notes |
|---|---|---|
| `engine.ready` | versions, pid | engine started; client re-fetches state |
| `job.update` | `{job}` | pushed on **every** job state change (start, progress, terminal); `job` shape below |

## Methods (Phase 2)

| Method | Params | Result (abridged) |
|---|---|---|
| `media.import` | `{project_id, source_path, copy?=true}` | `{media, project}`; validates extension whitelist, ffprobe streams, duration, non-empty size; copies into `sources/<project_id>/` by default (original untouched), dedup naming. Errors: `NOT_FOUND`, `INVALID_PARAMS` |
| `media.extract_audio` | `{project_id}` | `{audio_path, size_bytes, reused}` — 16 kHz mono PCM WAV for Whisper; `reused: true` when the cached file is still valid |
| `media.library` | – | `{items: [{project_id, project_name, project_status, transcript_status, source}]}` — every project that has a source |
| `media.remove` | `{project_id}` | `{removed, trash_path}` — detaches the source; a workspace copy is moved to `.trash` |
| `transcript.get` | `{project_id}` | `{transcript}` — full schema-v1 JSON (below); `NOT_FOUND` when none |
| `stt.info` | – | `{import_ok, import_error, faster_whisper, ctranslate2, cuda_device_count, cuda_runtime_ok, cuda_runtime_reason, allow_gpu, selected_device, selected_compute_type, default_model, language_setting, models_dir, downloaded_models: [{name, path, size_bytes}]}` |
| `jobs.start` | `{type: "transcribe", project_id, options?}` | `{job}`; `options: {model?, language?}`; `JOB_ALREADY_RUNNING` when another job is active |
| `jobs.get` | `{id}` | `{job}`; `NOT_FOUND` when unknown |
| `jobs.list` | – | `{jobs: [...]}` newest first |
| `jobs.cancel` | `{id}` | `{job}` — sets the cancel flag; runners exit cooperatively at the next checkpoint |

## Methods (Phase 3)

`jobs.start` also accepts `{type: "discover", project_id, options?}` (requires
a completed transcript; same `JOB_ALREADY_RUNNING` rule):

| Method | Params | Result (abridged) |
|---|---|---|
| `clips.get` | `{project_id}` | `{clips}` — full clips document (below); `NOT_FOUND` before the first discovery |
| `clips.update` | `{project_id, updates: [{id, selected?, score?, note?}]}` | `{clips}` — records manual overrides (`overridden: true`, engine score preserved in `score_engine`) |
| `llm.info` | – | `{import_ok, import_error, llama_cpp_version, repo, model_file, licence, download_url, expected_size_bytes, model_present, model_size_bytes, size_matches, sha256_verified, model_path, install_hint}` |
| `jobs.start` (discover) | `options: {scorer? (heuristic\|llm), min_len_s?, max_len_s?, target_len_s?, boundary_gap_s?, overlap_tolerance?, llm_weight?, weights? {hook, pacing, completeness, richness, length_fit}}` | `{job}` — errors: `TRANSCRIPT_NOT_READY`, `NO_CANDIDATES`, `JOB_ALREADY_RUNNING` |

## Methods (Phase 4)

| Method | Params | Result (abridged) |
|---|---|---|
| `vision.info` | – | `{import_ok, import_error, opencv_version, repo, model_file, licence, download_url, expected_size_bytes, model_present, model_size_bytes, size_matches, sha256, sha256_verified, model_path, install_hint}` |
| `renders.list` | `{project_id}` | `{renders: [render summary]}` — newest first; `[]` when nothing has rendered (never `NOT_FOUND`) |
| `render.get` | `{project_id, render_id}` | `{render}` — the full record (schema below); `NOT_FOUND` if unknown |
| `render.start` | `{project_id, clip_id, options?: {captions?: bool, caption_preset?: clean\|bold\|subtitle, reframe?: auto\|face\|center\|manual, manual_x_norm?, manual_zoom?, audio_gain_db?, overlays?}}` | `{job}` — errors: `NOT_FOUND` (unknown clip, or no discovery yet), `INVALID_PARAMS` (bad preset/reframe), `TRANSCRIPT_NOT_READY`, `JOB_ALREADY_RUNNING` |

`render.start` takes **only a `clip_id`**: the engine re-reads the stored
clips document and resolves the timing itself, so a client cannot request
an arbitrary range of the source. Renders run on the same one-job-per-project
executor as transcription and discovery, and are cancelled cooperatively
during the FFmpeg wait loop.

### Render record (schema v1)

Written to `output/<project_id>/r-<timestamp>-<clip_id>.json`:

```
{ schema_version: 1, id, project_id, clip_id,
  clip:  { start, end, duration_s, score, text_preview },
  output: { path, size_bytes },
  plan: {
    source: { path, width, height },
    reframe_mode: "auto" | "face" | "center" | "manual",
    track_points: int,                 // face samples used
    crop:  { filter: "crop=W:H:'…'", keyframes: [{t, x, cx_norm}],
             crop_width, crop_height },
    manual: null | { x_norm: 0.0–1.0, zoom: 1.0–3.0 },
    captions: { enabled: bool, preset: str, events: int },  // events = ASS lines
    audio_gain_db: float,                                  // 0 unless set
    overlays: [{ text, x, y, size, color }]                 // drawtext layers
  },
  qc: { passed: bool, summary: "1080x1920, 8.0s, 441 KB",
        issues: [{ check, detail }] },
  status: "completed" | "qc_failed", elapsed_s, created_at }
```

Text overlays are appended to the filter chain **after** `ass=`, so a title
always sits above the captions. `drawtext` needs an explicit `fontfile` on a
machine without fontconfig (Windows): a font is resolved from the Windows
font directory, and an overlay that cannot be drawn is skipped rather than
crashing the encode.

`renders.list` returns a trimmed version of this (no full `plan.crop`,
no source path) so the UI can list many outputs cheaply. Each summary also
carries `origin: "clip"` (Phase 4) or `origin: "editor"` (Phase 5, a joined
edit render).

QC checks, in order: exact `1080x1920`; duration within ±10 % of the clip
(±1 s floor); file size ≥ 10 kB; and a real FFmpeg `blackdetect` scan for
black frames. Any failure sets `qc.passed = false` and the render's status to
`qc_failed` — the output file is kept and the reasons are shown, never
silently discarded.

### Clips document (schema v1)

Stored at `projects/<id>/clips.json` (atomic writes):

- Top level: `schema_version`, `project_id`, `generated_at`, `scorer`,
  `llm {repo, file, sha256_verified, llama_cpp_version}` (llm scorer only),
  `params` (the merged defaults + overrides used), `candidates[]`, `stats
  {spans_total, candidates, kept, filtered_out, elapsed_s}`, and the fixed
  `disclaimer: "Internal ranking - not a virality guarantee"`.
- Candidate: `{id, start, end, duration_s, segment_ids, word_count, text,
  text_preview, silence_s, score, components {hook, pacing, completeness,
  richness, length_fit}, reason, llm: {score, reason} | null, kept,
  dropped_for, selected, overridden, note, score_engine}`.

`jobs.start type=discover` streams `job.update` events: model download
progress (llm scorer), per-candidate scoring progress, and the final
kept/filtered summary.

### Job object

`{id, type, project_id, status, progress_pct, message, error, error_code,
result, created_at, started_at, finished_at, cancel_requested}` with
`status ∈ queued | running | completed | failed | cancelled`. Jobs live in
memory only (persistence arrives with the Phase 6 queue).

### Transcript JSON (schema v1)

Stored at `projects/<id>/transcript.json` (atomic writes; a
`transcript.partial.json` flushes every 5 s while running and is deleted on
terminal states):

- Top level: `schema_version`, `project_id`, `source {path, duration_s}`,
  `model {name, device, compute_type, load_seconds, vram_before_mb,
  download_root, attempts[]}`, `language`, `language_probability`,
  `duration_s`, `params {vad_filter, word_timestamps, beam_size,
  condition_on_previous_text}`, `status ∈ processing | ready | cancelled |
  error`, `generated_at`, `elapsed_s`, `speed_x`, `segment_count`,
  `segments[]`.
- Segment: `{id, start, end, text, speaker (null until diarisation),
  words: [{word, start, end, probability}]}`.

## Methods (Phase 5)

| Method | Params | Result (abridged) |
|---|---|---|
| `edit.get` | `{project_id}` | `{edl}` — the public edit view (below); an unedited project returns a valid **empty** document, never `NOT_FOUND` |
| `edit.apply` | `{project_id, operations: [{op, args}]}` | `{edl}` — applied as ONE undoable step; errors: `EDIT_EMPTY` (non-`add` op on an empty edit), `INVALID_PARAMS` (bad window/preset/zoom/gain/unknown op), `NOT_FOUND` (unknown segment) |
| `edit.undo` / `edit.redo` | `{project_id}` | `{edl}`; errors: `NOTHING_TO_UNDO` / `NOTHING_TO_REDO` |
| `edit.render.start` | `{project_id}` | `{job}` — renders every **enabled** segment and joins them; errors: `EDIT_EMPTY`, `INVALID_SOURCE` (no media on disk), `JOB_ALREADY_RUNNING` |
| `review.get` | `{project_id}` | `{review}` — verdict + compliance state (below) |
| `review.decide` | `{project_id, decision: approved\|rejected\|needs_revision\|pending (legacy: sent_back), reviewer, note?, expected_revision?}` | `{edl}`; errors: `INVALID_PARAMS` (unknown decision or empty reviewer), `EDIT_EMPTY`, `REVIEW_CONFLICT` (stale `expected_revision`) |
| `review.list` | `{project_id}` | `{project_id, items: [record], counts: {pending, approved, rejected, needs_revision, total}}` |
| `review.migrate` | `{}` | `{migration}` — re-runs the idempotent legacy migration |
| `reviewhub.decide` | `{render_id, decision, reviewer?, note?, project_id?, expected_revision?}` | `{render_id, project_id, status, revision}`; errors: `NOT_FOUND` (render has no project), `REVIEW_CONFLICT` |
| `assets.list` | `{project_id, reconcile?, type?}` | `{project_id, assets: [asset], counts, missing}` — reconciles with disk first unless `reconcile: false` |
| `assets.reconcile` | `{project_id}` | `{reconcile: {assets, added, missing, duplicates_removed}, summary}` |
| `assets.delete` | `{project_id, asset_id}` | `{deleted: {path, deleted, record_removed}}`; errors: `ASSET_PROTECTED`, `ASSET_OUTSIDE_PROJECT`, `NOT_FOUND` |
| `assets.prune` | `{project_id}` | `{pruned: {removed}}` — drops records whose files are gone (explicit action) |
| `research.get` | `{project_id}` | `{research: {topics, notes, sources, evidence, ideas, narratives, searches, reports, counts, schema_version}}` (schema 2, below) |
| `research.add` | `{project_id, kind, item? / fields}` | `{item}`; kinds: topics, notes, sources, evidence, ideas, narratives |
| `research.update` | `{project_id, kind, id, item? / fields}` | `{item}` — partial updates never reset omitted fields |
| `research.delete` | `{project_id, kind, id}` | `{deleted}` — child records keep their text, the dangling `topic_id` is cleared |
| `research.providers` | `{}` | `{research: status, keys: status}` — per-provider configured state, capabilities, usage, rate limit, and masked key hint; never key material |
| `research.provider.key.set` | `{provider: "exa", key}` | `{keys: status}` — encrypted with DPAPI (`secrets/research_providers.*`); `INVALID_PARAMS` for any other provider |
| `research.provider.key.clear` | `{provider}` | `{keys: status}` |
| `research.search` | `{project_id, query, capability?, provider?, limit?}` | `{job, search_id}`; `{job, already_running}` when the same search is active. Background job (category `research_search`), never occupies the heavy slot |
| `research.fetch` | `{project_id, url, source_id?}` | `{job}` — guarded retrieval (SSRF checks, redirect re-validation, size/type caps); a failure is recorded on the source |
| `research.claims` | `{project_id, source_id?}` | `{candidates, considered_sources, note}` — exact sentences from stored text only |
| `research.report` | `{project_id, title?}` | `{report}` — deterministic projection, labelled generated / not fact-checked |
| `research.ideas` | `{project_id, topic_id?, limit?}` | `{proposals, count, note}` — suggestions only; nothing is saved until the UI adds it |

### Research store (schema 2)

Same `projects/<id>/research.json`, additive migration (schema 1 records are
preserved; the free-text A2 `provenance` string is kept). New kinds `searches`
and `reports` live in the same file. Source fields add `canonical_url` (never a
replacement for `url`), `published_at` (distinct from `retrieved_at`),
`rights_status`/`rights_basis`, `credibility`, `review_status`,
`retrieval_status`/`retrieved_text`/`http_status`/`content_type` and
`provenance[]`. Evidence adds `claim`, `source_ids[]`, `verification`,
`confidence`, `conflicts[]`, `origin`, and engine-computed `quote_verified`
(exact substring of the stored text), not a user assertion.

## Methods (Milestone D — Ranking Studio)

| Method | Params | Result |
|---|---|---|
| `rankings.list` | `{project_id}` | `{rankings: [summary]}` — newest first, each with stage/step counts |
| `rankings.get` | `{project_id, ranking_id}` | `{ranking}` — full document plus derived validation, positions and step state |
| `rankings.create` | `{project_id, title, topic_id?, format?, entry_count?, orientation?, criteria?}` | `{ranking}` — format `top5`/`top10`/`top20`/`custom`/`tier`; orientation `vertical`/`landscape` |
| `rankings.update` | `{project_id, ranking_id, title?, topic_id?, entry_count?, orientation?, criteria?, explanations?}` | `{ranking}` — never resets omitted fields |
| `rankings.delete` | `{project_id, ranking_id}` | `{deleted}` — the project, research and renders are untouched |
| `rankings.candidate.add` | `{project_id, ranking_id, name, description?, evidence_ids?, source_ids?, attributes?}` | `{ranking}` — evidence/source ids are validated against research |
| `rankings.candidate.update` | `{project_id, ranking_id, candidate_id, name?, description?, scores?, evidence_ids?, source_ids?, attributes?}` | `{ranking}` |
| `rankings.candidate.delete` | `{project_id, ranking_id, candidate_id}` | `{ranking}` — also removes it from the order |
| `rankings.discover` | `{project_id, ranking_id, search_id?, limit?}` | `{ranking, added, skipped, search}` — reads stored completed search results; `NO_RESEARCH_RESULTS` rather than inventing any |
| `rankings.suggest` | `{project_id, ranking_id}` | `{proposal, applied: false, rationale}` — scores and weights only |
| `rankings.order` | `{project_id, ranking_id, order: [candidate_id]}` | `{ranking}` — the user's order; missing candidates are reported, not silently appended |
| `rankings.script` | `{project_id, ranking_id}` | `{ranking}` — deterministic script with hook/intro/entries/transitions/comparison/conclusion/CTA, labels and citations |
| `rankings.script.update` | `{project_id, ranking_id, section_id, narration?, title?, visual_direction?}` | `{ranking}` — never accepts facts, citations or labels |
| `rankings.plan` | `{project_id, ranking_id}` | `{ranking}` — segment per section mapped to project media, captions sidecar, missing visuals flagged |
| `rankings.plan.update` | `{project_id, ranking_id, segment_id, duration_s?, transition?, scene_description?, captions?}` | `{ranking}` |
| `rankings.validate` | `{project_id, ranking_id}` | `{validation: {errors, warnings, steps, missing_evidence, unsupported_claims, ready}}` |
| `rankings.render.start` | `{project_id, ranking_id}` | `{job}` — heavy `ranking_render` job; SAPI narration + `render_segments` + QC |
| `rankings.review` | `{project_id, ranking_id, decision, reviewer, note?, expected_revision?}` | `{ranking}` — writes the canonical `clip:<render_id>` review record |

### Ranking store (schema 1)

`projects/<id>/rankings.json`. Each ranking stores `project_id`, `topic_id`,
title, format, entry count, orientation, criteria (id/name/weight), candidates
(id/name/description/origin/discovered_from/source_ids/evidence_ids/
attributes/notes/scores), order, explanations, script sections with
`label`/`facts`/`source_ids`, production plan segments, `render_id` and the
review projection. Facts and source links are engine-owned; a script edit only
marks `edited` on narration/title/visual direction. Verification is derived
from the linked research evidence (`REJECTED` > `CONFLICTED` > `SUPPORTED` >
`UNVERIFIED`), never stored as a user assertion.
| `projects.overview` | `{}` | `{projects: [{project_id, name, status, jobs: {active, failed, completed}, review: {counts}, assets: {total, missing}, publications, published}]}` |
| `queue.history` | `{project_id?, statuses?, category?, limit?}` | `{jobs, total, project_id}` — terminal jobs, newest first |
| `media.thumbnail` | `{path, at_s?, width?}` | `{thumbnail: {path, at_s, width}}` — one real JPEG frame in `cache/thumbs/`; `INVALID_PARAMS` for a path **outside the workspace**, `NOT_FOUND` if missing, `EXTERNAL_TOOL` if FFmpeg fails |

### EDL / edit view (schema v1)

Stored at `projects/<id>/edit.json` (atomic writes). `edit.get` /
`edit.apply` / `edit.undo` / `edit.redo` / `review.decide` all return the
same **public view**, with the (potentially large) history stacks omitted:

```
{ schema_version: 1, project_id, updated_at,
  segments: [{
    id: "s001", clip_id, source_start, source_end, duration_s,
    enabled: bool,
    crop:    { mode: "auto"|"center"|"manual", x_norm: 0.0–1.0, zoom: 1.0–3.0 },
    captions:{ enabled: bool, preset: "clean"|"bold"|"subtitle" },
    overlays:[{ text, x, y, size, color }],      // drawtext layers, ≤8
    audio_gain_db: -40.0–20.0, score: null|num }],
  segment_count, enabled_count, total_duration_s,   // enabled segments only
  can_undo: bool, can_redo: bool,
  review: { status: "not_reviewed"|"approved"|"rejected"|"sent_back",
            decided_by, decided_at, note, history: [{decision, at, note}] } }
```

Operations: `add` (`clip_id, start, end, score?, after_id?`), `trim`
(`segment_id, start, end`), `split` (`segment_id, at`), `delete`
(`segment_id`), `move` (`segment_id, to_index`), `enabled`
(`segment_id, enabled`), `crop` (`segment_id, mode, x_norm, zoom`),
`captions` (`segment_id, enabled, preset`), `gain` (`segment_id, gain_db`),
`overlay_add` (`segment_id, overlay`), `overlay_remove` (`segment_id,
index`).

Any `apply` / `undo` / `redo` resets a recorded verdict to `not_reviewed`
and appends the superseded decision to `review.history` — a verdict always
describes the cut it was made against.

### Review state

`review.get` returns the stored verdict plus:

```
{ status, canonical_status, revision, decided_by, decided_at, note,
  history: [{decision, canonical_status, reviewer, at, note, revision}],
  compliance: { status: "not_evaluated", detail: "…" },
  render_blockers: ["Compliance is not evaluated until Phase 7"] }

Since Phase 7, `review.get` merges the stored compliance report when one
exists: `compliance.status` becomes the real verdict, plus `publish_ready`
and `override`. Without a stored report the honest `not_evaluated` stands.

Since Milestone A2, `projects/<id>/reviews.json` is the **authority** and the
EDL review block is a projection of it. `status` keeps the legacy spelling
(`not_reviewed`, `approved`, `rejected`, `sent_back`) for older readers;
`canonical_status` is the real value (`pending`, `approved`, `rejected`,
`needs_revision`). Legacy `hub_reviews.json` and pre-A2 EDL verdicts are
migrated once at startup, idempotently, and the legacy hub file is renamed to
`hub_reviews.migrated.json` rather than deleted.
```

`compliance.status` is `not_evaluated` **by design** until Phase 7: nothing
has been checked, and an approved cut still lists its publish blockers.

### Joined edit render

`edit.render.start` writes `output/<project_id>/e-<timestamp>.mp4` plus a
matching `.json` with `origin: "editor"`, the per-segment `outputs[]` (each
carrying its own `plan`), the ordered `segments[]` that were joined, and a
`qc` verdict for the **joined** file (`1080x1920, <duration>s, edited from
<enabled total>s`).

## Methods (Phase 6)

The persistent batch queue. Jobs live in `<data_root>/queue/queue.db`
(SQLite, WAL) and survive an engine restart. One worker runs them strictly in
order; the client never supplies timings (the engine resolves the project,
clip and EDL itself at dispatch).

| Method | Params | Result (abridged) |
|---|---|---|
| `queue.list` | — | `{jobs, queue_paused, running_id, db_path, stats}` — running first, then pending in run order, then newest finished |
| `queue.get` | `{id}` | `{job}`; `NOT_FOUND` for an unknown id |
| `queue.enqueue` | `{type, project_id, params}` **or** `{items: [{type, project_id, params}, …]}` | `{jobs}`; errors: `INVALID_PARAMS` (unknown type, missing `project_id`, non-object params), `NOT_FOUND` (unknown project). `type` ∈ `transcribe` / `discover` / `render` / `edit_render` |
| `queue.pause` | `{id}` | `{job}` — a `queued` job pauses immediately; a `running` one pauses at its next cooperative checkpoint (`Pausing…`). Errors: `JOB_NOT_PAUSABLE` |
| `queue.resume` | `{id}` | `{job}`; errors: `JOB_NOT_PAUSED` |
| `queue.cancel` | `{id}` | `{job}` — immediate for a pending job, cooperative for a running one. Errors: `JOB_NOT_CANCELLABLE` |
| `queue.retry` | `{id}` | `{job}` — re-queues a `failed`/`cancelled` job, clearing the error and cancel flag; attempts and measured times are kept. Errors: `JOB_NOT_RETRYABLE` |
| `queue.reorder` | `{id, position}` | `{jobs, job}` — `position` is 0-based among pending jobs (0 = next to run), clamped; errors: `JOB_NOT_REORDERABLE`, `INVALID_PARAMS` (non-integer position) |
| `queue.set_paused` | `{paused: bool}` | `{queue_paused, running_id}` — the queue-wide gate; a running job is left to finish |
| `queue.clear` | `{statuses?}` | `{removed, statuses}` — finished jobs only (`completed`/`failed`/`cancelled`); errors: `INVALID_PARAMS` for anything else |
| `queue.stats` | — | `{stats, system, queue_paused, running_id, db_path}` — throughput **plus the full machine snapshot** |

### Queue job (schema v1)

The `job.update` event carries the whole job, and `queue.list` returns the
same shape:

```
{ id: "q-20261005120000-a1b2c3", type: render|edit_render|transcribe|discover,
  project_id, status: queued|running|paused|completed|failed|cancelled,
  progress_pct, message, error, error_code, result,
  created_at, started_at, finished_at, cancel_requested,
  origin: "queue", params: {...}, priority, attempts,
  work_s, media_s, estimate_s, speed_x, paused }
```

- `params` is whatever was enqueued (e.g. `{clip_id, options, media_seconds}`);
  `media_seconds` is an **enqueue-time estimate** used only for the ETA.
- `work_s` is measured wall-clock time spent running (it accumulates across
  a pause/resume), `media_s` the source seconds actually processed.
- `speed_x = media_s / work_s`, or **`null`** until a job has really
  processed media for a measurable time. It is never derived from a progress
  percentage.

### Queue stats

```
{ counts: {queued, running, paused, completed, failed, cancelled},
  total, pending,
  completed_media_s, completed_work_s,      // finished work only
  total_media_s, total_work_s,
  speed_x,        // completed_media_s / completed_work_s, null if nothing measured
  speed_samples, fastest_x, slowest_x,
  pending_media_s,   // sum of enqueue-time estimates
  eta_s }            // pending_media_s / speed_x, null without a measured speed
```

### Events

- `job.update` — every queue and interactive job state change (same payload
  as above, so a single client model covers both).
- `queue.update` — `{queue_paused, running_id, stats}` after each dispatch or
  status change.

### Restart behaviour

On start, rows still marked `running` (a crash or a kill) are re-queued with
the message `Requeued after engine restart`, progress reset and attempts
preserved; the queue-wide pause flag is restored from the same database.

## Methods (Phase 7)

Campaign profiles and the compliance engine. Campaigns live in
`<data_root>/campaigns/campaigns.json` (schema v1, atomic writes); compliance
reports in `<data_root>/projects/<id>/compliance.json`.

| Method | Params | Result (abridged) |
|---|---|---|
| `campaign.list` | — | `{campaigns}` — newest first |
| `campaign.get` | `{id}` | `{campaign}`; `NOT_FOUND` for an unknown id |
| `campaign.create` | `{name, platform?, durations?, hashtags?, disclosure?, branding?, authorization?, captions_required?, notes?}` | `{campaign}`; errors: `INVALID_PARAMS` (bad platform/authorization, hashtag not `#name`, duration outside 1–600 s) |
| `campaign.update` | `{id, updates}` | `{campaign}` — partial; same validation errors |
| `campaign.delete` | `{id}` | `{deleted: true}` — detaches all projects via the projects service |
| `campaign.attach` | `{id, project_id}` | `{campaign, project}` — writes BOTH sides; re-attaching moves the project from its previous campaign |
| `campaign.detach` | `{id, project_id}` | `{campaign, project}`; `NOT_FOUND` if not attached |
| `compliance.get` | `{project_id}` | `{compliance}` — the stored report, or `verdict: "not_evaluated"` |
| `compliance.run` | `{project_id}` | `{compliance}` — re-evaluates now (renders metadata via `render.get`, not the stripped summaries from `renders.list`) |
| `compliance.override` | `{project_id, decision, author, reason}` | `{compliance}` — `decision` ∈ `allow_publish` / `block_publish`; errors: `INVALID_PARAMS` (empty author/reason) |

### Campaign (schema v1)

```
{ id: "cmp-20261006120000-123456", name, platform: tiktok|youtube_shorts|
  instagram_reels|facebook_reels|x|linkedin|generic,
  durations: [15.0, 30.0], hashtags: ["#fyp"], disclosure: "#ad",
  branding: {handle: "@demo"}, authorization: own|licensed|authorized|unknown,
  captions_required: true, notes, project_ids: ["p1"], created_at, updated_at }
```

### Compliance report (schema v1)

```
{ project_id, campaign_id, campaign_name, render_id,
  verdict: passed|warning|human_review_required|failed|not_evaluated,
  evaluated_at,
  checks: [ { name, status: pass|warning|human_review|fail, detail }, … ],
  override: { decision, author, reason, at, machine_verdict } | null,
  override_history: [ … ],
  publish_ready: bool, detail }
```

- **The verdict is severity-ordered**, not first-or-last-check: the overall
  verdict is the most severe check status (`passed < warning <
  human_review_required < failed`), so one FAIL can never hide behind a
  WARNING.
- `publish_ready` is true only for `passed`/`warning` verdicts whose human
  review is approved (or an `allow_publish` override exists). A
  `block_publish` override forces it false; UNKNOWN footage authorization
  yields `human_review_required` until a human records an override.
- Overrides require a non-empty author and reason, keep the
  `machine_verdict` they overrode, accumulate in `override_history`, and
  survive re-evaluation.

## Methods (Phase 8)

YouTube publishing. The OAuth grant is stored ONLY in
`<data_root>/secrets/yt_oauth.{blob,json}` — the blob is Windows DPAPI
(envelope `DP-API-v1|<CryptProtectData output>`, CurrentUser scope); the
JSON sidecar is unencrypted metadata (scope, created_at, nonce — never the
token). Connection status is HONEST: `connected` is returned only after a
real access-token refresh succeeds against Google.

| Method | Params | Result (abridged) |
|---|---|---|
| `youtube.status` | — | `{status: none\|stale\|unknown\|connected, scope, detail, account_email?}` — never fabricates `connected`; without a live refresher an existing grant is `unknown` |
| `youtube.connect.start` | `{port?}` (1024–65535) | `{status, scope, ...}` after the browser redirect → token exchange; errors: `INVALID_PARAMS` (bad port, e.g. privileged), `YT_AUTH_FAILED` (denied/no code), `YT_TOKEN_EXCHANGE_FAILED` |
| `youtube.disconnect` | — | `{status: "none", scope}` — deletes blob + sidecar; idempotent, honest when nothing is stored |
| `youtube.poll` | `{video_id, timeout_s?, interval_s?}` | `{state: processed\|failed\|processing\|timeout, upload_status, privacyStatus, publishAt, detail}` — timeout is reported as timeout, never as success |
| `publish.start` | `{project_id, render_id, metadata, thumbnail_asset_id?, confirm_unapproved?}` | `{job, publication_id, publication}` — job type `youtube_publish`; errors: `INVALID_PARAMS` (bad metadata/thumbnail), `NOT_FOUND` (unknown render or output missing), `YT_NOT_CONNECTED`, `PUBLICATION_NOT_APPROVED` (no approved verdict and no explicit override), `PUBLICATION_STATE_MISMATCH` (already published/in flight), machine-busy per single-active-rule |
| `publish.validate` | `{project_id, render_id, metadata, thumbnail_asset_id?}` | `{approved, review_status, metadata, publish_at, warnings, unsupported, thumbnail, blockers, can_publish}` — dry run, never uploads |
| `publish.list` / `publish.get` | `{project_id[, publication_id]}` | `{items\|record}` — the durable ledger (asset_id, video_id, channel, state, timestamps, thumbnail, error) |
| `publish.poll` | `{project_id, publication_id, timeout_s?, interval_s?}` | `{...record}` — folds YouTube's processing/privacy answer in; a future `publishAt` becomes `SCHEDULED`, never `PUBLISHED` |
| `publish.retry` | `{project_id, publication_id, confirm_unapproved?}` | `{reconciled, job?, publication}` — asks the server about the recorded resumable session FIRST: `already_accepted` when YouTube holds the video, otherwise a fresh job on the SAME record |
| `publish.cancel` | `{project_id, publication_id}` | `{publication}` — local cancel only before acceptance; refused (`PUBLICATION_STATE_MISMATCH`) once a video id exists |
| `publish.thumbnail` | `{project_id, publication_id, asset_id?}` | `{publication, video_id}` — thumbnails.set for an already-accepted video; a failure is recorded on the record and is retryable by itself |

### Upload metadata (params of `publish.start`)

```
{ title (required, ≤100; no < or >), description (≤5000; no < or >),
  tags: [] (≤30 items, combined ≤500 characters including commas/quotes),
  privacyStatus: private (default)|unlisted|public,
  categoryId: numeric-string (YouTube requires it on insert; missing = warning),
  selfDeclaredMadeForKids: bool,
  defaultLanguage / defaultAudioLanguage: BCP-47 (optional),
  publishAt: RFC 3339 with offset (optional; forces privacy private),
  playlistId: recorded but reported `unsupported` (needs the youtube scope) }
```
Violations are rejected up front with `INVALID_PARAMS` — nothing uploads
with invalid metadata. `publish.validate` returns the same checks plus
`warnings` without sending anything.

### Publication state machine

`DRAFT → QUEUED → UPLOADING → UPLOADED → PROCESSING → (SCHEDULED) → PUBLISHED`,
with `FAILED`, `RETRYING`, `AUTH_REQUIRED` and `CANCELLED` off to the side.
`PUBLISHED` and `CANCELLED` are terminal. `UPLOADED` only exists once YouTube
returned a video id; `SCHEDULED` only once processing completed with a future
`publishAt`; `PUBLISHED` only once the scheduled instant has passed (or no
schedule exists). Every transition is persisted atomically in
`<data_root>/published/<project_id>/publications.json`; no second ledger.

Thumbnail uploads use `thumbnails.set` (scope `youtube.upload` is sufficient)
with the same sandbox override `NCLIP_TEST_YT_THUMB_URL`; success is recorded
only on a 2xx answer.

### Upload mechanics (engine-internal, observable via the job object)

Resumable session per upload (`X-Upload-Content-Length/Type`), 2 MiB
chunks, retry-backoff 2/5/15 s on 500/502/503/504, resume offset ALWAYS
taken from the server's `308 Range` response, session expiry probed with
`bytes */<size>` (→ `YT_SESSION_EXPIRED`), progress + `cancel_requested`
cooperative cancel live in the `youtube_publish` job. All endpoints are
overridable at runtime for tests (`NCLIP_TEST_YT_TOKEN_URL`,
`NCLIP_TEST_YT_UPLOAD_URL`, `NCLIP_TEST_YT_VIDEO_URL`,
`NCLIP_TEST_YT_USERINFO_URL`); production defaults are Google's.

## Methods (Phase 9)

Automatic posting. The whole feature ships **OFF** in `safe` mode; only an
explicit `autopost.configure` from the UI can enable it. Config lives in
`<data_root>/settings/autopost.json` (schema v1, atomic writes).

| Method | Params | Result (abridged) |
|---|---|---|
| `autopost.status` | — | `{autopost: {config, youtube_status, candidates[]}}` — config plus a LIVE interlock evaluation of every enrollment |
| `autopost.configure` | `{updates: {enabled?, mode?, limits?, confirm_full?}}` | `{autopost: config}`; errors: `INVALID_PARAMS` (unknown field, bad mode, `full` without `confirm_full: true`, out-of-range limits), `MODE_CONFIRMATION_MISSING` (enabling an unconfirmed `full` mode) |
| `autopost.enroll` | `{project_id, render_id, metadata}` | `{autopost: config}` — registers one project's render; `metadata.title` required |
| `autopost.unenroll` | `{project_id}` | `{autopost: config}` — idempotent |
| `autopost.run` | — | `{autopost: {config, results[], started, ran_at}}` — one pass; what happens depends on the mode (below) |
| `autopost.confirm` | `{project_id}` | `{job, project_id, render_id}` — semi mode: confirm ONE candidate for this run; errors: `NOT_FOUND` (not enrolled), `AUTOPOST_DISABLED`, `YT_NOT_CONNECTED`, `CANDIDATE_BLOCKED` |

### Autopost config (schema v1)

```
{ schema_version: 1, enabled: false,            // SHIPS OFF
  mode: safe|semi|full,                         // safe is the default
  full_mode_confirmed_at: null | ISO-8601,      // set only via confirm_full
  limits: { max_posts_per_day: 3,               // 0-100
            min_interval_minutes: 60,           // 0-1440
            max_retries_per_candidate: 2 },     // 0-10
  enrollments: { <project_id>: {render_id, metadata, enrolled_at} },
  history: [ {action, project_id, render_id, job_id, at, at_epoch} ] }
```

### Modes — what `autopost.run` actually does

- **safe** (default): evaluates every enrollment against the interlocks and
  reports blockers. NEVER publishes, in any state.
- **semi**: as safe, plus flags eligible candidates as
  `awaiting_confirmation`; a human confirms ONE candidate via
  `autopost.confirm`, which enqueues the publish through the same job path a
  manual publish uses. Confirmation lifts ONLY the human-in-the-loop gate —
  every other interlock is re-checked at publish time.
- **full**: publishes every eligible candidate automatically, up to the
  remaining daily budget. Requires `enabled: true` AND a stored
  `full_mode_confirmed_at` (the confirmation dialog's server-side
  enforcement — the RPC refuses `mode: full` without `confirm_full: true`).

### Interlocks (per candidate, ALL must pass)

`autopost_disabled`, `mode_confirmation_missing`, `youtube_not_connected`
(the real refresh-backed status), `render_not_available` (enrolled render
missing/incomplete on disk), `invalid_metadata` (fails the Phase 8 upload
metadata validator), `compliance_not_publish_ready` (the REAL Phase 7
verdict — covers failed QC, missing review approval, unknown authorization,
failed checks), `daily_limit_reached`, `min_interval_not_elapsed`,
`retry_cap_reached` (per candidate, from recorded history),
`machine_busy` (checked again at enqueue time). A blocked candidate is
reported with its reasons and never published.

## Settings schema

| Key | Type | Default | Notes |
|---|---|---|---|
| `data_root` | str | the NoClip project root | workspace location; drive roots rejected |
| `log_level` | str | `INFO` | DEBUG/INFO/WARNING/ERROR |
| `allow_gpu` | bool | `true` | used by model loading in later phases |
| `python_path` | str | `""` | interpreter for next launch |
| `ffmpeg_path` / `ffprobe_path` | str | `""` | override discovery |
| `theme` | str | `system` | system/light/dark |
| `stt_model` | str | `small` | tiny/base/small/medium/large-v3 |
| `stt_language` | str | `""` | ISO-639 code, `^[a-z]{0,3}$`; empty = auto-detect |
| `clip_scorer` | str | `heuristic` | heuristic/llm (Phase 3) |

Future phases extend this file with validated keys only; unknown keys are
reported as errors, not silently stored.

## Versioning

The `v` field is the protocol version. An engine and app that disagree on
the major version refuse to talk (client raises `FormatError`). Additive
result fields are non-breaking; new methods require no version bump.
