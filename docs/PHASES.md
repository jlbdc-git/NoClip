# Development Phases

Strategy: inspect → plan → implement one phase → test → run → verify →
clean up → document → only then proceed. No phase starts before the previous
one is verified. No feature is claimed complete until its tests pass and it
works in the running app.

## Phase 1 — Foundation ✅ COMPLETE (verified 2026-10-04)

Flutter Windows app + Python engine + stdio RPC + FFmpeg integration +
workspace/project storage + settings + diagnostics.

Acceptance evidence:
- `python engine/run_tests.py` → 85/85 unit tests
- `python engine/tests/smoke_test.py` → 31/31 (real subprocess, real encode)
- `flutter analyze` → 0 issues
- `flutter test` → 35/35 (unit + widget)
- `flutter build windows` → builds
- Real launch: exe spawns engine, RPC connects, workspace + log created

## Phase 2 — Video + Transcription ✅ COMPLETE (verified 2026-10-05)

Import with validation, media analysis, faster-whisper transcription with
sequential model load/unload, project-scoped transcript storage, transcript
viewer, and the async job foundation.

Delivered:
- Media import via native file picker (file_picker v13) with engine-side
  validation: extension whitelist, ffprobe stream check, duration, size;
  originals copied (default) or linked under `sources/<project_id>/` —
  originals are never modified; dedup naming; remove-to-trash.
- Media analysis: ffprobe JSON → typed models (container, duration, size,
  bitrate, video w/h/codec/fps, audio codec/rate) in UI + library.
- Transcription via faster-whisper 1.2.1 (CTranslate2 4.8.2), strictly
  sequential load → transcribe → unload; device plan int8_float16 (CUDA)
  / int8 (CPU) with a mid-run CPU retry when CUDA fails at load or first
  inference; VAD filter, word timestamps, beam 5.
- 16 kHz mono WAV extraction for the model (FFmpeg, 3600 s timeout).
- Transcript storage: `projects/<id>/transcript.json` (schema v1, atomic
  writes) + 5 s partial flush to `transcript.partial.json` for live progress.
- Transcript viewer: searchable, selectable segments, mm:ss timestamps,
  per-word timing chips coloured by confidence; speaker field reserved
  (null) for the diarisation phase.
- Job foundation: single-active-job rule, cooperative cancel, live
  `job.update` progress events, cancel persists status `cancelled`.
- Project detail page (import, transcription control with model/language
  pickers, live progress) + unlocked Media Library page.

Deferred out of Phase 2 (tracked): model download manager with checksum
verification + license gate (Phase 2 uses faster-whisper's own HF download;
policy + licence verified in docs/MODELS.md), click-to-seek (needs the
Phase 4/5 video player), speaker diarisation, dynamic VRAM-budget
quantisation (fixed int8/int8_float16 plan used), resume-after-interrupt
(cancel restarts from the beginning; true resume moves to the Phase 6
persistent queue).

Acceptance evidence:
- `python engine/run_tests.py` → 112/112 unit tests
- `python engine/tests/smoke_test.py` → 40/40 (real subprocess; synthetic
  lavfi mp4 import/extract/library round-trip)
- `python engine/tests/transcription_e2e_test.py` → real SAPI speech →
  mp4 → import → transcribe (tiny, downloaded from HF) → recognized spoken
  words ("fox", "dog", "transcription"), word timings present,
  device=cpu compute=int8, ≈5× realtime on the dev machine (cuBLAS 12
  runtime DLLs absent → CPU; see docs/MODELS.md)
- `flutter analyze` → 0 issues; `flutter test` → 36/36
- `flutter build windows --debug` → builds; live exe launch spawns engine,
  STT warm-up on main thread logs clean, no errors in engine.log

## Phase 3 — AI Clip Discovery ✅ COMPLETE (verified 2026-10-05)

Delivered:
- Candidate generation from NATURAL conversation boundaries: strong silence
  gaps between transcript segments define topic groups; oversized groups are
  split at their weakest internal gap; undersized spans merge into a
  fitting neighbour. No fixed slicing anywhere (unit-tested).
- Configurable 0–100 scoring: deterministic heuristic with five weighted
  components (hook, pacing, completeness, richness, length_fit) — all
  weights and thresholds configurable per run and validated.
- Optional local LLM scorer: **Qwen/Qwen3-0.6B-GGUF (official Qwen org,
  Apache-2.0, Q8_0, 639,446,688 bytes, sha256 pinned + verified, manifest
  recorded)** via llama-cpp-python 0.3.19 (MIT, prebuilt CPU wheel).
  Combined score = llm_weight × LLM + (1−llm_weight) × heuristic. Strictly
  load → score → unload; imports happen on the engine MAIN thread (same
  Windows stdin-deadlock lesson as Phase 2).
- Explicit "internal ranking — not a virality guarantee" label on every
  document and in the UI.
- Duplicate/overlap filtering with configurable tolerance (0–1), dropped
  candidates retained with the winner they overlapped.
- Candidate browser in the project page's new Clip Finder tab: sortable by
  score, filter out overlapping, per-candidate component chips (AI score
  chip when present), text preview, expandable detail with select toggle,
  0–100 score override (engine score preserved), and notes. Plus a global
  AI Clip Finder page listing every project with transcript/clips status.
- `clips.json` (schema v1) per project, atomic writes + project meta.
- New RPC: `clips.get`, `clips.update`, `llm.info`, `jobs.start type=discover`.
  New setting: `clip_scorer`. Diagnostics: 10th check `llm` (optional
  dependency → warn when absent, never fail).

Deferred (tracked): Top 5/10/20 + threshold pickers operate on the ranked
list in later UI passes (manual selection is fully supported); LLM prompts
are per-candidate (whole-transcript topic analysis lands with Phase 6's
persistent queue when longer runs are cheap).

Acceptance evidence:
- `python engine/run_tests.py` → 131/131 (19 new Phase 3 unit tests incl.
  boundary-generation and dedup properties)
- `python engine/tests/smoke_test.py` → 50/50 (real subprocess: discovery
  job over a synthetic transcript, clips.get, manual override, NOT_FOUND
  before discovery, 10 diagnostics checks)
