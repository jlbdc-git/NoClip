# Architecture

## Overview

```
Flutter Windows Application (Dart)
        │  spawns + monitors
        ▼
Python Engine subprocess  ── stdio: newline-delimited JSON (see ENGINE_PROTOCOL.md)
        │
        ├── rpc.py            framing + dispatcher
        ├── services/
        │     settings_service.py    validated, atomic persistence
        │     storage_service.py     workspace structure, sizes, trash
        │     projects_service.py    project CRUD on disk
        │     ffmpeg_service.py      discovery, version, ffprobe JSON, self-test
        │     system_info.py         CPU/RAM/GPU/volumes (psutil + fallbacks)
        │     diagnostics_service.py evidence-backed checks
        ├── core/
        │     paths.py        sanitisation, safe_join, traversal protection
        │     proc.py         subprocess wrapper (no shell, always timeout)
        │     errors.py       typed errors → RPC error codes
        └── logging_setup.py  rotating file + stderr (stdout is protocol-only)
```

## Key decisions

### One process pair, stdio transport
The engine is a child process of the Flutter app communicating over
stdin/stdout. This requires no ports (nothing to firewall or exploit
remotely), survives offline operation, and dies with the app. If the engine
exits unexpectedly the Flutter gateway restarts it with exponential backoff
(0.5s → 8s, 5 attempts) and re-fetches all state.

### Single source of truth for settings and for the root
Settings live in `<root>/settings/settings.json`, where `<root>` is the NoClip
project root itself (`C:\Users\John Lloyd\Desktop\NoClip`). `core.paths.app_root()`
resolves it by walking up from `engine/core/paths.py` until it finds
`pubspec.yaml` + `engine/`; that works for a development run and for the bundled
engine inside `LATEST_APPLICATION`, so both use one workspace. `NOCLIP_ROOT`
overrides it. The Flutter app does not persist preferences itself; it reads
`python_path` from the settings file beside the engine script before the engine
exists (to spawn it), then everything else goes through RPC. `data_root`
redirects the working workspace while bootstrap stays stable.

### Hardware awareness without fabrication
`system_info` reports real measurements: psutil when installed, otherwise
dependency-free fallbacks (ctypes `GlobalMemoryStatusEx`, `os.cpu_count`,
`shutil.disk_usage`). GPUs come from `nvidia-smi` (name, driver, VRAM,
utilisation); a PowerShell `Get-CimInstance` fallback reports names only.
Unknown values are `null` — the UI renders "n/a", never a made-up number.
GPU-accelerated model loading arrives in Phases 2+ behind the `allow_gpu`
setting, loading models **sequentially** (transcribe → unload → analyse)
because the target GPU has 4 GB VRAM.

### Path safety
All user-influenced path construction goes through `core.paths.safe_join`
(realpath + commonpath containment check) and `sanitize_filename`
(Windows-reserved names, separators, control chars). Project IDs must match
`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`. Deletes move to
`<data_root>/.trash/` instead of destroying data.

### Error philosophy
Handlers raise typed `EngineError` subclasses which map to stable RPC codes
(`INVALID_PARAMS`, `NOT_FOUND`, `EXTERNAL_TOOL`, `SETTINGS`, `STORAGE`,
`METHOD_NOT_FOUND`, `INTERNAL_ERROR`). Unexpected exceptions are logged with
full traceback engine-side; the client receives a message without the trace.
One failing job/check never aborts the batch (diagnostics aggregates
failures; project listing surfaces corrupt entries as `status: corrupt`).

### Non-destructive editing

The editor owns **no media**. `projects/<id>/edit.json` (schema v1) is an
EDL: an ordered list of segments, each a window into the project's source
plus crop / caption / gain / overlay settings. Operations are pure
functions over that list, so history is a snapshot stack and undo/redo is
structurally incapable of restoring the wrong state. Rendering replays the
EDL through the ordinary render pipeline per segment and joins the results,
which is why an edit can never diverge from what the renderer will produce.

The review verdict lives **inside** the EDL (`review`), and any edit resets
it — the verdict described a specific cut. Since Phase 7 it carries the real
compliance verdict (merged from the stored compliance report by `review.get`),
but an edit still resets it: the verdict described a cut that no longer
exists.

