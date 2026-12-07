# NoClip — AI Video Clipping & Production

A Windows desktop application that turns long videos into finished vertical
clips: transcription, silence/VAD recovery, clip discovery, semantic scoring,
deduplication, 9:16 reframing with face tracking, captions, editing, rendering,
QC, review, export — all local. Built with **Flutter (UI)** + **Python
(processing engine)** + **FFmpeg (media)** + **local storage**. No cloud AI, no
cloud database.

NoClip does not generate videos from prompts. It clips and produces from real
source footage. The beginner path is deliberately short:
**Projects & Videos → Create Clips → Review & Edit → Publish**.

**Status: Milestone H.6 personal-use readiness. The NoClip identity (mark,
splash, sidebar and Windows icon) was reworked, and the packaged app is
verified for everyday personal use on this machine. Public distribution is
**deferred**, not cleared: the FFmpeg materials are documented in
`docs/FFMPEG_DISTRIBUTION_PREPARATION.md`. See
`docs/MILESTONE_H6_PERSONAL_USE_READINESS.md` for evidence and remaining
limitations.**

## How the app is organized

The left rail has **seven primary sections plus one Advanced & Experimental
area**:

| Primary section | Pages | What it is for |
|---|---|---|
| Dashboard | Overview | Start here, production status, resources |
| Projects & Videos | Projects, Media Library | Create a project and import media |
| Create Clips | Clip Workflow, Batch, Clip Finder | Process, transcribe, discover and render |
| Review & Edit | Video Review, Project Review, Editor | Inspect, edit and approve/reject clips |
| Publish | YouTube, Campaigns | Human-approved upload and compliance profiles |
| Analytics | Analytics | Local workspace metrics and optional channel data |
| Settings | Preferences, Diagnostics | Paths, defaults, engine checks |
| **Advanced & Experimental** | Research, Ranking Studio, Workflows, Autonomous Creator | Optional tools, not needed to import, process, review or publish a clip |

Research, Ranking Studio, Workflow Automation and Creator Autonomy were **not
removed**. They remain reachable behind one visible boundary that says they are
optional. Publishing still requires explicit human approval; no autonomy setting
was relaxed.

---

## Where everything lives

The project root `C:\Users\John Lloyd\Desktop\NoClip` is the single source of
truth: source, engine, models, workspace data, build output and the packaged
application all live under it. The app and the packaged build resolve the same
root by walking up from `engine\engine.py` (override with `NOCLIP_ROOT`), so
development and release share ONE workspace:

```
NoClip\
  lib\  windows\  engine\         source
  models\                         Whisper / YuNet / Qwen weights
  projects\ sources\ output\      project data (output\<project>\<render>.mp4)
  cache\ logs\ queue\ settings\   runtime state
  build\  LATEST_APPLICATION\     build + packaged app
```

| Folder | Contents |
|---|---|
| `projects/` | One sub-folder per project (`project.json`, transcript, EDL, discovery, reviews) |
| `sources/` | Imported source videos, copied per project — originals are never touched |
| `output/` | Rendered 1080x1920 clips + per-render QC verdict JSON |
| `published/` | Records of anything published via the publishing queue |
| `models/` | Downloaded AI models (Whisper STT, Qwen3 clip scorer, YuNet face detector) |    | `analytics/` | `summary.json` snapshot computed by the engine on demand |

| `campaigns/` | `campaigns.json` publish profiles |
| `queue/` | Persistent SQLite batch queue database |
| `secrets/` | DPAPI-encrypted YouTube OAuth token (plaintext never stored) |
| `settings/` | `settings.json` (FFmpeg paths, python path, transcription defaults) |
| `logs/` | Engine log files |
| `cache/` | Transient render intermediates |
| `engine/` | Engine bootstrap/cache folder created on first launch |

Override the root with a custom location via `settings.json`; the default
follows your Windows user profile, so the app works when its folder moves.

## What works today (core workflow + optional advanced tools)

Everything from Phase 1 (foundation: engine, RPC, workspace, projects,
settings, diagnostics) plus:

- **Project detail page**: import a video with the native file picker,
  see the ffprobe analysis (resolution, codecs, duration, audio presence),
  start/cancel transcription with model + language choice, watch live
  progress, and read the finished transcript.
