# Milestone H.3.5 — External Clean VM Acceptance Preparation

Date: 2026-11-13
Status: **PLAN COMPLETE — NO EXTERNAL ENVIRONMENT PROVISIONED; ACCEPTANCE NOT RUN**
Package: H.2 `LATEST_APPLICATION`, version `0.1.0+2`, unchanged
Bundle: `D:\NoClip_VM\AcceptanceBundle`, 2.7 GB, 10,222 files

This milestone prepares an external clean Windows test. It does not install
VirtualBox, change the host's VBS/HVCI settings, purchase a subscription, accept
a licence, or run the NoClip acceptance gates.

## 1. Summary

The host's security configuration stays untouched. The external environment
will be one of:

1. another clean physical Windows 10/11 x64 computer;
2. a cloud-hosted Windows 11 desktop; or
3. an existing externally supplied clean Windows VM.

The recommended first choice is **a clean physical Windows 11 x64 PC** if one is
available. It gives the closest clean-machine fidelity, needs no cloud rental or
Windows licence purchase, avoids uploading the 2.7 GB bundle, and does not touch
the host's VBS/HVCI configuration.

If no suitable physical PC is available, the recommended cloud option is
**Windows 365 Business 4 vCPU / 16 GB / 128 GB at $56 per user per month plus
tax**. It is a genuine Windows 11 Cloud PC, includes the Windows licence, needs
no other Microsoft licence, supports an interactive desktop, can be configured
with local administrator rights, and includes 40 GB of outbound data per month.
The official Business trial is only the 2 vCPU / 8 GB / 128 GB plan, so the
4 vCPU plan is a paid subscription.

Amazon WorkSpaces Personal is a viable second cloud option at approximately
**$78 per month** for the Windows Power bundle (4 vCPU / 16 GB) in US East
(AlwaysOn). It needs more setup (AWS account, directory, VPC), and file transfer
is disabled by default.

Azure Virtual Desktop is technically capable but is not recommended for a
one-off acceptance run because it requires an Azure subscription, Microsoft
Entra ID, and an eligible Windows/Microsoft 365 licence (or external per-user
access pricing). Its compute bill is consumption-based and not a fixed quote.

A Windows Server VM is **not a substitute** for Windows 10/11. It can run Win32
desktop applications and may be useful for a preliminary smoke test, but a
Windows Server result must not be recorded as clean Windows 10/11 acceptance.

The bundle is ready for transfer:

| Check | Result |
|---|---|
| Bundle size | 2.7 GB |
| File count | 10,222 |
| H.2 package SHA-256 | `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A` |
| Package file count | 10,208 |
| `BUNDLE_SHA256SUMS.txt` | **14/14 OK** on the host |
| `LATEST_APPLICATION\workspace\projects` | **Empty** (0 project directories) |
| `LATEST_APPLICATION\workspace\secrets` | **Empty** |
| `.env` / dedicated credential data files | **None found** by filename scan |
| Test assets | Only the two supplied test videos |
| Bundle modified in H.3.5 | **No** |

All acceptance gates remain **NOT RUN**.

## 2. Comparison of external testing options

Prices are in USD, exclude tax, and were checked on 2026-11-13. Cloud prices are
region-dependent and can change. "Verified" means the figure came from the
provider's current public page; "estimate" means it was not quoted exactly.