- `python engine/tests/llm_e2e_test.py` → 17/17 with the REAL model:
  download (62.5 s) → sha256 verified → manifest → llama.cpp load → JSON
  scores from real Qwen3 (e.g. score 95.0, reason "The clip effectively
  communicates a clear, engaging message about habit building") → model
  unloaded; combined scores persisted
- `flutter analyze` → 0 issues; `flutter test` → 37/37; debug build OK;
  live exe launch: engine log shows LLM warm-up, zero errors

## Phase 4 — Automatic Editing ✅ COMPLETE (verified 2026-10-05)

- 9:16 reframe (1080×1920) driven by local **YuNet** face detection
  (opencv/opencv_zoo, MIT, 232,589 B, Git-LFS sha256
  `8f2383e4…d2552fa4`). Frames sampled → face centres tracked →
  interpolated → smoothed (window 3) → reduced to keyframes (drift
  tolerance 0.12) → one animated `crop=W:H:'…'` expression. Modes
  `auto` / `face` / `center`; `center` is the documented fallback when
  OpenCV or the model is unavailable, and the UI says so.
- Burned-in captions from real word timings (≤7 words / ≤38 chars per cue),
  ASS written with clip-relative times, libass burn-in, presets
  `clean` / `bold` / `subtitle`.
- Render pipeline (FFmpeg) with live progress, cooperative cancel, and a QC
  pass that actually probes the output: exact 1080×1920, duration ±10 %,
  file-size sanity and a real `blackdetect` scan. QC failures surface in the
  UI instead of being hidden. Outputs live at
  `output/<project_id>/r-<ts>-<clip_id>.mp4` + `.json` (plan + QC).
- `render.start` takes `clip_id` only and resolves the clip **server-side**
  from the stored discovery document — the UI cannot dictate its own timing.
- New RPC: `vision.info`, `renders.list`, `render.get`, `render.start`.
- Diagnostics grew to **11 checks** (`vision` added).
- New engine files: `services/vision_service.py`, `services/crop_planner.py`,
  `services/render_service.py`, `requirements-vision.txt`. New tests:
  `tests/test_render_service.py`, `tests/render_e2e_test.py`.

### Phase 4 verification (all measured, nothing assumed)

- `python engine/run_tests.py` → **152/152** unit tests
- `python engine/tests/smoke_test.py` → **72/72** checks (real engine
  subprocess, real FFmpeg render, YuNet downloaded + sha256 verified during
  the run, graceful shutdown exit 0)
- `python engine/tests/render_e2e_test.py` → **28/28**: a real 1280×720
  landscape source rendered to a genuine 1080×1920 / 8.00 s / 200-frame MP4
  (independent `ffprobe`), and burned captions proven by a **frame-level
  pixel diff** against a caption-free control render (25,808 differing
  pixels)
- YuNet was confirmed to genuinely detect faces on real images (5 and 13
  faces) — the tracking path is exercised, not just the fallback
- `flutter analyze` → **0 issues**; `flutter test` → **54/54**; debug build
  OK; live exe launch: engine log shows STT/LLM/vision warm-up, **zero RPC
  errors**

### Bugs found and fixed while verifying Phase 4

- **Concurrent RPC writes crashed the engine stdin** (`Bad state:
  StreamSink is bound to a stream`): `AppState` fires several calls at once
  via `Future.wait`, and `Process.stdin` cannot have overlapping flushes.
  Fixed with a serialising writer (`SerializedLineWriter`) + regression
  tests. This made the app usable at all.
- **`engine.ready` race**: the first ready event was treated as a restart,
  so the UI called a still-`starting` engine. The first ready is now ignored.
- **Two pre-existing layout errors** in the Clip Finder tab (unbounded
  `DropdownButtonFormField` in a `Row`, overflowing stats row) and an
  `EmptyState` overflow in short panes.
- **`blackdetect pix_th`**: `pix_th` is a per-pixel luma threshold, not a
  percentage of black; `0.90` flagged every good render as 100 % black.
- **YuNet is Git-LFS backed** — the raw/jsDelivr paths serve a 131-byte
  pointer. Now fetched from the LFS content host and verified against the
  LFS object id (sha256, stronger than the previous git-blob sha1).

## Phase 5 — Editor + Review ✅ COMPLETE (verified 2026-10-05)

- Non-destructive **EDL editor**: `projects/<id>/edit.json` (schema v1,
  atomic write). The source media is never modified — every segment is a
  window into it. Operations are **pure functions** over the segment list,
  so undo/redo is a snapshot stack (50 deep) that cannot restore the wrong
  state, and it survives an engine restart.
- Operations: `add`, `trim`, `split`, `delete`, `move`, `enabled`, `crop`
  (`auto` / `center` / **manual** horizontal position + zoom 1–3×),
  `captions` (preset), `gain` (−40…+20 dB) and `overlay_add` /
  `overlay_remove` (FFmpeg `drawtext`, ≤8 per segment). All validated against
  the real source duration with a 0.5 s minimum segment, so a cut can never
  be unrenderable.
- **Edit render**: `edit.render.start` renders every enabled segment through
  the proven Phase 4 pipeline (crop → scale → ASS captions → `drawtext`
  overlays *above* captions → `volume=<dB>` gain) and joins them with the
  concat demuxer (`-c copy`) into
  `output/<project_id>/e-<ts>.mp4` + `.json`. The joined file gets its own QC
  pass (exact 1080×1920, duration vs. the enabled sum, `blackdetect`).
- **Review**: rendered file + QC, a **real preview frame** extracted by
  FFmpeg from the render (`media.thumbnail`, workspace-only paths), the cut,
  the transcript and the review history. `review.decide` records
  approved / rejected / sent_back with a required reviewer + note.
- **Honesty rules**: any edit/undo/redo resets the verdict to *not reviewed*
  (it described a different cut), and compliance is reported as
  `not_evaluated` with explicit `render_blockers` — an approved cut still
  **cannot** be published until Phase 7 exists.
- New RPC: `edit.get`, `edit.apply`, `edit.undo`, `edit.redo`,
  `edit.render.start`, `review.get`, `review.decide`, `media.thumbnail`.
- New engine files: `services/editor_service.py`. New tests:
  `tests/test_editor_service.py`, `tests/test_editor_review.py`,
  `tests/editor_e2e_test.py`.

### Phase 5 verification (all measured, nothing assumed)

- `python engine/run_tests.py` → **217/217** unit tests
- `python engine/tests/smoke_test.py` → **100/100** checks (real engine
  subprocess; the joined edit render is produced, QC-verified and listed
  with `origin: editor`)
- `python engine/tests/editor_e2e_test.py` → **26/26**: a real EDL
  (add → split → disable → manual crop → overlay → −12 dB gain) rendered and
  joined into a genuine 5.02 s 1080×1920 / 1-audio-stream MP4 (independent
  `ffprobe`), a real JPEG preview frame extracted, and a **control render**
  proving the effects are real: **35,253 differing pixels confined to rows
  168–245** (the overlay band) and **−12.02 dB** of measured audio RMS. The
  EDL, the review verdict and the undo stack are then reloaded by a **new
  engine process**, unchanged.
- `flutter analyze` → **0 issues**; `flutter test` → **76/76**; debug build
  OK; live exe launch: engine starts clean with no RPC errors

### Bugs found and fixed while verifying Phase 5

- **Undo was impossible**: `apply()` pushed the history entry onto the
  *snapshot* instead of the EDL being saved, so nothing was ever undoable
  (caught by the new unit test). Also, `apply()` never reset the review
  verdict — an approved cut could be edited and still look approved.
- **`op_split` produced a zero-length tail**: the tail was copied *after* the
  head had been truncated, so the second half inherited the shortened end.
- **`reframe=manual` was unreachable**: `manual_crop_expression` was written
  and used, but `"manual"` was missing from `REFRAME_MODES` (rejected with
  `INVALID_PARAMS`) and the function was never imported into
  `render_service.py` (`NameError` at render time). Both only surfaced when
  a *real* editor render ran — exactly what the E2E test exists for. Now
  covered by fast unit tests too.
- **FFmpeg `drawtext` needs an explicit `fontfile`**: fontconfig is not
  present on the dev machine and FFmpeg segfaults without one; overlays now
  resolve a font from the Windows font directory and refuse silently rather
  than crashing the encode.

## Phase 6 — Batch Processing ✅ COMPLETE (verified 2026-10-05)

Delivered:
- **Persistent queue (SQLite)** at `<data_root>/queue/queue.db` (WAL mode).
  Every queued job — status, params, result, attempts, measured work time and
  measured media time — survives the engine stopping. A job interrupted by a
  crash or restart is re-queued from the start (`recover_interrupted()`)
  with its attempt count and work time intact rather than being lost or
  silently marked done.
- **One worker, deliberately.** 4 GB of VRAM and a CPU-only Whisper cannot
  run two heavy jobs at once, so the queue dispatches strictly one unit of
  work and refuses to start a second (`JOB_ALREADY_RUNNING`) while an
  interactive job owns the machine. The batch queue and the interactive
  render/transcribe paths share the slot in both directions.
- **Full control surface**: `queue.pause` (per job, cooperative at the next
  checkpoint), `queue.resume`, `queue.cancel`, `queue.retry`,
  `queue.reorder` (position among pending jobs), `queue.set_paused` (whole
  queue), `queue.clear` (finished jobs only) and `queue.enqueue` (single or
  batch). Pause state and every job row persist; the queue-wide pause flag
  survives a restart.
- **Isolation**: a job that cannot be resolved (deleted clip, missing
  transcript) or that crashes fails *alone* with its real error code; the
  worker always moves on.
- **Measured throughput only.** Each job stores `work_s` (wall-clock time it
  actually ran) and `media_s` (source seconds it actually processed), so
  `speed_x = media_s / work_s` is a measurement. It is `null` — and the UI
  says "not measured yet" with no ETA — until a job has really finished some
  media. `queue.stats` adds the machine panel (CPU, RAM, GPU/VRAM, storage).
- Queueable types are the production ones: `transcribe`, `discover`,
  `render`, `edit_render`. Resolution happens at dispatch, server-side.
- Flutter: new **Batch processing** page (nav item unlocked), queue DTOs,
  state methods and the `queue.update` event.

Acceptance evidence:
- `python engine/run_tests.py` → 267/267 (38 new Phase 6 unit tests covering
  dispatch order, pause/resume/cancel/retry/reorder, failure isolation,
  measured-speed rules, ETA, clear, restart recovery, busy arbitration and
  hostile protocol payloads that must never strand a caller)
- `python engine/tests/smoke_test.py` → 132/132 over a real engine
  subprocess, including two real queued renders, an engine restart with work
  still queued, and measured throughput (**6.28x realtime**)
- `python engine/tests/queue_e2e_test.py` → 49/49 with real FFmpeg renders:
  a 21.8 s multi-segment edit render **paused mid-encode** (FFmpeg killed,
  no output written), resumed into a real 1080x1920 joined MP4 verified by
  `ffprobe` (21.89 s), a queued job cancelled before it started then
  **retried into a real render**, pending jobs reordered with the run order
  observed to change, a job for a deleted clip failing alone while the others
  finished, and a **restart** reloading 8 jobs from SQLite unchanged before
  the reloaded queue rendered for real (**3.47x realtime** over 5 jobs)
- `flutter analyze` → 0 issues; `flutter test` → 95/95; debug build OK
- No fake functionality: every number on the Batch page comes from a real
  measurement, and unknown values are rendered as unknown.

Real Phase 6 bugs found and fixed:
- **The terminal status was published before the measured work time**, so a
  client that saw `completed` saw `work_s = 0` and no speed. The terminal
  state is now recorded once, after the timing is on the job, and emitted a
  single time with the measurements attached.
- **`edit_render` queue jobs measured 0 media seconds** — `get_edl()` returns
  the stored EDL, and `total_duration_s` only exists in the *public view*, so
  throughput was silently unavailable for edit renders. The queue runner now
  sums the enabled segments with the editor's own `segment_duration`. Found
  only by the real E2E (a unit test with a fake runner would have passed).
- **The queue's SQLite handle leaked**, which on Windows made temp workspaces
  undeletable (21 test errors). `EngineContext.close()` now closes it and the
  engine's shutdown path calls it.
- `work_s` was rounded to 2 decimals, so a sub-10 ms job reported `0.0 s`
  and no speed; it is now reported to milliseconds.
- **A model can emit a lone surrogate, and it silently hung the whole app.**
  `llm_e2e` found it: a Qwen3 token split a multi-byte character and the
  tokeniser returned a lone surrogate in the hook text. `json.dumps(
  ensure_ascii=False)` kept it, writing the line to stdout raised
  `UnicodeEncodeError`, and the exception died inside the RPC worker thread —
  the executor swallowed it, so the client waited forever for a reply it was
  never going to get (`ping` answered in 0.0 s while `jobs.get` never
  answered at all). Fixed at three levels so no single bug can hang the pipe:
  `rpc.encode_message` is ASCII-only by design, `EngineContext.send()` falls
  back to an `ascii_safe_line()` on a failed write instead of raising, and
  `llm_service` runs untrusted model text through `sanitize_text()` before it
  is stored or emitted.

## Phase 7 — Campaigns + Compliance ✅ COMPLETE (verified 2026-10-06)

- Campaign profiles (platform, durations, hashtags, disclosures, branding…)
- Compliance engine → PASSED / WARNING / FAILED / HUMAN REVIEW REQUIRED
- Content authorization tracking (OWN / LICENSED / AUTHORIZED / UNKNOWN) with
  warnings before publishing UNKNOWN
- Manual overrides recorded with author + timestamp

What was built (all REAL — real files, real FFmpeg encodes, real JSON-RPC):
- **Campaign profiles** (`engine/services/campaign_service.py`, campaigns.json
  schema v1, atomic writes, threading.Lock): name, platform (tiktok,
  youtube_shorts, instagram_reels, facebook_reels, x, linkedin, generic),
  target durations (1–600 s), hashtags (validated `#name`), disclosure text,
  branding (handle), `captions_required`, authorization (own / licensed /
  authorized / unknown), notes. Attach/detach maintains BOTH sides
  (campaign.project_ids AND project.campaign_id); re-attaching moves the
  project; delete detaches cleanly.
- **Compliance engine** (`engine/services/compliance_service.py`): renders the
  real verdict from per-project checks — render_present, render_qc, resolution
  (campaign/default 1080x1920), duration (campaign targets ±2.0 s tolerance
  with pass/warn/fail ladder and platform duration limits), captions,
  branding (campaign handle present in render overlays), disclosure (standing
  warning that platform disclosure happens at publish time, not in the file),
  authorization (unknown → human_review_required), human_review (Phase 5
  approval). **Verdicts are severity-ordered:** `("passed", "warning",
  "human_review_required", "failed")` — the overall verdict is the most
  severe check status, so one FAIL can never hide behind a WARNING.
- **Manual overrides**: `allow_publish` / `block_publish` require author +
  reason, are stored beside the verdict with `machine_verdict`, accumulate in
  `override_history`, survive re-evaluation, and drive `publish_ready`.
  UNKNOWN authorization cannot be overridden by machine logic — it stays at
  HUMAN_REVIEW_REQUIRED until a human records an allow override.
- **RPC**: `campaign.list/get/create/update/delete/attach/detach` and
  `compliance.get/run/override` (10 new methods, 63 total).
- **Flutter UI**: Campaigns page (list, create/edit sheet, attach/detach,
  delete) unlocked in the shell; Review page compliance panel shows the real
  verdict, every check, publish_ready, and the current override, with run-now
  and override actions. `review.get` merges the stored compliance verdict so
  the review list stays honest.

Real Phase 7 bugs found and fixed:
- **Severity ordering**: the first implementation took the verdict from the
  LAST check, so a FAIL after PASSes reported `passed`. VERDICTS is now a
  severity-ordered tuple and the verdict is the max severity.
- **Same-second campaign ordering took three attempts**. The original id
  generator formatted `time.monotonic() % 1` without `int()` (variable-width
  ids); a later `_now_iso` mixed that same monotonic fraction into a
  wall-clock timestamp — none of it actually fixed list ordering, and one
  session even documented the broken pattern as a design decision. Root
  cause, only found by measurement: this machine's clock advances in ~0.5 ms
  quanta (50k `datetime.now()` calls → 41 distinct values), so back-to-back
  creates get IDENTICAL `created_at` and no timestamp format can ever sort
  them. `list_campaigns` now tie-breaks equal timestamps by store position
  (campaigns.json is append-only, later position = later create), and a
  regression test forces identical stamps via mocked `time.strftime` to pin
  newest-first order regardless of clock behavior.
- **`render_service.list_renders()` returns summaries that strip
  `plan.overlays`** — compliance read overlays from the wrong API and always
  failed branding; it now uses `render.get` for full metadata. Found only
  because tests encode REAL libx264 renders.

Verification (explicit exit codes):
- `cd engine && python -m unittest tests.test_campaign_service` → exit 0,
  29 tests OK (one added post-completion: the identical-timestamp ordering
  regression, which failed red twice in this session — against the original
  code and again against a clock-format-only fix — before the tie-breaker
  landed)
- `cd engine && python -m unittest tests.test_compliance_service` → exit 0,
  23 tests OK (real libx264 encodes; no fake render objects)
- `cd engine && python -u tests/compliance_e2e_test.py` → exit 0, 22 checks
  passed (spawns the REAL engine, drives campaign → attach → evaluate →
  override → publish_ready end to end)
- `cd engine && python -u engine/tests/smoke_test.py` → exit 0, 139 checks
  (12 new Phase 7 checks)
- `python engine/run_tests.py` → **exit 0, 319 tests OK** (was 267)
- `flutter analyze` → 0 issues; `flutter test` → 103/103 (8 new Phase 7 UI
  tests, including the override dialog paths); `flutter build windows
  --debug` → OK
- No fake functionality: compliance verdicts come from REAL encoded renders,
  overrides require a real author+reason, and the UI shows `not_evaluated`
  until a check has actually run.

## Phase 8 — YouTube ✅ COMPLETE (verified 2026-10-07)

Official YouTube Data API v3 uploads over OAuth 2.0. The grant lives only
on this machine, Windows-DPAPI encrypted; `connected` is claimed only
after a real token refresh succeeds.

Delivered:
- **SecretsService** (`engine/services/secrets_service.py`): DPAPI-only
  secret store under `<data_root>/secrets/yt_oauth.{blob,json}`; envelope
  `DP-API-v1|<CryptProtectData blob>` (CurrentUser scope, verified with
  round-trip + tamper-refusal tests; pywin32 not required — ctypes
  crypt32). Honest statuses `none | stale | unknown | connected`:
  scope mismatch → `stale`, unreadable blob → refused secret errors,
  and `status()` NEVER reports `connected` without a live refresher that
  actually refreshes the access token.
- **YoutubeService** (`engine/services/youtube_service.py`): loopback
  OAuth connect flow (random port 1024-65535, server-verified `state`
  parameter, consent URL on the stderr automation channel, Google OAuth
  token exchange, account email captured non-fatally); access-token
  refresh; honest `youtube.status`; **resumable chunked uploads**
  (2 MiB chunks, retry-backoff 2/5/15 s on 500/502/503/504, resume
  offset always taken from the SERVER's `308 Range` response, session
  expiry detected via `bytes */<size>` probe → clear error);
  cooperative cancel during any chunk wait; metadata validation
  (title required, `privacyStatus` vocabulary with private default,
  ≤30 tags ×100 chars ≤1500 total, numeric categoryId,
  selfDeclaredMadeForKids); processing poll reports
  `processed/failed/processing/timeout` honestly (timeout never claims
  success).
- **Engine RPC**: `youtube.status`, `youtube.connect.start` (validated
  port), `youtube.disconnect` (idempotent, deletes blob + meta),
  `youtube.poll`, and `publish.start` (project + EXISTING completed
  render required, engine must be `connected` else `YT_NOT_CONNECTED`,
  single-machine machine-free check, runs as job type
  `youtube_publish` with live progress + cancel).
- Runtime endpoint overrides (`NCLIP_TEST_YT_TOKEN_URL/_UPLOAD_URL/
  _VIDEO_URL/_USERINFO_URL`) exist ONLY so the test suite runs the real
  upload service against a localhost server; production defaults are
  Google's endpoints.
- **Flutter UI** (`lib/ui/pages/publishing_page.dart`, rail entry
  unlocked): connection card driven by the engine's honest status
  (`unknown` shows "token not verified" and the engine refuses
  publish), render picker listing COMPLETED renders newest-first,
  upload metadata dialog (title required before Publish enables,
  private default, tags/category/kids), publish queue with live
  progress + cancel for `youtube_publish` jobs.

Verification (explicit exit codes):
- `python engine/run_tests.py` → **exit 0, 347 tests OK** (was 319; 12
  secrets + 13 upload-service + 3 handler tests added)
- `python engine/tests/smoke_test.py` → exit 0, **144/144** (5 new
  Phase 8 checks)
- `python engine/tests/publishing_e2e_test.py` → exit 0, **12/12**
  checks: spawns the REAL engine subprocess and drives the full loop —
  connect (real loopback server acting as the browser, state-verified),
  token exchange, connected status, publish.start NOT_FOUND for unknown
  render, disconnect removes the grant — against a localhost test
  server via the endpoint overrides.
- `flutter analyze` → 0 issues; `flutter test` → **107/107** (4 new
  Phase 8 UI tests: not-connected empty state, connect call, connected
  picker/queue/disconnect, metadata→publish.start params);
  `flutter build windows --debug` → OK.
- No fake functionality: the gate refuses uploads without a verified
  grant, timeouts are reported as timeouts, and all network calls hit
  Google's real endpoints (or the test doubles behind the override env
  vars), never a simulated success.