- **Media import with real validation**: extension whitelist, ffprobe
  stream/duration/size checks before anything is registered. The original
  file is never modified — a copy lands in `sources/<project_id>/` (dedup
  naming), and removal goes to the workspace trash.
- **Local transcription (faster-whisper)**: Whisper tiny/base/small/medium/
  large-v3 via CTranslate2, strictly load → transcribe → unload. CUDA
  (int8_float16) when the CUDA runtime is actually usable, int8 CPU
  otherwise, with an automatic mid-run CPU retry. VAD filtering, word-level
  timestamps, beam 5.
- **Transcript storage + viewer**: project-scoped `transcript.json`
  (schema v1, atomic writes, 5 s partial flush during the run). Searchable
  segment list with timestamps and per-word confidence chips.
- **Job engine foundation**: one heavy job at a time, cooperative cancel,
  live `job.update` progress events over the RPC stream, job list in UI.
- **Media Library page (unlocked)**: every imported source across projects
  with its analysis and transcript status.
- Diagnostics grew to **11 checks** — `stt` (Phase 2) reports the
  faster-whisper/CTranslate2 state and why a device was chosen; `llm`
  (Phase 3) reports the optional clip-scoring runtime + model integrity;
  `vision` (Phase 4) reports the optional OpenCV/YuNet state.

Known hardware note: on the dev machine the NVIDIA driver is present but
the CUDA 12 runtime DLLs (cuBLAS) are not installed, so transcription runs
on CPU (int8). Diagnostics and the UI say so explicitly and suggest
installing the CUDA 12 runtime; nothing pretends the GPU path was used.

- **AI Clip Finder (Phase 3)**: clip discovery runs on the transcript and
  splits it at natural conversation boundaries (silence gaps — never fixed
  slicing), scores every candidate 0–100 and deduplicates overlaps with a
  configurable tolerance. Two scorers: a deterministic heuristic (default,
  weights configurable) and an optional **local Qwen3-0.6B LLM** via
  llama-cpp-python (Apache-2.0, sha256-verified download, strictly
  load → score → unload). Scores are labelled an internal ranking — **not a
  virality guarantee**. Manual overrides (select, rescore 0–100, note) are
  recorded per candidate; the Clip Finder tab lives inside each project's
  detail page next to the transcript.

- **Auto Edit (Phase 4)**: every discovered clip can be rendered to a real
  **1080x1920** MP4 with burned-in captions, with no cloud service involved.
  - **Reframing** — the crop follows the speaker using local **YuNet** face
    detection (OpenCV Zoo, MIT, sha256-verified, 232,589 B, downloaded on
    first render). Frames are sampled, face centres tracked, interpolated,
    smoothed and reduced to keyframes, then fed to a single animated
    `crop=W:H:'…'` FFmpeg expression. The window is always an exact 9:16
    rectangle inside the source: two speakers who both fit are framed as a
    group, a wider group follows the dominant speaker, and a static subject
    gets a static crop (no drift). Modes: `auto` (track when the source is
    landscape), `face`, `center`.
    When the detector finds no face (hands, whiteboard, wide shot, tiny
    speaker) the crop is composed on the picture's own structure instead of
    blind centring: edge energy is accumulated over time and the 9:16 window
    that captures the most detail is chosen, as a single static position.
    Only genuinely featureless footage stays centred. opencv-python is an
    *optional* dependency; without it reframing degrades to a centre crop and
    the UI says so.
  - **Captions** — real word timings from the transcript are grouped into
    ≤5-word / ≤26-char cues, written as an ASS file with times relative to
    the clip, and burned in by libass. Presets: `clean`, `bold`, `subtitle`,
    `minimal`, `podcast`, `high_contrast`, `pop` (scale-in), `karaoke`
    (the spoken word is highlighted as it is said). Every preset the editor
    offers exists in the engine, and both `render.start` and the editor's
    captions operation reject a preset the engine does not know instead of
    silently rendering something else.
  - **Audio** — every render is treated per `audio_mode`:
    `original` (unchanged), `clean` (80 Hz highpass + `loudnorm` to
    −14 LUFS) or `enhanced` (adds FFT noise reduction). The editor's manual
    gain is applied *after* normalisation so a −12 dB note still means
    −12 dB. The render E2E measures the result with EBU R128 and asserts it
    lands within ±3 LU of −14 LUFS. An unknown mode is rejected before
    scheduling.
  - **Render + QC** — FFmpeg trims, crops, scales to 1080x1920 and encodes
    (H.264 + AAC, faststart). Every render is then **verified**, not assumed:
    the output is fully decoded, probed for exact resolution and duration
    (±10%) and A/V drift, checked for a plausible file size, scanned with
    `blackdetect` for black frames, and measured for black borders. Sampled
    frames are re-detected for faces: a face that touches the frame edge is a
    hard failure (**subject cut off**), not a warning. Caption layout is
    measured from the events that were burned by rendering them over black in
    the final 1080x1920 coordinate space: text outside the safe area, an
    over-tall block or an event that renders nothing fails or flags the
    render. Failures are reported honestly in the UI instead of being
    hidden. Renders, plans and QC verdicts are stored as
    `output/<project_id>/r-<timestamp>-<clip_id>.mp4` + `.json`.
  - **Safety** — `render.start` takes a `clip_id` and resolves the clip
    **server-side** from the stored discovery document, so the UI can never
    dictate its own timing. Only one job runs per project.

