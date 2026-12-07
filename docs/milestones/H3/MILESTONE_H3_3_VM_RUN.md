# Milestone H.3.3 — Clean Windows VM Provisioning on Disk D

Date: 2026-11-13
Status: **VM PROVISIONING BLOCKED — BUNDLE VERIFIED ON D; NO GUEST TESTS RUN**
Package: H.2 `LATEST_APPLICATION`, unchanged

This record separates what actually happened from what is prepared. No VM was
created, no guest Windows was installed, and no clean-machine acceptance test was
executed.

## 1. Host and storage inventory

| Item | Actual value |
|---|---|
| Host | ASUS TUF Gaming A15 FA506NFR |
| CPU | AMD Ryzen 7 7435HS, 8 cores / 16 logical processors |
| RAM | 25,577,005,056 bytes |
| Host OS | Windows 10 Home Single Language, version 2009, build 26300 |
| Hypervisor present | True (`systeminfo` reports a hypervisor is detected) |
| Virtualization firmware enabled | True |
| VM monitor mode extensions | False |
| Second-level address translation | False |
| Disk D: | NTFS, label `B`, 500,090,007,552 bytes total |
| Disk D: free before copy | 324,607,037,440 bytes |
| Disk D: free after copy | Approximately 300 GB |
| Disk D: location | `D:\NoClip_VM` |

Storage and host compute resources are sufficient for the target VM. The
virtualization software and guest media are not.

## 2. D: layout created

| Path | State |
|---|---|
| `D:\NoClip_VM\VirtualMachines` | Created; **empty** — no VM exists |
| `D:\NoClip_VM\AcceptanceBundle` | Contains verified H.3.2 bundle copy |
| `D:\NoClip_VM\Exports` | Created; empty |
| `D:\NoClip_VM\Evidence` | Contains `bundle_verification.txt` |
| `D:\NoClip_VM\Logs` | Contains copy and tree-diff logs |

Nothing was moved from C:. The original source project and H.2 package remain in
place and untouched.

## 3. Virtualization platform check

| Platform | Result |
|---|---|
| VirtualBox | **NOT INSTALLED** |
| VMware Workstation/Player | **NOT INSTALLED** |
| QEMU | **NOT INSTALLED** |
| Hyper-V `vmms` | **NOT PRESENT** |
| Hyper-V PowerShell module | **NOT AVAILABLE** |
| `vmcompute` | Stopped / Manual |
| Windows Sandbox | **NOT PRESENT** |
| Windows edition support | Windows 10 Home does not provide Hyper-V or Sandbox |
| Windows ISO under `D:` (three levels) | **NONE FOUND** |
| `winget` VirtualBox availability | Oracle VirtualBox `7.2.22` is available, not installed |

`systeminfo` reports that a hypervisor is present, but no usable VM management
stack is available. The CPU monitor-mode and SLAT flags are not exposed, so
hardware acceleration for a new VM is **unconfirmed** and must be tested after a
hypervisor is installed.

Installing VirtualBox would require an administrator/UAC approval, driver
installation and possibly a reboot. Downloading Windows installation media would
require a separate official Microsoft source and licensing decision. Neither
action was taken.

**VM provisioning: BLOCKED.** No VM configuration, disk, ISO or guest account was
created.

## 4. Acceptance bundle verification on D:

The existing H.3.2 bundle was copied, not regenerated:

`D:\NoClip_VM\AcceptanceBundle`

| Check | Result | Evidence |
|---|---|---|
| Recursive copy comparison against `build/h3_2_vm_bundle` | **PASS** | Exit 0; 10,222 files each |
| Manifest audit | **PASS** | `bundle_verification.txt` |
| `BUNDLE_SHA256SUMS.txt` | **PASS** | 14/14 entries OK |
| H.2 package SHA-256 | **PASS** | `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A` |
| Package file count | **PASS** | 10,208 |
| Package workspace clean | **PASS** | `workspace_projects_clean: True` |
| Unexpected modifications | **PASS** | Recursive diff found none |

The bundle on D: includes the unchanged H.2 package, acceptance tools, test videos,
fresh-build EXE, manifest, checksums, runner, export seed helper, export verifier
and VM instructions.

This verifies bundle integrity only. It is not guest acceptance.

## 5. VM and guest checks

No VM was created, so none of these could be performed:

| Required check | Result | Reason |
|---|---|---|
| Guest Windows version/architecture | **NOT RUN** | No guest |
| Guest lacks development tools | **NOT RUN** | No guest |
| Shared folder at `C:\NoClipBetaAcceptance` | **BLOCKED** | No VM to mount it |
| Bundle accessible in guest | **NOT RUN** | No guest |
| `verify_release_metadata.py` | **NOT RUN** | No guest |
| `verify_package.py` | **NOT RUN** | No guest |
| `verify_packaged_gui.py` | **NOT RUN** | No guest |
| Real UI project export | **NOT RUN** | No guest |
| Restart/persistence | **NOT RUN** | No guest |

No guest exit codes or screenshots exist. No test is reported as PASS merely
because its script or files are present.

## 6. Evidence

| Artifact | Location |
|---|---|
| Bundle verification output | `D:\NoClip_VM\Evidence\bundle_verification.txt` |
| Bundle copy log | `D:\NoClip_VM\Logs\bundle_copy.log` |
| Recursive tree diff | `D:\NoClip_VM\Logs\tree_diff.log` |
| Verified bundle | `D:\NoClip_VM\AcceptanceBundle` |
| VM storage (empty) | `D:\NoClip_VM\VirtualMachines` |
| Export target (empty) | `D:\NoClip_VM\Exports` |

No guest screenshots or export archives exist.

## 7. Remaining blockers

### P0

1. **No VM platform installed.** VirtualBox installation requires administrator
   approval; Hyper-V/Sandbox are unavailable on Windows 10 Home.
2. **No official Windows installation media.** No ISO was found on D:; media must
   come from an approved official source, with the licensing decision recorded.
3. **Clean-VM acceptance not executed.** All guest gates remain NOT RUN.

### P1

4. CPU acceleration is unconfirmed (`VMMonitorModeExtensions` and SLAT report
   false); verify virtualization performance after installing a hypervisor.
5. FFmpeg corresponding-source/legal review remains unresolved from H.3.1.
6. Live YouTube/Exa/CUDA claims remain outside the supported beta scope.

## 8. Decision

| Question | Answer |
|---|---|
| Did VM provisioning succeed? | **No — BLOCKED** |
| Where is the VM stored? | No VM; `D:\NoClip_VM\VirtualMachines` is empty |
| Was the acceptance bundle verified? | **Yes, on D:** |
| Which guest tests ran? | **None** |
| Which guest tests passed? | **None** |
| Which tests failed? | **None** |
| Which are blocked/not run? | All guest acceptance gates |
| Clean-machine acceptance passed? | **No — it did not run** |
| H.2 package changed? | **No** |

## 9. Next action

To proceed, obtain explicit approval for either:

1. **Install VirtualBox** (`Oracle.VirtualBox 7.2.22`) with administrator/UAC
   approval, then provide an official Windows 10/11 x64 ISO and accept the
   licensing terms; or
2. **Provide an existing clean Windows 10/11 VM** with 4 vCPU, 8 GB RAM, at least
   40 GB free disk, an unlocked interactive desktop and a writable shared folder
   mapped to `C:\NoClipBetaAcceptance`.

After the VM exists, copy `D:\NoClip_VM\AcceptanceBundle` to
`C:\NoClipBetaAcceptance` inside the guest and run the H.3.2 instructions. Do not
claim clean-VM acceptance until every gate actually executes there.
