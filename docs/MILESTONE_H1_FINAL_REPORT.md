# NoClip — Milestone H.1 Final Report

Date: 2026-11-11 (H.1 follow-up)
Artifact inspected: `LATEST_APPLICATION/NoClip.exe`
SHA256: `1C3D9FC65427505583923182115AC621EA19216426F31A92D6023C84730A7426`
Preserved prior H package:
`LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H`,
SHA256 `B81A424C44FBB200C5FF0DAEF78CB11F7F5D215668ADF957347FD319FD97D34B`.

> **H.2 update (2026-11-12):** this H.1 report is historical. The current H.2
> package is `0.1.0+2`, SHA-256
> `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`.
> H.2 fixed the engine teardown (812/812 clean), completed packaged GUI
> acceptance (140/140), pinned/verified Whisper models, added atomic project
> export, and aligned version metadata. FFmpeg redistribution and clean-VM
> proof remain blockers, so the release decision is still **NOT READY**. See
> `docs/MILESTONE_H2_FINAL_REPORT.md` for the current evidence.
>
> **H.3 update (2026-11-12):** no package or encoder was changed. The
> distribution investigation recommends Option A (GPLv3 source/notice
> compliance) conditional on exact source materials and legal review; the
> clean-VM gate remains BLOCKED with a ready procedure. See
> `docs/MILESTONE_H3_DISTRIBUTION_PLAN.md`.

## Release decision

# ⛔ NOT READY

The product is materially simpler and the rebuilt package passes package
isolation. It is still not cleared for external users because two P0 gates
remain:

1. **FFmpeg redistribution is not compliant.** The package bundles
   `ffmpeg 9.0.2-full_build-www.gyan.dev` with `--enable-gpl
   --enable-version3`, and there is no consolidated FFmpeg licence, source
   offer or third-party notice bundle.
2. **No independent clean-machine run.** All packaged evidence is from this
   developer machine. The package is isolated from Python/FFmpeg on PATH, but a
   fresh Windows VM has not run the journey.

The decision is **not** based on the amount of UI cleanup completed. It follows
the release gates.

## 1. What changed

### Product experience

- The rail is now **7 primary sections + 1 Advanced & Experimental area**:
  Dashboard; Projects & Videos; Create Clips; Review & Edit; Publish;
  Analytics; Settings; Advanced & Experimental.
- Multi-page sections use tabs: Projects/Media Library; Clip Workflow/Batch/Clip
  Finder; Video Review/Project Review/Editor; YouTube/Campaigns;
  Preferences/Diagnostics; Research/Ranking Studio/Workflows/Autonomous Creator.
- Dashboard has a first-run **Start here** card with three plain steps,
  **Choose a video** and a Diagnostics shortcut.
- Settings privacy copy now describes the real local-first behaviour and the
  explicit network uses. The old “Phase 1 / later phases” sentence is gone.
- Advanced pages show a visible banner: optional tools are not needed to import,
  process, review or publish a clip.

### Preserved capabilities

- The Python-owned durable queue/workflow engine was not replaced.
- One heavy job at a time, persistence, checkpoints, retry, pause/resume,
  cancellation, restart recovery and project isolation remain.
- Canonical review approval, compliance and YouTube publish gates remain.
- Autonomy was not given new permissions and still stops at human approval.
- No optional feature was deleted; Research, Ranking Studio, Workflows and
  Autonomous Creator remain reachable.
- User data and the prior H package were preserved.

### Verification tooling

- `tools/verify_packaged_gui.py` knows the new sections/tabs, checks the
  Advanced boundary, and activates NoClip by PID before a screenshot.
- It rejects a capture when another process owns the foreground instead of
  recording a browser window as acceptance evidence. The **first follow-up
  run still saved a YouTube window**; a topmost-window fix then produced a
  valid NoClip capture, but no complete screenshot set was produced.
- Tests now scroll/select the real advanced tabs and use a desktop viewport for
  the dense research page.

## 2. Verification evidence

| Area | Result | Evidence |
|---|---|---|
| Flutter suite | **176/176 passing** | `.e2e/h1_flutter_test4.log` — `All tests passed!` |
| Flutter analysis | **0 issues** | `.e2e/h1_analyze.log` |
| Engine suite | **806 run; 1 teardown error** | `.e2e/h1_engine_final.log`; 805 assertions passed, isolated autonomy rerun passed |
| Package isolation | **38/38 passed** | `.e2e/h1_verify_package.log` |
| Packaged GUI acceptance | **INCOMPLETE** | runs: 112 PASS/2 FAIL, 33 PASS/2 FAIL, 16 PASS/0 FAIL; all interrupted before a final total |
| Screenshot proof | **FAIL / incomplete** | one valid NoClip capture; a later capture was 160×28; size guard added, clean rerun unavailable |
| Preserved H package | **unchanged** | hash matches prior verified H |
| Build | fresh Windows release | `VERSION.txt`; both hashes match |
| Framing | 35/35 on two categories (H baseline) | not rerun for this UI-only change |
| Live Wikipedia | PASS in H packaged run | not re-run after rebuild |
| YouTube live | BLOCKED | no client/grant/channel |
| Exa | BLOCKED | no API key |
| Clean VM | BLOCKED | no fresh Windows VM |

The full engine rerun produced **806 tests with one teardown error** in both
attempts. The error is Windows temp-directory cleanup for
`test_level_two_prepares_a_plan_then_waits_for_plan_approval`
(`WinError 32` / `WinError 145`: `autonomy/activity.json` still being written).
The test itself passes in isolation (`Ran 1 test ... OK`). This is a test
shutdown race, not a failed product assertion, but it means the current engine
suite is **not a clean 806/806** and is reported as a limitation.