- **Editor (Phase 5)**: a non-destructive timeline. The editor never touches
  the source media — it edits an **EDL** (`projects/<id>/edit.json`, schema
  v1, atomic writes) that points at windows of the source.
  - **Operations** — add, trim, split, delete, move/reorder, enable/disable,
    crop (auto / centre / **manual** horizontal position + zoom 1–3×),
    caption preset, per-segment **audio gain** (−40…+20 dB) and **text
    overlays** (`drawtext`, up to 8 per segment). Every operation validates
    against the real source duration and a 0.5 s minimum, so an edit can
    never produce an unrenderable cut.
  - **Undo / redo** — operations are pure functions over a list of segments,
    so history is just snapshots (50 deep). Undo survives a restart.
  - **Edit render** — `edit.render.start` renders every enabled segment
    through the proven Phase 4 pipeline (crop → scale → ASS captions →
    `drawtext` overlays → `volume` gain) and joins them with the concat
    demuxer into one `output/<id>/e-<timestamp>.mp4` + `.json`, then runs the
    same honest QC (resolution, duration, black frames).
  - **Safety** — any edit, undo or redo resets the review verdict to
    *not reviewed*, because the verdict referred to the old cut.

- **Review (Phase 5)**: the human checkpoint before anything can leave the
  machine.
  - Shows the real rendered edit (file, QC verdict, size) plus a **real
    preview frame** extracted by FFmpeg from the rendered file
    (`media.thumbnail`, restricted to files inside the workspace).
  - Shows the cut (each segment, crop and gain), the transcript it was built
    from, and the review history.
  - **Approve / Send back / Reject** with a named reviewer and a note; an
    empty reviewer is refused.
  - **Compliance is honest at every step** — before a check has run the
    screen says `not_evaluated` and lists the remaining publish blockers
    even when the cut is approved; after it has run, the real verdict and
    every check are shown (Phase 7). Nothing is published automatically.

- **Batch processing (Phase 6)**: a persistent job queue so many units of
  work can be lined up and left alone.
  - **Persistent** — every queued job lives in
    `<data_root>/queue/queue.db` (SQLite, WAL). Closing the app, or the
    engine crashing, does not lose the queue: a brand-new engine process
    reloads every job with its exact status. A job that was interrupted
    mid-encode is re-queued from the start with its attempt count and
    measured work time intact.
  - **Control** — pause (a single job or the whole queue), resume, cancel,
    retry a failure, reorder what runs next, and clear finished jobs. Pausing
    a running job is cooperative: the runner stops at its next checkpoint
    (FFmpeg is killed cleanly), the job keeps its queue position, and
    resuming restarts that unit of work — FFmpeg has no resume point, so
    this is stated in the UI rather than pretended away.
  - **Isolation** — one job never blocks the others. A clip that no longer
    exists, a missing transcript or an FFmpeg error fails *that* job with a
    real error code and the worker moves straight on.
  - **Measured throughput** — every job records the wall-clock seconds it
    spent working and the source seconds it processed, so the panel reports
    real figures such as **"3.47x realtime"**. Nothing is extrapolated from
    a progress bar: before anything has finished, the UI says *not measured
    yet* and offers no ETA.
  - **Full resource panel** — CPU, RAM, GPU/VRAM and workspace disk read
    live from the engine (`queue.stats`), with `null` shown as "unknown"
    rather than a fabricated number.
  - **Real work** — the four queueable job types are the production ones
    (`transcribe`, `discover`, `render`, `edit_render`). The engine resolves
    the project and clip itself at dispatch time, so the UI cannot dictate
    its own timings, and interactive renders/transcriptions wait for the
    queue rather than fighting it for the same 4 GB of VRAM.

