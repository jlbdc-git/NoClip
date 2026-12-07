# Milestone H.4 — Release Readiness Completion

Date: 2026-11-13
Status: **LOCAL IMPLEMENTATION AND VERIFICATION COMPLETE; EXTERNAL CLEAN-MACHINE ACCEPTANCE NOT RUN; FFMPEG REDISTRIBUTION NOT LEGALLY CLEARED**

## 1. Release identity and preservation

| Item | Value |
|---|---|
| H.4 candidate version | `0.1.0+3` |
| H.4 candidate folder | `LATEST_APPLICATION_H4_RC2` |
| H.4 `NoClip.exe` SHA-256 | `F002DCF371428F7E7BF06EAC8F3D02D16D81F1DB17AA611084054B7DEAD9F64C` |
| H.2 rollback reference | `LATEST_APPLICATION/NoClip.exe`, `0.1.0+2` |
| H.2 SHA-256 | `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A` |
| H.1 / H / G | preserved in their existing `LATEST_APPLICATION_PREVIOUS_*` folders |

H.2 was not rebuilt, moved or overwritten. All H.4 work is in separate files
and the separate `LATEST_APPLICATION_H4_RC2` package. `LATEST_APPLICATION_H4_RC1`
was the first H.4 package build and remains only as an intermediate artifact;
it failed the packaged render gate because LGPL FFmpeg 9 omits `boxblur`.

## 2. Project backup, restore and import

Implemented `ProjectsService.import_archive()` and the `projects.import` RPC.
The existing export remains the only backup format; there is no second backup
system.

The importer:

- requires the `noclip-project-export.json` manifest and a matching
  `projects/<id>/project.json`;
- rejects absolute paths, drive-letter paths, `..`, NUL/colon components,
  symlinks, duplicate (case-insensitive) members and unknown top-level paths;
- checks CRCs with `ZipFile.testzip()` before extraction;
- caps the archive at 100,000 entries and 200 GiB expanded size;
- checks free space before extraction;
- extracts into a private `.noclip-import-*` staging folder in the workspace;
- refuses an existing project id or any existing owned destination;
- writes a journal before committing, moves `projects/<id>` last, and rolls
  back every path it created if a move fails;
- restores source, output, edit cache, publication ledger and archived
  publication history;
- cleans stale staging folders at engine startup (`recover_imports`), rolling
  back an interrupted commit and never touching pre-existing projects.

The Projects page now has an **Restore a project backup** action and an empty
state **Restore backup** action. `AppState.importProject` reports the engine's
specific error code/message rather than pretending success.

Evidence: `engine/tests/test_project_export.py` adds round-trip, corruption,
path traversal, collision, incomplete archive, failed-commit rollback, restart
recovery, repeated-export and insufficient-space tests. `test/app_state_test.dart`
adds success and failure RPC tests.

## 3. Disk-space preflight and transactional export

`core/fs.py` now provides free-space lookup, an operation preflight with a
64 MiB safety margin, a conservative render estimate, and unique output names.

- Project export estimates the uncompressed project size, refuses when the
  destination volume cannot hold it, writes to a `.partial` file, reopens and
  verifies the archive and manifest, then atomically renames it.
- Re-exporting never overwrites a previous backup; it writes `name (2).zip`.
- Clip rendering checks the output volume before FFmpeg starts and raises
  `INSUFFICIENT_DISK_SPACE` with required/free bytes.
- Failed exports remove only their own `.partial` file. Existing projects,
  successful exports and unrelated files are never removed.

Evidence: export tests cover repeated export, no-space refusal and archive
verification; render tests continue to cover the real encode/QC path.

## 4. FFmpeg and H.264 encoder

### 4.1 What changed

`h264_encoder` is a validated engine setting with `auto` default. `auto`
inspects the actual bundled FFmpeg and chooses the first available encoder in
this order: `libx264`, `h264_mf`, `h264_nvenc`, `h264_amf`, `h264_qsv`.

The self-test, vertical clip render and ranking landscape re-encode all use
`FfmpegService.video_encoder_args()`:

- `libx264`: `-preset <preset> -crf <n>`;
- `h264_mf`: Media Foundation quality mode (no CRF option);
- `h264_nvenc`: VBR + CQ;
- `h264_amf` / `h264_qsv`: explicit 8 Mbit/s bitrate.

An explicitly configured encoder that the bundled binary does not contain is
an `ENCODER_UNAVAILABLE` error, not a silent fallback to a different encoder.

### 4.2 Redistributable candidate

The H.4 package uses the BtbN LGPL shared build
`n9.0.2-57-gd838f9f9ae-20261112`, not the H.2 gyan GPL build.

| Artifact | SHA-256 |
|---|---|
| LGPL binary archive | `B1FAADD1EA9C4FE3FB9B059B1F268F57ED111DBEBFEDA66700C85E12D1BD1C23` |
| `ffmpeg.exe` | `3E9E91543F189FD1B279E7EA74D952204C2B3A0F48D9E1B1375B230907925689` |
| `ffprobe.exe` | `C6747CD04C9BB2D3BB4EA8FB3635F4A8EEF01EDB21382349DEF77124C535BDA5` |
| FFmpeg source `d838f9f9ae` | `5EBE892A022AD5C8D9249ECE2A2F586854B57D04E8210E67C260BE2264B93325` |
| BtbN build scripts `latest` | `EE1EE022A129B2289A565090D40029980D4FBB385C2B552F5563B22450E0F2BF` |

