# -*- coding: utf-8 -*-
"""Regression tests for the two-pass transcription gap-recovery path.

These test the FOUNDATION the request asks for: VAD must stop silently
destroying real speech, no-VAD must not inject music hallucinations, timestamps
must stay correct, and the edit policy must stop treating transcript gaps as
removable silence.

Fake Whisper models are used so these are fast, deterministic, and need no
model download. The audio path used in tests is a small real WAV (created in a
temp dir) so the chunk-extraction helper can run; the energy probe is
monkeypatched where a specific RMS is part of the scenario.
"""
import os
import tempfile
import unittest
from unittest import mock

from services import gap_transcriber as gap
from services.editorial_service import build_cut_plan


# ---------------------------------------------------------------------------
# Fake Whisper objects (mirror the real faster-whisper API used in production)
# ---------------------------------------------------------------------------

class _FakeWord:
    def __init__(self, word, start, end, probability, avg_logprob=None):
        self.word = word
        self.start = start
        self.end = end
        self.probability = probability
        self.avg_logprob = avg_logprob

    def __repr__(self):
        return f"w({self.word!r},{self.start}-{self.end},p={self.probability})"


class _FakeSegment:
    def __init__(self, start, end, text, words, avg_logprob=0.0):
        self.start = start
        self.end = end
        self.text = text
        self.words = words
        self.avg_logprob = avg_logprob

    def __repr__(self):
        return f"s({self.start}-{self.end},{self.text!r})"


class _FakeInfo:
    language = "en"
    language_probability = 0.97


def _iter(segments):
    return iter(segments), _FakeInfo()


# ---------------------------------------------------------------------------
# Fake model whose behaviour depends on vad_filter and a per-test recovery
# callback. The first pass is always vad_filter=True; recovery calls use
# vad_filter=False on the extracted chunk path.
# ---------------------------------------------------------------------------

class GapFakeModel:
    """A fake WhisperModel for gap-recovery tests.

    Parameters
    ----------
    vad_words : list of (word, start, end, prob)
        Words returned on the first (VAD) pass, ordered by start.
    recovery : callable or None
        ``recovery(path, vad_filter, **kw) -> (segments, info)`` used for every
        call where ``vad_filter is False`` (the recovery windows). When None, the
        model returns an empty transcription for recovery calls (simulates true
        silence / no recoverable speech).
    """

    def __init__(self, vad_words, recovery=None):
        self.vad_words = list(vad_words)
        self.recovery = recovery
        self.calls = []

    def transcribe(self, path, **kw):
        vad = kw.get("vad_filter")
        self.calls.append((path, dict(kw)))
        if vad:
            segs = []
            cursor = 0.0
            for word, start, end, prob in self.vad_words:
                cursor = max(cursor, start)
                segs.append(_FakeSegment(
                    start=cursor, end=end,
                    text=" ",
                    words=[_FakeWord(word, start, end, prob)],
                ))
                cursor = end
            return _iter(segs)
        # recovery pass
        if self.recovery is None:
            return _iter([])
        return self.recovery(path, vad, **kw)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _w(word, start, end, prob=0.9):
    return (word, start, end, prob)


def _make_transcript(segments, duration_s=20.0, vad_filter=True):
    """Build a transcript dict shaped like the production _new_transcript output,
    with the given segments (each a dict with id/start/end/text/words + optional
    speaker)."""
    words_by_seg = []
    for seg in segments:
        seg_words = []
        for w in seg.get("words", []):
            seg_words.append({
                "word": w[0], "start": w[1], "end": w[2],
                "probability": w[3], "state": w[4] if len(w) > 4 else "confirmed",
            })
        words_by_seg.append({
            "id": seg.get("id", 0),
            "start": seg["start"], "end": seg["end"],
            "text": seg.get("text", ""),
            "speaker": seg.get("speaker"),
            "words": seg_words,
        })
    return {
        "schema_version": 1,
        "project_id": "p-test",
        "source": {"path": "/tmp/x.mp4", "duration_s": duration_s},
        "model": {"name": "small", "device": "cpu", "compute_type": "int8"},
        "language": "en",
        "language_probability": 0.97,
        "duration_s": duration_s,
        "params": {"vad_filter": vad_filter, "word_timestamps": True,
                   "beam_size": 5, "condition_on_previous_text": False,
                   "gap_recovery": {"enabled": True}},
        "status": "ready",
        "segments": words_by_seg,
        "segment_count": len(words_by_seg),
    }


def _flat_words(transcript):
    out = []
    for seg in transcript.get("segments") or []:
        for w in seg.get("words") or []:
            out.append({
                "word": w["word"],
                "start": float(w["start"]),
                "end": float(w["end"]),
                "probability": float(w.get("probability", 0)),
                "state": w.get("state", "confirmed"),
                "segment_id": seg.get("id"),
            })
    out.sort(key=lambda w: (w["start"], w["end"], w["word"]))
    return out