### Campaigns check the cut, humans clear it (Phase 7)

A campaign is a publishing profile: platform, target durations, hashtags,
disclosure, branding and — crucially — the **authorization of the footage**
(own / licensed / authorized / unknown). Attach writes both sides
(`campaign.project_ids` and `project.campaign_id`) so neither document can
silently disagree.

The compliance engine evaluates one project against its campaign and reports
PASSED / WARNING / HUMAN_REVIEW_REQUIRED / FAILED. Two rules are structural:

- **The verdict is severity-ordered.** The overall verdict is the most
  severe check status (`passed < warning < human_review_required < failed`),
  so a single FAIL can never hide behind an earlier WARNING.
- **UNKNOWN authorization cannot be cleared by machine logic.** It maps to
  HUMAN_REVIEW_REQUIRED, and only a recorded human override (author +
  reason, stored with the machine verdict it overrode) can allow publishing.
  Overrides accumulate in `override_history` and survive re-evaluation.

`publish_ready` is the single boolean the publishing phase (8) will consume;
nothing writes it except a real evaluation plus the human decisions around
it.

### One heavy job at a time, on purpose

The machine has 4 GB of VRAM and one CPU Whisper model, so two heavy jobs at
once would thrash rather than speed anything up. Phase 6 made that a single
explicit rule: the batch queue dispatches one job and refuses to start
another, and interactive render/transcribe requests wait for the same slot
(`JOB_ALREADY_RUNNING`) instead of fighting it.

The queue is durable (`queue/queue.db`), the workers are not: a job that a
crash interrupted is re-queued from the start with its attempts and measured
work time intact. Pausing is cooperative — runners stop at their next
`job.check_cancel()` — which means a paused render restarts its encode on
resume. The design records that honestly instead of implying a resume point
FFmpeg does not have.

Throughput is a **measurement**, never a projection: each job stores the
wall-clock seconds it ran and the source seconds it processed, and
`speed_x = media_s / work_s` is `null` until a job has actually finished
some media. The UI shows "not measured yet" and offers no ETA in that state.

### Replacement seams
- `EngineGateway` is an interface (RPC impl + fakes) — the transport could
  become a named pipe or bundled runtime without touching UI/state code.
- `EngineTransport` abstracts the subprocess itself (used by tests).
- Each engine service is independent and registered by name in
  `engine.py::build_dispatcher`; new phases add services, not tangles.
- FFmpeg is resolved at call time, so installing/upgrading it never needs an
  app change.

## Data layout (workspace)

```
NoClip/                      <- the project root is also the workspace root
├── lib/ windows/ engine/    source (engine/ is NEVER treated as workspace)
├── models/                  Whisper / YuNet / Qwen weights (canonical copies)
├── projects/                one folder per project, project.json is authoritative
├── sources/                 imported media (originals are never modified)
├── output/                  rendered clips and joined edit renders
│                            (<project_id>/<render_id>.mp4 + .json QC verdict)
├── secrets/                 yt_oauth DPAPI blob + sidecar (CurrentUser only)
├── published/               uploaded artifacts log
├── analytics/               local metrics
├── campaigns/               campaigns.json - publishing profiles
├── queue/                   queue.db - the persistent batch queue
├── cache/                   probes, encodes, thumbnails, temp files
├── logs/                    engine.log (2 MB × 3 rotating)
└── settings/                settings.json + autopost.json
```

### Phase 8: YouTube publishing

`YoutubeService` owns the OAuth loopback flow, the token store (via
`SecretsService`), and resumable chunked uploads. Three rules shape it:

- **The credential never appears unencrypted on disk and never leaves the
  machine except to Google.** Refresh tokens live only in the DPAPI blob.
- **`connected` is earned.** Status derives from a live token refresh;
  an unreadable or scope-mismatched grant is reported (`unknown`/
  `stale`), not silently rewritten, and `publish.start` refuses uploads
  without a verified grant (`YT_NOT_CONNECTED`).
- **Uploads are honest about progress.** Offsets come from the server's
  `308 Range` responses, retries back off on 5xx only, cancel is
  cooperative, and processing polls never dress a timeout up as success.

