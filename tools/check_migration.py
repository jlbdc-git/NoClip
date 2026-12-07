"""Dry-run the Milestone A2 migration against a copy of the real workspace.

Copies `projects/` and every `output/<project>/*.json` (metadata only, no
media) into a scratch workspace, then runs the review and asset migrations
twice. Prints a JSON report so the result can be compared with the live data.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "engine"))

from services.assets_service import AssetsService  # noqa: E402
from services.projects_service import ProjectsService  # noqa: E402
from services.review_service import ReviewService  # noqa: E402
from services.settings_service import SettingsService  # noqa: E402
from services.storage_service import StorageService  # noqa: E402


def count_records(path):
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    return data if isinstance(data, dict) else {}


def main() -> int:
    work = tempfile.mkdtemp(prefix="noclip-migration-")
    try:
        src_projects = os.path.join(ROOT, "projects")
        src_output = os.path.join(ROOT, "output")
        dst_projects = os.path.join(work, "projects")
        dst_output = os.path.join(work, "output")
        shutil.copytree(src_projects, dst_projects)
        os.makedirs(dst_output, exist_ok=True)
        for project in os.listdir(src_output):
            source_dir = os.path.join(src_output, project)
            if not os.path.isdir(source_dir):
                continue
            target_dir = os.path.join(dst_output, project)
            os.makedirs(target_dir, exist_ok=True)
            for name in os.listdir(source_dir):
                if name.endswith(".json"):
                    shutil.copy2(os.path.join(source_dir, name),
                                 os.path.join(target_dir, name))

        legacy_path = os.path.join(dst_projects, "hub_reviews.json")
        legacy = count_records(legacy_path) if os.path.isfile(legacy_path) else {}
        settings = SettingsService(work)
        settings.update({"data_root": work})
        storage = StorageService(settings)
        storage.ensure_structure()
        projects = ProjectsService(storage)
        reviews = ReviewService(storage, projects)
        first = reviews.migrate_all()
        second = reviews.migrate_all()
        assets = AssetsService(storage, projects)
        asset_first = assets.migrate_all()
        asset_second = assets.migrate_all()

        canonical = 0
        decisions = 0
        for entry in os.listdir(dst_projects):
            path = os.path.join(dst_projects, entry, "reviews.json")
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as handle:
                    document = json.load(handle)
                canonical += len(document.get("items") or {})
        for entry in legacy.values():
            if entry.get("status") in ("approved", "rejected", "sent_back",
                                       "ready_review"):
                decisions += 1
        migrated_status = {}
        for entry in os.listdir(dst_projects):
            path = os.path.join(dst_projects, entry, "reviews.json")
            if not os.path.isfile(path):
                continue
            with open(path, "r", encoding="utf-8") as handle:
                document = json.load(handle)
            for record in (document.get("items") or {}).values():
                if record.get("migrated"):
                    status = record.get("status")
                    migrated_status[status] = migrated_status.get(status, 0) + 1

        report = {
            "legacy_decisions": decisions,
            "legacy_file_present_after": os.path.isfile(legacy_path),
            "archived_legacy_present": os.path.isfile(
                os.path.join(dst_projects, "hub_reviews.migrated.json")),
            "canonical_items_first": canonical,
            "first_run": first,
            "second_run_hub_migrated": second.get("hub_migrated"),
            "orphans_present": os.path.isfile(
                os.path.join(dst_projects, "review_orphans.json")),
            "migrated_statuses": migrated_status,
            "assets_first": asset_first,
            "assets_second": asset_second,
        }
        print(json.dumps(report, indent=2))
        ok = (report["second_run_hub_migrated"] == 0
              and canonical >= decisions
              and asset_second["assets"] == asset_first["assets"])
        print("MIGRATION_DRY_RUN:", "PASS" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
