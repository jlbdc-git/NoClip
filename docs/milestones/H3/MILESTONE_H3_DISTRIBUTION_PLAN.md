# Milestone H.3 — Distribution Compliance & Clean-Machine Plan

Date: 2026-11-12
Status: **H.3.1 SOURCE VERIFICATION COMPLETE — OPTION A UNVERIFIED; APPROVAL REQUIRED**

This milestone does not change the verified H.2 package, the encoder, or the
release binary. It compares the two viable FFmpeg routes, defines the clean-VM
gate and recommends a beta scope.

## Current baseline

| Item | Value |
|---|---|
| H.2 package | `LATEST_APPLICATION/NoClip.exe` |
| Version | `0.1.0+2` |
| SHA-256 | `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A` |
| Package size | 2.61 GiB (10,208 files) |
| FFmpeg / FFprobe | 218 MB each, 436 MB total |
| Build | gyan.dev `9.0.2-full_build`, GCC 16.2.0, static |
| License reported by binary | GPLv3-or-later |
| H.1 preserved | `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H1` |
| H preserved | `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H` |
| G preserved | `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_G` |

Verified hashes:

```
H.2  DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A
H.1  1C3D9FC65427505583923182115AC621EA19216426F31A92D6023C84730A7426
H    B81A424C44FBB200C5FF0DAEF78CB11F7F5D215668ADF957347FD319FD97D34B
G    0A9E739EFE6A1414276D72D0D18B8BBce1FCB8DD6EE8EC957E16F2C6AD421B66
```

## 1. FFmpeg route comparison

### Option A — keep the GPLv3 build and supply compliant source materials

The binary remains exactly what passed H.2 acceptance. The GPLv3 obligations
attach to the FFmpeg/FFprobe binaries, not automatically to NoClip's separate
Flutter process, but the binaries must still be conveyed lawfully.

| Topic | Assessment |
|---|---|
| Redistribution obligations | GPLv3: complete corresponding source, license text, notices, no extra restrictions; source offer must be valid and exact |
| Required source materials | FFmpeg 9.0.2 source (commit `946fcce07b` per the provider), the provider's build scripts/patches, every bundled GPL/LGPL dependency source at the versions in the binary, the full configuration, and enough information to rebuild the same behavior |
| Third-party notices | GPLv3 text, FFmpeg/gyan notices, x264/x265 and every other enabled library's notices; SPDX/license inventory |
| Build reproducibility | Not bit-reproducible merely by linking upstream source. The provider's exact patches, MSYS2 toolchain and dependency versions must be archived. gyan's GitHub release assets list binaries only; the site links the FFmpeg commit, not a complete dependency/build-script bundle |
| Encoder compatibility | Unchanged: libx264 in render, ranking landscape, and self-test. No NoClip code changes |
| Rendering quality | Unchanged from the H.2 evidence (140/140 GUI checks, real 1080×1920 outputs) |
| Performance | Unchanged |
| Package size | Binary package stays 2.61 GiB. A source archive may be offered separately; if bundled, it adds material size. Exact source-archive size must be measured |
| Testing | No encoder regression required. Re-verify package hash, metadata, notices and source-offer fulfillment; legal review required |

**Feasibility risk:** the provider page states the builds are GPLv3 and links the
FFmpeg source commit, but the public release assets inspected contain only
binary archives. Option A is only viable if the exact dependency sources and
build scripts for this build can be obtained and verified. A source code link
alone is not the complete corresponding source for a third-party build.

### Option B — build an LGPL-compatible FFmpeg and replace GPL encoders

Build an FFmpeg without `--enable-gpl`, `--enable-version3`, `--enable-nonfree`,
libx264, libx265, libxvid or other GPL-only components. Use a separately
licensed or hardware encoder.