Tests exercise the real service in-memory against localhost servers via
the `NCLIP_TEST_YT_*` endpoint overrides; no production endpoint is
stubbed.

### Phase 9: automatic posting

`AutopostService` owns `settings/autopost.json` and adds a decision layer
on top of the Phase 8 upload path — never a second upload stack:

- **Ships OFF, confirmed server-side.** The toggle is `enabled: false` in
  `safe` mode out of the box; `autopost.configure` refuses `mode: full`
  without `confirm_full: true`, so the confirmation dialog is enforced at
  the RPC boundary, not just in the UI.
- **Eligibility is the real gate set.** A candidate is eligible only when
  YouTube is truly connected (refresh-backed status), the enrolled render
  exists on disk, the metadata passes the Phase 8 validator, and the
  stored Phase 7 compliance verdict is `publish_ready`.
- **Limits come from recorded history.** Max posts/day, min interval and
  the per-candidate retry cap evaluate an append-only history with epoch
  timestamps, so budgets survive restarts and crashes.

## Source acquisition (AI Explore) and ranking workflows

Ranking Studio is implemented (Milestone D, below). Automated *source
acquisition* is not, and the seam it must use is deliberately narrow.

```text
SourceProvider -> SourceDiscovery -> SourceValidation -> MediaAcquisition
                                                                 |
                                                     LocalMediaProject
```

- **`MediaAcquisition` ends at a local file path.** That is already the only
  thing `media_service.import_media` accepts, so a future provider (user file,
  approved API, public-domain or licensed catalogue) plugs in *before* import
  and needs no change to transcription, discovery, reframing, rendering or QC.
- **One import path.** A project's media is always copied under
  `sources/<project_id>/`, so provenance, licence and source URL belong in
  `project.json` metadata rather than in a second file layout.
- **No downloader, no scraper, and no LLM-driven shell.** Nothing in the engine
  fetches remote media or executes downloaded code. When it is added it must run
  inside a restricted sandbox with an allow-list, not as an RPC that takes a URL
  and a command.
- **Ranking Studio reuses this engine, it does not fork it.** A ranking video is
  `topic -> research -> candidates/evidence -> narrative -> production plan ->
  the existing edit plan, render and QC`. It has no second renderer and no
  second caption stack.

### Ranking Studio (Milestone D, 2026-11-08)

The store is additive, per project: `projects/<id>/rankings.json` (schema 1).
It references research source/evidence ids instead of copying claims, and the
project store, research store, asset registry, render list, review store and
publication ledger remain the authorities.

- **Candidates** are either manual or discovered from a stored, completed
  research search. Discovery never fetches, invents a result or supplies a
  description the provider did not return. Candidate verification is derived:
  `REJECTED` > `CONFLICTED` > `SUPPORTED` (all linked evidence verified) >
  `UNVERIFIED`; conflicts and missing information stay visible.
- **Ranking** criteria, weights, per-candidate scores, order and explanations
  are user-owned. `rankings.suggest` returns a proposal and never applies it.
  A weighted score is labelled as the user's weighting, not a measurement.
- **Narrative** is deterministic from the approved order and saved evidence.
  Facts, citations and labels are engine-owned; edits may change narration,
  title and visual direction only, so a claim cannot lose its source through
  editing. A claim with a verified quote can be stated; an unverified claim is
  explicitly not stated as fact.
- **Production plan** maps each section onto the project's real source media,
  cycles it for longer narration, and marks a missing visual as requiring user
  input rather than substituting stock footage. Captions are a delivered SRT
  sidecar, not a burned overlay, because ranking narration is new speech.
- **Render** synthesizes Windows SAPI narration per segment, measures the WAVs
  to set durations, then calls `editor_service.render_segments` — the same
  FFmpeg encode, concat and QC as clipping, with `origin=ranking` and a
  transient plan that never overwrites the project's EDL. 16:9 is an honest
  1920x1080 delivery from the vertical master with a blurred backdrop, marked
  as not a native landscape reframe. Review uses the canonical clip review
  record; publishing reuses `publish.validate` and the YouTube ledger.

