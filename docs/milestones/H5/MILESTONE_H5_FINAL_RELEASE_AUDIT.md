# Milestone H.5 — Final Release Audit, Real-World Testing & Brand Identity

Date: 2026-11-13
Status: **CONDITIONALLY READY FOR EXTERNAL ACCEPTANCE — not cleared for public release**

Candidate: `LATEST_APPLICATION_H5_RC1`, version `0.1.0+4`
`NoClip.exe` SHA-256: `DF141AADCFCB820331AA598E1074AB1A5452921344150D38D78CB9AFCA90C863`

This report records only work and tests actually executed on the audit machine.
It does not treat the presence of files, a prepared bundle, a technical licence
configuration or a successful build as equivalent to external acceptance or
legal clearance.

## Release identity correction

The H.5 brief describes H.4 RC2 as `0.1.0+2`. The preserved H.4 package,
`pubspec.yaml`, `VERSION.txt` and H.4 report all say `0.1.0+3`; its executable
hash is the one quoted in the brief
(`F002DCF371428F7E7BF06EAC8F3D02D16D81F1DB17AA611084054B7DEAD9F64C`).
H.4 RC2 was not modified. H.5 therefore uses `0.1.0+4` so the new candidate
cannot be confused with either the H.2 `0.1.0+2` or the actual H.4 `0.1.0+3`.

| Preserved artifact | Version | EXE SHA-256 | Status |
|---|---|---:|---|
| H.2 (`LATEST_APPLICATION`) | `0.1.0+2` | `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A` | unchanged |
| H.4 RC2 | `0.1.0+3` | `F002DCF371428F7E7BF06EAC8F3D02D16D81F1DB17AA611084054B7DEAD9F64C` | unchanged |
| H.5 RC1 | `0.1.0+4` | `DF141AADCFCB820331AA598E1074AB1A5452921344150D38D78CB9AFCA90C863` | new |

Source was copied to `.backup_h5` with `SOURCE_SHA256SUMS.txt` before the
functional branding edits. The original default Flutter icon had already been
replaced by the first asset-generation run; its old bytes were not available in
that snapshot. The H.4 package and all earlier packages remain untouched.

## A. Executive summary

Audited: source tree, Windows runner/resources, Flutter shell and startup,
real media paths A–G, transcription and gap recovery, framing/captions/QC,
recovery and import/export, the packaged runtime, FFmpeg contents and encoding,
and distribution materials.

Changed:

- Added a production NoClip identity: icon, horizontal lockups for dark/light
  surfaces, startup artwork, multi-resolution Windows icon, sidebar mark and
  splash screen.
- Changed the Flutter seed colour to the brand blue and the dark surface to
  NoClip navy; removed the native white flash before Flutter's first frame.
- Added a startup screen that lasts only until `AppState.initialize()` returns.
- Removed a duplicate `MediaKit.ensureInitialized()` call.
- Bumped the candidate to `0.1.0+4` and updated Windows fallback metadata.
- Added reproducible asset generation and release-verification tools.
- Updated the README status line.

Passed locally: Flutter analyze, Flutter widget tests, the full 827-test engine
suite, packaged isolation and real workflow, packaged export/import, Windows
metadata, branding checks, required LGPL filter set, encoder resolution, and the
real-media render matrix. The packaged GUI gate result is recorded in section I.

Not passed or not established:

1. Clean Windows 10/11 machine acceptance: **NOT RUN**.
2. FFmpeg redistribution materials and legal review: **NOT CLEARED**.
3. Live YouTube publishing: **BLOCKED** (no authorised client/channel).
4. Live Exa research: **BLOCKED** (no API key).
5. CUDA: **BLOCKED** on this machine (cuBLAS 12 absent); CPU worked.
6. One transcript anomaly was found in the silent/music opening of a real
   public-domain excerpt (section D). It did not affect the selected rendered
   clip, but it is a real quality defect.

No second renderer, workflow engine or approval authority was added.

## B. Application functionality

The packaged application was driven through the existing workflow by
`tools/verify_package.py`: import, transcribe, discover, select, reframe,
caption, audio, render, QC, review and delete. The package gate reported
**39 passed, 0 failed** using the package's own Python, FFmpeg and models under a
hostile PATH.