## Phase 9 — Automatic Posting ✅ COMPLETE (verified 2026-10-09)

- Automatic Posting toggle defaulting to **OFF** ✅ (ships `enabled: false`,
  `mode: safe`; the engine refuses to enable itself — only an explicit RPC
  from the UI flips it)
- Modes: Safe (default) / Semi-Automatic (recommended) / Full Automation
  (explicit confirmation dialog) ✅ (`safe` never publishes in any state;
  `semi` publishes one candidate only after a per-batch human
  `autopost.confirm`; `full` requires `confirm_full: true` — the RPC itself
  refuses `mode: full` without it, server-side enforcement of the dialog)
- Safety interlocks: no auto-posting past failed compliance, missing
  approval, unknown authorization, failed QC, invalid metadata ✅ (every
  candidate is checked against the REAL Phase 7 `publish_ready` verdict,
  the real refresh-backed YouTube status, render presence on disk, the
  Phase 8 metadata validator, and the machine's busy state)
- Limits: max posts/day, min interval, retry caps ✅ (enforced from recorded
  history: 3/day, 60 min, 2 retries per candidate by default — all
  configurable and validated 0-100 / 0-1440 / 0-10)

What was built (all REAL — real files, real interlock evaluation, real RPC):
- **AutopostService** (`engine/services/autopost_service.py`): owns
  `settings/autopost.json` (schema v1, atomic writes, thread-safe).
  Enrollment per project (render_id + publish metadata), config with
  validated limits, an append-only history with epoch timestamps that
  drives every limit, and an honest evaluate/run split: `evaluate()` is
  read-only, `run()` publishes only what the mode allows.
- **One upload implementation**: a confirmed/published candidate goes
  through the same `jobs.start` + `YoutubeService.publish` runner the
  manual path uses — auto-posting adds a decision layer, not a second
  upload stack. Blocked candidates record WHY (stable machine codes) and
  are never retried past the cap.
- **RPC**: `autopost.status/configure/enroll/unenroll/run/confirm`
  (6 new methods, 69 total).
- **Flutter UI**: an Automatic posting card on the Publishing page —
  OFF-by-default switch, safe/semi/full segmented control, the full-mode
  confirmation dialog, editable limits, a "Run pass" button, and per-
  candidate rows showing the real blockers ("Compliance not publish-ready",
  "YouTube not connected", …) with Confirm buttons in semi mode.

Real Phase 9 decisions worth remembering:
- **Full mode is confirmed on the SERVER, not just in the dialog.** The UI
  shows a confirmation dialog, but the engine rejects
  `{mode: full}` without `confirm_full: true` and refuses to enable an
  unconfirmed full mode — a stray partial update cannot arm the feature.
- **Confirmation in semi mode lifts exactly one gate.**
  `autopost.confirm` re-checks connection, render, metadata and compliance
  at publish time; only the human-in-the-loop gate is satisfied by the
  human's click.
- **Limits come from history, not from a counter in memory**: every
  publish start is appended to the history with an epoch timestamp, so the
  limits survive an engine restart and cannot be reset by a crash.

Verification (explicit exit codes):
- `python engine/run_tests.py` → **exit 0, 379 tests OK** (was 347; 26 new
  autopost service tests + 6 handler tests)
- `python engine/tests/smoke_test.py` → exit 0, **152/152** (8 new Phase 9
  checks over a real engine subprocess: ships off, full-mode refusal,
  configure round-trip, enroll, run-never-publishes-when-blocked,
  confirm-refused-without-grant, unenroll, switch-back-off)
- `flutter analyze` → 0 issues; `flutter test` → **112/112** (5 new Phase 9
  UI tests); `flutter build windows --debug` → OK.
- No fake functionality: candidates are evaluated against the real stored
  compliance verdict and the real DPAPI-backed YouTube status; the smoke
  test proves the wire refuses an unconfirmed full mode.

## Phase 10 — Analytics + Hardening ✅ COMPLETE (verified 2026-10-16)

- Local analytics (JSON): processing, rendering, publishing, storage —
  engine-side `analytics_service.py` (fresh compute on every call, material-
  change snapshot) + Flutter Analytics page, unlocked in the nav shell
- Benchmark suite, dependency audit, permission review, cleanup, full smoke
  test, final delivery report

Acceptance evidence:
- `python engine/run_tests.py` → 389/389 unit tests (incl. analytics)
- `python engine/tests/smoke_test.py` → 157/157 (incl. analytics.get wiring)
- `flutter analyze` → 0 issues; `flutter test` → 116/116 (incl. Phase 10 page tests)
- `python engine/tests/benchmark.py` → real boot/RPC/queue/analytics/FFmpeg numbers

---

## Phase 11 — Productization & hardening pass ✅ COMPLETE (verified 2026-10-21)

Reliability first: the three "expected" smoke failures were real bugs, and
every fix landed with the check that pins it.

- **QC rejected correctly framed faceless renders.** `subject_visibility`
treated any track as a face track, so the documented content-framing
  fallback failed QC. Gated on `reframe_mode == "face"` → render E2E 34/34.
- **Output ran past the edit.** Word-snapping extended keep-windows beyond
  the clip end (joined edits came out 5.50s for 5.00s requested). Added a
  bounded ≤0.35s word-boundary shift and strict bounds for timeline edits
  (`exact_clip_bounds`) → editor E2E 26/26 at 4.95s for 5.00s.
- **Zero clips from a valid transcript.** A transcript without punctuation
  became one giant "sentence" that could never pass the quality gate, so
  one-click returned nothing (smoke + queue E2E failed). Sentence units now
  also break on transcript-segment changes, real pauses and an 18s ceiling,
  with pause-based terminal marking → smoke 157/157, queue 49/49.
- **Controls that did nothing.** The editor offered `karaoke`/`pop` which
  the engine rendered as `clean`. Both implemented for real; `render.start`
  and the editor captions op reject unknown presets. UI dropdowns list only
  presets the engine knows. QC-failed clips no longer show a green check.

New capability:

- **Transcript cache** — content fingerprint (size + head/middle/tail
  digest) + model + language, under `cache/transcripts/`; model/language
  changes invalidate it (unit-tested). Measured in the one-click E2E:
  **1.67x realtime** first run, **3.25x** on a reprocess of the same file.
- **Audio treatment** — `audio_mode` `original | clean | enhanced`
  (80 Hz highpass, optional FFT noise reduction, `loudnorm` to −14 LUFS,
  manual gain applied after). Measured **−14.0 LUFS** by EBU R128.
- **Captions** — `minimal`, `podcast`, `high_contrast`, `pop`, `karaoke`
  (per-word highlight from real word timings).
- **Review** — real rendered frames as clip thumbnails; honest status
  icons.

Acceptance evidence (all at final state):

- `python engine/run_tests.py` → **441/441 unit tests**
- `python engine/tests/smoke_test.py` → **157/157**
- `render_e2e_test.py` → **34/34**, `editor` → 26/26, `editorial` → 65/65,
  `queue` → 49/49, `transcription` → 15/15, `compliance` → 22/22,
  `publishing` → 12/12, `full_chain` → 26/26, `llm` → 17/17
- `face_reframe_e2e_test.py` → **18/18** (real moving face: crop keyframes
  96→836 inside source bounds, 0 clipped faces, subject re-detected
  independently at both ends of the output)
- `oneclick_e2e_test.py` → **27/27** (real SAPI speech → transcribe →
  discovery → 9:16 render + QC → review hub → approve → second video, with
  video A intact)
- `flutter analyze` → 0 issues; `flutter test` → **123/123**;
  `flutter build windows` → OK.

Known gaps after this pass: no speaker diarization (`speaker: None`), so
speaker-aware cuts and per-speaker caption colours have no data yet; CUDA
runtime is missing on the dev machine (CPU transcription);
publishing is verified against local test servers only.

---

## Milestone A2 — Unified creator workspace ✅ COMPLETE (verified 2026-11-06)

One project-centric foundation, no second clipping engine and no new module.

- **Review authority.** `projects/<id>/reviews.json` is now the only decision
  store (records keyed `project:<id>` / `clip:<render_id>`, four statuses,
  reviewer, note, timestamp, revision, history). The EDL block, Video Review
  and compliance read it; `expected_revision` turns a stale window into
  `REVIEW_CONFLICT`. A joined edit render decides the project record (it *is*
  the cut); standalone clips never inherit the project verdict. Legacy
  `hub_reviews.json` and old EDL verdicts migrate idempotently; the legacy
  file is renamed `hub_reviews.migrated.json`, unplaceable rows go to
  `projects/review_orphans.json`.
- **Asset registry.** `projects/<id>/assets.json` records id, type, origin,
  filename, workspace-relative path, size, status and relationships. Reconcile
  reads the disk, dedupes by real path, flags vanished files `missing`, never
  copies files, and refuses cross-project references and deletion of protected
  stores.
- **Research model.** `projects/<id>/research.json` carries topics, notes,
  sources, evidence, ideas and narratives — empty by default, no provider and
  no fabricated rows.
- **Queue.** Additive `category` column, project-aware `queue.list` /
  `queue.history` / `queue.stats`, round-robin fairness across projects inside
  the existing single-worker guard, unchanged cancel/retry semantics.
- **UI.** Assets and Research tabs on the project, a per-project overview
  card on the dashboard (engine-computed counts), `needs_revision` in Video
  Review.

Acceptance evidence (final state):

- `python engine/run_tests.py` → **665/665**
- `flutter analyze` → 0 issues; `flutter test` → **143/143**
- Real-data migration dry run on copies of the actual workspace
  (`tools/check_migration.py`) → 20/20 decisions migrated (13 rejected,
  7 approved), 0 orphans; second run migrated 0; 96 assets stable and 0
  missing across both runs
- `python tools/verify_package.py` → **38/38**
- Packaged GUI acceptance → **61/61**, including a decision made before a
  restart still present afterwards and the Assets/Research tabs listing the
  run's real files

Not built here by design: Internet Research providers, Ranking Studio, any
new visual language, and parallel heavy rendering.

---

## Milestone B — YouTube publishing integration ✅ COMPLETE (verified 2026-11-07, sandbox)

Publishing became one durable, project-linked pipeline instead of a UI that
could only start an upload.

- **Metadata** — title/description (no angle brackets), ≤30 tags within the
  Data API's 500-character total, required category (visible preselection),
  privacy, made-for-kids, BCP-47 language, and `publishAt` (RFC 3339 with an
  offset, forced private, past times refused). Validation runs before any
  byte moves and `publish.validate` reports blockers without uploading.
- **Thumbnail** — chosen from the project's own assets, validated (JPEG/PNG,
  ≥640×360, ≤50 MB, real header dimensions), uploaded with `thumbnails.set`
  after the video is accepted. Success is recorded only on a 2xx answer, a
  failure is independent of the video, and `publish.thumbnail` retries it
  without re-uploading the video.
