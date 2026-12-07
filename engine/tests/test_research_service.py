"""Milestone A2: project topics / research data model.

No research engine and no generated content: these tests pin the persistence,
validation and ownership of the records the future Internet Research milestone
will fill.
"""
import json
import os
import tempfile
import unittest

from core.errors import InvalidParamsError, NotFoundError
from services.projects_service import ProjectsService
from services.research_service import ResearchService
from services.settings_service import SettingsService
from services.storage_service import StorageService


class ResearchModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.settings = SettingsService(self.root)
        self.settings.update({"data_root": os.path.join(self.root, "workspace")})
        self.storage = StorageService(self.settings)
        self.storage.ensure_structure()
        self.projects = ProjectsService(self.storage)
        self.research = ResearchService(self.storage, self.projects)
        self.pid = self.projects.create("Research target")["id"]

    def test_starts_empty(self):
        document = self.research.get(self.pid)
        for kind in ("topics", "notes", "sources", "evidence", "ideas",
                     "narratives"):
            self.assertEqual(document[kind], [])
        self.assertEqual(sum(document["counts"].values()), 0)

    def test_topic_is_persisted(self):
        topic = self.research.add(self.pid, "topics",
                                  {"title": "Retention hooks",
                                   "summary": "What keeps viewers past 5s"})
        self.assertTrue(topic["id"].startswith("t-"))
        self.assertEqual(topic["status"], "open")
        reopened = ResearchService(self.storage, self.projects)
        self.assertEqual(reopened.get(self.pid)["topics"][0]["title"],
                         "Retention hooks")

    def test_topic_requires_a_title(self):
        with self.assertRaises(InvalidParamsError):
            self.research.add(self.pid, "topics", {"title": "   "})

    def test_topic_status_is_validated(self):
        with self.assertRaises(InvalidParamsError):
            self.research.add(self.pid, "topics",
                              {"title": "x", "status": "published"})

    def test_unknown_fields_are_refused(self):
        with self.assertRaises(InvalidParamsError):
            self.research.add(self.pid, "topics",
                              {"title": "x", "rating": 5})

    def test_note_links_to_a_topic(self):
        topic = self.research.add(self.pid, "topics", {"title": "Hooks"})
        note = self.research.add(self.pid, "notes",
                                 {"topic_id": topic["id"], "text": "Test claim"})
        self.assertEqual(note["topic_id"], topic["id"])
        with self.assertRaises(InvalidParamsError):
            self.research.add(self.pid, "notes",
                              {"topic_id": "t-missing", "text": "x"})

    def test_note_requires_text(self):
        with self.assertRaises(InvalidParamsError):
            self.research.add(self.pid, "notes", {"text": ""})

    def test_source_records_keep_provenance_fields(self):
        topic = self.research.add(self.pid, "topics", {"title": "Hooks"})
        source = self.research.add(self.pid, "sources", {
            "topic_id": topic["id"], "url": "https://example.com/a",
            "title": "A study", "publisher": "Example",
            "retrieved_at": "2026-01-01T00:00:00Z",
            "licence": "unknown", "provenance": "manual entry"})
        self.assertEqual(source["licence"], "unknown")
        self.assertEqual(source["provenance"], "manual entry")

    def test_update_and_delete(self):
        topic = self.research.add(self.pid, "topics", {"title": "Hooks"})
        updated = self.research.update(self.pid, "topics", topic["id"],
                                       {"title": "Hooks v2", "status": "ready"})
        self.assertEqual(updated["title"], "Hooks v2")
        self.assertEqual(updated["status"], "ready")
        note = self.research.add(self.pid, "notes",
                                 {"topic_id": topic["id"], "text": "keep me"})
        self.research.delete(self.pid, "topics", topic["id"])
        document = self.research.get(self.pid)
        self.assertEqual(document["topics"], [])
        self.assertIsNone(document["notes"][0]["topic_id"])
        self.assertEqual(document["notes"][0]["id"], note["id"])
        with self.assertRaises(NotFoundError):
            self.research.delete(self.pid, "topics", topic["id"])

    def test_records_are_project_local(self):
        other = self.projects.create("Other")["id"]
        self.research.add(self.pid, "topics", {"title": "Only here"})
        self.assertEqual(self.research.get(other)["topics"], [])
        path = os.path.join(self.storage.data_root, "projects", self.pid,
                            "research.json")
        with open(path, "r", encoding="utf-8") as handle:
            self.assertEqual(len(json.load(handle)["topics"]), 1)

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(InvalidParamsError):
            self.research.add(self.pid, "citations", {"title": "x"})


if __name__ == "__main__":
    unittest.main()