| Topic | Assessment |
|---|---|
| Redistribution obligations | LGPL obligations for the FFmpeg libraries; if statically linked, provide relinkable object files or use shared DLLs; preserve notices and source for LGPL components; audit every enabled library rather than trusting the label |
| Required source materials | Pinned FFmpeg source, pinned dependency source, build scripts, exact configuration, LGPL source and relinking materials, toolchain manifest |
| Third-party notices | LGPL texts, FFmpeg notices, each enabled library's license; separate terms for any hardware SDK/encoder wrapper |
| Build reproducibility | Better if NoClip owns a pinned build script and archives all inputs. Still needs a reproducible MSYS2/toolchain manifest and a full license audit |
| Encoder compatibility | NoClip currently uses `libx264` in `ffmpeg_service.encode_test`, `render_service` (`-preset veryfast -crf 20`), and `ranking_service` landscape (`-crf 20`). These are not drop-in replacements. Available current-build alternatives include `h264_mf`, `h264_nvenc`, `h264_amf`, `h264_qsv`; their availability and option mapping differ. `libopenh264` is another possibility but its binary/patent terms need separate review |
| Rendering quality | Must be re-baselined. Hardware encoders may use bitrate/quality controls instead of CRF; visual quality, file size and caption/burned-in output can change |
| Performance | Hardware encoders can be faster on supported GPUs but may be absent or software-backed on a VM. A CPU-only fallback must be proven. Do not claim performance until measured |
| Package size | A minimal LGPL build is likely smaller than the current 436 MB pair, but shared DLLs and fallback encoders change the result; measure, do not assume |
| Testing | Full render/quality regression: 9:16 crop/captions, QC, audio loudness, ranking landscape, restart, package isolation, GUI acceptance, CPU-only and GPU paths |

**Feasibility risk:** replacing libx264 is a product-quality change, not just a
licensing toggle. It requires a new encoder abstraction, capability detection,
fallback policy and a full visual/performance regression pass.

### Option C — commercial licenses (not the recommended technical route)

Commercial licenses for x264/x265 and review of every other component could
preserve the current encoder, but this is a commercial/legal action with
unknown cost and does not remove the need for a complete notice inventory.

## 2. Original H.3 recommendation (superseded by §7)

**Recommend Option A for the first controlled beta, conditional on obtaining
the exact corresponding source/build materials and a legal review.**

Why:

1. It preserves the exact encoder and the already-proven 140/140 packaged
   workflow.
2. It avoids a speculative encoder migration immediately before beta.
3. It keeps the verified H.2 binary unchanged; only distribution materials and
   the release process need to change.
4. Option B remains the better long-term engineering direction, but its encoder
   and quality risks should be handled as its own milestone, not slipped into a
   compliance release.

**Hard condition:** if gyan cannot provide the exact dependency sources, build
scripts and configuration for this binary, Option A cannot establish complete
corresponding source. In that case, **do not ship A**; move to Option B (or
obtain a commercial/legal route). A README link to FFmpeg upstream is not
sufficient.

No implementation starts until this recommendation is approved.

**H.3.1 update:** the original recommendation is now conditional on a provider
response. Public evidence does not establish that complete corresponding source
is available. See §7.

## 3. Required materials if Option A is approved

1. FFmpeg 9.0.2 source at the exact provider commit (`946fcce07b`).
2. Provider build scripts, patches, configuration, build logs and the exact
   MSYS2/UCRT64 toolchain package manifest.
3. Source for every GPL/LGPL library linked into the static binaries, including
   the exact libx264 and libx265 revisions used, not merely their version
   strings.
4. All transitive dependency sources and any provider patches or generated
   configuration inputs.
5. GPLv3 text, FFmpeg/gyan notices and every third-party license text.
6. A written source offer or source-download location that is valid for the
   required period, identifies the exact build and is reviewed for GPLv3
   compliance.
7. Evidence sufficient to rebuild or faithfully reproduce the distributed
   binaries; a later dependency checkout is not a substitute.
8. Legal review of the offer, notices and aggregate/process relationship.
9. A release checklist entry that cannot be marked PASS without the above.

## 4. Clean Windows VM acceptance procedure

VM availability is currently **BLOCKED**. The procedure below is the exact gate
to run when a clean Windows 10/11 VM is available.

### 4.1 Build the acceptance bundle