- **Scheduling** — supported exactly as the API does it: `status.publishAt`
  with private privacy. The ledger gains `SCHEDULED`; it becomes `PUBLISHED`
  only after the instant passes and YouTube agrees.
- **State machine** — `DRAFT → QUEUED → UPLOADING → UPLOADED → PROCESSING →
  (SCHEDULED) → PUBLISHED`, plus `FAILED/RETRYING/AUTH_REQUIRED/CANCELLED`.
  UPLOADED means only "YouTube holds a video id".
- **Recovery** — the resumable session URL is written to the ledger before
  streaming, so `publish.retry` asks the server whether it was accepted
  (`done` = record it, never upload again; `active`/`gone` = safe to resume)
  before starting a fresh job on the **same** record.
- **Integration** — auto-posting now goes through the same orchestrator, so
  auto-posted videos appear in the ledger and the project (previously they
  bypassed it, and its double-validation always failed). Publications store
  project, render, asset id, video id, channel, metadata snapshot, thumbnail
  asset/state; project deletion archives the ledger to `published/_archive/`.
  Publishing tab on the project + a ledger card on Publishing show the same
  records; only approved outputs publish unless the override is explicit.

Acceptance evidence:

- `python engine/run_tests.py` → **681/681** (16 new Milestone B tests)
- `publishing_e2e_test.py` → **15/15** (real engine, sandbox OAuth/API)
- `flutter analyze` → 0 issues; `flutter test` → **147/147**
- Real-account upload: **BLOCKED** — no Google OAuth client or test channel
  is configured on this machine. Procedure: `docs/YOUTUBE_VERIFICATION.md`.

