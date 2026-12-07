# NoClip — Milestone H.2 Final Report

Date: 2026-11-12
Release candidate: `LATEST_APPLICATION/NoClip.exe`
Version: `0.1.0+2` (Windows file version `0,1,0,2`)
SHA-256: `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`

Preserved packages:

- H.1: `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H1`,
  SHA-256 `1C3D9FC65427505583923182115AC621EA19216426F31A92D6023C84730A7426`
- H: `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H`,
  SHA-256 `B81A424C44FBB200C5FF0DAEF78CB11F7F5D215668ADF957347FD319FD97D34B`

## Release decision

# ⛔ NOT READY FOR CONTROLLED BETA

H.2 fixed the engine teardown, made GUI evidence desktop-independent, pinned and
verified Whisper models, added restorable project export, and aligned release
metadata. The packaged application also completed the full GUI acceptance run.

The release still fails two external gates:

1. **FFmpeg redistribution is not cleared.** The bundled
   `9.0.2-full_build-www.gyan.dev` binary is GPLv3, statically linked, and
   includes libx264/libx265. The package has no complete corresponding source
   or reviewed written source offer. A notice alone does not satisfy this.
2. **No independent clean Windows machine has run the gate.** All evidence is
   from the developer machine (albeit with a hostile PATH and package-local
   runtime).

Live YouTube/OAuth/upload/analytics and Exa remain blocked by missing accounts
and keys. They are not counted as passing.

## H.3 distribution investigation addendum (2026-11-12)

No H.2 package, encoder or release binary was changed in H.3. The route
comparison, clean-VM procedure and beta-scope recommendation are in
`docs/MILESTONE_H3_DISTRIBUTION_PLAN.md`.

H.3 recommends **Option A** for the first controlled beta: retain the verified
GPLv3 FFmpeg build and ship exact corresponding source/build materials,
notices and a reviewed source offer. This is conditional on obtaining the
exact dependency sources and build scripts from the provider. If those cannot
be obtained, Option A cannot be completed and the LGPL encoder route becomes
required. No implementation starts without approval.

The clean-VM gate remains **BLOCKED**: no VM is available. The executable
procedure is ready in the H.3 plan. Beta scope recommends keeping YouTube,
Exa and CUDA outside the supported promise; local processing remains the
essential workflow.

The H.2 package remains unchanged at SHA-256
`DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`.
No new package was built in H.3.

## 1. Root causes and fixes

### A. Engine teardown race (Task 1)

**Root cause:** `AutonomousService` starts daemon plan threads but
`EngineContext.close()` only stopped workflows, analytics, queue and jobs. A
plan thread could still write `autonomy/activity.json` while Windows removed the
temporary workspace, producing `WinError 32` and `WinError 145`. A pending
“start again” could also race shutdown.

**Fix:**

- Added `AutonomousService.close()`: marks closing, sets stop, joins every live
  plan thread with a bounded deadline, then acquires the activity write lock to
  prove no write is in flight.
- `_start()` refuses new workers while closing.
- The plan-thread `finally` block no longer restarts a pending worker during
  shutdown.
- `EngineContext.close()` calls autonomy shutdown first, before queue/executor
  cleanup.
- The autonomy test class uses one cleanup path: close context, then remove the
  temp workspace.
- Added a regression test that approves a plan, waits for terminal state, closes
  autonomy, and asserts no live worker remains before cleanup.

**Result:** Full engine suite **812 tests, OK, 598.041 s, no teardown errors**.
The formerly failing test passes in isolation in 1.5 s.

### B. GUI acceptance / screenshots (Task 3)

**Root cause:** Evidence came from a PowerShell desktop copy and required NoClip
to own the OS foreground. When another window was active, the capture could
record Edge, AION2 or a 160×28 strip; later a stale foreground gate still failed
a valid in-app interaction. The app/bridge could also close while the harness was
waiting on the desktop.

**Fix:**

- Wrapped the app root in a `RepaintBoundary` keyed for test capture.
- Added a bridge-only `screenshot` action that rasterises NoClip's own live
  widget tree to PNG. It does not depend on focus, z-order, occlusion or which
  desktop window is active.
- The harness now validates the PNG signature, decodes the bridge response,
  requires at least 800×600 and 20 KB, and writes the image itself.
- Removed the stale “NoClip must own foreground before Ranking Studio” failure.
- Bridge interactions still use the mounted widget tree and real callbacks.

**Result:** full packaged GUI acceptance **140/140 PASS, exit 0**. Seventeen
H.2 screenshots, all 1584×961, including:
`01_clip_workflow_ready.png`, `02_processing.png`, `03_complete.png`,
`04_review_hub.png`, `05_clip_detail.png`, `06_start_another.png`,
`07_after_restart.png`, `07_research_results.png`, `08_research_report.png`,
`08_research_after_restart.png`, `09_assets_tab.png`,
`09_ranking_render.png`, `10_ranking_approved.png`,
`11_workflow_created.png`, `11_ranking_after_restart.png`,
`12_autonomy_creator.png`, `08_after_delete.png`.
Two images were visually inspected: the Clip Workflow page and the Rendering
page in Ranking Studio both show NoClip's real UI and rendered output.

