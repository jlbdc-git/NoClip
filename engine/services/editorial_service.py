"""Editorial planning — the part that makes automatic editing actual editing.

The discovery layer used to slice transcript segments into timestamp ranges and
rely on a score. That produces clips that begin mid-sentence, end before the
payoff, and keep every pause of the source. This module adds the missing
editorial decisions, as pure functions over the transcript:

    transcript words
      -> sentences (punctuation + real pause gaps)
      -> coherent candidate windows (sentence starts, sentence ends)
      -> natural boundary repair (restore context / finish the thought)
      -> editorial score (hook, context, payoff, pacing, filler, speaker flow)
      -> quality gate (reject what an editor would never publish)
      -> cut plan (trim dead air, drop filler-only sentences, tighten pauses)

Nothing here touches FFmpeg; `clips_service` stores the result and
`render_service` consumes the cut plan. Keeping it pure means the decisions are
deterministic, testable, and inspectable in the UI instead of opaque.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Edit Plan — structured decisions that the deterministic rendering engine
# converts into FFmpeg operations. The AI (or editorial layer) produces these;
# the renderer consumes them without making arbitrary decisions.
# ---------------------------------------------------------------------------

#: How the crop should handle the subject within the 9:16 frame.
CropStrategy = str

#: Available crop strategies.
CROP_STRATEGY_AUTO = "auto"
CROP_STRATEGY_FACE = "face"
CROP_STRATEGY_FIT = "fit"
CROP_STRATEGY_CENTER = "center"
CROP_STRATEGY_CONTENT = "content"
CROP_STRATEGY_MANUAL = "manual"

#: Where captions should be placed vertically in the 1080x1920 frame.
CaptionVerticalPosition = str

#: Available vertical positions (pixels from top, measured on 1920px height).
CAPTION_POSITION_TOP = "top"
CAPTION_POSITION_MID = "mid"
CAPTION_POSITION_BOTTOM = "bottom"

#: What the edit plan leaves untouched — sections that should not be re-edited.
UntouchedSection = str

#: When the whole clip is left as one take with no cuts.
UNTouched_NONE = "none"
UNTouched_KEEP_INTact = "keep_intact"

#: A structured plan for how one clip should be edited and rendered.
#
# AI/editorial decisions:
# - source_range: which part of the source video
# - subject: who/what the clip is about (for reframing)
# - crop_strategy: how to compose the 9:16 frame
# - zoom: starting/ending zoom level
# - camera_movement: type of movement across the clip
# - silence_cut_plan: which pauses to remove
# - caption_plan: timing, style, placement
# - audio_processing: loudness, noise reduction
# - visual_emphasis: what visual elements to highlight
# - untouched_sections: parts to leave completely alone
# - content_type: podcast, vlog, gaming, etc.
#
# Deterministic renderer decisions:
# - exact crop position/zoom per keyframe
# - exact caption text and timing
# - exact audio filter chain
# - FFmpeg command (generated from the above, not arbitrary)

EditPlan = Dict[str, Any]

#: Fields that MUST be present in every EditPlan.
EDITPLAN_REQUIRED = {
    "source_start",
    "source_end",
    "crop_strategy",
    "keep_windows",
}

#: Default values when the AI cannot determine something.
DEFAULTS: EditPlan = {
    "source_start": 0.0,
    "source_end": 0.0,
    "crop_strategy": CROP_STRATEGY_AUTO,
    "zoom_start": 1.0,
    "zoom_end": 1.0,
    "camera_movement": "none",
    "silence_cut_plan": {"kept_s": 0.0, "removed_s": 0.0, "cuts": 0},
    "caption_plan": {
        "enabled": True,
        "preset": "clean",
        "vertical_position": CAPTION_POSITION_BOTTOM,
        "max_chars_per_line": 42,
    },
    "audio_processing": "original",
    "visual_emphasis": "none",
    "untouched_sections": [],
    "content_type": "general",
}

#: Content-type aware editing parameters.
CONTENT_TYPE_PRESETS: Dict[str, Dict[str, Any]] = {
    "podcast": {
        "crop_strategy": CROP_STRATEGY_FACE,
        "zoom_end": 1.0,
        "camera_movement": "none",
        "silence_tolerance": 0.30,  # keep more natural pauses
        "caption_preset": "podcast",
        "audio_mode": "clean",
    },
    "vlog": {
        "crop_strategy": CROP_STRATEGY_FACE,
        "zoom_end": 1.2,
        "camera_movement": "smooth_follow",
        "silence_tolerance": 0.20,
        "caption_preset": "clean",
        "audio_mode": "clean",
    },
    "gaming": {
        "crop_strategy": CROP_STRATEGY_FIT,
        "zoom_end": 1.0,
        "camera_movement": "none",
        "silence_tolerance": 0.40,
        "caption_preset": "minimal",
        "audio_mode": "original",
    },
    "storytelling": {
        "crop_strategy": CROP_STRATEGY_CONTENT,
        "zoom_end": 1.0,
        "camera_movement": "subtle_pullback",
        "silence_tolerance": 0.25,
        "caption_preset": "clean",
        "audio_mode": "clean",
    },
    "comedy": {
        "crop_strategy": CROP_STRATEGY_CONTENT,
        "zoom_end": 1.15,
        "camera_movement": "punctuated",
        "silence_tolerance": 0.15,
        "caption_preset": "clean",
        "audio_mode": "original",
    },
}

#: Sentence-ending punctuation as it appears at the end of a Whisper word.
TERMINAL_CHARS = (".", "!", "?", "\u2026")

#: Words that very often mean "this sentence continues a thought started
#: earlier". A clip starting on one of these almost always feels like it began
#: in the middle, so the boundary repair prepends the previous sentence.
CONTINUATION_STARTS = frozenset({
    "and", "but", "so", "because", "or", "then", "also", "plus", "however",
    "therefore", "thus", "which", "that", "where", "when", "while", "if",
    "unless", "though", "although", "yet", "still", "anyway", "again",
    "instead", "otherwise", "hence", "meanwhile", "second", "secondly",
    "third", "another", "next", "finally",
})

#: Weaker continuation signal (pronouns / demonstratives). Penalised less:
#: "This is why..." is a perfectly good hook.
WEAK_CONTINUATION_STARTS = frozenset({
    "this", "that", "these", "those", "it", "its", "they", "them", "their",
    "he", "she", "him", "her", "his",
})

#: A sentence should never END on one of these: it means the thought was cut
#: in half ("... and that is why we").
DANGLING_ENDS = frozenset({
    "and", "but", "so", "because", "or", "which", "that", "with", "for", "to",
    "of", "in", "on", "at", "the", "a", "an", "if", "when", "while", "as",
    "than", "into", "about", "from", "by", "is", "are", "was", "were", "be",
    "been", "being", "your", "our", "my", "his", "her", "their", "its",
})

#: Pure hesitation noises. Only *whole* utterances made of these are removed,
#: so a meaningful "like" inside a sentence is never cut out.
HESITATIONS = frozenset({
    "um", "umm", "uh", "uhh", "erm", "er", "ermm", "hmm", "mm", "mhm", "ah",
    "eh", "huh",
})

#: Filler phrases that are meaningless when they form a whole sentence.
FILLER_PHRASES = (
    ("you", "know"),
    ("i", "mean"),
    ("kind", "of"),
    ("sort", "of"),
)

HOOK_WORDS = frozenset({
    "you", "your", "why", "how", "what", "never", "always", "secret",
    "mistake", "best", "worst", "stop", "start", "truth", "nobody",
    "everyone", "hidden", "actually", "nobody's", "here's", "biggest",
    "nobody", "free", "money", "learned", "realised", "realized",
})

PAYOFF_MARKERS = frozenset({
    "so", "therefore", "remember", "start", "now", "today", "the", "point",
    "because", "that's", "thats", "result", "finally", "bottom", "lesson",
})

#: Phrases that only mean something to a viewer who already watched what came
#: before. A clip containing one is not a standalone Short.
BACK_REFERENCE_PHRASES = (
    ("as", "i", "said"), ("like", "i", "said"), ("as", "i", "mentioned"),
    ("like", "i", "mentioned"), ("as", "we", "discussed"),
    ("we", "talked", "about"), ("we", "discussed"), ("as", "you", "can", "see"),
    ("back", "to", "what"), ("that", "situation"), ("this", "situation"),
    ("that", "thing"), ("this", "thing"), ("the", "thing", "is"),
    ("the", "problem", "is"), ("the", "issue", "is"), ("like", "before"),
    ("same", "as", "last"), ("earlier"), ("previously"), ("anyway"),
)

#: Opening on one of these means the clip begins mid-thought: the viewer has no
#: idea who "he" is or what "that" refers to.
DEICTIC_OPENERS = frozenset({
    "he", "she", "they", "it", "this", "that", "these", "those", "him",
    "her", "them", "its", "their", "his",
})

#: First-person openers are self-contained: "I gave myself thirty minutes"
#: explains itself even as the first line of a Short.
SELF_CONTAINED_OPENERS = frozenset({"i", "i'm", "we", "we're", "you", "you're"})

#: Spoken-English openers that carry no meaning of their own. The real subject
#: comes after one of these, so it must be skipped before judging the opening.
DISCOURSE_MARKERS = frozenset({
    "well", "so", "yeah", "yeah,", "and", "but", "oh", "okay", "ok", "now",
    "man", "bro", "hey", "look", "right", "like", "actually", "basically",
    "honestly", "literally", "um", "uh", "erm", "ah", "right,", "see",
})
_CONTRACTIONS = (("'s", ""), ("\u2019s", ""), ("'re", ""), ("'ll", ""),
                 ("'ve", ""), ("'m", ""))


#: Content nouns that make a definite opener ("The reason ...") a proposition
#: rather than a dangling reference.
ABSTRACT_NOUNS = frozenset({
    "reason", "problem", "issue", "point", "idea", "company", "business",
    "mistake", "trick", "secret", "lesson", "truth", "answer", "fact",
    "story", "moment", "mistake", "habit", "rule", "question",
})

_WORD_RE = re.compile(r"[A-Za-z0-9']+")


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _clean_word(text: Any) -> str:
    return str(text or "").strip()


def _bare(token: str) -> str:
    """Lower-case word without surrounding punctuation/quotes."""
    match = _WORD_RE.search(token.lower())
    return match.group(0) if match else ""


def _has_terminal(text: str) -> bool:
    return str(text or "").rstrip().endswith(TERMINAL_CHARS)


# ---------------------------------------------------------------------------
# Word stream + sentences
# ---------------------------------------------------------------------------
def iter_words(segments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flatten transcript segments into a timed word stream.

    Segments without word timings (older transcripts, tests, fixtures) are
    split into pseudo-words whose timings are distributed across the segment,
    so every downstream decision still has a timeline to work with. Nothing is
    invented: the words are the segment text, only their spacing is even.
    """
    words: List[Dict[str, Any]] = []
    for segment in segments or []:
        seg_start = float(segment.get("start") or 0.0)
        seg_end = float(segment.get("end") or seg_start)
        raw_words = segment.get("words") or []
        speaker = segment.get("speaker")
        if raw_words:
            for raw in raw_words:
                token = _clean_word(raw.get("word"))
                if not token:
                    continue
                try:
                    start = float(raw.get("start"))
                    end = float(raw.get("end"))
                except (TypeError, ValueError):
                    continue
                if end <= start:
                    continue
                words.append({
                    "word": token,
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "speaker": raw.get("speaker", speaker),
                    "segment_id": segment.get("id"),
                })
            continue
        tokens = _clean_word(segment.get("text")).split()
        if not tokens:
            continue
        span = max(0.05, seg_end - seg_start)
        weights = [max(1, len(token)) for token in tokens]
        total = float(sum(weights)) or 1.0
        cursor = seg_start
        for token, weight in zip(tokens, weights):
            duration = span * weight / total
            words.append({
                "word": token,
                "start": round(cursor, 3),
                "end": round(cursor + duration, 3),
                "speaker": speaker,
                "segment_id": segment.get("id"),
            })
            cursor += duration
    words.sort(key=lambda w: (w["start"], w["end"]))
    return words