- **Campaigns + Compliance (Phase 7)**: publishing profiles with a real
  rules engine — the last gate before anything leaves the machine.
  - **Campaign profiles** — platform (TikTok, YouTube/Instagram/Facebook
    Reels, X, LinkedIn, generic), target durations, hashtags, disclosure,
    branding handle, captions-required and the **authorization of the
    footage** (own / licensed / authorized / unknown). Projects attach to a
    campaign and both documents always agree.
  - **Real compliance verdicts** — the engine evaluates the rendered cut
    against the campaign (render present, QC, resolution, duration within
    the campaign's targets ±2 s, captions, branding overlay, disclosure,
    footage authorization, human review) and reports PASSED / WARNING /
    HUMAN_REVIEW_REQUIRED / FAILED. The verdict is severity-ordered, so one
    FAIL can never hide behind a WARNING.
  - **UNKNOWN footage cannot be waved through** — unknown authorization maps
    to HUMAN_REVIEW_REQUIRED, and only a recorded human override (named
    author + reason, kept with the machine verdict it overrode) can allow
    publishing. Overrides accumulate in a history and survive re-runs.
  - **Honest UI** — the Campaigns page manages profiles; the Review page
    shows the verdict, every individual check, `publish_ready` and any
    override, with run-now and override actions. Before a check has run,
    compliance is still honestly `not_evaluated`.

- **YouTube publishing (Phase 8)**: upload a completed render as an
  unlisted/private/public video — the first networked feature, built with
  the same honesty rules as everything else.
  - **Cryptographically local credentials** — the OAuth refresh token is
    stored ONLY in a Windows DPAPI blob (`<data_root>/secrets/`), tied to
    the current Windows user and unreadable on any other machine or
    account; it is never written as plaintext and never logged.
  - **`Connected` is earned, not claimed** — the status comes from a real
    token refresh against Google; a grant that merely decrypts shows
    "token not verified" and the engine refuses to publish in that state.
  - **Real loopback OAuth** — the engine opens a random local port,
    verifies the `state` parameter server-side, and exchanges the code at
    Google's token endpoint (placeholder secret is pasted with the
    production credentials before first use).
  - **Resumable uploads** — 2 MiB chunks, 5xx retry with backoff, resume
    offsets taken from the server's `308 Range` responses, session-expiry
    detection, live progress and cancel as a regular job.
  - **Metadata enforced up front** — required title, private by default,
    tag/length vocabularies validated before anything uploads, COPPA
    self-declaration included; the upload queues as a cancellable job and
    the poll reports `processed / failed / processing / timeout` honestly.

- **Automatic posting (Phase 9)**: let the engine publish eligible renders
  on a schedule of rules instead of clicks — designed so it cannot surprise
  you.
  - **Ships OFF, confirmed server-side** — the master switch is `enabled:
    false` in `safe` mode out of the box. The engine refuses `full` mode
    unless the RPC carries `confirm_full: true`, so no stray update or
    script can arm unattended posting.
  - **Safe / Semi / Full** — safe evaluates and reports, never publishes;
    semi publishes one candidate only after you press Confirm for that
    batch; full publishes every eligible candidate up to the daily budget.
  - **The same rules as a manual publish** — a candidate only counts as
    eligible when YouTube is truly connected (verified refresh), the
    enrolled render exists on disk, the metadata passes the upload
    validator, and the Phase 7 compliance verdict is publish-ready (which
    covers failed QC, missing review approval and unknown footage
    authorization).
  - **Hard limits** — max posts per day (default 3), a minimum interval
    between posts (default 60 min) and a retry cap per candidate (default
    2), all evaluated from an append-only history that survives restarts.
    Blocked candidates show WHY and are never silently retried.

