# Milestone H.6 — Branding Refinement & Personal-Use Readiness

Date: 2026-11-15
Candidate: `LATEST_APPLICATION_H5_RC2`, version `0.1.0+5`
`NoClip.exe` SHA-256: `48AC7A7BB7D64C725D71A2093EF6662862285F5F6E451DF989FD90525279FA91`

Status labels used here:

- **PASS** — executed on this machine and verified.
- **FAIL** — executed and failed.
- **BLOCKED** — could not run because an external dependency is missing.
- **DEFERRED** — intentionally postponed.
- **NOT RUN** — not tested.

The H.5 baseline (`LATEST_APPLICATION_H5_RC1`, `DF141AAD…`) and every earlier
candidate are untouched.

## 1. Changes made

**Branding**

- Rebuilt the mark: gradient tile, film-frame with perforations, large play
  mark. Perforations and frame are dropped below 48 px and replaced by a
  simplified tile + play so the icon survives 16 and 24 px.
- New Windows `.ico` writer emits one PNG per frame, so 16/24/32 px use the
  simplified art instead of a downscaled 1024 px drawing.
- Wordmark rewritten: same baseline for both runs, no underline rule (the old
  one cut through the “p” descender), tight spacing, dark and light variants.
- Splash rebuilt: a single lockup, tagline and loading indicator composed in
  Flutter at runtime instead of a baked poster bitmap (the old bitmap showed
  the mark twice). Layout scales with window height and stays correct when
  compact.
- Splash now sits inside a `Material`, which removes the debug underlines that
  the bare `Text` widgets were rendering.
- 220 ms cross-fade from splash to shell instead of an abrupt swap.
- Version bumped to `0.1.0+5` (`Runner.rc` `0,1,0,5`).

**Tooling**

- `tools/verify_branding.py` now reads the expected version from
  `pubspec.yaml` and defaults to the H.5 RC2 package (it previously hardcoded
  `0.1.0+4` and the H.5 RC1 path).

No engine, workflow, rendering or publishing behaviour was changed.

## 2. Branding assets

| Asset | Size | Use |
|---|---|---|
| `assets/branding/noclip_icon.png` | 1024×1024 | master mark |
| `noclip_icon_{16,24,32}.png` | simplified | small sizes, taskbar/Explorer |
| `noclip_icon_{48,64,128,256}.png` | full mark | larger surfaces |
| `noclip_logo_dark.png` / `_light.png` | lockups | sidebar, splash, docs |
| `noclip_splash.png` | 1280×720 | artwork for docs/store |
| `windows/runner/resources/app_icon.ico` | 7 frames | EXE, taskbar |

Verification: `tools/verify_branding.py` — **26/26 PASS**, including that the
packaged assets are byte-identical to source and that the icon extracted from
the shipped EXE matches the generated 32 px art with **mean channel difference
0.00**.

**Reference image:** the newly generated logo announced with the brief did not
reach this machine — it is not in the workspace, the attachment store, or any
path I can read. The identity above was therefore refined from the existing
mark and the written descriptions (wordmark, filmstrip/play, scissors, cyan →
blue → purple gradient, navy, FIND • CLIP • SHARE). It is **not** a pixel match
to the unseen reference, and swapping the artwork for a supplied image is a
small, isolated follow-up.

Note on the scissors: the scissor element is not drawn in the icon. Earlier
attempts (blades crossing the frame corner, a compact glyph inside the film
area, a snipped corner) all read as damage or debris at 32–256 px, so the mark
carries film + play and the tagline carries the rest. That is a deliberate
design decision, not an omission of the symbol from the identity.

## 3. Visual verification of startup (packaged app)

Captured from the running `LATEST_APPLICATION_H5_RC2\NoClip.exe` on this
machine; artifacts in `docs/evidence/h6/`.