Known limits at that milestone: playlist assignment is recorded but not applied
(the upload grant cannot call `playlistItems.insert`); the upload-only grant had
no analytics scope (Milestone E later added `youtube.readonly` and
`yt-analytics.readonly`, and older grants must reconnect); no remote delete;
scheduled uploads depend on channel verification.

---

## Milestone C — Internet Research ✅ COMPLETE (verified 2026-11-07)

Content Research became a controlled, project-scoped evidence pipeline instead
of a planned screen. It reuses the existing `research.json` (schema 2,
additive); there is no second research store.

- **Providers** — Wikipedia (official MediaWiki/REST, no key) and Exa
  (official API, DPAPI-encrypted key). Normalized results keep provider,
  publisher, `published_at` (distinct from `retrieved_at`), rights basis,
  retrieval and review state; missing fields stay marked unavailable. Video
  discovery has no provider and says so rather than inventing results.
- **Network boundary** — a single `net_guard` path: http/https only, ports
  80/443, no URL credentials, every DNS answer must be globally routable,
  redirects re-validated at each hop (max 3), byte/type caps, HTML extracted
  without scripts or JS, JSON-LD treated as data. Retrieved text is never
  executed and never becomes an instruction or a tool call.
- **Durable jobs** — search and retrieval run as background jobs (max 2, one
  per type/project) outside the single heavy render slot, cancellable with
  partial results, recorded per project.