### Ranking acceptance seams

The 12-step packaged workflow is exercised by
`engine/tests/ranking_e2e_test.py` (real research records, SAPI, FFmpeg) and
`tools/verify_packaged_gui.py` (the shipped window). It is intentionally not
an autonomous producer: no candidate, evidence, asset or render exists until
the user asks for it.

### Creator workspace (simplified 2026-11-11)

The rail has **seven primary sections plus one Advanced & Experimental area**:
**Dashboard; Projects & Videos; Create Clips; Review & Edit; Publish;
Analytics; Settings; Advanced & Experimental**. Multi-page sections show their
pages as tabs:

| Section | Tabs |
|---|---|
| Projects & Videos | Projects, Media Library |
| Create Clips | Clip Workflow, Batch, Clip Finder |
| Review & Edit | Video Review, Project Review, Editor |
| Publish | YouTube, Campaigns |
| Settings | Preferences, Diagnostics |
| Advanced & Experimental | Research, Ranking Studio, Workflows, Autonomous Creator |

The core journey is **Projects & Videos → Create Clips → Review & Edit →
Publish**. The advanced area is separated by `_AdvancedPageBody` in
`lib/ui/shell.dart`, which displays an explanatory banner but changes no page
behaviour. No feature was deleted, no shared networking/queue/storage service
was removed, and no autonomy permission was increased. Publishing still calls
the canonical review and compliance gates.

The Dashboard shows a first-run **Start here** card when there are no projects
or publications. It has three plain steps and a **Choose a video** action that
opens Create Clips → Clip Workflow. It is guidance, not a second workflow.

The dashboard reads only persisted state: queue rows, review-hub statuses, the
publish ledger's review status, and the YouTube grant — it never fabricates a
count or an activity row.

See `docs/CREATOR_PLATFORM_AUDIT.md` for the capability matrix, dependency
map and milestones.

### Project foundation (Milestone A2, 2026-11-05)

Three stores now belong to the project rather than the UI:

- **Review authority** — `projects/<id>/reviews.json` holds one record per
  reviewable item (`project:<id>`, `clip:<render_id>`), with status
  (`pending` / `approved` / `rejected` / `needs_revision`), reviewer, note,
  timestamp, revision and full history. The EDL review block and the Video
  Review hub are projections of it. `expected_revision` makes a decision
  conditional, so a stale window gets `REVIEW_CONFLICT` instead of silently
  overwriting a newer verdict.
- **Asset registry** — `projects/<id>/assets.json` lists the files the project
  owns (source/imported media, audio, transcript, renders, supporting files)
  with type, origin, size and status. Reconciliation reads the disk and is
  idempotent; it never copies a file, never registers a path outside the
  project's own folders, and reports a vanished file as `missing` instead of
  dropping the record.
- **Research model** — `projects/<id>/research.json` holds topics, notes,
  sources, evidence, ideas and narratives. This is structure only: no research
  provider exists, and the UI shows an empty state rather than invented data.

Migrations are additive and idempotent. `hub_reviews.json` is migrated into the
per-project stores and renamed to `hub_reviews.migrated.json`; unplaceable
legacy decisions are preserved in `projects/review_orphans.json`. Queue rows
gain a `category` column via `ALTER TABLE`, and dispatch is fair across
projects (round-robin by last-served project) while remaining strictly
single-worker.

## What is intentionally NOT here yet

Creator analytics is implemented in two separate layers. Local production
metrics are derived from the workspace at read time (queue, renders, projects,
storage). Real YouTube channel/video metrics come from the YouTube Analytics
API and are stored as dated snapshots only after a live response. The OAuth
grant requests `youtube.upload`, `youtube.readonly` and
`yt-analytics.readonly`; an older upload-only grant is reported as stale and
must be reconnected rather than shown as connected.

Analytics never writes a zero for a missing metric and never invents a
publication. A video with no reachable account is reported as unavailable,
not as a successful sync. Publication history is owned by the publication
ledger; project deletion archives that ledger under `published/_archive/`,
and creator analytics continues to read those archived records.

Content Research and Ranking Studio are implemented; automated media
acquisition remains the reserved seam above.
