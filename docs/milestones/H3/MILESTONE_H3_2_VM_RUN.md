# Milestone H.3.2 — Clean-VM Acceptance Run Record

Date: 2026-11-12
Status: **BLOCKED — NO CLEAN VM AVAILABLE; NO GATES EXECUTED**
Bundle: `build/h3_2_vm_bundle`
Package: H.2 `LATEST_APPLICATION`, unchanged

This is the execution record for the requested clean-Windows-VM acceptance run.
No clean VM was available, so the metadata, package-isolation, GUI and real UI
export gates were **not run**. No exit codes, screenshots or PASS results are
claimed.

Operator confirmation on 2026-11-12: **no VM** is provisioned or powered on.
The intended guest path is `C:\NoClipBetaAcceptance`, but it is not mounted and
no copy was attempted. The earlier selection of a running fresh snapshot was
not matched by the host probe or the operator's confirmation.

## 1. Environment probe

The host was checked before attempting the run:

| Probe | Result |
|---|---|
| Windows product | Windows 10 Home Single Language |
| Windows version | 2009 |
| OS build | 26300 |
| Physical memory | 25,577,005,056 bytes |
| Hypervisor present | True |
| `vmms` service | Not present |
| `vmcompute` service | Stopped / Manual |
| Hyper-V PowerShell module | Not available |
| `VBoxManage` | Not found |
| `vmrun` | Not found |
| QEMU | Not found |
| `WindowsSandbox.exe` | Not present |
| VM images/configs in workspace (`.vhdx`, `.vmdk`, `.vdi`, `.qcow2`, `.iso`, `.wsb`, `.vmx`, `.vbox`) | None found |
| Free disk at probe | Approximately 23 GB |
| H.3 VM requirement | 40 GB free |

The host is the developer desktop, not a clean machine. Windows 10 Home does not
provide Windows Sandbox or the Hyper-V management stack used by this procedure.
No VM was created, booted or modified.

## 2. Gate results

| Gate | Result | Evidence |
|---|---|---|
| Bundle preflight (host) | **PASS** | package hash, fresh-build match, clean workspace, hostile PATH |
| `verify_release_metadata.py` on clean VM | **NOT RUN** | no clean VM |
| `verify_package.py` on clean VM | **NOT RUN** | no clean VM |
| `verify_packaged_gui.py` on clean VM | **NOT RUN** | no clean VM |
| Real UI project export on clean VM | **NOT RUN** | no clean VM |
| Restart/persistence on clean VM | **NOT RUN** | no clean VM |

No gate exit files (`.e2e\vm\*.exit`) were produced. The only successful check
was the host preflight, which does not prove clean-machine acceptance.

## 3. Bundle integrity evidence

The prepared bundle remains intact:

- Package copy: 10,208 files, 2,807,011,085 bytes.
- Recursive comparison against `LATEST_APPLICATION`: exit 0, no differences.
- Package SHA-256: `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`.
- Fresh-build EXE SHA-256: same value.
- `BUNDLE_SHA256SUMS.txt`: all 14 entries verified.
- `BUNDLE_MANIFEST.json`: package, tool, script and key-file hashes verified.
- PowerShell scripts: syntax checks passed.
- Export verifier: valid synthetic archive exit 0; missing-render and malformed
  archives exit 1.

These are bundle-preparation checks, not clean-VM acceptance.

## 4. What is needed to execute the run

Provide a clean Windows 10/11 x64 VM with:

- 4 vCPU, 8 GB RAM, at least 40 GB free disk.
- A fresh local administrator account, signed in interactively.
- No Python, Flutter, Git, Visual Studio, FFmpeg, Scoop or Chocolatey.
- Network access only if the GUI gate's live-provider checks are in scope; the
  core local workflow is offline-capable.
- A path to copy `build/h3_2_vm_bundle` to, preferably
  `C:\NoClipBetaAcceptance`.

Then run, in the VM:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\run_acceptance.ps1
.\LATEST_APPLICATION\runtime\python\python.exe -u .\seed_export_project.py
.\verify_export.ps1 -ZipPath .\exports\<name>.noclip.zip
```

Retain `.e2e\vm\preflight.json`, `summary.json`, every gate `.log`/`.exit`,
the GUI screenshots, the export zip, its SHA-256, the export report, and the
manual restart observation.

## 5. Decision

**Clean-VM gate: BLOCKED / NOT RUN.** Controlled beta remains **NOT READY**.
No application or package acceptance claim is made. The H.2 package is
unchanged.
