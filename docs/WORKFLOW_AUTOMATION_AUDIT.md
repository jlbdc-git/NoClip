# NoClip — Workflow Automation Pre-Implementation Audit

Date: 2026-11-10

Scope: actual production source at `C:\Users\John Lloyd\Desktop\NoClip`, not the
previous milestone reports. Packaged metadata and the latest executable were
also inspected where they affect path and data-root behavior.

## 1. Runtime and persistence model

`EngineContext` (`engine/engine.py`) constructs all services once per engine
process. `data_root` comes from `SettingsService`; the packaged app uses
`LATEST_APPLICATION\workspace`. Every project-owned store is under that root:

```
projects/<project_id>/project.json
projects/<project_id>/research.json
projects/<project_id>/rankings.json
projects/<project_id>/reviews.json
projects/<project_id>/assets.json
projects/<project_id>/edit.json
published/<project_id>/publications.json
queue/queue.db
analytics/youtube/analytics.json
```

There is no separate workflow store yet. A workflow must therefore live under
`<data_root>/workflows`, with templates separate from per-project executions.
Project deletion and workspace isolation must be respected: a workflow is
project-scoped, and the project service remains the project authority.

The engine's protocol is newline-delimited JSON. Flutter never executes
services directly. Workflow actions and reads therefore need dispatcher
handlers; the UI must poll/refresh persisted state, not own execution.

## 2. Existing service interfaces

### Research

`ResearchService` owns `research.json`: topics, sources, claims/evidence,
searches, notes, ideas, narratives and reports. It validates relations and
verifies quotes; it never invents evidence. `ResearchEngine.start_search()`
runs a provider search through `JobsService.start_background("research_search")`
and persists the search results/status. Page retrieval is separate
(`start_fetch`). Provider search results are NOT automatically saved as
sources, so a workflow that wants source references must register them via
`ResearchService.add_source()` with provider/search provenance.

Reusable operations:

- `ResearchService.add("topics", ...)` — user-defined topic.
- `ResearchService.record_search` / `update_search` via `ResearchEngine`.
- `ResearchService.add_source(..., dedupe=True)` — deduplicates by normalized URL.
- `ResearchService.get` — authoritative read.
- `ResearchEngine.start_search` — asynchronous, parallel-safe job.

Limitations found:

- A search can finish with zero results or only provider errors; it reports
  `partial` or `failed`, never a fabricated success.
- A search job record is in memory; the persisted `research.json` search record
  is the durable source after a crash.
- There is no automatic claim extraction in the search job. Claims require a
  separate explicit extraction call (`ResearchEngine.extract_claims`).

### Ranking

`RankingService` owns `rankings.json`. It provides create/update/delete,
candidate add/update/delete, discovery from a persisted completed/partial
search, manual order, suggested order, script, plan, review and render.

Important actual behavior:

- `discover()` only uses stored search results; it does not fetch anything.
- Discovery attaches a saved source only when the result URL already exists in
  `research.json`. Otherwise the candidate is explicitly unverified.
- `suggest_order()` only proposes candidates that have complete criterion
  scores. It does not invent scores.
- `_validation()` blocks a production plan/render when there is no topic, no
  complete order, no criterion score for every ordered candidate, or no source
  media on disk.
- `generate_plan()` uses a real project media asset as the visual. If none is
  available, segments are marked `requires_user_input`; it never substitutes
  unrelated footage.
- `render()` runs the existing editor/render pipeline, synthesizes narration,
  writes SRT, registers output/caption assets and records QC in render metadata.
  It is currently invoked only through `jobs.start("ranking_render")`, not the
  durable queue. This is a gap for workflow restart safety.
- `render()` does not create a review record. Approval remains in the canonical
  review store and must be requested separately.

### Editor and render

`EditorService` owns `edit.json` and projects canonical reviews into its review
block. `render_edl()` and `render_segments()` are the actual render entry points.
`RenderService` is the clip renderer; `EditorService.render_segments()` is the
shared segment renderer used by ranking production. Neither introduces a second
rendering engine, and neither should be rewritten by workflow automation.

`EditorService.render_segments` writes render metadata via
`RenderService._write_meta` (through the render service) and registers assets at
the ranking layer. QC inspection exists at both clip and ranking levels.

### Assets

`AssetsService` owns `assets.json`, resolves owned roots and registers/moves
outputs. `render()` and ranking registration already add generated outputs and
captions. Workflow code must read/record the registered asset ids but must not
invent a second asset registry or duplicate files.

### Review

`ReviewService` is the canonical review authority:
`projects/<id>/reviews.json`. Statuses are `pending`, `approved`, `rejected`,
`needs_revision`. Decisions append revision history and support
`expected_revision` conflict detection. `pending` is a real recorded decision,
which provides the workflow's gate creation without creating another approval
authority.

`publish_service.review_status()` reads this store. For editor renders the
project record governs; for clip/ranking renders the `clip:<render_id>` record
governs.

### Publishing

`publication_service` owns the only publication ledger. `publish_service`
validates metadata, the canonical approval, the render file and OAuth status,
then creates a ledger record and runs `youtube_publish` through
`JobsService.start()`. Retries reconcile an uncertain YouTube session before
re-uploading; a record with a video id is never blindly uploaded again.

Important actual behavior:

- `start_publication()` refuses a missing OAuth client or disconnected channel
  with `YT_NOT_CONFIGURED` / `YT_NOT_CONNECTED`.
