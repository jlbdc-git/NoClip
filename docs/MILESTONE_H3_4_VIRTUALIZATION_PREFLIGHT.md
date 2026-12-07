# Milestone H.3.4 — Virtualization Compatibility Preflight

Date: 2026-11-13
Status: **BLOCKED — WINDOWS CONFIGURATION**
Scope: read-only host inspection; VirtualBox was not installed
Package: H.2 `LATEST_APPLICATION`, unchanged
Bundle: `D:\NoClip_VM\AcceptanceBundle`, unchanged

## 1. Bottom line

The CPU and firmware can support a Windows 10/11 x64 guest. The blocker is the
current Windows security configuration: **VBS and HVCI (Memory Integrity) are
running and own the hypervisor.** Oracle's VirtualBox 7.2 manual still instructs
users to disable Hyper-V, Virtual Machine Platform and Windows Hypervisor
Platform, and to reboot, before running VirtualBox. It also warns that Core
Isolation and Memory Integrity use Hyper-V even when Hyper-V is turned off.

| Question | Answer |
|---|---|
| CPU virtualization support | **Yes** — AMD Ryzen 7 7435HS with AMD-V |
| Firmware virtualization | **Enabled** — `VirtualizationFirmwareEnabled: True` |
| SLAT / NPT | **Present and in use** — required by the running VBS/HVCI |
| `VMMonitorModeExtensions` / SLAT WMI values | **False, but not evidence of missing hardware** — Windows hides these fields when a hypervisor is running |
| Windows virtualization conflict | **Yes** — VBS Status 2 (Running), HVCI running, HypervisorPresent True |
| VirtualBox 7.2.22 host compatibility | **Windows 11 x86_64 is supported**, but Oracle's manual requires the Hyper-V/VBS conflict to be removed |
| Reboot required? | **Yes, only to apply an approved Windows configuration change** — not performed |
| BIOS/UEFI change required? | **No evidence of one** — firmware virtualization is already enabled |
| Local VM provisioning feasible now? | **No, not safely/without changing security settings** |
| Clean-machine acceptance | **NOT RUN** — no VM exists |

**Conclusion: `BLOCKED — WINDOWS CONFIGURATION`.**

This is not a hardware or firmware block, and it is not a lack of evidence. It is
a deliberate security/configuration conflict that must be resolved by an
explicit decision before VirtualBox can be treated as supported.

## 2. Host facts

| Item | Actual value |
|---|---|
| Host | ASUS TUF Gaming A15 FA506NFR |
| CPU | AMD Ryzen 7 7435HS, 8 cores / 16 logical processors |
| CPU family/model/stepping | AMD64 Family 25 Model 68 Stepping 1 |
| RAM | 25,577,005,056 bytes (~23.8 GiB) |
| Host OS | **Windows 11 Home Single Language, version 10.0.26300, 64-bit** |
| BIOS | American Megatrends `FA506NFR.304`, dated 2025-01-08 |
| Secure Boot | Enabled |
| Hypervisor present | **True** |
| Disk D: | NTFS; 500,090,007,552 bytes total; **321,760,636,928 bytes free (~299.7 GiB)** |
| VirtualBox installed | **No** — no `VBoxManage`, no `VirtualBox` command, no Oracle registry key |

### OS record correction

The earlier H.3.3 record described the host as Windows 10 Home Single Language.
The operating-system query now returns **Windows 11 Home Single Language,
10.0.26300**. The H.3.3 statement is corrected here. This does not change the
VirtualBox host-support conclusion: VirtualBox 7.2 supports Windows 11 x86_64
hosts, and Windows 11 Home still does not provide the full Hyper-V management
role. The VBS/HVCI conflict is the material issue.

## 3. CPU and firmware virtualization

| Check | Result | Interpretation |
|---|---|---|
| CPU model | `AMD Ryzen 7 7435HS` | Exact model confirmed |
| Cores / threads | 8 / 16 | Meets the 4-vCPU target with headroom |
| AMD-V | **Yes** | AMD's product page lists AMD-V for this SKU |
| `VirtualizationFirmwareEnabled` | **True** | Firmware virtualization is enabled |
| `VMMonitorModeExtensions` | **False** | Suppressed/misreported while a hypervisor is active |
| `SecondLevelAddressTranslationExtensions` | **False** | Suppressed/misreported while a hypervisor is active |
| VBS status | **2 — Running** | The Windows hypervisor is active |
| Secure Boot | Enabled | Compatible with the current VBS configuration |

The Ryzen 7 7435HS is a Zen 3+ (Rembrandt-R) 8-core/16-thread mobile processor.
AMD's specification page lists **AMD-V** and Windows 10/11 64-bit support.