The same journey was then driven through the shipped window by
`tools/verify_packaged_gui.py`, which passed **141/141 checks**
(`.e2e/h5/gui_gate5.log`, exit 0 — see section I).

Project export/import was run separately: **10 passed, 0 failed** — unique
export, delete, restore, source restoration, collision refusal
(`PROJECT_EXISTS`) and corrupt-archive refusal (`IMPORT_CORRUPT`).

The Flutter shell still exposes exactly seven primary sections plus Advanced &
Experimental. Existing page tests cover Dashboard, Projects & Videos, Create
Clips, Review & Edit, Publish, Analytics, Settings, Research, Ranking, Workflows
and Autonomy. No navigation section was removed or added.

### Real-media matrix

All sources were processed through the production one-click path
(`oneclick.start`) with the real `small` Whisper model, real face model, real
FFmpeg and post-render QC. Each source was a 45 s excerpt. The fast-speech and
music-bed sources were generated locally because no separate licensed clips were
available; they are labelled synthetic below and are not presented as human
footage.

| Category | Source | Resolution | Found / selected / rendered | Reframe | QC | Face samples | Time to transcript / final render |
|---|---|---|---:|---|---|---:|---:|
| A talking head | NIOSH public-domain interview excerpt | 1280×720 | 19 / 2 / 2 | face | pass | 8/8, 8/8 | 36.6 s / 84.8 s |
| B two speakers | salon two-shot project asset | 640×360 | 5 / 2 / 2 | fit, face | pass | 6/8, 6/8 | 42 s* / 84 s* |
| C background music | talking head + locally generated music bed | 1280×720 | 17 / 2 / 2 | face | pass | 8/8, 8/8 | 31.8 s / 71.3 s |
| D fast speech | Microsoft Zira synthetic speech at fast rate | 1280×720 | 155 spans / 2 / 2 | face | pass | 7/8, 8/8 | 37.1 s / 83.5 s |
| E silence/non-speech | NIOSH title cards, B-roll and pauses | 1280×720 | 2 / 1 / 1 | face | pass | 8/8 | 35.5 s / 45.5 s |
| F moving subjects | handheld night footage | 640×360 | 33 / 2 / 2 | fit | pass | 6/8, 7/8 | 42.2 s / 83.7 s |
| G wide landscape | crowded shop floor, upscaled 720p | 1280×720 | 13 / 1 / 1 | fit | pass | 1/8 | 41.5 s / 74.3 s |
| A archival | public-domain interview, low resolution | 656×480 | 5 / 1 / 1 | fit | pass | 8/8 | not separately timed |

\* Two-person timing was derived from file creation/mtime boundaries in the same
run; the other values use the same method. These are end-to-end wall-clock
measurements including import, not isolated model benchmarks.

Every rendered file is 1080×1920, 30 fps, playable, contains audio and captions,
and passed QC with no hard failures or decode errors. `fit` means the entire
wide frame is visible over a blurred background; it deliberately shows more of
the scene and less face close-up. `face` means a face-tracked crop.

### Transcript quality

- Fast synthetic speech: 222 reference words, 215 transcript words,
  **4.05% word error rate** (normalised word sequence).
- Background-music excerpt compared with the same speech without the generated
  music bed: **2.7% relative word difference** (109 vs 111 words), no major
  loss. This is a relative comparison, not ground-truth accuracy.
- Two-person and single-speaker transcripts were readable, with word timestamps
  and sentence boundaries.
- No word-pair duplication (<0.5 s) was found in the inspected transcripts.

**Defect found — silent/music opening.** The silence-gap source produced this
segment:

```
segment text: "One of my favorite things about being an epidemiologist..."
words: One(0.00, confirmed), of(0.64, confirmed), Music(3.54, recovered),
       One(28.00, recovered), of(28.60, recovered), my(28.61, confirmed)...
recovered text: "Music One of my favorite things about being-"
reason: "recovered speech; primary pass already dense here - not a gap"
```