#: A sentence unit may not run longer than this. Punctuation-free transcripts
#: (some models and languages never emit it) would otherwise collapse a whole
#: recording into one giant "sentence", which no clip window can use.
MAX_SENTENCE_S = 18.0


def split_sentences(
    segments: List[Dict[str, Any]],
    words: Optional[List[Dict[str, Any]]] = None,
    *,
    max_sentence_s: float = MAX_SENTENCE_S,
) -> List[Dict[str, Any]]:
    """Sentence units with real start/end times.

    A sentence ends when the word carries terminal punctuation, when the pause
    before the next word is a natural break, or when the transcript's own
    segment changes after a real pause. A hard maximum length keeps
    punctuation-free transcripts usable: without it one 60-second run-on is a
    single unit and clip discovery has nothing to build windows from.

    When the transcript carries NO terminal punctuation at all, a boundary that
    falls on a real pause is treated as a terminal end (``terminal_source``
    says so). That is the honest signal available: the speaker stopped.
    """
    words = words if words is not None else iter_words(segments)
    if not words:
        return []
    punctuated = any(_has_terminal(w["word"]) for w in words)
    sentences: List[Dict[str, Any]] = []
    current: List[Dict[str, Any]] = []
    pending_gap = 0.0
    pending_implicit = False

    def flush() -> None:
        nonlocal current, pending_implicit
        if not current:
            return
        text = " ".join(_clean_word(w["word"]) for w in current).strip()
        text = re.sub(r"\s+([,.!?;:])", r"\1", text)
        if text:
            speakers = [w.get("speaker") for w in current if w.get("speaker")]
            explicit = _has_terminal(text)
            implicit = (not explicit) and (not punctuated) and pending_implicit
            sentences.append({
                "index": len(sentences),
                "start": round(float(current[0]["start"]), 3),
                "end": round(float(current[-1]["end"]), 3),
                "text": text,
                "words": list(current),
                "word_count": len(current),
                "speaker": speakers[0] if speakers else None,
                "speaker_changes": len({s for s in speakers}) - 1 if speakers else 0,
                "terminal": bool(explicit or implicit),
                "terminal_source": "punctuation" if explicit
                else ("pause" if implicit else "none"),
            })
        current = []
        pending_implicit = False

    for index, word in enumerate(words):
        current.append(word)
        following = words[index + 1] if index + 1 < len(words) else None
        if following is None:
            pending_implicit = True
            flush()
            continue
        gap = float(following["start"]) - float(word["end"])
        same_segment = following.get("segment_id") == word.get("segment_id")
        spoken_s = float(word["end"]) - float(current[0]["start"])
        if _has_terminal(word["word"]) and gap >= 0.18:
            pending_implicit = gap >= 0.30
            flush()
        elif gap >= 1.1:
            pending_implicit = True
            flush()
        elif not same_segment and gap >= 0.35 and spoken_s >= 0.8:
            # The transcriber already decided this was a separate utterance.
            pending_implicit = True
            flush()
        elif spoken_s >= max(4.0, float(max_sentence_s)) and gap >= 0.12:
            # Run-on without punctuation: break at the next word boundary so
            # the unit stays usable as a clip edge.
            pending_implicit = gap >= 0.30
            flush()
    return sentences


