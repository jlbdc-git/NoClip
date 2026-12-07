"""Clip candidate discovery (Phase 3).

Candidates come from NATURAL conversation boundaries - never fixed slicing:
- Strong boundaries are silence gaps between transcript segments.
- Spans between strong boundaries longer than max_len are split at their
  weakest internal gap; spans shorter than min_len are merged into a
  neighbour when the result still fits max_len.

Every candidate is scored 0-100 (heuristic by default, optional local LLM)
and deduplicated with a configurable overlap tolerance. Scores are an
INTERNAL RANKING, not a virality guarantee - the UI must show that label.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core import paths
from core.fs import atomic_replace
from core.errors import EngineError, InvalidParamsError
from services import editorial_service as editorial
from services.crop_planner import FRAMING_STYLES
from services.editorial_service import (
    TERMINAL_CHARS,
    PAYOFF_MARKERS,
    DEICTIC_OPENERS,
    SELF_CONTAINED_OPENERS,
    ABSTRACT_NOUNS,
    BACK_REFERENCE_PHRASES,
    HESITATIONS,
    DISCOURSE_MARKERS,
)

LOGGER = logging.getLogger("engine.clips")

CLIPS_SCHEMA_VERSION = 1

DEFAULT_PARAMS: Dict[str, Any] = {
    "min_len_s": 15.0,
    "max_len_s": 60.0,
    "target_len_s": 35.0,
    "boundary_gap_s": 0.6,
    "overlap_tolerance": 0.25,
    "min_text_chars": 60,
    "weights": {
        "hook": 25,
        "pacing": 20,
        "completeness": 20,
        "richness": 15,
        "length_fit": 20,
    },
    "llm_weight": 0.6,
}

_WEIGHT_KEYS = tuple(DEFAULT_PARAMS["weights"])


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ----------------------------------------------------------------------------
# Candidate generation from natural boundaries
# ----------------------------------------------------------------------------
def _segment_gaps(segments: List[Dict[str, Any]]) -> List[float]:
    return [
        max(0.0, float(segments[i + 1]["start"]) - float(segments[i]["end"]))
        for i in range(len(segments) - 1)
    ]


def _split_long_spans(
    lo: int,
    hi: int,
    segments: List[Dict[str, Any]],
    gaps: List[float],
    max_len: float,
    out: List[Tuple[int, int]],
) -> None:
    """Recursively split (lo..hi) at the weakest internal gap until it fits."""
    duration = float(segments[hi]["end"]) - float(segments[lo]["start"])
    if hi == lo or duration <= max_len:
        out.append((lo, hi))
        return
    weakest = min(range(lo, hi), key=lambda i: (gaps[i], i))
    _split_long_spans(lo, weakest, segments, gaps, max_len, out)
    _split_long_spans(weakest + 1, hi, segments, gaps, max_len, out)


def _merge_short_spans(
    spans: List[Tuple[int, int]],
    segments: List[Dict[str, Any]],
    min_len: float,
    max_len: float,
) -> List[Tuple[int, int]]:
    """Merge spans shorter than min_len into a fitting neighbour."""
    spans = list(spans)
    changed = True
    while changed and len(spans) > 1:
        changed = False
        for index, (lo, hi) in enumerate(spans):
            duration = float(segments[hi]["end"]) - float(segments[lo]["start"])
            if duration >= min_len:
                continue
            neighbours = []
            if index > 0:
                neighbours.append((index - 1, spans[index - 1][0], "before"))
            if index + 1 < len(spans):
                neighbours.append((index + 1, spans[index + 1][1], "after"))
            for other_index, other_bound, side in neighbours:
                other = spans[other_index]
                new_lo = min(lo, other[0])
                new_hi = max(hi, other[1])
                combined = float(segments[new_hi]["end"]) - float(segments[new_lo]["start"])
                if combined <= max_len:
                    spans[other_index] = (new_lo, new_hi)
                    del spans[index]
                    changed = True
                    break
            if changed:
                break
    return spans


def candidate_spans(segments: List[Dict[str, Any]], params: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Group transcript segments into clip-sized spans at natural boundaries."""
    if len(segments) < 2:
        return []
    max_len = float(params["max_len_s"])
    min_len = float(params["min_len_s"])
    gap_threshold = float(params["boundary_gap_s"])
    min_chars = int(params["min_text_chars"])

    gaps = _segment_gaps(segments)
    strong = [i for i, gap in enumerate(gaps) if gap >= gap_threshold]
    cuts = [-1] + strong + [len(segments) - 1]

    raw: List[Tuple[int, int]] = []
    for left, right in zip(cuts, cuts[1:]):
        lo, hi = left + 1, right
        if lo <= hi:
            _split_long_spans(lo, hi, segments, gaps, max_len, raw)
    spans = _merge_short_spans(raw, segments, min_len, max_len)

    result: List[Dict[str, Any]] = []
    for lo, hi in spans:
        start = float(segments[lo]["start"])
        end = float(segments[hi]["end"])
        duration = end - start
        part = segments[lo : hi + 1]
        text = " ".join(str(seg.get("text") or "").strip() for seg in part).strip()
        if duration < min_len or len(text) < min_chars:
            continue
        silence = sum(gaps[lo : hi])
        result.append(
            {
                "start": round(start, 3),
                "end": round(end, 3),
                "duration_s": round(duration, 2),
                "segment_ids": [int(seg.get("id") or 0) for seg in part],
                "word_count": sum(len(str(seg.get("text") or "").split()) for seg in part),
                "text": text,
                "silence_s": round(silence, 2),
            }
        )
    return result


