"""Phase 7 campaign service tests - CRUD, validation, attach/detach."""
import json
import os
import tempfile
import unittest
from unittest import mock

from core.errors import EngineError, InvalidParamsError, NotFoundError
from services.campaign_service import CampaignService, PLATFORMS
from services.projects_service import ProjectsService
from services.settings_service import SettingsService
from services.storage_service import StorageService


class CampaignServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp_ctx = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_ctx.cleanup)
        self.bootstrap = self.tmp_ctx.name
        self.workspace = os.path.join(self.bootstrap, "workspace")
        self.settings = SettingsService(self.bootstrap)
        self.settings.update({"data_root": self.workspace})
        self.storage = StorageService(self.settings)
        self.storage.ensure_structure()
        self.projects = ProjectsService(self.storage)
        self.service = CampaignService(self.storage, self.projects)

    # ------------------------------------------------------------- create/read
    def test_create_returns_a_full_profile(self):
        campaign = self.service.create(
            "Product Launch", platform="tiktok",
            durations=[21.0, 34.0],
            hashtags=["#launch", "#devtools"],
            disclosure="Includes paid partnership",
            branding={"handle": "@acme", "color": "#FF5500", "logo_text": "ACME"},
            authorization="own",
            notes="Q4 push",
            captions_required=True)
        self.assertTrue(campaign["id"].startswith("c"))
        self.assertEqual(campaign["name"], "Product Launch")
        self.assertEqual(campaign["platform"], "tiktok")
        self.assertEqual(campaign["durations"], [21.0, 34.0])
        self.assertEqual(campaign["hashtags"], ["#launch", "#devtools"])
        self.assertEqual(campaign["disclosure"], "Includes paid partnership")
        self.assertEqual(campaign["branding"]["handle"], "@acme")
        self.assertEqual(campaign["branding"]["color"], "#FF5500")
        self.assertEqual(campaign["branding"]["logo_text"], "ACME")
        self.assertEqual(campaign["authorization"], "own")
        self.assertTrue(campaign["captions_required"])
        self.assertEqual(campaign["project_ids"], [])

    def test_created_campaigns_persist_to_campaigns_json(self):
        self.service.create("Alpha")
        self.service.create("Beta")
        with open(self.service.store_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(len(data["campaigns"]), 2)

    def test_list_is_newest_first_and_get_works(self):
        first = self.service.create("First")
        second = self.service.create("Second")
        listing = self.service.list_campaigns()
        self.assertEqual([c["name"] for c in listing], ["Second", "First"])
        self.assertEqual(self.service.get(first["id"])["name"], "First")
        self.assertEqual(self.service.get(second["id"])["name"], "Second")

    def test_list_is_newest_first_when_timestamps_share_a_second(self):
        # Regression: this machine's clock stamps back-to-back creates with
        # the IDENTICAL wall time (measured ~0.5 ms quanta), and campaigns
        # were then listed in creation order. Ordering must not depend on
        # clock precision: equal timestamps must resolve newest-first via
        # append position in campaigns.json.
        with mock.patch("services.campaign_service.time.strftime",
                        return_value="2026-10-07T12:00:00"):
            first = self.service.create("First")
            second = self.service.create("Second")
        self.assertEqual(
            [c["created_at"] for c in self.service.list_campaigns()],
            [second["created_at"], first["created_at"]])
        self.assertEqual(
            [c["name"] for c in self.service.list_campaigns()],
            ["Second", "First"])

    def test_get_unknown_campaign_raises_not_found(self):
        with self.assertRaises(NotFoundError):
            self.service.get("c-does-not-exist")

    def test_defaults_are_honest(self):
        campaign = self.service.create("Bare")
        self.assertEqual(campaign["platform"], "generic")
        self.assertEqual(campaign["durations"], [])
        self.assertEqual(campaign["hashtags"], [])
        self.assertEqual(campaign["authorization"], "unknown")
        self.assertFalse(campaign["captions_required"])

    # -------------------------------------------------------------- validation
    def test_rejects_bad_names(self):
        for bad in ("", "   ", None):
            with self.subTest(name=bad):
                with self.assertRaises(InvalidParamsError):
                    self.service.create(bad)

    def test_rejects_unknown_platform(self):
        with self.assertRaises(InvalidParamsError):
            self.service.create("X", platform="myspace")

    def test_platforms_cover_the_real_ones(self):
        for platform in ("tiktok", "youtube_shorts", "instagram_reels",
                         "facebook_reels", "x", "linkedin", "generic"):
            self.assertIn(platform, PLATFORMS)

    def test_rejects_bad_durations(self):
        with self.assertRaises(InvalidParamsError):
            self.service.create("D1", durations=[0.5])
        with self.assertRaises(InvalidParamsError):
            self.service.create("D2", durations=[601])
        with self.assertRaises(InvalidParamsError):
            self.service.create("D3", durations=["soon"])

    def test_rejects_bad_hashtags(self):
        with self.assertRaises(InvalidParamsError):
            self.service.create("H1", hashtags=["#bad tag!"])
        with self.assertRaises(InvalidParamsError):
            self.service.create("H2", hashtags=[""])
        with self.assertRaises(InvalidParamsError):
            self.service.create("H3", hashtags=["#a", "#A"])

    def test_hashtags_without_hash_get_one(self):
        campaign = self.service.create("H4", hashtags=["devtools", "#Testing"])
        self.assertEqual(campaign["hashtags"], ["#devtools", "#Testing"])

    def test_rejects_unknown_authorization(self):
        with self.assertRaises(InvalidParamsError):
            self.service.create("A1", authorization="found_it_on_the_street")

    def test_long_text_is_truncated_not_rejected(self):
        campaign = self.service.create("T" * 200, notes="n" * 5000,
                                       disclosure="d" * 500)
        self.assertLessEqual(len(campaign["name"]), 80)
        self.assertLessEqual(len(campaign["notes"]), 2000)
        self.assertLessEqual(len(campaign["disclosure"]), 200)

    # ----------------------------------------------------------------- update
    def test_update_changes_fields(self):
        campaign = self.service.create("Before", platform="x")
        updated = self.service.update(campaign["id"], {
            "name": "After", "platform": "tiktok",
            "durations": [15.0], "hashtags": ["#fresh"],
            "authorization": "licensed", "captions_required": True})
        self.assertEqual(updated["name"], "After")
        self.assertEqual(updated["platform"], "tiktok")
        self.assertEqual(updated["durations"], [15.0])
        self.assertEqual(updated["hashtags"], ["#fresh"])
        self.assertEqual(updated["authorization"], "licensed")
        self.assertTrue(updated["captions_required"])

    def test_update_rejects_unknown_fields(self):
        campaign = self.service.create("U1")
        with self.assertRaises(InvalidParamsError):
            self.service.update(campaign["id"], {"project_ids": ["p1"]})

    def test_update_rejects_bad_values(self):
        campaign = self.service.create("U2", authorization="own")
        with self.assertRaises(InvalidParamsError):
            self.service.update(campaign["id"], {"authorization": "maybe"})

    def test_update_unknown_campaign_raises(self):
        with self.assertRaises(NotFoundError):
            self.service.update("c-nope", {"name": "X"})

    # -------------------------------------------------------- attach / detach
    def test_attach_writes_both_sides(self):
        project = self.projects.create("Attache")
        campaign = self.service.create("Camp")
        result = self.service.attach(campaign["id"], project["id"])
        self.assertIn(project["id"], result["project_ids"])
        reloaded = self.projects.get(project["id"])
        self.assertEqual(reloaded.get("campaign_id"), campaign["id"])

    def test_attach_rejects_unknown_project(self):
        campaign = self.service.create("Camp2")
        with self.assertRaises(NotFoundError):
            self.service.attach(campaign["id"], "p-missing")

    def test_attach_rejects_unknown_campaign(self):
        project = self.projects.create("Attache2")
        with self.assertRaises(NotFoundError):
            self.service.attach("c-missing", project["id"])

    def test_re_attach_moves_a_project_between_campaigns(self):
        project = self.projects.create("Mover")
        alpha = self.service.create("Alpha")
        beta = self.service.create("Beta")
        self.service.attach(alpha["id"], project["id"])
        self.service.attach(beta["id"], project["id"])
        self.assertEqual(self.service.get(alpha["id"])["project_ids"], [])
        self.assertIn(project["id"], self.service.get(beta["id"])["project_ids"])
        self.assertEqual(self.projects.get(project["id"])["campaign_id"], beta["id"])

    def test_attach_is_idempotent(self):
        project = self.projects.create("Twice")
        campaign = self.service.create("Camp3")
        self.service.attach(campaign["id"], project["id"])
        again = self.service.attach(campaign["id"], project["id"])
        self.assertEqual(again["project_ids"], [project["id"]])

    def test_detach_clears_both_sides(self):
        project = self.projects.create("Detache")
        campaign = self.service.create("Camp4")
        self.service.attach(campaign["id"], project["id"])
        self.service.detach(campaign["id"], project["id"])
        self.assertEqual(self.service.get(campaign["id"])["project_ids"], [])
        self.assertIsNone(self.projects.get(project["id"]).get("campaign_id"))

    # ----------------------------------------------------------------- delete
    def test_delete_detaches_projects(self):
        project = self.projects.create("Orphan-Maker")
        campaign = self.service.create("Camp5")
        self.service.attach(campaign["id"], project["id"])
        result = self.service.delete(campaign["id"])
        self.assertEqual(result["detached_projects"], 1)
        self.assertIsNone(self.projects.get(project["id"]).get("campaign_id"))
        with self.assertRaises(NotFoundError):
            self.service.get(campaign["id"])

    def test_delete_unknown_raises(self):
        with self.assertRaises(NotFoundError):
            self.service.delete("c-nope")

    # ------------------------------------------------------------- corruption
    def test_corrupt_store_raises_a_typed_error(self):
        self.service.create("Good")
        with open(self.service.store_path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaises(EngineError):
            self.service.list_campaigns()

    def test_store_without_campaign_list_is_corrupt(self):
        os.makedirs(self.service.campaigns_dir, exist_ok=True)
        with open(self.service.store_path, "w", encoding="utf-8") as handle:
            json.dump({"schema_version": 1}, handle)
        with self.assertRaises(EngineError):
            self.service.list_campaigns()

    def test_campaign_survives_a_service_restart(self):
        campaign = self.service.create("Persistent", platform="x",
                                       authorization="licensed")
        fresh = CampaignService(self.storage, self.projects)
        self.assertEqual(fresh.get(campaign["id"])["authorization"], "licensed")


if __name__ == "__main__":
    unittest.main()
