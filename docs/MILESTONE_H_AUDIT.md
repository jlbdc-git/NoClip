# NoClip — Milestone H Audit

Date: 2026-11-11

Baseline: Milestone G source tree and packaged application.

## 1. Verification baseline

The executable was verified at the start of this audit:

```text
C:\Users\John Lloyd\Desktop\NoClip\LATEST_APPLICATION\NoClip.exe
SHA256 0A9E739EFE6A1414276D72D0D18B8BBCE1FCB8DD6EE8EC957E16F2C6AD421B66
```

`VERSION.txt` records the same hash for both the packaged executable and the
fresh Flutter release build. The Milestone G record reports:

- engine **804/804** tests passed;
- Flutter **173/173** passed and `flutter analyze` found no issues;
- package verification **38/38**;
- packaged GUI acceptance **140/140**.

Those results are the baseline carried into this audit. They are not treated as
proof that the live integrations work; the rest of this document separates code
and test evidence from external verification.

## 2. What is genuinely implemented

| Area | Verdict | Source evidence |
|---|---|---|
| Import, ffprobe, audio extraction | **Implemented** | `media_service.py`, `ffmpeg_service.py` |
| Whisper transcription, VAD, gap recovery | **Implemented** | `transcription_service.py`, `gap_transcriber.py`; real E2E tests |
| Clip discovery and heuristic scoring | **Implemented** | `clips_service.py`, `editorial_service.py` |
| Smart Auto / Preserve / Fullscreen framing | **Implemented** | `crop_planner.py`, `render_service.py`; geometry and safety tests |
| Real 1080×1920 rendering, captions, QC | **Implemented** | `render_service.py`; real FFmpeg tests |
| Non-destructive EDL editor | **Implemented** | `editor_service.py`, `editor_page.dart` |
| Canonical review store | **Implemented** | `review_service.py`, `reviewhub.*` |
| Campaigns and compliance | **Implemented** | `campaign_service.py`, `compliance_service.py` |
| Durable single-heavy-job queue | **Implemented** | `queue_service.py`, SQLite WAL, restart recovery |
| Research providers and evidence store | **Implemented, live use not revalidated in this H turn** | `research_providers.py`, `research_engine.py`, `research_service.py`, `net_guard.py` |
| Ranking Studio | **Implemented** | `ranking_service.py`, end-to-end tests |
| Workflow automation | **Implemented** | `workflow_service.py`; real render/QC/review E2E |
| Autonomous Creator | **Implemented with hardening gaps** | `autonomous_service.py`, autonomy tests |
| YouTube OAuth, resumable upload, ledger | **Implemented; live account BLOCKED** | `youtube_service.py`, `publication_service.py` |
| YouTube analytics read path | **Implemented; live account BLOCKED** | `creator_analytics_service.py` |
| Local production analytics | **Implemented** | `analytics_service.py` |
| Package isolation and bundled runtime | **Implemented** | package checks, packaged GUI |

The actual OAuth scope in `secrets_service.py` is:

```text
youtube.upload
youtube.readonly
yt-analytics.readonly
openid email profile
```

This is broader than the old Phase 8 documentation, which still says that only
`youtube.upload` is requested. That documentation is stale.

## 3. Partial, unverified or blocked capabilities

| Capability | Verdict | Gap |
|---|---|---|
| Real-account YouTube upload | **BLOCKED** | No OAuth client, grant or channel in the workspace. Sandbox/local tests are not a live verification. |
| Real-account YouTube Analytics | **BLOCKED** | The read path and scope exist, but no connected channel or observed metrics exist. |
| Real Wikipedia/Exa research at this revision | **UNVERIFIED at H start** | Code and provider contracts exist; this H turn must run a live Wikipedia check before calling it verified. |
| Exa provider | **UNVERIFIED / needs key** | No key is present. The UI must keep reporting unavailable. |
| Visual review before approval | **PARTIAL** | The reviewer can play the full render and inspect one thumbnail, but there is no representative multi-frame checkpoint. |
| Framing quality over the full corpus | **PARTIAL** | Safety algorithms and unit tests are extensive; the stored real-media report is old (2026-11-05) and must not be cited as current H evidence. |
| Autonomy pause/cancel under a live workflow | **PARTIAL** | Pause can be overwritten to `RUNNING` if the workflow finishes a step concurrently. |
| Level 4 autonomy | **PARTIAL** | It currently shares the same safe-retry behavior as Level 3. It grants no extra publish authority, which is correct, but it is not functionally more extensive than Level 3. |
| Performance on this machine | **UNVERIFIED** | No current benchmark was recorded in Milestone G. |
| Publication history after project deletion | **PARTIAL** | The ledger is copied to `published/_archive/`, but creator analytics skips `_` directories and therefore loses that history from the performance loop. |
| UI consistency and documentation | **PARTIAL** | Architecture, protocol, development and YouTube verification documents contain stale scope/test claims. |

## 4. Architecture (actual)

```text
Flutter Windows UI
  └─ EngineGateway (Dart) ── JSON lines over stdio ── Python engine
                                                    ├─ projects/assets/media
                                                    ├─ STT + VAD + gap recovery
                                                    ├─ discovery + Ranking Studio
                                                    ├─ editorial/EDL
                                                    ├─ render + crop safety + QC
                                                    ├─ canonical reviews
                                                    ├─ campaigns/compliance
                                                    ├─ durable queue + workflows
                                                    ├─ research providers + evidence
                                                    ├─ autonomy planner/controller
                                                    ├─ publication ledger + YouTube
                                                    └─ analytics (local + YouTube)
```

