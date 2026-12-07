# Development Guide

## Daily commands

```powershell
# Python engine
python engine\run_tests.py                  # all offline engine unit tests (826 in H.4)
python engine\tests\smoke_test.py           # integration smoke suite (real subprocess)
python engine\tests\oneclick_e2e_test.py    # ONE-CLICK product workflow E2E
                                            # (SAPI speech -> Whisper -> discovery
                                            #  -> 9:16 render + QC -> review ->
                                            #  approve -> second video; measured
                                            #  speed_x. Skips without SAPI/STT)
python engine\tests\face_reframe_e2e_test.py  # real-face reframing E2E
                                            # (moving face -> YuNet track ->
                                            #  moving crop -> QC, re-detected
                                            #  independently; skips offline)
python engine\tests\transcription_e2e_test.py  # Phase 2 real-speech E2E
                                            # (needs ffmpeg, SAPI, internet
                                            #  for the first model download)
python engine\tests\llm_e2e_test.py         # Phase 3 real-Qwen3 scoring E2E
                                            # (needs requirements-llm.txt;
                                            #  downloads ~610 MB once)
python engine\tests\render_e2e_test.py      # Phase 4 real render E2E (34 checks)
                                            # (needs ffmpeg + libass;
                                            #  downloads 232 KB YuNet once;
                                            #  verifies -14 LUFS normalisation
                                            #  and every caption preset)
python engine\tests\editor_e2e_test.py      # Phase 5 real EDL E2E
                                            # (real edit -> per-segment render
                                            #  -> concat join; measures overlay
                                            #  pixels + audio gain dB)
python engine\tests\full_chain_e2e_test.py   # cross-phase chain E2E
                                            # (real speech -> real transcription ->
                                            #  discovery -> real 9:16 render, one project)
python engine\tests\compliance_e2e_test.py   # Phase 7 real campaign/compliance E2E
                                            # (campaign -> attach -> evaluate ->
                                            #  override -> publish_ready)
python engine\tests\publishing_e2e_test.py   # Phase 8 real publishing E2E
                                            # (loopback OAuth connect -> token
                                            #  exchange -> publish gate; local
                                            #  test servers, no Google calls)

# Flutter app
flutter run -d windows                      # dev run
flutter analyze                             # must stay at 0 issues
flutter test                                # Dart unit + widget tests (178 in H.4)
flutter build windows                       # release-ish verification build
```

## Conventions

- **Python**: stdlib + psutil + faster-whisper (Phase 2) + optional
  llama-cpp-python (Phase 3, `requirements-llm.txt`) + optional
  opencv-python (Phase 4, `requirements-vision.txt`) only unless a phase
  justifies more. Tests use `unittest` (zero test deps). Type hints on
  public functions. Every subprocess call goes through `core.proc.run_command`
  (list args, no shell, always a timeout). Timestamps are UTC ISO-8601.
- **Dart**: one dependency policy — add a package only when the engine/UI
  genuinely needs it (currently `provider` + `file_picker` for the Phase 2
  import dialog). Null-safe, no `dynamic` APIs at UI boundaries — parse
  engine payloads into typed models in `lib/models/`. Analyser stays at
  zero findings; no per-file ignores without a justification comment.
- **Protocol**: any engine method addition updates `docs/ENGINE_PROTOCOL.md`
  and gets a Python test + (when UI-visible) a Dart fake entry.

## Security checklist (every phase)

- [ ] No `shell=True`; all subprocess args are lists
- [ ] All paths built via `safe_join`; IDs validated; filenames sanitised
- [ ] Deletes go to `<data_root>/.trash/` (recoverable)
- [ ] No admin rights required anywhere
- [ ] stdout stays protocol-only; logs contain no secrets (Phase 8: tokens
      never logged, stored DPAPI-protected)
- [ ] New dependencies pinned (`engine/requirements.txt`, `pubspec.yaml`) and
      auditable; unused ones removed in the phase's cleanup pass
- [ ] Network activity (when a phase introduces it) is explicit + UI-indicated

## Cleanup discipline (end of every phase)

- Remove dead code, unused imports/deps/assets, debug prints, abandoned
  config.
- `flutter analyze` 0 issues; `python -m compileall engine` clean.
- Docs updated to match reality — including this file's test counts.