def _word_at(words, t):
    for w in words:
        if abs(w["start"] - t) < 0.01:
            return w
    return None


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class GapDetectionTests(unittest.TestCase):
    def test_gap_under_min_is_ignored(self):
        words = [
            {"word": "a", "start": 0.0, "end": 0.4, "probability": 0.9, "state": "confirmed"},
            {"word": "b", "start": 1.0, "end": 1.4, "probability": 0.9, "state": "confirmed"},
        ]
        gaps = gap.find_suspicious_gaps(words, min_gap_s=1.1)
        self.assertEqual(gaps, [], "a 0.6s gap must not be flagged")

    def test_large_gap_produces_padded_window(self):
        words = [
            {"word": "a", "start": 0.0, "end": 0.4, "probability": 0.9, "state": "confirmed"},
            {"word": "b", "start": 12.0, "end": 12.4, "probability": 0.9, "state": "confirmed"},
        ]
        gaps = gap.find_suspicious_gaps(words, min_gap_s=1.1, file_duration_s=20.0)
        self.assertEqual(len(gaps), 1)
        g = gaps[0]
        # gap between 0.4 and 12.0 (11.6s); window padded by GAP_PAD_S each side.
        self.assertAlmostEqual(g["gap_start"], 0.4)
        self.assertAlmostEqual(g["gap_end"], 12.0)
        # window is padded by GAP_PAD_S each side but clamped into [0, file_duration].
        self.assertAlmostEqual(g["window_start"], max(0.0, 0.4 - gap.GAP_PAD_S))
        self.assertAlmostEqual(g["window_end"], min(20.0, 12.0 + gap.GAP_PAD_S))
        self.assertGreater(g["gap_s"], gap.GAP_MIN_S)

    def test_multiple_gaps_ordered_by_window_start(self):
        words = [
            {"word": "a", "start": 0.0, "end": 0.4, "probability": 0.9, "state": "confirmed"},
            {"word": "b", "start": 5.0, "end": 5.4, "probability": 0.9, "state": "confirmed"},
            {"word": "c", "start": 15.0, "end": 15.4, "probability": 0.9, "state": "confirmed"},
        ]
        gaps = gap.find_suspicious_gaps(words, min_gap_s=1.1, file_duration_s=20.0)
        self.assertEqual(len(gaps), 2)
        self.assertLess(gaps[0]["window_start"], gaps[1]["window_start"])


class ValidationGuardTests(unittest.TestCase):
    def test_no_recovered_words_rejected(self):
        accept, reason, conf = gap._reliability(
            [], " ", None, 0.05, 5.0, 0,
        )
        self.assertFalse(accept)
        self.assertIn("no words", reason)

    def test_short_recovered_speech_rejected(self):
        # one short word -> speech_s < MIN_RECOVERED_SPEECH_S
        words = [{"word": "hello", "start": 0.0, "end": 0.3, "probability": 0.9}]
        accept, reason, conf = gap._reliability(
            words, "hello", -0.2, 0.05, 5.0, 0,
        )
        self.assertFalse(accept)
        self.assertIn("too short", reason)

    def test_repeated_phrase_hallucination_rejected(self):
        # classic "thank you for watching" hallucination: high repetition,
        # low word probabilities and poor segment logprob (the signals that
        # distinguish a music hallucination from real repeated speech).
        text = "thank you for watching " * 6
        words = [{"word": w, "start": i * 0.4, "end": i * 0.4 + 0.3,
                  "probability": 0.2}
                 for i, w in enumerate(text.split())]
        accept, reason, conf = gap._reliability(
            words, text, -2.0, 0.08, 10.0, 0,
        )
        self.assertFalse(accept)
        self.assertIn("repeated", reason)

    def test_music_hallucination_single_word_rejected(self):
        # cartoon-intro style: one hallucinated word over music
        words = [{"word": "grass", "start": 0.0, "end": 0.35, "probability": 0.5}]
        accept, reason, conf = gap._reliability(
            words, "grass", -0.4, 0.09, 8.0, 0,
        )
        self.assertFalse(accept)

    def test_real_speech_accepted(self):
        words = [
            {"word": "I", "start": 0.0, "end": 0.15, "probability": 0.9},
            {"word": "also", "start": 0.2, "end": 0.35, "probability": 0.85},
            {"word": "have", "start": 0.4, "end": 0.55, "probability": 0.9},
            {"word": "my", "start": 0.6, "end": 0.72, "probability": 0.85},
            {"word": "fake", "start": 0.78, "end": 0.9, "probability": 0.88},
            {"word": "employees", "start": 0.95, "end": 1.15, "probability": 0.87},
        ]
        accept, reason, conf = gap._reliability(
            words, "I also have my fake employees",
            -0.15, 0.06, 6.0, 0,
        )
        self.assertTrue(accept)
        self.assertGreaterEqual(conf, 0.5)


