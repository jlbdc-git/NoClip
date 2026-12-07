# Build and create a self-contained NoClip Windows release package.
# Usage: powershell -ExecutionPolicy Bypass -File tools\package.ps1 [-Clean] [-SkipBuild]
param(
    [switch]$Clean,
    [switch]$SkipBuild,
    # Build into a separate folder so a known-good package can stay in place
    # until the new one has passed acceptance.
    [string]$Destination = "",
    # Point this at a redistributable FFmpeg bin directory (ffmpeg.exe,
    # ffprobe.exe and any required DLLs). Empty keeps the existing discovery.
    [string]$FfmpegBin = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Invoke-Checked([string]$Description, [scriptblock]$Command) {
    Write-Host "== $Description =="
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$Description failed with exit code $LASTEXITCODE" }
}

if (-not $SkipBuild) {
    if ($Clean) { Invoke-Checked "flutter clean" { flutter clean } }
    Invoke-Checked "flutter pub get" { flutter pub get }
    Invoke-Checked "flutter build windows --release" { flutter build windows --release }
}

$release = Join-Path $root "build\windows\x64\runner\Release"
$builtExe = Join-Path $release "NoClip.exe"
if (-not (Test-Path -LiteralPath $builtExe)) {
    throw "No freshly built NoClip.exe at $builtExe"
}

# The packaging source is a developer CPython 3.10 environment. Its packages are
# COPIED into the package; the shipped app never refers back to it.
$sourcePython = Join-Path $root "runtime\venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $sourcePython)) {
    # Accept a renamed/moved development environment so a packaging run does not
    # depend on one fixed folder name.
    $fallback = Get-ChildItem -LiteralPath (Join-Path $root "runtime") -Directory -Filter "venv*" -ErrorAction SilentlyContinue |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName "Scripts\python.exe") } |
        Select-Object -First 1
    if ($fallback) { $sourcePython = Join-Path $fallback.FullName "Scripts\python.exe" }
}
if (-not (Test-Path -LiteralPath $sourcePython)) {
    throw "The configured project Python runtime is missing: $sourcePython"
}
$pythonInfo = & $sourcePython -c "import sys; print(sys.version_info.major, sys.version_info.minor, sys.prefix)"
if ($LASTEXITCODE -ne 0 -or ($pythonInfo -join " ") -notmatch "^3 10 ") {
    throw "Expected the project CPython 3.10 environment; got: $pythonInfo"
}
$cfg = Join-Path (Split-Path -Parent $sourcePython) "..\pyvenv.cfg"
$pythonHome = (Get-Content -LiteralPath $cfg |
    Where-Object { $_ -match '^home\s*=\s*(.+)$' } |
    ForEach-Object { $Matches[1].Trim() } | Select-Object -First 1)
if (-not $pythonHome -or -not (Test-Path -LiteralPath $pythonHome)) {
    throw "Could not resolve the source CPython home from $cfg"
}