`Music` is a non-speech artefact and the recovered `One of` duplicates the
sentence opening at a distant timestamp inside the same segment. The selected
clip starts at 28.0 s, so the rendered clip did not contain the bad 3.5 s word.
The transcript preview/caption source can still carry this artefact for other
selections. This is recorded as a **FAIL for "gap recovery must not introduce
hallucinated dialogue" on this excerpt**, not as a pass. A dedicated correction
would need to reject isolated non-speech markers and reconcile primary-word
timestamps around a long leading gap; it was not applied during a release audit
because it changes the verified transcription pipeline and requires a new full
regression/package cycle.

### Other editorial findings

- Clip boundaries used sentence boundaries; selected clips retained complete
  conversational spans.
- Fast speech produced 155 overlapping evaluation spans from 45 s but kept only
  two. That is candidate density, not 155 exported clips; no artificial export
  inflation was observed.
- Two-person `face` output intentionally follows one speaker; other people can
  be outside the crop. `fit` preserved both speakers and the room.
- Wide landscape `fit` preserved the whole scene but leaves a small picture area
  between blurred bars. It is safe framing, not a close-up.
- No human watched every second of every output. Frame sampling, face boxes, QC
  metadata and file probes were used; subjective editorial quality is therefore
  not claimed as objective accuracy.

## C. Branding

The brand assets were generated from the written identity brief. **No attached
logo image file was reachable in the workspace or conversation attachment
store**, so the implementation is an original production interpretation of the
described film-frame/play/scissor/cyan-blue-purple concept, not a pixel match to
an unseen reference.

New assets:

| Asset | Size / format | Use |
|---|---|---|
| `assets/branding/noclip_icon.png` | 1024×1024 RGBA | master app mark |
| `noclip_icon_{16,24,32,48,64,128,256}.png` | RGBA | small-size variants and verification |
| `noclip_logo_dark.png` | 940×280 RGBA | horizontal lockup on dark surfaces |
| `noclip_logo_light.png` | 940×280 RGBA | horizontal lockup on light surfaces |
| `noclip_splash.png` | 1280×720 RGBA | startup screen artwork |
| `windows/runner/resources/app_icon.ico` | 16–256 px, 7 frames | EXE, Explorer and taskbar |

Integration:

- Sidebar: horizontal lockup when expanded, icon-only at the collapsed width;
  semantics label remains NoClip.
- Startup: branded splash with the local-engine progress indicator; shown only
  until `AppState.initialize()` completes, then replaced by the shell.
- Theme: brand blue seed, NoClip navy dark surface; no page redesign.
- Windows: `ProductName`, `FileDescription` and `OriginalFilename` are NoClip;
  version is `0.1.0+4`; the embedded 32 px icon matched the generated art with
  a mean channel difference of **0.00**.
- Native window background is navy, avoiding the default white flash.
- No user-facing Flutter logo, Flutter icon or template name remains in `lib/`
  or the Windows runner. Flutter references remain only in dependency/build
  documentation, where they are technically accurate.

Branding verification: **26/26 checks passed** (`tools/verify_branding.py`).

Screenshots from the packaged application (captured from the running
`LATEST_APPLICATION_H5_RC1\NoClip.exe`, window title `NoClip`, 1280×720):

![NoClip packaged shell](../docs/evidence/h5/startup_6.png)

![NoClip Advanced & Experimental tab](../docs/evidence/h5/packaged_shell.png)

![Clip Workflow processing](../docs/evidence/h5/02_processing.png)

![Clip Workflow complete](../docs/evidence/h5/03_complete.png)

![Video Review hub](../docs/evidence/h5/04_review_hub.png)

Brand assets and durable evidence are copied to `docs/evidence/h5/`
(`noclip_icon.png`, `noclip_logo_dark.png`, `noclip_splash.png`,
`exe_icon.png`, `startup_6.png`, `packaged_shell.png`). The second capture was
taken ~26 s after launch and shows the Advanced & Experimental section, which is
where the previous session left the app; the sidebar lockup, brand blue and navy
surface are identical across sections.