- **Evidence integrity** — claim candidates are exact sentences from stored
  text; `quote_verified` is engine-computed by substring match; contradictions
  are preserved as conflicts; one source never establishes truth.
- **Reports and ideas** — reports are deterministic projections of saved
  records with source/evidence references, always labelled generated / not
  independently fact-checked. Idea proposals are suggestions only; nothing is
  saved until the user adds it. No ranking or video generation was touched.
- **UI** — Content Research page with Discover / Sources / Evidence / Reports /
  Ideas, provider status and key entry (never re-displaying a key), source
  inspector with retrieval and rights, and report viewer. Local clipping,
  review and rendering work without any provider.

Acceptance evidence:

- `python engine/run_tests.py` → **742/742** (61 new Milestone C tests)
- `flutter analyze` → 0 issues; `flutter test` → **152/152**
- Live Wikipedia: **PASS** — real search, retrieval, CC BY-SA 4.0 rights
  recorded, publication date marked unavailable.
- Live Exa: **BLOCKED** — no API key is stored on this machine; the provider
  reports `not_configured` instead of inventing results.
- Packaged app: `tools/verify_package.py` → **38/38**; packaged GUI gate →
  **78/78**, including a real Wikipedia search typed into the shipped window,
  a saved source, a generated report, and both surviving an app restart.
- Packaged `NoClip.exe` SHA256
  `A45C6B361E7A256FAA8BF9A84F40D2DEAA8D8667D08034AE937BCD33D2ECF664`.

Known limits: no video-search provider; no media download (rights
classification only); DNS rebinding between lookup and connect is not
socket-pinned; Exa live verification still requires a user key.

---

## Milestone D — Ranking Studio ✅ COMPLETE (verified 2026-11-10)

Evidence-backed ranking videos inside Video Studio, built on the existing
project, research, asset, render, review and publishing systems. The store is
`projects/<id>/rankings.json`; there is no second project database, renderer or
publication mechanism.

- **Workspace** — create/reopen/delete rankings for a project, select a saved
  research topic, choose Top 5/10/20, custom or tier format and 1–25 entries,
  add candidates manually, discover from stored search results, edit, score,
  reorder, explain positions and save drafts. The step strip, validation
  banner and every completion mark read persisted fields.
- **Evidence honesty** — candidates reference research source/evidence ids;
  discovery never fetches or invents. Verification is derived and conflicts,
  missing info and unverified claims stay visible. The narrative only states a
  claim as fact when its quote is verified; unverified claims are explicitly
  not stated as fact. Script edits cannot change facts, citations or labels.
- **Production** — deterministic hook/intro/entries/transitions/comparison/
  conclusion/CTA, editable narration/title/visual direction, duration and
  transition planning, project media as the visual track, missing visuals
  flagged as user input, SRT sidecar captions and no stock/copyrighted
  substitution.
- **Render** — Windows SAPI narration is synthesized and measured, then the
  existing FFmpeg encode/QC runs through `render_segments` with
  `origin=ranking`; the project EDL is untouched. Output is 1080x1920, or a
  1920x1080 delivery derived from the vertical master with a blurred backdrop
  (honestly marked as not a native 16:9 reframe). Renders and captions enter
  the asset registry; approval uses the canonical review store and publishing
  keeps every existing YouTube blocker.

Acceptance evidence:

- `python engine/run_tests.py` → **772/772** (30 new ranking unit tests)
- `python engine/tests/ranking_e2e_test.py` → **35/35**, real imported media,
  real research records, real SAPI narration, real FFmpeg renders (89.9s
  1080x1920 + a 1920x1080 landscape delivery), QC, approval, restart
  persistence and publish eligibility.
