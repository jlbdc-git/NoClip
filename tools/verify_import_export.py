#!/usr/bin/env python3
"""Exercise the packaged project export/import round trip.

Run with the package selected by NOCLIP_ACCEPTANCE_PACKAGE:
    python tools/verify_import_export.py --source test_assets/golden_test_video.mp4
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from verify_package import PackageEngine  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    source = Path(args.source).expanduser().resolve()
    package = Path(os.environ.get(
        "NOCLIP_ACCEPTANCE_PACKAGE", ROOT / "LATEST_APPLICATION_H4_RC1"
    )).resolve()
    if not source.is_file():
        print(f"FAIL: source missing: {source}")
        return 1
    if not (package / "NoClip.exe").is_file():
        print(f"FAIL: package missing: {package}")
        return 1

    workspace = package / "workspace"
    exports = Path(tempfile.mkdtemp(prefix="noclip-h4-export-"))
    client = PackageEngine(package, workspace)
    project_id = ""
    passed = 0
    failed = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal passed
        if ok:
            passed += 1
            print(f"  ok   {name}" + (f"  [{detail}]" if detail else ""))
        else:
            failed.append(name)
            print(f"  FAIL {name}" + (f"  [{detail}]" if detail else ""))

    try:
        project = client.call("projects.create", {"name": "H4 Import Export"})["result"]["project"]
        project_id = project["id"]
        media = client.call("media.import", {
            "project_id": project_id, "source_path": str(source), "copy": True,
        }, timeout=600)["result"]
        check("project source imported", bool((media.get("video") or {}).get("width")))

        exported = client.call("projects.export", {
            "id": project_id, "destination": str(exports),
        }, timeout=600)["result"]
        archive = Path(exported.get("path") or "")
        check("export archive written", archive.is_file(), str(archive))
        check("export contains files", int(exported.get("file_count") or 0) > 0,
              str(exported.get("file_count")))
        second = client.call("projects.export", {
            "id": project_id, "destination": str(exports),
        }, timeout=600)["result"]
        check("second export does not overwrite",
              Path(second["path"]).is_file() and second["path"] != exported["path"])

        client.call("projects.delete", {"id": project_id}, timeout=120)
        missing = client.call("projects.get", {"id": project_id})
        check("project deleted before restore", missing.get("ok") is False)
        restored = client.call("projects.import", {"path": str(archive)}, timeout=900)["result"]
        check("imported project id matches",
              (restored.get("project") or {}).get("id") == project_id,
              str((restored.get("project") or {}).get("id")))
        check("no publication history claimed for this project",
              restored.get("published_history_restored") is False)
        source_dir = workspace / "sources" / project_id
        check("imported source is back on disk",
              source_dir.is_dir() and any(source_dir.iterdir()), str(source_dir))

        collision = client.call("projects.import", {"path": str(archive)}, timeout=900)
        check("collision is refused",
              collision.get("ok") is False and
              (collision.get("error") or {}).get("code") == "PROJECT_EXISTS",
              json.dumps(collision.get("error") or {})[:200])

        corrupt = exports / "corrupt.noclip.zip"
        corrupt.write_bytes(b"not a zip")
        bad = client.call("projects.import", {"path": str(corrupt)}, timeout=120)
        check("corrupt archive is refused",
              bad.get("ok") is False and
              (bad.get("error") or {}).get("code") in
              ("IMPORT_CORRUPT", "IMPORT_INVALID"),
              json.dumps(bad.get("error") or {})[:200])
    finally:
        if project_id:
            try:
                client.call("projects.delete", {"id": project_id}, timeout=120)
            except Exception:
                pass
        client.stop()
        shutil.rmtree(exports, ignore_errors=True)
        if project_id:
            print(f"PROJECT_ID={project_id}")
    print(f"RESULT: {passed} passed, {len(failed)} failed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())