No dedicated Windows desktop session was created. Instead, the capture path was
moved inside NoClip's own render tree, so the run no longer depends on desktop
focus or an idle machine. That is a deliberate substitute for the H.1 desktop
capture approach; it does not claim to verify OS-level window z-order.

### C. FFmpeg licensing (Task 2)

**Finding:** `ffmpeg.exe` and `ffprobe.exe` are the gyan.dev 9.0.2 full build,
GCC 16.2.0, static, configured with `--enable-gpl --enable-version3` and
`--enable-libx264 --enable-libx265`. `ffmpeg -L` reports GPLv3-or-later.
Redistribution requires complete corresponding source, license/notices and a
valid source offer. The package has none of those.

**Action:** documented exact artifacts, hashes, obligations and options in
`docs/MILESTONE_H2_FFMPEG_LICENSING.md` and `THIRD_PARTY_NOTICES.md`.
No encoder/build was changed: NoClip currently invokes `libx264`, and replacing
it without a new render/quality regression pass would alter validated behavior.
**Status: BLOCKED. No compliance claim is made.**

### D. Whisper model integrity (Task 4)

**Root cause:** Model sizes were accepted from settings, but downloads were not
pinned to immutable revisions and there was no checksum/size verification or
recovery policy.

**Fix:**

- Pinned all five supported variants (`tiny`, `base`, `small`, `medium`,
  `large-v3`) to exact Hugging Face commits and `model.bin` SHA-256 values.
- Passed `revision=` to faster-whisper.
- Added size checks for support files and `model.bin`; hashes `model.bin` once
  and caches the result by size/mtime.
- Added `STT_MODEL_INCOMPLETE`, `STT_MODEL_CORRUPT` and unsupported-model
  errors with explicit recovery instructions.
- Did **not** auto-delete model data.
- Documented storage and download behavior in
  `docs/MILESTONE_H2_MODEL_INTEGRITY.md`.

**Evidence:** 5/5 new model-integrity tests pass; bundled `tiny`/`small`
snapshots match their pinned hashes. No extra variants were downloaded.

### E. Workspace data safety (Task 5)

**Root cause:** Backup was manual documentation only; deleting a project was
permanent, with no in-app export.

**Fix:**

- Added `projects.export`: writes an atomic, restorable
  `<name>-<id>.noclip.zip` containing project metadata, source media, extracted
  audio, renders, edit cache, publication ledger and archived publication
  history.
- Added an Export backup action to each project row.
- Added a restore procedure (extract into workspace root while NoClip is closed).
- Confirmed destructive delete still requires an explicit confirmation naming
  the artifacts, and publication history is archived before deletion.
- No database or on-disk schema migration was introduced.

**Evidence:** `engine/tests/test_project_export.py` 2/2 pass.
Remaining limitation: export is not a transactional snapshot; no in-app import
or automatic scheduled backup yet. See
`docs/MILESTONE_H2_WORKSPACE_SAFETY.md`.

### F. Version metadata (Task 6)

**Root cause:** `pubspec.yaml` said `0.1.0+1`, `Runner.rc` fell back to `1.0.0`,
and `package.ps1` hard-coded `Version: 0.1.0`. A rebuild could therefore
produce inconsistent metadata.

**Fix:**

- Set the application version to `0.1.0+2`.
- Aligned the Windows fallback to `0,1,0,2` / `"0.1.0+2"`.
- `package.ps1` now derives the version from `pubspec.yaml`, writes the Windows
  file version, and emits `release-manifest.json`.
- Added `tools/verify_release_metadata.py`, which checks pubspec, `VERSION.txt`,
  manifest, Windows file version and actual EXE SHA-256.

**Result:** metadata verification **PASS** for the final package; Windows
product version reports `0.1.0+2`.

## 2. Files changed

| File | Change |
|---|---|
| `engine/services/autonomous_service.py` | shutdown/join, closing guard, no restart during close |
| `engine/engine.py` | call autonomy shutdown; `projects.export` handler |
| `engine/tests/test_autonomous_service.py` | ordered cleanup + teardown regression |
| `engine/services/transcription_service.py` | pinned model specs, verification, integrity errors |
| `engine/tests/test_model_integrity.py` | new integrity tests |
| `engine/services/projects_service.py` | atomic restorable project export |
| `engine/tests/test_project_export.py` | new export tests |
| `lib/testing/app_capture.dart` | test-only RepaintBoundary PNG capture |
| `lib/testing/gui_test_bridge.dart` | `screenshot` bridge action |
| `lib/app.dart` | capture boundary around the app |
| `lib/state/app_state.dart` | `exportProject` RPC wrapper |
| `lib/ui/pages/projects_page.dart` | Export backup action |
| `tools/verify_packaged_gui.py` | bridge screenshots; removed stale focus gate |
| `tools/package.ps1` | version derived from pubspec + release manifest |
| `tools/verify_release_metadata.py` | new version/hash gate |
| `pubspec.yaml`, `windows/runner/Runner.rc` | version alignment |
| docs/notices | licensing, model integrity, workspace safety, H.2 report |