## Phase 2 engineering notes (Windows-specific, learned the hard way)

- **Do not import numpy-based packages from worker threads.** Importing
  faster-whisper (numpy → DLL loads) from an RPC worker thread while the
  main thread blocks on piped stdin **deadlocks** the engine (proven with a
  minimal repro + faulthandler dump; set `AI_CLIPPER_DEBUG_STACKS=1` to get
  periodic stack dumps when debugging hangs). Fix: `warm_up_stt_imports()`
  runs once on the MAIN thread at engine startup and caches the modules;
  handlers only read the cache — never import STT lazily.
- **A visible CUDA device ≠ usable CUDA runtime.** ctranslate2 can report a
  CUDA device while cuBLAS is missing, then throw only at first inference
  (`cublas64_12.dll not found`). Fix: `_probe_cuda_runtime()` loads
  `cublas64_12.dll` via ctypes during warm-up; the device plan puts CUDA
  first only when the probe passes, and a run that still hits a CUDA
  runtime error retries once on CPU (`_is_cuda_runtime_error`).
- **file_picker v13 API**: the facade is static — `FilePicker.pickFile(...)`
  returning `Future<PlatformFile?>` — there is no `FilePicker.platform`
  accessor anymore, and `PlatformFile.path` is null for non-file URIs.
- **H.4 import/export safety**: imports stage under `.noclip-import-*`, write a
  journal before any destination is touched, and move `projects/<id>` last.
  `recover_imports()` rolls back a crash between moves. Do not extract an
  archive directly into the workspace or reuse a destination without checking
  it is absent.
- **H.4 encoder selection**: `h264_encoder=auto` resolves against the bundled
  FFmpeg's real `-encoders` list. The LGPL shared build has `h264_mf` but no
  `libx264`; do not add new hardcoded `libx264` commands. Use
  `FfmpegService.video_encoder_args()` so a configured encoder is either used
  or reported as unavailable.
- **Optional heavy deps get their own requirements file**
  (`requirements-llm.txt`) and a main-thread warm-up (`warm_up_llm_imports`)
  exactly like the STT stack; the engine degrades to the heuristic scorer
  when the runtime is missing, and `diag.llm` warns instead of failing.
- Cancellation is cooperative: long runners must call `job.check_cancel()`
  between units of work (the transcription loop checks per segment and
  again after the final flush so a late cancel still lands).

## Phase 7 engineering notes (campaigns + compliance)

- **Verdicts must be severity-ordered, not first-or-last-check.** The
  compliance verdict is `VERDICTS[max(check severity)]` over the ordered
  tuple `("passed", "warning", "human_review_required", "failed")`. The
  first implementation took the verdict from the last check and a FAIL after
  PASSes reported `passed` — the ordering test now forbids that forever.
- **`renders.list` returns summaries; compliance needs `render.get`.** The
  list summaries strip `plan.overlays`, so branding checks read the full
  render record via `render.get`. A fake render object in tests would have
  hidden this — the tests encode REAL libx264 renders.
- **Campaign list ordering must not trust the clock.** This machine's wall
  clock advances in ~0.5 ms quanta: 50k `datetime.now()` calls produced only
  41 distinct values, so back-to-back `create()` calls return the IDENTICAL
  `created_at`. An earlier fix framed timestamps as the fix (and its
  fractional half accidentally mixed `time.monotonic()` into a wall clock);
  both were wrong — ties just fell back to file order and could list
  oldest-first. `list_campaigns` now sorts by `created_at` with store
  position (campaigns.json is append-only, later position = later create)
  as the tie-breaker, and a regression test forces identical timestamps
  via a mocked `time.strftime` to pin the order regardless of clock behavior.
- **Attach/detach writes BOTH sides** (`campaign.project_ids` AND
  `project.campaign_id`) in the same critical section. A one-sided write
  leaves the two documents silently disagreeing.
- **`review.get` merges the stored compliance report** into the review
  payload (status/detail/publish_ready/override + render_blockers), so
  clients that never call `compliance.get` still see the real verdict. The
  editor's honest `not_evaluated` stands whenever no stored report exists.

## Phase 8 engineering notes (YouTube publishing)

