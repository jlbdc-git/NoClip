# NoClip — Milestone H.1 Release Checklist

Date: 2026-11-11 (H.1 follow-up)
Artifact: `LATEST_APPLICATION/NoClip.exe`
SHA256: `1C3D9FC65427505583923182115AC621EA19216426F31A92D6023C84730A7426`
Baseline preserved: `LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H`,
SHA256 `B81A424C44FBB200C5FF0DAEF78CB11F7F5D215668ADF957347FD319FD97D34B`.

Status values: **PASS**, **FAIL**, **BLOCKED**, **NOT TESTED**, **NOT
APPLICABLE**. A PASS requires runtime evidence, not documentation alone.

## H.2 status update — 2026-11-12

The H.1 artifact above is preserved at
`LATEST_APPLICATION_PREVIOUS_20261111_MILESTONE_H1`. The current artifact is
H.2: `LATEST_APPLICATION/NoClip.exe`, version `0.1.0+2`, SHA-256
`DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`.

Gates that changed in H.2:

| Gate | H.1 | H.2 | Evidence |
|---|---|---|---|
| Engine suite / teardown | FAIL (806, one teardown error) | **PASS** | 812/812, 598 s, no teardown errors; autonomy close/join |
| Whisper model revision/checksum policy | FAIL | **PASS** | five variants pinned; 5/5 integrity tests |
| Workspace export / recoverable delete | FAIL | **PASS with limitation** | atomic project zip + documented manual restore; 2/2 export tests |
| Version metadata | FAIL | **PASS** | pubspec/`VERSION.txt`/manifest/Windows version/hash all `0.1.0+2` |
| Packaged GUI acceptance | FAIL (incomplete) | **PASS** | 140/140, exit 0 |
| Screenshot acceptance proves NoClip | FAIL | **PASS** | 17 in-process NoClip rasters, 1584×961, two visually inspected |
| FFmpeg redistribution | FAIL | **FAIL / BLOCKED** | GPLv3 static build, no corresponding source or source offer |
| Independent Windows VM | BLOCKED | **BLOCKED** | no fresh VM |

Unchanged limitations: installer/uninstaller, live YouTube/Exa verification,
CUDA runtime, accessibility audit and broad framing corpus.

See `docs/MILESTONE_H2_FINAL_REPORT.md` for the H.2 decision and exact evidence.

## H.3 update — 2026-11-12 (investigation only)

No package, encoder or release binary was changed. `docs/MILESTONE_H3_DISTRIBUTION_PLAN.md`
compares the GPLv3 source-compliance route with an LGPL/encoder-replacement
route and recommends **Option A** for controlled beta, conditional on obtaining
exact corresponding source/build materials and legal review. The clean-VM gate
remains **BLOCKED** and the procedure is ready; no VM result is claimed.

Beta scope recommendation: YouTube publishing/analytics and Exa are outside
the supported beta promise; CUDA is experimental with CPU as the supported path.
The essential local workflow remains import → transcribe → discover → render →
captions/QC → review → export → restart.

## H.3.1 update — 2026-11-12 (source verification only)

No package, encoder or release binary was changed. The exact FFmpeg archive
matches the published SHA-256, and its README documents the FFmpeg commit and
dependency versions, but no build scripts, patches, dependency sources,
toolchain manifest, third-party notices or source offer were found. The
provider directs source requests to an official email; no delivery is claimed.

**FFmpeg redistribution remains BLOCKED.** Option A is not currently achievable;
it is conditional on complete provider materials and legal review, with Option B
as the fallback. The clean-VM gate remains **BLOCKED / NOT RUN**; no VM tooling
was available. The H.2 package is unchanged.

## A. Release decision gates

## H.4 update — 2026-11-13 (release-readiness candidate)

The H.4 candidate is version `0.1.0+3` in
`LATEST_APPLICATION_H4_RC1`. H.2 remains the immutable rollback reference at
`DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`.

Gates that changed in H.4:

| Gate | H.2 | H.4 | Evidence |
|---|---|---|---|
| Project backup/export | PASS with manual restore | **PASS** | in-app restore, staging, traversal/collision/corruption tests, restart rollback |
| Disk-space preflight | FAIL | **PASS** | export/render refusal before work; no-space tests |
| Transactional export | Partial | **PASS** | unique targets, post-write archive verification, owned-temp cleanup |
| H.264 encoder substitution | libx264 hardcoded | **PASS** | auto selects `h264_mf` on LGPL build; real encode + probe |
| FFmpeg redistribution | FAIL / BLOCKED | **STILL BLOCKED** | LGPL shared candidate replaces libx264, but dependency sources/notices/legal review are incomplete |
| Clean-machine acceptance | BLOCKED | **NOT RUN** | no external Windows machine; bundle prepared |

See `docs/MILESTONE_H4_RELEASE_READINESS.md` for exact test results and hashes.

| Gate | Status | Evidence | Remaining action |
|---|---|---|---|
| Core one-video journey works in the package | PASS | package isolation run: import → transcribe → discover → render → QC; earlier H GUI journey | Repeat full GUI on clean VM |
| Packaged GUI acceptance on rebuilt UI | **FAIL** | three runs reached 112/2, 33/2 and 16/0 before interruption | Finish a clean run |
| Navigation understandable to a beginner | PASS | 7 primary sections + 1 advanced area; 176 Flutter tests | Watch first-time users |
| Advanced tools do not block core workflow | PASS | Advanced & Experimental banner and real pages; widget test | None for beta |
| FFmpeg redistribution compliant | **FAIL** | GPL-enabled build; no root notices/source offer | Add notices + source offer or replace build |
| Independent Windows VM acceptance | **BLOCKED** | no fresh VM available | Run the full package/GUI gate on a clean machine |
| Whisper model revision/checksum policy | **FAIL** | YuNet/Qwen verified; Whisper not pinned | Pin revisions/checksums or bundle variants |
| First-run guide shipped | PASS | Dashboard Start here card + User Guide “First run in one page” | Review wording with a first-time user |
| Workspace backup/export and recoverable deletion | **FAIL** | backup and permanent-delete guidance documented; no in-app export or recovery | Add export/recovery or keep the warning explicit |
| Screenshot acceptance proves NoClip | **FAIL** | topmost fix produced a valid NoClip capture, but a later capture was 160×28 and no full run completed | Finish a clean screenshot set |
| Packaging integrity | PASS | `verify_package.py` and rebuilt `VERSION.txt` | Re-run after final build |
| Engine suite | **FAIL** | 806 run, one autonomy temp-cleanup teardown error; isolated test passes | Make teardown deterministic before claiming a clean suite |

## B. Build and package

| Check | Status | Evidence |
|---|---|---|
| Clean release build | PASS | `tools/package.ps1 -Clean -Destination LATEST_APPLICATION` |
| Package EXE matches fresh build hash | PASS | `VERSION.txt` records both from the build |
| No developer Python/FFmpeg/PATH dependency | PASS | `verify_package.py` hostile-PATH checks |
| Bundled CPython/FFmpeg/models | PASS functionally | packaged engine and tools resolve inside package |
| Consolidated third-party notices | FAIL | no human-readable Python/FFmpeg notice bundle |
| Version metadata aligned | FAIL | product `0.1.0`; Windows resource fallback `1.0.0` |
| Installer/uninstaller/updater | FAIL | portable folder only; documented manual removal |

## C. Core product journey

| Journey stage | Status | Evidence |
|---|---|---|
| Launch + engine handshake | PASS | packaged GUI acceptance |
| Create project + import/probe | PASS | packaged workflow |
| Transcription (CPU) | PASS on this machine | real packaged run; CUDA BLOCKED by missing cuBLAS |
| Clip discovery + selection | PASS | packaged pipeline produced candidates |
| 9:16 render + QC | PASS | real packaged renders passed QC |
| Captions + audio | PASS at engine level | render E2E presets and measured −14 LUFS |
| Reframing | PASS on tested corpus | 35/35 on two_person + single_person; corpus limited |
| Editor/EDL | PASS at engine level | editor E2E; not re-driven in packaged GUI |
| Video Review + approval | PASS | rebuilt GUI reached approve/reject and restart before driver failure; H baseline completed the full flow |
| Export/open output | PASS | packaged “Open output folder” |
| Reopen and recover results | PASS | packaged restart found project/renders/decisions |
| Project delete | PASS | packaged delete removed owned files and warned |
| Backup/export whole workspace | FAIL | User Guide documents manual backup; delete is still permanent; no in-app export |

