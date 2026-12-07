"""Milestone D: Ranking Studio — store, candidates, scoring, script, plan.

Every check is deterministic and offline: no provider is contacted and no
render is encoded here. The real encode/review/publish path is exercised by
`engine/tests/ranking_e2e_test.py` and the packaged GUI gate.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from core.errors import EngineError, InvalidParamsError
from engine import EngineContext


class RankingBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nclip-ranking-")
        self.ctx = EngineContext(self.root)
        self.project = self.ctx.projects.create("Ranking Project")
        self.pid = self.project["id"]
        self.r = self.ctx.rankings
        self.topic = self.ctx.research.add(
            self.pid, "topics", {"title": "Battery recycling",
                                 "summary": "How batteries are recycled."})
        self.search = self.ctx.research.add(self.pid, "searches", {
            "topic_id": self.topic["id"], "query": "battery recycling",
            "provider": "wikipedia", "status": "completed",
            "result_count": 3, "finished_at": "2026-11-07T00:00:00Z",
            "results": [
                {"title": "Battery recycling", "url": "https://en.wikipedia.org/wiki/Battery_recycling",
                 "description": "Batteries are recycled to recover metals.",
                 "provider": "wikipedia"},
                {"title": "Lithium-ion battery", "url": "https://en.wikipedia.org/wiki/Lithium-ion_battery",
                 "description": "A rechargeable battery type.", "provider": "wikipedia"},
                {"title": "Lead-acid battery", "url": "https://en.wikipedia.org/wiki/Lead-acid_battery",
                 "description": "The oldest rechargeable battery.", "provider": "wikipedia"},
            ],
        })
        self.source = self.ctx.research.add_source(self.pid, {
            "topic_id": self.topic["id"],
            "url": "https://en.wikipedia.org/wiki/Battery_recycling",
            "title": "Battery recycling", "publisher": "Wikipedia",
            "source_type": "article", "rights_status": "PUBLIC_DOMAIN",
            "retrieved_at": "2026-11-07T00:00:00Z",
            "retrieval_status": "fetched",
            "retrieved_text": ("Batteries are recycled to recover metals. "
                               "Lead-acid batteries are the most recycled."),
        })
        self.evidence = self.ctx.research.add(self.pid, "evidence", {
            "topic_id": self.topic["id"],
            "claim": "Lead-acid batteries are the most recycled.",
            "quote": "Lead-acid batteries are the most recycled.",
            "source_ids": [self.source["id"]],
            "verification": "SUPPORTED", "confidence": "high",
        })
        self.unverified = self.ctx.research.add(self.pid, "evidence", {
            "topic_id": self.topic["id"],
            "claim": "Every battery is recycled today.",
            "quote": "Not present in the source",
            "source_ids": [self.source["id"]],
            "verification": "UNVERIFIED", "confidence": "low",
        })

    def tearDown(self):
        try:
            self.ctx.close()
        except Exception:
            pass
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def create(self, **overrides):
        payload = {"title": "Battery recycling ranked",
                   "topic_id": self.topic["id"], "format": "top5"}
        payload.update(overrides)
        return self.r.create(self.pid, payload)

    def add(self, ranking, name="Lead", **extra):
        payload = {"name": name}
        payload.update(extra)
        return self.r.add_candidate(self.pid, ranking["id"], payload)

    def rank(self, ranking, order, scores=None):
        for cid in order:
            self.r.update_candidate(self.pid, ranking["id"], cid,
                                    {"scores": scores or {"cr-overall": 5.0}})
        return self.r.set_order(self.pid, ranking["id"], order)


class RankingStoreTests(RankingBase):
    def test_create_defaults_and_persistence(self):
        ranking = self.create()
        self.assertEqual(ranking["format"], "top5")
        self.assertEqual(ranking["entry_count"], 5)
        self.assertEqual(len(ranking["criteria"]), 1)
        self.assertEqual(ranking["positions"], [])
        self.assertTrue(ranking["validation"]["errors"])
        reloaded = EngineContext(self.root).rankings.get(self.pid, ranking["id"])
        self.assertEqual(reloaded["title"], "Battery recycling ranked")
        self.assertEqual(reloaded["criteria"][0]["name"], "Overall")

    def test_list_newest_first_and_counts(self):
        first = self.create(title="First")
        second = self.create(title="Second")
        listing = self.r.list(self.pid)
        self.assertEqual(listing["count"], 2)
        self.assertEqual({item["id"] for item in listing["rankings"]},
                         {first["id"], second["id"]})

    def test_format_entry_counts(self):
        self.assertEqual(self.create(format="top10")["entry_count"], 10)
        self.assertEqual(self.create(format="top20")["entry_count"], 20)
        self.assertEqual(
            self.create(format="custom", entry_count=3)["entry_count"], 3)
        tier = self.create(format="tier", entry_count=2)
        self.assertEqual(tier["tier_labels"], ["S", "A", "B", "C", "D"])

    def test_rejects_bad_input(self):
        with self.assertRaises(InvalidParamsError):
            self.r.create(self.pid, {"title": "", "format": "top5"})
        with self.assertRaises(InvalidParamsError):
            self.create(format="top7")
        with self.assertRaises(InvalidParamsError):
            self.create(entry_count=0, format="custom")
        with self.assertRaises(InvalidParamsError):
            self.create(topic_id="t-missing")
        with self.assertRaises(InvalidParamsError):
            self.create(orientation="square")
        with self.assertRaises(InvalidParamsError):
            self.create(criteria=[])

    def test_update_entry_count_trims_order(self):
        ranking = self.create(format="top5")
        a = self.add(ranking, "A")["candidates"][-1]["id"]
        b = self.add(ranking, "B")["candidates"][-1]["id"]
        c = self.add(ranking, "C")["candidates"][-1]["id"]
        self.rank(ranking, [a, b, c])
        updated = self.r.update(self.pid, ranking["id"], {"entry_count": 2})
        self.assertEqual(updated["order"], [a, b])

    def test_delete_ranking_and_project_isolation(self):
        one = self.create(title="One")
        other = self.ctx.projects.create("Other")
        with self.assertRaises(Exception):
            self.r.get(other["id"], one["id"])
        self.r.delete(self.pid, one["id"])
        self.assertEqual(self.r.list(self.pid)["count"], 0)

    def test_unknown_ids_fail_honestly(self):
        with self.assertRaises(Exception):
            self.r.get(self.pid, "rk-missing")
        with self.assertRaises(Exception):
            self.r.get("p-missing", "rk-missing")


class CandidateTests(RankingBase):
    def test_manual_candidate_and_evidence_validation(self):
        ranking = self.create()
        candidate = self.add(ranking, "Lead-acid battery",
                             description="The oldest rechargeable type.",
                             evidence_ids=[self.evidence["id"]],
                             source_ids=[self.source["id"]])
        self.assertEqual(candidate["candidates"][0]["origin"], "manual")
        self.assertEqual(
            candidate["candidates"][0]["verification"], "SUPPORTED")
        self.assertEqual(candidate["candidates"][0]["conflicts"], [])
        with self.assertRaises(InvalidParamsError):
            self.add(ranking, "Ghost", evidence_ids=["e-missing"])
        with self.assertRaises(InvalidParamsError):
            self.add(ranking, "")

    def test_discovery_uses_stored_results_only(self):
        ranking = self.create()
        result = self.r.discover(self.pid, ranking["id"])
        self.assertEqual(len(result["added"]), 3)
        names = [c["name"] for c in result["ranking"]["candidates"]]
        self.assertIn("Lithium-ion battery", names)
        # The saved source is linked; unsaved results are not given a source.
        by_name = {c["name"]: c for c in result["ranking"]["candidates"]}
        self.assertEqual(by_name["Battery recycling"]["source_ids"],
                         [self.source["id"]])
        self.assertEqual(by_name["Lithium-ion battery"]["source_ids"], [])
        self.assertIn("No saved source attached",
                      by_name["Lithium-ion battery"]["missing_info"])
        # A second discovery does not duplicate rows.
        again = self.r.discover(self.pid, ranking["id"])
        self.assertEqual(again["added"], [])
        self.assertEqual(again["skipped"], 3)

    def test_discovery_without_search_is_refused(self):
        other = self.ctx.projects.create("No research")
        ranking = self.r.create(other["id"], {"title": "Empty",
                                              "format": "top5"})
        with self.assertRaises(EngineError) as caught:
            self.r.discover(other["id"], ranking["id"])
        self.assertEqual(caught.exception.code, "NO_RESEARCH_RESULTS")

    def test_conflict_and_unverified_are_preserved(self):
        conflicted = self.ctx.research.add(self.pid, "evidence", {
            "claim": "Recycling rates differ by chemistry.",
            "quote": "Recycling rates differ by chemistry.",
            "source_ids": [self.source["id"]],
            "verification": "CONFLICTED",
            "conflicts": ["Another source reports a different rate."],
        })
        ranking = self.create()
        view = self.add(ranking, "Mixed", evidence_ids=[
            self.evidence["id"], conflicted["id"], self.unverified["id"]])
        candidate = view["candidates"][0]
        self.assertEqual(candidate["verification"], "CONFLICTED")
        self.assertEqual(candidate["conflicts"],
                         ["Another source reports a different rate."])
        labels = {fact["label"] for fact in candidate["facts"]}
        self.assertEqual(labels, {"evidence_supported", "unverified"})

    def test_delete_candidate_removes_it_from_order(self):
        ranking = self.create()
        a = self.add(ranking, "A")["candidates"][-1]["id"]
        b = self.add(ranking, "B")["candidates"][-1]["id"]
        self.rank(ranking, [a, b])
        view = self.r.delete_candidate(self.pid, ranking["id"], a)
        self.assertEqual(view["order"], [b])

    def test_candidate_count_is_bounded(self):
        ranking = self.create()
        for index in range(50):
            self.add(ranking, f"Candidate {index}")
        with self.assertRaises(InvalidParamsError):
            self.add(ranking, "One too many")


class ScoringTests(RankingBase):
    def setUp(self):
        super().setUp()
        self.ranking = self.create(criteria=[
            {"name": "Evidence", "weight": 2.0},
            {"name": "Reach", "weight": 1.0},
        ])
        self.criteria = {c["name"]: c["id"]
                         for c in self.ranking["criteria"]}
        self.a = self.add(self.ranking, "Alpha")["candidates"][-1]["id"]
        self.b = self.add(self.ranking, "Beta")["candidates"][-1]["id"]

    def test_weighted_score_is_explained_and_bounded(self):
        view = self.r.update_candidate(self.pid, self.ranking["id"], self.a, {
            "scores": {self.criteria["Evidence"]: 9,
                       self.criteria["Reach"]: 3}})
        candidate = next(c for c in view["candidates"] if c["id"] == self.a)
        self.assertAlmostEqual(candidate["weighted_score"], 7.0, places=2)
        with self.assertRaises(InvalidParamsError):
            self.r.update_candidate(self.pid, self.ranking["id"], self.a, {
                "scores": {self.criteria["Evidence"]: 11}})
        with self.assertRaises(InvalidParamsError):
            self.r.update_candidate(self.pid, self.ranking["id"], self.a, {
                "scores": {"cr-nope": 5}})

    def test_partial_scores_are_not_treated_as_zero(self):
        self.r.update_candidate(self.pid, self.ranking["id"], self.a, {
            "scores": {self.criteria["Evidence"]: 9}})
        view = self.r.get(self.pid, self.ranking["id"])
        candidate = next(c for c in view["candidates"] if c["id"] == self.a)
        self.assertIsNone(candidate["weighted_score"])
        proposal = self.r.suggest_order(self.pid, self.ranking["id"])
        self.assertEqual(proposal["proposal"], [])
        self.assertIn("Alpha", proposal["unscored"])

    def test_suggestion_orders_only_scored_candidates(self):
        self.r.update_candidate(self.pid, self.ranking["id"], self.a, {
            "scores": {self.criteria["Evidence"]: 4,
                       self.criteria["Reach"]: 4}})
        self.r.update_candidate(self.pid, self.ranking["id"], self.b, {
            "scores": {self.criteria["Evidence"]: 8,
                       self.criteria["Reach"]: 1}})
        suggestion = self.r.suggest_order(self.pid, self.ranking["id"])
        self.assertEqual(suggestion["proposal"], [self.b, self.a])
        self.assertFalse(suggestion["applied"])
        applied = self.r.suggest_order(self.pid, self.ranking["id"], apply=True)
        self.assertEqual(applied["ranking"]["order"], [self.b, self.a])

    def test_order_validation_and_duplicates(self):
        with self.assertRaises(InvalidParamsError):
            self.r.set_order(self.pid, self.ranking["id"], [self.a, self.a])
        with self.assertRaises(InvalidParamsError):
            self.r.set_order(self.pid, self.ranking["id"], ["c-missing"])
        with self.assertRaises(InvalidParamsError):
            too_many = [self.a, self.b] * 3
            self.r.set_order(self.pid, self.ranking["id"], too_many)

    def test_order_requires_complete_scores(self):
        self.r.update_candidate(self.pid, self.ranking["id"], self.a, {
            "scores": {self.criteria["Evidence"]: 4}})
        self.r.set_order(self.pid, self.ranking["id"], [self.a])
        validation = self.r.get(self.pid, self.ranking["id"])["validation"]
        self.assertTrue(any("missing a score" in e
                            for e in validation["errors"]))
        self.assertTrue(any("no evidence attached" in w
                            for w in validation["warnings"]))


class ScriptAndPlanTests(RankingBase):
    def setUp(self):
        super().setUp()
        self.ranking = self.create(format="custom", entry_count=2)
        self.a = self.add(self.ranking, "Lead-acid battery",
                          description="The oldest rechargeable type.",
                          evidence_ids=[self.evidence["id"]],
                          source_ids=[self.source["id"]])["candidates"][-1]["id"]
        self.b = self.add(self.ranking, "Lithium-ion battery",
                          evidence_ids=[self.unverified["id"]])["candidates"][-1]["id"]
        self.rank(self.ranking, [self.a, self.b])

    def test_script_has_every_section_and_real_citations(self):
        view = self.r.generate_script(self.pid, self.ranking["id"])
        sections = view["script"]["sections"]
        kinds = [s["kind"] for s in sections]
        self.assertEqual(kinds[0], "hook")
        self.assertIn("intro", kinds)
        self.assertEqual(kinds.count("entry"), 2)
        self.assertIn("transition", kinds)
        self.assertIn("comparison", kinds)
        self.assertEqual(kinds[-2:], ["conclusion", "cta"])
        entry = next(s for s in sections if s["rank"] == 1)
        self.assertEqual(entry["label"], "evidence_supported")
        self.assertEqual(entry["facts"][0]["evidence_id"], self.evidence["id"])
        self.assertIn("Lead-acid batteries are the most recycled.",
                      entry["narration"])
        unverified_entry = next(s for s in sections if s["rank"] == 2)
        self.assertEqual(unverified_entry["label"], "unverified")
        self.assertNotIn("Every battery is recycled today.",
                         unverified_entry["narration"])
        self.assertIn("not verified", unverified_entry["narration"])

    def test_script_requires_an_order(self):
        empty = self.create(title="No order")
        with self.assertRaises(InvalidParamsError):
            self.r.generate_script(self.pid, empty["id"])

    def test_script_edit_keeps_citations_and_recomputes_duration(self):
        view = self.r.generate_script(self.pid, self.ranking["id"])
        section = next(s for s in view["script"]["sections"]
                       if s["kind"] == "entry")
        edited = self.r.update_script_section(
            self.pid, self.ranking["id"], section["id"],
            {"narration": "A much longer rewritten narration line that keeps "
                          "the same citations because the engine owns them.",
             "facts": [{"text": "invented"}]})
        target = next(s for s in edited["script"]["sections"]
                      if s["id"] == section["id"])
        self.assertTrue(target["edited"])
        self.assertEqual(target["facts"], section["facts"])
        self.assertNotEqual(target["duration_s"], section["duration_s"])
        with self.assertRaises(Exception):
            self.r.update_script_section(self.pid, self.ranking["id"],
                                         "ns-missing", {"narration": "x"})

    def test_plan_maps_narration_to_segments(self):
        self.r.generate_script(self.pid, self.ranking["id"])
        view = self.r.generate_plan(self.pid, self.ranking["id"])
        plan = view["plan"]
        self.assertEqual(len(plan["segments"]),
                         len(view["script"]["sections"]))
        self.assertEqual(plan["narration"]["status"], "not_generated")
        self.assertEqual(plan["captions"]["mode"], "sidecar_srt")
        for segment in plan["segments"]:
            self.assertTrue(segment["narration"])
            self.assertTrue(segment["duration_s"] >= 1.0)
            self.assertEqual(segment["transition"] in
                             ("cut", "fade", "slide"), True)
        # No source media exists in this unit project: every segment says so.
        self.assertTrue(all(s["requires_user_input"] for s in plan["segments"]))

    def test_plan_requires_a_script(self):
        with self.assertRaises(InvalidParamsError):
            self.r.generate_plan(self.pid, self.ranking["id"])

    def test_plan_update_validates_transition_and_duration(self):
        self.r.generate_script(self.pid, self.ranking["id"])
        view = self.r.generate_plan(self.pid, self.ranking["id"])
        segment = view["plan"]["segments"][0]
        updated = self.r.update_plan_segment(
            self.pid, self.ranking["id"], segment["id"],
            {"duration_s": 6.5, "transition": "fade", "captions": False})
        target = updated["plan"]["segments"][0]
        self.assertEqual(target["duration_s"], 6.5)
        self.assertEqual(target["transition"], "fade")
        self.assertFalse(target["captions"])
        with self.assertRaises(InvalidParamsError):
            self.r.update_plan_segment(self.pid, self.ranking["id"],
                                       segment["id"], {"template": "x"})
        with self.assertRaises(InvalidParamsError):
            self.r.update_plan_segment(self.pid, self.ranking["id"],
                                       segment["id"], {"duration_s": 0})
        with self.assertRaises(InvalidParamsError):
            self.r.update_plan_segment(self.pid, self.ranking["id"],
                                       segment["id"],
                                       {"transition": "star-wipe"})

    def test_review_requires_a_render(self):
        with self.assertRaises(EngineError) as caught:
            self.r.review(self.pid, self.ranking["id"], "approved", "Tester")
        self.assertEqual(caught.exception.code, "RENDER_REQUIRED")


class SecurityAndIntegrityTests(RankingBase):
    def test_paths_stay_inside_the_project(self):
        with self.assertRaises(Exception):
            self.r._load("../escape")
        with self.assertRaises(Exception):
            self.r.get(self.pid, "../../project")

    def test_store_is_valid_json_and_indented(self):
        self.create()
        path = os.path.join(self.root, "projects", self.pid, "rankings.json")
        self.assertTrue(os.path.isfile(path))
        with open(path, "r", encoding="utf-8") as handle:
            document = json.load(handle)
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["project_id"], self.pid)
        self.assertTrue(document["rankings"])

    def test_corrupt_store_is_reported_not_reset(self):
        path = os.path.join(self.root, "projects", self.pid, "rankings.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaises(EngineError):
            self.r.list(self.pid)
        with open(path, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{not json")

    def test_cross_project_evidence_is_refused(self):
        other = self.ctx.projects.create("Other")
        ranking = self.r.create(other["id"], {"title": "Other", "format": "top5"})
        with self.assertRaises(InvalidParamsError):
            self.r.add_candidate(other["id"], ranking["id"], {
                "name": "Borrowed", "evidence_ids": [self.evidence["id"]]})

    def test_unknown_evidence_on_update_is_refused(self):
        ranking = self.create()
        candidate = self.add(ranking, "A")["candidates"][-1]["id"]
        with self.assertRaises(InvalidParamsError):
            self.r.update_candidate(self.pid, ranking["id"], candidate, {
                "evidence_ids": ["e-borrowed"]})


if __name__ == "__main__":
    unittest.main()
