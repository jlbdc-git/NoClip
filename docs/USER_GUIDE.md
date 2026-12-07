# NoClip — User Guide

Step-by-step instructions for using the NoClip Windows application, from
first launch to your first published clip.

> **Using the packaged app?** `LATEST_APPLICATION\NoClip.exe` already contains
> Python, FFmpeg and the local models. Skip section 1 unless you are building
> NoClip from source.

> **What this is:** a local-first video workbench. Everything — transcription,
> clip discovery, editing, rendering, compliance — happens on your machine.
> The only network use is optional and visible: model downloads on first use,
> research queries you explicitly start, and YouTube publishing/analytics when
> you explicitly connect an account.

## How NoClip is organized

The rail has seven primary sections and one Advanced & Experimental area:

| Section | Open it to… |
|---|---|
| **Dashboard** | Start here, see processing/review/publish status and resources |
| **Projects & Videos** | Create a project, import a video, browse the Media Library |
| **Create Clips** | Run the one-click **Clip Workflow**, use **Batch**, or inspect **Clip Finder** |
| **Review & Edit** | Watch clips in **Video Review**, run compliance in **Project Review**, fine-cut in **Editor** |
| **Publish** | Connect YouTube, manage **Campaigns**, review publication history |
| **Analytics** | Read local workspace metrics and optional YouTube channel data |
| **Settings** | Change **Preferences** or run **Diagnostics** |
| **Advanced & Experimental** | Optional **Research**, **Ranking Studio**, **Workflows**, **Autonomous Creator** |

On first launch, the Dashboard shows a **Start here** card with three steps and
a **Choose a video** button. You do not need Research, Ranking Studio,
Workflows or Autonomous Creator to import, process, review or publish a clip.
Those advanced tools are grouped behind a banner and are never required by the
core journey. NoClip never publishes without human approval, and no advanced
tool changes that rule.

## First run in one page

1. Open **Projects & Videos → Projects** and create a project, or use the
   Dashboard's **Choose a video** button.
2. Import a video and confirm the probe shows the expected duration and audio.
3. On **Create Clips → Clip Workflow**, press **START AI PROCESSING**.
4. When it finishes, open **Review & Edit → Video Review**, watch the result and
   approve or reject it with your name.
5. Publishing is optional. Connect YouTube in **Publish → YouTube** only when
   you are ready, and review the metadata before publishing.

If startup or processing fails, use **Settings → Diagnostics** and read the
reported reason. NoClip will not invent a successful result.

---

## 1. Install prerequisites (one time)

| Component | Why | How to check |
|---|---|---|
| Flutter SDK 3.x (stable) | builds/runs the desktop app | `flutter --version` |
| Visual Studio Community with **Desktop development with C++** | Windows native build | `flutter doctor` |
| Python 3.10+ on **PATH** | runs the processing engine | `python --version` |
| FFmpeg + FFprobe | all media work (import, transcode, render, QC) | `ffmpeg -version` |
| Python packages | engine features | below |

```powershell
# Core engine (required)
python -m pip install -r engine/requirements.txt     # psutil + faster-whisper

# Optional — install only what you will use:
python -m pip install -r engine/requirements-llm.txt     # AI clip scoring (Qwen3 local LLM)
python -m pip install -r engine/requirements-vision.txt  # face-tracked reframing
```

Without the optional packages the app still works — AI clip scoring falls
back to the deterministic heuristic, and reframing falls back to centre
crop. The Settings page states both honestly.

**FFmpeg:** `scoop install ffmpeg`, or set exact paths in
**Settings → FFmpeg** inside the app later if it is not on PATH.

---

## 2. Start the application

Development:

```powershell
flutter run -d windows
```

Built exe:

```powershell
flutter build windows
build\windows\x64\runner\Release\NoClip.exe
```

What happens on launch:

1. The app spawns the Python engine as a child process (it finds
   `engine\engine.py` by walking up from the exe location; override with the
   `AI_CLIPPER_ENGINE` or `AI_CLIPPER_PYTHON` environment variables).