- **Clip Workflow (Phase 11, one-click production)**: the primary
  workflow. Drop or pick a video, press **START AI PROCESSING**, and the
  engine runs the EXISTING pipeline end-to-end inside a persistent batch
  queue job (`oneclick.start` → `autoproduce`): import → transcription
  (Whisper) → clip discovery with AI scoring + dedup → auto-select the
  best N clips → 9:16 render with captions and QC → compliance check. One
  failed clip render fails ALONE; stage progress is mapped into real job
  progress (never extrapolated) and the setup page shows a plain-language
  stage checklist driven by the engine's own status messages.
- **Review (Phase 11)**: the content review center. `reviewhub.list`
  aggregates every rendered clip across projects from EXISTING records
  (render status, review decisions, compliance, the publish index) with
  filters Ready for review / Approved / Rejected / Failed / Published.
  Each clip opens a studio view with REAL playback (media_kit / libmpv),
  AI score + component breakdown + transcript context, the QC/compliance
  verdicts, and actions: Approve / Reject (with note, persisted via
  `reviewhub.decide`, engine-restart safe) / Reset to review / Open output
  folder (engine-validated workspace path only). Rejected clips are kept
  on disk — nothing is silently deleted. Automatic posting stays OFF;
  publishing remains the existing human-confirmed YouTube flow.
- **Analytics (Phase 10)**: a real local metrics dashboard (not a locked
  placeholder).
  - **What it reports** — project totals and their stage (imported /
    transcribed / discovered / rendered / published), number of queue jobs
    completed, failed and retried, and disk usage of every workspace
    folder + free space. Nothing is extrapolated: a field with no data is
    shown literally, not omitted.
  - **Snapshot** — `analytics.get` recomputes from real sources every call
    (cheap: one queue read + per-project JSON), then rewrites
    `<data_root>/analytics/summary.json` ONLY when the material metrics
    actually changed — so the dashboard never goes stale and never churns.
  - **Benchmark suite** — `python engine\tests\benchmark.py` measures real
    engine boot time, RPC latency percentiles, project/queue lifecycles,
    analytics recompute cost and a 1-second FFmpeg transcode floor; results
    are printed + written to JSON.

## Prerequisites

These are for building/running from source. `LATEST_APPLICATION\NoClip.exe`
already bundles Python, FFmpeg and the models; packaged users can skip this
section.

| Component | Notes |
|---|---|
| Flutter SDK (stable, Windows desktop enabled) | dev machine used: 3.47.5 |
| Visual Studio Community (C++ toolchain) | for `flutter build windows` |
| Python 3.10+ on PATH | `python` / `py -3` / `python3` are probed |
| FFmpeg + FFprobe | `scoop install ffmpeg` (or set paths in Settings) |
| `psutil` (optional but recommended) | `python -m pip install -r engine/requirements.txt` |
| `faster-whisper` (Phase 2) | same requirements file; pulls in `ctranslate2` |
| `llama-cpp-python` (optional, Phase 3) | `python -m pip install -r engine/requirements-llm.txt` |
| `opencv-python` (optional, Phase 4) | `python -m pip install -r engine/requirements-vision.txt` |

## Network access

Phase 2 introduces the app's first network use, and it is explicit:
transcribing with a Whisper model that is not yet on disk downloads it from
Hugging Face once (into `<data_root>/models/stt/`), visible in the job
progress and the engine log. Phase 3 adds exactly one more, same policy:
the first AI-scored discovery downloads `Qwen3-0.6B-Q8_0.gguf` (~610 MB)
from the official Qwen Hugging Face repo, verifies its published sha256,
and records a manifest — all shown as download progress in the UI. Phase 4
adds the smallest of the three: the first render downloads
`face_detection_yunet_2023mar.onnx` (232 KB, MIT) from the OpenCV Zoo
repository and verifies its Git-LFS sha256 before use. All three models run
100% locally; no transcript text ever leaves the machine.

## Run (development)

```powershell
flutter run -d windows
```

## Run (built exe)