- It refuses unapproved output unless an explicit `confirm_unapproved=True` is
  passed. A workflow must not set that flag by default.
- The upload job returns before YouTube processing is necessarily complete;
  `poll_publication()` reconciles processing and only then marks `PUBLISHED` or
  `SCHEDULED`.
- The ledger has `origin`, project and render ids but no workflow id. Workflow
  association needs a small, backward-compatible ledger field.
- Publication recovery runs at engine start and marks interrupted uploads
  `RETRYING`; it never claims a video that YouTube did not accept.

### Creator Analytics

`CreatorAnalyticsService` reads the publication ledger as its discovery source,
stores history under `<data_root>/analytics/youtube/analytics.json`, and
associates each video by `project_id`, `publication_id` and `render_id`.
`start_sync()` uses the parallel-safe background lane, prevents concurrent
syncs and records auth/quota failures. It is not connected to workflows yet.

Real-account YouTube verification remains BLOCKED because this workspace has no
OAuth client, grant or publication ledger. The workflow layer must represent
that honestly rather than fabricate a completed analytics stage.

## 3. Job and queue model

`JobsService` has two executors:

- one heavy executor (`start`) with a process-wide one-heavy-job guard;
- two background workers (`start_background`) for network-only work, used by
  research and analytics.

`QueueService` is a separate durable SQLite queue with one heavy worker,
project-fair scheduling, pause/resume/cancel/retry, persisted attempts and
crash recovery (`recover_interrupted`). Queueable types currently are
`transcribe`, `discover`, `render`, `edit_render`, `autoproduce`. Ranking render
is absent.

Implications for workflow:

- Research must use `start_background`, not the queue/heavy slot.
- Ranking rendering must be added as a queueable type so a workflow restart can
  recover it and so it cannot bypass the single-heavy-job guard.
- Analytics sync already uses `start_background`.
- Publishing uses the heavy job slot for the upload, which is appropriate for
  its resource/network behavior but means a workflow must wait for it rather
  than independently render.
- A workflow engine must persist stage state and external job ids before/while
  dispatching, and must recover `RUNNING` stages into resumable states at start.

## 4. UI and navigation

`lib/ui/shell.dart` has nine workspace sections built from `kNavSections`.
Pages talk to `AppState`, which calls RPC methods through `EngineGateway`.
Existing pages are dense desktop workspaces with top app bars, cards and
`ListView`s; the new page must follow that visual language rather than add a
new design system. Existing tests tap navigation tooltips and tab labels, so
navigation labels must remain stable.

Current Analytics page already contains a creator dashboard and local workspace
counters. Workflow UI should be a separate section/page, linked from workflow
artifact cards to Projects, Research, Ranking Studio, Review & Approval,
Publishing and Analytics.

## 5. Gaps the workflow layer must fill

1. No workflow record/template store, execution state machine or stage history.
2. No durable workflow worker; a crash currently loses any in-memory chain.
3. Ranking render is not queueable and therefore not restart-recoverable.
4. Research search results are not automatically registered as sources.
5. No association from a publication record to a workflow.
6. No generic way to wait for a background/queue/heavy job and recover it.
7. No UI for workflow overview, template editing, execution monitoring or
   artifact inspection.
8. No mechanism to pause/resume a workflow while a stage is in flight.
9. No auth-required pause semantics for a workflow publishing stage.
10. No tests for stage dependency ordering, duplicate execution, restart
    recovery, approval gates or workflow-level analytics association.

## 6. Reuse decisions

- **Authorities preserved:** project service, research store, ranking store,
  asset registry, review store and publication ledger remain the only owners of
  their records. Workflow JSON stores references and stage results, not copies
  of project assets or decisions.
- **Execution:** a dedicated `WorkflowService` will orchestrate, using existing
  `ResearchEngine`, `RankingService`, `EditorService`/`QueueService`,
  `ReviewService`, `publish_service`, `PublicationService` and
  `CreatorAnalyticsService`.
- **Heavy work:** ranking render becomes a queue job; upload remains an
  interactive heavy job and is awaited. Research/analytics use background jobs.
- **Approval:** workflow creates a canonical `pending` review on the rendered
  id and cannot publish until `ReviewService` says `approved`. No override is
  offered in workflow templates.
- **Missing data:** no metrics, evidence, scores or success states are invented.
  An unconfigured YouTube account pauses publication with an auth-required
  action; analytics association is still recorded but the sync is reported
  unavailable.
- **Persistence:** atomic JSON writes under `<data_root>/workflows`, with
  deterministic schema versions and explicit recovery on startup.

## 7. Files likely touched

New:

- `engine/services/workflow_service.py`
- `engine/tests/test_workflow_service.py`
- `lib/models/workflow_models.dart`
- `lib/ui/pages/workflows_page.dart`
- `test/workflow_page_test.dart`
- `docs/WORKFLOW_AUTOMATION_AUDIT.md` (this file)
- `docs/MILESTONE_F_FINAL_REPORT.md`

Modified:

- `engine/engine.py` — service construction, workers, RPCs, runner factory.
- `engine/services/queue_service.py` — `ranking_render` queue type/category.
- `engine/services/publication_service.py` — optional workflow id linkage.
- `engine/services/publish_service.py` — pass workflow id through publication
  creation.
- `lib/state/app_state.dart` — workflow state and actions.
- `lib/ui/shell.dart` — Workflow Automation navigation.
- Flutter tests and packaged GUI verifier.