# ---------------------------------------------------------------------------
# Boundary heuristics
# ---------------------------------------------------------------------------
def _first_words(text: str, count: int = 2) -> List[str]:
    return [_bare(token) for token in str(text or "").split()[:count] if _bare(token)]


def _last_word(text: str) -> str:
    tokens = str(text or "").split()
    return _bare(tokens[-1]) if tokens else ""


def _sentence_quality(sentence: Dict[str, Any]) -> Dict[str, Any]:
    """Score how *usable* one sentence is as a clip edge."""
    text = str(sentence.get("text") or "").strip()
    first = (_first_words(text) or [""])[0]
    last = _last_word(text)
    start_score = 100.0
    start_reason = ""
    if first in CONTINUATION_STARTS:
        start_score = 35.0
        start_reason = f"starts on the continuation word '{first}'"
    elif first in WEAK_CONTINUATION_STARTS:
        start_score = 70.0
        start_reason = f"starts on the pronoun '{first}'"
    if sentence.get("terminal") is False:
        start_score = min(start_score, 80.0)
    end_score = 100.0
    end_reason = ""
    if sentence.get("terminal") is False:
        end_score = 25.0
        end_reason = "the sentence has no ending punctuation"
    elif last in DANGLING_ENDS:
        end_score = 45.0
        end_reason = f"ends on the dangling word '{last}'"
    return {
        "start_score": start_score,
        "end_score": end_score,
        "start_reason": start_reason,
        "end_reason": end_reason,
    }


