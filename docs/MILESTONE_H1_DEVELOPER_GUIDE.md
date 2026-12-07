# NoClip — Developer & Maintainer Guide (H.1)

This guide explains how NoClip fits together so you can maintain it. Read it
with `docs/ARCHITECTURE.md` and `docs/ENGINE_PROTOCOL.md` open.

## 1. The mental model

NoClip is **two processes and one folder**:

```text
NoClip.exe (Flutter/Dart UI)
      │  spawns, writes JSON lines to stdin, reads JSON lines from stdout
      ▼
python engine/engine.py  (local processing, no cloud AI)
      │
      ▼
the workspace folder: projects/ sources/ output/ queue/ models/ ...
```

- The UI never edits media. It asks the engine to do work and displays the
  result.
- The engine owns every file format and every safety rule.
- One heavy job runs at a time (transcription, discovery, render, edit render)
  because the target machine has ~4 GB VRAM.
- Every long path has a real failure state; where a value is unknown, the UI
  says "unknown/n/a" rather than inventing a number.
- The UI is a **guided workbench**, not a feature directory. The primary rail
  is Dashboard; Projects & Videos; Create Clips; Review & Edit; Publish;
  Analytics; Settings. Research, Ranking Studio, Workflows and Autonomous
  Creator live behind one **Advanced & Experimental** boundary.

### 1.1 Shell and page navigation

**Where:** `lib/ui/shell.dart`, `lib/ui/pages/dashboard_page.dart`.

`kNavSections` is the single navigation definition. A section has one or more
`NavPage`s; multi-page sections render a tab strip. `_goTo(section, tab)` is
the callback pages use, so a rename is one edit. The Advanced section wraps its
real pages in `_AdvancedPageBody`: that adds an explanatory banner, not a second
permission system or a separate page implementation.

On a first run with no projects or publications, the Dashboard shows a
**Start here** card. Its **Choose a video** button calls the same `_goTo` path as
the normal Create Clips action. It creates no project and starts no work by
itself.

**Test:** `test/widget_test.dart` asserts the seven primary labels, the advanced
label, every tab, the boundary banner and the first-run card.

## 2. Startup and process control

**Purpose:** open the window immediately, start the engine, recover from
engine crashes.

**Where:** `lib/main.dart`, `lib/app.dart`, `lib/engine/engine_gateway.dart`,
`lib/engine/engine_transport.dart`, `lib/engine/launch.dart`,
`engine/engine.py`.

**How it works:**

1. `main()` initializes Flutter and MediaKit, creates `EngineLaunchResolver`
   and `RpcEngineGateway`, then `AppState`, then `runApp(AiClipperApp(...))`.
2. `AiClipperApp.initState` calls `AppState.initialize()` after the first
   frame.
3. `RpcEngineGateway.start()` spawns the engine, waits up to 20 s for the
   `engine.ready` event, then marks the gateway running.
4. `_onProcessExit` restarts the engine with exponential backoff
   (0.5 s → 8 s, 5 attempts); `AppState._reloadAfterRestart` re-fetches state.
5. `AppState.call(...)` / `AppState.rpc(...)` is the only place UI code should
   talk to the engine.

**Data:** engine spawn spec, `engine.ready`, `job.update`, workspace paths,
settings before the engine exists (`python_path`).

**Test:** `test/engine_gateway_test.dart`, `test/engine_transport_test.dart`,
`test/launch_test.dart`, `test/protocol_test.dart`; packaged launch check in
`tools/verify_packaged_gui.py`.

**Troubleshoot:** engine red chip → open Settings → Diagnostics; read
`<data_root>/logs/engine.log`; check the Python path in
`settings/settings.json`; `enginectl` has no separate daemon.

## 3. Engine protocol and dispatch

**Purpose:** every UI action is a named JSON-RPC-method call.

**Where:** `engine/rpc.py`, `engine/engine.py::build_dispatcher`,
`lib/engine/protocol.dart`, `docs/ENGINE_PROTOCOL.md`.