$ffmpegSource = Join-Path $HOME "scoop\apps\ffmpeg\current\bin"
if ($FfmpegBin) {
    $ffmpegSource = if ([System.IO.Path]::IsPathRooted($FfmpegBin)) {
        $FfmpegBin
    } else { Join-Path $root $FfmpegBin }
}
# Current Scoop packages expose only small shims through scoop\\shims.
# Resolve the actual installed package using the shim's embedded target path.
$shimPath = Join-Path $HOME "scoop\shims\ffmpeg.exe"
$installedFfmpeg = Join-Path $HOME "scoop\apps\ffmpeg\current\bin"
if (-not (Test-Path -LiteralPath (Join-Path $installedFfmpeg "ffmpeg.exe"))) {
    $installedFfmpeg = Join-Path $HOME "scoop\apps\ffmpeg\9.0.2\bin"
}
if (-not $FfmpegBin -and (Test-Path -LiteralPath (Join-Path $installedFfmpeg "ffmpeg.exe"))) { $ffmpegSource = $installedFfmpeg }
if (-not $FfmpegBin -and (Test-Path -LiteralPath $shimPath)) {
    $shimFile = Get-Item -LiteralPath $shimPath
    if ($shimFile.Length -lt 1048576) {
        $shimText = [System.Text.Encoding]::Unicode.GetString([System.IO.File]::ReadAllBytes($shimPath))
        $match = [regex]::Match($shimText, '(?i)([A-Z]:\\[^\x00\r\n]*?\\apps\\ffmpeg[^\x00\r\n]*?\\bin)')
        if ($match.Success) {
            $candidate = $match.Groups[1].Value.TrimEnd('\\')
            if (Test-Path -LiteralPath (Join-Path $candidate "ffmpeg.exe")) { $ffmpegSource = $candidate }
        }
    }
}
foreach ($tool in @("ffmpeg.exe", "ffprobe.exe")) {
    if (-not (Test-Path -LiteralPath (Join-Path $ffmpegSource $tool))) {
        throw "FFmpeg/ffprobe distribution not found at $ffmpegSource"
    }
}
Write-Host "FFMPEG_DISTRIBUTION=$ffmpegSource"
# Current Scoop packages use small shims in bin; follow the project's resolved
# shim target to capture the real distribution directory and its sibling DLLs.
$ffmpegResolved = (Get-Command (Join-Path $HOME "scoop\shims\ffmpeg.exe")).Source
$ffmpegShim = Get-Item -LiteralPath $ffmpegResolved
if (-not $FfmpegBin -and $ffmpegShim.Length -lt 1048576) {
    $ffmpegShimText = [System.Text.Encoding]::Unicode.GetString([System.IO.File]::ReadAllBytes($ffmpegResolved))
    $targetMatch = [regex]::Match($ffmpegShimText, '(?i)([A-Z]:\\\\[^\x00\r\n]+\\ffmpeg(?:-full)?\\[^\x00\r\n]+\\bin)')
    if ($targetMatch.Success) {
        $candidate = $targetMatch.Groups[1].Value -replace '\\\\', '\\'
        if (Test-Path -LiteralPath (Join-Path $candidate "ffmpeg.exe")) { $ffmpegSource = $candidate }
    }
}
foreach ($tool in @("ffmpeg.exe", "ffprobe.exe")) {
    if (-not (Test-Path -LiteralPath (Join-Path $ffmpegSource $tool))) {
        throw "FFmpeg/ffprobe distribution not found at $ffmpegSource"
    }
}
foreach ($tool in @("ffmpeg.exe", "ffprobe.exe")) {
    if (-not (Test-Path -LiteralPath (Join-Path $ffmpegSource $tool))) {
        throw "FFmpeg/ffprobe distribution not found at $ffmpegSource"
    }
}