# ----------------------------------------------------------------------------
# Heuristic scoring (deterministic fallback; also combined with the LLM score)
# ----------------------------------------------------------------------------
_HOOK_WORDS = (
    "you", "your", "why", "how", "what", "never", "always", "secret",
    "mistake", "best", "worst", "stop", "start", "truth", "nobody",
    "everyone", "hidden", "actually",
)


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _first_sentence(text: str) -> str:
    for char_index, char in enumerate(text):
        if char in ".!?\u2026" and char_index > 0:
            return text[: char_index + 1]
    return text


def _score_hook(text: str) -> float:
    score = 0.0
    first = _first_sentence(text)
    lowered = first.lower()
    # Strong reward for question hooks - they immediately engage the viewer
    if "?" in first:
        score += 35
    # Strong reward for hook words in the opening line
    if any(word in lowered.split() or f"{word}," in lowered for word in _HOOK_WORDS):
        score += 30
    # Strong penalty for discourse markers as first word - they carry no meaning
    if any(word in lowered.split() for word in DISCOURSE_MARKERS):
        score -= 25
    # Reward concrete numbers in the opening
    if any(char.isdigit() for char in first):
        score += 20
    # Reward short, punchy openings (1-14 words)
    if 0 < len(first.split()) <= 12:
        score += 25
    # Penalize openings that start with fillers or weak words
    first_tokens = first.split()
    if first_tokens and first_tokens[0] in ("well", "so", "ok", "alright"):
        score -= 20
    # Reward self-contained first-person openers
    if first_tokens and first_tokens[0] in SELF_CONTAINED_OPENERS:
        score += 15
    return _clamp(score)


def _score_pacing(span: Dict[str, Any]) -> float:
    speech = max(0.1, span["duration_s"] - span["silence_s"])
    words_per_second = span["word_count"] / speech
    if 2.2 <= words_per_second <= 3.4:
        base = 100.0
    elif words_per_second < 2.2:
        base = _clamp(100 - (2.2 - words_per_second) * 45, 30)
    else:
        base = _clamp(100 - (words_per_second - 3.4) * 30, 30)
    silence_fraction = span["silence_s"] / max(0.1, span["duration_s"])
    return _clamp(base * (1 - 0.5 * silence_fraction))


def _score_completeness(text: str) -> float:
    score = 0.0
    first_char = text[:1]
    if first_char and (first_char.isupper() or first_char in "\"'(["): 
        score += 40
    if text[-1:] in ".!?\u2026":
        score += 40
    last_sentence = text.rstrip().rsplit(".", 1)[-1].rsplit("!", 1)[-1].rsplit("?", 1)[-1].strip()
    if len(last_sentence) >= 25:
        score += 20
    return _clamp(score)


def _score_richness(span: Dict[str, Any]) -> float:
    words = span["text"].lower().split()
    if not words:
        return 0.0
    unique_ratio = len(set(words)) / len(words)
    score = _clamp((unique_ratio - 0.35) / 0.30 * 100, 0)
    if "?" in span["text"] or "!" in span["text"]:
        score = min(100.0, score + 10)
    return _clamp(score)


