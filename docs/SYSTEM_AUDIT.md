# NoClip — System Audit

Date: 2026-10-26
Scope: the whole repository at `C:\Users\John Lloyd\Desktop\NoClip` plus the packaged
application at `LATEST_APPLICATION\`, and the live workspace at `%USERPROFILE%\AI-Clipper`.
Mode: **audit only.** Nothing was deleted, refactored or "fixed" during this pass.
No feature work was done.

> **Superseded in one respect (later on 2026-10-26):** a filesystem consolidation
> moved the workspace into the project root and removed `%USERPROFILE%\AI-Clipper`.
> Workspace paths quoted below describe the pre-consolidation state; see
> [WORKSPACE.md](WORKSPACE.md).
>
> **Superseded on 2026-10-30 (video-generation removal):** the project abandoned
> AI story/stickman video generation. `create_video_service.py`,
> `story_service.py`, `story_director.py`, `visual_system.py`,
> `write_service.py`, the Create Video page, its RPCs and its test were deleted,
> and `vision_service.generate_procedural_visual()` went with them. Therefore, in
> this historical document:
>
> - **§1.3, §5 rows for create video / procedural visuals / TTS / story
>   generation, §6 "silent WAV" and "success=True" rows, §7 `create_video`
>   path findings, §5.4, and §9 items 3, 7 and 8 describe code that no longer
>   exists.** They are kept as the record of why it was removed.
> - Every finding about the clip pipeline (warm-ups, `crop_planner.build_track`,
>   FFmpeg path handling in gap recovery, test coverage of transcription and
>   rendering) still stands and is tracked separately.

Method: file inventory, import graph analysis, call-site tracing, two live engine
probes against the packaged engine, the full engine unit suite (`engine/run_tests.py`)
and the full Flutter suite (`flutter test`). Everything below is either read from
source with a file:line reference or observed from those runs.

---

## 1. Short version

The **shape** of the system is good: one Flutter app, one stdio JSON-RPC engine, one
workspace folder, services that map 1:1 to subsystems, and a protocol that is
versioned and enforced on both sides. There is no architectural mess to unwind.

The **state** of the system is inconsistent, and four of the inconsistencies are
serious:

1. `engine.py` — the only entry point the app ever runs — never calls
   `warm_up_stt_imports()` / `warm_up_vision_imports()`. The shipped engine therefore
   reports `stt.info.import_ok = false` and `vision.info.import_ok = false` on a machine
   where both packages are installed, transcription refuses to start
   (`STT_UNAVAILABLE`), and face tracking is silently skipped (centre crop). Only the
   tests and the old `__main__` block in `vision_service.py` ever call the warm-ups.
2. The project has **no version control**. `Desktop/NoClip` is untracked inside a git
   repository whose root is the whole home directory (`git rev-parse --show-toplevel`
   → `C:/Users/John Lloyd`). There is no commit, tag or diff to fall back on.
3. Create Video reports `success: true` even when stages failed, and a failed TTS call
   is replaced by one second of silence with `success: true`. A broken render can be
   presented as a finished video.
4. `build_track()` in `crop_planner.py` raises `UnboundLocalError` whenever it is
   called without source dimensions or without detected boxes. That is the cause of
   7 of the engine's 7 failing tests and it defeats face-tracked reframing.

Everything else in this report is Medium/Low, but several items are the reason the two
environments "behave differently", and they are listed with evidence.

---

## 2. Architecture — what actually runs

```
┌──────────────────────────── Flutter (Dart) ─────────────────────────────┐
│ lib/main.dart                       runApp(ChangeNotifierProvider(AppState))│
│ lib/app.dart                        MaterialApp → ShellPage               │
│ lib/ui/shell.dart                   NavRail, 15 destinations, _pageFor()  │
│ lib/ui/pages/*.dart                 15 pages (all reachable, none locked) │
│ lib/state/app_state.dart            ChangeNotifier, one method per RPC    │
│ lib/engine/engine_gateway.dart      process lifecycle, request matching,  │
│                                     events, 20 s engine.ready wait,       │
│                                     restart backoff (0.5→8 s, 5 tries)    │
│ lib/engine/launch.dart              resolves engine.py + python.exe       │
│ lib/engine/engine_transport.dart    subprocess wrapper (injectable)       │
│ lib/engine/protocol.dart            v1 envelope, RpcError, encodeRequest  │
│ lib/models/models.dart              DTOs (2014 lines, one file)           │
└───────────────────────────────┬──────────────────────────────────────────┘
                                │ stdin/stdout, one JSON object per line
┌───────────────────────────────▼──────────────────────────────────────────┐
│ Python engine  engine/engine.py  (1214 lines)                            │
│   main(): argparse → EngineContext → build_dispatcher (81 methods)       │
│           → ThreadPoolExecutor(6) → readline loop → shutdown on EOF      │
│   EngineContext owns every service instance (one per process)            │
│   rpc.py      framing, Dispatcher, ASCII-safe encode                     │
│   services/   23 services (+ story/crop/gap/editorial helpers)           │
│   core/       paths, proc, errors, fs                                    │
└───────────────────────────────┬──────────────────────────────────────────┘
                                │
        ┌───────────────────────┼───────────────────────────┐
        ▼                       ▼                           ▼
  FFmpeg / ffprobe        faster-whisper / cv2        workspace on disk
  (PATH or setting)       (main-thread warm-up)       %USERPROFILE%\AI-Clipper
```

Facts verified against the running packaged engine:

- 81 handler functions, 81 registered methods, no duplicates, none unregistered.
- 11 of those 81 are never called by the Flutter app: `ping` plus
  `campaign.get`, `ffmpeg.check`, `media.extract_audio`, `media.remove`,
  `projects.update`, `queue.get`, `render.get`, `renders.remove`,
  `storage.ensure`, `youtube.poll`. They are reachable from tests/scripts only.
- The Flutter side references no method the engine lacks. `queue.update` is an
  *event*, not a method, so the mismatch list is clean.

---

## 3. Directory map

| Path | Purpose | State |
|---|---|---|
| `lib/` | Flutter app, 27 files | used |
| `test/` | 8 Dart test files | used, 6 stale failures |
| `integration_test/` | 1 E2E harness | used manually |
| `windows/` | CMake runner | used |
| `engine/engine.py` | the only engine entry point | used |
| `engine/rpc.py`, `engine/core/*` | framing + paths/proc/errors | used |
| `engine/services/*` | 23 services | used |
| `engine/tests/*` | 43 files, the real suite | used |
| `engine/*.py` (root) | 13 dev/repair scripts | **dead** |
| `engine/*.bak` | previous stub engine | **dead** |
| `engine/projects/` | stray Create Video artifacts | **junk** |
| `LATEST_APPLICATION/` | Windows release + `engine/` copy | used, not reproducible |
| `docs/` | 6 docs | partly stale |
| `create_video/` (repo root) | 49 job dirs, 19 MB | **stray dev workspace** |
| `projects/`, `settings/`, `queue/`, `visuals/`, `audio/`, `logs/` (repo root) | second workspace | **stray dev workspace** |
| `*.wav`, `*.mp4`, `test_output*`, `test_*.png` (repo root) | 88 MB of scratch | **junk** |
| `.e2e/` | my driver scripts + screenshots | scratch |
| `%USERPROFILE%\AI-Clipper` | the real workspace, 2.2 GB | used, includes models |

---

## 4. Engine service table (Phase 6)

"Packaged" = present in `LATEST_APPLICATION/engine` (verified byte-identical to source
except `__init__.py` and `run_tests.py`, which are not copied).

| Service | Real implementation | Stub / fallback | Imported by engine.py | Registered methods | Used by UI | Packaged |
|---|---|---|---|---|---|---|
| settings | `settings_service.SettingsService` | load-time fallback to defaults | yes | `settings.get/update` | yes | yes |
| storage | `storage_service.StorageService` | none | yes | `storage.ensure/stats/open` | yes | yes |
| projects | `projects_service.ProjectsService` | corrupt project → listed as corrupt | yes | `projects.*` | yes | yes |
| media | `media_service.MediaService` | none | yes | `media.*` | yes | yes |
| ffmpeg | `ffmpeg_service.FfmpegService` | none; raises `ExternalToolError` | yes | `ffmpeg.check` | no | yes |
| system | `system_info.SystemInfoService` | psutil → ctypes fallbacks (intended) | yes | `system.info` | yes | yes |
| diagnostics | `diagnostics_service.DiagnosticsService` | a crashing check is reported as `fail` | yes | `diag.run` | yes | yes |
| transcription | `transcription_service.TranscriptionService` | CUDA→CPU (intended); raises `STT_UNAVAILABLE` | yes | `jobs.start`, `stt.info`, `transcript.get` | yes | yes |
| vision | `vision_service.VisionService` | no cv2 → centre crop (intended) | yes | `vision.info` | yes | yes |
| llm | `llm_service.LlamaService` | no llama-cpp → heuristic scoring (intended) | yes | `llm.info` | yes | yes |
| clips | `clips_service.ClipsService` (+ `editorial_service`) | heuristic scoring | yes | `clips.get/update`, `jobs.start` | yes | yes |
| render | `render_service.RenderService` (+ `crop_planner`) | centre crop | yes | `render.*`, `renders.*` | yes | yes |
| editor | `editor_service.EditorService` | none | yes | `edit.*`, `review.*` | yes | yes |
| review hub | inline in `engine.py` | own `hub_reviews.json` | n/a | `reviewhub.*` | yes | yes |
| jobs | `jobs_service.JobsService` | none | yes | `jobs.*` | yes | yes |
| queue | `queue_service.QueueService`+`QueueStore` | none | yes | `queue.*` | yes | yes |
| oneclick | `oneclick_service.OneClickService` | none | yes | `oneclick.start` | yes | yes |
| campaigns | `campaign_service.CampaignService` | none | yes | `campaign.*` | yes | yes |
| compliance | `compliance_service.ComplianceService` | none | yes | `compliance.*` | yes | yes |
| youtube | `youtube_service.YoutubeService` (+ secrets) | reports `unknown/stale`, never fakes connected | yes | `youtube.*`, `publish.start` | yes | yes |
| autopost | `autopost_service.AutopostService` | ships off | yes (in `__init__`) | `autopost.*` | yes | yes |
| secrets | `secrets_service.SecretsService` | none | yes | (used by youtube) | indirect | yes |
| analytics | `analytics_service.AnalyticsService` | built per call | yes (lazy in handler) | `analytics.get` | yes | yes |
| create video | `create_video_service.run_create_video_pipeline` (+ `story_service`) | silent WAV, colour-fill scenes | yes | `create_video.start/reject` | yes | yes |

No service module is entirely unused. The dead code is at file and function level
(§6), not module level.

---

## 5. Duplicate implementations

| Duplicate | Where | Which one runs | Verdict |
|---|---|---|---|
| Create Video pipeline | `services/create_video_service.py` (586 lines) vs `engine/write_service.py` (463 lines) vs code strings inside `engine/fix_engine.py` | `create_video_service` | `write_service.py` and `fix_engine.py` are dead copies of earlier attempts |
| Procedural visuals | `create_video_service._generate_scene_visual` (line 51) vs `vision_service.generate_procedural_visual` (line 433) | the one in `create_video_service` | the vision one is dead **and** writes to `<engine>/projects/create_video/visuals`, which is why that folder exists inside the package |
| TTS | `create_video_service._generate_scene_tts` vs `write_service` copy | `create_video_service` | dead copy |
| FFmpeg invocation | 5 styles: `FfmpegService`, `render_service._run_capture`, `create_video_service._run_tool`, `editor_service` (via service), `gap_transcriber` (raw) | all of them | only `FfmpegService` + render/editor honour `ffmpeg_path`; create video and gap recovery call literal `"ffmpeg"` from PATH |
| FFprobe | `FfmpegService.probe()` vs raw `ffprobe` calls in `create_video_service` | both | same problem |
| Logging | `engine/logging_setup.py` vs `main()` in `engine.py` | `main()` | `logging_setup.py` is never imported |
| Review verdict state | EDL `review` (`editor.decide`, `review.decide`) vs `projects/hub_reviews.json` (`reviewhub.decide`) | both, merged on read | two sources of truth for the same decision |
| Engine health | `engine.info`, `diag.run`, `EngineStatusChip` | all three | three unrelated notions of "healthy" (see §12) |
| Story generation | only `services/story_service.py` | — | no duplicate |

---

## 6. Dead / unused code (not deleted)

Engine:

- `engine/engine.py.bak` — the 16-handler stub that caused the earlier "Engine Error".
- `engine/write_service.py` — earlier Create Video implementation.
- `engine/fix_engine.py`, `engine/fix_tts_timing.py`, `engine/replace_handler.py` —
  repair scripts that rewrite source by string substitution; they contain embedded
  copies of pipeline code.
- `engine/logging_setup.py` — never imported.
- `engine/__init__.py` — empty, not packaged.
- `vision_service.generate_procedural_visual()` (line 433) and
  `vision_service.detect_faces_in_image()` (line 523) — no callers; the second one
  warms up cv2 and then unconditionally returns `[]`.
- `engine/projects/` inside the source tree and inside `LATEST_APPLICATION/engine` —
  artifacts of the dead visual generator.
- Root-level dev scripts outside the suite: `test_actual_pipeline.py`,
  `test_core_components.py`, `test_full_pipeline.py`, `test_pipeline_small.py`,
  `test_recovery_direct.py`, `test_reliability.py`, `test_run.py`, `test_simple.py`,
  `test_three_videos.py`. They are not discovered by `run_tests.py`.

Flutter:

- `lib/ui/pages/locked_page.dart` — every nav item now has a page, so `_pageFor`'s
  `default` branch is unreachable; that branch also contains `item.phase!`, which
  would throw if it ever were reached.
- `lib/ui/pages/review_page.dart` and `video_review_page.dart` are both live, but
  they present the same decision through different RPCs (see duplicate review state).

Repository root:

- 88 MB of `*.wav`, `*.mp4`, `test_*.png`; `inspect_pipeline.py`, `inspect_render.py`,
  `run_clip_discovery*.py`, `run_real_video_clips.py`, `run_e2e_test.bat`;
  `test_output*/`, `visuals/`, `audio/`, `renders/`, `tmp_clip_inspect/`,
  `.gap_recovery/`, `%TEMP%noclip_stdout.txt` (a file literally named that, created by
  an unquoted redirect).

---

## 7. Dangerous fallbacks (Phase 7)

| Location | Pattern | Effect |
|---|---|---|
| `services/transcription_service.py:443` | `self._settings.get("gap_recovery", True)` but `SettingsService.get(self, key)` takes no default | `TypeError` on **every** transcription, caught at line 474 as "non-fatal" → gap recovery never runs in the real app. Observed in the test log verbatim: `SettingsService.get() takes 2 positional arguments but 3 were given` |
| `services/create_video_service.py:160-190` | any TTS failure → write 1 s of silence, `success: True` | silent video reported as fine |
| `services/create_video_service.py:579-581` | `result["success"] = True` unconditionally at the end | visual/TTS/caption/render/QC failures still yield a "completed" job as long as a file exists |
| `services/create_video_service.py:27` | module-global `_OUT_DIRS` rewritten per run (assigned at 319-325) | two concurrent Create Video jobs write into each other's directories |
| `services/transcription_service.py:166-171` / `vision_service.info()` | `import_ok` derived from a warm-up that was never run, with `import_error: null` | UI shows "not installed" for installed packages, with no error text |
| `engine.py:344` → `diagnostics_service.py:85` | `DiagnosticsService(ctx)` expects `ctx.engine_version`, `python_version`, `started_monotonic`, `protocol_version`; `EngineContext` has none | `diag.run` always reports `engine: fail — AttributeError: 'EngineContext' object has no attribute 'engine_version'` (reproduced) |
| `jobs_service` / `render_service` many `except Exception: pass` | 9 in create video, 5 in transcription, 5 in queue, 4 in vision, 4 in render | individual stage failures vanish; only the final artifact betrays them |

Legitimate fallbacks (keep): CUDA→CPU, heuristic clip scoring without llama-cpp,
centre crop without cv2, ctypes system info without psutil, corrupt-project tolerance
in `projects.list`.

---

## 8. Hard-coded paths (Phase 5)

Runtime code is clean. Every workspace path comes from `core/paths.py`
(`default_data_root()` = `%USERPROFILE%\AI-Clipper`), `SettingsService.data_root`, or
`StorageService`. `engine.py` resolves its own directory from `__file__`; `launch.dart`
walks up from the executable, then the cwd.

The exceptions:

- `engine/tests/editorial_e2e_test.py:45`, `engine/tests/real_video_quality_test.py:57`,
  `engine/tests/smoke_oneclick_real.py:21` hard-code
  `C:\Users\John Lloyd\AI-Clipper`. Those tests cannot run on another machine or user.
- `vision_service.py:513` builds `../../projects/create_video/visuals` from
  `__file__` — dead code, but it writes inside the application folder.
- `create_video_service.py:309` falls back to `os.getcwd()` when `ctx` has no
  `projects_dir`; harmless in the engine, wrong in a script.

No hard-coded ports exist (the transport is stdio, by design). No hard-coded temp
directories: `tempfile` is used with explicit `dir=` next to the artifact.

**Two live workspaces exist.** `%USERPROFILE%\AI-Clipper` (2.2 GB, used by the app) and
the repo root, which has its own `settings/settings.json` with
`data_root = C:\Users\John Lloyd\Desktop\NoClip` plus `projects/`, `queue/`,
`create_video/` (49 jobs, 19 MB) and `audio/`. The repo workspace came from dev runs
launched with an explicit `--data-root .`; the app never uses it, but the files sit in
the source tree and are invisible to the UI.

---

## 9. Runtime dependencies

Installed and visible to the interpreter the app launches (`python` → 3.10.11):

`faster_whisper`, `ctranslate2`, `cv2`, `pyttsx3`, `PIL`, `llama_cpp`, `psutil`.
`py -3` / `python3` are 3.14.3 and lack `llama_cpp`.

Declared:

- `engine/requirements.txt` — psutil, faster-whisper. **Missing `pyttsx3` and
  `Pillow`, both imported by Create Video.** A fresh machine following the documented
  install cannot narrate or draw a scene.
- `requirements-vision.txt` — cv2 (optional, needed for reframing).
- `requirements-llm.txt` — llama-cpp (optional, heuristic scoring otherwise).

CUDA is unavailable on this machine (`cublas64_12.dll` missing), so CPU/int8 is chosen;
that is handled correctly.

Whisper model data is present (`models/stt/models--Systran--faster-whisper-small`,
~972 MB), YuNet (232 589 B, sha256 verified) and Qwen3-0.6B (639 MB, verified) are
present in `AI-Clipper\models`.

---

## 10. Packaging (Phase 10)

What `LATEST_APPLICATION` contains today:

```
NoClip.exe (91 648 B, 2026-10-25 23:20)   Flutter runtime DLLs (flutter_windows, libmpv,
data/ (app.so, flutter_assets, icudtl.dat) libEGL, libGLESv2, d3dcompiler, vulkan, zlib)
VERSION.txt (handwritten)                  engine/ = core/, services/, engine.py, rpc.py,
                                           logging_setup.py, requirements*.txt, __pycache__