- `flutter analyze` → 0 issues; `flutter test` → **156/156**.
- Packaged app: `tools/verify_package.py` → **38/38** on
  `LATEST_APPLICATION`, including package-local workspace, bundled models,
  bundled CPython, render output inside the package and file cleanup.
- Packaged GUI gate: **132/132** from the final
  `LATEST_APPLICATION\NoClip.exe` path. It completed the full 12-step Ranking
  Studio workflow through the shipped window: create draft, discover stored
  research candidates, attach evidence, score, suggest and persist order,
  generate and edit the deterministic narrative, generate the plan, render,
  verify a 1080x1920/63.6s MP4 with synthesized narration through the packaged
  FFprobe, approve, and confirm the approval in the canonical review store and
  after restart. Two external `msedge.exe` foreground warnings were recorded
  during the run; they did not affect the result.
- Packaged ranking fix: ranking timelines now use their exact source windows
  instead of editorial silence-removal re-planning, and source windows wrap
  correctly at the end of the media. This removed the real 55.76s-vs-65.37s
  duration shortfall that had failed QC and blocked canonical approval.
- Packaging fix: the packager rewrites `data_root` to the destination's own
  workspace. Without it, a copied package pointed at the staging workspace and
  package isolation failed 4 checks.
- Packaged `NoClip.exe` SHA256
  `3C53A22E0434A35A10B41E667327009F11DBBEF6565B9EE1C858F6E618D4424D`.

Known limits: landscape is a derived 16:9 delivery, not a native reframe;
narration uses the installed Windows SAPI voice; real YouTube upload remains
blocked without an OAuth client, so publishing is verified through validation
and the ledger only.

---

## Milestone E — Creator Analytics ✅ IMPLEMENTED / ⚠ REAL YOUTUBE BLOCKED

Real YouTube creator analytics built on the existing OAuth vault, publication
ledger, project/topic registries, job infrastructure and Analytics navigation.
No second publication or project authority was introduced.

- **Read integration** — OAuth now requests `youtube.readonly` and
  `yt-analytics.readonly` in addition to upload/openid scopes. No monetary scope
  is requested. Sync batches Data API video metadata and YouTube Analytics
  reports for views, likes, comments, shares, watch time, average view duration,
  average percentage viewed, and subscribers gained/lost. Each metric group
  degrades independently; unsupported/missing values stay `unavailable`.
- **Durable history** — `<data_root>/analytics/youtube/analytics.json` stores
  channel/video identity, project/publication links, daily channel and video
  snapshots, sync state, errors and retry time. Snapshot ids are deterministic,
  writes are atomic, collection is idempotent, interrupted syncs are marked
  failed/retryable, and missing/deleted videos never erase historical snapshots.
- **Dashboard** — 7/28/90/365-day and custom windows; channel overview versus
  previous equivalent period; lifetime public counters; real trend chart;
  video table with views/likes/comments/engagement/growth/recent sorting;
  project, research-topic, content-preset and publish-period comparisons;
  deterministic evidence/period/calculation insights; empty/loading/error/
  permission states; workspace counter section preserved.
- **Synchronization** — manual and scheduled background sync uses the existing
  parallel-safe background job path, not the single heavy clipping/render slot.
  A process lock plus persisted state prevents duplicate concurrent syncs;
  quota/rate/auth failures are classified, temporary failures schedule retry,
  and revoked/old-scope grants report `auth_required`/`stale`.
- **Security fix** — the DPAPI loader read the scope from the wrong envelope
  level, so an old upload-only grant could be used despite the metadata saying
  stale. It now checks the encrypted protected scope and refuses a mismatch.
  Tokens remain only in the DPAPI vault/memory and never enter analytics JSON,
  UI logs or report payloads.

Acceptance evidence:

- `python -m unittest discover -s tests -p "test_*.py"` from `engine/` →
  **784/784** (12 new creator-analytics tests covering parsing, metric
  availability, idempotency, history preservation, periods, aggregation,
  quota/auth classification, duplicate sync, restart recovery and retention).
- `flutter analyze` → 0 issues; `flutter test` → **160/160** (4 new creator
  dashboard/permission/parser tests).
- `tools/verify_package.py` → **38/38** on `LATEST_APPLICATION`.
- `tools/verify_packaged_gui.py` → **133/133** from the exact final
  `LATEST_APPLICATION\NoClip.exe`, including real import, transcription,
  clipping, rendering, review, research, Ranking Studio, restart persistence
  and deletion cleanup.
- Final packaged `NoClip.exe` SHA256
  `2B1E86C69333AB73A4E06A381E335BE6A83BAA57A6CCD59A1EC2EE53688D91D7`.

⚠ **Real YouTube account verification is BLOCKED.** This workspace has no
configured OAuth client, grant or publication ledger, so no live account data
was retrieved. The integration is verified against the official API response
shape in a local HTTP sandbox, but Milestone E criterion 1 is not claimed as
live-verified. See `docs/MILESTONE_E_FINAL_REPORT.md` for the exact blocker and
reconnect steps.

Known limits: revenue is unavailable without monetary scope; audience retention
is on-demand per video; YouTube reporting lag means the newest 1–3 days can be
absent rather than zero; content categories use the project's existing content
preset because NoClip has no separate category field; analytics begins at the
first successful sync (YouTube does not expose arbitrary pre-sync per-day
history).

---

## Milestone F — Workflow Automation ✅ IMPLEMENTED / ⚠ LIVE YOUTUBE BLOCKED

Durable orchestration connecting research, ranking, production, rendering, QC,
canonical review, publishing and creator analytics. The engine owns execution;
Flutter only configures, monitors and controls workflows.

- **Engine and persistence** — workflow/template CRUD, exact workflow and stage
  state machines, dependency-aware dispatch, one execution per stage, atomic
  JSON persistence, restart recovery, pause/resume/cancel/retry, retained
  artifacts, execution history and project isolation. Templates are stored at
  `<data_root>/workflows/templates.json`; runs at
  `<data_root>/workflows/<project_id>/workflows.json`.
- **Existing services reused** — research jobs, ranking service, production
  planner, asset registry, existing renderer/QC, canonical `ReviewService`, the
  publication orchestrator/ledger and creator analytics. A new
  `ranking_render` queue type keeps rendering inside the single-heavy-job guard;
  research and analytics stay on the parallel background path. No second
  renderer, approval authority, publication ledger or asset registry exists.
- **Approval and publishing** — render and QC must pass; the workflow then
  creates the canonical pending review and enters `WAITING_FOR_APPROVAL`.
  Approval is required before publishing. A rejected/missing canonical review
  blocks publish, and no workflow override exists. Missing YouTube auth pauses
  publication rather than failing the whole workflow.
- **Analytics association** — publication records optionally carry
  `workflow_id`; the workflow/project/topic association is persisted. With no
  connected account, analytics is `SKIPPED` with a recorded reason, never zero
  or fabricated performance.
- **Workflow UI** — Workflow Automation page with active/completed/failed/
  awaiting-approval/queued summaries, builder, stage toggles, reusable template
  save/edit/duplicate/delete, execution monitor, retry/pause/resume/cancel and
  persisted research/ranking/artifact/QC/review/publication/analytics details.
  Progress is completed-stage count only; no simulated progress.
- **Security** — no credentials or credential-shaped keys in workflow/template
  JSON, project-scoped RPCs, existing DPAPI/OAuth controls, canonical review, and
  no unrestricted shell or LLM execution.