| Option | Supported Windows | CPU / RAM | Storage | Interactive desktop | Administrator access | Estimated cost | Windows licensing | File transfer | Suitability |
|---|---|---|---|---|---|---|---|---|---|
| **A1. Physical PC** (user-supplied) | Windows 10/11 x64, existing | 4 cores / 8 GB minimum | 50 GB free | Local console | Local administrator | **$0** if already owned; hardware purchase not authorised | Existing machine licence; no new licence if already licensed | USB 3.x external SSD/HDD, or trusted LAN | **Best fidelity** if the PC can be reset and kept clean |
| **A2. Windows 365 Business** | Windows 11 | 4 vCPU / 16 GB | 128 GB | Windows App or web client | Standard by default; **change to Local Administrator** in the portal | **$56/user/month + tax**, monthly auto-renew; no minimum; cancel anytime | **Included**; no other Microsoft licence required for Business | Web client Windows365 virtual drive, OneDrive, or configured drive redirection | **Best cloud option**; managed image, not a bare ISO install |
| **A2. Amazon WorkSpaces Personal** | Windows 11 | Power: 4 vCPU / 16 GB | 80 GB root + 50 GB user (selected at provisioning) | WorkSpaces client / web | **Local administrator by default** (can be disabled) | **$78/month + tax** for Power AlwaysOn in US East; AutoStop has a monthly fee + hourly usage | Windows licence-included bundle includes RDS SAL; BYOL has a 50-WorkSpace regional minimum | Client File Transfer; **disabled by default**, enable two-way upload/download | Good alternative, but more setup than Windows 365 |
| **A2. Azure Virtual Desktop** | Windows 11 Enterprise multi-session | 4 vCPU / 16 GB (`Standard_D4ds_v4` quickstart) | 127 GB premium OS disk in quickstart | Windows App / web | Local administrator on session host | **Consumption-based; no fixed quote.** Azure VM + storage + any access licence | Requires Microsoft 365 E3/E5/A3/A5/F3/Business Premium, Windows E3/E5, Windows VDA, or external per-user access pricing | RDP/Windows App drive redirection, OneDrive, or Azure storage | Capable but overkill for one test; identity/licensing setup is significant |
| **A2. Windows Server VM** (AWS EC2/Azure) | Windows Server 2022/2025 Desktop Experience | 4 vCPU / 8 GB | 50 GB | RDP | Local administrator | Hourly/monthly provider rate; not quoted here | Windows Server licence included or BYOL | RDP drive redirection / cloud storage | **Not equivalent to Windows 10/11**; preliminary smoke test only, never a PASS for this gate |
| **A3. Existing external VM** (user-supplied) | Windows 10/11 x64, clean snapshot | 4 vCPU / 8 GB minimum | 50 GB free | RDP or provider console | Per supplied environment | **$0 incremental** if already supplied; provider charges unknown | Provider/your responsibility; do not assume a licence | RDP drive redirection, clipboard, or HTTPS download | **Good** if genuinely clean and isolated; no host virtualisation change needed |

### Additional option considered: V2 Cloud

V2 Cloud advertises managed Windows 10/11 Pro desktops with a 7-day no-card
trial and 50 GB storage. Its public plans start at $35, $40, $60, $110 and $240
per user/month by workload tier, but the exact 4 CPU / 16 GB "Workaholic"-class
price is not published as a fixed monthly figure. Treat it as **quote-required**
and do not use it for a budgeted acceptance run without a written quote.
<https://www.v2cloud.com/pricing.md>

## 3. Verified provider information and pricing

### 3.1 Windows 365 Business — recommended cloud option

| Item | Verified information |
|---|---|
| Plan | Windows 365 Business 4 vCPU, 16 GB, 128 GB |
| Price | **$56.00 per user/month**, monthly subscription, auto-renews; price excludes tax |
| Minimum | No minimum number of licences; one user per Cloud PC |
| Cancellation | Cancel anytime in the Microsoft 365 admin center; data is deleted on cancellation |
| Trial | 30-day trial is the **2 vCPU / 8 GB / 128 GB** plan only; credit card required and it auto-converts unless cancelled |
| Other Microsoft licences | **None required for Windows 365 Business**; the Cloud PC licence includes the Windows desktop |
| Windows | Windows 11 by default; **Reset** can reinstall Windows 10 or 11 and wipes apps/data/settings |
| Interactive desktop | Windows App, web client, or supported Remote Desktop client |
| Administrator | New Cloud PCs default to **Standard User**; an admin can change the account type to **Local Administrator** in the portal/admin center; sign out and back in for it to take effect |
| File transfer | Web client upload/download through the `Windows365` virtual drive; OneDrive is preinstalled; drive redirection is disabled by default |
| Data allowance | 4 vCPU / 16 GB / 128 GB plan includes **40 GB outbound data per user/month** |
| Default apps | Microsoft 365 Apps for Enterprise, Teams, OneDrive, Edge; no Flutter/Python/FFmpeg development installs |
| Availability | Worldwide except China and embargoed countries |
| Clean-state caveat | This is a managed provider image, not a from-ISO bare install. It is clean of development tools but includes Office/Teams/OneDrive/Edge. |
| Session caveat | Business Cloud PCs hibernate after more than one hour of inactivity and resume on demand. Keep the test session active and prevent guest sleep during a long GUI run. |