def _hook_score(text: str) -> Tuple[float, List[str]]:
    first_sentence = re.split(r"(?<=[.!?\u2026])\s+", str(text or "").strip())[0]
    lowered = first_sentence.lower()
    score = 0.0
    reasons: List[str] = []
    if "?" in first_sentence:
        score += 28
        reasons.append("opens with a question")
    if any(token in HOOK_WORDS for token in _first_words(first_sentence, 6)):
        score += 26
        reasons.append("opens with a hook word")
    if any(char.isdigit() for char in first_sentence):
        score += 16
        reasons.append("opens with a concrete number")
    word_count = len(first_sentence.split())
    if 0 < word_count <= 14:
        score += 20
        reasons.append("short opening line")
    if first_sentence.strip()[:1].isupper():
        score += 10
    return _clamp(score), reasons


def _payoff_score(text: str) -> Tuple[float, List[str]]:
    stripped = str(text or "").strip()
    if not stripped:
        return 0.0, []
    sentences = re.split(r"(?<=[.!?\u2026])\s+", stripped)
    last = sentences[-1].strip()
    score = 0.0
    reasons: List[str] = []
    if last.endswith(TERMINAL_CHARS):
        score += 35
        reasons.append("closes on a full sentence")
    if not last.endswith("?"):
        score += 20
    if len(last.split()) >= 6:
        score += 20
        reasons.append("closing line carries a statement")
    if any(_bare(token) in PAYOFF_MARKERS for token in last.split()[:6]):
        score += 20
        reasons.append("closing line lands the point")
    return _clamp(score), reasons


def _standalone_score(text: str) -> Tuple[float, List[str]]:
    """How well does this clip stand on its own (0-100)?

    The question a viewer asks is not "is this interesting" but "do I know
    what is going on". A clip that opens on "he" or "that's why" and never
    names the subject is unwatchable out of context, however punchy the line
    is - so this scores comprehensibility, not excitement.
    """
    stripped = str(text or "").strip()
    if not stripped:
        return 0.0, []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?\u2026])\s+", stripped) if s.strip()]
    first = sentences[0] if sentences else stripped
    opening_tokens = _first_words(first, 8)
    # Skip "well / so / yeah" so "Well it turns out he..." is judged on "it".
    while opening_tokens and opening_tokens[0] in DISCOURSE_MARKERS:
        opening_tokens = opening_tokens[1:]
    opening = opening_tokens[0] if opening_tokens else ""
    for suffix, replacement in _CONTRACTIONS:
        if opening.endswith(suffix) and len(opening) > len(suffix):
            opening = opening[: -len(suffix)] + replacement
            break
    tokens = [_bare(token) for token in stripped.lower().split()]
    tokens = [token for token in tokens if token]
    score = 70.0
    reasons: List[str] = []

    if opening in DEICTIC_OPENERS:
        score -= 35
        reasons.append(f"opens on '{opening}' with nothing for it to refer to")
    elif opening in SELF_CONTAINED_OPENERS:
        score += 12
        reasons.append("opens with a self-contained first-person line")

    flattened = " " + " ".join(tokens) + " "
    backrefs = [
        " ".join(phrase) for phrase in BACK_REFERENCE_PHRASES
        if f" {(' '.join(phrase))} " in flattened
    ]
    if backrefs:
        score -= min(45.0, 30.0 * len(backrefs))
        reasons.append("refers back to earlier conversation ("
                       + ", ".join(backrefs[:2]) + ")")

    first_tokens = [_bare(token) for token in first.split()]
    # "The reason the company failed ..." is a full proposition; "The thing is"
    # is not (it is caught by BACK_REFERENCE_PHRASES).
    if len(first_tokens) > 2 and first_tokens[0] in ("the", "a", "an"):
        if first_tokens[1] in ABSTRACT_NOUNS:
            score += 10
            reasons.append("opens on a proposition rather than a reference")
    if any(char.isdigit() for char in first):
        score += 6
    if any(token[:1].isupper() and token not in ("I",) for token in first.split()[1:]):
        score += 6
        reasons.append("names its subject")
    if 5 <= len(first_tokens) <= 20:
        score += 6
    if len(sentences) >= 3:
        score += 8
        reasons.append("has room for setup and payoff")
    if len(tokens) < 30:
        score -= 15
        reasons.append("too short to establish context")
    return _clamp(score), reasons


def _silence_ratio(words: List[Dict[str, Any]], start: float, end: float) -> float:
    span = max(0.001, float(end) - float(start))
    if len(words) < 2:
        return 0.0
    dead = 0.0
    for previous, following in zip(words, words[1:]):
        gap = float(following["start"]) - float(previous["end"])
        if gap > 0.45:
            dead += gap - 0.25
    return _clamp(dead / span, 0.0, 1.0)


def _filler_ratio(words: List[Dict[str, Any]]) -> float:
    if not words:
        return 0.0
    fillers = sum(1 for word in words if _bare(word["word"]) in HESITATIONS)
    return fillers / float(len(words))


def _is_filler_sentence(sentence: Dict[str, Any]) -> bool:
    """True when the sentence carries no meaning at all."""
    tokens = [_bare(token) for token in str(sentence.get("text") or "").split()]
    tokens = [token for token in tokens if token]
    if not tokens:
        return True
    if all(token in HESITATIONS for token in tokens):
        return True
    if len(tokens) <= 4 and any(tuple(tokens) == phrase for phrase in FILLER_PHRASES):
        return True
    if len(tokens) <= 3 and len(set(tokens)) == 1:
        return True
    return False


def _meaningful_word_count(text: str) -> int:
    return sum(1 for token in str(text or "").split() if _bare(token))