No product feature was deleted. The navigation remains 7 primary sections plus
Advanced & Experimental.

## 3. Verification evidence

| Check | Result | Evidence |
|---|---|---|
| Engine suite | **PASS 812/812**, 598.041 s, no teardown errors | `.e2e/h2_engine_full.log` |
| Flutter tests | **PASS 176/176** | `.e2e/h2_flutter_test.log` (terminal output) |
| Flutter analysis | **PASS 0 issues** | `flutter analyze` |
| Package isolation (candidate) | **PASS 38/38** | `.e2e/h2_verify_package.log` |
| Package isolation (final path) | **PASS 38/38** | `.e2e/h2_verify_package_final.log` |
| Packaged GUI acceptance | **PASS 140/140**, exit 0 | `.e2e/h2_gui.log` |
| Screenshot evidence | **PASS 17 PNGs, 1584×961**, visually inspected | `.e2e/packaged_gui/` |
| Metadata alignment | **PASS** | `tools/verify_release_metadata.py` |
| Model integrity tests | **PASS 5/5** | `engine/tests/test_model_integrity.py` |
| Project export tests | **PASS 2/2** | `engine/tests/test_project_export.py` |
| Clean Windows VM | **BLOCKED** | no fresh VM |
| YouTube live OAuth/upload/analytics | **BLOCKED** | no client/grant/channel |
| Exa live search | **BLOCKED** | no API key |
| FFmpeg redistribution compliance | **BLOCKED** | GPLv3 build without source offer |
| CUDA transcription | **BLOCKED** on this machine | cuBLAS 12 not loadable; CPU fallback verified |

The packaged GUI run exercised: launch and engine handshake; navigation and
advanced boundary; import/probe; real transcription and gap recovery; clip
discovery; two real 9:16 renders with captions/QC; review and approval; restart
persistence; research; ranking creation, evidence, scoring, narrative, plan,
1080×1920 render, canonical approval and restart; workflow creation; autonomy
page; project assets/research/publishing; deletion and filesystem cleanup.
Final result: `140/140 packaged GUI checks passed`.

## 4. Package build and preservation

A new package was built with `tools/package.ps1` into a separate candidate
directory, accepted, then promoted. The prior H.1 package was copied before any
build and remains at
`LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H1`; the H package remains
untouched.

The final package workspace is clean of projects, renders, queue/history,
autonomy and logs. Both H.1 and H.2 package settings were pointed at their own
workspace paths after the rename so rollback remains functional.

## 5. Remaining blockers / next actions

### P0

1. Choose the FFmpeg route:
   - ship exact corresponding source + GPLv3 notices + a reviewed source offer; or
   - move to an LGPL-compatible build and validate an encoder replacement.
   Do not claim compliance before this is reviewed.
2. Run the full package isolation and GUI gate on a fresh Windows VM with no
   Python/Flutter/FFmpeg on PATH.

### P1

3. Add live YouTube OAuth/upload/analytics verification, or remove those claims
   from beta scope; connect Exa or keep it explicitly unavailable.
4. Add an in-app import/restore path with collision/staging rules (export exists,
   manual restore is documented).
5. Add a disk-space preflight and transactional export snapshot semantics.
6. Broaden render/framing regression coverage if the FFmpeg build changes.

## 6. Decision

| Question | Answer |
|---|---|
| Is the engine teardown fixed? | **Yes** — 812/812 clean |
| Are screenshots independent of desktop focus? | **Yes** — in-process RepaintBoundary capture |
| Is full packaged GUI acceptance complete? | **Yes** — 140/140 |
| Are Whisper models pinned/verified? | **Yes** — revisions + SHA-256 |
| Is project export available? | **Yes** — atomic zip, manual restore |
| Is version metadata aligned? | **Yes** — `0.1.0+2` and actual hash |
| Is FFmpeg redistribution cleared? | **No** |
| Is clean-machine proof present? | **No** |
| Release decision | **NOT READY FOR CONTROLLED BETA** |

## H.3.1 source-verification addendum (2026-11-12)

No H.2 package, encoder or binary was changed. The exact provider archive was
verified at SHA-256
`F0E46253C70DFE902BAC915DFB4224F0CF1B7C6EEAB9DA2CCC9A5581F9A71B13`.
Its README documents the FFmpeg commit and 79 dependency versions, including
x264 and x265, but supplies no build scripts, patches, dependency sources,
toolchain manifest, third-party notices or written source offer.

The official provider repository is a release/support mirror, not a build
repository. Official issues direct source requests to an official email
address; one 9.0.2 essentials request was continued privately. NoClip has not
sent that request and no provider delivery is claimed.

**Option A is not currently achievable.** It remains conditional on a complete
provider delivery and legal review; otherwise Option B is required. See
`docs/MILESTONE_H3_DISTRIBUTION_PLAN.md` §7. The clean-VM gate remains
**BLOCKED / NOT RUN**; no VM tooling was available. The H.2 package remains
unchanged at
`DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`.
