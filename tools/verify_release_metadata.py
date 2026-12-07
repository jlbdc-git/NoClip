#!/usr/bin/env python3
"""Verify that a package's version and hash metadata agree with its artifacts."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE = os.path.abspath(os.environ.get(
    "NOCLIP_ACCEPTANCE_PACKAGE", os.path.join(ROOT, "LATEST_APPLICATION")))


def fail(message: str) -> None:
    print(f"FAIL: {message}")
    raise SystemExit(1)


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def main() -> int:
    pubspec = os.path.join(ROOT, "pubspec.yaml")
    with open(pubspec, "r", encoding="utf-8") as handle:
        match = re.search(r"(?m)^version:\s*([^\s#]+)", handle.read())
    if not match:
        fail("pubspec.yaml has no version")
    app_version = match.group(1)
    numeric = app_version.split("+", 1)[0]
    build = app_version.split("+", 1)[1] if "+" in app_version else "0"
    parts = numeric.split(".")
    while len(parts) < 3:
        parts.append("0")
    expected_file_version = ",".join(parts[:3] + [build])

    exe = os.path.join(PACKAGE, "NoClip.exe")
    version_path = os.path.join(PACKAGE, "VERSION.txt")
    manifest_path = os.path.join(PACKAGE, "release-manifest.json")
    for path in (exe, version_path, manifest_path):
        if not os.path.isfile(path):
            fail(f"missing package metadata/artifact: {path}")

    text = open(version_path, "r", encoding="utf-8-sig").read()
    version_match = re.search(r"(?m)^Version:\s*(.+?)\s*$", text)
    file_match = re.search(r"(?m)^Windows file version:\s*(.+?)\s*$", text)
    hash_match = re.search(r"(?m)^NoClip\.exe SHA256:\s*([0-9A-Fa-f]+)\s*$", text)
    if not version_match or version_match.group(1).strip() != app_version:
        fail(f"VERSION.txt version does not match pubspec {app_version}")
    if not file_match or file_match.group(1).strip() != expected_file_version:
        fail(f"VERSION.txt Windows file version is not {expected_file_version}")
    actual_hash = sha256(exe)
    if not hash_match or hash_match.group(1).upper() != actual_hash:
        fail("VERSION.txt SHA256 does not match the packaged executable")

    manifest = json.load(open(manifest_path, "r", encoding="utf-8-sig"))
    if manifest.get("version") != app_version:
        fail("release-manifest.json version does not match pubspec")
    if manifest.get("windows_file_version") != expected_file_version:
        fail("release-manifest.json Windows version does not match pubspec")
    if manifest.get("executable_product_version") != app_version:
        fail("release-manifest.json executable product version does not match")
    if str(manifest.get("sha256", {}).get("NoClip.exe", "")).upper() != actual_hash:
        fail("release-manifest.json SHA256 does not match the packaged executable")

    print(f"PASS application version: {app_version}")
    print(f"PASS Windows file version: {expected_file_version}")
    print(f"PASS NoClip.exe SHA256: {actual_hash}")
    print(f"PASS package: {PACKAGE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