Create a folder with:

```
NoClipBetaAcceptance\
  LATEST_APPLICATION\                 (the H.2 package, unchanged)
  tools\verify_package.py
  tools\verify_packaged_gui.py
  tools\verify_release_metadata.py
  test_assets\golden_test_video.mp4
  test_assets\natural_two_person_90s.mp4
  pubspec.yaml
  build\windows\x64\runner\Release\NoClip.exe   (for the build-match check)
  README-VM.txt
```

`verify_package.py` compares the package EXE with the fresh build EXE; include
that one file so the gate works without Flutter installed. The tools use only
the Python standard library and are run with the package's own interpreter.

### 4.2 Clean VM setup

- Windows 10/11 x64, fully updated, 4 vCPU, 8 GB RAM, 40 GB free.
- Create a new local administrator account (for example `noclipbeta`) and sign
  in interactively. Do not reuse a developer profile.
- Do not install Python, Flutter, Git, Visual Studio, FFmpeg, Scoop, Chocolatey
  or any development dependency.
- Disable inherited PATH additions. Confirm:
  ```powershell
  where.exe python
  where.exe flutter
  where.exe ffmpeg
  where.exe ffprobe
  ```
  All four must return "INFO: Could not find files".
- Keep the VM console/RDP session unlocked and use a dedicated desktop with no
  browser or game windows over the app. The H.2 capture is app-internal, but a
  real interactive session is still required for the Windows GUI.
- Copy the acceptance bundle to `C:\NoClipBetaAcceptance`.
- Record package identity before running:
  ```powershell
  Get-FileHash .\LATEST_APPLICATION\NoClip.exe -Algorithm SHA256
  Get-Content .\LATEST_APPLICATION\VERSION.txt
  Get-Content .\LATEST_APPLICATION\release-manifest.json
  ```
  Expected H.2 hash:
  `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`.

### 4.3 Run the gates

Use PowerShell in the bundle root:

```powershell
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
$env:NOCLIP_ACCEPTANCE_PACKAGE = "$PWD\LATEST_APPLICATION"
New-Item -ItemType Directory -Force .\.e2e | Out-Null

& .\LATEST_APPLICATION\runtime\python\python.exe -u .\tools\verify_release_metadata.py 2>&1 |
    Tee-Object .\.e2e\vm_metadata.log
& .\LATEST_APPLICATION\runtime\python\python.exe -u .\tools\verify_package.py 2>&1 |
    Tee-Object .\.e2e\vm_package.log
& .\LATEST_APPLICATION\runtime\python\python.exe -u .\tools\verify_packaged_gui.py 2>&1 |
    Tee-Object .\.e2e\vm_gui.log
```

Exit code 0 is required for each. `verify_package.py` proves the package uses
its own Python, FFmpeg and models under a hostile PATH, then performs a real
import → transcribe → discover → render → QC → delete cycle:

```powershell
& .\LATEST_APPLICATION\runtime\python\python.exe -u .\tools\verify_package.py `
    --source .\test_assets\golden_test_video.mp4