Its configuration contains no `--enable-gpl`, and explicitly disables
`libx264`, `libx265`, `libxvid` and `libxavs2`. `ffmpeg -encoders` on this build
reports `h264_mf`, `h264_nvenc`, `libopenh264` and other H.264 encoders, but no
`libx264`. A real 320x240 encode through the application's `FfmpegService`
selected `h264_mf` and produced a playable H.264 file.

FFmpeg 9.0 declares `boxblur`, `eq` and `cropdetect` GPL-dependent, so this
LGPL build does not contain them. The pipeline no longer calls those filters:
the fit backdrop uses `gblur`, `colorlevels` and `hue`; content-padding and
black-border checks use a decoded-frame scan in `sample_content_box()` instead
of `cropdetect`. Package verification now fails if any of the 26 filters the
pipeline uses is missing from the bundled binary.

### 4.3 Unresolved licensing blocker

This is **not a legal clearance**. The LGPL build includes many external
libraries (libass, FreeType, HarfBuzz, FriBidi, dav1d, SVT-AV1, libvpx,
OpenH264 and others). The provider archive does not contain a pinned source
archive for every dependency, a complete notice bundle, or proof that the
exact build can be reproduced. The FFmpeg and build-script snapshots above are
evidence and a starting point; they do not complete the corresponding-source
obligation. Public redistribution still requires dependency-source collection,
a full notice bundle and legal review.

The H.2 GPL package remains untouched and must not be described as compliant.

## 5. Optional integrations

| Area | Status | Behaviour verified |
|---|---|---|
| YouTube OAuth | **BLOCKED** | Status requires a real configured client and a successful token refresh; missing clients say so and publishing raises `YT_NOT_CONFIGURED`/`YT_NOT_CONNECTED`. No live upload claimed. |
| YouTube upload/analytics | **BLOCKED** | No authorized channel or API account was available. Local loopback test doubles are not live verification. |
| Exa research | **BLOCKED** | Missing key is reported as `not_configured`; no results are fabricated and the local pipeline does not depend on Exa. |
| Wikipedia research | PASS (earlier live H run) | The existing provider path was preserved. No new live claim. |
| CUDA transcription | **BLOCKED** | The code probes cuBLAS 12, retries once on CPU after a CUDA runtime error, and reports the selected backend. No successful CUDA test on this machine. CPU remains the supported path. |

## 6. Local verification

| Check | Result |
|---|---|
| Focused import/export/storage tests | PASS — 36 tests |
| Flutter analyze | PASS — 0 issues |
| Flutter tests | PASS — 178 tests |
| Full engine suite | PASS — 827 tests, 603.2 s |
| Real HF/SAPI workflow regressions | PASS — included in the 827-test run |
| Package isolation + real clip workflow | PASS — 39 checks, 0 failed (rerun after portable-settings fix) |
| Packaged export/import round trip | PASS — 10 checks, 0 failed |
| Packaged GUI | PASS — 140/140 checks |
| LGPL H.264 self-test | PASS — `h264_mf`, playable output |

## 7. Packaging and acceptance bundle

The H.4 package is `LATEST_APPLICATION_H4_RC2`, version `0.1.0+3`, 10,215
files, 2,508,386,752 bytes. Its
`NoClip.exe` matches the fresh Flutter build
`F002DCF371428F7E7BF06EAC8F3D02D16D81F1DB17AA611084054B7DEAD9F64C`.
It carries `PACKAGE_MANIFEST.json`, `PACKAGE_SHA256SUMS.txt` and
`THIRD_PARTY_NOTICES.md`.

The shipped `settings.json` deliberately has no `data_root`. The packaged
launcher supplies `NOCLIP_DATA_ROOT=<package>/workspace`, so copying the
package to another drive or VM keeps its workspace beside the executable.
Storing the developer's absolute build path there would have made the VM
write into a non-existent developer folder.

The clean-machine acceptance bundle is at `C:\NoClipBetaAcceptance`. It
contains the copied package, release-metadata/package/GUI/import-export gates,
both test videos, the fresh-build EXE, `pubspec.yaml`, the manual export and
restore instructions, FFmpeg source/licence evidence and bundle checksums.

External clean-machine acceptance was **not run**. The bundle is prepared for
the VM owner; local packaged runs on the development machine are not a
substitute for the external gate.

## 8. Remaining blockers

1. FFmpeg dependency-source/notice bundle and legal review are not complete.
2. Clean Windows 10/11 machine acceptance has not been run.
3. Live YouTube and Exa verification remain blocked by missing credentials/channel.
4. CUDA is blocked on this machine by the missing cuBLAS 12 runtime and has not
   been re-verified.

The local-only clipping workflow is ready for supervised testing on this
machine once the H.4 package passes its package-isolation run. A controlled
beta is **not** declared until the external gate and the FFmpeg materials are
resolved.