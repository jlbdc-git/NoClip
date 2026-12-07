"""Unit tests for the editorial planning layer (no media, no models)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.dirname(HERE)
if ENGINE not in sys.path:
    sys.path.insert(0, ENGINE)

from services import editorial_service as editorial  # noqa: E402


def segment(text, start, end, words=None):
    return {
        "id": 0,
        "start": start,
        "end": end,
        "text": text,
        "words": words or [],
        "speaker": None,
    }


def timed_words(text, start, word_s=0.35, gap_s=0.05):
    """Words for `text` with timings starting at `start`."""
    out = []
    cursor = start
    for token in text.split():
        out.append({"word": token, "start": round(cursor, 3),
                    "end": round(cursor + word_s, 3)})
        cursor += word_s + gap_s
    return out, cursor


def sentence_segment(text, start, word_s=0.35, gap_s=0.05):
    words, end = timed_words(text, start, word_s, gap_s)
    return segment(text, start, end, words)


class SentenceTests(unittest.TestCase):
    def test_sentences_split_on_punctuation_and_real_pauses(self):
        first = sentence_segment("This is the first thought.", 0.0)
        # 0.5s pause: enough to be a boundary after a full stop.
        second_start = first["end"] + 0.5
        second = sentence_segment("And this is the second one.", second_start)
        sentences = editorial.split_sentences([first, second])
        self.assertEqual(len(sentences), 2)
        self.assertEqual(sentences[0]["text"], "This is the first thought.")
        self.assertTrue(sentences[0]["terminal"])
        self.assertEqual(sentences[1]["start"], second_start)

    def test_small_gap_without_full_stop_stays_one_sentence(self):
        first = sentence_segment("we keep talking about the same", 0.0)
        second = sentence_segment("idea without stopping", first["end"] + 0.1)
        sentences = editorial.split_sentences([first, second])
        self.assertEqual(len(sentences), 1)

    def test_segments_without_words_get_proportional_timings(self):
        segments = [segment("One two three four.", 10.0, 12.0)]
        words = editorial.iter_words(segments)
        self.assertEqual([w["word"] for w in words],
                         ["One", "two", "three", "four."])
        self.assertAlmostEqual(words[0]["start"], 10.0)
        self.assertAlmostEqual(words[-1]["end"], 12.0)
        self.assertTrue(all(a["start"] <= b["start"] for a, b in zip(words, words[1:])))


class CandidateTests(unittest.TestCase):
    def _sentences(self, texts, start=0.0, gap=0.6):
        sentences = []
        cursor = start
        for text in texts:
            seg = sentence_segment(text, cursor)
            sentences.append(seg)
            cursor = seg["end"] + gap
        return editorial.split_sentences(sentences)

    def test_every_candidate_starts_and_ends_on_sentence_edges(self):
        sentences = self._sentences([
            "Most people collect a hundred clips and finish nothing at all.",
            "They wait for perfect footage instead of making one honest attempt.",
            "The habit turns a hobby into a folder of unfinished ideas today.",
            "You need a deadline that forces a decision and a habit that survives.",
        ])
        candidates = editorial.build_candidates(sentences, min_len_s=10, max_len_s=40,
                                                target_len_s=25)
        self.assertTrue(candidates)
        starts = {round(s["start"], 3) for s in sentences}
        ends = {round(s["end"], 3) for s in sentences}
        for candidate in candidates:
            self.assertIn(candidate["start"], starts)
            self.assertIn(candidate["end"], ends)
            self.assertGreaterEqual(candidate["duration_s"], 10)

    def test_candidate_never_exceeds_max_length(self):
        sentences = self._sentences(
            [f"Sentence number {index} keeps talking about useful things." for index in range(10)])
        candidates = editorial.build_candidates(sentences, min_len_s=5, max_len_s=18,
                                                target_len_s=12)
        self.assertTrue(all(c["duration_s"] <= 18 for c in candidates))

    def test_continuation_opening_pulls_in_the_previous_sentence(self):
        sentences = self._sentences([
            "Practice compounds because every rep teaches your hands something.",
            "And that is exactly why I track one small win every day.",
            "The next attempt is easier when the last one actually shipped.",
        ])
        candidates = editorial.build_candidates(sentences, min_len_s=5, max_len_s=30,
                                                target_len_s=15)
        # No candidate may begin on the orphaned "And ..." sentence.
        self.assertFalse(any(c["start"] == round(sentences[1]["start"], 3)
                             for c in candidates))
        self.assertTrue(any(c["start"] == round(sentences[0]["start"], 3)
                            and c["end"] >= round(sentences[1]["end"], 3)
                            for c in candidates))

    def test_unfinished_sentence_extends_to_a_terminal_one(self):
        first = sentence_segment("Here is the part where we explain the", 0.0)
        # A 1.2s pause marks a real break even without a full stop, so the
        # first unit is genuinely unfinished and must be extended.
        second = sentence_segment("actual method that works for beginners.", first["end"] + 1.2)
        sentences = editorial.split_sentences([first, second])
        self.assertFalse(sentences[0]["terminal"])
        candidates = editorial.build_candidates(sentences, min_len_s=2, max_len_s=30,
                                                target_len_s=10)
        self.assertTrue(candidates)
        longest = max(candidates, key=lambda c: c["duration_s"])
        self.assertEqual(longest["end"], round(sentences[1]["end"], 3))
        self.assertTrue(longest["quality"]["passed"])

    def test_mid_thought_opening_is_rejected_when_no_context_exists(self):
        sentences = self._sentences(["And then everything finally broke for everyone here."])
        candidates = editorial.build_candidates(sentences, min_len_s=2, max_len_s=30,
                                                target_len_s=10)
        self.assertTrue(candidates)
        self.assertFalse(candidates[0]["quality"]["passed"])
        self.assertTrue(candidates[0]["quality"]["fatal"])
        self.assertTrue(any("continuation" in issue for issue in candidates[0]["quality"]["issues"]))

    def test_question_hook_scores_above_flat_openings(self):
        hook = self._sentences([
            "Why do most people never finish what they start?",
            "They plan forever and never record a single honest attempt.",
        ])
        flat = self._sentences([
            "We went to the store and then we came back home again.",
            "The afternoon passed quietly while nothing much happened at all.",
        ])
        hook_candidate = editorial.build_candidates(hook, min_len_s=5, max_len_s=30,
                                                    target_len_s=15)[0]
        flat_candidate = editorial.build_candidates(flat, min_len_s=5, max_len_s=30,
                                                    target_len_s=15)[0]
        self.assertGreater(hook_candidate["editorial"]["components"]["hook"],
                           flat_candidate["editorial"]["components"]["hook"])


class CutPlanTests(unittest.TestCase):
    def _words(self):
        words = []
        words += timed_words("We start the edit now and keep going.", 0.0, 0.3, 0.05)[0]
        words += timed_words("Um.", 3.3, 0.3, 0.05)[0]   # filler sentence
        words += timed_words("Then we finish it cleanly.", 5.6, 0.3, 0.05)[0]
        return words

    def test_cut_plan_removes_pauses_and_filler_without_mid_word_cuts(self):
        words = self._words()
        sentences = editorial.split_sentences([], words)
        plan = editorial.build_cut_plan(0.0, 7.2, words, sentences)
        self.assertTrue(plan["applied"])
        self.assertGreaterEqual(plan["cuts"], 1)
        self.assertGreater(plan["removed_s"], 1.5)
        # The filler sentence vanished with the pauses around it, so two
        # speech regions remain (not three).
        self.assertEqual(len(plan["keep"]), 2)
        for start, end in plan["keep"]:
            for word in words:
                self.assertFalse(word["start"] + 0.03 < start < word["end"] - 0.03,
                                 f"cut starts inside {word['word']!r}")
                self.assertFalse(word["start"] + 0.03 < end < word["end"] - 0.03,
                                 f"cut ends inside {word['word']!r}")

    def test_cut_plan_leaves_a_clip_intact_when_it_would_remove_too_much(self):
        words = timed_words("Start.", 0.0, 0.3, 0.05)[0]
        words += timed_words("End.", 3.9, 0.3, 0.05)[0]
        plan = editorial.build_cut_plan(0.0, 4.2, words)
        self.assertFalse(plan["applied"])
        self.assertEqual(plan["keep"], [[0.0, 4.2]])
        self.assertEqual(plan["removed_s"], 0.0)

    def test_cut_plan_removes_a_long_dead_air_gap_even_when_it_is_most_of_the_clip(self):
        # A real clip: 6s of talk, 12s of the speaker searching in silence,
        # then 6s of talk. Refusing the cut (the old >45% guard) published the
        # dead air untouched; removing it is exactly the intended edit.
        words = timed_words("Here is the first half of the story.", 0.0)[0]
        words += timed_words("And here is how the story ends.", 18.0)[0]
        plan = editorial.build_cut_plan(0.0, 24.0, words)
        self.assertTrue(plan["applied"])
        self.assertEqual(len(plan["keep"]), 2)
        self.assertGreater(plan["removed_s"], 10.0)
        self.assertGreaterEqual(plan["kept_s"], 6.0)

    def test_cut_plan_is_a_no_op_when_there_are_no_words(self):
        plan = editorial.build_cut_plan(10.0, 20.0, [])
        self.assertFalse(plan["applied"])
        self.assertEqual(plan["keep"], [[10.0, 20.0]])

    def test_remap_offsets_words_by_the_removed_material(self):
        words = [
            {"word": "one", "start": 0.2, "end": 0.5},
            {"word": "two", "start": 5.5, "end": 5.9},
        ]
        remapped = editorial.remap_words(words, [[0.0, 2.0], [5.0, 7.0]])
        self.assertEqual([w["word"] for w in remapped], ["one", "two"])
        self.assertAlmostEqual(remapped[1]["start"], 2.5)  # 3s removed before it
        self.assertAlmostEqual(remapped[1]["end"], 2.9)

    def test_remap_clips_words_at_cut_edges(self):
        words = [{"word": "boundary", "start": 1.8, "end": 2.4}]
        remapped = editorial.remap_words(words, [[0.0, 2.0], [2.5, 4.0]])
        self.assertEqual(len(remapped), 1)
        self.assertAlmostEqual(remapped[0]["start"], 1.8)
        self.assertAlmostEqual(remapped[0]["end"], 2.0)


if __name__ == "__main__":
    unittest.main()