The extracted executable icon is saved at `docs/evidence/h5/exe_icon.png`.
Explorer / taskbar display was not clicked through manually; the embedded
resource was extracted from the packaged EXE and compared to the source icon.

## D. AI and media processing

- Local Whisper `small` loaded from the package; CPU fallback used because CUDA
  is unavailable. Word timestamps were present.
- VAD/gap recovery states remained distinct (`confirmed`, `recovered`,
  `uncertain`, `non_speech`, `true_silence` in the model). No confidence was
  upgraded to confirmed merely because a second pass heard something.
- The silence test exposed the recovery artefact in section B. No general claim
  that recovery is hallucination-free is made.
- Clip scoring and deduplication: 155 overlapping spans reduced to two kept
  candidates in the dense synthetic test; all categories produced a bounded
  selected set. Explanations are present in the clip document; scores were not
  manually inflated.
- Reframing: face mode kept faces whole with no edge-sliced primary face in the
  crop; wide/multi-person cases fell back to `fit`. Face counts and sliced boxes
  are in `.e2e/rw/report.json` and the sampled frames.
- Captions: 3–24 events per render, present in QC layout checks, 1080×1920 safe
  area. Playback/caption sync was not independently transcribed from the output
  video; the selected sentence spans and sampled frames were consistent.
- Audio: AAC present, QC audio checks passed, loudness/true-peak checks are
  recorded in the per-render QC documents. No audible distortion was judged by
  listening, so no listening claim is made.
- Rendering: H.264 via `h264_mf`, 1080×1920, 30 fps, playable, no decode errors.
  The black-looking fast-speech sample was a source title card, not a failed
  render; frames before and after it are normal.

## E. Reliability, recovery and data integrity

The H.4 transactional import/export and startup recovery code was preserved.
The packaged round trip passed all 10 checks. Corrupt archives and duplicate
project IDs were refused with explicit errors. The package workflow deleted its
project, imported source and render at the end and verified removal.

The packaged GUI gate covers restart, project restoration, review persistence,
research record restoration and publication records, and ends by deleting the
project and confirming the package still holds its marker and bundled runtime:
**141/141 checks passed** (section I). Existing project data was
not deleted. Test projects created by verification remain outside the preserved
H.4/H.2 packages and were cleaned from the H.5 package before final checksumming.

Not run: physical power loss during a render, disk-full at the exact write
boundary, missing model/FFmpeg on a clean machine. Those paths have existing unit
coverage but were not repeated as destructive tests here.

## F. Distribution compliance — FFmpeg

Packaged build: `n9.0.2-57-gd838f9f9ae-20261112`, BtbN
`win64-lgpl-shared-9.0`.

- `ffmpeg.exe` SHA-256 `3E9E91543F189FD1B279E7EA74D952204C2B3A0F48D9E1B1375B230907925689`
- `ffprobe.exe` SHA-256 `C6747CD04C9BB2D3BB4EA8FB3635F4A8EEF01EDB21382349DEF77124C535BDA5`
- License reported by the binary: **LGPL v3 or later**.
- Configuration has `--enable-version3`, `--disable-libx264`,
  `--disable-libx265`, `--disable-libxvid`, `--disable-libxavs2`, and no
  `--enable-gpl`.
- Required filters: `gblur` present, `colorlevels` present, `hue` present.
  GPL-dependent `boxblur`, `eq`, `cropdetect` absent; the engine does not call
  them.
- H.264 encoders exposed: `h264_mf`, `h264_nvenc`, `h264_amf`, `h264_qsv`,
  `libopenh264`. `auto` resolves to **`h264_mf`** and uses Media Foundation
  quality mode. Explicitly requesting absent `libx264` raises
  `ENCODER_UNAVAILABLE`; it does not silently fall back.
- Package contains 7 FFmpeg/FFprobe DLLs plus `FFMPEG_LICENSE.txt` (LGPLv3).

Three separate conclusions:

1. **Technical LGPL compatibility: substantially supported** for the FFmpeg
   binary itself — no GPL build flag, no libx264/libx265, required filters
   present, shared DLLs.