# Remove the old release before copying files. Use cmd's native rmdir so large
# model/runtime directory trees are removed as a single filesystem operation.
$dest = if ($Destination) {
    if ([System.IO.Path]::IsPathRooted($Destination)) { $Destination }
    else { Join-Path $root $Destination }
} else {
    Join-Path $root "LATEST_APPLICATION"
}
if (Test-Path -LiteralPath $dest) {
    & "$env:ComSpec" /d /c "rmdir /s /q `"$dest`""
    if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $dest)) {
        throw "Could not remove the previous release directory: $dest"
    }
}
New-Item -ItemType Directory -Path $dest | Out-Null
Copy-Item (Join-Path $release "*") $dest -Recurse -Force
Copy-Item -LiteralPath (Join-Path $root "THIRD_PARTY_NOTICES.md") -Destination $dest -Force

# Current authoritative engine only, excluding caches and developer tests.
$engineDest = Join-Path $dest "engine"
New-Item -ItemType Directory -Force -Path $engineDest | Out-Null
foreach ($file in @("engine.py", "rpc.py", "requirements.txt", "requirements-llm.txt", "requirements-vision.txt")) {
    Copy-Item (Join-Path $root "engine\$file") $engineDest -Force
}
foreach ($directory in @("core", "services")) {
    Copy-Item (Join-Path $root "engine\$directory") $engineDest -Recurse -Force
}
Get-ChildItem -Path $engineDest -Recurse -Directory -Filter "__pycache__" |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# Copy a relocatable CPython runtime. A sibling copy of the configured 3.10
# base install preserves its standard-library layout without venv references.
$runtime = Join-Path $dest "runtime"
$pythonDest = Join-Path $runtime "python"
$sitePackages = Join-Path $pythonDest "Lib\site-packages"
$runtimeDlls = Join-Path $pythonDest "DLLs"
if (Test-Path -LiteralPath $pythonDest) {
    Remove-Item -LiteralPath $pythonDest -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $pythonDest | Out-Null
foreach ($item in @("libs", "python.exe", "python3.dll", "python310.dll", "pythonw.exe", "vcruntime140.dll", "vcruntime140_1.dll")) {
    $from = Join-Path $pythonHome $item
    if (-not (Test-Path -LiteralPath $from)) { throw "Required CPython runtime file is missing: $from" }
    Copy-Item -LiteralPath $from -Destination $pythonDest -Recurse -Force
}
foreach ($relativePath in @("Lib", "DLLs")) {
    $from = Join-Path $pythonHome $relativePath
    if (-not (Test-Path -LiteralPath $from)) { throw "Required CPython runtime directory is missing: $from" }
    if ($relativePath -eq "Lib") {
        & robocopy.exe $from (Join-Path $pythonDest "Lib") /E /XD (Join-Path $from "site-packages") /R:2 /W:1 /NFL /NDL /NJH /NJS /NP
    } else {
        & robocopy.exe $from (Join-Path $pythonDest "DLLs") /E /R:2 /W:1 /NFL /NDL /NJH /NJS /NP
    }
    if ($LASTEXITCODE -ge 8) { throw "Failed to copy CPython $relativePath (robocopy exit $LASTEXITCODE)" }
}
New-Item -ItemType Directory -Force -Path $sitePackages | Out-Null
New-Item -ItemType Directory -Force -Path $runtimeDlls | Out-Null

# Include installed extension packages from the configured venv. The base
# interpreter contributes only the CPython runtime and standard library.
$packageSources = @(
    (Join-Path (Split-Path -Parent (Split-Path -Parent $sourcePython)) "Lib\site-packages")
)
# The set of packages to copy is COMPUTED from the source environment's own
# metadata (roots -> transitive Requires-Dist), never hand-listed. Hand lists
# silently dropped huggingface_hub's HTTP stack and truststore, and the breakage
# only appeared when the packaged app tried to load a Whisper model.
$closureScript = Join-Path $root "tools\python_package_files.py"
$closureText = & $sourcePython $closureScript
if ($LASTEXITCODE -ne 0) { throw "Dependency closure resolution failed" }
$closure = $closureText | ConvertFrom-Json
if ($closure.missing.Count -gt 0) {
    throw "Required engine dependencies are missing from the source environment: $($closure.missing -join ', ')"
}
Write-Host ("Closure: {0} distributions, {1} top-level entries" -f `
    $closure.distributions.Count, $closure.top_level.Count)
$copied = 0
foreach ($entry in $closure.top_level) {
    $from = Join-Path $packageSources[0] $entry
    if (-not (Test-Path -LiteralPath $from)) { continue }
    Copy-Item -LiteralPath $from -Destination $sitePackages -Recurse -Force
    $copied++
}
Write-Host "Copied $copied package entries"

# Bootstrap .pth files point at their original install location; dropping them
# keeps the package relocatable and byte-identical on any machine.
Get-ChildItem -LiteralPath $sitePackages -Filter "*.pth" -File -ErrorAction SilentlyContinue |
    Remove-Item -Force

# Explicitly isolate Python: no registry, user site, system interpreter or PATH.
Set-Content -LiteralPath (Join-Path $pythonDest "python310._pth") -Encoding ASCII -Value @(
    ".", "Lib", "DLLs", "Lib\site-packages",
    "Lib\site-packages\win32", "Lib\site-packages\win32\lib",
    "Lib\site-packages\Pythonwin",
    "import site"
)

# FFmpeg distribution consists of the tool exes and same-folder DLL payload.
$ffmpegDest = Join-Path $runtime "bin"
New-Item -ItemType Directory -Force -Path $ffmpegDest | Out-Null
foreach ($tool in @("ffmpeg.exe", "ffprobe.exe")) {
    Copy-Item -LiteralPath (Join-Path $ffmpegSource $tool) -Destination $ffmpegDest -Force
}
Get-ChildItem -LiteralPath $ffmpegSource -Filter "*.dll" -File |
    Copy-Item -Destination $ffmpegDest -Force
$ffmpegLicense = Join-Path (Split-Path -Parent $ffmpegSource) "LICENSE.txt"
if (Test-Path -LiteralPath $ffmpegLicense) {
    Copy-Item -LiteralPath $ffmpegLicense -Destination (Join-Path $ffmpegDest "FFMPEG_LICENSE.txt") -Force
}
# This distribution is statically linked and should execute without a PATH
# lookup; add the package directory to the probe process PATH only for testing.