| Frame | Evidence | Observation |
|---|---|---|
| 4.3 s after launch | `launch_03.png` | branded splash, single lockup, tagline, spinner, “Starting local engine…” |
| ~5.9 s | `launch_10.png` | same splash with the spinner advanced |
| ~20 s | `fullscreen.png` | shell at 1280×720: sidebar lockup, brand-blue accents, navy surface, “Engine running”, dashboard fully laid out |
| packaged workflow | `gui_clip_workflow.png`, `gui_complete.png`, `gui_review_hub.png` | real import → processing → completion → review inside the shipped app |

Measured on this machine: window created **4.0–4.7 s**, shell usable at
**19.5–20.2 s**, 135 MB working set + 273 MB private at idle, close via the
window button exits cleanly.

Startup checks:

| Check | Result |
|---|---|
| No white flash before Flutter's first frame | **PASS** — native window background is navy; captured frames are navy from the first frame |
| No black flash | **PASS** — same evidence |
| No duplicate splash | **PASS** — one lockup, one spinner in every captured frame |
| No unbranded native window | **PASS** — title bar reads “NoClip” with the NoClip icon from the first frame |
| No flicker / abrupt swap | **PASS** — 220 ms cross-fade; no intermediate blank frame in the captures |
| Engine starts normally | **PASS** — “Engine running”, and two real renders completed through the GUI gate |
| Dashboard usable | **PASS** — dashboard rendered and interactive at 1280×720 |

Limitations: the capture pipeline samples every ~260 ms, so a sub-250 ms flash
could in principle hide between frames (none was observed); and the taskbar
shows the icon at roughly 16–24 px, so it was verified by extracting the
icon from the shipped EXE and comparing it to the generated art (0.00 mean
difference, 16/24/32 px frames included) rather than by a close-up screenshot.

## 4. Tests executed

| Check | Result | Evidence |
|---|---|---|
| Flutter analyze | **PASS — 0 issues** | `.e2e/h6_analyze.log` |
| Flutter widget tests | **PASS — 178/178** | `.e2e/h6_flutter_test.log` |
| Python engine suite | **PASS — 827 tests, 550.807 s, OK** | `.e2e/h6_engine2.log` |
| Package isolation + real workflow | **PASS — 39/39** | `.e2e/h6_package_verify.log` |
| Packaged GUI acceptance | **PASS — 141/141, exit 0** | `.e2e/h6_gui_gate.log` |
| Branding verification | **PASS — 26/26** | `.e2e/h6/branding_verification.json` |
| Project export/import | **PASS — 10/10** | `.e2e/h6_import_export.log` |
| Release metadata | **PASS — 4/4** | version, Windows file version, EXE hash, package |
| Startup / restart verification | **PASS** | section 3 and the GUI gate's restart/restore/delete steps |

One engine run failed first (`test_autonomous_service.AutonomyEndToEndTests`,
`NO_ELIGIBLE_CONTENT`) **while the Windows package was being built on the same
machine**. Re-run in isolation it passed (186 s), and the clean full re-run
passing 827/827 confirms it was contention, not a product defect. Both runs are
kept: `.e2e/h6_engine.log` (failed) and `.e2e/h6_engine2.log` (passed).

## 5. Core workflow verification

The 20-step everyday journey was exercised end to end by the packaged GUI gate
on the shipped executable: launch → import → project creation → START AI
PROCESSING → transcription → speech recovery → discovery → scoring/ranking →
deduplication → edit plans → 9:16 reframe → captions → audio → render → QC →
review → approve → export → restart → restoration.

Two real clips were produced (1080×1920, QC pass) from a real two-person
source, and the review hub showed them with their persisted records after a
restart. The gate also deletes the project at the end and confirms the package
is intact.

Reliability checks:

| Check | Result |
|---|---|
| No crash across the full journey | **PASS** — 141 checks, no crash |
| No lost projects or renders | **PASS** — restart step restores project, renders and review records |
| No accidental overwrite of exports | **PASS** — import/export refuses collisions (`PROJECT_EXISTS`) |
| No corrupted restoration | **PASS** — restart restore verified (and corrupt archive refused) |
| No duplicate jobs | **PASS** — single job per START; queue rows deduplicated by project |
| Pause/resume/cancel/retry | **PASS** (engine tests); not re-driven through the GUI in this milestone |
| Understandable errors | **PASS** — typed error codes shown (`ENCODER_UNAVAILABLE`, `IMPORT_CORRUPT`, …) |
| CPU fallback | **PASS** — every render/transcript on this machine ran on CPU |
| Progress reflects real work | **PASS** — percentages read from the engine job row |
| Responsive during long jobs | **PASS** — the window answered bridge calls throughout the render |