def _score_length_fit(duration: float, target: float) -> float:
    if target <= 0:
        return 60.0
    return _clamp(100 - abs(duration - target) / target * 100)


def _score_payoff(text: str) -> float:
    """Score how well the clip has a meaningful payoff / conclusion."""
    score = 0.0
    if not text:
        return 0.0
    # Check for terminal punctuation on the last sentence
    last_sentence = text.rstrip().rsplit(".", 1)[-1].rsplit("!", 1)[-1].rsplit("?", 1)[-1].strip()
    if last_sentence.endswith(TERMINAL_CHARS):
        score += 35
    # Strong penalty if no terminal punctuation - clip feels unfinished
    if not last_sentence.endswith(TERMINAL_CHARS):
        score -= 30
    # Check for payoff markers in the last sentence
    if any(token in last_sentence.lower().split() for token in PAYOFF_MARKERS):
        score += 20
    # Check that the last sentence is reasonably long (has substance)
    if len(last_sentence.split()) >= 6:
        score += 20
    # Check for a statement-type closing (not a question)
    if not last_sentence.endswith("?"):
        score += 5
    # Reward clips where the second-to-last sentence also has terminal punctuation
    # (indicates the clip builds toward a resolution)
    sentences = re.split(r"(?<=[.!?\u2026])\s+", text.strip())
    if len(sentences) >= 2 and sentences[-2].endswith(TERMINAL_CHARS):
        score += 5
    return _clamp(score)


def _score_context(text: str) -> float:
    """Score how well the clip has sufficient context to be understandable."""
    score = 70.0  # base score for having some context
    if not text:
        return 0.0
    # Strong penalty for deictic openers ("he", "that", "this" without referent)
    # These make a clip unwatchable out of context
    first_word = text.split()[0].lower() if text.split() else ""
    if first_word in DEICTIC_OPENERS:
        score -= 45
    # Strong reward for self-contained openers ("I", "we", "you")
    # These make a clip stand on its own
    if first_word in SELF_CONTAINED_OPENERS:
        score += 20
    # Penalize back-references to earlier conversation
    flattened = " " + text.lower() + " "
    backref_count = sum(1 for phrase in BACK_REFERENCE_PHRASES if f" {(' '.join(phrase))} " in flattened)
    if backref_count > 0:
        score -= min(55.0, 35.0 * backref_count)
    # Reward opening with abstract nouns ("The reason...")
    # These establish a proposition rather than a dangling reference
    first_tokens = text.split()
    if len(first_tokens) > 2 and first_tokens[0] in ("the", "a", "an"):
        if first_tokens[1] in ABSTRACT_NOUNS:
            score += 15
    # Strong penalty for discourse markers as first word
    # These carry no meaning of their own
    if first_word in DISCOURSE_MARKERS:
        score -= 20
    # Reward clips that have enough spoken content to establish context
    if len(text.split()) >= 45:
        score += 5
    return _clamp(score)


def _score_filler(span: Dict[str, Any]) -> float:
    """Score penalty for excessive filler/hesitation."""
    words = span["text"].lower().split()
    if not words:
        return 100.0  # no words = neutral/max penalty avoided
    fillers = sum(1 for w in words if w in HESITATIONS)
    filler_ratio = fillers / max(1, len(words))
    # Score: 100 = no fillers, 0 = heavily filled
    return _clamp(100 - filler_ratio * 200)


def _score_speaker_flow(span: Dict[str, Any]) -> float:
    """Score speaker continuity within the clip."""
    words: List[Dict[str, Any]] = []
    for sentence in span.get("sentences") or []:
        words.extend(sentence.get("words") or [])
    if not words:
        # No word timings available; assume neutral (no penalty, no bonus)
        return 70.0
    speaker_changes = 0
    for previous, following in zip(words, words[1:]):
        if previous.get("speaker") and following.get("speaker") and previous["speaker"] != following["speaker"]:
            speaker_changes += 1
    # Monologue gets higher score; rapid switching gets penalized
    if speaker_changes == 0:
        return 100.0  # single speaker - best for continuity
    if speaker_changes <= 2:
        return _clamp(100 - 15 * speaker_changes)
    return _clamp(100 - 30 * speaker_changes)