```

What it does **not** contain: a Python runtime, FFmpeg/ffprobe, Whisper/YuNet/LLM
models, or any installer. The exe therefore requires the developer machine's
`python` on PATH with all packages, plus FFmpeg on PATH, plus `%USERPROFILE%\AI-Clipper\models`.
`VERSION.txt` states this, which is honest, but it means the package is not portable.

Reproducibility: there is **no packaging script or documented procedure**. Nothing in
`docs/`, `README.md` or the repo mentions `LATEST_APPLICATION`; the folder is produced by
whatever copy commands were typed at the time. The engine copy currently matches source
(verified with `diff -rq`), but `__pycache__` and `requirements*.txt` are shipped and
`engine/__init__.py` is not.

---

## 11. Core / Workflow / Optional classification (Phase 8)

**Core (app cannot start without):** `engine.py` + `rpc.py`, `SettingsService`,
`StorageService`, `ProjectsService`, `JobsService`, `QueueService`/`QueueStore`,
`FfmpegService` (the app reports its absence honestly, but every workflow needs it).

**Workflow — Clip Video:** `TranscriptionService` (+`gap_transcriber`),
`ClipsService` (+`editorial_service`), `VisionService` (optional but required for face
reframing), `RenderService` (+`crop_planner`), `EditorService`, `MediaService`.

**Workflow — Create Video:** `create_video_service`, `story_service`, Pillow, pyttsx3,
FFmpeg, plus `JobsService`.

**Optional:** `YoutubeService`+`SecretsService`, `AutopostService`, `AnalyticsService`,
`CampaignService`, `ComplianceService`, `LlamaService`, `OneClickService` (composite).

The code mostly draws these lines correctly. The failure is that a **workflow**
dependency (STT, vision) is presented as unavailable with no remediation, and that the
health surfaces (§12) do not distinguish workflow readiness from engine connectivity.

---

## 12. Health check (Phase 12) — what the user can actually see

There are three independent, non-agreeing health signals:

1. `EngineStatusChip` — `stopped | starting | running | restarting | error` only. It
   says "Engine running" as soon as `engine.ready` arrives. It cannot express
   "connected but STT missing".
2. `diag.run` — 6 checks (`engine`, `python_deps`, `settings`, `structure`, `storage`,
   `ffmpeg`). The `engine` check is permanently broken (§7). There is **no** check for
   STT, vision, LLM, models, or Create Video.
3. `stt.info` / `vision.info` / `llm.info` — per-capability, but wrong right now because
   the warm-ups never ran: `import_ok: false` with `import_error: null`.

So the app currently cannot say "Engine: connected / Clip Video: dependency missing /
Create Video: ready". It says "Engine running" while transcription is impossible, and
Diagnostics reports a failure in the engine check itself.

Suggested target states (not implemented): `ENGINE_CONNECTED`, `ENGINE_STARTING`,
`ENGINE_FAILED`, `DEPENDENCY_ERROR` (with the package and the fix), `WORKFLOW_READY`.

---

## 13. Development vs packaged (Phase 11)

| Aspect | Development (`flutter run`) | Packaged (`LATEST_APPLICATION\NoClip.exe`) |
|---|---|---|
| Engine script | found by walking up from `Directory.current` → `NoClip\engine\engine.py` | found by walking up from the exe dir → `LATEST_APPLICATION\engine\engine.py` |
| Engine content | source tree | copy at build time (currently identical) |
| Python | probed: `AI_CLIPPER_PYTHON`, `settings.python_path`, `python`, `py -3`, `python3` | same code path, so it depends on whatever PATH has |
| Workspace | `%USERPROFILE%\AI-Clipper` unless `data_root` overridden | same |
| Logs | `AI-Clipper\logs\engine.log` | same |
| Model paths | `AI-Clipper\models\...` | same |
| Behaviour difference found | **none by design**; the earlier divergence was the stub engine and the FFmpeg stdin hang, both now fixed | — |

The one real divergence risk is `python` resolution: `py -3` (3.14.3) has no
`llama_cpp`, so an ordering change in PATH silently changes LLM availability. Nothing
records which interpreter a given run used except `engine.info.python_executable`.

---

## 14. Test status (Phase 13)

Engine — `python engine/run_tests.py`:

```
Ran 461 tests in 59.5s
FAILED (failures=2, errors=5)      → 454 passed, 7 failed, 0 skipped
```

All 7 failures are in `tests/test_render_service.py`:

- 5 errors: `test_static_subject_yields_one_keyframe`,
  `test_moving_subject_yields_few_keyframes`, `test_smooth_track_reduces_jitter`,
  `test_track_interpolates_missing_faces`, `test_expression_survives_extremes` —
  all `UnboundLocalError: local variable 'fallback_flags' referenced before
  assignment` at `crop_planner.py:395`.
- 2 failures: `test_vertical_position_is_tracked_when_the_frame_allows_it`
  (`240 not less than 240`) and `test_plan_face_mode_tracks_and_uses_track`
  (`'center' != 'face'`).

Note: the earlier claim of "12 failures including gap recovery" does not reproduce.
`test_gap_recovery.py` passes; gap recovery is nonetheless dead at runtime (§7).
That is a gap in coverage, not a failing test.

Flutter — `flutter test`:

```
123 tests, 117 passed, 6 failed
```

All 6 are in `test/widget_test.dart` and all are stale-test artefacts:

- `shell shows all 14 destinations…` — there are now 15 nav items.
- 5 analytics tests tap the rail icon by position; at the 800×600 test size the rail
  scrolls and the icon is off-screen (`Offset(40, 643) outside 800x600`).

No runtime defect is demonstrated by these 6; the app's rail scrolls.

**Create Video has zero automated tests** — no Python test and no Dart test mentions
`create_video`, `CreateVideoPage`, or the pipeline. Its correctness rests entirely on
manual runs.

---

## 15. Critical problems, ranked

### Critical

1. **STT and vision are never warmed up in the shipped engine.**
   `engine.py` imports the services but never calls `warm_up_stt_imports()` /
   `warm_up_vision_imports()`. Evidence: packaged engine reports
   `stt.info.import_ok=false`, `vision.info.import_ok=false`,
   `llm.info.import_ok=false`, while the same interpreter imports all three
   successfully; calling the warm-ups manually flips both to `true`. Consequence:
   Clip Video transcription fails with `STT_UNAVAILABLE`, face tracking is skipped,
   and the UI blames missing packages.
2. **No version control.** `Desktop/NoClip` is untracked inside a git repo rooted at
   `C:/Users/John Lloyd`; zero files of this project are tracked. Every fix in this
   project's history is unrecoverable.

### High

3. Create Video reports success despite failed stages; TTS failure becomes 1 s of
   silence with `success: true`.
4. `crop_planner.build_track` `UnboundLocalError` (7 failing tests, reframing degraded).
5. Gap recovery disabled at runtime by `settings.get("gap_recovery", True)` TypeError,
   swallowed as "non-fatal".
6. Packaging is unreproducible and undocumented; the package needs the dev machine's
   Python, FFmpeg and models.
7. Create Video artifact layout: `job_dir` at `create_video/<job>` but visuals,
   narration and captions at `create_video/create_video/<job>/…` (`create_video_service.py:319`); `create_video.reject`
   deletes only `job_dir`, leaving 7 orphaned nested job folders on disk today.
8. Zero automated coverage for Create Video.

### Medium

9. Module-global `_OUT_DIRS` makes concurrent Create Video jobs collide.
10. `music_enabled` / `sfx_enabled` are validated, passed through and silently ignored.
11. Create Video and gap recovery invoke literal `ffmpeg`/`ffprobe`, ignoring
    `ffmpeg_path`/`ffprobe_path`.
12. `requirements.txt` omits `pyttsx3` and `Pillow`, both required by Create Video.
13. `diag.run`'s engine check always fails (wrong context object).
14. Two review states (`EDL.review` and `projects/hub_reviews.json`).
15. Dead files that mislead: `write_service.py`, `fix_*.py`, `replace_handler.py`,
    `engine.py.bak`, `logging_setup.py`, dead visual/face helpers.
16. Two workspaces on disk; 49 job dirs and 100+ MB of scratch inside the source tree.
17. Documentation drift: `ARCHITECTURE.md` says analytics is locked (it ships),
    describes only the Phase 1–4 service list, and no doc mentions Create Video;
    `ENGINE_PROTOCOL.md` does not document `create_video.start/reject`.
18. `CreateVideoPage._openPlayer()` returns silently when the file is missing, so a
    completed job can show a review screen with no player and no message.

### Low

19. `LockedPage` is dead and its `default` branch contains a latent `phase!` crash.
20. Version identity drift: `pubspec.yaml` name `ai_clipper`, version `0.1.0+1`;
    engine `0.1.0`; package `VERSION.txt` "Build 3"; product name NoClip.
21. `engine/__pycache__` and `requirements*.txt` are shipped in the package;
    `engine/__init__.py` is not.
22. `h_storage_remove_render` reaches into `ctx.render._meta_path` (private API).
23. `engine/` has no `pyproject`/`setup.cfg`; the suite runs only through
    `run_tests.py`.
24. `%TEMP%noclip_stdout.txt` in the repo root shows an unquoted shell redirect bug in
    some older script.

---

## 16. Recommended cleanup plan (ordered, nothing done yet)

1. **Put the project under version control** (init a repo in `NoClip`, `.gitignore`
   build/, .e2e/, models, workspaces, `*.wav`, `LATEST_APPLICATION/`), commit the
   current state as the baseline. Do this before any fix so every later change is
   revertible.
2. **Restore the engine warm-up** — one call to each warm-up at the top of `main()`,
   before `emit_event("engine.ready")`, and make `stt.info`/`vision.info` report
   `done=false` distinctly from `import failed`.
3. **Make failure loud in Create Video**: fail the job when visuals/TTS/render/QC
   fail; never write a silent WAV as success; remove the unconditional
   `success = True`.
4. **Fix `build_track`** (`fallback_flags` must exist on every path) and the two
   tracking assertions; this closes all 7 engine test failures.
5. **Fix `settings.get("gap_recovery", True)`** (add an optional default to
   `SettingsService.get`), then add a test that asserts recovery actually runs.
6. **Fix the Create Video paths**: one `job_dir`, no `create_video/create_video`
   nesting; delete the nested dirs and make `create_video.reject` remove the whole
   job; replace `_OUT_DIRS` with an explicit per-run argument.
7. **Single health model**: repair `diag.run`'s engine check, add STT/vision/model
   checks, and expose `ENGINE_CONNECTED` / `DEPENDENCY_ERROR` /
   `WORKFLOW_DEPENDENCY_MISSING` to the chip.
8. **Packaging script** (`tools/package.ps1`): clean build → copy explicit allow-list
   → write VERSION with a source hash → optionally bundle python + ffmpeg + models.
   Document it in `docs/`.
9. **Delete dead code and stray artifacts** only after 1–8: `engine/*.bak`,
   `write_service.py`, `fix_*.py`, `replace_handler.py`, `logging_setup.py`,
   dead vision helpers, `engine/projects/`, the repo-root workspace and the 88 MB of
   scratch, `locked_page.dart`.
10. **Docs**: add Create Video to `README`, `ARCHITECTURE`, `ENGINE_PROTOCOL`; correct
    the analytics/locked text; add the packaging section.
11. **Tests**: Create Video (story → scene timing → artifact layout → QC failure →
    reject cleanup → concurrency), plus the settings-default regression. Fix or
    rewrite the 6 stale Flutter tests (15 destinations, scroll-before-tap).
12. **Housekeeping**: `requirements.txt` += `pyttsx3`, `Pillow`; unify FFmpeg
    invocation behind `FfmpegService`; one review-state owner.

---

## Appendix — evidence

- `LATEST_APPLICATION\engine\engine.py` spawned with no arguments:
  `engine.ready {engine_version 0.1.0, pid …, data_root C:\Users\John Lloyd\AI-Clipper}`;
  `ping` → pong; 81 methods.
- `stt.info` → `faster_whisper: null, ctranslate2: null, import_ok: false,
  import_error: null, cuda_runtime_reason: "cuBLAS 12 not loadable"`.
- `vision.info` → `import_ok: false, model_present: true, sha256_verified: true`.
- `llm.info` → `import_ok: false, model_present: true, sha256_verified: true`.
- `python -c` in the same interpreter: all four modules import; after calling
  `warm_up_stt_imports()` / `warm_up_vision_imports()` the state flips to
  `modules present: True / cv2 present: True`.
- `diag.run` → `engine: fail — AttributeError: 'EngineContext' object has no attribute
  'engine_version'`; `python_deps`, `settings`, `structure`, `storage`, `ffmpeg` pass.
- `diff -rq engine LATEST_APPLICATION/engine` → identical except `__init__.py`,
  `run_tests.py` (and excluded tests/dev files).
- `find create_video/create_video -maxdepth 2` → 7 nested job folders containing
  only `visuals/ narration/ captions/`, none removable by `create_video.reject`.
- `git -C C:/Users/John\ Lloyd status --short -- Desktop/NoClip` → `?? Desktop/NoClip/`.
- Engine suite log: `.e2e/tmp/audit_engine_tests.log`;
  Flutter suite log: `.e2e/tmp/audit_flutter_tests.log`.