- **`connected` is earned by a real refresh, never by decryption.**
  `SecretsService.status()` stops at `unknown` unless a live refresher
  actually exchanged the refresh token for an access token; scope mismatch
  maps to `stale`. A first implementation that trusted the blob's metadata
  would have reported `connected` for a revoked grant — the gate tests pin
  the honest behaviour (`publish("...")` → `YT_NOT_CONNECTED`).
- **Resume offsets come from the server, not local counters.** After any
  retry the engine PUTs nothing until it asks the session (`bytes */<size>`
  probe or the `308 Range` of the last chunk) where to continue. Trusting a
  local byte counter after a dropped connection would corrupt uploads
  silently.
- **Retry only what the retry semantics allow**: 500/502/503/504 back off
  (2/5/15 s); 4xx and a `Location`-less init are terminal immediately.
  Retrying a 4xx would just repeat the same rejection.
- **The OAuth `state` must be verified by the loopback server, not the
  client.** `_LoopbackServer.accept_one(expected_state=...)` refuses a
  redirect with a foreign/missing state, closing the classic cross-request
  CSRF hole on a shared 127.0.0.1 port.
- **No secret ships at all.** NoClip contains no OAuth client. The user
  registers their own Google "Desktop app" client and pastes the id/secret
  into the app, which stores them with DPAPI (`youtube.client.set`); env
  `NOCLIP_YT_CLIENT_ID`/`NOCLIP_YT_CLIENT_SECRET` override it for
  development. Without a client, publishing fails with `YT_NOT_CONFIGURED`
  and an actionable message instead of sending a fake secret to Google.
- **PKCE (S256) on the loopback flow.** The redirect is plain HTTP on
  127.0.0.1, so the authorization code is protected by a verifier that
  never leaves the process. The redirect port is OS-assigned (`port: 0`),
  which Google accepts for Desktop clients; `state` is still verified by
  the loopback server.
- **Connect tests run against localhost doubles** via the `NCLIP_TEST_YT_*`
  env overrides (token/upload/video/userinfo/channel) — no real Google
  traffic in tests.
- **Flutter gotchas learned this phase:** `EmptyState` is a
  `SingleChildScrollView` — it needs a bounded parent (wrap it in a
  `SizedBox(height: …)` inside a `ListView`); chained `??`/method calls do
  not promote a nullable field, so the AppState cache getter assigns to a
  local first; `DropdownButtonFormField.value` (use `initialValue:` in
  this codebase) renders no text until the menu opens — tests must open
  the menu and tap `.last`. Behaviour changes still need UI review after
  the memory-tool incident; verify against the running app.

## Phase 9 engineering notes (automatic posting)

- **Full automation is confirmed server-side.** The UI confirmation dialog
  is not the gate — `autopost.configure` rejects `{mode: full}` without
  `confirm_full: true`, and enabling an unconfirmed full mode raises
  `MODE_CONFIRMATION_MISSING`. A stray partial update or a hand-crafted
  RPC cannot arm the feature.
- **Limits read the history, not memory.** Every publish start appends
  `{action, project_id, render_id, job_id, at, at_epoch}` to
  `settings/autopost.json`; max/day, min-interval and retry-cap all
  evaluate against those records, so limits survive engine restarts and a
  crash cannot reset the budget. History in the RPC response is capped at
  the last 50 entries (the full trail stays on disk).
- **One upload implementation.** Auto-posting never uploads by itself: in
  full mode (or on a semi confirmation) it calls the same
  `jobs.start(youtube_publish, ...)` + `YoutubeService.publish` runner the
  manual path uses. A blocked candidate is reported with machine codes and
  left alone.
- **Dart parsing of autopost payloads is defensive** (`if (body is Map)`):
  the engine always returns `{autopost: ...}`, but the fake gateway in
  tests returns `{}` for uncanned methods — a hard cast would throw a type
  error in every widget test that does not care about autopost.

## Known Phase 1 limitations (documented, on purpose)

- The Python engine must be startable — Python 3.10+ on PATH (or
  `python_path` setting). Bundling a portable interpreter is still an open
  packaging task (was planned alongside Phase 2; deferred to a later
  packaging pass).
