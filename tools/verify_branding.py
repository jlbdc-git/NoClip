#!/usr/bin/env python3
"""Verify the NoClip brand is actually present in the packaged Windows app.

Checks the generated asset dimensions/alpha, every required ICO size, the
Flutter asset bundle inside the package, and the executable's Windows version
metadata. It also extracts the executable's associated icon so a human can
inspect what Explorer/taskbar will show.

    python tools/verify_branding.py
    NOCLIP_ACCEPTANCE_PACKAGE=LATEST_APPLICATION_H5_RC2 python tools/verify_branding.py
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = Path(os.environ.get("NOCLIP_ACCEPTANCE_PACKAGE",
                              ROOT / "LATEST_APPLICATION_H5_RC2")).resolve()
OUT = ROOT / ".e2e" / "h6"
REQUIRED_ICO = {16, 24, 32, 48, 64, 128, 256}
results: list[dict] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append({"ok": bool(ok), "label": label, "detail": detail})
    print(("PASS " if ok else "FAIL ") + label + (f" — {detail}" if detail else ""))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _pubspec_version() -> str:
    """The application version, read from pubspec.yaml so a bump is one edit."""
    import re

    with open(ROOT / "pubspec.yaml", "r", encoding="utf-8") as handle:
        for line in handle:
            match = re.match(r"^version:\s*([^\s#]+)", line)
            if match:
                return match.group(1)
    return ""


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    brand = ROOT / "assets" / "branding"
    expected = {
        "noclip_icon.png": (1024, 1024),
        "noclip_logo_dark.png": None,
        "noclip_logo_light.png": None,
        "noclip_splash.png": (1280, 720),
    }
    for name, size in expected.items():
        path = brand / name
        check(path.is_file(), f"brand asset {name} exists", str(path))
        if not path.is_file():
            continue
        with Image.open(path) as image:
            if size:
                check(image.size == size, f"{name} dimensions", str(image.size))
            if name.startswith("noclip_icon") or "logo" in name:
                alpha = image.convert("RGBA").getchannel("A")
                check(alpha.getextrema()[0] == 0, f"{name} transparent background")
            if name.startswith("noclip_logo"):
                rgba = image.convert("RGBA")
                mask = rgba.getchannel("A").point(lambda value: 255 if value > 16 else 0)
                box = mask.getbbox()
                check(box is not None, f"{name} has visible pixels", str(box))

    ico = ROOT / "windows" / "runner" / "resources" / "app_icon.ico"
    check(ico.is_file(), "Windows ICO exists", str(ico))
    if ico.is_file():
        with Image.open(ico) as icon:
            sizes = {int(size[0]) for size in icon.ico.sizes()} if hasattr(icon, "ico") else set()
            check(REQUIRED_ICO.issubset(sizes),
                  "Windows ICO contains 16–256 px frames", str(sorted(sizes)))

    exe = PACKAGE / "NoClip.exe"
    check(exe.is_file(), "packaged NoClip.exe exists", str(exe))
    if not exe.is_file():
        return finish()

    script = (
        "$v=(Get-Item -LiteralPath '" + str(exe) + "').VersionInfo; "
        "[pscustomobject]@{ProductName=$v.ProductName;FileDescription=$v.FileDescription;"
        "OriginalFilename=$v.OriginalFilename;FileVersion=$v.FileVersion;"
        "ProductVersion=$v.ProductVersion;CompanyName=$v.CompanyName}|ConvertTo-Json"
    )
    raw = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                         capture_output=True, text=True, check=True).stdout
    version = json.loads(raw)
    check(version.get("ProductName") == "NoClip", "EXE ProductName is NoClip",
          str(version.get("ProductName")))
    check(version.get("FileDescription") == "NoClip", "EXE FileDescription is NoClip",
          str(version.get("FileDescription")))
    check(version.get("OriginalFilename") == "NoClip.exe",
          "EXE OriginalFilename is NoClip.exe", str(version.get("OriginalFilename")))
    check("Flutter" not in json.dumps(version),
          "EXE Windows metadata contains no Flutter identity", json.dumps(version))
    expected_version = _pubspec_version()
    check(version.get("FileVersion") == expected_version,
          f"EXE file version is {expected_version}", str(version.get("FileVersion")))

    # The Flutter asset bundle must carry the same bytes that the UI loads.
    asset_root = PACKAGE / "data" / "flutter_assets" / "assets" / "branding"
    for name in expected:
        packaged = asset_root / name
        check(packaged.is_file() and sha256(packaged) == sha256(brand / name),
              f"packaged asset matches source: {name}",
              str(packaged))

    extracted = OUT / "exe_icon.png"
    icon_script = (
        "Add-Type -AssemblyName System.Drawing; "
        "$i=[System.Drawing.Icon]::ExtractAssociatedIcon('" + str(exe) + "'); "
        "$i.ToBitmap().Save('" + str(extracted) + "',[System.Drawing.Imaging.ImageFormat]::Png)"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", icon_script],
                   capture_output=True, text=True, check=True)
    check(extracted.is_file() and extracted.stat().st_size > 500,
          "executable exposes an embedded icon", str(extracted))
    if extracted.is_file():
        with Image.open(extracted).convert("RGBA") as actual:
            check(actual.getbbox() is not None, "extracted EXE icon is not blank",
                  str(actual.size))
            # The embedded 32px frame should match our generated 32px frame.
            reference = Image.open(brand / "noclip_icon_32.png").convert("RGBA")
            actual = actual.resize(reference.size)
            diff = ImageStat.Stat(ImageChops.difference(actual, reference)).mean
            mean = sum(diff) / len(diff)
            check(mean < 40, "embedded EXE icon matches NoClip art",
                  f"mean channel difference {mean:.2f}")

    return finish()


def finish() -> int:
    failed = [row for row in results if not row["ok"]]
    (OUT / "branding_verification.json").write_text(
        json.dumps({"package": str(PACKAGE), "checks": results,
                    "passed": len(results) - len(failed),
                    "failed": len(failed)}, indent=2), encoding="utf-8")
    print(f"\n{len(results) - len(failed)}/{len(results)} branding checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