**Why it fits NoClip:** 4 vCPU and 16 GB exceed the requirement; 128 GB exceeds
50 GB; it is a real Windows 11 desktop with local-admin capability; no Python,
Flutter, or FFmpeg development stack is present; the 2.7 GB bundle fits the
128 GB disk; and upload/download is supported.

### 3.2 Amazon WorkSpaces Personal — alternative

| Item | Verified information |
|---|---|
| Bundle | Power: 4 vCPU, 16 GB memory, Windows |
| Price | **$78.00/month** for a Power AlwaysOn WorkSpace in US East (N. Virginia), per the AWS pricing FAQ; excludes tax and public IPv4 charges |
| Other billing | AutoStop has a monthly access fee plus an hourly usage charge; no long-term commitment |
| Windows | Windows 11 bundles available; Windows licence-included bundles include an RDS Subscriber Access Licence |
| BYOL | Bring-your-own-licence Windows 10/11 requires a **minimum of 50 WorkSpaces per Region per month** for non-GPU bundles; not suitable for a one-off test |
| Administrator | Users are **local administrators by default**; the directory setting can disable this |
| File transfer | **Disabled by default**; enable two-way upload/download (or upload-only/download-only) in the WorkSpaces Group Policy |
| Setup | Requires an AWS account on a paid plan (credit card), a directory (Simple AD/AD Connector), and VPC/network configuration |
| Clean-state caveat | Provider-managed Windows image with AWS agents; not a bare ISO install |

WorkSpaces is reasonable if you already have AWS infrastructure. For a single
acceptance desktop, Windows 365 Business is simpler.

### 3.3 Azure Virtual Desktop — capable but not recommended for this run

- The official quickstart deploys a **Standard_D4ds_v4** session host: 4 vCPU,
  16 GiB RAM, Windows 11 Enterprise multi-session, 127 GiB premium OS disk, and
  full desktop access through Windows App. Deployment is about 20 minutes.
- AVD is **consumption-billed**: Azure VM, disk, networking and any access
  licence. There is no single fixed monthly price for this test.
- Windows 11/10 client desktops require an eligible Microsoft 365/Windows
  licence (E3/E5/A3/A5/F3/Business Premium, Windows E3/E5, or Windows VDA), or
  external per-user access pricing for external commercial purposes.
- It also requires an Azure subscription, Microsoft Entra ID, RBAC roles and
  identity assignment. That is disproportionate for one desktop.

### 3.4 Physical PC and existing VM

No provider price applies. Requirements are the same acceptance requirements:

- Windows 10/11 x64, fully updated.
- 4 physical cores/vCPU, 8 GB RAM, 50 GB free.
- A fresh local administrator account (for example `noclipbeta`) and an
  interactive desktop.
- No Python, Flutter, Git, Visual Studio, FFmpeg/FFprobe development installs,
  Scoop, Chocolatey, or inherited developer PATH entries.
- A clean workspace: no existing NoClip projects or user media.
- The ability to copy the bundle to `C:\NoClipBetaAcceptance` and keep the
  session unlocked for the GUI gate.

A physical PC can be reset/reinstalled and used with a USB SSD, which avoids
uploading the package. An existing VM must be supplied as a clean snapshot and
must not require changes to this host's VBS/HVCI or virtualisation settings.

## 4. Windows licensing considerations

| Option | Licensing position |
|---|---|
| Physical PC | Use the existing Windows 10/11 licence on that machine. No new licence is needed if it is already properly licensed. Do not transfer a licence without checking Microsoft terms. |
| Windows 365 Business | The per-user subscription includes the Windows Cloud PC; **no additional Microsoft licence is required** for Business. One licence per user/Cloud PC; sharing is not supported. |
| WorkSpaces licence-included | Includes the Windows desktop licence and the RDS SAL for the WorkSpace. Do **not** choose BYOL for a single test: BYOL has a 50-WorkSpace regional minimum for non-GPU bundles. |
| Azure Virtual Desktop | Not included in the Azure compute price. Requires an eligible Microsoft 365/Windows licence per user, or external per-user access pricing. Verify eligibility before deployment. |
| Existing external VM | The provider or supplier must confirm the Windows licence. Do not assume a VM image is properly licensed. |
| Windows Server VM | A Server licence is not a Windows 10/11 client licence. It cannot satisfy this acceptance gate. |