### Why the two WMI flags are false

This is the important diagnostic point:

- `systeminfo` reports: **“A hypervisor has been detected. Features required for
  Hyper-V will not be displayed.”** Microsoft documents that an existing
  Hyper-V/VBS host suppresses the Hyper-V requirements section.
- The Device Guard query confirms VBS is **running**, not merely configured:
  `VirtualizationBasedSecurityStatus: 2` and
  `SecurityServicesRunning: {2}` (Hypervisor Enforced Code Integrity / HVCI).
- Microsoft's VBS requirements state that VBS requires a 64-bit CPU with
  virtualization extensions (AMD-V) and SLAT (AMD RVI/NPT). Because VBS is
  running, those capabilities are present and in use; the false WMI capability
  values cannot be read as “the CPU lacks them.”
- `VirtualizationFirmwareEnabled: True` independently indicates that firmware
  virtualization is enabled.

Therefore the earlier H.3.3 statement that acceleration was “unconfirmed” is
replaced with a more precise finding: **the hardware/firmware capability is
present; the hypervisor has claimed it for VBS, which is why the generic
capability fields are unavailable.**

## 4. Windows virtualization and security state

| Signal | Actual value | Meaning |
|---|---|---|
| `Win32_ComputerSystem.HypervisorPresent` | **True** | A hypervisor is running |
| `Win32_DeviceGuard.VirtualizationBasedSecurityStatus` | **2** | VBS is running |
| `SecurityServicesConfigured` | `{2}` | HVCI configured |
| `SecurityServicesRunning` | `{2}` | HVCI running |
| `EnableVirtualizationBasedSecurity` | `1` | VBS enabled in registry |
| HVCI scenario `Enabled` | `1` | Memory Integrity enabled |
| `systeminfo` VBS status | **Running** | Confirms the CIM result |
| `systeminfo` VBS services | **Hypervisor enforced Code Integrity** | HVCI is active |
| `HvHost` service | **Running** | Hyper-V host service is active |
| `vmcompute` service | Stopped / Manual | No running container/WSL VM compute service |
| `vmms` service | **Not present** | No full Hyper-V management stack |
| `VirtualMachinePlatform` optional feature | **Enabled** (InstallState 1) | Hyper-V-based platform component is present |
| `HypervisorPlatform` optional feature | **Disabled** (InstallState 2) | Windows Hypervisor Platform is not enabled |
| Secure Boot | Enabled | Not itself a VirtualBox blocker |

The machine is therefore not a “Hyper-V-free” host. VBS/HVCI is using the
hypervisor even though the full Hyper-V role and Hyper-V Manager are absent.
`HypervisorPlatform` being disabled also means the Windows Hypervisor Platform
API is not currently available; enabling it would itself require an
administrator change and reboot.

## 5. Oracle VirtualBox 7.2.22 compatibility

### Supported host

Oracle's VirtualBox 7.2 installation documentation lists:

- Windows 11 with x86_64 processors
- Windows 10 with x86_64 processors
- Windows Server 2022/2025 with x86_64 processors

The host is Windows 11 Home x86_64, so the edition itself is not an unsupported
host category. VirtualBox 7.2.22 is the current maintenance release dated
2026-10-20.

### The Hyper-V/VBS conflict

Oracle's own VirtualBox 7.2 documentation is explicit:

> “Always disable Hyper-V when running VirtualBox.”

The documented workaround is to turn off **Hyper-V Platform**, **Virtual Machine
Platform** and **Windows Hypervisor Platform**, then reboot the host. It adds:

> “On newer Windows versions, the device security features Core Isolation and
> Memory Integrity use Hyper-V, even if you have turned it off.”

The same manual also warns generally:

> “Do not run other hypervisors together with Oracle VirtualBox.”

VirtualBox 7.2 does contain code paths and fixes for using **Windows Hyper-V as
the virtualization engine**, and its changelog mentions Hyper-V execution-engine
work. That is not the same as a support statement that 7.2.22 is ready to run
with VBS/HVCI active. The current manual still tells users to remove the
Hyper-V conflict, and the `HypervisorPlatform` feature needed for a
Windows-Hypervisor-Platform-backed path is disabled here.

Microsoft's own troubleshooting article likewise says third-party
virtualization applications such as VirtualBox cannot run alongside Hyper-V and
its dependent features; its workaround is to disable Hyper-V and the dependent
security features. This is a security trade-off, not a routine compatibility
switch.

### Compatibility conclusion