```

The GUI gate covers startup, project/import, transcription, discovery,
vertical rendering, captions, QC, review/approval, restart and persistence.
It writes screenshots under `.e2e\packaged_gui` and logs to `vm_gui.log`.

### 4.4 Project export check

The GUI gate does not automate the native folder picker. After the main run:

1. Open **Projects & Videos → Projects**.
2. Press the **Export a restorable project backup** (save) button.
3. Choose `C:\NoClipBetaAcceptance\exports`.
4. Record the resulting `.noclip.zip` path and screenshot.
5. Verify the archive:
   ```powershell
   $zip = Get-ChildItem .\exports\*.noclip.zip | Select-Object -First 1
   Get-FileHash $zip.FullName -Algorithm SHA256
   Add-Type -AssemblyName System.IO.Compression.FileSystem
   [IO.Compression.ZipFile]::OpenRead($zip.FullName).Entries |
       Select-Object FullName, Length | Format-Table
   ```
   It must contain `noclip-project-export.json`, `projects/<id>/project.json`,
   and the source/render entries for the project.
6. Reopen the app and confirm the project and its approved render are still
   present.

### 4.5 Evidence to retain

- `vm_metadata.log`, `vm_package.log`, `vm_gui.log`, exit codes.
- `VERSION.txt`, `release-manifest.json`, `Get-FileHash` output.
- `Get-ComputerInfo` / Windows build, VM name, user name.
- `.e2e\packaged_gui\*.png` (must show NoClip).
- Export zip hash and archive listing.
- Any error dialog or engine log tail.
- PASS/FAIL/BLOCKED per check; do not report partial runs as acceptance.

### 4.6 Current result

**NOT RUN.** No clean Windows VM is available in this environment. The gate is
**BLOCKED**, not PASS.

H.3.1 rechecked the host: no `VBoxManage`, `vmrun`, Hyper-V `vmms` service or
`Get-VM` cmdlet was available. No VM was created or executed, so there are no
VM exit codes or acceptance results to report.

H.3.2 prepared a complete clean-VM bundle at `build/h3_2_vm_bundle` using a
byte-for-byte copy of the unchanged H.2 package (10,208 files; tree diff exit
0). It contains the package, verification tools, both test videos, `pubspec.yaml`,
the fresh-build EXE, `run_acceptance.ps1`, `seed_export_project.py`,
`verify_export.ps1`, a manifest and checksums. Host preflight passed (package
hash, fresh-build match, clean workspace, hostile PATH); the actual metadata,
package-isolation, GUI and export gates remain **NOT RUN** because no VM exists.
The attempted run is recorded in `docs/MILESTONE_H3_2_VM_RUN.md`: Windows 10
Home, no Hyper-V/Sandbox/VirtualBox/VMware/QEMU, no VM images, and only about
23 GB free versus the 40 GB requirement. The gate is **BLOCKED**, not PASS.

H.3.3 prepared `D:\NoClip_VM` on the 324 GB-free D: volume and copied the
bundle to `D:\NoClip_VM\AcceptanceBundle`. The D: copy passed a recursive
diff (10,222 files), 14/14 checksums and the manifest audit. VM provisioning
remains **BLOCKED**: no hypervisor is installed, Windows 10 Home lacks
Hyper-V/Sandbox, no Windows ISO was found, and VirtualBox installation/guest
media require administrator and licensing decisions. See
`docs/MILESTONE_H3_3_VM_RUN.md`; all guest gates remain **NOT RUN**.

## 5. Controlled-beta integration scope

| Integration | Recommendation | Reason |
|---|---|---|
| YouTube OAuth + publishing | **Outside beta / disabled by default** | No live client, grant, channel or upload verification. Keep code and UI explicitly experimental; do not claim publishing works |
| YouTube Analytics | **Outside beta** | Requires the same live channel authorization; no verified data |
| Exa research | **Outside beta / opt-in experimental only** | No API key or live verification. Local research can remain optional, but no beta promise |
| CUDA transcription | **Experimental, CPU is supported** | cuBLAS 12 was unavailable; CPU fallback was verified. Do not promise GPU performance or availability |
| Local import → transcribe → discover → 9:16 render → captions → QC → review → export → restart | **Beta scope** | Fully exercised in the H.2 package acceptance |

Advanced research/ranking/workflows/autonomy remain available but are outside
the essential beta promise.

## 6. Decision gates

Controlled beta is not ready until:

1. FFmpeg route approved and compliance materials/legal review completed.
2. Clean-VM metadata, package isolation and GUI gates actually pass.
3. Project export verified on the VM.
4. Beta integrations remain honestly disabled/experimental.
5. A new package is built only after the compliance route changes the package;
   no verified release is edited in place.

## 7. H.3.1 source verification (2026-11-12)

This section records the provider-source investigation. It does not change the
H.2 package, encoder, release binary or bundled libraries.

### 7.1 Evidence collected

- The exact provider archive `ffmpeg-9.0.2-full_build.7z` was downloaded from
  the official GitHub mirror and its SHA-256 matched the published value:
  `F0E46253C70DFE902BAC915DFB4224F0CF1B7C6EEAB9DA2CCC9A5581F9A71B13`
  (168,971,636 bytes).
- The archive contains `README.txt` (SHA-256
  `E7DB34704804ED8844E837714EEBBF843CA0A499555541DF9E47FA2CC033DCB1`)
  and `LICENSE` (SHA-256
  `8CEB4B9EE5ADEDDE47B31E975C1D90C73AD27B6B165A1DCD80C7C545EB65B903`).
- `README.txt` identifies the FFmpeg source commit as `946fcce07b` and lists
  external library versions, including `x264 v0.165.3223` and
  `x265 4.3-45-g116b875`.
- The same README lists 79 external libraries but contains no build script,
  patch list, dependency source archive, source offer or third-party notices.
  The only license text is GPLv3; there are no x264/x265 or other dependency
  license texts.
- The official support repository <https://github.com/GyanD/codexffmpeg>
  contains only `.github/` and `README.md`; it is a release/support mirror, not
  a source or build-script repository.
- `GyanD/media-autobuild_suite` is a public build suite, but no commit, tag or
  log ties it to this exact 9.0.2 full build. Its dependency checkouts are
  moving git sources, so it is not, by itself, a matching source bundle.
- The official builds page says queries may be emailed to `builds` at the
  `gyan.dev` domain and that custom builds are available for a fee:
  <https://www.gyan.dev/ffmpeg/builds/>.
- Official issue #254 (the same request for the 8.1.2 full build) was closed
  after the owner replied: “Send this request from your official email address,
  linking to your app and org.” Issue #255, for the 9.0.2 essentials build,
  records “Continued via email.” Issues #257 and #258 received the same email
  instruction. No provider response, source bundle or delivery receipt exists
  in NoClip's records, and no such response is claimed here.

### 7.2 Source availability matrix

| Required item | Status | Evidence |
|---|---|---|
| Exact FFmpeg source revision | **AVAILABLE** | Official builds page and README both identify commit `946fcce07b` |
| FFmpeg source archive itself | **AVAILABLE** | Upstream FFmpeg 9.0.2 source is publicly obtainable; it is not bundled in the NoClip package |
| Provider build scripts | **UNVERIFIED** | No build system in `GyanD/codexffmpeg`; `media-autobuild_suite` is not pinned or proven to be the exact recipe |
| Provider patches | **UNVERIFIED** | No patch set, patch log or patched-source record is published in the inspected materials |
| Dependency versions | **AVAILABLE** | Provider README lists versions for 79 external libraries, including x264 and x265 |
| Exact dependency source revisions | **UNVERIFIED** | Version strings are not a complete source manifest; several libraries use short commit strings and moving git sources |
| x264 / x265 source | **UNVERIFIED** | Upstream source exists, but the exact matching revisions, patches and build inputs are not supplied |
| Build configuration | **AVAILABLE** | `ffmpeg -buildconf` from the exact binary plus the README configuration summary |
| Compiler identity | **AVAILABLE** | GCC 16.2.0; provider changelog says UCRT64 toolchain |
| Exact toolchain/package manifest | **UNVERIFIED** | No MSYS2/UCRT64 package list or build-environment record is supplied |
| Third-party license texts | **MISSING** | Archive contains GPLv3 `LICENSE` only; no x264/x265 or other dependency notices |
| Written source offer | **MISSING** | No offer, source-download location or fulfillment terms for this build |
| Build logs / reproducibility record | **MISSING** | No build log, dependency lockfile or reproducible-build record |
| Complete corresponding-source package | **MISSING** | No public or provider-supplied bundle matching this binary |
| Provider statement about source | **AVAILABLE** | Official issue comments direct requests to an official email; #255 says the 9.0.2 essentials thread continued via email |
| Materials sufficient to reproduce binaries | **MISSING** | The available source pointer, version list and configuration are not sufficient to rebuild the static binary |

### 7.3 Option A feasibility decision

**Option A is NOT currently achievable on the evidence available.** It remains
potentially achievable only if the provider supplies the missing materials in
response to an official request.

The missing items are not cosmetic: without the exact build scripts, patches,
dependency sources/revisions, toolchain manifest, notices and a valid source
offer, NoClip cannot establish complete corresponding source for the binaries
it would distribute. Substituting newer upstream revisions would not cure the
defect; it would describe a different build.

The provider has not refused. The public record shows an official email channel
and at least one 9.0.2 essentials request continuing privately. NoClip has not
sent that request, and no delivery is assumed. No legal compliance claim is
made.

### 7.4 Revised route recommendation

**Primary: Option A, conditional on a complete provider delivery and legal
review. Fallback: Option B, an independently controlled LGPL-compatible build.**

Next step: send a formal source request from NoClip's official email/domain to
`builds@gyan.dev`, identifying the app, organization, exact archive hash, both
binary hashes and the required material list. Set a bounded response window
(proposed: 10 business days). If the provider supplies a complete matching
bundle, verify it and proceed with A. If it refuses, does not respond, or
supplies an incomplete bundle, do not ship A; proceed with B.

If a release route must be committed before that response, **Option B is the
only route NoClip can complete independently**, but it requires the full
encoder/quality regression described below. No implementation begins without
explicit approval.

### 7.5 Option B fallback requirements

1. Build FFmpeg without `--enable-gpl`, `--enable-version3` or `--enable-nonfree`;
   exclude libx264, libx265, libxvid and every other GPL-only component.
2. Pin and archive all source, build scripts, patches, toolchain packages and
   license texts owned by NoClip; do not rely on moving upstream branches.
3. Add an encoder abstraction with capability detection and a guaranteed CPU
   fallback. Candidate H.264 encoders include `h264_mf`, `h264_nvenc`,
   `h264_amf` and `h264_qsv`; availability, quality controls and CRF mapping
   differ. `libopenh264` is not automatically a drop-in or legally sufficient
   substitute; its separate terms need review.
4. Re-baseline vertical render, captions, QC, audio loudness, ranking landscape
   and file-size/quality behavior on CPU-only and available GPU paths.
5. Build a new package and run metadata, package isolation, full GUI and
   clean-VM acceptance. Do not modify the verified H.2 package in place.

### 7.6 Clean Windows VM result

**BLOCKED / NOT RUN.** No VM management tooling was available on the host
(`VBoxManage`, `vmrun`, Hyper-V `vmms`/`Get-VM`). No VM was created. The exact
procedure remains §4; no exit codes, screenshots or PASS results are claimed.

| Required VM check | Result |
|---|---|
| Bundled runtime startup | **NOT RUN** |
| Package isolation | **NOT RUN** |
| Video import | **NOT RUN** |
| Transcription | **NOT RUN** |
| Clip discovery | **NOT RUN** |
| Vertical rendering | **NOT RUN** |
| Captions | **NOT RUN** |
| QC | **NOT RUN** |
| Review and approval | **NOT RUN** |
| Project export | **NOT RUN** |
| Restart and persistence | **NOT RUN** |

## 8. Approval requested

H.3.1 recommends a **time-boxed formal Option A source request**, with **Option B
as the fallback** if complete materials are not delivered. No encoder, package
or release implementation will begin until that route is explicitly approved.

A complete source request must include the exact archive hash
`F0E46253C70DFE902BAC915DFB4224F0CF1B7C6EEAB9DA2CCC9A5581F9A71B13`, the
FFmpeg binary hashes, the FFmpeg commit and the matrix in §7.2. Do not send
partial source or substitute newer dependency versions.

The ready-to-send draft is `docs/MILESTONE_H3_2_SOURCE_REQUEST.md`, with the
exact build configuration in `docs/MILESTONE_H3_2_FFMPEG_BUILDCONF.txt`. It is
**not sent**. The response cutoff is **2026-11-26 18:00 UTC** (ten business
days from 2026-11-12, weekends excluded). If the bundle is incomplete or no
response arrives, Option A is not approved; Option B still requires explicit
authorization.