```powershell
flutter build windows
build\windows\x64\runner\Release\NoClip.exe
```

The exe finds the engine by walking up from its location to
`engine\engine.py`; override with the `AI_CLIPPER_ENGINE` env var.
Python override: `AI_CLIPPER_PYTHON` or `python_path` in settings.

## Tests

```powershell
python engine\run_tests.py          # 806 unit tests (Milestone H)

python engine\tests\benchmark.py    # real numbers: boot latency, RPC percentiles, FFmpeg floor
python engine\tests\smoke_test.py   # integration smoke suite, real engine spawn
python engine\tests\transcription_e2e_test.py   # real-speech E2E (ffmpeg + faster-whisper)
python engine\tests\llm_e2e_test.py             # real Qwen3 scoring E2E (downloads ~610 MB once)
python engine\tests\render_e2e_test.py         # 34 checks: real 1080x1920 render E2E, every
                                               #  caption preset, measured -14 LUFS loudness
python engine\tests\face_reframe_e2e_test.py   # real-face E2E: moving face -> YuNet track ->
                                               #  moving crop -> QC, re-detected independently
python engine\tests\oneclick_e2e_test.py       # ONE-CLICK workflow E2E with real speech:
                                               #  transcribe -> discover -> render -> QC ->
                                               #  review hub -> approve -> second video
                                               #  (measured speed; skips without SAPI/STT)
python engine\tests\editor_e2e_test.py         # real EDL -> render -> join E2E (pixels + audio measured)
python engine\tests\queue_e2e_test.py          # real queue E2E: pause/resume/cancel/retry/reorder + restart
python engine\tests\compliance_e2e_test.py     # Phase 7 E2E: campaign -> attach -> evaluate -> override -> publish_ready
python engine\tests\publishing_e2e_test.py     # Phase 8 E2E: real engine loopback connect -> token exchange -> publish gate (local test servers)
python engine\tests\full_chain_e2e_test.py      # full cross-phase chain: real speech -> import -> transcribe -> discover -> render
flutter analyze                     # static analysis
flutter test                        # 176 Dart tests (unit + widget)
```

The smoke test exercises the complete Phase 1–9 API over a real
subprocess, including a genuine FFmpeg encode, an import/extract/library
round-trip and a real joined edit render. The editor E2E renders a cut twice
(once with a text overlay and −12 dB, once without) and measures the
difference: >30 000 differing pixels confined to the overlay band and
−12.02 dB of measured audio RMS. The queue E2E drives real renders through
the whole control surface — pausing a job mid-encode and resuming it into a
finished 1080x1920 file, cancelling a queued job before it starts, retrying
that job into a real render, reordering pending work and watching the run
order change, proving one bad job fails alone, and killing the engine with
work still queued so a new process picks it up — then reports the measured
throughput (e.g. 120 s of source video in 34.6 s of work = **3.47x
realtime**). The transcription E2E generates real speech (Windows SAPI),
wraps it in an mp4, and asserts the transcript contains the spoken words.

## Documentation

- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — step-by-step how to use the app end to end
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — system design & boundaries
- [docs/ENGINE_PROTOCOL.md](docs/ENGINE_PROTOCOL.md) — JSON line protocol spec
- [docs/PHASES.md](docs/PHASES.md) — 10-phase plan and current status
- [docs/MODELS.md](docs/MODELS.md) — AI model policy and license verification
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) — workflows, conventions, security notes
- [docs/MILESTONE_H1_FINAL_REPORT.md](docs/MILESTONE_H1_FINAL_REPORT.md) — current release decision and evidence
- [docs/MILESTONE_H1_RELEASE_CHECKLIST.md](docs/MILESTONE_H1_RELEASE_CHECKLIST.md) — every beta gate and its status

## Privacy

NoClip is local-first. Media, transcripts, edits, queue state and rendered
clips stay in the workspace on this machine. Network access is limited and
explicit: one-time model downloads, research searches the user starts,
YouTube OAuth/upload/analytics after the user connects an account, and no
telemetry. Credentials stay DPAPI-encrypted on this machine, every upload is
a visible cancellable job, and automatic posting is **off by default by
design**. Full automation requires an explicit confirmation enforced by the
engine, and it still only publishes candidates that passed human review and
compliance.
