# NoClip — Milestone H.1 Feature Matrix

Date: 2026-11-11 (H.1 follow-up)

Statuses: **PASS**, **PARTIAL**, **FAIL**, **BLOCKED**, **NOT TESTED**.

Placement: **CORE** is needed for import → process → review → publish;
**SUPPORTING** is reachable from a core section but optional; **ADVANCED** is
under Advanced & Experimental and is not required by the core journey.

| Feature | Placement | Status | User purpose | Dependencies / source | Evidence and limitations |
|---|---|---|---|---|---|
| Dashboard / first run | CORE | PASS | Explain the journey and show real production state | `dashboard_page.dart`; queue/review/publish stores | Start here card + widget tests; no invented counts |
| Projects + media import/probe | CORE | PASS | Create a project and validate a source video | `projects_page.dart`, `media_service.py`, `projects_service.py` | packaged import/probe; engine tests |
| Media Library | SUPPORTING | PASS | Find imported sources across projects | `media_library_page.dart`, `media.library` | packaged page; widget test |
| Clip Workflow (one-click) | CORE | PASS | One video → transcribe → discover → render → QC | `auto_clipper_page.dart`, `oneclick_service.py`, queue, STT, clips, render | packaged end-to-end; engine E2E |
| Batch queue | SUPPORTING | PASS | Leave long jobs running durably | `queue_service.py`, `batch_page.dart` | queue E2E (pause/cancel/retry/reorder/restart) |
| Clip Finder / discovery | SUPPORTING | PASS | Inspect candidates, scores and overrides | `clips_service.py`, `clip_finder_page.dart` | engine tests and real pipeline |
| Heuristic scoring | CORE default | PASS | Rank clips without an LLM | `clips_service.py` | unit tests |
| Qwen3 scoring | SUPPORTING | PARTIAL | Optional local semantic scoring | `llm_service.py`, bundled model | model bundled; not re-scored in this follow-up |
| Transcription (CPU) | CORE | PASS | Local word-timed transcript | `transcription_service.py`, faster-whisper | packaged CPU run |
| GPU transcription | SUPPORTING | BLOCKED | Faster transcription on NVIDIA | CUDA/cuBLAS runtime | `cublas64_12.dll` missing; CPU fallback honest |
| Reframing | CORE | PASS tested corpus | Keep the subject in 9:16 | `crop_planner.py`, `vision_service.py`, YuNet | 35/35 on two_person/single_person; broader corpus open |
| Captions | CORE | PASS | Burn word-timed captions | `render_service.py`, libass | engine E2E all presets; packaged render |
| Audio processing | CORE | PASS | Original/clean/enhanced, −14 LUFS | FFmpeg filters | render E2E measured loudness |
| Render + QC | CORE | PASS | Produce and verify 1080×1920 output | `render_service.py`, FFmpeg | packaged renders + QC; engine E2E |
| Editor / EDL | SUPPORTING | PASS | Non-destructive trim/crop/gain/overlay | `editor_service.py`, editor page | editor E2E; not re-driven in packaged GUI |
| Video Review | CORE | PASS | Watch real clips and decide | `video_review_page.dart`, `review_service.py` | packaged approve/reject; restart |
| Project Review / compliance | SUPPORTING | PASS | Check a cut against a campaign | `compliance_service.py`, review page | compliance E2E; packaged not-evaluated states |
| Campaigns | SUPPORTING | PASS | Publishing profiles and rules | `campaign_service.py`, campaigns page | engine tests and page |
| YouTube OAuth/upload | CORE for publishers | BLOCKED | Human-approved distribution | `youtube_service.py`, `publishing_page.dart` | no live client/channel; localhost E2E only |
| Publication history | CORE for publishers | PASS | Durable record and archive | `publication_service.py` | tests; packaged ledger |
| YouTube Analytics | SUPPORTING | BLOCKED | Channel metrics | `creator_analytics_service.py` | no connected channel |
| Local Analytics | SUPPORTING | PASS | Workspace and job metrics | `analytics_service.py`, analytics page | tests; packaged page |
| Automatic posting | ADVANCED | BLOCKED by design | Unattended publish within rules | `autopost_service.py` | safe default; server-enforced confirmation |
| Research (Wikipedia) | ADVANCED | PASS (earlier live run) | Evidence gathering, optional | `research_service.py`, `research_providers.py` | live Wikipedia in H; Exa blocked |
| Research (Exa) | ADVANCED | BLOCKED | Optional web search | API key | no key |
| Ranking Studio | ADVANCED | PASS | Evidence-backed ranking video | `ranking_service.py`, research, editor/render | packaged ranking acceptance earlier |
| Workflows | ADVANCED | PARTIAL | Reusable pipelines | `workflow_service.py` | engine/page tests; experimental |
| Autonomous Creator | ADVANCED | PARTIAL | Goal-based plans | `autonomous_service.py` | canonical approval required; advanced |
| Advanced boundary | CORE UI | PASS | Keep optional tools out of the beginner path | `shell.dart` | 7+1 widget test; visible banner |
| Settings privacy copy | CORE | PASS | Tell the truth about local/network use | `settings_page.dart` | updated test; rebuilt package |
| Package isolation | CORE | PASS | Run without developer runtime | `verify_package.py` | 38/38 baseline; re-run after rebuild |
| Packaged GUI acceptance | CORE | FAIL | Prove the shipped window works | `verify_packaged_gui.py` | runs 112/2, 33/2, 16/0; interrupted before a final total |
| Screenshot ownership | SUPPORTING | FAIL | Never record another app as evidence | `verify_packaged_gui.py` | valid NoClip capture now exists; later 160×28 capture and incomplete runs |
| First-run guide | CORE | PARTIAL | Teach a beginner the first run | Dashboard card / docs | card implemented; durable guide still open |
| Backup/export workspace | CORE safety | FAIL | Recover or move user work | none | delete is permanent; documentation still needed |
| Disk-space preflight | CORE safety | FAIL | Avoid failed long jobs | none | no guard |
| FFmpeg licensing | Release gate | FAIL | Legal redistribution | `runtime/bin`, package root | GPL build; notices/source offer absent |
| Model checksum policy | Release gate | FAIL | Reproducible model supply | `transcription_service.py`, MODELS.md | Whisper not pinned |
| Clean-machine run | Release gate | BLOCKED | Independent proof | fresh Windows VM | unavailable |
| Version metadata | Release gate | FAIL | Clear release identity | `VERSION.txt`, `windows/runner` | 0.1.0 vs 1.0.0 fallback |
| Installer/updater | Release gate | FAIL | Install/remove/update | none | portable folder only |
| Accessibility audit | Release gate | NOT TESTED | Keyboard/screen-reader use | none | no audit |