No licence terms were accepted, and no subscription was purchased, in this
milestone.

## 5. Recommended approach

### Primary: clean physical Windows 11 x64 PC

Choose this if a suitable machine is available.

**Why:** exact client OS, no recurring cloud fee, no 2.7 GB upload, no cloud
identity/tenant setup, no Windows licensing purchase, and the cleanest possible
"independent machine" evidence. A USB 3.x SSD is the simplest transfer method.

**What is needed:** permission to reset the PC or create a fresh local admin
account, 50 GB free, no development tools, and an unlocked interactive desktop.

### Secondary: Windows 365 Business 4 vCPU / 16 GB / 128 GB

Choose this if no physical PC is available.

**Why:** simplest managed Windows 11 cloud desktop; 4 vCPU/16 GB/128 GB exceeds
the requirement; Windows licence included; no other Microsoft licence; local
admin can be enabled; 40 GB outbound covers the test evidence; monthly
subscription can be cancelled.

**Actual estimated cost:** **$56.00 per user/month plus tax** (USD, US pricing,
checked 2026-11-13). The 4 vCPU plan has no free trial; the 30-day trial is the
2 vCPU/8 GB plan. Budget one month unless the subscription is cancelled sooner.

**What to watch:** the managed image is not a bare ISO install; Office/Teams/
OneDrive/Edge are present. That is acceptable for the "no development tools"
requirement, but record it as a managed-image limitation. Keep the session
active to avoid Business on-demand hibernation during the GUI run.

### Not recommended for this run

- **WorkSpaces:** valid, but the $78/month AlwaysOn Power bundle and AWS
  directory/VPC setup are more work than Windows 365 for one desktop. Use it
  only if AWS is already in place.
- **Azure Virtual Desktop:** overkill; licensing and identity setup dominate.
- **Windows Server:** not equivalent; do not use it for a PASS.
- **V2 Cloud:** quote-required for the 4 CPU/16 GB configuration; not enough
  verified pricing to recommend.

## 6. File transfer and integrity procedure

### 6.1 Pre-transfer verification on the host

Open PowerShell and run from the bundle root:

```powershell
Set-Location D:\NoClip_VM\AcceptanceBundle

Get-FileHash .\LATEST_APPLICATION\NoClip.exe -Algorithm SHA256
Get-FileHash .\build\windows\x64\runner\Release\NoClip.exe -Algorithm SHA256
(Get-ChildItem .\LATEST_APPLICATION\workspace\projects -Directory).Count
Get-Content .\BUNDLE_MANIFEST.json
```

Expected:

- Both EXE hashes equal
  `DDCE008DF0FBBD7450F2FA2C2303EBB24E7DB3908C8E6C696CA4E9EC28C83B7A`.
- The project count is `0`.
- The manifest reports version `0.1.0+2`, package file count `10208`, and a
  clean workspace.

Do not continue if either hash differs or the project count is not zero.

### 6.2 What may be transferred

Transfer **only** `D:\NoClip_VM\AcceptanceBundle`.

Do **not** transfer:

- the host user profile or Desktop/Documents folders;
- any real user videos, projects, exports, or application data;
- OAuth tokens, API keys, `.env` files, browser profiles, or credential stores;
- the development workspace or build caches outside the bundle.

The current bundle's transfer-safety check:

| Check | Result |
|---|---|
| `workspace\projects` | Empty |
| `workspace\secrets` | Empty |
| `settings.json` | Only non-secret preferences; no API-key fields |
| `.env` / `credentials.json` / `token.json` / `auth.json` | None found |
| Test media | The two supplied test videos only |

The `engine/services/research_secrets.py` and `secrets_service.py` files are
application source code, not exported credential stores. Do not add any local
configuration or secrets to the bundle before transfer.

### 6.3 Transfer methods