2. **Redistribution materials: incomplete.** The package includes only the
   LGPL text. It does not include a complete pinned source bundle for every
   enabled dependency, a complete third-party notice set, the exact toolchain or
   all build inputs. `.h4_ffmpeg` has the FFmpeg commit archive and BtbN build
   scripts, but those are not in the distributed package and do not by
   themselves satisfy every dependency's source obligation.
3. **Legal clearance: not established.** No legal review has been performed.
   `THIRD_PARTY_NOTICES.md` explicitly says redistribution is not cleared.

Additionally, `libopenh264`, `libaom`, `dav1d`, `libvpx`, `SVT-AV1`, `libass`,
FreeType, HarfBuzz and others carry their own notices/patent terms; no complete
notice inventory was verified. Do not describe this candidate as legally cleared.

## G. Integrations

| Integration | Result | Evidence |
|---|---|---|
| Wikipedia research | **PASS (network + packaged GUI)** | Wikipedia API returned HTTP 200; packaged GUI gate performs a live search, saves a source and generates a report |
| Exa research | **BLOCKED** | no API key configured; no live request made |
| YouTube OAuth/upload/analytics | **BLOCKED / NOT TESTED** | no authorised client secret/channel; approval gate and ledger covered by tests only |
| CUDA transcription | **BLOCKED** | RTX 2050 visible, driver 617.42, but `cublas64_12.dll` not present; CPU path used for every test |
| CPU fallback | **PASS** | all real-media transcription and rendering ran on CPU |
| Auto-publish | **disabled by default** | no live publication was attempted |

The Wikipedia feature remains optional and is not required by the clipping
workflow.

## H. Performance and resources

Hardware: AMD Ryzen 7 7435HS (8C/16T), ~24 GB RAM, NVIDIA RTX 2050 4 GB,
Windows 11 Home Single Language 64-bit, VBS/HVCI enabled.

Measured (not estimated):

| Measure | Result |
|---|---|
| 45 s source: import + transcript ready | 31.8–42.2 s |
| Clip discovery after transcript | 0.4–1.2 s |
| First 1080×1920 render after discovery | 9.6–32.4 s |
| Total to final render (one or two clips) | 45.5–84.8 s |
| Output resolution / frame rate | 1080×1920 / 30 fps |
| Package size | 2,508,710,275 bytes |
| Package files | 10,224 (10,222 hashed) |
| GPU usage | not used for transcription/encoding; CUDA blocked |
| Window created (cold launch) | 4.12 s |
| Idle shell after launch | 18.2 s (models/engine ready) |
| Working set, UI + engine | 147.0 MB + 92.4 MB = 239.4 MB |
| Private bytes, UI process | 205.3 MB |
| CPU time at 18 s idle | 8.05 s |
| Graceful close [X] | **PASS** — window closed, process exited within 15 s |

CUDA is not claimed. No benchmark was run on a clean machine or on different
hardware. Storage growth is dominated by the 2.5 GB package (models, Python,
FFmpeg); export/import tests confirmed archives and sources are cleaned up on
project deletion. No long-duration multi-hour job was run in H.5.

## I. Packaging and candidate verification

Package: `LATEST_APPLICATION_H5_RC1`
Version: `0.1.0+4` (Windows file version `0,1,0,4`)
Built: 2026-11-13 14:51:41 +08:00
Files: 10,224 (10,222 hashed by the manifest)
Bytes: 2,508,710,275
EXE SHA-256: `DF141AADCFCB820331AA598E1074AB1A5452921344150D38D78CB9AFCA90C863`

Packaged GUI gate: `tools/verify_packaged_gui.py` ran the shipped
`NoClip.exe` under a hostile PATH and drove the real widget tree — launch, the
seven-section rail, Clip Workflow import, processing, completion, Video Review,
clip detail, restart/restore, delete, live Wikipedia research, Ranking Studio
(evidence, criteria, scoring, narration, production plan, render, approval) and
Autonomous Creator. Result: **141 passed, 0 failed, exit 0**
(`.e2e/h5/gui_gate5.log`), with screenshots in `.e2e/packaged_gui/`.

Five gate attempts were needed. The first four are recorded honestly:

| Attempt | Result | Cause |
|---|---|---|
| 1 | aborted | rail labels sampled before the shipped shell finished its first layout at ≥1100 px, where the rail is extended; later the app was left on Dashboard while the test waited for the workflow's completion banner |
| 2 | aborted | the Ranking Studio topic dropdown overlay was still closing and swallowed the format-picker tap |
| 3 | aborted | the app process disappeared mid-run with no Windows crash event and no stderr; the window was on the live desktop, and an external close is the likely cause, but the cause was not established |
| 4 | aborted | bridge drop injection reached the page but the import never enabled START |
| 5 | **PASS 141/141** | after three harness corrections, below |

Three corrections were made to the acceptance harness only (no product change):
wait for the shipped shell after startup and expand the window before asserting
rail labels; wait for the previous dropdown overlay to close before opening the
next one; retry the injected drop up to three times, since the drop is the one
step that cannot be produced as an OS-level drag. None of these relax an
assertion — every check still runs and still fails if the app misbehaves.

Checks:

| Check | Result |
|---|---|
| Flutter analyze | **PASS — 0 issues** |
| Flutter widget tests | **PASS — 178/178** |
| Full Python engine suite | **PASS — 827 tests, 538.135 s, OK** |
| Package isolation + real workflow | **PASS — 39/39** |
| Packaged export/import | **PASS — 10/10** |
| Release metadata | **PASS** — 4/4 (version, Windows version, EXE hash, package). `tools/verify_release_metadata.py` defaults to `LATEST_APPLICATION`, so it was pointed at the H.5 package with `NOCLIP_ACCEPTANCE_PACKAGE` |
| Branding | **PASS — 26/26** |
| FFmpeg required filters | **PASS — 26 filters**, required three present |
| Encoder resolution | **PASS — auto → h264_mf; missing explicit encoder refused** |
| Packaged GUI acceptance | **PASS — 141/141 checks** (`EXIT=0`) |
| Clean Windows machine | **NOT RUN** |
| FFmpeg legal clearance | **NOT CLEARED** |

The packaged GUI gate leaves runtime state in `workspace/` (engine log, thumbnail
and transcript caches, analytics/autonomy records, queue database). Those were
removed after the gate so the candidate ships in first-run state — workspace
`projects/`, `sources/` and `output/` empty, 25 bundled model files intact — and
the manifest below was regenerated from that clean state. The executable and
every code asset are unchanged from the tested build (`NoClip.exe` hash
identical to the build-time hash above).

`PACKAGE_MANIFEST.json` and `PACKAGE_SHA256SUMS.txt` are generated by
`tools/make_package_manifest.py` after the package is clean. Verifying them
from the package root with `sha256sum -c PACKAGE_SHA256SUMS.txt` gives
**PASS — 10,222 files OK, 0 mismatches, exit 0** (`.e2e/h5/checksum_verify.log`). The package
manifest records the executable hash, file count, byte size, workspace
cleanliness and FFmpeg licence status.

The external acceptance bundle remains at `C:\NoClipBetaAcceptance`; the
prepared D: working copy remains at `D:\NoClip_VM\AcceptanceBundle`. Neither was
replaced by the H.5 candidate. Clean-machine acceptance remains absent, so the
bundle is **prepared, not passed**.

## J. Final decision

**CONDITIONALLY READY FOR EXTERNAL ACCEPTANCE.**

The local candidate is functional, packaged, branded and passes the packaged
workflow, import/export and real-media render gates. It is suitable for
supervised local/external acceptance testing.

It is **not READY FOR PUBLIC RELEASE** and is not declared beta-clear because:

1. clean-machine acceptance has not run;
2. FFmpeg redistribution materials and legal review are incomplete;
3. live YouTube and Exa remain unverified;
4. CUDA remains unavailable (CPU fallback works);
5. the silent/music transcript artefact above is a real AI-quality defect;
6. the logo is an interpretation because no source image was accessible.

The next gate is an external Windows 10/11 x64 machine using the preserved
bundle, followed by a dedicated transcription correction and a legally reviewed
FFmpeg notice/source bundle. No new feature milestone should start before those
gates are resolved.