# Create a package-owned workspace; bundle the existing model snapshots and assets.
$workspace = Join-Path $dest "workspace"
$modelDest = Join-Path $workspace "models"
New-Item -ItemType Directory -Force -Path $modelDest | Out-Null
foreach ($directory in @("stt", "vision", "llm")) {
    $from = Join-Path $root "models\$directory"
    if (-not (Test-Path -LiteralPath $from)) { throw "Required model directory is missing: $from" }
    Copy-Item -LiteralPath $from -Destination $modelDest -Recurse -Force
}
New-Item -ItemType Directory -Force -Path (Join-Path $dest "settings") | Out-Null
$settings = [ordered]@{
    # No data_root: the packaged launcher passes NOCLIP_DATA_ROOT=<package>
    # workspace, so the copied package stays portable. An absolute build path
    # here would point a VM install back at the developer's disk.
    log_level = "INFO"; allow_gpu = $true
    python_path = ""; ffmpeg_path = ""; ffprobe_path = ""
    theme = "system"; stt_model = "small"; stt_language = ""
    gap_recovery = $true; clip_scorer = "heuristic"; h264_encoder = "auto"
}
$settings | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath (Join-Path $dest "settings\settings.json") -Encoding UTF8

# Confirm the new package carries the exact clip-pipeline modules from source.
foreach ($relative in @("engine.py", "rpc.py", "services\clips_service.py",
        "services\editorial_service.py", "services\render_service.py",
        "services\crop_planner.py", "services\vision_service.py")) {
    $source = Join-Path $root "engine\$relative"
    $packaged = Join-Path $engineDest $relative
    if (-not (Test-Path -LiteralPath $packaged)) { throw "Packaged engine file missing: $packaged" }
    if ((Get-FileHash $source -Algorithm SHA256).Hash -ne (Get-FileHash $packaged -Algorithm SHA256).Hash) {
        throw "Source/package engine file hash mismatch: $source"
    }
}
# The abandoned video-generation modules must never reappear in a release.
foreach ($stale in @("services\create_video_service.py", "services\story_service.py",
        "services\story_director.py", "services\visual_system.py", "write_service.py")) {
    if (Test-Path -LiteralPath (Join-Path $engineDest $stale)) {
        throw "Packaged engine still contains a removed video-generation module: $stale"
    }
}

$exe = Join-Path $dest "NoClip.exe"
$sourceExeHash = (Get-FileHash -LiteralPath $builtExe -Algorithm SHA256).Hash
$exeHash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
if ($sourceExeHash -ne $exeHash) { throw "Packaged EXE hash does not match fresh Flutter build" }

# A package built into a staging directory can inherit that directory's
# absolute workspace path from settings. Drop the key so the launcher's
# package-relative NOCLIP_DATA_ROOT/default rule decides the workspace.
foreach ($settingsPath in @((Join-Path $dest "settings\settings.json"),
        (Join-Path $dest "workspace\settings\settings.json"))) {
    if (Test-Path -LiteralPath $settingsPath) {
        $settingsText = Get-Content -LiteralPath $settingsPath -Raw
        $settings = $settingsText | ConvertFrom-Json
        $settings.PSObject.Properties.Remove("data_root")
        $settings | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $settingsPath -Encoding UTF8
    }
}
$date = Get-Date -Format "yyyy-MM-dd HH:mm:ss K"
# pubspec.yaml is the single source of truth. Deriving the release stamp here
# prevents VERSION.txt, the package manifest and the Windows resource version
# from drifting apart again.
$versionLine = Get-Content -LiteralPath (Join-Path $root "pubspec.yaml") |
    Where-Object { $_ -match '^version:\s*' } | Select-Object -First 1