| Environment | Method | Notes |
|---|---|---|
| Physical PC | USB 3.x external SSD/HDD | Copy the entire `AcceptanceBundle` folder to `C:\NoClipBetaAcceptance`; eject safely. Preferred method. |
| Windows 365 | Web client upload to the `Windows365` virtual drive, or OneDrive | Move/copy from the virtual drive to `C:\NoClipBetaAcceptance`; do not run the tests from the virtual drive. 40 GB outbound allowance is enough for logs/screenshots; upload is inbound. |
| WorkSpaces | WorkSpaces client File Transfer | The directory admin must enable two-way upload/download first. Copy to `C:\NoClipBetaAcceptance`. |
| Existing VM | RDP drive redirection or HTTPS download | Use the client's redirected drive or a temporary HTTPS location; do not enable host virtualisation changes. |
| Any archive | 7-Zip or `tar`/ZIP outside the bundle | Verify the archive hash, extract into `C:\NoClipBetaAcceptance`, then verify the extracted files. Do not replace the original bundle. |

The target path must be **`C:\NoClipBetaAcceptance`** with no spaces. Do not run
from a USB stick, OneDrive folder, network share, or Windows365 virtual drive.

### 6.4 Post-copy verification inside the guest

Open PowerShell as the local administrator in `C:\NoClipBetaAcceptance`.

Verify the package hash and clean workspace:

```powershell
Set-Location C:\NoClipBetaAcceptance

Get-FileHash .\LATEST_APPLICATION\NoClip.exe -Algorithm SHA256
(Get-ChildItem .\LATEST_APPLICATION\workspace\projects -Directory).Count
```

Verify every entry in `BUNDLE_SHA256SUMS.txt`:

```powershell
$fail = 0
Get-Content .\BUNDLE_SHA256SUMS.txt | ForEach-Object {
    if ($_ -match '^([0-9A-Fa-f]{64})\s+(.+)$') {
        $expected = $matches[1].ToUpperInvariant()
        $relative = $matches[2].Trim()
        $actual = (Get-FileHash -LiteralPath (Join-Path $PWD $relative) `
            -Algorithm SHA256).Hash.ToUpperInvariant()
        if ($actual -ne $expected) {
            Write-Host "FAIL $relative"
            $script:fail++
        } else {
            Write-Host "OK   $relative"
        }
    }
}
if ($fail -ne 0) { throw "$fail checksum(s) failed" }
```

Then run the bundle's fail-closed preflight:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\run_acceptance.ps1 -PreflightOnly
```

`-PreflightOnly` verifies the package hash, fresh-build match, required files,
clean workspace, and hostile PATH without running the gates. Exit code `0` is
required before the full run. Record its output in `.e2e\vm\preflight.json` and
`.e2e\vm\summary.json`.

## 7. Acceptance test procedure

### 7.1 Record the guest identity first

```powershell
Get-CimInstance Win32_OperatingSystem |
    Select-Object Caption,Version,BuildNumber,OSArchitecture
Get-CimInstance Win32_Processor |
    Select-Object Name,NumberOfCores,NumberOfLogicalProcessors
Get-CimInstance Win32_ComputerSystem |
    Select-Object Manufacturer,Model,TotalPhysicalMemory
Get-PSDrive C
```

Record Windows version/build, architecture, CPU, RAM, free disk, computer name,
user name, and environment type (physical / Windows 365 / WorkSpaces / VM).

### 7.2 Verify the guest is clean of development tools

```powershell
where.exe python
where.exe flutter
where.exe ffmpeg
where.exe ffprobe
where.exe git
```

Each should return "INFO: Could not find files..." If any developer tool is
found, record **FAIL/BLOCKED** for the clean-environment gate and do not claim
acceptance. The runner itself also removes those tools from PATH and blocks on
leaks, but the guest should genuinely lack them.

### 7.3 Run the full acceptance gates