# ---------------------------------------------------------------------------
# Candidate windows
# ---------------------------------------------------------------------------
def build_candidates(
    sentences: List[Dict[str, Any]],
    *,
    min_len_s: float = 15.0,
    max_len_s: float = 60.0,
    target_len_s: float = 35.0,
) -> List[Dict[str, Any]]:
    """Sentence-aligned candidate windows (never arbitrary timestamps).

    Every window starts on a sentence start and ends on a sentence end. Windows
    that begin on a continuation word pull in the previous sentence first, and
    windows that end without terminal punctuation extend to the next sentence
    when that still fits, so a clip is a complete thought.
    """
    usable = [s for s in sentences if not _is_filler_sentence(s)]
    if len(usable) < 1:
        return []
    min_len = max(2.0, float(min_len_s))
    max_len = max(min_len, float(max_len_s))
    target = max(min_len, min(max_len, float(target_len_s)))
    # A topic boundary is a pause that stands out from THIS speaker's normal
    # cadence, not an absolute number: some people pause 2s between ordinary
    # sentences, others 0.4s. Using the median gap keeps the signal meaningful
    # across recordings while still noticing the edit-worthy break.
    gaps = [float(usable[i]["start"]) - float(usable[i - 1]["end"])
            for i in range(1, len(usable))]
    median_gap = sorted(gaps)[len(gaps) // 2] if gaps else 0.0
    topic_gap = max(2.0, median_gap * 1.8)
    topic_ids: List[int] = []
    topic = 0
    for index, sentence in enumerate(usable):
        if index and float(sentence["start"]) - float(usable[index - 1]["end"]) >= topic_gap:
            topic += 1
        topic_ids.append(topic)
    candidates: List[Dict[str, Any]] = []

    for start_index in range(len(usable)):
        for end_index in range(start_index, len(usable)):
            duration = float(usable[end_index]["end"]) - float(usable[start_index]["start"])
            if duration > max_len:
                break
            if duration < min_len:
                continue
            window = usable[start_index:end_index + 1]
            candidates.append(_expand_and_score(
                window, usable, target, min_len, max_len, start_index, end_index,
                topic_ids))
    # Deduplicate identical boundaries produced by expansion.
    unique: Dict[Tuple[float, float], Dict[str, Any]] = {}
    for candidate in candidates:
        key = (candidate["start"], candidate["end"])
        if key not in unique or candidate["editorial_score"] > unique[key]["editorial_score"]:
            unique[key] = candidate
    return sorted(unique.values(), key=lambda c: (-c["editorial_score"], c["start"]))


def _expand_and_score(
    window: List[Dict[str, Any]],
    usable: List[Dict[str, Any]],
    target: float,
    min_len: float,
    max_len: float,
    start_index: int,
    end_index: int,
    topic_ids: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Repair the edges (context / payoff), then score the whole window."""
    first = window[0]
    last = window[-1]
    # 1. Context repair: a window opening on "And that's why..." needs the
    #    sentence that explains what "that" refers to.
    first_bare = (_first_words(first["text"]) or [""])[0]
    if first_bare in CONTINUATION_STARTS and start_index > 0:
        previous = usable[start_index - 1]
        grown = float(last["end"]) - float(previous["start"])
        # Only pull in the previous sentence if it meaningfully contributes
        # to context and doesn't push us over max_len.        if grown <= max_len and _meaningful_word_count(previous["text"]) >= 3:
            window = [previous] + window
            first = window[0]
            start_index -= 1
    # 2. Payoff repair: never end without terminal punctuation.
    # If we must extend beyond max_len to get terminal punctuation, 
    # prefer extending with a meaningful sentence over cutting.
    while not last.get("terminal") and end_index + 1 < len(usable):
        grown = float(usable[end_index + 1]["end"]) - float(first["start"])
        if grown > max_len:
            break
        end_index += 1
        window.append(usable[end_index])
        last = window[-1]
    # If the clip still has no terminal after the loop, explicitly 
    # add a trailing sentence end marker if one is nearby.
    if not last.get("terminal") and end_index + 1 < len(usable):
        next_s = usable[end_index + 1]
        next_terminal = _has_terminal(next_s["text"])
        if next_terminal and (float(next_s["end"]) - float(first["start"])) <= max_len:
            window.append(usable[end_index + 1])
            last = window[-1]
    start = round(float(first["start"]), 3)
    end = round(float(last["end"]), 3)
    duration = round(end - start, 3)
    words: List[Dict[str, Any]] = []
    for sentence in window:
        words.extend(sentence.get("words") or [])
    text = " ".join(str(s.get("text") or "").strip() for s in window).strip()
    start_quality = _sentence_quality(first)
    end_quality = _sentence_quality(last)
    hook, hook_reasons = _hook_score(text)
    payoff, payoff_reasons = _payoff_score(text)
    standalone, standalone_reasons = _standalone_score(text)
    silence = _silence_ratio(words, start, end)
    filler = _filler_ratio(words)
    speaker_changes = 0
    for previous, following in zip(window, window[1:]):
        if previous.get("speaker") and following.get("speaker") and previous["speaker"] != following["speaker"]:
            speaker_changes += 1
    flow = _clamp(100 - 18 * speaker_changes)
    length_fit = _clamp(100 - abs(duration - target) / max(1.0, target) * 100)
    completeness = (start_quality["start_score"] + end_quality["end_score"]) / 2.0

    topics = topic_ids[start_index:end_index + 1] if topic_ids else []
    crossings = (max(topics) - min(topics)) if topics else 0
    focus = _clamp(100 - 30 * crossings)
    components = {
        "hook": round(hook, 1),
        "standalone": round(standalone, 1),
        "completeness": round(completeness, 1),
        "payoff": round(payoff, 1),
        "pacing": round(_clamp(100 - silence * 150 - filler * 200), 1),
        "focus": round(focus, 1),
        "speaker_flow": round(flow, 1),
        "length_fit": round(length_fit, 1),
    }
    # "standalone" carries the largest single weight after completeness: a clip
    # nobody can follow is worthless no matter how strong the line is.
    weights = {
        "hook": 0.16, "completeness": 0.19, "payoff": 0.14,
        "pacing": 0.13, "focus": 0.10, "speaker_flow": 0.05,
        "length_fit": 0.05, "standalone": 0.18,
    }
    score = sum(weights[key] * components[key] for key in weights)

    issues: List[str] = []
    if start_quality["start_reason"]:
        issues.append(f"opening {start_quality['start_reason']}")
    if end_quality["end_reason"]:
        issues.append(f"ending {end_quality['end_reason']}")
    if silence > 0.40:
        issues.append(f"{silence * 100:.0f}% dead air")
    if filler > 0.22:
        issues.append(f"{filler * 100:.0f}% hesitation filler")
    if _meaningful_word_count(text) < 45:
        issues.append("too little spoken content")
    if standalone < 55:
        issues.append("needs context from earlier in the video")
    unique_ratio = len({_bare(w["word"]) for w in words}) / max(1, len(words))
    if len(words) >= 60 and unique_ratio < 0.30:
        issues.append("repetitive content")
    if crossings:
        issues.append(f"crosses {crossings} topic break(s)")

    fatal = (
        start_quality["start_score"] < 60
        or end_quality["end_score"] < 45
        or silence > 0.55
        or filler > 0.30
    )
    return {
        "start": start,
        "end": end,
        "duration_s": duration,
        "text": text,
        "text_preview": text[:220],
        "sentence_ids": [s["index"] for s in window],
        "segment_ids": sorted({int(w.get("segment_id") or 0) for w in words}),
        "word_count": len(words),
        "silence_s": round(silence * duration, 2),
        "editorial_score": round(score, 1),
        "editorial": {
            "score": round(score, 1),
            "components": components,
            "start": start_quality["start_score"],
            "end": end_quality["end_score"],
            "silence_ratio": round(silence, 3),
            "filler_ratio": round(filler, 3),
            "speaker_changes": speaker_changes,
            "topic_crossings": crossings,
            "reasons": hook_reasons + payoff_reasons + standalone_reasons,
        },
        "quality": {
            "passed": not fatal,
            "issues": issues,
            "fatal": fatal,
        },
    }


# ---------------------------------------------------------------------------
# Cut plan (dead air + filler removal)
# ---------------------------------------------------------------------------
def _infer_content_type(texts: List[str]) -> str:
    """Heuristically infer the content type from the transcript snippets."""
    combined = " ".join(texts or []).lower()
    if any(word in combined for word in ["quest", "challenge", "mrbeast", "giveaway"]):
        return "vlog"
    if any(word in combined for word in ["podcast", "episode", "guest", "host"]):
        return "podcast"
    if any(word in combined for word in ["game", "play", "level", "hud", "score"]):
        return "gaming"
    if any(word in combined for word in ["story", "tell", "chapter", "beginning", "end"]):
        return "storytelling"
    if any(word in combined for word in ["funny", "laugh", "joke", "hilarious"]):
        return "comedy"
    return "general"

def build_cut_plan(
    clip_start: float,
    clip_end: float,
    words: List[Dict[str, Any]],
    sentences: Optional[List[Dict[str, Any]]] = None,
    *,
    min_gap_s: float = 0.55,
    keep_gap_s: float = 0.24,
    lead_s: float = 0.08,
    tail_s: float = 0.18,
    allow_edge_shift: bool = True,
    silence_recovery_gap_s: float = 1.2,
) -> EditPlan:
    """Turn one clip window into a structured EditPlan.

    Only silence gaps and whole filler utterances are removed: cuts always land
    in a pause, never mid-word, and a clip that would lose too much (or gain
    nothing) is left as one continuous window. The result is a real edit plan,
    and the reasons are stored so the UI can show what was cut and why.
    The returned EditPlan contains all decisions the deterministic rendering
    engine needs — no arbitrary FFmpeg commands are generated here.
    """
    plan: EditPlan = dict(DEFAULTS)
    plan["source_start"] = float(clip_start)
    plan["source_end"] = max(float(clip_start), float(clip_end))

    inside = [
        word for word in words
        if float(word["end"]) > clip_start and float(word["start"]) < clip_end
    ]
    filler_spans: List[Tuple[float, float]] = []
    if sentences:
        for sentence in sentences:
            if not _is_filler_sentence(sentence):
                continue
            start = float(sentence["start"])
            end = float(sentence["end"])
            if end <= clip_start or start >= clip_end:
                continue
            filler_spans.append((start, end))

    def is_filler(word: Dict[str, Any]) -> bool:
        centre = (float(word["start"]) + float(word["end"])) / 2.0
        return any(start - 0.01 <= centre <= end + 0.01 for start, end in filler_spans)

    speech = [word for word in inside if not is_filler(word)]
    if not speech or len(speech) < 3:
        plan["keep_windows"] = [[round(clip_start, 3), round(clip_end, 3)]]
        plan["keep"] = [[round(clip_start, 3), round(clip_end, 3)]]
        plan["silence_cut_plan"] = {"kept_s": 0.0, "removed_s": 0.0, "cuts": 0}
        plan["cuts"] = 0
        plan["removed_s"] = 0.0
        plan["kept_s"] = 0.0
        plan["applied"] = False
        return plan

    # Group consecutive speech words into regions separated by real pauses.
    regions: List[List[Dict[str, Any]]] = [[speech[0]]]
    for word in speech[1:]:
        previous = regions[-1][-1]
        if float(word["start"]) - float(previous["end"]) > min_gap_s:
            regions.append([word])
        else:
            regions[-1].append(word)

    windows: List[List[float]] = []
    for region in regions:
        start = max(clip_start, float(region[0]["start"]) - lead_s)
        end = min(clip_end, float(region[-1]["end"]) + tail_s)
        if windows and start - windows[-1][1] <= keep_gap_s:
            windows[-1][1] = max(windows[-1][1], end)
        else:
            windows.append([start, end])

    windows = [[start, end] for start, end in windows if end - start >= 0.30]
    if not windows:
        windows = [[clip_start, clip_end]]
    windows = _snap_cuts_to_words(windows, inside)
    # Word-snapping may extend a window past the clip edge. The clip window is    # authoritative, but cutting a syllable in half sounds broken: allow a    # small, BOUNDED shift so the cut lands on the word boundary, and otherwise    # pull the edge in to the nearest word boundary instead of truncating.
    if allow_edge_shift:
        windows = _respect_window_edges(windows, inside, clip_start, clip_end)
    else:
        # An explicit in/out point (the timeline editor) is exact: never render
        # past the edge the user placed, even to finish a word.
        windows = [[max(clip_start, min(clip_end, start)),
                    max(clip_start, min(clip_end, end))] for start, end in windows]
    windows = [[round(start, 3), round(end, 3)] for start, end in windows
               if end - start >= 0.30]    # --- preserve large transcription gaps (do not drop real audio by omission) ---
    # A gap with no transcript words is NOT confirmed silence: VAD can drop real    # speech, and a second pass may be budget-exhausted. Treat a large inter-
    # window gap that contains no words as a transcription gap and keep it as a    # silent span, so the render includes the actual audio instead of silently    # dropping it. Small gaps that look like ordinary silence can still be cut.
    # However, for very large gaps (greater than twice the silence_recovery_gap_s),
    # treat them as intentional silence removal rather than transcription gaps.
    if silence_recovery_gap_s > 0 and windows:
        words_by_time: List[Tuple[float, float, str]] = [
            (float(w.get("start", 0)), float(w.get("end", 0)), w.get("word", "") or "")
            for w in words if float(w.get("end", 0)) > clip_start and float(w.get("start", 0)) < clip_end
        ]
        words_by_time.sort()
        filled: List[List[float]] = []
        for i, (start, end) in enumerate(windows):
            if i == 0:
                filled.append([start, end])
                continue
            prev_end = filled[-1][1]
            gap_start = prev_end
            gap_end = start
            gap_s = gap_end - gap_start
            if gap_s <= silence_recovery_gap_s:
                # small gap: ordinary silence; leave it out (already omitted)
                filled.append([start, end])
                continue
            # For very large gaps, treat as intentional silence removal rather than
            # transcription gaps - this prevents adding a third window for clear
            # pauses between speech regions.
            if gap_s > 2.0 * silence_recovery_gap_s:
                # Large gap: just keep the windows as-is, the silence is intentional.
                filled.append([start, end])
                continue
            # Does the gap contain any transcript words? If yes, it is speech that            # wasn't captured -> definitely keep (a recovered-word region already has            # its own window, but be defensive).
            has_words = any(
                ws < gap_end and we > gap_start for ws, we, _ in words_by_time
            )
            if has_words:
                # There are words in the gap but they did not form a window (e.g.
                # recovery placed them but they were filtered by the 0.30s floor).
                # Bridge the gap so the audio is included.
                filled[-1][1] = max(filled[-1][1], end)
            else:
                # Pure transcription gap: keep the silent span so the real audio is                # preserved rather than omitted.
                filled.append([gap_start, gap_end])
                filled.append([start, end])
        windows = [[round(a, 3), round(b, 3)] for a, b in filled if b - a >= 0.30]

    original = clip_end - clip_start
    kept = sum(end - start for start, end in windows)
    removed = max(0.0, original - kept)    # Safety: a cut must never leave a clip too short to stand on its own, and
    # losing almost every word means the timestamps (not the pauses) are the
    # problem. Removing a LARGE share of silence is not damage - it is the
    # whole point of dead-air removal, and refusing it left 12s of dead air in
    # a selected clip. Only the resulting length and total loss are guarded.
    floor = max(3.0, min(6.0, original * 0.25))
    if removed / max(0.001, original) > 0.80 or kept < floor:
        plan["keep_windows"] = [[round(clip_start, 3), round(clip_end, 3)]]
        plan["keep"] = [[round(clip_start, 3), round(clip_end, 3)]]
        plan["silence_cut_plan"] = {"kept_s": 0.0, "removed_s": 0.0, "cuts": 0}
        plan["cuts"] = 0
        plan["removed_s"] = 0.0
        plan["kept_s"] = 0.0
        plan["quality"] = {"passed": False, "issues": ["kept intact: the cut would remove too much material"]}
        plan["applied"] = False
        return plan

    reasons: List[str] = []
    if len(windows) > 1:
        reasons.append(f"{len(windows) - 1} pause/filler cut(s)")

    # --- Determine content type and apply content-aware defaults ---
    # Sample the first and last sentences to infer content type.
    sample_texts: List[str] = []
    if sentences:
        if sentences[0].get("text"):
            sample_texts.append(str(sentences[0]["text"]))
        if sentences[-1].get("text"):
            sample_texts.append(str(sentences[-1]["text"]))
    content_type = _infer_content_type(sample_texts)
    plan["content_type"] = content_type
    if content_type in CONTENT_TYPE_PRESETS:
        preset = CONTENT_TYPE_PRESETS[content_type]
        for key, val in preset.items():
            if key not in ("silence_tolerance",):  # handled separately
                plan[key] = val

    # Adjust silence tolerance based on content type    silence_tolerance = preset.get("silence_tolerance", 0.25) if content_type in CONTENT_TYPE_PRESETS else 0.25

    plan["silence_cut_plan"] = {
        "kept_s": round(kept, 2),
        "removed_s": round(removed, 2),
        "cuts": len(windows) - 1 if len(windows) > 1 else 0,
    }
    plan["kept_s"] = round(kept, 2)
    plan["cuts"] = len(windows) - 1 if len(windows) > 1 else 0
    plan["keep_windows"] = windows
    plan["keep"] = windows
    plan["quality"] = {
        "passed": not (removed / max(0.001, original) > 0.80 or kept < floor),
        "issues": reasons,
        "fatal": removed / max(0.001, original) > 0.80 or kept < floor,
    }
    plan["removed_s"] = round(removed, 2)
    plan["original_s"] = round(original, 2)
    plan["applied"] = len(windows) > 1

    return plan



#: Largest shift allowed to land a cut on a word boundary. Bounded so the
#: rendered clip never drifts noticeably from the requested in/out points.
MAX_EDGE_SHIFT_S = 0.35


def _respect_window_edges(
    windows: List[List[float]],
    words: List[Dict[str, Any]],
    clip_start: float,
    clip_end: float,
    max_shift_s: float = MAX_EDGE_SHIFT_S,
) -> List[List[float]]:
    """Keep edges on word boundaries without changing the clip noticeably.

    An edge inside a spoken word is moved to the nearer word boundary when that
    costs at most ``max_shift_s``; otherwise the word is dropped rather than
    rendered half-spoken. The result stays within ``clip_end + max_shift_s``, so
    one clip can never grow by more than a fraction of a second.
    """
    adjusted: List[List[float]] = []
    for start, end in windows:
        new_start = float(start)
        new_end = float(end)
        for word in words:
            word_start = float(word["start"])
            word_end = float(word["end"])
            if word_start + 0.02 < new_start < word_end - 0.02:
                if new_start - word_start <= max_shift_s:
                    new_start = word_start
                else:
                    new_start = word_end
                break
        for word in words:
            word_start = float(word["start"])
            word_end = float(word["end"])
            if word_start + 0.02 < new_end < word_end - 0.02:
                if word_end - new_end <= max_shift_s:
                    new_end = word_end
                else:
                    new_end = word_start
                break
        if new_end <= new_start:
            continue
        adjusted.append([
            max(clip_start - max_shift_s, new_start),
            min(clip_end + max_shift_s, new_end),
        ])
    return adjusted


def _snap_cuts_to_words(
    windows: List[List[float]],
    words: List[Dict[str, Any]],
) -> List[List[float]]:
    """Never leave a cut inside a spoken word.

    Pause-based windows should already avoid this, but a word can be longer
    than the silence model expects (or the clip edge can land inside one).
    Extending outward by at most `max_extension_s` keeps the utterance intact
    instead of clipping a syllable. Cuts still land in pauses for every
    normal case.
    """
    snapped: List[List[float]] = []
    for start, end in windows:
        for word in words:
            word_start = float(word["start"])
            word_end = float(word["end"])
            if word_start + 0.03 < start < word_end - 0.03:
                start = min(start, word_start)
            if word_start + 0.03 < end < word_end - 0.03:
                end = max(end, word_end)
        snapped.append([start, end])
    if snapped:
        # Merge windows that the snap made overlap.
        merged: List[List[float]] = [snapped[0]]
        for start, end in snapped[1:]:
            if start <= merged[-1][1] + 0.01:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        return merged
    return snapped


def remap_words(
    words: List[Dict[str, Any]],
    keep: List[List[float]],
) -> List[Dict[str, Any]]:
    """Map source word timings onto the rendered timeline after the cuts.

    Words are clipped to the keep-window that contains them and shifted by the
    total duration of the removed material before them, so captions stay in
    sync with the audio after an edit rather than drifting.
    """
    remapped: List[Dict[str, Any]] = []
    if not keep:
        return remapped
    # The output offset of a window is the sum of the lengths of the windows
    # BEFORE it (not the removed time - that would push every later caption
    # past its audio by exactly the amount that was cut).
    window_offsets: List[float] = []
    cursor = 0.0
    for start, end in keep:
        window_offsets.append(cursor)
        cursor += max(0.0, float(end) - float(start))

    for word in words:
        word_start = float(word["start"])
        word_end = float(word["end"])
        for index, (keep_start, keep_end) in enumerate(keep):
            if word_end <= keep_start or word_start >= keep_end:
                continue
            clipped_start = max(word_start, float(keep_start))
            clipped_end = min(word_end, float(keep_end))
            if clipped_end - clipped_start <= 0.01:
                continue
            offset = window_offsets[index] + (clipped_start - float(keep_start))
            remapped.append({
                "word": word["word"],
                "start": round(offset, 3),
                "end": round(offset + (clipped_end - clipped_start), 3),
                "speaker": word.get("speaker"),
            })
    remapped.sort(key=lambda w: w["start"])
    return remapped


def summarise(cut_plan: Dict[str, Any]) -> str:
    """Short human-readable description of the edit, for the UI."""
    if not cut_plan or not cut_plan.get("applied"):
        return "continuous take"
    parts = [f"{cut_plan.get('cuts', 0)} cut(s)", f"{cut_plan.get('removed_s', 0)}s removed"]
    return ", ".join(parts)