Acceptance evidence:

- `python -m unittest discover -s tests -p "test_*.py"` from `engine/` →
  **797/797** (13 new workflow tests including a real local end-to-end run with
  imported media, real Whisper transcript, research, score pause, real render,
  QC, canonical approval, local publication and analytics association).
- `flutter analyze` → 0 issues; `flutter test` → **167/167** (7 new workflow
  page tests).
- `tools/verify_package.py` → **38/38** on `LATEST_APPLICATION`.
- `tools/verify_packaged_gui.py` → **137/137** from the exact final
  `LATEST_APPLICATION\NoClip.exe`; the four new checks open Workflow Automation,
  expose the builder, open it and list a workflow created through the shipped UI.
- Previous Milestone E package preserved at
  `LATEST_APPLICATION_PREVIOUS_20261110_MILESTONE_E` (2.62 GB, 10,221 files).
- Final packaged `NoClip.exe` SHA256
  `8386C78B472C690A41968254C5870857829274F81254DF8C2BEE85635B6D24CB`.

⚠ **Live YouTube publication and real-account analytics are BLOCKED.** This
workspace has no configured OAuth client/grant or live channel account. Local
publication-ledger and analytics-association behavior is verified; no live API
result is claimed. The Milestone E real-account blocker remains unchanged. See
`docs/MILESTONE_F_FINAL_REPORT.md`.

## Milestone G — Autonomous Creator

**Status: complete locally; live YouTube publication and real-account analytics
BLOCKED.** NoClip now has persisted creator goals, four explicit autonomy
levels, an evidence-backed planner, autonomous execution through the existing
Workflow Automation engine, bounded safe retries, canonical approval enforcement,
an honest analytics learning view and a dedicated dashboard. No second
renderer, approval authority, publication ledger, analytics store or project
registry was added.

Key points:

- **Goals and policy** — niche, audience, language, formats, duration, cadence,
  platforms, tone, prioritized/avoided topics, quality and research
  requirements, production resources, autonomy level and explicit limits are
  persisted under `<data_root>/autonomy/`; all are editable.
- **Autonomy levels** — 1 Assisted, 2 Supervised Automation, 3 Conditional
  Autonomy, 4 Extended Autonomy. Level 2 waits for plan approval; levels 3/4
  can run within policy but always stop at canonical content approval. No
  silent elevation.
- **Planner** — uses persisted provider results/sources and deterministic
  components: goal relevance, evidence quality, production feasibility,
  content diversity and optional observed history. Every score records its
  basis, observed state and confidence. Missing history lowers confidence; no
  evidence or performance is invented.
- **Research and selection** — uses the existing research engine, provider
  registry, network controls, durable jobs, sources/evidence and Ranking Studio.
  Candidate and rejection explanations are persisted with source references.
- **Production** — creates the existing prepared-ranking workflow; real render,
  narration/captions, QC and canonical review remain the existing stages. The
  renderer was not duplicated and unrelated footage is never substituted.
- **Self-correction** — only retry-safe allow-listed failures, bounded by
  policy; records original error, proposed correction, retry count, result and
  artifact preservation. Never overwrites an approved artifact and never
  self-approves.
- **Approval/publishing** — canonical `ReviewService` approval is mandatory by
  default; only `publishing_authorization=canonical` is accepted. Missing OAuth
  remains authentication-required, not a fake publication.
- **Learning** — reads real analytics snapshots and distinguishes observed,
  calculated, interpreted and recommended information. Unavailable analytics
  returns `available:false`, not zero.
- **Security/recovery** — credential-shaped keys rejected, project-scoped RPCs,
  no shell/LLM/browser agent, atomic persistence, limit enforcement, pause/
  cancel, restart reconciliation and audited activity.

Acceptance evidence:

- `python -m unittest discover -s tests -p "test_*.py"` from `engine/` →
  **804/804** (7 new autonomy tests, including a real local E2E: goals →
  persisted sources → two evidence-linked candidates → prepared ranking →
  real Whisper/render/QC → canonical review pending → approval → completed).
- `flutter analyze` → 0 issues; `flutter test` → **173/173** (6 new autonomy
  page/model tests).
- `tools/verify_package.py` → **38/38**.
- `tools/verify_packaged_gui.py` → **140/140** from the exact final
  `LATEST_APPLICATION\NoClip.exe`; the four new checks open Autonomous Creator
  and verify Creator profile, Opportunity center and Approval center.
- Previous Milestone F package preserved at
  `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_F` (2.62 GB, 10,225 files).
- Final packaged `NoClip.exe` SHA256
  `0A9E739EFE6A1414276D72D0D18B8BBCE1FCB8DD6EE8EC957E16F2C6AD421B66`.

⚠ **Live YouTube publication and real-account analytics are BLOCKED.** No real
OAuth client/grant, channel or account data exists in this workspace. The local
approval, publication-policy and analytics-unavailable behavior is verified; no
live API result is claimed. The external-research E2E used a controlled provider
fixture and is not reported as live internet research. See
`docs/MILESTONE_G_FINAL_REPORT.md`.

---

## Milestone H — Production hardening ✅ COMPLETE (verified 2026-11-11)

Hardened the existing A–G system without a duplicate renderer, queue, review
store, publication ledger, analytics store or project registry.

- **Visual review checkpoint** — five real frames sampled across each render,
  using the existing `media.thumbnail` RPC, above the approval controls. Failed
  extraction is stated honestly; no fake frame is shown.
- **Autonomy pause durability** — workflow-driven updates cannot overwrite a
  user `PAUSED` or `CANCELLED` state. A regression test pauses inside a running
  step and verifies the plan stays paused.
- **Publication-history retention** — creator analytics now reads archived
  ledgers under `published/_archive/`; deleting a project no longer removes its
  already-published videos from the performance loop.
- **Documentation truth** — corrected the stale claim that analytics did not
  exist, the upload-only scope claim, and old test counts. User guide describes
  the frame checkpoint.
- **Live verification** — Wikipedia search and retrieval passed through the
  production network guard (CC BY-SA 4.0, retrieval timestamp recorded). Exa
  remains blocked without a key.
- **Measured performance** — 1.47s cold start, 73 MB idle RSS, 62.6s CPU
  transcription of 20.05s media (3.12x realtime), 37.2s for a 1080x1920 render,
  575 MB peak RSS. CUDA is not usable because cuBLAS 12 cannot load; no GPU
  claim is made.

Acceptance evidence:

- Full engine: **806/806** in 503.029s.
- `flutter analyze` → 0 issues; `flutter test` → **176/176**.
- Fresh framing run (`two_person` + `single_person`): **35/35**, verdict PASS.
- `tools/verify_package.py` → **38/38**.
- `tools/verify_packaged_gui.py` → **140/140** from the exact final package.
- Previous G package preserved at
  `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_G` (10,251 files, 2.62 GB).
- Final packaged `NoClip.exe` SHA256
  `B81A424C44FBB200C5FF0DAEF78CB11F7F5D215668ADF957347FD319FD97D34B`.

⚠ **Live YouTube publication, real-account analytics and live Exa remain
BLOCKED** by missing external credentials/keys. No mock or loopback response is
reported as live. See `docs/MILESTONE_H_FINAL_REPORT.md`.

---

## Standing rules between phases

1. Never claim success that wasn't demonstrated by a test or a live run.
2. Never modify original media; everything derived lives in the workspace.
3. Network access must be explicit, visible in the UI, and logged.
4. Models are documented with licence, revision, and hardware footprint in
   `docs/MODELS.md` before first use.
5. If a feature can't be made reliable, ship the safest useful fallback and
   document the limitation.
