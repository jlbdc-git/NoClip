"""Unit tests for the Phase 3 clip discovery service (no LLM download)."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)

from services.clips_service import (  # noqa: E402
    ClipsService,
    DEFAULT_PARAMS,
    candidate_spans,
    heuristic_score,
)
from services.llm_service import extract_json_object, strip_think_blocks  # noqa: E402
from core.errors import EngineError, InvalidParamsError  # noqa: E402


def make_segments(spec, base=100.0):
    """spec: list of (duration, gap_after) tuples -> transcript segments."""
    segments = []
    cursor = base
    for index, (duration, gap_after) in enumerate(spec):
        segments.append({
            "id": index,
            "start": round(cursor, 3),
            "end": round(cursor + duration, 3),
            "text": f"Segment number {index} talks about genuinely interesting stuff today.",
            "words": [],
            "speaker": None,
        })
        cursor += duration + gap_after
    return segments


class CandidateSpanTests(unittest.TestCase):
    def test_splits_at_strong_boundaries(self):
        # 2s pauses create topic boundaries; spans end at segment ends.
        segments = make_segments([(10, 2.0), (10, 2.0), (10, 0.1), (10, 0.0)])
        spans = candidate_spans(segments, dict(DEFAULT_PARAMS))
        # min_len 15s: single 10s spans merge into (0,1); (2,3) = 20.1s stands.
        self.assertEqual([s["segment_ids"] for s in spans], [[0, 1], [2, 3]])
        self.assertEqual(spans[0]["duration_s"], 22.0)

    def test_splits_oversized_span_at_weakest_gap(self):
        # 4x20s with small gaps -> 81s span splits at weakest gaps until it fits.
        segments = make_segments([(20, 0.3), (20, 0.5), (20, 0.2), (20, 0.0)])
        spans = candidate_spans(segments, dict(DEFAULT_PARAMS))
        self.assertTrue(all(s["duration_s"] <= DEFAULT_PARAMS["max_len_s"] for s in spans))
        # 0..2 is still 60.8s > max, so it splits again at the weakest gap (0.3s).
        self.assertEqual([s["segment_ids"] for s in spans], [[0], [1, 2], [3]])

    def test_merges_short_spans(self):
        # A 5s span between two 20s spans merges into the previous neighbour.
        segments = make_segments([(20, 0.8), (5, 0.8), (20, 0.0)])
        spans = candidate_spans(segments, dict(DEFAULT_PARAMS))
        self.assertEqual([s["segment_ids"] for s in spans], [[0, 1], [2]])
        self.assertAlmostEqual(spans[0]["duration_s"], 25.8, places=1)

    def test_filters_tiny_text(self):
        segments = [
            {"id": 0, "start": 0.0, "end": 20.0, "text": "hi"},
            {"id": 1, "start": 20.6, "end": 40.0, "text": "there"},
        ]
        self.assertEqual(candidate_spans(segments, dict(DEFAULT_PARAMS)), [])

    def test_no_fixed_slicing_boundaries_follow_gaps(self):
        # Boundaries land exactly at gap positions, never mid-segment.
        segments = make_segments([(12, 1.0), (12, 1.0), (12, 1.0), (12, 0.0)])
        spans = candidate_spans(segments, dict(DEFAULT_PARAMS))
        for span in spans:
            ends = [segments[i]["end"] for i in span["segment_ids"]]
            self.assertEqual(span["end"], ends[-1])
            starts = [segments[i]["start"] for i in span["segment_ids"]]
            self.assertEqual(span["start"], starts[0])

    def test_single_segment_transcript_yields_nothing(self):
        segments = make_segments([(30, 0.0)])
        self.assertEqual(candidate_spans(segments, dict(DEFAULT_PARAMS)), [])


class HeuristicScoreTests(unittest.TestCase):
    def _span(self, text, duration=35.0, silence=1.0):
        words = len(text.split())
        return {
            "text": text,
            "duration_s": duration,
            "silence_s": silence,
            "word_count": words,
        }

    def test_scores_are_deterministic_and_bounded(self):
        span = self._span("Why do most people fail? Because they never start! " * 4)
        first = heuristic_score(span, DEFAULT_PARAMS)
        second = heuristic_score(span, DEFAULT_PARAMS)
        self.assertEqual(first, second)
        self.assertTrue(0 <= first["score"] <= 100)
        for component in first["components"].values():
            self.assertTrue(0 <= component <= 100)

    def test_question_hook_scores_above_flat_text(self):
        question = heuristic_score(self._span(
            "Why does this work? It works because practice beats theory every single "
            "time you actually try it yourself and measure the results carefully today. "
            "So start measuring your own results now and see the difference it makes."
        ), DEFAULT_PARAMS)
        flat = heuristic_score(self._span(
            "we went to the store and then the store was closed so we went home instead "
            "of going to the other store that was still open across the street from us."
        ), DEFAULT_PARAMS)
        self.assertGreater(question["score"], flat["score"])
        self.assertIn("hook", question["components"])

    def test_reason_mentions_a_component(self):
        result = heuristic_score(self._span("Why now? " + "words " * 60), DEFAULT_PARAMS)
        self.assertTrue(result["reason"])


_UNSET = object()


class _FakeJob:
    def __init__(self):
        self.updates = []

    def update(self, **kwargs):
        self.updates.append(kwargs)

    def check_cancel(self):
        pass


class _FakeTranscription:
    def __init__(self, transcript):
        self._transcript = transcript

    def get_transcript(self, project_id):
        if self._transcript is None:
            raise EngineError("no transcript", code="NOT_FOUND")
        return self._transcript


class _FakeLlm:
    def __init__(self, fail=False):
        self.fail = fail
        self.loaded = 0
        self.unloaded = 0
        self.scored = []

    def ensure_model(self, progress=None):
        if progress:
            progress(1.0)

    def load_model(self):
        self.loaded += 1

    def unload(self):
        self.unloaded += 1

    def score_text(self, text):
        if self.fail:
            raise EngineError("boom", code="LLM_BAD_REPLY")
        self.scored.append(text)
        return {"score": 91.0, "reason": "strong hook"}

    def info(self):
        return {"repo": "r", "model_file": "f", "sha256_verified": True,
                "llama_cpp_version": "0.0.0"}


class _FakeSettings:
    def __init__(self, scorer="heuristic", root=None):
        self._scorer = scorer
        self.data_root = root

    def get(self, key):
        return self._scorer if key == "clip_scorer" else None


def _transcript_fixture():
    segments = make_segments([(12, 0.9), (14, 0.1), (15, 0.9), (13, 0.0)], base=0.0)
    # Give the segments distinct hook/pacing-relevant text.
    texts = [
        "Why do most people quit? They never start small enough to build a habit.",
        "Practice works when you measure it; today we start with one honest test.",
        "Nobody talks about the boring part: showing up daily is the real secret.",
        "So start today, measure weekly, and let the numbers change your mind.",
    ]
    for segment, text in zip(segments, texts):
        segment["text"] = text
    return {
        "schema_version": 1,
        "status": "ready",
        "language": "en",
        "duration_s": 60.0,
        "segments": segments,
    }


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="clips-test-")
        self.addCleanup(self.tmp.cleanup)
        self.project_id = "p1"
        os.makedirs(os.path.join(self.tmp.name, "projects", self.project_id), exist_ok=True)

    def _service(self, transcript=_UNSET, scorer="heuristic", llm=None):
        settings = _FakeSettings(scorer, root=self.tmp.name)
        projects = type("P", (), {"set_clips_meta": lambda self, pid, meta: None})()
        if transcript is _UNSET:
            transcript = _transcript_fixture()
        transcription = _FakeTranscription(transcript)
        return ClipsService(settings, projects, transcription, llm or _FakeLlm())

    def test_discover_persists_and_dedups(self):
        service = self._service()
        result = service.discover(_FakeJob(), {"id": self.project_id}, {})
        self.assertGreater(result["kept"], 0)
        document = service.get_clips(self.project_id)
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["scorer"], "heuristic")
        kept = [c for c in document["candidates"] if c["kept"]]
        self.assertEqual(len(kept), result["kept"])
        ids = [c["id"] for c in document["candidates"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(c["score"] <= 100 for c in document["candidates"]))
        # Candidates are time-bounded and carry the disclaimer.
        self.assertIn("not a virality guarantee", document["disclaimer"])

    def test_discover_requires_ready_transcript(self):
        service = self._service(transcript={"status": "processing", "segments": []})
        with self.assertRaises(EngineError) as ctx:
            service.discover(_FakeJob(), {"id": self.project_id}, {})
        self.assertEqual(ctx.exception.code, "TRANSCRIPT_NOT_READY")

    def test_discover_not_found_when_no_transcript(self):
        service = self._service(transcript=None)
        with self.assertRaises(EngineError) as ctx:
            service.discover(_FakeJob(), {"id": self.project_id}, {})
        self.assertEqual(ctx.exception.code, "NOT_FOUND")

    def test_discover_llm_combines_and_unloads(self):
        llm = _FakeLlm()
        service = self._service(scorer="llm", llm=llm)
        result = service.discover(_FakeJob(), {"id": self.project_id},
                                  {"llm_weight": 0.6})
        self.assertEqual(llm.loaded, 1)
        self.assertEqual(llm.unloaded, 1)
        self.assertGreater(len(llm.scored), 0)
        document = service.get_clips(self.project_id)
        self.assertEqual(document["scorer"], "llm")
        first = document["candidates"][0]
        self.assertEqual(first["llm"]["score"], 91.0)
        # Combined = 0.6*91 + 0.4*heuristic, so <= 91 when heuristic <= 91.
        self.assertLessEqual(first["score"], 91.0 + 0.01)
        self.assertGreater(result["kept"], 0)

    def test_discover_llm_all_failures_raises(self):
        llm = _FakeLlm(fail=True)
        service = self._service(scorer="llm", llm=llm)
        with self.assertRaises(EngineError) as ctx:
            service.discover(_FakeJob(), {"id": self.project_id}, {})
        self.assertEqual(ctx.exception.code, "LLM_SCORING_FAILED")
        self.assertEqual(llm.unloaded, 1)  # model released even on failure

    def test_invalid_params_rejected(self):
        service = self._service()
        with self.assertRaises(InvalidParamsError):
            service._merge_params({"min_len_s": 50, "max_len_s": 40})
        with self.assertRaises(InvalidParamsError):
            service._merge_params({"overlap_tolerance": 5})
        with self.assertRaises(InvalidParamsError):
            service._merge_params({"weights": {"nonsense": 10}})

    def test_update_overrides(self):
        service = self._service()
        service.discover(_FakeJob(), {"id": self.project_id}, {})
        document = service.get_clips(self.project_id)
        first = document["candidates"][0]
        service.update_overrides(self.project_id, [
            {"id": first["id"], "selected": True, "score": 77, "note": "picked"},
        ])
        updated = service.get_clips(self.project_id)
        changed = next(c for c in updated["candidates"] if c["id"] == first["id"])
        self.assertTrue(changed["selected"])
        self.assertTrue(changed["overridden"])
        self.assertEqual(changed["score"], 77.0)
        self.assertEqual(changed["score_engine"], first["score"])
        self.assertEqual(changed["note"], "picked")

    def test_update_overrides_per_clip_framing_style(self):
        service = self._service()
        service.discover(_FakeJob(), {"id": self.project_id}, {})
        first = service.get_clips(self.project_id)["candidates"][0]
        service.update_overrides(self.project_id, [
            {"id": first["id"], "framing_style": "preserve"},
        ])
        changed = next(c for c in service.get_clips(self.project_id)["candidates"]
                       if c["id"] == first["id"])
        self.assertEqual(changed["framing_style"], "preserve")
        # Clearing hands the clip back to the project's style.
        service.update_overrides(self.project_id, [
            {"id": first["id"], "framing_style": ""},
        ])
        cleared = next(c for c in service.get_clips(self.project_id)["candidates"]
                       if c["id"] == first["id"])
        self.assertNotIn("framing_style", cleared)
        with self.assertRaises(InvalidParamsError):
            service.update_overrides(self.project_id, [
                {"id": first["id"], "framing_style": "nonsense"},
            ])

    def test_update_rejects_unknown_candidate(self):
        service = self._service()
        service.discover(_FakeJob(), {"id": self.project_id}, {})
        with self.assertRaises(InvalidParamsError):
            service.update_overrides(self.project_id, [{"id": "c999", "selected": True}])


class LlmParseTests(unittest.TestCase):
    def test_strip_think_blocks(self):
        self.assertEqual(strip_think_blocks("</think>{\"score\": 1}"), '{"score": 1}')
        self.assertEqual(strip_think_blocks("thing"), "thing")

    def test_extract_json_variants(self):
        self.assertEqual(extract_json_object('{"score": 42, "reason": "x"}'),
                         {"score": 42, "reason": "x"})
        self.assertEqual(extract_json_object('junk {"score": 7, "reason": "y"} tail'),
                         {"score": 7, "reason": "y"})
        self.assertIsNone(extract_json_object("no json here"))
        self.assertIsNone(extract_json_object('{"score": "oops"'))


if __name__ == "__main__":
    unittest.main()