**How it works:** `build_dispatcher()` maps method names (for example
`projects.create`, `media.import`, `render.start`, `oneclick.start`,
`reviewhub.decide`) to handler functions. Request/response lines use an `id`;
events (`engine.ready`, `job.update`) have no `id`. Errors carry stable codes
such as `INVALID_PARAMS`, `NOT_FOUND`, `JOB_ALREADY_RUNNING`.

**Consumes/produces:** request params in, result dictionaries out; long jobs
return a `{job}` and stream `job.update`.

**Test:** `engine/tests/test_rpc.py`, `test_protocol_send.py`,
`test_engine_handlers.py`, `test_workspace_handlers.py`.

**Troubleshoot:** `METHOD_NOT_FOUND` means the handler was not registered;
`TIMEOUT` usually means a long handler did not return quickly enough for the
caller (long work should be a job, not a blocking call).

## 4. Projects, media and the workspace

**Purpose:** one project = one source video + everything produced from it.

**Where:** `engine/services/projects_service.py`,
`engine/services/media_service.py`, `engine/services/storage_service.py`,
`engine/core/paths.py`.

**How it works:** `projects/<id>/project.json` is authoritative. Import copies
the source under `sources/<project_id>/` (originals are never touched) after
ffprobe validation. `safe_join` and `sanitize_filename` prevent path escape.
Deletes go through explicit project/asset services; project delete is
permanent and warns the user.

**Data:** `project.json`, `sources/<id>/`, `assets.json`, `.trash/`.

**Test:** `test_projects.py`, `test_media_service.py`, `test_storage.py`,
`test_paths.py`, `test_assets_service.py`.

**Troubleshoot:** "unreadable project" means `project.json` is missing or
corrupt; a missing folder shows in Projects with a corruption warning rather
than disappearing silently.

## 5. Transcription

**Purpose:** local speech-to-text with word timings.

**Where:** `engine/services/transcription_service.py`.

**How it works:** extracts 16 kHz mono audio, loads faster-whisper
(CTranslate2), transcribes with VAD + word timestamps, unloads. `stt.info`
reports the chosen device and why. CUDA is used only when the cuBLAS 12
runtime actually loads; otherwise CPU int8. Partial transcript flushes every
5 s.

**Data:** `projects/<id>/transcript.json`,
`transcript.partial.json`, `models/stt/`.

**Test:** `test_transcription_service.py`,
`transcription_e2e_test.py`, `test_gap_recovery.py`.

**Troubleshoot:** `stt` diagnostic and the package log show
`cuda_runtime_ok: false`; missing model downloads on first use; missing
faster-whisper reports `STT_UNAVAILABLE`.

## 6. Clip discovery and scoring

**Purpose:** split a transcript at natural boundaries and rank candidates.

**Where:** `engine/services/clips_service.py`,
`engine/services/llm_service.py`.

**How it works:** discovery finds silence gaps, builds candidate spans,
scores with a deterministic weighted heuristic or optional local Qwen3, then
deduplicates overlaps. Manual overrides are stored, never overwriting the
engine score (`score_engine`).

**Data:** `projects/<id>/clips.json`.

**Test:** `test_clips_service.py`, `llm_e2e_test.py`,
`oneclick_e2e_test.py`.

**Troubleshoot:** no candidates → `NO_CANDIDATES`; LLM missing → heuristic
still works and `llm.info` explains the install hint.

## 7. Rendering, reframing, captions, QC

**Purpose:** turn a clip/EDL into a real 1080x1920 video and verify it.

**Where:** `engine/services/render_service.py`,
`engine/services/crop_planner.py`, `engine/services/vision_service.py`,
`engine/services/ffmpeg_service.py`.

**How it works:** resolve the clip server-side by `clip_id`, compute a crop
plan from sampled YuNet faces or image structure, build the FFmpeg filter
chain (crop → scale → ASS captions → drawtext), encode H.264/AAC, then run QC:
resolution, duration, file size, blackdetect, borders, face-edge checks and
caption safe-area measurement. A failed QC keeps the file and records why.

**Data:** `output/<project_id>/r-*.mp4` + `.json`; cache intermediates.

**Test:** `test_render_service.py`, `render_e2e_test.py`,
`face_reframe_e2e_test.py`, `test_reframe_composition.py`,
`test_reframe_quality.py`, `test_vision_content_focus.py`,
`test_framing_modes.py`.