| Check | Result |
|---|---|
| Windows 11 x86_64 host category | **Supported by VirtualBox 7.2** |
| Windows 11 Home edition | **No specific VirtualBox exclusion found** |
| VirtualBox 7.2.22 installed | **No** |
| VBS/HVCI active | **Yes** |
| WHP enabled | **No** |
| Oracle-supported configuration with VBS/HVCI active | **Not established; manual says disable the conflict** |
| Safe to install and run the acceptance VM now | **No — BLOCKED by Windows security configuration** |

## 6. BIOS/UEFI and reboot requirements

### BIOS/UEFI

No BIOS change is indicated:

- `VirtualizationFirmwareEnabled` is **True**.
- VBS/HVCI is running, which requires AMD-V and SLAT.
- `systeminfo` says a hypervisor is already active.
- The firmware is ASUS `FA506NFR.304` (2025-01-08).

The OS cannot directly display the ASUS setup-screen “SVM Mode” value, but the
OS-visible evidence is sufficient to say firmware virtualization is enabled. A
BIOS change is **not** the next step. If a future post-change check still shows
virtualization disabled, then the ASUS firmware setting should be inspected;
that is not the current finding.

### Reboot

A reboot would be required to apply any of these changes:

- disabling Memory Integrity/Core Isolation/VBS/HVCI;
- disabling Virtual Machine Platform or Hyper-V-related features;
- enabling Windows Hypervisor Platform.

No reboot was performed. Installing VirtualBox may also require a reboot for its
drivers, but that is separate from the security-configuration reboot.

## 7. Feasibility against the requested VM

| Requirement | Feasibility |
|---|---|
| 4 virtual CPUs | **Yes** — 8 cores / 16 threads available |
| 8 GB guest RAM | **Yes** — 25.6 GB host RAM |
| 40–50 GB virtual disk on D: | **Yes** — ~299.7 GiB free on D: |
| VM storage at `D:\NoClip_VM\VirtualMachines` | **Path exists and is writable in principle; no VM created** |
| Acceptance bundle at `D:\NoClip_VM\AcceptanceBundle` | **Present and unchanged** |
| Windows 10/11 x64 guest | **Supported guest category** |
| Interactive desktop and shared folder | **Not tested — no VM** |
| Clean-machine acceptance | **NOT RUN** |

Resource-wise, the requested VM is comfortably feasible. Platform-wise, it is
not feasible under the current VBS/HVCI configuration without an approved
Windows change.

## 8. What was not changed

The following were **not** performed:

- VirtualBox was not installed.
- No Windows ISO was downloaded.
- No BIOS/UEFI setting was changed.
- No Hyper-V, VBS, HVCI, Memory Integrity, Core Isolation or optional feature
  was changed.
- No virtual disk or VM was created.
- `D:\NoClip_VM\AcceptanceBundle` was not modified.
- No reboot was performed.
- No administrator-level change was made.

All checks were read-only queries.

## 9. Exact next steps

### Option A — preserve host security (recommended)

Do not install VirtualBox on this host while VBS/HVCI is required. Use one of:

1. a separate clean physical Windows 10/11 x64 machine; or
2. a cloud/external VM with 4 vCPU, 8 GB RAM, 40–50 GB disk and an interactive
   desktop; or
3. an existing clean VM supplied for the acceptance run.

Then copy `D:\NoClip_VM\AcceptanceBundle` into the guest at
`C:\NoClipBetaAcceptance` and run the H.3.2 acceptance scripts. This avoids
weakening the host's security posture.

### Option B — approve local VirtualBox and the required Windows change

Only with explicit approval, the sequence would be:

1. Record the current VBS/HVCI state and obtain approval for the security
   impact.
2. Turn off Memory Integrity/Core Isolation and VBS/HVCI.
3. Disable Virtual Machine Platform and any Hyper-V/Hypervisor Platform
   features if present.
4. Reboot.
5. Verify with `systeminfo` that the Hyper-V requirements are displayed and
   show:
   - Virtualization Enabled In Firmware: **Yes**
   - VM Monitor Mode Extensions: **Yes**
   - Second Level Address Translation: **Yes**
   - no “hypervisor has been detected” suppression.
6. Install Oracle VirtualBox 7.2.22 with administrator approval.
7. Create the VM with 4 vCPU, 8 GB RAM, a 40–50 GB virtual disk on
   `D:\NoClip_VM\VirtualMachines`, and the shared folder at
   `C:\NoClipBetaAcceptance`.
8. Install Windows 10/11 x64 from approved official media, create a fresh
   account, and run the H.3.2 gates.

Step 2–4 materially reduce host security and are prohibited by the H.3.4
restrictions without explicit approval. They were not performed.

### Option C — attempt WHP coexistence