The GUI runs are also reported exactly: run 1 reached 112 PASS/2 FAIL and
failed at the old `"Projects"` rail label after restart; run 2 reached 33
PASS/2 FAIL and the app closed under desktop focus changes; run 3 reached 16
PASS before its bridge was aborted. No run produced a complete final count.

## 3. What is verified vs blocked

**Verified on this machine**

- the rebuilt executable contains the 8-section navigation and first-run card;
- Flutter tests and analysis pass;
- package isolation is 38/38 with a hostile PATH;
- the core packaged pipeline (import → transcribe → discover → render → QC)
  passed in the package verification run;
- the rebuilt GUI reached real review/approval, research, ranking, workflows,
  autonomy and restart checks before the driver failed;
- project deletion removes owned files and leaves the original video untouched;
- the prior H executable is preserved.

**Not verified**

- a complete packaged GUI acceptance run (three attempts were interrupted by
driver labels, desktop focus changes and one app/bridge closure);
- a trustworthy full screenshot set (one NoClip capture is valid; a later
  capture was 160×28);
- the engine suite without the autonomy temp-cleanup teardown error;
- a clean Windows machine;
- a live YouTube OAuth/upload/analytics flow;
- Exa research;
- CUDA transcription (CPU fallback only);
- a broad framing corpus beyond the two accepted categories;
- accessibility/keyboard navigation.

## 4. Remaining release blockers

### P0

1. **FFmpeg licence/notice/source compliance.** Add the required notices and
   GPL source offer, or replace the bundled build.
2. **Clean-machine acceptance.** Run the core journey and packaged GUI gate on a
   fresh Windows VM with no Python, Flutter or FFmpeg on PATH.

### P1

3. **Whisper model pinning.** Pin revisions/checksums or bundle every supported
   variant.
4. **Backup/export and recoverable deletion.** The User Guide now explains
   manual workspace backup and permanent deletion; there is still no in-app
   export or recovery step.
5. **Complete packaged GUI and screenshot evidence.** One topmost capture now
   shows NoClip, but the full run was interrupted; finish it on an idle desktop
   and then repeat on the clean VM. Also make the engine suite’s autonomy
temp-cleanup deterministic so a clean 806/806 is reproducible.

### P2

- reduce processing choices shown before the first render;
- unify Clip Workflow / AI Auto Clipper / AI processing naming;
- remove duplicate “New project” affordances;
- improve clip identity/grouping in Video Review;
- remove numeric ETA estimates where the engine has no measured rate;
- add a disk-space preflight;
- align product and Windows resource version metadata;
- add installer/uninstaller/updater.

## 5. Exact next steps to controlled beta

1. Decide the FFmpeg licence route and ship notices + source offer, or switch to
   a compliant build.
2. Run `verify_package.py` and `verify_packaged_gui.py` on a fresh Windows VM;
   attach the logs and screenshots.
3. Pin Whisper revisions/checksums or bundle the supported models.
4. Add an in-app project/workspace export or documented recovery step, and keep
   the permanent-delete warning.
5. Re-run the first-run card and User Guide against a first-time user.
6. Recheck the packaged screenshots show the NoClip PID/window.
7. Only then change the decision to **READY FOR CONTROLLED BETA**.

## 6. Launching the latest package

```powershell
cd "C:\Users\John Lloyd\Desktop\NoClip"
.\LATEST_APPLICATION\NoClip.exe
```

The package is portable: keep the whole `LATEST_APPLICATION` folder together.
The app uses its bundled `runtime/` and `workspace/`; do not move only the EXE.
For the preserved H rollback, launch
`LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H\NoClip.exe`.

## 7. Beginner explanation

NoClip turns one long video into short vertical clips.

1. Open **Projects & Videos**, create a project and choose a video.
2. Go to **Create Clips → Clip Workflow** and press **START AI PROCESSING**.
3. NoClip transcribes the video, finds candidate moments, renders the best ones
   as 1080×1920 clips, and runs quality checks.
4. Open **Review & Edit → Video Review**. Watch the real clip. If it is good,
   approve it with your name; if not, reject it or send it back.
5. Publishing is separate and optional. **Publish → YouTube** connects your
   account, shows the metadata, and uploads only after you confirm.
6. **Advanced & Experimental** contains optional tools for research, ranking
   videos, repeatable workflows and autonomous plans. You can ignore all of
   them for normal clipping.

NoClip does not publish by itself, does not invent analytics, and keeps
processing on your machine. Its remaining release problems are legal packaging,
independent-machine proof and completing a clean packaged GUI acceptance — not
a missing core feature.

## 8. Decision summary

| Question | Answer |
|---|---|
| Is the core product real? | **Yes**, packaged on this machine |
| Is it simpler for a beginner? | **Yes**, 7+1 navigation and Start here |
| Are advanced tools preserved? | **Yes**, under one labelled boundary |
| Is the approval/publish gate preserved? | **Yes** |
| Is FFmpeg redistribution compliant? | **No** |
| Is independent-machine proof present? | **No** |
| Is the engine suite clean? | **No** — 806 run, one teardown error; isolated test passes |
| Is packaged GUI acceptance complete? | **No** — three runs interrupted |
| Release decision | **NOT READY** |

## 9. Latest launch and evidence locations

- Executable: `LATEST_APPLICATION/NoClip.exe`
- Flutter: `.e2e/h1_flutter_test4.log`
- Analyze: `.e2e/h1_analyze_final.log`
- Engine: `.e2e/h1_engine_final.log`
- Package isolation: `.e2e/h1_verify_package.log`
- GUI attempts: `.e2e/h1_gui.log`, `.e2e/h1_gui2.log`, `.e2e/h1_gui3.log`
- Valid NoClip capture: `.e2e/packaged_gui/01_clip_workflow_ready.png`
