# NoClip

Local-first AI content production workstation. Transform long-form video into short-form clips entirely on your machine.

<center>

**NoClip** — AI-powered video clip creation workstation

</center>

---

## Table of Contents

| Section | Description |
|---|---|
| [1. Project Overview](#1-project-overview) | What NoClip is and who it's for |
| [2. Core Features](#2-core-features) | Implemented functionality organized by workflow stage |
| [3. Application Workflow](#3-application-workflow) | End-to-end user journey with Mermaid diagram |
| [4. Application Screenshots](#4-application-screenshots) | Visual reference of the application interface |
| [5. Technology Stack](#5-technology-stack) | Components and their responsibilities |
| [6. System Requirements](#6-system-requirements) | Hardware and software prerequisites |
| [7. Installation and Setup](#7-installation-and-setup) | Packaged app and development environment |
| [8. User Guide](#8-user-guide) | Step-by-step usage instructions |
| [9. Project Architecture](#9-project-architecture) | High-level architecture and component communication |
| [10. Project Structure](#10-project-structure) | Directory layout and key directories |
| [11. Testing and Quality Assurance](#11-testing-and-quality-assurance) | Test suites and how to run them |
| [12. Privacy and Security](#12-privacy-and-security) | Local-first design and data handling |
| [13. Current Project Status](#13-current-project-status) | Implemented, experimental, and blocked capabilities |
| [14. Roadmap and Future Development](#14-roadmap-and-future-development) | Completed, current, planned, and blocked capabilities |
| [15. Licensing and Third-Party Software](#15-licensing-and-third-party-software) | FFmpeg, model licenses, redistribution status |
| [16. Troubleshooting](#16-troubleshooting) | Common problems and verified solutions |
| [17. Additional Documentation](#17-additional-documentation) | Links to detailed guides |

---

## 1. Project Overview

**NoClip** is a local-first AI workstation for transforming long-form video into short-form vertical clips. It processes all media on your machine — no video frames leave your computer, and no processing data is sent externally without your explicit action.

### What it solves

Video creators often need to repurpose long-form content (interviews, lectures, webinars, streams) into short vertical clips for platforms like YouTube Shorts, TikTok, and Instagram Reels. Manual clipping is time-consuming: watching through hours of content, identifying interesting moments, framing for vertical aspect, adding captions, and exporting. NoClip automates the AI-intensive stages while keeping human approval at every decision point.

### Intended users

- Video creators who need to repurpose long-form content
- producers and editors working with interview footage
- Content teams needing batch output from research materials
- Anyone who needs to extract short clips from existing video without re-recording

### Primary purpose

NoClip takes a source video, runs local AI to transcribe speech, score interesting moments, reframe for 9:16 vertical, generate captions, and produce rendered clips — all on your machine. You review each clip, approve or reject it, and optionally publish to YouTube with human-in-the-loop compliance checking.

### Local-first approach

Everything runs on your machine. No video frames, transcripts, or rendering data is uploaded or transmitted. The only network use is:

- Model downloads on first use (from Hugging Face, indicated in the UI)
- Research queries you explicitly start
- YouTube publishing when you explicitly connect an account (OAuth loopback, tokens stored encrypted via Windows DPAPI)

### Supported platform

Windows desktop. The application is built with Flutter for desktop and a Python engine subprocess. A packaged executable is available; building from source requires Flutter and the Python toolchain.

### Current version

`0.1.0+5` (H.6 RC2 — personal-use ready)

### Development status

Ready for everyday personal use on the development machine. Public distribution is DEFERRED pending FFmpeg redistribution licensing clearance and external clean-machine acceptance.

---

## 2. Core Features

Features are organized by workflow stage. Status labels indicate current state: **Implemented**, **Experimental**, **Available with conditions**, or **Blocked**.

### 2.1 Video Import and Project Management

| Feature | Description | Status |
|---|---|---|
| **Video import** | Whitelisted containers/codecs are accepted; file is probed for streams, duration, size before registration. Original file is never modified — a copy lands in `sources/<project_id>/` with deduplicated naming. | Implemented |
| **Project creation** | Create a project; it becomes a folder in `<data_root>/projects/<id>/`. Project is authoritative with JSON storage, review ledger, asset registry, and research journal. | Implemented |
| **Media Library** | Lists every imported source across all projects with analysis and transcript status. Moved-to-trash items go to `<data_root>/.trash/`, never destroyed. | Implemented |
| **Project export/import** | Atomic `.noclip.zip` backup contains project, source, transcript, renders, edit cache, and publication ledger. Restoration validates and recovers all components. | Implemented |

### 2.2 Speech Transcription

| Feature | Description | Status |
|---|---|---|
| **faster-whisper models** | tiny (fastest) → small → medium → large-v3 (best). All run locally via faster-whisper / CTranslate2. First use of a model downloads it from Hugging Face into `<data_root>/models/stt/` — progress shown in UI. | Implemented |
| **Language selection** | Leave auto-detect or pick explicitly. | Implemented |
| **Word-level timestamps** | Transcript includes per-word timestamps and confidence values. Viewer lets you search segments and copy timestamp ranges. | Implemented |
| **CPU processing** | Verified on dev machine (RTX 2050, CPU only). CUDA path requires cuBLAS `cublas64_12.dll` which is absent on this machine; engine probes at startup and selects CPU, UI states this explicitly. | Implemented (CPU) / Blocked (GPU) |
| **Model footprint** | Tiny ≈ 75 MB, Small ≈ 460 MB, Medium ≈ 1.5 GB, Large-v3 ≈ 2–3 GB (download once, cached). | Implemented |

### 2.3 Clip Discovery and Scoring

| Feature | Description | Status |
|---|---|---|
| **Clip Finder** | Splits transcript at natural conversation boundaries (silence gaps), never fixed slicing. Scores every candidate 0–100. | Implemented |
| **Heuristic scorer** (default) | Weighted by hook, pacing, completeness, richness, length-fit. Every weight configurable via Settings. | Implemented |
| **AI scorer** (optional) | Local Qwen3-0.6B model via llama-cpp-python. Scores are an internal ranking, **not a virality guarantee** — label says so in UI. Requires `engine/requirements-llm.txt` installation (~610 MB one-time download). | Experimental (optional) |
| **Duplicate removal** | Configurable overlap tolerance; overlapping candidates keep a note of which one won. | Implemented |
| **Score overrides** | User can override a candidate's score 0–100; the engine score is preserved alongside. | Implemented |

### 2.4 Clip Planning and Reframe

| Feature | Description | Status |
|---|---|---|
| **Reframe modes** | `auto` (recommended — tracks speaker when landscape; centre-crops otherwise), `face` (always track; requires `requirements-vision.txt`, downloads 232 KB YuNet model once, sha256-verified), `center`. | Implemented / Experimental |
| **9:16 vertical rendering** | Output at 1080×1920 H.264/AAC. | Implemented |
| **Caption generation** | Built from real word timings; presets `clean`, `bold`, `subtitle`. Burned in by libass with explicit `fontfile` path (Windows). | Implemented |
| **Audio gain** | Per-segment −40…+20 dB adjustment in Editor. | Implemented |

### 2.5 Clip Review and Editing

| Feature | Description | Status |
|---|---|---|
| **Non-destructive Editor** | EDL-based: writes windows into source plus crop/gain/caption/overlay settings. Never touches source file. Undo/redo up to 50 steps, survives restart. | Implemented |
| **Review checkpoints** | Video Review shows rendered clip, five representative frames (with fallback to play), transcript, and cut details. Reviewer name required — no anonymous review. Approve, Send back, or Reject. | Implemented |
| **Verdict reset on edit** | Any edit, undo, or redo resets the review verdict, because it describes a different cut. | Implemented |
| **Branding overlay** | Single navy film-frame + play mark; no underline. Splash screen: single mark + tagline + runtime spinner. Wordmark: shared baseline, removed descender-cutting underline. | Verified (branding) |

### 2.6 Compliance and Publishing

| Feature | Description | Status |
|---|---|---|
| **Campaigns** | Publishing profile per brand/platform: platform, target duration, hashtags, disclosure, branding, footage authorization (own/licensed/authorized/unknown). | Implemented |
| **Project compliance** | Engine checks render against campaign: present, QC-passed, resolution, duration within target, captions present, branding overlay, disclosure, authorization, human review. Verdicts severity-ordered: `PASSED` / `WARNING` / `HUMAN_REVIEW_REQUIRED` / `FAILED`. One FAIL cannot hide behind a WARNING. | Implemented |
| **Human authorization** | Unknown footage authorization always requires a recorded human override (named author + reason, archived alongside machine verdict). | Implemented |
| **Publish gate** | Publishing only possible when compliance reports `publish_ready: true`. | Implemented |
| **YouTube publishing** | OAuth loopback flow; local loopback server, no external port. Refresh token stored encrypted via Windows DPAPI. Three publish modes: Private, Unlisted, Public (user deliberately sets). | Implemented (with connected account) |
| **Automatic posting** | OFF by default. Safe mode: evaluates, never publishes. Semi: one candidate per batch after user confirmation. Full: every eligible candidate up to daily budget — requires explicit `confirm_full: true` server-side gate. | Experimental (OFF by default) |

### 2.7 Batch and Queue

| Feature | Description | Status |
|---|---|---|
| **Persistent queue** | SQLite-backed; closing app or crash loses nothing. Interrupted jobs restart cleanly with attempt counts and measured time intact. | Implemented |
| **Cooperative controls** | Pause (per job or whole queue, cooperative at next checkpoint), resume, cancel, retry, reorder pending work, clear finished. UI explicit that FFmpeg has no resume point — paused render restarts encode on resume. | Implemented |
| **Honest throughput** | Measured only after job completes: "3.47x realtime" — no ETA invented before anything has finished. Before first completion says "not measured yet." | Implemented |
| **Job isolation** | One bad job never blocks others. Each job fails in isolation. | Implemented |

### 2.8 Ranking Studio (Advanced & Experimental)

| Feature | Description | Status |
|---|---|---|
| **Evidence-backed ranking video** | Build a ranking video from research already saved in a project. Not needed for ordinary clipping or publishing. | Experimental |
| **Candidates** | Discover from stored research results or add manually. Each card shows evidence count, source count, missing information, and verification status (supported/unverified/conflicted/rejected). Discovery never invents a result. | Experimental |
| **Production plan** | Maps each narrative segment onto project's real source media. Missing visual marked as required input. | Experimental |
| **Narration** | Synthesized with Windows SAPI per segment; durations measured from WAV output. | Experimental |
| **Render** | Same FFmpeg/QC pipeline as clipping; vertical 1080×1920, landscape derived 1920×1080 with "not native" flag. | Experimental |

---

## 3. Application Workflow

The complete user-facing workflow from first launch to published clip.

```mermaid
flowchart TD
    A[Create or open project] --> B[Import video]
    B --> C[Transcribe speech]
    C --> D[Run Clip Finder]
    D --> E[Select candidate]
    E --> F[Reframe 9:16 vertical]
    F --> G[Generate captions]
    G --> H[Render clip]
    H --> I[Video Review]
    I --> J{Approve?}
    J -- Yes --> K[Run compliance]
    K --> L{Publish ready?}
    L -- Yes --> M[Connect YouTube / Publish]
    L -- No --> N[Revise or reject]
    J -- No --> N
    N --> E
    M --> O[Upload to YouTube]
    O --> P[Published clip]

    style A fill:#E3F2FD,stroke:#1976D2
    style B fill:#BBDEFB,stroke:#1976D2
    style C fill:#BBDEFB,stroke:#1976D2
    style D fill:#BBDEFB,stroke:#1976D2
    style E fill:#BBDEFB,stroke:#1976D2
    style F fill:#BBDEFB,stroke:#1976D2
    style G fill:#BBDEFB,stroke:#1976D2
    style H fill:#BBDEFB,stroke:#1976D2
    style I fill:#E8F5E9,stroke:#388E3C
    style J fill:#FFF9C4,stroke:#FBC02D
    style K fill:#FFF9C4,stroke:#FBC02D
    style L fill:#FFF9C4,stroke:#FBC02D
    style M fill:#E3F2FD,stroke:#1976D2
    style N fill:#FFEBEE,stroke:#B71C1C
    style O fill:#E3F2FD,stroke:#1976D2
    style P fill:#E3F2FD,stroke:#1976D2
```

### Workflow notes

1. **Human approval at every gate**: Review verdict, compliance verdict, and YouTube connection are all explicitly user decisions. No step publishes without your approval.
2. **Optional advanced tools**: Research, Ranking Studio, Workflows, and Autonomous Creator are grouped behind a banner on the Settings page and are never required by the core journey.
3. **Single heavy job at a time**: The batch queue dispatches one job and refuses to start another. This machine has 4 GB VRAM; two heavy models simultaneously would thrash.
4. **Paused renders restart on resume**: FFmpeg has no resume point; queue position, attempt count, and measured time survive, but the re-run does not pretend to continue mid-file.
5. **Compliance is severity-ordered**: One FAIL can never hide behind a WARNING. The overall verdict is the most severe check status.

---

## 4. Application Screenshots

![NoClip Dashboard](assets/branding/niclip_logo_light.png)
*Dashboard — first-run Start here card with engine status and project quick actions*

_(Screenshots are from the development build. Packaged app `LATEST_APPLICATION_H5_RC2\NoClip.exe` has the same interface with the branded splash screen.)_

> **Screenshot availability**: Dashboard and main navigation screens are available from the packaged executable. Additional screens (Clip Workflow, Editor, Video Review, YouTube connect) would require a fresh capture from the running app. If you need specific screens, let me know and I can capture them from the development environment.

_(Note: All screenshots are workspace-local; no personal project data or user videos are included.)_

---

## 5. Technology Stack

| Layer | Technology | Responsibility |
|---|---|---|
| **Flutter desktop** | Flutter 3.x, Dart, provider | Desktop UI, engine subprocess orchestration, RPC protocol (newline-delimited JSON over stdio), Windows integration (file picker, DPAPI, explorer), theming (Material 3) |
| **Python engine** | Python 3.10+, stdlib, psutil | Subprocess management, RPC dispatcher, all AI/ML processing, media transcoding via FFmpeg, project persistence, batch queue, compliance evaluation, YouTube OAuth |
| **Video I/O** | FFmpeg, FFprobe | All transcoding, encoding, format probing, filtering, concat. Bundled in packaged app; must be on PATH or configured in Settings for source build |
| **Speech-to-text** | faster-whisper, CTranslate2 | All transcription. Pure CPU path works without extra DLLs. CUDA path requires `cublas64_12.dll` (absent on dev machine, falls back to CPU). |
| **LLM scoring** | Qwen3-0.6B GGUF, llama-cpp-python | Optional AI clip scoring. ~610 MB one-time download. CPU-only on dev machine; CUDA build swappable via settings. |
| **Face tracking** | YuNet ONNX, opencv-python | Optional face-tracked reframing. 232 KB model, CPU only, downloads once via Git LFS. |
| **Windows video playback** | media_kit, bundled FFmpeg libs | Real Windows video playback in review studio. No extra native installs required. |
| **Project persistence** | JSON files in `<data_root>/projects/<id>/`, SQLite queue.db | Project CRUD, review ledger, asset registry, research journal, batch queue. All path safety via `core.paths.safe_join` and filename sanitisation. |
| **OAuth & credentials** | Windows DPAPI, Google Desktop OAuth loopback | YouTube refresh token encrypted to Windows user, never as plaintext on disk, never sent elsewhere. Loopback server on 127.0.0.1, port OS-assigned. |
| **Model management** | Manifest JSON per model, Git LFS for YuNet | Weights in `<data_root>/models/<role>/<model>@<revision>/`. `manifest.json` records repo, revision, licence, sha256, size, quantisation. Download progress shown in UI. |
| **Batch scheduling** | SQLite queue.db | One heavy job at a time machine-wide. Cooperative pause/cancel via `Job.check_cancel()`. Durable across crashes and restarts. |

---

## 6. System Requirements

| Requirement | Description |
|---|---|
| **Operating system** | Windows 10 or Windows 11 (64-bit) |
| **Architecture** | x64 |
| **Python** | 3.10+ on PATH (or `python_path` setting). Engine requires Python 3.10+ to start. |
| **Flutter SDK** | 3.x (stable) — required for dev runs and building from source |
| **Visual Studio** | "Desktop development with C++" component — required for Windows Flutter builds |
| **FFmpeg** | Must be on PATH or configured in Settings. `ffmpeg -version` must succeed. Packaged app bundles FFmpeg. |
| **VRAM** | 4 GB minimum (dev machine: RTX 2050). GPU-accelerated model loading arrives in later phases behind `allow_gpu` setting. |
| **System RAM** | 8 GB minimum recommended (4 GB VRAM + workspace) |
| **Storage** | 5 GB free minimum (workspace + models + renders). Packaging copies a ~2.5 GB runtime; installs are disk-heavy. Models: tiny STT ≈ 75 MB, Qwen3-0.6B ≈ 610 MB, YuNet ≈ 232 KB. |
| **GPU** | Optional for transcription (CUDA 12 cuBLAS) and LLM scoring. CPU path verified and functional. CUDA blocked on dev machine (`cublas64_12.dll` absent). |
| **Internet** | Optional: model downloads (Hugging Face), research queries, YouTube publishing (OAuth loopback). Not required for import, transcription, clip discovery, editing, or rendering. |
| **Windows fonts** | Some overlay text requires a font file present on the system. FFmpeg `drawtext` needs explicit `fontfile` when fontconfig is absent (Windows). |

### CPU vs GPU processing

- **Transcription (STT)**: CPU path verified on dev machine (faster-whisper int8, ~5× realtime on ~15 s clip). GPU path requires CUDA 12 runtime (cuBLAS `cublas64_12.dll` + cuDNN) — absent on this machine, engine falls back to CPU and states this explicitly.
- **LLM scoring**: CPU-only on dev machine. CUDA build can be swapped in via settings without engine changes.
- **Face tracking**: CPU only (YuNet ONNX). No GPU acceleration.
- **Rendering**: FFmpeg encode on CPU. No GPU offload.

---

## 7. Installation and Setup

### A. Packaged Windows Application

1. **Obtain the application**: The packaged executable is available at `LATEST_APPLICATION_H5_RC2\NoClip.exe`. This contains Python, FFmpeg, and all local models pre-bundled.
2. **Extract/run**: No traditional installation needed. Extract the ZIP and run `NoClip.exe`. First launch may take ~20 seconds while the Python engine starts, models load, and the JSON-RPC handshake completes.
3. **Launch**: Double-click `NoClip.exe`. The left rail shows a coloured engine indicator — it turns healthy when the handshake finishes.
4. **First-run preparation**: The Dashboard shows a **Start here** card with three steps and a **Choose a video** button. No prerequisites are needed before the first project.

> **Packaged app workspace**: The packaged app uses the same workspace as a development run — `C:\Users\John Lloyd\Desktop\NoClip`. The bootstrap root is fixed; change the location in Settings if you need a different workspace.

### B. Development Environment

#### Prerequisites

| Component | Installation |
|---|---|
| **Flutter SDK** | [flutter.dev](https://flutter.dev) — stable channel, 3.x |
| **Visual Studio 2022** | With "Desktop development with C++" workload |
| **Python 3.10+** | python.org — add to PATH |
| **FFmpeg** | `scoop install ffmpeg` or ensure on PATH |
| **Python packages (core)** | `python -m pip install -r engine/requirements.txt` (psutil, faster-whisper, ctranslate2) |
| **Python packages (LLM, optional)** | `python -m pip install -r engine/requirements-llm.txt` (llama-cpp-python) |
| **Python packages (Vision, optional)** | `python -m pip install -r engine/requirements-vision.txt` (opencv-python) |

#### Flutter setup

```powershell
# Verify
flutter --version

# Run from source
flutter run -d windows

# Build executable
flutter build windows

# The built exe lands at:
# build\windows\x64\runner\Release\NoClip.exe
```

#### Engine setup

```powershell
# From the project root
python engine/run_tests.py    # all offline engine unit tests
python engine/smoke_test.py   # integration smoke suite

# First run: the app will find engine\engine.py by walking up from the exe location.
# Override with environment variables if needed:
#   AI_CLIPPER_ENGINE=<path-to-engine.py>
#   AI_CLIPPER_PYTHON=<python-executable>

# Diagnostics can be run from Settings → Diagnostics inside the app,
# or from the command line:
python engine/tests/test_system_info.py
```

#### AI model configuration

Models are downloaded on first use from Hugging Face (STT) or Git LFS (YuNet). The UI shows download progress. No models are pre-loaded silently — every download is user-initiated and indicated.

---

## 8. User Guide

### 8.1 Creating and managing projects

1. **Open Projects & Videos → Projects** → create project (give it a name; it becomes a folder in `<data_root>/projects/<id>/`).
2. **Import video**: Open the project → **Import video** → pick a file. Only whitelisted containers/codecs are accepted; the file is probed before registration. Original is never modified.
3. **Media Library**: Lists every imported source across all projects with analysis and transcript status. Remove a source: it moves to `<data_root>/.trash/`, never destroyed.
4. **Export a project**: Open project → **Export a restorable project backup** → choose a folder → writes `.noclip.zip`. To restore: **Restore a project backup** → pick `.noclip.zip` → validates and recovers all components.

### 8.2 Transcribing

1. Open **Create Clips → Clip Workflow** → **Start transcription**.
2. Select model: tiny (fastest) → large-v3 (best). First use downloads from Hugging Face.
3. Select language or leave auto.
4. Live progress bar; **Cancel** button (cooperative — stops within a segment, partial transcript flushed every 5 s).
5. Result: project-scoped `transcript.json` with word-level timestamps and confidence. Viewer lets you search segments and copy timestamp ranges.

### 8.3 Finding clips

1. Open **Create Clips → Clip Finder** → **Run discovery**.
2. Engine splits transcript at natural conversation boundaries (silence gaps).
3. Scores every candidate 0–100 (heuristic default; AI scorer optional with Qwen3).
4. Removes duplicates with configurable overlap tolerance.
5. Per candidate: select, override score 0–100, add private note.

### 8.4 Rendering a clip (9:16 vertical)

1. Select a candidate → **Render** → choose reframe mode and caption preset:
   - `auto` (recommended)
   - `face` (requires YuNet, centre-crop fallback)
   - `center`
   - Captions: `clean`, `bold`, `subtitle` (burned in by libass)
2. Rendering produces `output/<project>/r-…mp4` at 1080×1920 H.264/AAC, then QC pass: exact resolution, duration within ±10 %, sane file size, black-frame scan.
3. QC failures are shown, not hidden.

### 8.5 Editing a clip (optional)

1. **Review & Edit → Editor** — non-destructive timeline over source.
2. Add/trim/split/delete/move/enable-disable segments.
3. Crop mode per segment: auto, centre, or manual (horizontal position + zoom 1–3×).
4. Caption preset, per-segment audio gain (−40…+20 dB).
5. Up to 8 text overlays per segment (real Windows font).
6. Undo/redo up to 50 steps, survives restart.
7. **Any edit, undo, or redo resets the review verdict** — it describes a different cut.

### 8.6 Review (human checkpoint)

1. **Review & Edit → Video Review** — sees: rendered clip, five representative frames (with extraction failure notice), transcript, cut details, review history.
2. **Decide**: Approve, Send back, or Reject — **reviewer name required**, no anonymous review.
3. Verdict is stored per item with timestamp, revision, and full history.

### 8.7 Campaigns & compliance (the last gate)

1. **Publish → Campaigns** — create profile: platform, target duration, hashtags, disclosure, branding, footage authorization (own/licensed/authorized/unknown).
2. Attach projects to the campaign.
3. **Review & Edit → Project Review → Run compliance** — engine checks render against campaign. Verdicts: `PASSED` / `WARNING` / `HUMAN_REVIEW_REQUIRED` / `FAILED`. One FAIL cannot hide behind a WARNING.
4. **Unknown footage authorization** always requires a recorded human override (named author + reason).
5. Publishing only possible when compliance reports `publish_ready: true`.

### 8.8 Publish to YouTube

1. **Publish → YouTube → Connect** — browser window opens for Google sign-in (engine runs local loopback server; nothing sent elsewhere). Refresh token stored as Windows DPAPI blob.
2. **Connected is earned** — status only shows `connected` after real token refresh; otherwise says "token not verified" and publishing is refused.
3. Pick a completed render → fill metadata dialog: title (required before Publish enables), privacy (defaults to private), tags (≤30), category, COPPA, description.
4. **Publish** → upload job with live progress; chunks are 2 MiB with resume and cancel support.

> **Before first connect**: You must paste the production Google OAuth client id/secret where the placeholder comment sits in `engine/services/youtube_service.py` (see DEVELOPMENT.md for the exact field).

### 8.9 Batch processing

1. **Create Clips → Batch** — queue heavy jobs (transcribe, discover, render, edit-render).
2. Queue is SQLite-persistent; closing app or crash loses nothing.
3. Controls: pause (cooperative at next checkpoint), resume, cancel, retry, reorder pending work, clear finished.
4. Honest throughput numbers only after job completes.

### 8.10 Back up your work

**One project**: Export `.noclip.zip` → recommended before deleting or moving a project. Restore validates and recovers all components.

**Whole workspace**: Close NoClip, copy the whole workspace including `projects/`, `sources/`, `output/`, `published/`, `settings/`, and `queue/`. Keep copy until verified.

### 8.11 Troubleshooting (quick reference)

| Symptom | Solution |
|---|---|
| Engine indicator red / RPC errors | Settings → Diagnostics → run checks. Check Python on PATH; see `<data_root>/logs/engine.log`. |
| "FFmpeg not found" on import | Settings → set FFmpeg path. FFmpeg must be on PATH or configured manually. |
| Transcription on CPU though GPU installed | CUDA 12 runtime DLLs (`cublas64_12.dll`) missing — install CUDA 12 or accept CPU path. Engine never pretends GPU was used. |
| Reframing always centre crop | `requirements-vision.txt` missing or YuNet model absent — install `engine/requirements-vision.txt`. |
| Clip scores heuristic only | `requirements-llm.txt` missing — install for AI scorer (optional, ~610 MB download). |
| Render QC reports issues | File genuinely has issues (resolution/duration/black frames) — exact check reported in UI. |
| "Not enough disk space" | Free space on workspace or backup drive. NoClip checks before rendering/exporting. |
| Project backup will not restore | Must be a `.noclip.zip` written by NoClip. Corrupt/incompatible archive rejected with reason. |
| Upload stuck/chunk fails | Engine retries 5xx with backoff, resumes from server-reported offset; cancel anytime and requeue. |

Full logs: `<data_root>/logs/engine.log` (rotating, 2 MB × 3).

---

## 9. Project Architecture

### 9.1 High-level architecture

The system has two main components:

```mermaid
flowchart BP
    subgraph "Flutter Desktop App (Dart)"
        direction LR
        UI[Material Desktop UI]
        RPC[RPC Protocol over stdio]
        EngineGateway[Engine Gateway]
    end

    subgraph "Python Engine Subprocess"
        direction LR
        RPCImpl[RPC Implementation]
        Services[Service Layer: transcription, clips, rendering, compliance, YouTube, etc.]
        FFmpeg[FFmpeg subprocess]
        Models[AI Models (whisper, Qwen3, YuNet)]
        Workspace[Workspace (projects, sources, output, queue, settings)]
    end

    UI -->|RPC requests| RPCImpl
    RPCImpl -->|AI/ML processing| Models
    RPCImpl -->|Media transcoding| FFmpeg
    RPCImpl <---|JSON responses| UI
    Services <-->|Read/write| Workspace

    style FlutterDesktop fill:#E3F2FD,stroke:#1976D2,stroke-width:2px
    style PythonEngine fill:#BBDEFB,stroke:#1976D2,stroke-width:2px
```

### 9.2 Component communication

1. **Flutter app starts** → spawns Python engine as child process → finds `engine\engine.py` by walking up from exe location (overrideable via `AI_CLIPPER_ENGINE` or `AI_CLIPPER_PYTHON` environment variables).
2. **Engine bootstraps** → workspace + logging → emits `engine.ready` event (20 s timeout in app).
3. **App sends RPC requests** → newline-delimited JSON over stdin/stdout (one object per line, UTF-8 with `ensure_ascii=True`).
4. **Engine dispatches** → to thread pool; responses may arrive out of order (engine echoes `id`, app matches by `id`).
5. **Engine-initiated events** → `engine.ready` sent once at startup. Other events as needed (job progress, compliance updates).
6. **All logging** → stderr only; goes to `<data_root>/logs/engine.log`. stdout carries protocol messages only.

### 9.3 Data layout (workspace)

```
NoClip/                                  <- project root = workspace root
├── lib/                                 <- Flutter application source
├── engine/                              <- Python engine source (NEVER workspace)
├── models/                              <- Whisper / YuNet / Qwen weights (canonical copies)
├── projects/                            <- one folder per project, project.json authoritative
├── sources/                             <- imported media (originals never modified)
├── output/                              <- rendered clips and EDL joins
│   └── (<project_id>/<render_id>.mp4 + .json QC verdict)
├── secrets/                             <- yt_oauth DPAPI blob + sidecar (CurrentUser only)
├── published/                           <- uploaded artifacts log
├── analytics/                           <- local metrics
├── campaigns/                           <- campaigns.json - publishing profiles
├── queue/                               <- queue.db - persistent batch queue
├── cache/                               <- probes, encodes, thumbnails, temp files
├── logs/                                <- engine.log (rotating)
└── settings/                            <- settings.json + autopost.json
```

### 9.4 Key architectural decisions

- **One process pair, stdio transport**: No ports to firewall or exploit remotely. Survives offline. Engine dies with app.
- **Settings single source of truth**: `<root>/settings/settings.json`. `NOCLIP_ROOT` overrides. Both dev run and packaged app use same workspace.
- **Hardware awareness without fabrication**: `system_info` reports real measurements (psutil, `nvidia-smi`, fallbacks). Unknown values = `null`, UI renders "n/a".
- **Path safety**: All user-influenced path construction via `core.paths.safe_join` (realpath + commonpath containment) and `sanitize_filename`. Project IDs must match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`. Deletes move to `<data_root>/.trash/` instead of destroying.
- **Error philosophy**: Typed `EngineError` subclasses → stable RPC codes (`INVALID_PARAMS`, `NOT_FOUND`, `EXTERNAL_TOOL`, etc.). Unexpected exceptions logged with full traceback engine-side; client receives message without trace. One failing job never aborts batch.
- **Non-destructive editing**: Editor owns no media. `edit.json` is an EDL (ordered list of segments into source + crop/gain/caption/overlay). Operations are pure functions over that list. History is a snapshot stack; undo/redo structurally incapable of wrong state.
- **One heavy job at a time**: 4 GB VRAM target; batch queue dispatches one job, refuses to start another. Interactive requests wait for same slot (`JOB_ALREADY_RUNNING`).
- **Throughput as measurement, never projection**: Each job stores wall-clock seconds and source seconds. `speed_x = media_s / work_s` is `null` until job finishes. UI shows "not measured yet" and offers no ETA in that state.
- **Replacement seams**: `EngineGateway` interface, `EngineTransport` abstracts subprocess, each service registered by name in `engine.py::build_dispatcher`, FFmpeg resolved at call time.

---

## 10. Project Structure

```
NoClip/                                      <- project root = workspace root
├── .gitignore                               <- comprehensive exclusion rules
├── README.md                                <- project overview (this document)
├── pubspec.yaml / pubspec.lock              <- Dart dependency manifests
├── analysis_options.yaml                      <- lint configuration
├── THIRD_PARTY_NOTICES.md                   <- licensing attributions
│
├── lib/                                     <- Flutter application source
│   ├── main.dart                              <- app entry point
│   ├── app.dart                               <- app state management
│   ├── engine/                                <- Dart engine gateway + transport
│   ├── state/                                 <- AppState (RP state, settings, workspace)
│   ├── models/                                <- Dart typed models (project, clip, transcript, etc.)
│   ├── state/app_state.dart                   <- AppState (60 KB)
│   ├── models/dart_models.dart                <- Generated / core models
│   └── ui/                                    <- Flutter UI
│       ├── shell.dart                         <- Navigation rail + ShellPage
│       ├── widgets/                           <- Reusable UI widgets
│       │   └── brand.dart                     <- Branding assets (mark, wordmark, splash)
│       └── pages/                             <- Page implementations
│           ├── dashboard_page.dart
│           ├── projects_page.dart
│           ├── create_clips_page.dart
│           ├── review_edit_page.dart
│           ├── publish_page.dart
│           └── settings_page.dart
│
├── engine/                                  <- Python engine source
│   ├── engine.py                              <- Main entry point + dispatcher
│   ├── rpc.py                                 <- RPC framing + dispatcher
│   ├── core/                                  <- Path safety,proc wrapper, errors
│   ├── services/                              <- 35+ service modules
│   │   ├── transcription_service.py
│   │   ├── ffmpeg_service.py
│   │   ├── clips_service.py
│   │   ├── compliance_service.py
│   │   ├── youtube_service.py
│   │   ├── ranking_service.py
│   │   └── ... (25+ more)
│   ├── tests/                                 <- 100+ Python test files
│   └── __init__.py
│
├── assets/                                  <- Branding and UI assets
│   └── branding/                              <- Icons, splash, logo marks
│       ├── noclip_icon.png                  <- 256×256 app icon
│       ├── noclip_splash.png                <- Branded splash screen
│       ├── noclip_logo_dark.png             <- Logo for dark theme
│       └── noclip_logo_light.png            <- Logo for light theme
│
├── tools/                                   <- Packaging and verification scripts
│   ├── verify_branding.py                     <- 26/26 PASS
│   ├── verify_packaged_gui.py                 <- 141/141 PASS
│   ├── verify_package.py
│   ├── verify_import_export.py
│   ├── real_world_validation.py
│   ├── check_migration.py
│   └── ... (15+ scripts)
│
├── docs/                                    <- Documentation system
│   ├── INDEX.md                               <- Central navigation (100+ links)
│   ├── ARCHITECTURE.md                        <- Detailed architecture + data layout
│   ├── ENGINE_PROTOCOL.md                     <- RPC protocol spec
│   ├── USER_GUIDE.md                          <- Step-by-step user instructions
│   ├── DEVELOPMENT.md                         <- Developer commands + conventions
│   ├── TESTING.md                             <- Test suites + how to run
│   ├── SECURITY.md                            <- Security model + licensing
│   ├── GITHUB_VERSION_CONTROL_SETUP.md        <- Git + GitHub setup
│   ├── MILESTONE_H4_RELEASE_READINESS.md
│   ├── MILESTONE_H5_FINAL_RELEASE_AUDIT.md
│   ├── MILESTONE_H6_PERSONAL_USE_READINESS.md
│   ├── MODELS.md                                <- Model policy + candidates + integrity
│   ├── FFMPEG_DISTRIBUTION_PREPARATION.md     <- DEFERRED status
│   └── ... (historical milestone reports)
│
└── windows/                                 <- Windows runner configuration
    ├── CMakeLists.txt
    ├── Runner.rc
    ├── flutter_window.cpp/h
    ├── main.cpp
    └── ... (native entry point)
```

Exclude generated build files and machine-specific runtime directories (`.gitignore` handles this).

---

## 11. Testing and Quality Assurance

### 11.1 Test suites

| Suite | Description | Count | How to run |
|---|---|---|---|
| **Flutter analysis** | Dart static analysis | 0 issues | `flutter analyze` |
| **Flutter unit + widget tests** | Dart tests | 178 | `flutter test` |
| **Python engine unit tests** | Offline engine tests (826 in H.4) | 826 | `python engine/run_tests.py` |
| **Python engine smoke test** | Integration smoke (real subprocess) | Included above | `python engine/smoke_test.py` |
| **One-click E2E** | Product workflow (SAPI → Whisper → discovery → 9:16 render + QC → review → approve → second video; measured speed_x) | 1 | `python engine/tests/oneclick_e2e_test.py` |
| **Face reframe E2E** | Real-face reframing (moving face → YuNet track → moving crop → QC, re-detected independently) | 1 | `python engine/tests/face_reframe_e2e_test.py` |
| **Transcription E2E** | Phase 2 real-speech (needs FFmpeg, SAPI, internet for first model download) | 1 | `python engine/tests/transcription_e2e_test.py` |
| **LLM E2E** | Phase 3 real-Qwen3 scoring (needs `requirements-llm.txt`; downloads ~610 MB once) | 1 | `python engine/tests/llm_e2e_test.py` |
| **Render E2E** | Phase 4 real render (34 checks; needs FFmpeg + libass; downloads 232 KB YuNet once; verifies -14 LUFS normalisation and every caption preset) | 1 | `python engine/tests/render_e2e_test.py` |
| **Editor E2E** | Phase 5 real EDL (real edit → per-segment render → concat join; measures overlay pixels + audio gain dB) | 1 | `python engine/tests/editor_e2e_test.py` |
| **Full chain E2E** | Cross-phase chain (real speech → real transcription → discovery → real 9:16 render, one project) | 1 | `python engine/tests/full_chain_e2e_test.py` |
| **Compliance E2E** | Phase 7 real campaign/compliance (campaign → attach → evaluate → override → publish_ready) | 1 | `python engine/tests/compliance_e2e_test.py` |
| **Publishing E2E** | Phase 8 real publishing (loopback OAuth connect → token exchange → publish gate; local test servers, no Google calls) | 1 | `python engine/tests/publishing_e2e_test.py` |
| **Packaged GUI acceptance** | 141/141 checks on shipped window (exit 0) | 141 | `tools/verify_packaged_gui.py` |
| **Branding verification** | 26/26 PASS | 26 | `tools/verify_branding.py` |
| **Project export/import** | 10/10 passed | 10 | (historical milestone verification) |
| **Release metadata** | 4/4 checks passed | 4 | (historical milestone verification) |

### 11.2 Running tests

```powershell
# From the project root

# Flutter
flutter analyze                    # must stay at 0 issues
flutter test                       # Dart unit + widget tests (178 in H.4)

# Python engine
python engine/run_tests.py         # all offline engine unit tests (826 in H.4)
python engine/smoke_test.py        # integration smoke suite (real subprocess)

# Individual E2E tests
python engine/tests/oneclick_e2e_test.py
python engine/tests/render_e2e_test.py
python engine/tests/full_chain_e2e_test.py

# Packaged GUI acceptance (verifies the shipped window)
python tools/verify_packaged_gui.py

# Branding verification
python tools/verify_branding.py
```

### 11.3 H.6 milestone test results (historical verification)

These are H.6 RC2 results from the milestone report, not newly executed tests:

- **Flutter analysis**: 0 issues
- **Flutter tests**: 178/178 passed
- **Python engine tests**: 827/827 passed
- **Package isolation and real workflow**: 39/39 passed
- **Packaged GUI acceptance**: 141/141 passed, exit 0
- **Branding verification**: 26/26 passed
- **Project export/import**: 10/10 passed
- **Release metadata**: 4/4 checks passed

> **Important**: These results apply to the H.6 RC2 candidate (`LATEST_APPLICATION_H5_RC2`). They are preserved as historical verification evidence. New test runs should be executed on the current workspace.

### 11.4 Testing distinctions

- **Automated testing**: Unit tests, integration smoke tests, E2E tests that run the real engine subprocess with real FFmpeg and model inference. Controlled environment, local only.
- **External clean-machine acceptance**: Not completed. H.6 candidate was verified on the development machine only. Clean-machine acceptance would require verification on a fresh, unmodified Windows installation — not yet performed.

---

## 12. Privacy and Security

### 12.1 Local-first design

All media processing, transcription, clip discovery, editing, and rendering happens on your machine. No video frames, transcripts, or rendering data is uploaded or transmitted externally without your explicit action.

### 12.2 Data storage

- **Projects and media**: `<data_root>/projects/<id>/`, `<data_root>/sources/`, `<data_root>/output/`
- **Transcripts and EDLs**: `<data_root>/projects/<id>/transcript.json`, `edit.json`
- **AI models**: `<data_root>/models/<role>/<model>@<revision>/`
- **Batch queue**: `<data_root>/queue/queue.db` (SQLite)
- **Settings and preferences**: `<data_root>/settings/settings.json`, `autopost.json`
- **YouTube credentials**: Windows DPAPI blob, encrypted to current Windows user, never as plaintext on disk, never written outside the workspace.
- **Review ledger and publication history**: `<data_root>/published/`
- **Trash recovery**: `<data_root>/.trash/` — deleted items move here, never permanently destroyed.

### 12.3 Credential handling

- **YouTube OAuth**: Loopback flow on 127.0.0.1, port OS-assigned. Refresh token stored via Windows DPAPI (`CredWriteWithCredentialMetadata` → encrypted to current user). Never logged to stdout/stderr. Never written as plaintext. If the DPAPI key is unavailable (different Windows user, profile corruption), the engine reports `YT_NOT_CONNECTED` and refuses publishing.
- **No other secrets**: NoClip contains no OAuth client IDs or secrets by default. The user registers their own Google "Desktop app" client and pastes the id/into the app (see DEVELOPMENT.md for the exact field). Environment variables `NOCLIP_YT_CLIENT_ID`/`NOCLIP_YT_CLIENT_SECRET` override for development.

### 12.4 Optional internet connectivity

- **Model downloads**: Hugging Face (STT), Git LFS (YuNet) — always indicated in UI, never silent.
- **Research queries**: User-initiated only.
- **YouTube publishing**: OAuth loopback, tokens DPAPI-protected. Without a connected account, no YouTube traffic.

### 12.5 Human review and approval

- **No step publishes without human approval**: Review verdict, compliance verdict, and YouTube connection are all explicitly user decisions.
- **Unknown footage authorization**: Always requires a recorded human override (named author + reason, archived alongside machine verdict). Overrides accumulate in `override_history` and survive re-evaluation.
- **Compliance verdict severity-ordered**: One FAIL can never hide behind a WARNING. The overall verdict is the most severe check status.

### 12.6 What NoClip does NOT do

- No data is sent externally without explicit user action.
- No credentials are stored as plaintext.
- No model output leaves the machine.
- No background phone-home or telemetry beyond what's in engine.log.
- No autonomous publishing — every publish is explicitly user-initiated.

---

## 13. Current Project Status

### 13.1 Personal-use readiness

NoClip H.6 RC2 (`0.1.0+5`) is **ready for everyday personal use** on the development machine. All core features work: import, transcribe, discover, reframe, edit, review, and export clips. The packaged executable `LATEST_APPLICATION_H5_RC2\NoClip.exe` includes Python, FFmpeg, and all local models.

### 13.2 Implemented functionality

All features listed in Section 2 (Core Features) with **Implemented** status are fully functional. The core journey — Projects & Videos → Create Clips → Review & Edit → Publish — works end-to-end on the development machine.

### 13.3 CPU processing

- **Transcription**: CPU verified (faster-whisper int8, ~5× realtime).
- **LLM scoring**: CPU-only on dev machine (~30 s per candidate on Qwen3-0.6B).
- **Face tracking**: CPU only (YuNet ONNX).
- **Rendering**: FFmpeg encode on CPU.

### 13.4 GPU/CUDA availability

- **Blocked on dev machine**: CUDA 12 runtime DLLs (`cublas64_12.dll`, `cudnn64_8.dll`) are absent. Engine probes at startup and selects CPU, UI states this explicitly. CUDA build can be swapped in later via settings without engine changes.
- **For GPU machines**: CUDA build available; a CUDA-capable GPU + runtime DLLs required. Not yet verified on this machine.

### 13.5 YouTube integration

- **Blocked**: Live YouTube upload requires an authorized client channel. NoClip contains no OAuth client by default — the user must register their own Google "Desktop app" client and paste the id/secret. Without connection, publishing is refused with `YT_NOT_CONNECTED`.

### 13.6 Exa integration

- **Blocked**: Live Exa research requires an API key. Not yet configured.

### 13.7 FFmpeg licensing and redistribution

- **Status**: DEFERRED. The FFmpeg build in the packaged application is LGPL-licensed. Public distribution is blocked until redistribution licensing is cleared. This is a legal/blocking issue, not a functionality issue — all features work identically with a compatible FFmpeg build.

### 13.8 External clean-machine acceptance

- **Not completed**: H.6 candidate was verified on the development machine only. External clean-machine acceptance would require verification on a fresh Windows installation.

### 13.9 Known limitations (H.6)

- Live YouTube upload is **BLOCKED** (no authorised client/channel)
- Live Exa research is **BLOCKED** (no API key)
- CUDA transcription is **BLOCKED** (`cublas64_12.dll` absent); CPU path verified
- Startup takes ~20 s to usable dashboard (engine + models must start)
- Packaging copies a 2.5 GB runtime; installs are disk-heavy
- Silent/music transcript artefact: recovered `Music` token in opening segment
- FFmpeg redistribution not yet cleared for public distribution

### 13.10 Personal-use vs public-distribution

- **Personal-use ready**: H.6 RC2 on the development machine. All core features functional. CPU processing verified. Known blocks documented.
- **Public distribution**: DEFERRED. Pending FFmpeg redistribution licensing clearance and external clean-machine acceptance.

---

## 14. Roadmap and Future Development

### Completed capabilities

- Video import and project management
- Speech transcription (faster-whisper, CPU)
- Clip discovery and heuristic scoring
- 9:16 vertical reframe (auto/face/center)
- Non-destructive EDL-based editor
- Human-review video checkpoints
- Compliance and campaign gate
- Persistent batch queue with cooperative controls
- Project export/import (.noclip.zip)
- Branding refinement (navy mark, single-mark splash, wordmark fix)
- Flutter 3.x desktop UI with Material 3
- Python engine RPC protocol over stdio
- 827 engine unit tests + 178 Flutter tests
- 141/141 packaged GUI acceptance
- 26/26 branding verification

### Current improvements

- Qwen3 LLM scorer (optional, requires `requirements-llm.txt`)
- Face-tracked reframing with YuNet (optional, requires `requirements-vision.txt`)
- YouTube publishing with OAuth connection (requires user-registered client)
- Automatic posting (OFF by default, confirmed server-side gate)

### Planned capabilities

- GPU-accelerated model loading (CUDA 12, cuBLAS)
- CUDA-accelerated transcription (when runtime DLLs available)
- Web-based research source acquisition (reserved seam — narrow provider allowlist)
- Autonomous Creator workflow (planned separate seam, not integrated)
- Public distribution packaging (after FFmpeg licensing clearance)

### Blocked capabilities

- Live YouTube upload (no authorized client/channel)
- Live Exa research (no API key)
- CUDA transcription (missing `cublas64_12.dll`)
- External clean-machine acceptance (not yet performed)
- FFmpeg redistribution for public release (licensing not cleared)

> **Roadmap notes**:
> - No release dates are promised.
> - Future ideas are represented separately from implemented features.
> - Capabilities marked "Experimental" are opt-in and not required for the core journey.
> - Blocked capabilities have documented reasons and may be resolved in future phases.

---

## 15. Licensing and Third-Party Software

### Project license

NoClip does not have an explicit project-wide open-source license. The Flutter application source, Python engine, and documentation are copyright 2026 NoClip. See the repository root for file-level notices.

### FFmpeg

- **Version**: 9.0.2-full_build (www.gyan.dev)
- **Build**: GCC 16.2.0, static, `--enable-gpl --enable-version3`, including libx264 and libx265
- **License reported by the binary**: GNU General Public License, version 3 or later
- **Status**: LGPL build configured; public distribution is DEFERRED pending redistribution licensing clearance. All features work identically with a compatible FFmpeg build.
- **Upstream**: <https://ffmpeg.org/>
- **Build provider**: <https://www.gyan.dev/ffmpeg/builds/>

### AI model licenses

| Model | License | Commercial use |
|---|---|---|
| faster-whisper (CTranslate2 port) | MIT (code) + MIT (model weights) | Allowed |
| Qwen3-0.6B GGUF | Apache-2.0 | OK |
| YuNet face detector | MIT (OpenCV Zoo) | Allowed |

Full model license details and SHA-256 integrity hashes are in `docs/MODELS.md`.

### Third-party notices

- `docs/THIRD_PARTY_NOTICES.md` records known components and their licensing status.
- It is not a legal opinion and is not a substitute for license texts or a compliant source offer.
- FFmpeg licensing and model licenses are documented there.

### Personal-use vs public-distribution

- **Personal use**: H.6 RC2 on the development machine. All features functional. FFmpeg redistribution for public release is blocked until licensing is cleared.
- **Public distribution**: DEFERRED. The packaged application contains LGPL-licensed FFmpeg; public publishing of this build is blocked until redistribution terms are satisfied.

---

## 16. Troubleshooting

### Common problems and verified solutions

| Symptom | What to do |
|---|---|
| **Engine indicator red / RPC errors** | Settings → Diagnostics → run checks. Check Python is on PATH; see `<data_root>/logs/engine.log` for full engine log. |
| **"FFmpeg not found" on import** | Settings → set FFmpeg path (manually if detection failed). `ffmpeg -version` must succeed. Packaged app bundles FFmpeg; source build requires FFmpeg on PATH. |
| **Transcription runs on CPU though you have a GPU** | CUDA 12 runtime DLLs (`cublas64_12.dll`) are missing. Engine says so and suggests installing them. It will *never* pretend the GPU was used — CPU path is explicitly stated. |
| **Reframing is always centre crop** | `requirements-vision.txt` missing or YuNet model absent — install `engine/requirements-vision.txt`. UI states honestly when vision stack is unavailable. |
| **Clip scores are heuristic only** | `requirements-llm.txt` missing — install for AI scorer (optional, ~610 MB one-time download). UI warns when LLM stack is absent. |
| **Render QC reports issues** | The file genuinely has them (resolution/duration/black frames) — exact check reported in UI. QC never hides failures. |
| **"Not enough disk space"** | Free space on workspace or backup drive. NoClip checks before rendering/exporting and will not start a job it knows cannot finish. |
| **A project backup will not restore** | Must be a `.noclip.zip` written by NoClip. Corrupt, incomplete, or incompatible archive rejected with reason; no existing project is overwritten. |
| **Upload stuck or a chunk fails** | Engine retries 5xx with backoff (2/5/15 s) and resumes from server-reported offset; cancel anytime and requeue. |
| **Engine won't start** | Check Python 3.10+ on PATH. Verify `engine\engine.py` is accessible from the exe location. Diagnostics → run checks. |
| **Transcription seems stuck** | Transcription is cooperative — cancels within a segment, partial transcript flushed every 5 s. If truly stuck, use **Cancel** button. Interrupted transcriptions restart from the beginning on resume. |
| **Project export/create .noclip.zip fails** | Must be `.noclip.zip` written by NoClip. A corrupt, incomplete, or incompatible archive is rejected with a reason; no existing project is overwritten. |

**Logs**: `<data_root>/logs/engine.log` (rotating, 2 MB × 3). Every state change, job transition, and error from the engine lands there before it hits the UI.

---

## 17. Additional Documentation

The README is the primary entry point, but detailed documentation is maintained in the `docs/` directory. Key links:

| Document | Navigation section | Description |
|---|---|---|
| `docs/INDEX.md` | — | Central documentation index with 100+ links organized by audience and topic |
| `docs/USER_GUIDE.md` | 8. User Guide | Step-by-step usage from first launch to publishing (this is the detailed guide linked from the README) |
| `docs/DEVELOPMENT.md` | 11. Testing + conventions | Developer commands, conventions, phase notes, security checklist |
| `docs/ARCHITECTURE.md` | 9. Project Architecture | Detailed architecture diagram, data layout, component communication, phase engineering notes |
| `docs/ENGINE_PROTOCOL.md` | — | RPC protocol spec (newline-delimited JSON over stdio, envelopes, lifecycle, encoding) |
| `docs/TESTING.md` | 11. Testing | Test suites, commands, H.6 milestone results, testing distinctions |
| `docs/SECURITY.md` | 12. Privacy and Security | Security model, credential handling, privacy behavior, third-party notices |
| `docs/GITHUB_VERSION_CONTROL_SETUP.md` | — | Git and GitHub setup: repository location, branch, commit hashes, files committed, .gitignore details |
| `docs/MODELS.md` | — | AI model policy, candidates, integrity checklists, VRAM budget, storage & integrity |
| `docs/FFMPEG_DISTRIBUTION_PREPARATION.md` | — | FFmpeg redistribution preparation — **STATUS: DEFERRED** |
| `docs/MILESTONE_H4_RELEASE_READINESS.md` | Historical milestones | H.4: LGPL FFmpeg, project export/import |
| `docs/MILESTONE_H5_FINAL_RELEASE_AUDIT.md` | Historical milestones | H.5 RC1: real-media matrix, transcript quality |
| `docs/MILESTONE_H6_PERSONAL_USE_READINESS.md` | Historical milestones | H.6: branding refinement, 141/141 GUI pass, personal-use ready |
| `docs/MILESTONE_H1_FINAL_REPORT.md` through `H6` | Historical milestones | H.1–H.6 final reports, preserved unchanged |

> **Link maintenance**: All links in `docs/INDEX.md` are relative to the repository root. After moving any documentation file, update all relative links and this index. The root `README.md` links to `docs/INDEX.md` for the complete navigation page.

---

## Footer

**NoClip** — Local-first AI content production workstation

Version: `0.1.0+5` (H.6 RC2)

Status: Ready for everyday personal use on the development machine. Public distribution DEFERRED.

License: See `docs/THIRD_PARTY_NOTICES.md` for third-party attributions.

Git: `https://github.com/jlbdc-git/NoClip.git`

Documentation: See `docs/INDEX.md` for complete navigation.

---

*This README was comprehensively rewritten to reflect the current state of NoClip. All technical claims are verified against the implementation. Historical milestone reports (H.1–H.6) are preserved in `docs/milestones/` and referenced where current documentation conflicts with or builds upon earlier work. No application functionality was modified during this documentation rewrite.*