Real-media matrix: the eight-source matrix (talking head, two speakers,
background music, fast speech, silence/non-speech, moving subjects, wide
landscape, archival) was fully executed on 2026-11-13 and recorded in
`docs/MILESTONE_H5_FINAL_RELEASE_AUDIT.md`. It was **not re-run** in H.6; the
H.6 gates re-rendered real clips but did not repeat all eight categories.

## 6. Known defects

1. **Silent/music transcript artefact** (carried over from H.5): a recovered
   `Music` token and duplicate `One of` appear inside the opening segment of
   the silence-gap source. The selected clip starts after them, so no rendered
   clip was affected, but transcript/caption text can carry the artefact.
2. **Scissor element missing from the icon** (design decision, section 2).
3. **Reference logo not applied** — the supplied image never arrived.
4. Ranking Studio's `Advanced & Experimental` rail label truncates to
   “Advanced & Expe…” at 1280 px width. Cosmetic, by design of the ellipsis.

## 7. Remaining technical limitations

- Live YouTube upload is **BLOCKED** (no authorised client/channel). Approval
  gate and ledger are covered by tests only.
- Live Exa research is **BLOCKED** (no API key). Wikipedia research works and
  is exercised by the GUI gate.
- CUDA transcription is **BLOCKED** (`cublas64_12.dll` absent); CPU path
  verified.
- Startup is ~20 s to a usable dashboard because the local Python engine and
  models must start; it is honest progress, not a frozen window.
- Packaging copies a 2.5 GB runtime; installs are slow and disk-heavy.

## 8. FFmpeg preparation status

**DEFERRED — PUBLIC DISTRIBUTION NOT CURRENTLY PLANNED.** The build, licence,
configuration, bundled DLLs and the exact list of missing redistribution
materials are recorded in `docs/FFMPEG_DISTRIBUTION_PREPARATION.md`. No legal
claim is made and no encoder was changed.

## 9. External acceptance status

**NOT RUN — EXTERNAL ENVIRONMENT UNAVAILABLE.** No clean Windows 10/11 machine
or spare environment is available here, and no paid cloud VM, BIOS change or
security-feature disablement (VBS/HVCI/Memory Integrity) was performed. The
acceptance bundle remains prepared for a future run.

## 10. Package

- Folder: `LATEST_APPLICATION_H5_RC2`
- Version: `0.1.0+5` (Windows file version `0,1,0,5`)
- Executable SHA-256: `48AC7A7BB7D64C725D71A2093EF6662862285F5F6E451DF989FD90525279FA91`
- Size: 10,222 files / 2,507,249,796 bytes
- Manifest: `PACKAGE_MANIFEST.json` + `PACKAGE_SHA256SUMS.txt`, regenerated
  after the gates and after clearing runtime state from `workspace/`
- Integrity: `sha256sum -c PACKAGE_SHA256SUMS.txt` → **10,222 OK, 0 failed,
  exit 0** (`.e2e/h6_checksums.log`); `workspace_projects_clean: true`
- Preserved baselines: `LATEST_APPLICATION_H5_RC1` (`DF141AAD…`), H.4 RC2
  (`F002DCF3…`), H.2 (`DDCE008D…`) — unchanged

## 11. Is NoClip ready for everyday personal use?

**Yes, for supervised personal use on this machine — with three caveats
above (transcript artefact, YouTube/Exa/CUDA unverified, external machine
untested).**

Every gate that can run here passes on the packaged executable: the full
clipping journey, review/approval, export/import, restart/restore, research,
ranking and autonomy. The app starts from the packaged binary without any
developer setup, and the new splash and icon are implemented and visually
verified.

Public release readiness is **not** claimed and is not the goal of this
milestone.
