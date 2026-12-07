"""Project export backups preserve the files a restore needs."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

from engine import EngineContext
from core.errors import EngineError


class ProjectExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = EngineContext(self.tmp.name)
        self.addCleanup(self.ctx.close)
        self.project = self.ctx.projects.create("Export me")

    def _file(self, relative: str, body: bytes = b"data") -> str:
        path = os.path.join(self.tmp.name, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(body)
        return path

    def test_backup_contains_project_media_renders_and_publication_history(self):
        project_id = self.project["id"]
        self._file(f"sources/{project_id}/source.mp4", b"source")
        self._file(f"output/{project_id}/render.mp4", b"render")
        self._file(f"cache/edit-{project_id}/edit.json", b"{}")
        self._file(f"published/{project_id}/publications.json",
                   json.dumps({"items": [{"id": "pub-1"}]}).encode())
        self._file(f"published/_archive/{project_id}-20261112.json",
                   b'{"items": []}')
        self._file("projects/unrelated/project.json", b"{}")

        result = self.ctx.projects.export(
            project_id, os.path.join(self.tmp.name, "backups"))
        self.assertEqual(result["file_count"], 6)
        self.assertTrue(os.path.isfile(result["path"]))
        with zipfile.ZipFile(result["path"]) as archive:
            names = set(archive.namelist())
            manifest = json.loads(
                archive.read("noclip-project-export.json").decode())
        self.assertEqual(manifest["project_id"], project_id)
        self.assertIn(f"projects/{project_id}/project.json", names)
        self.assertIn(f"sources/{project_id}/source.mp4", names)
        self.assertIn(f"output/{project_id}/render.mp4", names)
        self.assertIn(f"cache/edit-{project_id}/edit.json", names)
        self.assertIn(f"published/{project_id}/publications.json", names)
        self.assertIn(f"published/_archive/{project_id}-20261112.json", names)
        self.assertNotIn("projects/unrelated/project.json", names)

    def test_empty_destination_is_rejected(self):
        with self.assertRaises(Exception):
            self.ctx.projects.export(self.project["id"], "")

    def test_repeated_exports_do_not_overwrite_an_earlier_backup(self):
        destination = os.path.join(self.tmp.name, "backups")
        first = self.ctx.projects.export(self.project["id"], destination)
        with open(first["path"], "ab") as handle:
            handle.write(b"keep this archive")
        original_size = os.path.getsize(first["path"])

        second = self.ctx.projects.export(self.project["id"], destination)

        self.assertNotEqual(first["path"], second["path"])
        self.assertTrue(os.path.isfile(first["path"]))
        self.assertTrue(os.path.isfile(second["path"]))
        self.assertEqual(os.path.getsize(first["path"]), original_size)
        self.assertFalse(second["overwrote"])

    def test_export_refuses_when_the_destination_has_no_space(self):
        destination = os.path.join(self.tmp.name, "too-small")
        os.makedirs(destination)
        with mock.patch("core.fs.shutil.disk_usage") as usage:
            usage.return_value = mock.Mock(total=100, used=99, free=0)
            with self.assertRaises(EngineError) as caught:
                self.ctx.projects.export(self.project["id"], destination)
        self.assertEqual(caught.exception.code, "INSUFFICIENT_DISK_SPACE")
        self.assertEqual([name for name in os.listdir(destination)
                          if name.endswith(".zip")], [])

    def test_import_restores_media_publication_history_and_review_state(self):
        project_id = self.project["id"]
        self._file(f"sources/{project_id}/source.mp4", b"source")
        self._file(f"output/{project_id}/render.mp4", b"render")
        self._file(f"cache/edit-{project_id}/edit.json", b"{}")
        self._file(f"published/{project_id}/publications.json",
                   b'{"items": [{"id": "pub-1"}]}')
        self._file(f"published/_archive/{project_id}-20261112.json",
                   b'{"items": []}')
        exported = self.ctx.projects.export(
            project_id, os.path.join(self.tmp.name, "backups"))
        self.ctx.projects.delete(project_id)

        restored = self.ctx.projects.import_archive(exported["path"])

        self.assertEqual(restored["project"]["id"], project_id)
        self.assertTrue(restored["published_history_restored"])
        folder = self.ctx.projects.locate(project_id)["path"]
        self.assertTrue(os.path.isfile(os.path.join(folder, "project.json")))
        for relative in (f"sources/{project_id}/source.mp4",
                         f"output/{project_id}/render.mp4",
                         f"cache/edit-{project_id}/edit.json",
                         f"published/{project_id}/publications.json"):
            self.assertTrue(os.path.isfile(os.path.join(
                self.tmp.name, *relative.split("/"))), relative)
        self.assertTrue(any(
            name.startswith(f"{project_id}-")
            for name in os.listdir(os.path.join(
                self.tmp.name, "published", "_archive"))))

    def test_corrupt_archive_is_rejected_without_touching_projects(self):
        broken = os.path.join(self.tmp.name, "broken.noclip.zip")
        with open(broken, "wb") as handle:
            handle.write(b"this is not a zip")
        with self.assertRaises(EngineError) as caught:
            self.ctx.projects.import_archive(broken)
        self.assertEqual(caught.exception.code, "IMPORT_CORRUPT")
        self.assertEqual(len(self.ctx.projects.list_projects()), 1)

    def _archive(self, name: str, members: dict[str, bytes]) -> str:
        path = os.path.join(self.tmp.name, name)
        with zipfile.ZipFile(path, "w") as archive:
            for member, body in members.items():
                archive.writestr(member, body)
        return path

    def _valid_import_members(self, project_id: str) -> dict[str, bytes]:
        project = {
            "schema_version": 1,
            "id": project_id,
            "name": "Restored project",
            "status": "ready",
            "notes": "",
            "created_at": "2026-01-01T00:00:00.000000Z",
            "updated_at": "2026-01-01T00:00:00.000000Z",
        }
        manifest = {
            "schema_version": 1,
            "format": "noclip-project-export",
            "project_id": project_id,
            "project_name": project["name"],
        }
        return {
            "noclip-project-export.json": json.dumps(manifest).encode(),
            f"projects/{project_id}/project.json": json.dumps(project).encode(),
            f"sources/{project_id}/source.mp4": b"source",
        }

    def test_import_rejects_path_traversal(self):
        project_id = "p20260101000000-abcdef"
        members = self._valid_import_members(project_id)
        members[f"projects/{project_id}/../../escaped.txt"] = b"escape"
        archive = self._archive("traversal.zip", members)

        with self.assertRaises(EngineError) as caught:
            self.ctx.projects.import_archive(archive)

        self.assertEqual(caught.exception.code, "IMPORT_UNSAFE_PATH")
        self.assertFalse(os.path.exists(os.path.join(
            self.tmp.name, "projects", "escaped.txt")))

    def test_import_refuses_to_overwrite_an_existing_project(self):
        project_id = self.project["id"]
        exported = self.ctx.projects.export(
            project_id, os.path.join(self.tmp.name, "backups"))
        original = self.ctx.projects.get(project_id)

        with self.assertRaises(EngineError) as caught:
            self.ctx.projects.import_archive(exported["path"])

        self.assertEqual(caught.exception.code, "PROJECT_EXISTS")
        self.assertEqual(self.ctx.projects.get(project_id)["name"], original["name"])

    def test_incomplete_archive_is_rejected(self):
        project_id = "p20260101000000-abcdef"
        members = self._valid_import_members(project_id)
        members.pop(f"projects/{project_id}/project.json")
        archive = self._archive("incomplete.zip", members)
        with self.assertRaises(EngineError) as caught:
            self.ctx.projects.import_archive(archive)
        self.assertEqual(caught.exception.code, "IMPORT_INCOMPLETE")

    def test_failed_commit_rolls_back_new_folders(self):
        project_id = "p20260101000000-abcdef"
        members = self._valid_import_members(project_id)
        members[f"output/{project_id}/render.mp4"] = b"render"
        archive = self._archive("rollback.zip", members)
        real_replace = os.replace

        def fail_on_output(src, dst):
            if f"{os.sep}output{os.sep}" in str(dst):
                raise OSError("simulated commit failure")
            return real_replace(src, dst)

        with mock.patch("services.projects_service.os.replace",
                        side_effect=fail_on_output):
            with self.assertRaises(EngineError):
                self.ctx.projects.import_archive(archive)

        self.assertFalse(os.path.exists(os.path.join(
            self.ctx.projects.projects_dir, project_id)))
        self.assertFalse(os.path.exists(os.path.join(
            self.tmp.name, "sources", project_id)))

    def test_restart_recovery_removes_only_recorded_import_paths(self):
        project_id = "p20260101000000-abcdef"
        staging = os.path.join(
            self.tmp.name, ".noclip-import-recovery-test")
        os.makedirs(staging)
        owned = os.path.join(self.tmp.name, "sources", project_id)
        os.makedirs(owned)
        unrelated = os.path.join(self.tmp.name, "sources", "keep-me")
        os.makedirs(unrelated)
        journal = {
            "schema_version": 1,
            "project_id": project_id,
            "status": "committing",
            "entries": [{"src": f"sources/{project_id}",
                         "dest": f"sources/{project_id}",
                         "kind": "dir", "moved": True}],
        }
        with open(os.path.join(staging, "journal.json"), "w") as handle:
            json.dump(journal, handle)

        result = self.ctx.projects.recover_imports()

        self.assertEqual(len(result["recovered"]), 1)
        self.assertFalse(os.path.exists(owned))
        self.assertFalse(os.path.exists(staging))
        self.assertTrue(os.path.isdir(unrelated))


if __name__ == "__main__":
    unittest.main()