def _top_components(components: Dict[str, float]) -> str:
    strong = [name for name, value in components.items() if value >= 70]
    if not strong:
        strong = [max(components, key=components.get)]
    return "; ".join(strong[:3]).replace("_", " ")


def heuristic_score(span: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic 0-100 score from weighted components."""
    components = {
        "hook": _score_hook(span["text"]),
        "completeness": _score_completeness(span["text"]),
        "payoff": _score_payoff(span["text"]),
        "context": _score_context(span["text"]),
        "pacing": _score_pacing(span),
        "richness": _score_richness(span),
        "length_fit": _score_length_fit(span["duration_s"], float(params["target_len_s"])),
        "filler": _score_filler(span),
        "speaker_flow": _score_speaker_flow(span),
    }
    weights = params["weights"]
    total_weight = sum(float(weights.get(key, 0)) for key in components) or 1.0
    score = sum(float(weights.get(key, 0)) * value for key, value in components.items()) / total_weight
    return {
        "score": round(score, 1),
        "components": {key: round(value, 1) for key, value in components.items()},
        "reason": _top_components(components),
    }


def _apply_editorial_score(candidate: Dict[str, Any], keep_llm: bool = False) -> None:
    """Fold the editorial quality into the ranking score.

    The editorial score acts as a PENALTY, never a bonus: a clip that starts
    mid-thought or ends before the point loses ground to a coherent one, while
    a clean clip keeps its content score. That keeps the AI score honest (it
    still means "how interesting is the content") instead of letting the
    structure of the window masquerade as content quality.
    """
    editorial_block = candidate.get("editorial") or {}
    try:
        editorial_score = float(editorial_block.get("score", 100.0))
    except (TypeError, ValueError):
        editorial_score = 100.0
    base = float(candidate.get("score") or 0.0)
    # Editorial score is a PENALTY factor: lower editorial scores
    # meaning worse structure (mid-thought starts, no ending, etc.)
    # multiply the base score less when editorial quality is poor.
    # factor ranges from 0.55 (poor editorial) to 1.0 (perfect editorial).
    if editorial_score < 70:
        # Poor editorial: clip starts mid-thought or ends poorly
        # penalty factor drops to 0.55, halving the content score
        factor = 0.55 + 0.45 * (editorial_score / 100.0)
    else:
        # Good editorial: full content score preserved
        factor = 0.55 + 0.45 * (max(0.0, min(100.0, editorial_score)) / 100.0)
    candidate["score_content"] = round(base, 1)
    candidate["score"] = round(base * factor, 1)
    components = dict(candidate.get("components") or {})
    for key, value in (editorial_block.get("components") or {}).items():
        components[f"editorial_{key}"] = value
    candidate["components"] = components
    reasons = list(editorial_block.get("reasons") or [])
    if reasons:
        candidate["reason"] = "; ".join(
            [str(candidate.get("reason") or "").strip()] + reasons).strip("; ")
    if keep_llm:
        candidate.setdefault("llm", None)


# ----------------------------------------------------------------------------
# Service
# ----------------------------------------------------------------------------
class ClipsService:
    def __init__(self, settings_service, projects_service, transcription_service, llm_service):
        self._settings = settings_service
        self._projects = projects_service
        self._transcription = transcription_service
        self._llm = llm_service

    def _clips_path(self, project_id: str) -> str:
        return paths.safe_join(
            self._settings.data_root, "projects", project_id, "clips.json"
        )

    # ------------------------------------------------------------------ params
    @staticmethod
    def _merge_params(options: Dict[str, Any]) -> Dict[str, Any]:
        params = json.loads(json.dumps(DEFAULT_PARAMS))  # deep copy
        if not isinstance(options, dict):
            options = {}

        def _number(key: str, low: float, high: float) -> None:
            if key in options and options[key] is not None:
                try:
                    value = float(options[key])
                except (TypeError, ValueError) as exc:
                    raise InvalidParamsError(f"{key} must be a number") from exc
                if not low <= value <= high:
                    raise InvalidParamsError(f"{key} must be between {low} and {high}")
                params[key] = value

        _number("min_len_s", 5, 120)
        _number("max_len_s", 10, 300)
        _number("target_len_s", 10, 120)
        _number("boundary_gap_s", 0.1, 5.0)
        _number("overlap_tolerance", 0.0, 1.0)
        _number("llm_weight", 0.0, 1.0)
        if params["min_len_s"] >= params["max_len_s"]:
            raise InvalidParamsError("min_len_s must be smaller than max_len_s")

        weights = options.get("weights")
        if weights is not None:
            if not isinstance(weights, dict):
                raise InvalidParamsError("weights must be an object")
            unknown = sorted(set(weights) - set(_WEIGHT_KEYS))
            if unknown:
                raise InvalidParamsError(f"Unknown weight(s): {', '.join(unknown)}")
            merged = dict(params["weights"])
            for key, value in weights.items():
                try:
                    value = float(value)
                except (TypeError, ValueError) as exc:
                    raise InvalidParamsError(f"weight {key} must be a number") from exc
                if not 0 <= value <= 100:
                    raise InvalidParamsError(f"weight {key} must be 0-100")
                merged[key] = value
            params["weights"] = merged
        return params

    # -------------------------------------------------------------------- dedup
    @staticmethod
    def _apply_dedup(candidates: List[Dict[str, Any]], tolerance: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        kept: List[Dict[str, Any]] = []
        filtered: List[Dict[str, Any]] = []
        for candidate in sorted(candidates, key=lambda c: (-c["score"], c["start"])):
            conflict = None
            for winner in kept:
                # First, check time overlap
                time_overlap = min(candidate["end"], winner["end"]) - max(candidate["start"], winner["start"])
                time_tolerance = False
                if time_overlap > 0 and time_overlap / min(candidate["duration_s"], winner["duration_s"]) > tolerance:
                    time_tolerance = True
                # Then, check content similarity (same text core)
                candidate_text = (candidate.get("text") or "").lower()
                winner_text = (winner.get("text") or "").lower()
                # Compute Jaccard similarity of word sets
                candidate_words = set(candidate_text.split())
                winner_words = set(winner_text.split())
                if candidate_words or winner_words:
                    intersection = len(candidate_words & winner_words)
                    union = len(candidate_words | winner_words)
                    content_similarity = intersection / max(1, union)
                else:
                    content_similarity = 0.0
                # Dedup if either significant time overlap OR high content similarity
                if time_tolerance or content_similarity > 0.4:
                    # Dedup runs BEFORE ids are assigned (ids are numbered in
                    # kept-first order), so use the provisional key rather than
                    # assuming the final id exists yet.
                    conflict = winner.get("id") or winner.get("_uid")
                    break
            candidate["kept"] = conflict is None
            if conflict is not None:
                candidate["dropped_for"] = conflict
                filtered.append(candidate)
            else:
                kept.append(candidate)
        return kept, filtered

    # --------------------------------------------------------------------- read
    def get_clips(self, project_id: str) -> Dict[str, Any]:
        path = self._clips_path(project_id)
        if not os.path.isfile(path):
            raise EngineError(f"No clip discovery result for project {project_id}", code="NOT_FOUND")
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    # ---------------------------------------------------------------- discover
    def discover(self, job, project: Dict[str, Any], options: Dict[str, Any]) -> Dict[str, Any]:
        project_id = project["id"]
        started = time.perf_counter()

        transcript = self._transcription.get_transcript(project_id)  # NOT_FOUND when missing
        if transcript.get("status") != "ready":
            raise EngineError(
                "Transcription must be complete before clip discovery",
                code="TRANSCRIPT_NOT_READY",
                details={"status": transcript.get("status")},
            )
        segments = transcript.get("segments") or []
        params = self._merge_params(options)
        scorer = str(options.get("scorer") or self._settings.get("clip_scorer") or "heuristic")
        if scorer not in ("heuristic", "llm"):
            raise InvalidParamsError("scorer must be 'heuristic' or 'llm'")

        job.update(progress=2.0, message="Finding natural clip boundaries...")
        words = editorial.iter_words(segments)
        sentences = editorial.split_sentences(segments, words)
        # One-click passes its duration bounds as min_duration_s/max_duration_s;
        # honour either spelling so the UI's choice actually changes the cuts.
        span_min = float(options.get("min_len_s", options.get("min_duration_s",
                                                         params["min_len_s"])))
        span_max = float(options.get("max_len_s", options.get("max_duration_s",
                                                         params["max_len_s"])))
        span_min = max(5.0, min(120.0, span_min))
        span_max = max(span_min + 1.0, min(300.0, span_max))
        params = dict(params, min_len_s=span_min, max_len_s=span_max)

        spans = editorial.build_candidates(
            sentences, min_len_s=span_min, max_len_s=span_max,
            target_len_s=float(params["target_len_s"]),
        )
        boundaries = "sentences"
        if not spans:
            # Transcripts without usable sentence structure (silence-only,
            # no punctuation, no words) keep the older span grouping rather
            # than producing nothing at all.
            spans = candidate_spans(segments, params)
            boundaries = "pauses"
        if not spans:
            raise EngineError(
                "No clip-sized natural spans found in this transcript "
                "(try smaller min_len or a longer source)",
                code="NO_CANDIDATES",
            )
        LOGGER.info("Discovery on %s: %d candidate spans (scorer=%s, boundaries=%s)",
                    project_id, len(spans), scorer, boundaries)

        # The cut plan is what makes the render an edit rather than a raw slice:
        # dead air and hesitation-only sentences are removed AFTER the story
        # boundaries are chosen, never to fix a bad boundary.
        for span in spans:
            if words and span.get("start") is not None:
                span["edit_plan"] = editorial.build_cut_plan(
                    span["start"], span["end"], words, sentences)

        candidates: List[Dict[str, Any]] = []
        llm_meta: Optional[Dict[str, Any]] = None
        if scorer == "llm":
            candidates = self._score_with_llm(job, spans, params)
            info = self._llm.info()
            llm_meta = {
                "repo": info["repo"],
                "file": info["model_file"],
                "sha256_verified": info["sha256_verified"],
                "llama_cpp_version": info["llama_cpp_version"],
            }
        else:
            total = len(spans)
            for index, span in enumerate(spans):
                job.check_cancel()
                scored = heuristic_score(span, params)
                scored.update(span)
                _apply_editorial_score(scored)
                candidates.append(scored)
                job.update(
                    progress=2.0 + (93.0 - 2.0) * (index + 1) / total,
                    message=f"Scoring candidates... {index + 1}/{total}",
                )

        job.update(progress=94.0, message="Filtering overlapping candidates...")
        for provisional, candidate in enumerate(candidates):
            candidate.setdefault("_uid", f"u{provisional:04d}")
        kept, filtered = self._apply_dedup(candidates, float(params["overlap_tolerance"]))
        # Editorial rejection happens AFTER dedup so a high-scoring duplicate
        # cannot hide the better, coherent window it overlapped with.
        rejected = [c for c in kept if not (c.get("quality") or {}).get("passed", True)]
        kept = [c for c in kept if (c.get("quality") or {}).get("passed", True)]
        for candidate in rejected:
            candidate["kept"] = False
            candidate["dropped_reason"] = "editorial quality gate"
        ordered = kept + rejected + filtered
        for index, candidate in enumerate(ordered, start=1):
            candidate.pop("_uid", None)
            candidate["id"] = f"c{index:03d}"
            candidate.setdefault("selected", False)
            candidate.setdefault("overridden", False)
            candidate.setdefault("note", "")
            candidate["text_preview"] = candidate["text"][:220]

        document = {
            "schema_version": CLIPS_SCHEMA_VERSION,
            "project_id": project_id,
            "generated_at": _now_iso(),
            "scorer": scorer,
            "llm": llm_meta,
            "params": params,
            "candidates": ordered,
            "stats": {
                "spans_total": len(spans),
                "candidates": len(candidates),
                "kept": len(kept),
                "filtered_out": len(filtered),
                "rejected_by_quality": len(rejected),
                "boundaries": boundaries,
                "elapsed_s": round(time.perf_counter() - started, 1),
            },
            "disclaimer": "Internal ranking - not a virality guarantee",
        }
        self._persist(project_id, document)
        job.update(
            progress=100.0,
            message=f"Done: {len(kept)} clips kept ({len(filtered)} overlapping filtered)",
        )
        return {
            "candidates": len(candidates),
            "kept": len(kept),
            "filtered_out": len(filtered),
            "rejected_by_quality": len(rejected),
            "boundaries": boundaries,
            "scorer": scorer,
            "elapsed_s": document["stats"]["elapsed_s"],
            "clips_path": self._clips_path(project_id),
        }

    def _score_with_llm(self, job, spans: List[Dict[str, Any]], params: Dict[str, Any]) -> List[Dict[str, Any]]:
        job.update(progress=4.0, message="Preparing local AI model (download on first run)...")
        self._llm.ensure_model(progress=lambda fraction: job.update(
            progress=4.0 + 8.0 * fraction,
            message=f"Downloading AI model... {int(fraction * 100)}%",
        ))
        job.update(progress=12.0, message="Loading local AI model...")
        self._llm.load_model()
        total = len(spans)
        candidates: List[Dict[str, Any]] = []
        failures = 0
        try:
            for index, span in enumerate(spans):
                job.check_cancel()
                base = heuristic_score(span, params)
                llm_result: Optional[Dict[str, Any]] = None
                try:
                    llm_result = self._llm.score_text(span["text"])
                except EngineError as exc:
                    failures += 1
                    LOGGER.warning("LLM scoring failed for span %d: %s", index, exc)
                weight = float(params["llm_weight"])
                if llm_result is not None:
                    combined = weight * llm_result["score"] + (1 - weight) * base["score"]
                    score = round(combined, 1)
                    reason = llm_result["reason"] or base["reason"]
                else:
                    score = base["score"]
                    reason = base["reason"]
                candidate = dict(base)
                candidate["score"] = score
                candidate["reason"] = reason
                candidate["llm"] = llm_result
                candidate.update(span)
                _apply_editorial_score(candidate, keep_llm=True)
                candidates.append(candidate)
                job.update(
                    progress=20.0 + (93.0 - 20.0) * (index + 1) / total,
                    message=f"AI scoring... {index + 1}/{total}",
                )
        finally:
            self._llm.unload()
        if failures and not any(c.get("llm") for c in candidates):
            raise EngineError(
                f"LLM scoring failed for all {failures} candidates",
                code="LLM_SCORING_FAILED",
            )
        return candidates

    # -------------------------------------------------------------- overrides
    def update_overrides(self, project_id: str, updates: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not isinstance(updates, list) or not updates:
            raise InvalidParamsError("updates must be a non-empty list")
        document = self.get_clips(project_id)
        by_id = {c["id"]: c for c in document.get("candidates", [])}
        for change in updates:
            if not isinstance(change, dict) or not change.get("id"):
                raise InvalidParamsError("each update needs an id")
            candidate = by_id.get(str(change["id"]))
            if candidate is None:
                raise InvalidParamsError(f"Unknown candidate id: {change['id']}")
            if "selected" in change:
                candidate["selected"] = bool(change["selected"])
                candidate["overridden"] = True
            if "note" in change:
                candidate["note"] = str(change["note"] or "")[:300]
                candidate["overridden"] = True
            if "framing_style" in change:
                # A per-CLIP framing override. An empty value clears it and
                # hands the clip back to the project's saved style.
                style = str(change.get("framing_style") or "").strip()
                if style and style not in FRAMING_STYLES:
                    raise InvalidParamsError(
                        f"framing_style must be one of {list(FRAMING_STYLES)}")
                if style:
                    candidate["framing_style"] = style
                else:
                    candidate.pop("framing_style", None)
                candidate["overridden"] = True
            if "score" in change and change["score"] is not None:
                try:
                    value = float(change["score"])
                except (TypeError, ValueError) as exc:
                    raise InvalidParamsError("score must be a number") from exc
                if not 0 <= value <= 100:
                    raise InvalidParamsError("score must be 0-100")
                candidate.setdefault("score_engine", candidate["score"])
                candidate["score"] = round(value, 1)
                candidate["overridden"] = True
        self._persist(project_id, document)
        return document

    # -------------------------------------------------------------- persistence
    def _persist(self, project_id: str, document: Dict[str, Any]) -> None:
        path = self._clips_path(project_id)
        paths.ensure_dir(os.path.dirname(path))
        handle_fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".clips-", suffix=".tmp")
        try:
            with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
                json.dump(document, handle, ensure_ascii=False)
            atomic_replace(tmp_path, path)
        except OSError:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        kept = sum(1 for c in document["candidates"] if c.get("kept"))
        self._projects.set_clips_meta(project_id, {
            "status": "ready",
            "completed_at": _now_iso(),
            "scorer": document["scorer"],
            "candidate_count": len(document["candidates"]),
            "kept": kept,
            "selected": sum(1 for c in document["candidates"] if c.get("selected")),
            "clips_path": path,
        })