Enabling **Windows Hypervisor Platform** while keeping VBS/HVCI would require
administrator rights and a reboot, and Oracle's manual does not present this as
the supported configuration. It would be an experiment, not a readiness claim.
It should not be used to mark clean-machine acceptance ready. If attempted, it
must be separately approved and followed by an actual VM run.

## 10. Evidence collected

Read-only commands used:

```powershell
Get-CimInstance Win32_Processor |
  Select-Object Name,Manufacturer,Description,Family,Stepping,Revision,
    NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed,
    VirtualizationFirmwareEnabled,VMMonitorModeExtensions,
    SecondLevelAddressTranslationExtensions

Get-CimInstance Win32_BIOS |
  Select-Object Manufacturer,Name,Version,ReleaseDate,SMBIOSBIOSVersion

Get-CimInstance Win32_BaseBoard |
  Select-Object Manufacturer,Product,Version

Get-CimInstance -Namespace root\Microsoft\Windows\DeviceGuard `
  -ClassName Win32_DeviceGuard

Get-CimInstance Win32_OptionalFeature |
  Where-Object { $_.Name -match 'Hyper|VirtualMachine|Sandbox|Containers' } |
  Select-Object Name,InstallState

Get-Service HvHost,vmcompute,vmms

Get-CimInstance Win32_OperatingSystem |
  Select-Object Caption,Version,BuildNumber,OSArchitecture

Get-CimInstance Win32_ComputerSystem |
  Select-Object Manufacturer,Model,TotalPhysicalMemory,HypervisorPresent

Get-PSDrive D

systeminfo
```

Key output:

```text
Caption        : Microsoft Windows 11 Home Single Language
Version        : 10.0.26300
BuildNumber    : 26300
OSArchitecture : 64-bit

Name                                    : AMD Ryzen 7 7435HS
NumberOfCores                           : 8
NumberOfLogicalProcessors               : 16
VirtualizationFirmwareEnabled           : True
VMMonitorModeExtensions                 : False
SecondLevelAddressTranslationExtensions : False

VirtualizationBasedSecurityStatus        : 2
SecurityServicesConfigured               : {2}
SecurityServicesRunning                 : {2}

VirtualMachinePlatform                   : 1
HypervisorPlatform                       : 2

HvHost                                   : Running
vmcompute                                : Stopped
vmms                                     : not present

Hyper-V Requirements: A hypervisor has been detected. Features required for
Hyper-V will not be displayed.
```

## 11. Sources

- AMD — Ryzen 7 7435HS specifications (Zen 3+, 8C/16T, AMD-V, Windows 10/11
  64-bit):
  <https://www.amd.com/en/products/processors/laptop/ryzen/7000-series/amd-ryzen-7-7435hs.html>
- Microsoft — Hyper-V system requirements and the “hypervisor has been detected”
  explanation:
  <https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/host-hardware-requirements>
- Microsoft — VBS hardware requirements, including SLAT:
  <https://learn.microsoft.com/en-us/windows-hardware/design/device-experiences/oem-vbs>
- Microsoft — third-party virtualization applications and Hyper-V/dependent
  features:
  <https://learn.microsoft.com/en-us/troubleshoot/windows-client/application-management/virtualization-apps-not-work-with-hyper-v>
- Oracle VirtualBox 7.2 — Installing VirtualBox / supported Windows hosts:
  <https://www.virtualbox.org/manual/topics/installation.html>
- Oracle VirtualBox 7.2 — Troubleshooting, “Poor performance when using Oracle
  VirtualBox and Hyper-V on the same host”:
  <https://www.virtualbox.org/manual/topics/Troubleshooting.html>
- Oracle VirtualBox 7.2 — Known Limitations:
  <https://www.virtualbox.org/manual/topics/KnownIssues.html>
- Oracle VirtualBox 7.2 — Changelog (7.2.22 released 2026-10-20):
  <https://www.virtualbox.org/wiki/Changelog-7.2>

## 12. Final decision

| Decision item | Result |
|---|---|
| Hardware virtualization | **READY** |
| Firmware virtualization | **READY** |
| SLAT | **READY (in use by VBS)** |
| Windows configuration | **BLOCKED — VBS/HVCI active; VirtualBox manual requires Hyper-V/VBS conflict removed** |
| VirtualBox installation | **NOT PERFORMED** |
| VM creation | **NOT PERFORMED** |
| Guest acceptance | **NOT RUN** |
| Overall H.3.4 | **BLOCKED — WINDOWS CONFIGURATION** |

Do not install VirtualBox or claim local VM readiness until the Windows
security/configuration decision in §9 is explicitly approved and the required
reboot/verification is completed.