From `C:\NoClipBetaAcceptance` in an unlocked interactive PowerShell:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\run_acceptance.ps1
```

Do not use `-SkipGui`; the full run must execute:

1. `tools\verify_release_metadata.py`
2. `tools\verify_package.py --source test_assets\golden_test_video.mp4`
3. `tools\verify_packaged_gui.py`

The runner writes:

- `.e2e\vm\preflight.json`
- `.e2e\vm\summary.json`
- `.e2e\vm\<gate>.log`
- `.e2e\vm\<gate>.exit`
- `.e2e\packaged_gui\*.png`

Exit `0` means every executed gate returned `0`. Any `FAIL` or `BLOCKED` means
the acceptance run is not a PASS. Do not delete logs or retry over a dirty
workspace.

### 7.4 Seed and perform the real UI export

After the full gate run:

```powershell
.\LATEST_APPLICATION\runtime\python\python.exe -u .\seed_export_project.py
```

Wait for the reported `PROJECT_ID` and render path. Then:

1. Open `LATEST_APPLICATION\NoClip.exe`.
2. Go to **Projects & Videos → Projects**.
3. Press the **Export a restorable project backup** button.
4. Choose `C:\NoClipBetaAcceptance\exports` (create it if needed).
5. Record the actual `.noclip.zip` filename and take a screenshot.
6. Verify the archive with the actual filename:

```powershell
.\verify_export.ps1 -ZipPath .\exports\<actual-name>.noclip.zip
```

The verifier requires the export manifest, the project record, source media, a
render output for the same project ID, and no unrelated project entries. It
records the ZIP SHA-256 and entry list in `.e2e\vm\export.json`.

### 7.5 Restart and persistence

Close NoClip, reopen `LATEST_APPLICATION\NoClip.exe`, and confirm:

- the seeded project is still present;
- its approved render/output is still present;
- the project can be opened after restart.

Take a screenshot and record the observation. The automated export verifier does
not prove restart persistence by itself.

### 7.6 Evidence checklist

Retain:

- `.e2e\vm\preflight.json`, `summary.json`, every `<gate>.log` and `<gate>.exit`;
- `.e2e\packaged_gui\*.png`;
- `VERSION.txt`, `release-manifest.json`, `Get-FileHash` output;
- Windows build, computer name, user name, CPU/RAM/disk;
- the export `.noclip.zip`, its SHA-256, `.e2e\vm\export.json`, and entry list;
- restart screenshot/observation;
- any crash dialog, engine log tail, or workspace-cleanliness failure;
- a per-check PASS / FAIL / BLOCKED / NOT RUN table.

### 7.7 Current gate status

| Gate | Status | Reason |
|---|---|---|
| External environment selected/provisioned | **NOT RUN** | No external PC/VM/cloud desktop supplied |
| Guest Windows/architecture | **NOT RUN** | No guest |
| Guest CPU/RAM/disk | **NOT RUN** | No guest |
| Guest clean of development tools | **NOT RUN** | No guest |
| Bundle transfer | **NOT RUN** | No guest destination |
| Bundle checksums in guest | **NOT RUN** | No guest |
| Metadata gate | **NOT RUN** | No guest |
| Package-isolation gate | **NOT RUN** | No guest |
| Packaged GUI gate | **NOT RUN** | No guest |
| Real UI export | **NOT RUN** | No guest |
| Export verification | **NOT RUN** | No guest |
| Restart/persistence | **NOT RUN** | No guest |

No PASS is claimed.

## 8. Remaining blockers

### P0

1. **No external environment exists yet.** No physical PC, cloud desktop, or
   existing VM has been selected or provisioned.
2. **Payment/registration/identity approval is outstanding** for any cloud
   option. A Microsoft account/tenant and payment method are needed for Windows
   365; an AWS account/directory is needed for WorkSpaces; an Azure subscription
   and eligible licence are needed for AVD.
3. **The bundle has not been transferred.** All guest gates remain NOT RUN.

### P1

4. **Windows 365 fidelity:** managed Windows 11 image with Office/Teams/OneDrive/
   Edge, not a bare ISO install. Record this limitation.
5. **Windows 365 hibernation:** Business Cloud PCs hibernate after more than one
   hour of inactivity. Keep the session active and prevent guest sleep during a
   long GUI run.
6. **WorkSpaces setup:** AWS account, directory/VPC, file transfer disabled by
   default, and $78/month AlwaysOn price.
7. **Azure AVD licensing:** eligible Microsoft 365/Windows licence or external
   per-user access pricing; consumption-based cost.
8. **Windows Server is not equivalent** and cannot produce a clean Windows 10/11
   acceptance PASS.
9. **FFmpeg corresponding-source/legal review** remains a separate release
   blocker from H.3.1/H.3.2. It is not resolved by external VM testing.

## 9. Exact instructions for the next milestone

### Step 1 — choose the environment

Choose one and obtain explicit approval before spending or accepting terms:

- **A1:** a clean physical Windows 11 x64 PC;
- **A2:** Windows 365 Business 4 vCPU / 16 GB / 128 GB at **$56/month + tax**;
- **A2 alternate:** WorkSpaces Personal Power 4 vCPU / 16 GB at
  **$78/month + tax** in US East; or
- **A3:** an existing clean Windows 10/11 x64 VM supplied by you.

### Step 2 — prepare the guest

- Create/reset to a fresh Windows 11 x64 installation or clean provider image.
- Create a new local administrator account, for example `noclipbeta`.
- Sign in interactively; keep the session unlocked.
- Do not install Python, Flutter, Git, Visual Studio, FFmpeg, Scoop, Chocolatey,
  or any development dependency.
- Confirm `C:` has at least 50 GB free.
- For Windows 365, set the account type to **Local Administrator** before the
  test and sign out/in. For WorkSpaces, local admin is enabled by default but
  verify it.

### Step 3 — transfer and verify

Copy only `D:\NoClip_VM\AcceptanceBundle` to `C:\NoClipBetaAcceptance`, then run
the §6.4 checksum loop and `.\run_acceptance.ps1 -PreflightOnly`. Do not proceed
if the H.2 hash, fresh-build hash, file checksums, or clean-workspace check
fails.

### Step 4 — run the gates

Run §7 exactly:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\run_acceptance.ps1

.\LATEST_APPLICATION\runtime\python\python.exe -u .\seed_export_project.py

# after the real UI export:
.\verify_export.ps1 -ZipPath .\exports\<actual-name>.noclip.zip
```

