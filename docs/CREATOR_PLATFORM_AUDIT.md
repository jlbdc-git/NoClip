# Creator platform integration — architecture audit and roadmap

Date: 2026-11-05. Scope: the whole repository at `C:\Users\John Lloyd\Desktop\NoClip`
and the packaged app in `LATEST_APPLICATION\`. This pass is an audit plus the
first workspace-integration step; it does not replace the clipping engine.

Method: read the source (`lib/`, `engine/`), traced every page to its RPCs, ran
the engine and Flutter suites, and checked the persisted stores on disk. Every
claim below cites a file so it can be re-verified.

---

## 1. What already exists

```
Flutter (lib/)
  ui/shell.dart              rail + one page at a time
  ui/pages/*.dart            16 screens (production, review, publishing, analytics…)
  state/app_state.dart       1,640 lines: every RPC, all UI state
  engine/engine_gateway.dart subprocess lifecycle, request matching, events
  engine/protocol.dart       v1 JSON envelopes, typed RpcError
  models/models.dart         40+ DTOs, tolerant parsing
        │ stdio, one JSON object per line (no ports)
Python engine (engine/)
  engine.py                  1,287 lines, dispatcher, service graph
  rpc.py                     framing + dispatch + ASCII-safe encode
  services/                  27 services (below)
  core/                      paths (traversal-safe), proc, errors, fs
        │
FFmpeg/ffprobe · faster-whisper · OpenCV/YuNet · llama.cpp · workspace on disk
```

Workspace (one tree, `settings.data_root` default = project root):
`projects/<id>/project.json`, `sources/<id>/`, `output/<id>/`, `queue/queue.db`,
`campaigns/campaigns.json`, `published/`, `analytics/`, `secrets/`, `logs/`.

### Services that carry real functionality

| Capability | Service / page | State |
| --- | --- | --- |
| Import, probe, audio | `media_service.py`, `ffmpeg_service.py` | complete |
| Transcription + gap recovery | `transcription_service.py`, `gap_transcriber.py` | complete |
| Clip discovery/editorial score | `clips_service.py`, `editorial_service.py` | complete |
| Reframe, captions, QC, 3 framing modes | `render_service.py`, `crop_planner.py` | complete (verified in the previous phase) |
| Non-destructive EDL editor | `editor_service.py`, `editor_page.dart` | complete |
| Review hub over rendered files | `reviewhub.*` in `engine.py`, `video_review_page.dart` | complete |
| Project-level review + compliance | `editor_service`, `compliance_service`, `review_page.dart` | complete |
| Durable queue, pause/cancel/retry/recovery | `queue_service.py`, `batch_page.dart` | complete |
| Campaigns + licence authorization | `campaign_service.py` | complete |
| YouTube OAuth + DPAPI + resumable upload | `youtube_service.py`, `secrets_service.py` | complete for upload |
| Publish ledger, states, recovery | `publication_service.py` | complete |
| Automatic posting (ships off) | `autopost_service.py` | complete |
| Analytics | `analytics_service.py`, `analytics_page.dart` | **local production metrics only** |
| Diagnostics | `diagnostics_service.py` | complete |

### What does not exist

* **Content research** — no search, fetch, extraction, verification, provenance,
  licence classification, or research document anywhere in `lib/` or `engine/`.
  `Content Research` is a labelled `LockedPage` (phase 11) and stays that way
  until a controlled provider exists.
* **Ranking Studio** — nothing. No topic → candidate → ranking → narrative
  model, no evidence attachment, no ranking edit surface. `Ranking Studio` is a
  labelled `LockedPage` (phase 12) inside Video Studio.
* **YouTube performance metrics** — the OAuth scope is
  `youtube.upload openid email profile` (`secrets_service.py:153`), and
  `youtube_service.py` only calls `videos.list` once per processing probe
  (`:966`). There is no YouTube Analytics API call, no per-video statistics
  fetch, and no channel snapshot. The analytics page never claims otherwise.
* **Scheduled publication and thumbnails** — `_validate_metadata` accepts
  title/description/tags/category/privacy only; there is no `publishAt` and no
  `thumbnails.set` call. Privacy defaults to `private`.

---

## 2. Dependency map

```
                      ┌────────────────────────────┐
                      │        projects/           │
                      │ project.json (identity,    │
                      │ framing, source, notes)    │
                      └─────────────┬──────────────┘
        ┌───────────────┬───────────┼──────────────┬────────────────┐
        ▼               ▼           ▼              ▼                ▼
 sources/<id>/     transcript   clips.json      edit.json      output/<id>/
 (originals)          │            │               │          renders + QC
        │             │            │               │                │
        └── media ────┴── discover ┴── editor ─────┴── render ──────┤
                                                                   │
                                     reviewhub.decide (per render) │
                                     editor review + compliance    │
                                                   │               │
                                                   ▼               ▼
                                          campaigns (licence)  publication ledger
                                                   │               │
                                                   └── publish ────┘
                                                          (YouTube)
```

Rules that must survive new workflows:

* One import path (`media_service.import_media`); a provider plugs in **before**
  it and never writes `sources/` itself.
* One renderer (`render_service`); new workflows produce a plan, not pixels.
* One queue (`queue_service`) for every long operation; job rows carry
  `project_id`, status, progress, attempts, measured work.
* One frame of project identity (`projects_service`); no second database.

---

## 3. Existing vs missing, per requested capability

| # | Capability | Verdict |
| --- | --- | --- |
| 1 | Content research | **Missing** (seam only) |
| 2 | Topic discovery | **Missing** |
| 3 | Source/media management | **Partial** — one imported source per project, global media library, no per-project asset browser or rights metadata per asset |
| 4 | AI-assisted video creation | **Exists** for clipping; **missing** for ranking/other formats |
| 5 | Ranking video production | **Missing** |
| 6 | Editing and rendering | **Exists** (EDL + render + QC + 3 framing modes) |
| 7 | Review and approval | **Exists twice** — render hub and project/EDL review; not one record |
| 8 | YouTube publishing | **Partial** — upload, metadata, privacy, retry, ledger; no scheduling, no thumbnails |
| 9 | Publishing history | **Exists** (`published/` ledger + per-render summary) |
| 10 | Performance analytics | **Missing** (only local production counts) |
| 11 | Content planning/organisation | **Partial** — projects, notes, campaigns; no topics/calendar/plan |

---

## 4. Integration problems found

1. **Flat navigation, production not centred.** 16 rail entries, Dashboard
   twelfth; Review, Project Review, Editor, Batch, Campaigns and Export were
   peers, so no section owned a workflow stage. *Fixed this pass*: nine
   sections; Video Studio, Asset Library, Review & Approval, Publishing and
   Settings own their pages as tabs.
2. **The dashboard did not show the workspace.** It had quick actions, engine
   info, storage, recent projects and a log tail — no processing jobs, no
   review counts, no publish state, no failures, no activity. *Fixed this
   pass*: counts and rows come from `queue.list`, `reviewhub.list`,
   `youtube.status`, `analytics.get` and `projects.list`; nothing is invented.
3. **Two review records.** `reviewhub.decide` writes `projects/hub_reviews.json`
   per render; `review.decide` writes the EDL's own `review`. A render can be
   approved in one and un-reviewed in the other. They are now grouped under one
   section but remain two stores — unification is Milestone A2.
4. **Publishing lives beside campaigns.** A campaign is a licence/metadata
   profile the publish step consumes; they are now tabs of Publishing but the
   publish page does not show the campaign's compliance verdict inline.
5. **Projects own one source.** `project.json` has `source_media` (singular)
   and `notes` (max 2000 chars). Research reports, topics, multiple sources and
   thumbnails have no home; adding them means extending the project document
   with versioned sub-documents, not a second DB.
6. **Job orchestration is global.** `queue.db` is one FIFO with priority and a
   single heavy-job guard; there is no per-project queue, so a project can be
   starved by another project's batch. Restart recovery and retry exist.
7. **No network acquisition layer at all.** Adding research must introduce a
   provider interface, allow-list, timeouts, rate limits, provenance and licence
   classification **before** any fetch call exists in the engine.
8. **Analytics cannot see YouTube.** Any channel metrics require a broader
   scope (read-only analytics) and a stored snapshot keyed by channel + video
   id; showing zeros today would be fabrication, so it does not.

---

## 5. Milestones

Each milestone ends with: engine suite, Flutter suite, `flutter analyze`, a real
workflow run, a fresh packaged build and packaged GUI checks.

### Milestone A — unified workspace (this pass + A2)
Done now: nine-section shell, production pages grouped, dashboard from
persisted state, tests and packaged-acceptance script updated.
A2: one review record (hub + EDL verdict derived from a single store), project
page cross-links to its review/publish/analytics, per-project asset list.

### Milestone B — publishing depth
Thumbnail upload, `publishAt` scheduling where the API allows it, one publish
screen that shows the campaign verdict, and a real private-upload verification
against a test channel (blocked without user credentials; reported honestly).

### Milestone C — Internet research
Provider interface (`search`, `fetch`, `extract`), allow-listed domains,
timeouts, rate limits, per-request provenance, licence classification on every
source, research document under `projects/<id>/research.json`, and a review
step before anything reaches a project.

### Milestone D — Ranking Studio
Topic → candidate list → evidence per position → ordering/narration draft →
user edits → an ordinary edit plan handed to `render_service`. No second
renderer, no invented facts: every position carries its source ids.

### Milestone E — creator analytics
Read-only YouTube Analytics scope, dated snapshots per channel/video, explicit
"unavailable" states, and the local production metrics retained as a separate
section.

### Milestone F — workflow automation
Per-project queues with fair scheduling, cancellation across a project,
retry policies that check the publication ledger before re-uploading, and a
single job definition shared by all workflows.

---

## 6. Limits of this audit

* No real Google credentials were used; YouTube claims are from code and tests,
  not a live channel.
* No research/ranking code exists to audit; their seams are assessed, not
  implemented.
* The packaged GUI acceptance script was updated in this pass and is run
  against the rebuilt package; its result is reported separately, not assumed.