## D. Reliability and data safety

| Check | Status | Evidence |
|---|---|---|
| One heavy job at a time | PASS | queue design, E2E, packaged pipeline |
| Queue persists across engine restart | PASS | queue E2E kills engine; new process reloads |
| Interrupted encode recovery | PASS with limitation | restart from beginning; FFmpeg has no resume point |
| Pause/cancel/retry/reorder | PASS | queue E2E |
| Failed QC retained and reported | PASS | render E2E + packaged QC |
| Project isolation | PASS | per-project stores and queue fairness tests |
| Disk-space preflight | FAIL | no free-space guard |
| Recovery after app/engine crash | PASS | restart and state reload tests |
| Settings data-root change safety | PASS | helper says existing data is not moved |

## E. Security and privacy

| Check | Status | Evidence |
|---|---|---|
| Local-first processing | PASS | local models; no cloud AI |
| Network guard for research/fetch | PASS | `net_guard.py` tests |
| No secret in the package | PASS | user-supplied OAuth client; DPAPI vault |
| DPAPI-protected YouTube grant | PASS | service tests and docs |
| Safe path handling | PASS | `safe_join`, project id checks, workspace limits |
| No shell execution | PASS | argument-list subprocess wrapper |
| Privacy copy matches behaviour | PASS | Settings/README/User Guide corrected; rebuilt |
| Independent security review | NOT TESTED | no external audit (not required for controlled beta) |
| Accessibility/keyboard audit | NOT TESTED | no audit performed |

## F. Integrations

| Integration | Status | Evidence / handling |
|---|---|---|
| Wikipedia research | PASS (live, earlier H run) | packaged search + source retrieval |
| Exa research | BLOCKED | no API key; UI labels unavailable |
| YouTube OAuth | BLOCKED | no real client/grant/channel |
| YouTube upload | BLOCKED | localhost doubles only; do not claim live |
| YouTube Analytics | BLOCKED | no connected channel |
| Automatic posting | BLOCKED by design | safe default; server-enforced permission |

## G. Documentation and onboarding

| Check | Status | Evidence |
|---|---|---|
| README reflects current app | PASS | 7+1 navigation, current release status |
| User Guide reflects current app | PASS | packaged-vs-dev, 7+1 paths, advanced boundary |
| Architecture reflects current app | PASS | 7+1 navigation and advanced wrapper |
| Product audit reflects implementation | PASS | this follow-up audit |
| Feature matrix current | PASS | classification and evidence updated |
| Developer guide current | PASS | navigation, advanced boundary, packaging |
| First-run Start here card | PASS | Dashboard card, widget-tested |
| Durable first-run guide | PASS | User Guide “First run in one page” matches the card |
| Troubleshooting guide | PASS with gap | table exists; expand after clean VM |

## H. Exact beta exit conditions

All must be true before changing the decision to **READY FOR CONTROLLED
BETA**:

1. Fresh Windows VM (no Python/Flutter/FFmpeg on PATH) completes the core
   journey and packaged GUI acceptance.
2. FFmpeg redistribution is compliant: licence/notice bundle and GPL source
   offer, or a compatible replacement build.
3. Whisper model revisions/checksums are pinned, or supported variants are
   bundled.
4. The first-run card is shipped as/with a short guide and reviewed against the
   running app.
5. Workspace backup/export guidance exists, with recoverable deletion or an
   explicit export step. Backup guidance is written; the export/recovery step
   is still missing.
6. The packaged GUI screenshot harness passes on the clean VM and its images
   show NoClip.
7. Version metadata and manual removal/update instructions are aligned.

Public release additionally requires installer/uninstaller, an update policy,
independent security review, and live YouTube/Exa verification or explicit
removal from the public feature set.