Then restart NoClip and record persistence.

### Step 5 — report

Report each gate as **PASS**, **FAIL**, **BLOCKED**, or **NOT RUN**, with the
actual exit codes, logs, screenshots, export hash, and Windows/CPU/RAM/disk
details. Do not mark clean-machine acceptance complete until every gate actually
runs in the external environment.

## Sources

- Windows 365 Business plans and pricing (4 vCPU/16 GB/128 GB, $56/month):
  <https://www.microsoft.com/en-us/windows-365/business/compare-plans-pricing>
- Windows 365 FAQ (Business licensing, 40 GB outbound, availability, trial,
  hibernation):
  <https://www.microsoft.com/en-us/windows-365/faq>
- Windows 365 Business remote management (change account type to Local
  Administrator, Reset):
  <https://learn.microsoft.com/en-us/windows-365/business/remotely-manage-business-cloud-pcs>
- Windows 365 Business app installation and default apps:
  <https://learn.microsoft.com/en-us/windows-365/business/apps-install>
- Windows 365 file transfer through the Windows365 virtual drive:
  <https://learn.microsoft.com/en-us/windows-365/end-user-access-cloud-pc>
- Amazon WorkSpaces pricing (Windows licence-included, Power bundle):
  <https://aws.amazon.com/workspaces-family/workspaces/pricing>
- Amazon WorkSpaces bundle options (Power = 4 vCPU/16 GB):
  <https://docs.aws.amazon.com/workspaces/latest/adminguide/bundle-options.html>
- Amazon WorkSpaces administration guide (local administrator default; file
  transfer disabled by default):
  <https://docs.aws.amazon.com/workspaces/latest/adminguide/workspaces-ag.pdf>
- Amazon WorkSpaces FAQs (Power WorkSpace $78/month; BYOL minimum):
  <https://aws.amazon.com/workspaces-family/workspaces/faqs>
- Azure Virtual Desktop pricing:
  <https://azure.microsoft.com/en-us/pricing/details/virtual-desktop>
- Azure Virtual Desktop licensing:
  <https://learn.microsoft.com/en-us/azure/virtual-desktop/licensing>
- Azure Virtual Desktop quickstart (4 vCPU/16 GB Windows 11 multi-session):
  <https://learn.microsoft.com/en-us/azure/virtual-desktop/quickstart>
- V2 Cloud pricing (plans and 7-day trial; exact 4 CPU/16 GB quote required):
  <https://www.v2cloud.com/pricing.md>
- NoClip H.3.2 acceptance bundle instructions:
  `D:\NoClip_VM\AcceptanceBundle\README-VM.txt`