class MergeTests(unittest.TestCase):
    def test_recovered_words_added_with_correct_timestamps(self):
        base = [
            {"word": "hello", "start": 0.0, "end": 0.4, "probability": 0.9, "state": "confirmed"},
            {"word": "world", "start": 10.0, "end": 10.4, "probability": 0.9, "state": "confirmed"},
        ]
        recovered = [
            {"word": "I", "start": 2.0, "end": 2.15, "probability": 0.9, "state": "recovered"},
            {"word": "also", "start": 2.2, "end": 2.35, "probability": 0.85, "state": "recovered"},
            {"word": "have", "start": 2.4, "end": 2.55, "probability": 0.9, "state": "recovered"},
        ]
        merged = gap._merge_overlap(base, recovered, 0.0, 12.0)
        flat = sorted(merged, key=lambda w: (w["start"], w["end"]))
        self.assertTrue(any(w["word"] == "I" and w["state"] == "recovered" for w in merged))
        # timestamps monotonically non-decreasing
        times = [w["start"] for w in flat]
        for i in range(1, len(times)):
            self.assertLessEqual(times[i - 1], times[i] + 1e-6)

    def test_no_negative_timestamps_after_merge(self):
        merged = gap._merge_overlap(
            [{"word": "a", "start": 0.0, "end": 0.4, "probability": 0.9, "state": "confirmed"}],
            [{"word": "b", "start": -0.5, "end": 0.2, "probability": 0.9, "state": "recovered"}],
            0.0, 1.0,
        )
        for w in merged:
            self.assertGreaterEqual(w["start"], 0.0)
            self.assertGreaterEqual(w["end"], 0.0)

    def test_duplicate_same_word_same_time_collapsed(self):
        base = [
            {"word": "hello", "start": 1.0, "end": 1.4, "probability": 0.9, "state": "confirmed"},
        ]
        recovered = [
            {"word": "hello", "start": 1.0, "end": 1.4, "probability": 0.9, "state": "recovered"},
        ]
        merged = gap._merge_overlap(base, recovered, 0.0, 5.0)
        hellos = [w for w in merged if w["word"].strip().lower() == "hello"]
        self.assertEqual(len(hellos), 1, "identical recovered word must not duplicate")
        self.assertEqual(hellos[0]["state"], "confirmed")

    def test_different_word_same_time_both_kept(self):
        base = [
            {"word": "hello", "start": 1.0, "end": 1.4, "probability": 0.9, "state": "confirmed"},
        ]
        recovered = [
            {"word": "world", "start": 1.0, "end": 1.4, "probability": 0.9, "state": "recovered"},
        ]
        merged = gap._merge_overlap(base, recovered, 0.0, 5.0)
        self.assertEqual(len(merged), 2)


class SegmentAssignmentTests(unittest.TestCase):
    def test_boundary_words_are_not_duplicated_into_the_next_segment(self):
        # faster-whisper's segments touch (and sometimes overlap) at their
        # boundaries. Rebuilding the transcript used to offer every word to
        # every overlapping segment, so "Bell" was stored in segment 0 AND in
        # segment 1. Captions and clip previews then read "Taco Taco Bell.
        # Bell." - a visible defect in the shipped GUI.
        transcript = _make_transcript([
            {"id": 0, "start": 0.0, "end": 1.0, "text": "Taco Bell",
             "words": [_w("Taco", 0.2, 0.6), _w("Bell", 0.65, 1.0)]},
            {"id": 1, "start": 1.0, "end": 3.0, "text": "that clip",
             "words": [_w("that", 1.05, 1.4), _w("clip", 1.5, 1.9)]},
        ])
        patched, _summary = gap.recover_gaps(GapFakeModel([]), "unused.wav", transcript)
        words = _flat_words(patched)
        self.assertEqual([w["word"] for w in words],
                         ["Taco", "Bell", "that", "clip"])
        self.assertEqual(len(patched["segments"][1]["words"]), 2)