Authorities that must not be duplicated:

- `projects_service` owns project identity;
- `media_service` owns the single import path;
- `render_service` owns pixels and QC;
- `review_service` owns canonical decisions;
- `publication_service` owns the publication ledger;
- `queue_service` owns heavy-job execution and recovery;
- `workflow_service` owns stage orchestration;
- `research_service` owns sources/evidence;
- `ranking_service` owns ranking candidates and order.

## 5. Highest-risk findings

1. **Approval can happen without seeing representative output.** The review hub
   plays the file and shows one thumbnail. It does not present a frame strip
   sampled across the render. A reviewer can approve after seeing only the
   opening image. This is a quality-control gap, not a storage gap.
2. **Pause/autonomy race.** `AutonomousService._run_workflow_loop` checks only
   `CANCELLED` before calling `workflows.run_now`; a concurrent user pause can
   be replaced with `RUNNING` when a step returns. User intent must win.
3. **Analytics loses deleted-project history.** Project deletion copies the
   publication ledger into `published/_archive/`, but
   `CreatorAnalyticsService._ledger_videos` skips every directory starting with
   `_`. A video already on YouTube disappears from the local performance loop
   when its project is deleted.
4. **Documentation drift.** `ARCHITECTURE.md` says channel analytics do not
   exist; `YOUTUBE_VERIFICATION.md` says analytics scopes are absent; both are
   false. `DEVELOPMENT.md` carries old test counts.
5. **Live integrations are not proven.** No real Google credentials/channel
   exist. The controlled provider fixture in the autonomy E2E proves evidence
   plumbing, not live research.
6. **Level 4 is not a distinct capability level.** It is safer to state that
   honestly than to infer extra authority. No automatic publishing is allowed
   without canonical approval.

## 6. Security review

Verified protections:

- Paths are built with `safe_join`; project IDs are validated.
- Project deletion checks containment before touching files.
- OAuth tokens live in a DPAPI CurrentUser envelope; only metadata is plaintext.
- Publication ledger scrubs token/secret/password/authorization keys.
- Research fetches go through `net_guard` (HTTPS, public addresses, size/type
  limits, redirect revalidation).
- No `shell=True` engine subprocesses; renderer commands use argument lists.
- Publishing has a canonical-review gate and an explicit override record.
- Autonomy rejects credential-shaped keys and accepts only canonical
  publishing authorization.

Residual risks:

- DNS rebinding between `net_guard` resolution and urllib connection is
  documented and not socket-pinned.
- Project deletion is permanent (outside the optional publication archive); it
  does not move the project to `.trash`.
- Live Google endpoint behavior cannot be verified here.

## 7. Verification required for Milestone H

1. Add a real multi-frame review checkpoint before approval.
2. Re-run representative real-media framing checks on this revision.
3. Run a live Wikipedia provider check (Exa remains key-dependent).
4. Fix pause durability and add a regression test.
5. Make archived publication history readable by analytics.
6. Benchmark the actual machine and record measured values only.
7. Re-run engine, Flutter, package and packaged-GUI acceptance.
8. Update architecture, protocol, user and YouTube verification docs.
9. Keep the packaged executable hash and test evidence in the final report.

Live YouTube upload and real-account analytics remain **BLOCKED** until the user
provides a real OAuth client, a grant and a channel. No mock or localhost
response will be reported as live verification.

## 8. Resolution status (implementation evidence)

| Finding | Status | Evidence |
|---|---|---|
| No multi-frame approval checkpoint | **FIXED** | `video_review_page.dart` adds five interior frames from the existing `media.thumbnail` RPC; `review_frames_test.dart` covers sampling; full Flutter suite passes. |
| Pause overwritten by a finishing step | **FIXED** | `AutonomousService._update_from_automation` refuses to replace `PAUSED`/`CANCELLED`; regression test simulates a pause during `run_now`. |
| Archived publication history skipped | **FIXED** | `CreatorAnalyticsService._ledger_videos` ingests `published/_archive/*.json`; regression test deletes the live project folder and still finds both videos. |
| Stale analytics/scope documentation | **FIXED** | `ARCHITECTURE.md`, `YOUTUBE_VERIFICATION.md`, `DEVELOPMENT.md` and `USER_GUIDE.md` now describe the implemented analytics scopes and the frame checkpoint. |
| Live research unverified | **VERIFIED (Wikipedia)** | Live query `climate change mitigation` returned 3 results and retrieved the article; rights reported CC BY-SA 4.0. Exa remains **BLOCKED** without an API key. |
| Current real-media framing evidence | **VERIFIED** | `tools/framing_modes_check.py --media two_person,single_person`: **35/35 PASS**, verdict PASS, fresh report at `.e2e/framing/modes/report.json`. |
| Performance unmeasured | **MEASURED** | `tools/benchmark.py`: 1.47s cold start, 73 MB idle RSS, 62.6s CPU transcription of 20.05s media (3.12x realtime), 37.2s render, 575 MB peak RSS. CUDA runtime probe fails (`cuBLAS 12`), so no GPU acceleration is claimed. |
| Flutter regression after frame UI | **PASS** | `flutter test`: **176/176**; `flutter analyze`: no issues. |
| Engine regressions | **PASS** | Full suite: **806/806** in 503.029s after the fixes. |
| Packaged acceptance | **PASS** | **38/38** package isolation and **140/140** packaged GUI on the final executable. |

Live YouTube upload and real-account analytics remain the only external blockers.
No local server response is used as proof of live Google behavior.