2. The engine creates the workspace inside the NoClip folder itself
   (`C:\Users\John Lloyd\Desktop\NoClip`: `projects\`, `sources\`,
   `output\`, `models\`, `logs\`, `settings\`). A development run and the
   packaged app use the same workspace; change the location in Settings if
   you need to (the *bootstrap* root stays fixed).
3. The left rail shows a coloured engine indicator — it turns healthy when
   the JSON-RPC handshake finishes. If the engine crashes, the app restarts
   it automatically with backoff (0.5s → 8s, 5 attempts) and reloads state.

If anything is wrong at startup, open **Settings → Diagnostics** — it runs real
checks (Python, FFmpeg version + encode test, GPU, model runtimes) and reports
exactly what passed and what did not, never a guess.

---

## 3. Check your system (recommended before a big job)

1. Open **Settings → Preferences**. Confirm the detected Python and FFmpeg
   paths (fill them in manually if detection failed).
2. Open **Settings → Diagnostics** → run the checks. Look for:
   - `ffmpeg` — must pass before any import/render.
   - `stt` — shows whether transcription will run on GPU (CUDA runtime
     installed) or CPU, and *why*.
   - `llm` — present → AI scoring available; absent → heuristic only (warn,
     never fail).
   - `vision` — present → face-tracked reframing; absent → centre crop.
3. Open **Dashboard** for live CPU/RAM/GPU and disk free space.
   A 4 GB-VRAM machine loads models *sequentially* — the engine never runs
   two heavy models at once, so batch jobs simply queue.

---

## 4. Create a project & import a video

1. **Projects & Videos → Projects** → create project (give it a name; it
   becomes a folder in `<data_root>/projects/<id>/`).
2. Open the project → **Import video** → pick a file.
   - Only whitelisted containers/codecs are accepted, and the file is
     probed (streams, duration, size) *before* anything is registered.
   - The original file is **never modified** — a copy lands in
     `sources/<project_id>/` with deduplicated naming.
   - The engine shows resolution, codecs, duration and audio presence.
3. **Media Library** lists every imported source across all projects with
   its analysis and transcript status.

To remove a source: it moves to `<data_root>/.trash/`, never destroyed.

---

## 5. Transcribe

**Create Clips → Clip Workflow** (or an open project) → **Start transcription**:

- **Model**: tiny (fastest) → large-v3 (best). All run locally via
  faster-whisper. The first use of a model downloads it from Hugging Face
  once, into `<data_root>/models/stt/` — the job progress shows the download.
- **Language**: leave auto or pick explicitly.

While running: live progress, and a **Cancel** button (cooperative — it
stops within a segment, and the partial transcript is flushed every 5 s).
One heavy job runs at a time machine-wide; the queue arbitrates fairly.

Result: a project-scoped `transcript.json` with word-level timestamps and
per-word confidence. The viewer lets you search segments and copy timestamp
ranges.

---

## 6. Find clips

**Create Clips → Clip Finder**, or an open project → **Clip Finder** tab →
**Run discovery**.

What the engine actually does:

1. Splits the transcript at **natural conversation boundaries** (silence
   gaps), never fixed slicing.
2. Scores every candidate **0–100**:
   - **Heuristic scorer** (default) — weighted hook / pacing / completeness
     / richness / length-fit; every weight configurable.
   - **AI scorer** (if `requirements-llm.txt` is installed) — local
     Qwen3-0.6B, ~610 MB one-time download, sha256-verified. Scores are an
     internal ranking, **not a virality guarantee** — the label says so in
     the UI too.
3. Removes duplicates with a configurable overlap tolerance; overlapping
   candidates keep a note of which one won.

Per candidate you can: select it, **override its score** (0–100; the engine
score is preserved), and add a private note.

---

## 7. Render a clip (9:16 vertical)

Select a candidate → **Render** → choose reframe mode and caption preset:

- **Reframe**: `auto` (recommended — tracks the speaker when the source is
  landscape; centre-crops otherwise), `face` (always track; needs
  `requirements-vision.txt`, downloads the 232 KB YuNet model once,
  sha256-verified), `center`.
- **Captions**: built from real word timings; presets `clean`, `bold`,
  `subtitle`. Burned in by libass.

Rendering produces `output/<project>/r-…mp4` at **1080×1920** H.264/AAC,
then a real **QC pass**: exact resolution, duration within ±10 %, sane file
size, and a black-frame scan. QC failures are shown, not hidden.

---

## 8. Edit a clip (optional)

**Review & Edit → Editor** — a non-destructive timeline over the source:

- Add / trim / split / delete / move / enable-disable segments.
- Crop mode per segment: auto, centre, or **manual** (horizontal position +
  zoom 1–3×).
- Caption preset, per-segment audio gain (−40…+20 dB).
- Up to 8 text overlays per segment (with a real Windows font).
- **Undo / redo** — up to 50 steps, survives a restart.

The editor never touches the source file: it writes an EDL describing
windows of the source. **Edit render** produces one joined `e-…mp4` through
the same pipeline + QC as a normal render.

> Any edit, undo or redo resets the review verdict — the verdict referred
> to a different cut.

---

## 9. Review (the human checkpoint)

**Review & Edit → Video Review** — for every rendered cut you see:

- The real rendered file, its QC verdict and size.
- Five real representative frames sampled across the rendered clip. Check
  faces, subject framing and captions here before approving; if frame
  extraction fails, the page says so and asks you to play the render rather
  than showing a placeholder as if it were the output.
- The cut itself (segments, crops, gains) and the transcript it came from.
- Review history.

**Decide:** *Approve*, *Send back*, or *Reject* — **a reviewer name is
required**, no anonymous review.

---

## 10. Campaigns & compliance (the last gate)

**Publish → Campaigns** — create a publishing profile per brand/platform:

- Platform (TikTok, YouTube/IG/FB Reels, X, LinkedIn, generic).
- Target duration range, hashtags, disclosure text, branding handle,
  captions required.
- **Footage authorization**: *own / licensed / authorized / unknown*.

Attach projects to the campaign. Then **Review & Edit → Project Review → Run
compliance**:

- The engine checks the render against the campaign: present, QC-passed,
  resolution, duration within target, captions present, branding overlay,
  disclosure, authorization, and human review.
- Results are **severity-ordered**: one FAIL can never hide behind a
  WARNING. Verdicts: `PASSED` / `WARNING` / `HUMAN_REVIEW_REQUIRED` /
  `FAILED`.
- **Unknown footage authorization cannot be machine-approved.** It always
  requires a recorded human override (named author + reason, archived
  alongside the machine verdict).

Publishing is only possible when compliance reports `publish_ready: true`.

---

## 11. Publish to YouTube

1. **Publish → YouTube** → **Connect** → a browser window opens for Google
   sign-in (the engine runs a local loopback server; nothing is sent
   anywhere else). Your refresh token is stored **only** as a Windows
   DPAPI blob — encrypted to your Windows user, unreadable anywhere else,
   never written as plaintext.
2. **Connected is earned**: status only shows *connected* after a real
   token refresh against Google; otherwise it says "token not verified"
   and publishing is refused.
3. Pick a completed render → fill in the metadata dialog:
   - **Title required** before Publish enables.
   - Privacy defaults to **private** — make it public deliberately.
   - Tags (≤30), category, COPPA self-declaration, description.
4. **Publish** → an upload job appears with live progress; chunks are
   2 MiB with resume-from-offset and cancel support. Google's
   processing status is reported honestly (`processed` / `failed` /
   `processing` / `timeout`).

**Before your first real connect** you must paste the production Google
OAuth client secret where the placeholder comment sits in
`engine/services/youtube_service.py` (see DEVELOPMENT.md for the exact
field). Documentation of model licenses: `docs/MODELS.md`.

---

## 12. Automatic posting (optional, OFF by default)

On **Publish → YouTube**, the **Automatic posting** card:

| Mode | What it does |
|---|---|
| **Safe** (default) | Evaluates and reports. Never publishes. |
| **Semi** | Publishes one candidate per batch, *only after you press Confirm* for that batch. |
| **Full** | Publishes every eligible candidate up to the daily budget. Requires an explicit confirmation dialog, enforced *server-side* — the engine rejects `mode: full` without `confirm_full: true`. |

Whatever the mode, every candidate must pass: verified YouTube connection,
render present on disk, valid metadata, and a **publish-ready** compliance
verdict (which includes human review approval and known footage
authorization). Hard limits: max 3 posts/day, 60 min minimum between
posts, 2 retries per candidate — all adjustable, all drawn from an
append-only history that survives restarts.

**Run pass** evaluates now; blocked candidates always show exactly *why*
("Compliance not publish-ready", "YouTube not connected", …).

---

## 13. Batch processing (leave-it-running work)

**Create Clips → Batch** — queue heavy jobs and walk away:

- **Queue a job**: Transcribe / Discover / Render / Edit-render, for any
  project, single or several at once.
- **Persistent**: the queue is SQLite-backed; closing the app or a crash
  loses nothing. Interrupted jobs restart cleanly with attempt counts.
- **Controls**: pause (per job or the whole queue — cooperative, at the
  next checkpoint; the UI is explicit that FFmpeg has no resume point),
  resume, cancel, retry, reorder pending work, clear finished.
- **Honest numbers**: measured throughput only ("3.47x realtime") — no
  ETA is invented. Before anything has finished it says *not measured yet*.
- Jobs fail **in isolation**: one bad job never blocks the others.

---

## 14. Ranking Studio (Advanced & Experimental → Ranking Studio)

This is optional and experimental. It is not needed to clip or publish an
ordinary video. Build an evidence-backed ranking video from research already
saved in a project. A ranking always belongs to that project, so its media, sources and
assets stay together.

1. **Create** a ranking, pick the saved research topic, format and 1–25
   entries. Drafts are saved; reopen one from *Rankings in this project*.
2. **Candidates** — *Discover from research* reuses stored search results, or
   add one manually. Each card shows its evidence count, source count, missing
   information and verification (supported / unverified / conflicted /
   rejected). Discovery never invents a result.
3. **Rank** — set criteria and weights, score candidates 0–10, add them to the
   order and explain a position. *Suggest from scores* is only a proposal.
4. **Evidence** — attach saved claims to a candidate. A claim without a
   verified quote stays unverified; the script will not state it as fact.
5. **Narrative** — generate the hook, entries, transitions, comparison,
   conclusion and CTA. Edit narration, title and visual direction; facts and
   citations remain linked.
6. **Production plan** — review each segment's media, duration, transition and
   captions before rendering. A missing visual is marked as required input.
7. **Render** — narration is synthesized with the installed Windows voice and
   the plan runs through the normal FFmpeg/QC pipeline. Vertical output is
   1080x1920; landscape is a derived 1920x1080 delivery and says so.
8. **Review** — approve or reject the render. Approval is required before
   publishing, and the usual YouTube connection checks still apply.

The step strip only marks a step complete when its saved data exists. The
ranking render and its SRT captions are registered with the project's assets
and can be opened from its output folder.

---

## 15. Analytics

The **Analytics** page has two parts:

- **Local workspace metrics** work with no account: project stage totals,
  queue jobs completed/failed/retried, disk usage and free space. Missing
  values are shown as unavailable, never as a fake zero.
- **Creator performance** needs a connected YouTube channel. Connect in
  **Publish → YouTube** and grant the read scopes; existing upload-only grants
  must be reconnected once. Until then the page says what is missing and offers no
  invented numbers.

---

## 16. Back up your work

NoClip has no automatic cloud backup. There are two levels of backup.

**One project (recommended before deleting or moving it):**

1. Open **Projects & Videos → Projects**.
2. Press the **Export a restorable project backup** (save) button on the project.
3. Choose a folder. NoClip writes an atomic `.noclip.zip` containing the project,
   imported source, transcript, renders, edit cache, publication ledger and
   archived publication history.
4. To restore, open **Projects & Videos → Projects**, press the **Restore a
   project backup** button (or **Restore backup** in the empty state), and pick
   the `.noclip.zip`. NoClip validates the archive, restores the project,
   source, transcript, renders, edit cache and publication history, and leaves
   every existing project untouched. If a project with the same id already
   exists, the restore is refused instead of overwriting it.

If NoClip is interrupted during a restore, the next launch discards or rolls
back the incomplete staging copy automatically. Your existing projects are not
changed by a failed restore.

**Whole workspace:**

1. Close NoClip so the queue and project files are not being written.
2. Copy the whole workspace to another drive, including `projects/`,
   `sources/`, `output/`, `published/`, `settings/` and `queue/`.
3. Keep the copy until you have verified that the restored app opens the
   project and its renders.

To move a finished clip out, use **Open output folder** in Video Review and copy
the MP4. Deleting a project is **permanent** and removes its owned folders; it
is not a backup. Export the project first if you may need it again.

## 17. Troubleshooting

| Symptom | What to do |
|---|---|
| Engine indicator red / RPC errors | Diagnostics page → run checks. Check Python on PATH; see the log in `<data_root>/logs/engine.log`. |
| "FFmpeg not found" on import | Settings → set FFmpeg path (no PATH pick-up). |
| Transcription runs on CPU though you have a GPU | CUDA 12 runtime DLLs (cuBLAS) are missing; the app says so and suggests installing them. It will *never* pretend the GPU was used. |
| Reframing is always centre crop | `opencv-python` or the YuNet model missing — install `engine/requirements-vision.txt`. |
| Clip scores are heuristic only | `llama-cpp-python` missing — install `engine/requirements-llm.txt`. |
| Render QC reports issues | The file genuinely has them (resolution/duration/black frames) — see the exact check reported in the UI. |
| "Not enough disk space" | Free space on the workspace or backup drive. NoClip checks before rendering/exporting and will not start a job it knows cannot finish. |
| A project backup will not restore | It must be a `.noclip.zip` written by NoClip. A corrupt, incomplete or incompatible archive is rejected with a reason; no existing project is overwritten. |
| Upload stuck or a chunk fails | The engine retries 5xx with backoff and resumes from the server-reported offset; cancel anytime and requeue. |

**Logs:** `<data_root>/logs/engine.log` (rotating). Every state change,
job transition and error from the engine lands there before it hits the
UI.