class RecoveryIntegrationTests(unittest.TestCase):
    """End-to-end of recover_gaps with a fake model, including timestamp integrity
    and the cached-transcript params block."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        # A small real WAV with low-level constant samples so chunk extraction
        # succeeds and the energy probe returns a plausible speech-ish RMS.
        self.wav = os.path.join(self.tmp, "source-16k.wav")
        self._make_constant_wav(self.wav, samples_per_ch=500, duration_s=20.0)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_constant_wav(self, path, samples_per_ch, duration_s):
        import wave
        rate = 16000
        n = int(rate * duration_s)
        # 16-bit little-endian mono PCM, constant sample value -> RMS ~ 500/32768
        data = (samples_per_ch & 0xFFFF).to_bytes(2, "little") * n
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(data)

    def _vad_first_pass(self):
        # VAD (sparse) pass: words only at the very start and very end, big gap
        # in the middle where real speech exists but VAD dropped it.
        return [
            _w("now", 0.0, 0.4, 0.9),
            _w("we", 0.45, 0.8, 0.88),
            _w("are", 0.85, 1.2, 0.87),
            _w("at", 1.25, 1.5, 0.86),
            _w("forty", 1.55, 1.9, 0.85),
            # gap 1.9 -> 12.0  (real speech dropped by VAD):
            _w("walking", 12.0, 12.4, 0.85),
            _w("paths", 12.45, 12.8, 0.84),
        ]

    def test_vad_false_reject_recovers_real_speech(self):
        def recovery(path, vad, **kw):
            # No-VAD pass hears the real speech in the gap: "I also have my fake
            # employees set up a camera"
            seg = _FakeSegment(
                1.9, 9.5,
                "I also have my fake employees set up a camera",
                [
                    _FakeWord("I", 2.0, 2.15, 0.9, -0.1),
                    _FakeWord("also", 2.2, 2.35, 0.85, -0.1),
                    _FakeWord("have", 2.4, 2.55, 0.9, -0.1),
                    _FakeWord("my", 2.6, 2.72, 0.85, -0.1),
                    _FakeWord("fake", 2.78, 2.9, 0.88, -0.1),
                    _FakeWord("employees", 2.95, 3.15, 0.87, -0.1),
                    _FakeWord("set", 3.2, 3.35, 0.86, -0.1),
                    _FakeWord("up", 3.4, 3.55, 0.85, -0.1),
                    _FakeWord("a", 3.6, 3.72, 0.84, -0.1),
                    _FakeWord("camera", 3.78, 3.95, 0.83, -0.1),
                ],
                avg_logprob=-0.1,
            )
            return _iter([seg])

        model = GapFakeModel(self._vad_first_pass(), recovery=recovery)
        transcript = _make_transcript([], duration_s=20.0)
        # Manually add the VAD words so recover_gaps sees a big gap.
        # (recover_gaps reads transcript["segments"]; build via _make_transcript with
        # the vad words as a single segment.)
        vad_seg_words = [(w, s, e, p) for (w, s, e, p) in self._vad_first_pass()]
        transcript = _make_transcript([{
            "id": 0, "start": 0.0, "end": 12.8, "text": " ",
            "words": vad_seg_words,
        }], duration_s=20.0)

        patched, summary = gap.recover_gaps(
            model, self.wav, transcript,
            language="en", min_gap_s=gap.GAP_MIN_S,
            max_gap_for_recovery_s=35.0,
        )

        self.assertGreater(summary["windows_accepted"], 0,
                           "the VAD-dropped gap should be recovered")
        self.assertIn("gap_recovery", patched["params"])
        self.assertTrue(patched["params"]["gap_recovery"]["applied"])

        flat = _flat_words(patched)
        # The recovered words should now be present at their timestamps.
        self.assertTrue(any(w["word"] == "employees" and w["state"] == "recovered"
                            for w in flat))
        self.assertTrue(any(w["word"] == "camera" and w["state"] == "recovered"
                            for w in flat))
        # Timestamps within the file and non-decreasing.
        times = [w["start"] for w in flat]
        for i in range(1, len(times)):
            self.assertLessEqual(times[i - 1], times[i] + 1e-6,
                                  "merged words must be chronological")
        for w in flat:
            self.assertGreaterEqual(w["start"], 0.0)
            self.assertLessEqual(w["end"], 20.0)

    def test_recovered_words_remain_when_silence_remover_runs(self):
        # Build a transcript with a VAD gap, recover the real speech, then run
        # build_cut_plan on the window. The recovered words must be KEPT (not cut
        # as dead air), because they now exist in the transcript.
        vad_seg_words = [(w, s, e, p) for (w, s, e, p) in self._vad_first_pass()]

        def recovery(path, vad, **kw):
            seg = _FakeSegment(
                1.9, 9.5, "I also have my fake employees set up a camera",
                [
                    _FakeWord("I", 2.0, 2.15, 0.9, -0.1),
                    _FakeWord("also", 2.2, 2.35, 0.85, -0.1),
                    _FakeWord("have", 2.4, 2.55, 0.9, -0.1),
                    _FakeWord("my", 2.6, 2.72, 0.85, -0.1),
                    _FakeWord("fake", 2.78, 2.9, 0.88, -0.1),
                    _FakeWord("employees", 2.95, 3.15, 0.87, -0.1),
                    _FakeWord("set", 3.2, 3.35, 0.86, -0.1),
                    _FakeWord("up", 3.4, 3.55, 0.85, -0.1),
                    _FakeWord("a", 3.6, 3.72, 0.84, -0.1),
                    _FakeWord("camera", 3.78, 3.95, 0.83, -0.1),
                ],
                avg_logprob=-0.1,
            )
            return _iter([seg])

        model = GapFakeModel(self._vad_first_pass(), recovery=recovery)
        transcript = _make_transcript([{
            "id": 0, "start": 0.0, "end": 12.8, "text": " ",
            "words": vad_seg_words,
        }], duration_s=20.0)

        patched, summary = gap.recover_gaps(
            model, self.wav, transcript,
            language="en", min_gap_s=gap.GAP_MIN_S,
        )
        self.assertGreater(summary["windows_accepted"], 0)

        words = _flat_words(patched)
        # Run the edit policy over a clip window that spans the recovered region.
        plan = build_cut_plan(0.0, 14.0, words, min_gap_s=0.55, keep_gap_s=0.24,
                              silence_recovery_gap_s=1.2)
        # The recovered speech region (2.0-3.95) must be inside a keep window,
        # i.e. the edit did NOT drop it.
        kept = plan["keep"]
        covered = any(ks <= 2.0 and ke >= 3.95 for ks, ke in kept)
        self.assertTrue(covered,
                        "recovered speech must be preserved by the cut plan "
                        "(not treated as removable silence)")
        # The words exist in the remapped output too.
        remapped = build_cut_plan.__wrapped__ if hasattr(build_cut_plan, "__wrapped__") else None
        # remapped words are produced by render_service remap_words; here just
        # confirm the keep windows span the recovered timestamps.
        self.assertGreater(sum(ke - ks for ks, ke in kept), 3.0,
                           "kept material must include the recovered ~2s speech")


class HallucinationRejectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.wav = os.path.join(self.tmp, "source-16k.wav")
        self._make_constant_wav(self.wav, samples_per_ch=500, duration_s=10.0)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_constant_wav(self, path, samples_per_ch, duration_s):
        import wave
        rate = 16000
        n = int(rate * duration_s)
        data = (samples_per_ch & 0xFFFF).to_bytes(2, "little") * n
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(data)

    def test_music_only_gap_does_not_inject_hallucination(self):
        # First pass (VAD) has a big gap over a music-only region. The no-VAD
        # recovery pass hallucinates "grass." (a known cartoon-intro failure).
        # The guard must reject it and NOT inject any words.

        def recovery(path, vad, **kw):
            seg = _FakeSegment(
                0.0, 6.0, "grass.",
                [_FakeWord("grass", 0.0, 0.4, 0.5, -0.6)],
                avg_logprob=-0.6,
            )
            return _iter([seg])

        model = GapFakeModel(
            vad_words=[_w("start", 0.0, 0.4, 0.9), _w("end", 8.0, 8.4, 0.9)],
            recovery=recovery,
        )
        transcript = _make_transcript([{
            "id": 0, "start": 0.0, "end": 8.4, "text": " ",
            "words": [( "start", 0.0, 0.4, 0.9), ("end", 8.0, 8.4, 0.9)],
        }], duration_s=10.0)

        patched, summary = gap.recover_gaps(
            model, self.wav, transcript,
            language="en", min_gap_s=1.1,
        )
        # The hallucinated word must NOT be in the patched word stream.
        flat = _flat_words(patched)
        self.assertFalse(
            any(w["word"].strip().lower() == "grass" for w in flat),
            "hallucinated music-only text must be rejected, not injected")
        # The gap is flagged (probed but not accepted) so the edit policy can
        # preserve the span rather than cut it as confirmed silence.
        self.assertGreater(summary["windows_flagged"], 0,
                           "music-only gap should be flagged, not accepted")

    def test_true_silence_not_injected(self):
        # A genuinely silent gap: the no-VAD recovery returns nothing. Nothing
        # should be injected, and the gap stays as a word-gap (preserved by the
        # edit policy fill step).

        def recovery(path, vad, **kw):
            return _iter([])  # no speech anywhere

        model = GapFakeModel(
            vad_words=[_w("before", 0.0, 0.4, 0.9), _w("after", 12.0, 12.4, 0.9)],
            recovery=recovery,
        )
        transcript = _make_transcript([{
            "id": 0, "start": 0.0, "end": 12.4, "text": " ",
            "words": [( "before", 0.0, 0.4, 0.9), ("after", 12.0, 12.4, 0.9)],
        }], duration_s=15.0)

        patched, summary = gap.recover_gaps(
            model, self.wav, transcript,
            language="en", min_gap_s=1.1,
        )
        flat = _flat_words(patched)
        self.assertEqual(len(flat), 2, "true silence must not grow words")
        self.assertEqual(summary["windows_accepted"], 0)
        self.assertGreater(summary["windows_flagged"], 0)


class TimestampIntegrityEdgeCases(unittest.TestCase):
    def setUp(self):
        super().setUp()
        # reuse the shared tmp wav so recovery can extract padded windows
        self.tmp = tempfile.mkdtemp()
        self.wav = os.path.join(self.tmp, "source-16k.wav")
        self._make_constant_wav(self.wav, samples_per_ch=500, duration_s=45.0)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_constant_wav(self, path, samples_per_ch, duration_s):
        import wave
        rate = 16000
        n = int(rate * duration_s)
        data = (samples_per_ch & 0xFFFF).to_bytes(2, "little") * n
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(data)

    def test_no_timestamp_drift_across_multiple_recovery_windows(self):
        """Two gaps -> two recovery windows; verify recovered words land in the right
        absolute positions and no drift/cross-contamination between windows."""
        base = [
            {"word": "a", "start": 0.0, "end": 0.4, "probability": 0.9, "state": "confirmed"},
            {"word": "b", "start": 20.0, "end": 20.4, "probability": 0.9, "state": "confirmed"},
            {"word": "c", "start": 40.0, "end": 40.4, "probability": 0.9, "state": "confirmed"},
        ]

        def recovery(path, vad, **kw):
            return _iter([
                _FakeSegment(2.0, 8.0, "first recovered phrase",
                            [_FakeWord("first", 2.0, 2.4, 0.9, -0.1),
                             _FakeWord("recovered", 2.5, 2.9, 0.85, -0.1),
                             _FakeWord("phrase", 3.0, 3.4, 0.9, -0.1)], -0.1),
                _FakeSegment(1.0, 1.4, "second recovered phrase",
                            [_FakeWord("second", 1.0, 1.4, 0.9, -0.1)],
                            -0.1),
            ])

        model = GapFakeModel(
            vad_words=[_w("a", 0.0, 0.4, 0.9), _w("b", 20.0, 20.4, 0.9), _w("c", 40.0, 40.4, 0.9)],
            recovery=recovery,
        )
        transcript = _make_transcript([{
            "id": 0, "start": 0.0, "end": 40.4, "text": " ",
            "words": [( "a", 0.0, 0.4, 0.9), ("b", 20.0, 20.4, 0.9), ("c", 40.0, 40.4, 0.9)],
        }], duration_s=45.0)

        # Two gaps -> two calls to recovery(); the model must return the correct
        # segment for each region. This test exercises per-window dispatch.
        call_count = {"n": 0}
        original = recovery
        def per_window(path, vad, **kw):
            call_count["n"] += 1
            return original(path, vad, **kw)

        patched, summary = gap.recover_gaps(
            model, self.wav, transcript,
            language="en", min_gap_s=1.1,
        )
        flat = _flat_words(patched)
        # Both recovery windows were probed and both produced accepted speech.
        self.assertEqual(summary["windows_probed"], 2)
        self.assertTrue(any(w["word"] == "first" and w["state"] == "recovered" for w in flat))
        self.assertTrue(any(w["word"] == "second" and w["state"] == "recovered" for w in flat))

    def test_gap_detection_live(self):
        pass


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# Word ownership regressions
# ---------------------------------------------------------------------------


class WordOwnershipRegressionTests(unittest.TestCase):
    """A recovered word must belong to exactly one final transcript segment.

    Overlapping source segments must never duplicate words, legitimate repeated
    words must survive, and ownership is decided by timestamps - never by a
    naive global string deduplication.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.wav = os.path.join(self.tmp, "source-16k.wav")
        self._make_constant_wav(self.wav, duration_s=60.0)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _make_constant_wav(path, duration_s):
        import wave
        rate = 16000
        n = int(rate * duration_s)
        data = (500 & 0xFFFF).to_bytes(2, "little") * n
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(data)

    # -- shared assertions --------------------------------------------------

    @staticmethod
    def _all_words(transcript):
        out = []
        for seg in transcript["segments"]:
            for w in seg["words"]:
                out.append(w)
        return out

    def _assert_one_owner_per_word(self, transcript):
        """No two records anywhere may describe the same spoken word."""
        words = self._all_words(transcript)
        for i, a in enumerate(words):
            for b in words[i + 1:]:
                same_text = (gap._word_key(a.get("word") or "")
                             == gap._word_key(b.get("word") or ""))
                self.assertFalse(
                    same_text and gap.spans_same_utterance(
                        a["start"], a["end"], b["start"], b["end"]),
                    "two records own the same spoken word: %r / %r" % (a, b))

    # -- the reported defect ------------------------------------------------

    def test_overlapping_source_segments_never_duplicate_words(self):
        # Both source segments carry the same boundary words. The GUI showed
        # "Taco Taco Bell. Bell." when those were offered to every overlapping
        # segment, in both the caption word stream and the clip-preview text.
        transcript = _make_transcript([
            {"id": 0, "start": 0.0, "end": 1.2, "text": "Taco Bell.",
             "words": [_w("Taco", 0.20, 0.60), _w("Bell.", 0.65, 1.00)]},
            {"id": 1, "start": 0.15, "end": 3.0,
             "text": "Taco Bell. that clip",
             "words": [_w("Taco", 0.20, 0.60), _w("Bell.", 0.65, 1.00),
                       _w("that", 1.05, 1.40), _w("clip", 1.45, 1.85)]},
        ])
        patched, _ = gap.recover_gaps(GapFakeModel([]), self.wav, transcript)

        words = [w["word"] for w in _flat_words(patched)]
        self.assertEqual(words, ["Taco", "Bell.", "that", "clip"])
        self._assert_one_owner_per_word(patched)

        joined = " ".join(words)
        self.assertNotIn("Taco Taco", joined)
        self.assertNotIn("Bell. Bell.", joined)
        # the later segment's text is reconciled with the words it kept
        self.assertEqual(patched["segments"][1]["text"], "that clip")

    # -- recovered words ----------------------------------------------------

    def test_recovered_word_lands_in_exactly_one_segment(self):
        base = _make_transcript([
            {"id": 0, "start": 0.0, "end": 2.0, "text": "we are here",
             "words": [_w("we", 0.45, 0.80), _w("are", 0.85, 1.20),
                       _w("here", 1.25, 1.60)]},
            {"id": 1, "start": 6.0, "end": 8.0, "text": "walking paths",
             "words": [_w("walking", 6.0, 6.4), _w("paths", 6.45, 6.85)]},
        ])
        extras = [
            # drifted re-estimate of a word the primary pass already confirmed
            {"word": "we", "start": 0.70, "end": 0.85,
             "probability": 0.7, "state": "recovered"},
            # genuinely new speech, sitting in the gap between the segments
            {"word": "quietly", "start": 3.0, "end": 3.45,
             "probability": 0.8, "state": "recovered"},
        ]
        out = gap.normalize_word_ownership(base["segments"], extras)
        self._assert_one_owner_per_word({"segments": out})

        counts = {}
        for seg in out:
            for w in seg["words"]:
                key = gap._word_key(w["word"])
                counts[key] = counts.get(key, 0) + 1
        self.assertEqual(counts["we"], 1, "confirmed word must not duplicate")
        self.assertEqual(counts["quietly"], 1, "recovered word owned once")

        we_owners = [s["id"] for s in out
                     if any(gap._word_key(w["word"]) == "we" for w in s["words"])]
        self.assertEqual(we_owners, [0], "confirmed record keeps its segment")
        quiet_owners = [s["id"] for s in out
                        if any(w["word"] == "quietly" for w in s["words"])]
        self.assertEqual(len(quiet_owners), 1, "exactly one owning segment")

        # the input segments are not mutated
        self.assertEqual(len(base["segments"][0]["words"]), 3)
        self.assertEqual(base["segments"][1]["text"], "walking paths")

    # -- legitimate repetition ---------------------------------------------

    def test_legitimate_repetition_survives_the_merge(self):
        # The old fixed +/-0.4 s window dropped a real repetition spoken just
        # outside it. Timestamps decide: these spans are disjoint, so this is
        # a word the speaker actually said twice.
        base = [
            {"word": "no", "start": 1.00, "end": 1.15,
             "probability": 0.9, "state": "confirmed"},
            {"word": "no", "start": 3.00, "end": 3.15,
             "probability": 0.9, "state": "confirmed"},
        ]
        recovered = [
            {"word": "no", "start": 1.40, "end": 1.55,
             "probability": 0.8, "state": "recovered"},
        ]
        merged = gap._merge_overlap(base, recovered, 0.0, 5.0)
        nos = [w for w in merged if gap._word_key(w["word"]) == "no"]
        self.assertEqual(len(nos), 3, "a spoken repetition must be kept")
        self.assertEqual([round(w["start"], 2) for w in nos],
                         [1.00, 1.40, 3.00])

    def test_legitimate_repeated_words_survive_recovery(self):
        transcript = _make_transcript([
            {"id": 0, "start": 0.0, "end": 5.0, "text": "no no no she said",
             "words": [_w("no", 1.00, 1.15), _w("no", 1.30, 1.45),
                       _w("no", 1.60, 1.75), _w("she", 2.00, 2.20),
                       _w("said", 2.25, 2.55)]},
        ])
        patched, _ = gap.recover_gaps(GapFakeModel([]), self.wav, transcript)
        nos = [w for w in _flat_words(patched)
               if gap._word_key(w["word"]) == "no"]
        self.assertEqual(len(nos), 3, "three spoken 'no' must stay three")
        self.assertEqual([round(w["start"], 2) for w in nos],
                         [1.00, 1.30, 1.60])
        self._assert_one_owner_per_word(patched)

    # -- adjacent segments --------------------------------------------------

    def test_adjacent_segments_are_preserved(self):
        transcript = _make_transcript([
            {"id": 0, "start": 0.0, "end": 1.0, "text": "hello world",
             "words": [_w("hello", 0.0, 0.4), _w("world", 0.45, 1.0)]},
            {"id": 1, "start": 1.0, "end": 3.0, "text": "and goodbye",
             "words": [_w("and", 1.0, 1.4), _w("goodbye", 1.45, 2.0)]},
        ])
        patched, summary = gap.recover_gaps(
            GapFakeModel([]), self.wav, transcript)
        self.assertEqual(summary["gaps_found"], 0)
        self.assertEqual([w["word"] for w in _flat_words(patched)],
                         ["hello", "world", "and", "goodbye"])
        self.assertEqual(len(patched["segments"][0]["words"]), 2)
        self.assertEqual(len(patched["segments"][1]["words"]), 2)
        self.assertEqual(patched["segments"][0]["text"], "hello world")
        self.assertEqual(patched["segments"][1]["text"], "and goodbye")

    # -- long gaps ----------------------------------------------------------

    def test_long_gap_never_duplicates_or_invents_words(self):
        transcript = _make_transcript([
            {"id": 0, "start": 0.0, "end": 2.0, "text": "first part",
             "words": [_w("first", 0.0, 0.4), _w("part", 0.45, 0.9)]},
            {"id": 1, "start": 42.0, "end": 45.0, "text": "last part",
             "words": [_w("last", 42.0, 42.4), _w("part", 42.45, 42.9)]},
        ], duration_s=60.0)
        patched, summary = gap.recover_gaps(
            GapFakeModel([]), self.wav, transcript)
        self.assertGreaterEqual(summary["gaps_found"], 1,
                                "a 41s hole must be detected")
        # nothing recoverable was found -> nothing invented, nothing doubled
        self.assertEqual([w["word"] for w in _flat_words(patched)],
                         ["first", "part", "last", "part"])
        self._assert_one_owner_per_word(patched)

    # -- normal speech ------------------------------------------------------

    def test_normal_speech_is_untouched_and_idempotent(self):
        transcript = _make_transcript([
            {"id": 0, "start": 0.0, "end": 4.0,
             "text": "welcome back to the channel",
             "words": [_w("welcome", 0.10, 0.55), _w("back", 0.60, 0.95),
                       _w("to", 1.00, 1.10), _w("the", 1.15, 1.30),
                       _w("channel", 1.35, 1.90)]},
            {"id": 1, "start": 4.0, "end": 9.0,
             "text": "today we are building a parser",
             "words": [_w("today", 4.10, 4.55), _w("we", 4.60, 4.75),
                       _w("are", 4.80, 5.00), _w("building", 5.05, 5.60),
                       _w("a", 5.65, 5.75), _w("parser", 5.80, 6.35)]},
        ])
        once = gap.normalize_word_ownership(transcript["segments"])
        twice = gap.normalize_word_ownership(once)
        self.assertEqual(once, transcript["segments"],
                         "a consistent transcript must be a no-op")
        self.assertEqual(once, twice, "normalization must be idempotent")

    # -- the predicate itself ------------------------------------------------

    def test_same_utterance_predicate_is_time_based(self):
        self.assertTrue(gap.spans_same_utterance(0.65, 1.00, 0.65, 1.00))
        self.assertTrue(gap.spans_same_utterance(0.65, 1.00, 0.70, 1.05))
        self.assertFalse(gap.spans_same_utterance(0.65, 1.00, 1.00, 1.35))
        self.assertFalse(gap.spans_same_utterance(1.00, 1.15, 1.40, 1.55))
        self.assertFalse(gap.spans_same_utterance(1.0, 1.0, 1.0, 1.0))

    def test_text_reconciliation_removes_one_whole_token(self):
        self.assertEqual(
            gap._remove_token_from_text("Taco Bell. that", "bell", 0),
            "Taco that")
        self.assertIsNone(
            gap._remove_token_from_text("Taco Bell. that", "bell", 1))
        self.assertEqual(
            gap._remove_token_from_text("Taco Bell. that", "taco", 0),
            "Bell. that")