**Troubleshoot:** black frames, "subject cut off", duration drift and missing
captions are separate QC issues; `ffmpeg.check` proves the tool is present;
libass/font problems show a caption issue rather than a silent burn-in.

## 8. Editor (EDL)

**Purpose:** non-destructive trimming and composition.

**Where:** `engine/services/editor_service.py`,
`lib/ui/pages/editor_page.dart`.

**How it works:** the editor edits `projects/<id>/edit.json` — an ordered list
of windows into the source with crop/caption/gain/overlay settings. Apply,
undo and redo are snapshots. Rendering replays each segment through the normal
render pipeline and joins them with the concat demuxer, then runs the same QC.
Any edit resets the review verdict.

**Data:** `edit.json`, `output/<id>/e-*.mp4` + `.json`.

**Test:** `test_editor_service.py`, `editor_e2e_test.py`,
`test_editor_review.py`.

**Troubleshoot:** `EDIT_EMPTY` means no segments; a stale review after an edit
is intentional; overlays need a Windows font file.

## 9. Review and approval

**Purpose:** the one human authority before publishing.

**Where:** `engine/services/review_service.py`,
`lib/ui/pages/video_review_page.dart`, `lib/ui/pages/review_page.dart`.

**How it works:** `projects/<id>/reviews.json` holds one record per
reviewable item with status, reviewer, note, revision and history.
`reviewhub.list` aggregates every render; `reviewhub.decide` records
Approve/Reject/Needs revision and survives restarts. The EDL review and the
Video Review hub are projections of the same store. Five representative
frames come from the existing `media.thumbnail` RPC.

**Data:** `reviews.json`; `hub_reviews.migrated.json` legacy.

**Test:** `test_review_service.py`, `test/ux_pages_test.dart`,
`test/review_frames_test.dart`, packaged approve/reject checks.

**Troubleshoot:** `REVIEW_CONFLICT` means the screen held a stale revision;
an empty reviewer is refused.

## 10. Queue, workflows and autonomy

**Purpose:** durable long work, reusable pipelines, goal-based plans.

**Where:** `engine/services/queue_service.py`,
`engine/services/oneclick_service.py`, `engine/services/workflow_service.py`,
`engine/services/autonomous_service.py`, `engine/services/autopost_service.py`.

**How it works:** `queue/queue.db` (SQLite) stores jobs; one worker dispatches
one job at a time. `oneclick.start` is the primary pipeline and runs inside
that same queue. Workflows compose existing stages. Autonomy creates plans and
stops at the canonical review approval gate. Autopost is off by default in
`safe` mode; full mode requires `confirm_full: true` at the RPC boundary.

**Data:** `queue/queue.db`, `projects/<id>/workflows.json`,
`settings/autopost.json`.

**Test:** `test_queue_service.py`, `test_queue_fairness.py`,
`queue_e2e_test.py`, `test_oneclick_service.py`, `oneclick_e2e_test.py`,
`test_workflow_service.py`, `test_autonomous_service.py`,
`test_autopost_service.py`.

**Troubleshoot:** a paused render restarts its encode on resume (FFmpeg has no
resume point); one failed job never stops the others; `JOB_ALREADY_RUNNING`
means a heavy job is already active.

## 11. Research and Ranking Studio

**Purpose:** evidence-backed sourcing and ranking videos.

**Where:** `engine/services/research_service.py`,
`research_providers.py`, `research_engine.py`, `net_guard.py`,
`ranking_service.py`, `editorial_service.py`.

**How it works:** research stores topics, sources, evidence and reports in
`projects/<id>/research.json`; Wikipedia is live, Exa needs a DPAPI-encrypted
key. Ranking Studio consumes stored research, produces criteria/order/narrative
and a production plan, then renders through the existing editor/render/QC
pipeline. It never invents a candidate or a claim.

**Data:** `research.json`, `rankings.json`, `output/.../e-*.mp4`, SRT sidecar.

**Test:** `test_research_service.py`, `test_research_milestone_c.py`,
`test_ranking_service.py`, `ranking_e2e_test.py`, `editorial_e2e_test.py`,
packaged ranking workflow.

