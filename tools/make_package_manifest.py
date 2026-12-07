#!/usr/bin/env python3
"""Generate PACKAGE_SHA256SUMS.txt and PACKAGE_MANIFEST.json for a package.

    python tools/make_package_manifest.py LATEST_APPLICATION_H5_RC1

The two generated files are excluded from their own checksum list. The manifest
records the executable hash, package size/count and whether the workspace is
free of developer project data.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GENERATED = {"PACKAGE_MANIFEST.json", "PACKAGE_SHA256SUMS.txt"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def main() -> int:
    if len(sys.argv) > 1:
        package = Path(sys.argv[1])
        if not package.is_absolute():
            package = ROOT / package
    else:
        package = Path(os.environ.get("NOCLIP_ACCEPTANCE_PACKAGE",
                                      ROOT / "LATEST_APPLICATION"))
    package = package.resolve()
    exe = package / "NoClip.exe"
    if not exe.is_file():
        print(f"missing executable: {exe}")
        return 2
    pubspec = (ROOT / "pubspec.yaml").read_text(encoding="utf-8")
    version = re.search(r"(?m)^version:\s*([^\s#]+)", pubspec).group(1)
    build = int(version.split("+", 1)[1]) if "+" in version else 0

    rows: list[str] = []
    total_bytes = 0
    total_files = 0
    for dirpath, _, filenames in os.walk(package):
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            total_files += 1
            total_bytes += path.stat().st_size
            if path.parent == package and filename in GENERATED:
                continue
            relative = path.relative_to(package).as_posix()
            rows.append(f"{sha256(path)}  {relative}")
    (package / "PACKAGE_SHA256SUMS.txt").write_text(
        "\n".join(rows) + "\n", encoding="utf-8", newline="\n")

    settings = json.loads((package / "settings" / "settings.json").read_text(
        encoding="utf-8-sig"))
    workspaces = package / "workspace" / "projects"
    projects = sorted(p.name for p in workspaces.iterdir()) if workspaces.is_dir() else []
    manifest = {
        "application": "NoClip",
        "version": version,
        "build_number": build,
        "package_folder": package.name,
        "no_clip_exe_sha256": sha256(exe),
        "hashed_file_count": len(rows),
        "total_files": total_files,
        "total_bytes_hashed": total_bytes,
        "checksums": "PACKAGE_SHA256SUMS.txt",
        "workspace_projects_clean": not projects,
        "data_root_setting": "omitted" if "data_root" not in settings else "present",
        "ffmpeg": {
            "version": "n9.0.2-57-gd838f9f9ae-20261112",
            "license": "LGPL v3 (provider LICENSE.txt)",
            "encoder_policy": "auto -> h264_mf on this build",
            "redistribution_cleared": False,
        },
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    (package / "PACKAGE_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"hashed {len(rows)} files ({total_files} total), {total_bytes} bytes")
    print(f"wrote {package / 'PACKAGE_MANIFEST.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