if (-not $versionLine) { throw "pubspec.yaml has no version field" }
$appVersion = ($versionLine -replace '^version:\s*', '').Split('#')[0].Trim()
if ($appVersion -notmatch '^(\d+)\.(\d+)\.(\d+)(?:\+(\d+))?$') {
    throw "Unsupported application version in pubspec.yaml: $appVersion"
}
$winMajor = [int]$Matches[1]; $winMinor = [int]$Matches[2]
$winPatch = [int]$Matches[3]; $winBuild = if ($Matches[4]) { [int]$Matches[4] } else { 0 }
$fileVersion = "$winMajor,$winMinor,$winPatch,$winBuild"
$version = @"
Application: NoClip
Version: $appVersion
Windows file version: $fileVersion
Built: $date
Build type: Windows Release (flutter build windows --release)
Source root: $root
NoClip.exe SHA256: $exeHash
Fresh Flutter build executable: $builtExe
Fresh Flutter build executable SHA256: $sourceExeHash
Bundled CPython: .\runtime\python\python.exe (3.10.11; isolated package-local dependencies)
Bundled FFmpeg: .\runtime\bin\ffmpeg.exe
Bundled FFprobe: .\runtime\bin\ffprobe.exe
Bundled models: .\workspace\models\stt, .\workspace\models\vision, .\workspace\models\llm
Engine: .\engine; package workspace: .\workspace.
Release launcher does not resolve Python or FFmpeg from developer runtime/PATH.
"@
Set-Content -LiteralPath (Join-Path $dest "VERSION.txt") -Value $version -Encoding UTF8
$exeVersion = (Get-Item -LiteralPath $exe).VersionInfo
$releaseManifest = [ordered]@{
    application = "NoClip"
    version = $appVersion
    windows_file_version = $fileVersion
    executable_product_version = $exeVersion.ProductVersion
    built = $date
    build_type = "Windows Release (flutter build windows --release)"
    source_root = $root
    sha256 = @{ "NoClip.exe" = $exeHash }
    fresh_build_sha256 = $sourceExeHash
    bundled = @{
        python = "runtime/python/python.exe"
        ffmpeg = "runtime/bin/ffmpeg.exe"
        ffprobe = "runtime/bin/ffprobe.exe"
        models = @("workspace/models/stt", "workspace/models/vision", "workspace/models/llm")
    }
}
$releaseManifest | ConvertTo-Json -Depth 10 |
    Set-Content -LiteralPath (Join-Path $dest "release-manifest.json") -Encoding UTF8
Write-Host "Application version $appVersion (Windows $fileVersion); product version $($exeVersion.ProductVersion)"

# Fail the package build unless the isolated runtime imports the actual engine
# dependencies and both package-local media tools execute successfully.
$packagedPython = Join-Path $pythonDest "python.exe"
$probe = & $packagedPython -c "import sys; from pathlib import Path; import encodings, psutil, faster_whisper, ctranslate2, av, numpy, cv2, onnxruntime; root=Path(r'$dest').resolve(); assert Path(sys.executable).resolve().is_relative_to(root); assert all(Path(p).resolve().is_relative_to(root) for p in sys.path); print('PACKAGED_PYTHON_OK', sys.executable, sys.prefix); print('PACKAGED_IMPORTS_OK', faster_whisper.__file__, cv2.__file__)"
if ($LASTEXITCODE -ne 0) { throw "Isolated package Python import probe failed: $probe" }
foreach ($tool in @("ffmpeg", "ffprobe")) {
    $toolPath = Join-Path $ffmpegDest "$tool.exe"
    $env:PATH = "$ffmpegDest;$env:SystemRoot\System32;$env:SystemRoot"
    $toolLog = Join-Path $env:TEMP "noclip-$tool-version.txt"
    & $toolPath -version *> $toolLog
    $toolExit = $LASTEXITCODE
    $toolOutput = Get-Content -LiteralPath $toolLog -TotalCount 1
    Remove-Item -LiteralPath $toolLog -Force -ErrorAction SilentlyContinue
    if ($toolExit -ne 0 -or -not $toolOutput) { throw "Packaged $tool failed to run at $toolPath (exit $toolExit)" }
    Write-Host "PACKAGED_TOOL_OK $toolPath $toolOutput"
}
if (-not (Test-Path -LiteralPath (Join-Path $pythonDest "Lib\encodings\__init__.py"))) { throw "Python standard library is incomplete" }
if (-not (Test-Path -LiteralPath (Join-Path $workspace "models\stt\models--Systran--faster-whisper-small\snapshots"))) { throw "Bundled STT small model is missing" }

Write-Host "Packaged $dest"
Write-Host "Fresh Flutter executable SHA256 $sourceExeHash"
Write-Host "Packaged NoClip.exe SHA256 $exeHash"
Write-Host "Bundled CPython: $pythonDest"
Write-Host "Bundled FFmpeg tools: $ffmpegDest"