**Troubleshoot:** missing key → provider reported unavailable; unverified
claims stay labelled; missing visual blocks become "required input", not stock
footage.

## 12. Publishing and analytics

**Purpose:** optional distribution and measurement.

**Where:** `engine/services/youtube_service.py`,
`publish_service.py`, `publication_service.py`,
`creator_analytics_service.py`, `secrets_service.py`,
`lib/ui/pages/publishing_page.dart`, `analytics_page.dart`.

**How it works:** the user registers their own Google Desktop OAuth client in
the app; credentials are DPAPI-encrypted. `connected` requires a live token
refresh. Uploads are resumable and cancellable. Publication records live in
the ledger; deleting a project archives the ledger and analytics keeps reading
the archive. YouTube analytics needs `youtube.readonly` +
`yt-analytics.readonly`; without a channel the UI says unavailable.

**Data:** `secrets/`, `published/`, `published/_archive/`,
`analytics/summary.json`.

**Test:** `test_youtube_service.py`, `test_publishing_milestone_b.py`,
`test_publish_ledger_flow.py`, `test_publication_service.py`,
`publishing_e2e_test.py` (localhost doubles), `test_creator_analytics.py`.

**Troubleshoot:** `YT_NOT_CONNECTED` / `YT_NOT_CONFIGURED` are honest states;
a 503 on connect should be reproduced with the local test server before
blaming Google; never log or print the token.

## 13. Packaging and release

**Purpose:** produce a runnable Windows folder with a bundled runtime.

**Where:** `tools/package.ps1`, `tools/verify_package.py`,
`tools/verify_packaged_gui.py`, `tools/framing_modes_check.py`,
`tools/benchmark.py`, `LATEST_APPLICATION/`.

**How it works:** `package.ps1` builds the Flutter release EXE, copies the
engine, a computed Python dependency closure, FFmpeg/FFprobe and a fresh
workspace, writes `VERSION.txt`, and verifies hashes. `verify_package.py`
checks isolation and a real clip; `verify_packaged_gui.py` drives the shipped
window and asserts state.

**Data:** `VERSION.txt`, `runtime/`, `workspace/`.

**Test commands:**

```powershell
powershell -ExecutionPolicy Bypass -File tools/package.ps1 -Clean -Destination LATEST_APPLICATION
python tools/verify_package.py
python tools/verify_packaged_gui.py
python tools/framing_modes_check.py --media two_person,single_person
python tools/benchmark.py
```

The packaged GUI driver now opens sections by stable keys
(`nav-<section>`/`tab-<tab>`), not by old labels. It also checks that the real
foreground window belongs to the NoClip process before saving a screenshot; a
capture of another app is rejected, retried and then fails the gate.

**Troubleshoot:** if the packaged engine cannot start, run `verify_package.py`
first — it uses a hostile PATH to prove the package does not leak into the
developer runtime. If screenshots show another window, fix the foreground step
before treating them as evidence.

## 14. Where to change what

| I want to change… | Start here |
|---|---|
| Navigation or page wiring | `lib/ui/shell.dart` (`kNavSections`, `_goTo`) |
| First-run guidance | `lib/ui/pages/dashboard_page.dart` |
| A screen's behaviour | the matching `lib/ui/pages/*.dart` |
| Engine method list | `engine/engine.py::build_dispatcher` + handler |
| Protocol shape | `docs/ENGINE_PROTOCOL.md`, `engine/rpc.py`, `lib/engine/protocol.dart` |
| A file format | the owning `engine/services/*.py` + its test |
| Safety rule | `engine/core/paths.py`, `engine/services/net_guard.py`, the owning service |
| Packaging | `tools/package.ps1` + `tools/verify_package.py` |
| Product status | `docs/PHASES.md`, `docs/MILESTONE_H1_*.md` |

## 15. Rules learned the hard way

- Never bypass `safe_join` for a user-influenced path.
- Never log, print or commit a token or client secret.
- Long work belongs in a job with `job.update`, not a blocking RPC.
- Pause/cancel is cooperative; runners call `job.check_cancel()`.
- A verdict must describe a specific revision; editing resets it.
- Do not show a zero or an ETA for something that has not been measured.
- Do not weaken a test to make a build pass. Fix the cause.