- Phase 2 adds: transcription runs on CPU when the CUDA 12 runtime DLLs are
  absent (install CUDA 12 / cuBLAS to enable the GPU path); interrupted
  transcriptions do not resume mid-run — a cancelled run restarts from the
  beginning. The Phase 6 queue persists that state (position, attempts,
  measured time) and restarts the unit of work on resume.
- Phase 3 adds: the LLM scorer is CPU-bound on this machine (~30 s per
  candidate on the 0.6B Q8_0 model) — suited to short-project discovery;
  larger models / GPU builds are a settings-time swap, not engine changes.
  Top-N/threshold pickers are deferred; manual selection + overrides cover
  the workflow today.
- Phase 4 adds: `Process.stdin` **cannot have overlapping flushes** —
  concurrent writes throw `Bad state: StreamSink is bound to a stream`. The
  app fires several RPCs at once (`Future.wait`), so every line goes through
  `SerializedLineWriter` in `engine_transport.dart`. Do not bypass it.
- Phase 4 adds: the `ass` filter needs its path **single-quoted** inside the
  filtergraph (`ass='C\:/…/x.ass'`); unquoted, the `C:` colon is parsed as
  the start of the next option. Paths with spaces work once quoted.
- Phase 4 adds: `blackdetect`'s `pix_th` is a per-pixel *luma* threshold
  (0–1), not "fraction of the frame that must be black". `0.90` marks a
  perfectly good render as 100 % black; the default `0.10` is correct.
- Phase 4 adds: the YuNet `.onnx` is stored in **Git LFS** — raw/jsDelivr
  return a 131-byte pointer. Fetch it from `media.githubusercontent.com`
  and check the LFS object id (sha256).
- Phase 5 adds: editing is **non-destructive** — `edit.json` holds windows
  into the source, never new media. Any `apply`/`undo`/`redo` resets the
  review verdict, because a verdict describes the cut it was made against.
- Phase 5 adds: FFmpeg `drawtext` **needs an explicit `fontfile`** when
  fontconfig is absent (Windows): without one it segfaults mid-encode.
  Overlays also go **after** `ass=` in the filter chain so titles sit above
  captions.
- Phase 5 adds: `media.thumbnail` is restricted to files inside the
  workspace root. Do not relax it — it is the only new RPC that takes a
  caller-supplied path that is not a project source.
- CPU% requires psutil; without it RAM/VRAM/storage still report but CPU
  shows "n/a" rather than a fake number.
- Phase 6 adds: the queue's SQLite handle must be **closed** — on Windows an
  open `queue.db` blocks deleting the workspace (it broke 21 tests with
  `WinError 32`). `EngineContext.close()` closes it; the engine's shutdown
  path and every test that builds a context must call it.
- Phase 6 adds: `Job.check_cancel()` is the **single** cooperative stop point
  and it also raises `JobPaused`. Runners only ever catch `JobCancelled`, so
  pause/cancel clean up identically (FFmpeg is killed) — keep `JobPaused` a
  subclass of it, and never bypass `check_cancel()` in a runner.
- Phase 6 adds: publish a job's terminal state **once**, after its measured
  `work_s` is on the job. Recording the status and emitting it separately
  means clients can observe `completed` with no throughput.
- Phase 6 adds: a paused render restarts its encode on resume (FFmpeg has no
  resume point). Queue position, attempt count and measured time survive; the
  re-run does not pretend to continue mid-file.
- **`rpc.encode_message` is ASCII-only (`ensure_ascii=True`) on purpose.** Do
  not "optimise" it back to `ensure_ascii=False`. Real model output contains
  lone surrogates (a tokeniser splitting a multi-byte character returns one),
  which cannot be UTF-8 encoded: writing that line raised
  `UnicodeEncodeError` inside an RPC worker, the executor swallowed it, and
  the client waited forever for a reply — the whole app looked frozen while
  `ping` still answered. `\uXXXX` escapes decode identically in any JSON
  parser, so the wire format loses nothing. If a write ever fails anyway,
  `EngineContext.send()` retries with `rpc.ascii_safe_line()` rather than
  raising, and `rpc.sanitize_text()` strips unpaired surrogates and control
  characters from untrusted text before it is stored or emitted.
- `storage.open` uses `os.startfile` (Explorer) — Windows-only, which is the
  target platform.
- The engine trusts the app that spawned it (parent-child); there is no
  auth on the stdio channel because only the app can write to it.
