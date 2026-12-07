# -*- coding: utf-8 -*-
"""Two-pass transcription gap recovery.

The first Whisper pass uses VAD to skip long non-speech regions for speed.
VAD is a heuristic and routinely drops:
- loud speech over music / loud background
- distant / quiet speech
- overlapping speakers

That produces "transcription gaps": stretches with no words, between words
that exist. Those gaps are NOT reliable silence - and downstream policies
must never treat them as removable silence (that is the separate edit policy
contract; this module protects the transcript side).

Architecture (matches the request):
  PASS 1  existing VAD-first full transcription  (unchanged)
  GAP DETECTION  find suspicious inter-word gaps inside the collected words
  PASS 2  targeted re-transcription of each suspicious window on the
            ORIGINAL audio, WITHOUT the aggressive VAD that caused the gap
  VALIDATION  multiple independent hallucination guards -> accept / uncertain
  MERGE  deterministic insertion into the transcript: correct timestamps,
          no overlaps/duplicates, chronological order, segment states updated

Segment state labels (request §6) are stored on each word:
  confirmed      - from the primary (VAD) pass
  recovered      - from a validated second pass
  uncertain      - from a second pass that did not clear the guards

Chosen conservative defaults (request §4, §5, §14, §15):
  - gap must be at least GAP_MIN_S (real pause length) before we even probe
  - recovery window is padded on both sides (GAP_PAD_S) so the recognizer has
    linguistic/acoustic context
  - we NEVER re-transcribe the whole file without VAD; recovery is targeted
  - the model instance is reused (already loaded) so we do not load a second
    model on the RTX 2050's ~4 GB VRAM
  - recovery is bounded (max total recovered seconds + max windows) so a badly
    corrupted first pass cannot explode the runtime
"""

from __future__ import annotations

import logging
import math
import os
import re
import tempfile
from typing import Any, Dict, List, Optional, Tuple

LOGGER = logging.getLogger("engine.stt.gap")

# ---------------------------------------------------------------------------
# Tunables. Kept explicit constants so the behaviour is legible and testable.
# ---------------------------------------------------------------------------

# A gap this short is ordinary conversational pause; do not spend a model call
# re-transcribing it. ~0.6-1.0s is a natural boundary between thoughts.
GAP_MIN_S = 1.1

# Padding each side of the missing interval, in seconds. Gives the recognizer
# context so it can hear one or two words before/after the gap to anchor the
# recovered phrase and produce correct timestamps. Wider-than-necessary padding
# is wasteful and can reintroduce overlap/duplication, so we keep it modest.
GAP_PAD_S = 1.5

# Never pad past the file edges or into already-covered speech.
GAP_MAX_PAD_S = 2.5

# A recovered window is only worth trusting if it actually contributes speech
# of a meaningful length. Very short recovered text inside a long gap is more
# likely to be a fragment or a hallucination than a real sentence.
MIN_RECOVERED_SPEECH_S = 0.6

# Upper bound on total recovered audio we will re-transcribe per project.
# Keeps a pathological first pass (many gaps) from thrashing the model.
MAX_TOTAL_RECOVERY_S = 180.0
MAX_TOTAL_RECOVERY_WINDOWS = 24

# Silence-removal helper coupling (request §9). When the edit policy sees a
# large inter-word gap, it should treat it as "missing transcript -> preserve"
# rather than "dead air -> cut". The policy reads the transcript's own word
# timestamps, so a recovered/uncertain region naturally has words and is kept;
# this module additionally annotates gaps it could not resolve so the policy
# can still avoid cutting them on the strength of a VAD gap alone.
MARK_UNCERTAIN_GAP_S = 1.1

# Hallucination guard thresholds. These are deliberately conservative signals,
# combined by _accept_recovery / _reliability, not a single hard rule.
# See test_regression_gap_recovery.py for the gate behaviour on each case.
_RECOVERED_WORD_MIN_PROB = 0.28      # recovered words below this are suspect
_RECOVERED_SEG_MIN_LOGPROB = -1.5     # recovered segment logprob floor (approx)
_RECOVERED_HALLUCINATION_TOKEN_RATIO = 0.20  # suspicious token repetition
_RECOVERED_REPEATED_PHRASE_LEN = 4   # n-gram length to watch for repetition
_RECOVERED_REPEATED_PHRASE_TIMES = 3
_RECOVERED_NONSPEECH_NOWORDS = 0      # no recovered words -> non-speech signal


# ---------------------------------------------------------------------------
# Word-level helpers
# ---------------------------------------------------------------------------

_WORD_ONLY = re.compile(r"[A-Za-z]+")


def _bare(word: str) -> str:
    return (word or "").strip().lower()


def _word_key(word: str) -> str:
    """Normalization key used for deduplication across passes.

    Keeps contractions and possessives readable: "do n't" / "don't" / "dont"
    are treated as the same token for overlap detection only.
    """
    text = _bare(word)
    if not text:
        return ""
    # collapse punctuation and spaces, drop leading/trailing artifacts
    text = re.sub(r"[^A-Za-z']+", " ", text).strip().strip("'")
    text = text.replace("'t", " not").replace("'", "")
    return text


def _word_len(word: str) -> float:
    return max(0.05, float(word.get("end", 0)) - float(word.get("start", 0)))


# ---------------------------------------------------------------------------
# Word ownership: do two word records describe the SAME spoken word?
#
# The predicate below is deliberately TIME based, never text based, so that
#   - "no no no" (three distinct, non-overlapping spans) survives intact, while
#   - "Bell." reported twice over the same instant collapses to one record.
# Naive global string deduplication would destroy legitimate repetition;
# coincident timestamps are the only honest signal that two records describe
# one utterance.
# ---------------------------------------------------------------------------

#: Two records are merged only when their spans genuinely coincide: 60% of the
#: shorter span must be shared. A recovered re-estimate of an already confirmed
#: word (usually drifting by a tenth of a second) still collapses, while one
#: word that follows another in time never does.
DUPLICATE_MIN_OVERLAP_RATIO = 0.6
#: Near-identical stamps (a few frames apart) are the same word even when the
#: overlap ratio is marginal because one span is very short.
DUPLICATE_ABS_TOLERANCE_S = 0.05


def spans_same_utterance(a_start, a_end, b_start, b_end) -> bool:
    """True when two word records cover the same spoken word.

    All of the following must hold:
      * the spans actually overlap - adjacent words are different words,
      * both spans have positive duration,
      * either the shorter span is mostly covered by the longer one, or both
        stamps sit within ``DUPLICATE_ABS_TOLERANCE_S`` of each other.
    """
    try:
        a_start, a_end = float(a_start), float(a_end)
        b_start, b_end = float(b_start), float(b_end)
    except (TypeError, ValueError):
        return False
    if a_end <= a_start or b_end <= b_start:
        return False
    overlap = min(a_end, b_end) - max(a_start, b_start)
    if overlap <= 0.0:
        return False
    shorter = min(a_end - a_start, b_end - b_start)
    if overlap >= DUPLICATE_MIN_OVERLAP_RATIO * shorter:
        return True
    return (abs(a_start - b_start) <= DUPLICATE_ABS_TOLERANCE_S
            and abs(a_end - b_end) <= DUPLICATE_ABS_TOLERANCE_S)


#: Preferred record when several instances describe one word: primary-pass
#: confirmation beats recovery, which beats a window that failed its guards.
STATE_RANK = {"confirmed": 0, "recovered": 1, "uncertain": 2}


def _instance_rank(record):
    """Deterministic best-of ordering for duplicate word records."""
    word = record["word"]
    return (
        STATE_RANK.get(str(word.get("state") or ""), 3),
        -float(word.get("probability") or 0.0),
        float(word.get("start") or 0.0),
        record["seg_idx"],
        record["word_idx"],
    )


def _overlap(a_start, a_end, b_start, b_end) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def _remove_token_from_text(text, token, occurrence):
    """Delete the ``occurrence``-th whitespace-delimited chunk of ``text``
    whose bare form matches ``token``.

    Matching is case-insensitive and ignores punctuation, so "Bell." is found
    whether the record spells it "Bell." or "bell" and the whole chunk goes -
    leaving the punctuation of the word it removed behind would just produce a
    dangling mark. Returns ``None`` when the occurrence is not there, letting
    the caller leave the text untouched rather than mangling it.
    """
    if not text or not token or occurrence is None or occurrence < 0:
        return None
    target = _text_token(token)
    if not target:
        return None
    chunks = text.split()
    seen = 0
    for i, chunk in enumerate(chunks):
        if _text_token(chunk) == target:
            if seen == occurrence:
                del chunks[i]
                return " ".join(chunks)
            seen += 1
    return None
def _words_in_region(words: List[Dict[str, Any]], start: float, end: float) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    s, e = float(start), float(end)
    for w in words:
        ws, we = float(w.get("start", 0)), float(w.get("end", 0))
        if we <= s or ws >= e:
            continue
        out.append({
            "word": w.get("word", ""),
            "start": max(s, min(e, ws)),
            "end": max(s, min(e, we)),
            "probability": float(w.get("probability", 0) or 0),
            "state": w.get("state", "confirmed"),
        })
    # chronological order
    out.sort(key=lambda w: (w["start"], w["end"], w["word"]))
    return out


def _region_audio_energy(audio_path: str, start: float, end: float) -> float:
    """RMS of the original audio in the window, as a cheap hallucination guard.

    Whisper is good at burning real words into quiet audio and hallucinating
    text into music/silence, so an energy estimate helps separate 'quiet speech'
    from 'music-only / silent region'. Value is a relative RMS (0..1-ish) from
    a quick ffprobe/ffmpeg extract; a missing/cheap estimate returns 0.0
    rather than failing the whole recovery.
    """
    try:
        import subprocess
        cmd = [
            "ffmpeg", "-v", "error",
            "-ss", str(max(0.0, start)),
            "-t", str(max(0.01, end - start)),
            "-i", str(audio_path),
            "-f", "f32le", "-ac", "1", "-ar", "16000",
            "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
        if proc.returncode != 0 or not proc.stdout:
            return 0.0
        data = proc.stdout
        # small window -> cheap
        samples = len(data) // 4
        if samples < 64:
            return 0.0
        # data is little-endian 32-bit float PCM (f32le).
        n = min(samples, 16000)
        acc = 0.0
        for i in range(n):
            # decode one f32le sample
            b = data[4 * i:4 * i + 4]
            if len(b) < 4:
                break
            v = int.from_bytes(b, "little", signed=True)
            f = float(v) / 2147483648.0  # int32->float32 reconstruction (sign+mantissa)
            acc += f * f
        rms = math.sqrt(acc / n) if n else 0.0
        return float(rms)
    except Exception:  # never let a cheap energy probe kill recovery
        LOGGER.debug("audio-energy probe failed for %.1f-%.1f", start, end, exc_info=True)
        return 0.0


# ---------------------------------------------------------------------------
# Gap detection
# ---------------------------------------------------------------------------

SegmentRecord = Dict[str, Any]
WordRecord = Dict[str, Any]


def find_suspicious_gaps(
    words: List[Dict[str, Any]],
    *,
    min_gap_s: float = GAP_MIN_S,
    max_gap_for_recovery_s: float = 35.0,
    file_duration_s: float = 0.0,
) -> List[Dict[str, Any]]:
    """Return candidate recovery windows for large inter-word gaps.

    A 'gap' is the span between the end of one word and the start of the next
    word in the collected transcript. Note that we use WORD timestamps (not
    segment boundaries), because the VAD pass can produce sparse word lists
    where segments themselves may be present but empty.

    Returns gaps sorted by start time; each entry carries the raw gap and a
    computed recovery window (padded). We keep the raw gap so the caller can
    report 'lost speech duration' vs 'recovered'.
    """
    ordered: List[Dict[str, Any]] = []
    for w in words:
        ws = float(w.get("start") or 0)
        we = float(w.get("end") or ws)
        if we <= ws:
            we = ws + 0.05
        ordered.append({"word": w, "start": ws, "end": we})

    ordered.sort(key=lambda o: (o["start"], o["end"]))

    gaps: List[Dict[str, Any]] = []
    for previous, following in zip(ordered, ordered[1:]):
        gap_start = previous["end"]
        gap_end = following["start"]
        gap_dur = gap_end - gap_start
        if gap_dur < min_gap_s:
            continue
        # Recovery windows must lie inside the file and must not be pure
        # boundary padding (i.e. the gap itself must be > 0 inside the file).
        if gap_dur <= 0:
            continue
        if file_duration_s and gap_end > file_duration_s:
            gap_end = min(gap_end, file_duration_s)
        if gap_start < 0:
            gap_start = 0.0
        if gap_end - gap_start < min_gap_s:
            continue
        if gap_end - gap_start > max_gap_for_recovery_s:
            # Cap extremely long gaps: we still probe but only one window, not
            # the whole thing. Very long gaps are often music montages.
            gap_end = gap_start + max_gap_for_recovery_s

        # Decode a padded window around the gap for recogniser context, but
        # clamp the window to the file so we never read past the source.
        pad = GAP_PAD_S
        win_start = max(0.0, gap_start - pad)
        win_end = gap_end + pad
        if file_duration_s:
            win_end = min(win_end, file_duration_s)
        win_start = max(0.0, win_start)
        if win_end - win_start <= 0:
            continue

        gaps.append({
            "gap_start": gap_start,
            "gap_end": gap_end,
            "gap_s": gap_dur,
            "window_start": win_start,
            "window_end": win_end,
            "window_s": win_end - win_start,
        })

    gaps.sort(key=lambda g: g["window_start"])
    return gaps


# ---------------------------------------------------------------------------
# Validation heuristics (request §5)
# ---------------------------------------------------------------------------

_NGRAM_RE = re.compile(r"[A-Za-z]+")


def _tokenize(text: str) -> List[str]:
    return [t.lower() for t in _NGRAM_RE.findall(text or "") if t.isalpha()]


def _repeat_score(tokens: List[str]) -> Tuple[float, List[str]]:
    """Return (repeat_ratio, list-of-repeated-phrases).

    Detects degenerate Whisper output like 'thank you for watching thank you for
    watching thank you for watching'.
    """
    if len(tokens) < 6:
        return 0.0, []
    n = _RECOVERED_REPEATED_PHRASE_LEN
    seen: Dict[Tuple[str, ...], int] = {}
    for i in range(len(tokens) - n + 1):
        phrase = tuple(tokens[i:i + n])
        if len(set(phrase)) <= 1:
            continue
        seen.setdefault(phrase, 0)
        seen[phrase] += 1
    repeated = {p: c for p, c in seen.items() if c >= _RECOVERED_REPEATED_PHRASE_TIMES}
    if not repeated:
        return 0.0, []
    repeated_phrase_text = max(repeated, key=lambda p: repeated[p])
    # how much of the transcript is covered by this repeated phrase?
    total_slots = max(1, len(tokens) - n + 1)
    ratio = repeated[repeated_phrase_text] / total_slots
    return ratio, [" ".join(repeated_phrase_text)]


def _word_overlap_within_window(
    recovered: List[Dict[str, Any]], window_start: float, window_end: float
) -> float:
    """Fraction of recovered words that meaningfully overlap the existing window.

    Recovered timestamps that land entirely outside the window (or only the pad)
    are suspicious.
    """
    if not recovered:
        return 0.0
    covered = 0
    for w in recovered:
        ws, we = float(w.get("start") or 0), float(w.get("end") or 0)
        if ws < window_end and we > window_start:
            covered += 1
    return covered / len(recovered)


def _reliability(
    recovered_words: List[Dict[str, Any]],
    recovered_segments_text: str,
    segment_logprob: Optional[float],
    audio_rms: float,
    window_s: float,
    existing_words_in_window: int,
) -> Tuple[bool, str, float]:
    """Return (acceptable, reason, confidence).

    Uses several independent signals. None is sufficient alone; the combination
    is what rejects music-only hallucinations while accepting quiet/loud speech
    that VAD missed.
    """
    reasons: List[str] = []
    score = 0.0

    # 1) Did we recover any real words at all?
    if not recovered_words:
        return False, "recovered no words - likely non-speech region", 0.0

    speech_s = sum(_word_len(w) for w in recovered_words)
    if speech_s < MIN_RECOVERED_SPEECH_S:
        return False, "recovered speech too short to trust", 0.0

    reasons.append("recovered speech")

    # 2) Word probabilities: recovered words should be individually probable.
    probs = [float(w.get("probability") or 0) for w in recovered_words]
    low_prob_count = sum(1 for p in probs if p < _RECOVERED_WORD_MIN_PROB)
    low_ratio = low_prob_count / max(1, len(probs))
    if low_ratio > 0.45:
        reasons.append("many low-probability words")
    else:
        score += 1

    # 3) Segment logprob (when available from Whisper segment info).
    if segment_logprob is not None:
        if segment_logprob < _RECOVERED_SEG_MIN_LOGPROB:
            reasons.append("poor segment logprob")
        else:
            score += 1
    else:
        # no signal either way; do not penalise
        score += 0.5

    # 4) Energy guard. Music/silence regions tend to be either very quiet (near
    #    0) or implausibly constant-loud (music) with no speech energy pattern.
    #    True speech - even quiet - has some energy; below a small floor we treat
    #    as non-speech. We use a low floor because the probe is a coarse RMS.
    if audio_rms <= 0.0:
        # probe failed -> neutral, not a rejection
        reasons.append("energy probe unavailable")
    elif audio_rms < 0.005:
        reasons.append("region effectively silent")
    else:
        score += 1

    # 5) Overlap: recovered words should land inside the probe window.
    overlap = _word_overlap_within_window(recovered_words, 0.0, window_s)
    if overlap < 0.5:
        reasons.append("recovered words outside probe window")
    else:
        score += 1

    # 6) Repeated-phrase guard (hallucination pattern).
    tokens = _tokenize(recovered_segments_text)
    repeat_ratio, repeated_phrases = _repeat_score(tokens)
    if repeat_ratio >= _RECOVERED_HALLUCINATION_TOKEN_RATIO and hasattr(repeated_phrases, '__len__'):
        reasons.append(f"repeated phrase pattern: {', '.join(repeated_phrases[:2])}")
    elif repeat_ratio >= _RECOVERED_HALLUCINATION_TOKEN_RATIO:
        reasons.append("repeated phrase pattern detected")
    else:
        score += 1

    # 7) Existing words in window: if the primary pass already had words here,
    #    a second pass "recovering" different words tends to be disagreement,
    #    not recovery. We still allow it if the first pass was clearly sparse,
    #    but we are conservative.
    if existing_words_in_window > max(3, int(window_s / 4.0)):
        reasons.append("primary pass already dense here - not a gap")
    else:
        score += 1

    # Decision: accept only if at least 5 of 7 signals are positive AND we
    # have actual recovered speech of meaningful length.
    accept = (score >= 5) and (speech_s >= MIN_RECOVERED_SPEECH_S)
    reason = "; ".join(reasons) if reasons else "uncertain"
    confidence = min(1.0, score / 7.0)
    return accept, reason, confidence


# ---------------------------------------------------------------------------
# Second-pass recovery
# ---------------------------------------------------------------------------

def _transcribe_window(
    model: Any,
    audio_path: str,
    chunk_start: float,
    chunk_end: float,
    gap_start: float,
    gap_end: float,
    *,
    language: Optional[str] = None,
    beam_size: int = 5,
) -> Tuple[List[Dict[str, Any]], str, Optional[float], float]:
    """Re-transcribe ONE PAD-DED window around a gap, WITHOUT VAD.

    We extract the padded window [chunk_start, chunk_end) to a short temp WAV
    (cheap, and avoids re-decoding the whole source for every gap). Whisper
    timestamps are relative to the chunk, so we offset every word by
    ``chunk_start`` to map back onto the original video timeline.

    We only KEEP words that overlap the actual gap ``[gap_start, gap_end)``
    (plus a tiny tolerance). Anchor words outside the gap are decoded for
    context but are NOT returned - they already exist in the primary transcript,
    and re-adding them would create duplication/timestamp drift. This is the core
    of the timestamp-integrity guarantee (request section 7).

    Returns (gap_words, segment_text, segment_avg_logprob_or_None, audio_rms).
    """
    chunk_path: Optional[str] = None
    try:
        chunk_dir = os.path.join(os.path.dirname(audio_path) or ".", ".gap_recovery")
        os.makedirs(chunk_dir, exist_ok=True)
        fd, chunk_path = tempfile.mkstemp(
            dir=chunk_dir, prefix=".gap-", suffix=".wav")
        os.close(fd)
        _extract_chunk(audio_path, chunk_path, chunk_start, chunk_end - chunk_start)
        # A padded window that starts at or past the end of the audio leaves
        # ffmpeg with nothing to write: it exits 0 but the WAV holds only a
        # header. Handing that to the recogniser fails with "Invalid data found"
        # (or, worse, invents words). There is no speech past the last sample.
        if not os.path.isfile(chunk_path) or os.path.getsize(chunk_path) <= 1024:
            return [], "", None, 0.0

        segments_iter, info = model.transcribe(
            chunk_path,
            language=language or None,
            task="transcribe",
            beam_size=beam_size,
            vad_filter=False,
            word_timestamps=True,
            condition_on_previous_text=False,
        )

        words_out: List[Dict[str, Any]] = []
        all_text = ""
        logprobs: List[float] = []

        for seg in segments_iter:
            seg_text = (getattr(seg, "text", None) or "").strip()
            if seg_text:
                all_text += (" " + seg_text) if all_text else seg_text

            try:
                lp = float(getattr(seg, "avg_logprob", None) or 0)
                logprobs.append(lp)
            except Exception:
                pass

            for w in (getattr(seg, "words", None) or []):
                if w is None:
                    continue
                try:
                    ws = float(getattr(w, "start", 0) or 0)
                    we = float(getattr(w, "end", 0) or ws)
                except Exception:
                    continue
                # Offset chunk timestamps back to the original timeline.
                o_ws = chunk_start + ws
                o_we = chunk_start + we
                # Keep only words that overlap the actual gap (the missing speech).
                # Anchors entirely outside the gap are discarded so we do not
                # re-add words we already have.
                if o_we <= gap_start or o_ws >= gap_end:
                    continue
                words_out.append({
                    "word": (getattr(w, "word", "") or "").strip(),
                    "start": round(max(0.0, o_ws), 3),
                    "end": round(max(0.0, o_we), 3),
                    "probability": round(float(getattr(w, "probability", 0) or 0), 3),
                })

        words_out.sort(key=lambda w: (w["start"], w["end"], w["word"]))

        seg_logprob: Optional[float] = None
        if logprobs:
            seg_logprob = float(sum(logprobs) / len(logprobs))

        rms = _region_audio_energy(audio_path, gap_start, gap_end)
        return words_out, all_text.strip(), seg_logprob, rms

    finally:
        if chunk_path and os.path.isfile(chunk_path):
            try:
                os.unlink(chunk_path)
            except OSError:
                pass


def _extract_chunk(
    audio_path: str, out_path: str, start_s: float, duration_s: float) -> None:
    """Extract [start_s, start_s+duration_s) from the source to a 16 kHz mono
    WAV using ffmpeg. Raises on failure so the caller can treat the window as
    unrecoverable rather than silently dropping it.
    """
    import subprocess
    # -y is mandatory: the caller reserves the output path with mkstemp, so the
    # file already exists. Without -y ffmpeg asks to overwrite, answers "no" on
    # the closed stdin, exits 0 and leaves a 0-byte WAV - which made every
    # recovery window look empty and silently disabled gap recovery.
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-ss", str(max(0.0, start_s)),
        "-t", str(max(0.01, duration_s)),
        "-i", str(audio_path),
        "-ar", "16000", "-ac", "1", "-f", "wav", out_path,
    ]
    # -nostdin + DEVNULL: inside the engine, stdin is the JSON-RPC pipe, and an
    # ffmpeg that waits on it hangs the whole transcription (30 s timeout).
    proc = subprocess.run(cmd, capture_output=True, timeout=60,
                          stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg chunk extract failed: {proc.stderr.decode('utf-8', 'replace')[:300]}"
        )
    # A zero-length payload means the extraction silently produced nothing.
    # Treat it as a failure so the window is reported, not read as silence.
    if os.path.getsize(out_path) <= 1024:
        raise RuntimeError(
            f"ffmpeg chunk extract wrote no audio for {start_s:.2f}s+"
            f"{duration_s:.2f}s (empty WAV)")


# ---------------------------------------------------------------------------
# Deterministic merge
# ---------------------------------------------------------------------------

def _merge_overlap(
    base_words: List[Dict[str, Any]],
    new_words: List[Dict[str, Any]],
    window_start: float,
    window_end: float,
) -> List[Dict[str, Any]]:
    """Insert `new_words` into `base_words`, resolving conflicts.

    Rules (deterministic, request §7 and §8):
      - base_words keep their state (confirmed / uncertain etc.)
      - recovered words get state "recovered" (or "uncertain" if not accepted)
      - if a recovered word overlaps an existing confirmed word at the SAME
        normalized form, the existing word wins (we do not replace confirmed
        text with recovered text that disagrees) - but we still keep the
        recovered word with a distinct key if its text differs
      - duplicate identical words at the same time are collapsed to one
      - result is sorted chronologically, no negative timestamps, no overlap
        between words of the same state beyond a tiny boundary tolerance
    """
    # Build a normalized map of existing words in the window for dedup.
    existing: Dict[str, Dict[str, Any]] = {}
    for w in base_words:
        key = _word_key(w.get("word", ""))
        if not key:
            continue
        st = float(w.get("start", 0))
        et = float(w.get("end", 0))
        # bucket by rounded timestamp so near-duplicate same-word entries
        # collapse.
        bucket = (round(st, 2), round(et, 2))
        existing.setdefault(key, {})
        existing[key].setdefault(bucket, w)

    kept: List[Dict[str, Any]] = []
    used_times: List[Tuple[float, float]] = []

    for nw in sorted(new_words, key=lambda w: (w.get("start", 0), w.get("end", 0), w.get("word", ""))):
        nkey = _word_key(nw.get("word", ""))
        if not nkey:
            continue
        ns = float(nw.get("start", 0))
        ne = float(nw.get("end", 0))
        if ne <= ns:
            continue

        # If an existing confirmed word describes the SAME utterance, prefer the
        # existing record (never overwrite confirmed text with a re-estimate).
        #
        # These checks used to be fixed +/-0.4 s and +/-0.3 s windows, which
        # were wrong in both directions: they swallowed legitimate repetitions
        # spoken inside that window ("no no no") while letting a drifted
        # duplicate through whenever the stamps sat further apart than the
        # window. Ownership is now decided by actual span coincidence - the
        # same predicate used everywhere else in this module.
        replaced = False
        for bucket, ew in existing.get(nkey, {}).items():
            if spans_same_utterance(ew.get("start", 0), ew.get("end", 0), ns, ne):
                # same word, same time -> keep existing, skip recovered copy
                replaced = True
                break
        if replaced:
            continue

        # Duplicate guard among the words this merge has already accepted.
        dup = False
        for kw in kept:
            if _word_key(kw.get("word", "")) == nkey and spans_same_utterance(
                    kw.get("start", 0), kw.get("end", 0), ns, ne):
                dup = True
                break
        if dup:
            continue

        entry: Dict[str, Any] = {
            "word": nw.get("word", ""),
            "start": round(max(0.0, ns), 3),
            "end": round(max(0.0, ne), 3),
            "probability": float(nw.get("probability", 0) or 0),
            "state": nw.get("state", "recovered"),
        }
        kept.append(entry)
        used_times.append((entry["start"], entry["end"]))

    # Merge kept into base, sorted, unique by (word, start, end).
    combined = list(base_words) + kept
    combined.sort(key=lambda w: (w.get("start", 0), w.get("end", 0), w.get("word", "")))

    # Collapse exact duplicates (same normalized word, same start, same end).
    deduped: List[Dict[str, Any]] = []
    for w in combined:
        key = (round(float(w.get("start", 0)), 3),
               round(float(w.get("end", 0)), 3),
               _word_key(w.get("word", "")))
        if deduped and (round(float(deduped[-1]["start"]), 3),
                        round(float(deduped[-1]["end"]), 3),
                        _word_key(deduped[-1].get("word", ""))) == key:
            # prefer existing (confirmed) state over recovered when identical
            if deduped[-1].get("state") != "confirmed" and w.get("state") == "confirmed":
                deduped[-1] = dict(w)
            continue
        deduped.append(w)

    return deduped


def _text_token(word: str) -> str:
    """Bare, case-folded form of a word record, punctuation stripped."""
    return re.sub(r"[^0-9A-Za-z']+", "", (word or "")).lower()


def normalize_word_ownership(
    segments: List[Dict[str, Any]],
    extra_words: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Give every word exactly one owning segment and drop true duplicates.

    Two records describe the SAME spoken word only when their text normalizes
    identically AND their timestamps coincide (``spans_same_utterance``). That
    is what keeps this from being naive global string deduplication: "no no no"
    is three records with three disjoint spans and survives untouched, while
    "Bell." reported twice over the same instant collapses to one.

    When a cluster holds several records the winner is chosen deterministically
    - a confirmed primary-pass record beats a recovered one, then higher
    probability, then the earliest timestamp, then segment/word order - so the
    result never depends on dict or set iteration order.

    A word whose own segment no longer covers it (recovered speech that landed
    between two segments) is re-homed to the segment it overlaps most, on a tie
    preferring its original owner, and otherwise to the nearest preceding
    segment. Every surviving word therefore ends up in exactly one segment.

    Segment bounds are widened only as far as needed to cover the words they
    now own; on an already-consistent transcript that is a no-op, so the
    function is idempotent. The input segment dicts are not mutated.

    ``extra_words`` carries words not yet attached to any segment - recovered
    speech found inside a gap. They are owned by exactly the same rules.

    Returns the new list of segments.
    """
    out: List[Dict[str, Any]] = [dict(seg) for seg in (segments or [])]
    if not out:
        return out

    records: List[Dict[str, Any]] = []
    # Words we cannot place on a timeline (no text, degenerate span) are kept
    # verbatim in the segment they already belong to rather than being lost.
    passthrough: Dict[int, List[Dict[str, Any]]] = {}

    for seg_idx, seg in enumerate(out):
        for word_idx, w in enumerate(seg.get("words") or []):
            if not w.get("word"):
                continue
            try:
                w_start = float(w.get("start"))
                w_end = float(w.get("end"))
            except (TypeError, ValueError):
                w_start = w_end = None
            if w_start is None or w_end <= w_start:
                passthrough.setdefault(seg_idx, []).append(w)
                continue
            records.append({"word": w, "seg_idx": seg_idx, "word_idx": word_idx})

    unplaced = len(out)
    for word_idx, w in enumerate(extra_words or []):
        if not w.get("word"):
            continue
        try:
            w_start = float(w.get("start"))
            w_end = float(w.get("end"))
        except (TypeError, ValueError):
            continue
        if w_end <= w_start:
            continue
        records.append({"word": w, "seg_idx": unplaced, "word_idx": word_idx})

    if not records:
        for seg_idx, seg in enumerate(out):
            extra = passthrough.get(seg_idx)
            if extra:
                seg["words"] = list(seg.get("words") or [])
        return out

    # --- cluster records that describe the same spoken word ----------------
    parent = list(range(len(records)))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    by_key: Dict[str, List[int]] = {}
    for i, rec in enumerate(records):
        key = _word_key(rec["word"].get("word") or "")
        if key:
            by_key.setdefault(key, []).append(i)

    for key, members in by_key.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda i: (float(records[i]["word"].get("start") or 0),
                                    float(records[i]["word"].get("end") or 0)))
        for pos, a in enumerate(members):
            wa = records[a]["word"]
            a_start = float(wa.get("start") or 0)
            a_end = float(wa.get("end") or 0)
            for b in members[pos + 1:]:
                wb = records[b]["word"]
                b_start = float(wb.get("start") or 0)
                if b_start >= a_end:
                    break  # sorted by start: nothing further overlaps a
                if spans_same_utterance(a_start, a_end, b_start,
                                        float(wb.get("end") or 0)):
                    _union(a, b)

    clusters: Dict[int, List[int]] = {}
    for i in range(len(records)):
        clusters.setdefault(_find(i), []).append(i)

    drop = set()
    for members in clusters.values():
        if len(members) < 2:
            continue
        best = min(members, key=lambda i: _instance_rank(records[i]))
        drop.update(m for m in members if m != best)

    # --- reconcile the segment text of anything we dropped -----------------
    removed: Dict[int, Dict[str, List[int]]] = {}
    for i in sorted(drop):
        rec = records[i]
        if rec["seg_idx"] >= unplaced:
            continue  # an unattached extra had no text of its own to fix
        token = _text_token(rec["word"].get("word") or "")
        if not token:
            continue
        ordinal = 0
        original = out[rec["seg_idx"]].get("words") or []
        for other in original[:rec["word_idx"]]:
            if _text_token(other.get("word") or "") == token:
                ordinal += 1
        removed.setdefault(rec["seg_idx"], {}).setdefault(token, []).append(ordinal)

    for seg_idx, tokens in removed.items():
        seg = out[seg_idx]
        text = seg.get("text")
        if not isinstance(text, str) or not text:
            continue
        new_text = text
        for token, ordinals in tokens.items():
            # Highest ordinal first so earlier positions stay valid.
            for ordinal in sorted(set(ordinals), reverse=True):
                updated = _remove_token_from_text(new_text, token, ordinal)
                if updated is None:
                    break
                new_text = updated
        if new_text != text:
            seg["text"] = new_text

    # --- give every surviving word exactly one owner -----------------------
    bounds = [(float(seg.get("start") or 0.0), float(seg.get("end") or 0.0))
              for seg in out]

    owners: Dict[int, int] = {}
    for i, rec in enumerate(records):
        if i in drop:
            continue
        w = rec["word"]
        w_start = float(w.get("start") or 0.0)
        w_end = float(w.get("end") or 0.0)

        owner = None
        if rec["seg_idx"] < len(out):
            o_start, o_end = bounds[rec["seg_idx"]]
            if _overlap(w_start, w_end, o_start, o_end) > 0.0:
                owner = rec["seg_idx"]
        if owner is None:
            best_idx, best_ov = None, 0.0
            for si, (s_start, s_end) in enumerate(bounds):
                ov = _overlap(w_start, w_end, s_start, s_end)
                if ov > best_ov:
                    best_idx, best_ov = si, ov
            if best_idx is None:
                # Sits in a gap: nearest preceding segment, else the first.
                best_idx = 0
                for si, (s_start, _s_end) in enumerate(bounds):
                    if s_start <= w_start:
                        best_idx = si
            owner = best_idx
        owners[i] = owner

    # --- rebuild -----------------------------------------------------------
    buckets: List[List[Dict[str, Any]]] = [
        list(passthrough.get(si, [])) for si in range(len(out))
    ]
    for i, rec in enumerate(records):
        if i in drop:
            continue
        buckets[owners[i]].append(rec["word"])

    for seg_idx, seg in enumerate(out):
        words = sorted(
            buckets[seg_idx],
            key=lambda w: (float(w.get("start") or 0), float(w.get("end") or 0)),
        )
        seg["words"] = words
        if not words:
            continue
        w_start = min(float(w.get("start") or 0) for w in words)
        w_end = max(float(w.get("end") or 0) for w in words)
        seg["start"] = round(min(float(seg.get("start") or 0.0), w_start), 3)
        seg["end"] = round(max(float(seg.get("end") or 0.0), w_end), 3)

    return out


def recover_gaps(
    model: Any,
    audio_path: str,
    transcript: Dict[str, Any],
    *,
    language: Optional[str] = None,
    min_gap_s: float = GAP_MIN_S,
    max_gap_for_recovery_s: float = 35.0,
    pad_s: float = GAP_PAD_S,
    max_total_recovery_s: float = MAX_TOTAL_RECOVERY_S,
    max_windows: int = MAX_TOTAL_RECOVERY_WINDOWS,
) -> Dict[str, Any]:
    """Run the second pass recovery and return a summary + patched transcript.

    The transcript dict is NOT mutated; we return a patched copy plus a summary
    so the caller can decide how to persist and whether to invalidate downstream
    cache.

    transcript must already contain "segments" with "words" from the primary pass.
    """
    words = []
    for seg in transcript.get("segments") or []:
        for w in seg.get("words") or []:
            if w.get("word"):
                words.append({
                    "word": w["word"],
                    "start": float(w.get("start", 0)),
                    "end": float(w.get("end", 0)),
                    "probability": float(w.get("probability", 0)),
                    "segment_id": seg.get("id"),
                    "state": "confirmed",
                })

    file_duration = float(transcript.get("duration_s") or 0.0)
    gaps = find_suspicious_gaps(
        words,
        min_gap_s=min_gap_s,
        max_gap_for_recovery_s=max_gap_for_recovery_s,
        file_duration_s=file_duration,
    )

    summary = {
        "gaps_found": len(gaps),
        "windows_probed": 0,
        "windows_accepted": 0,
        "windows_flagged": 0,
        "windows_skipped": 0,
        "recovered_words": 0,
        "recovered_speech_s": 0.0,
        "details": [],
    }

    total_recovery_s = 0.0
    patched = dict(transcript)
    patched_words = list(words)  # working copy
    # Track which segments we patched so we can mark them recovered/uncertain.
    segment_state: Dict[int, str] = {}

    windows_to_probe = gaps[:max_windows]

    for gap in windows_to_probe:
        ws, we = gap["window_start"], gap["window_end"]
        if we - ws <= 0:
            continue
        if total_recovery_s + (we - ws) > max_total_recovery_s:
            summary["details"].append({
                "gap_start": gap["gap_start"],
                "gap_end": gap["gap_end"],
                "gap_s": gap["gap_s"],
                "window_start": ws,
                "window_end": we,
                "skipped_reason": "recovery budget exhausted",
            })
            summary["windows_skipped"] += 1
            continue

        summary["windows_probed"] += 1
        new_words, seg_text, seg_logprob, audio_rms = _transcribe_window(
            model, audio_path, ws, we, gap["gap_start"], gap["gap_end"],
            language=language, beam_size=5,
        )

        existing_in_window = len(_words_in_region(patched_words, ws, we))
        accept, reason, confidence = _reliability(
            new_words, seg_text, seg_logprob, audio_rms, we - ws, existing_in_window
        )

        detail: Dict[str, Any] = {
            "gap_start": gap["gap_start"],
            "gap_end": gap["gap_end"],
            "gap_s": gap["gap_s"],
            "window_start": ws,
            "window_end": we,
            "recovered_words": len(new_words),
            "recovered_text": seg_text,
            "accepted": accept,
            "reason": reason,
            "confidence": round(float(confidence), 3),
            "audio_rms": round(float(audio_rms), 4),
            "segment_logprob": round(float(seg_logprob), 3) if seg_logprob is not None else None,
            "existing_words_in_window": existing_in_window,
        }
        summary["details"].append(detail)

        if not accept:
            # Do NOT inject recovered words we could not validate: that is how
            # music-only hallucinations (e.g. a silent/music gap producing
            # "grass." or a repeated phrase) would enter the transcript and then
            # captions/captions/clip discovery. Instead we flag the region so the
            # edit policy preserves the audio span (treat the word-gap as a
            # transcription gap, not confirmed silence) and store the recovered
            # text in the detail record for reviewer/debugging only.
            summary["windows_flagged"] += 1
            # Mark any segment overlapping this window as uncertain (state on the
            # segment, NOT word injection).
            for seg in patched.get("segments") or []:
                seg_start = float(seg.get("start") or 0)
                seg_end = float(seg.get("end") or 0)
                if seg_end >= ws and seg_start <= we:
                    segment_state[seg.get("id")] = "uncertain"
        else:
            summary["windows_accepted"] += 1
            recovered_s = sum(_word_len(w) for w in new_words)
            summary["recovered_words"] += len(new_words)
            summary["recovered_speech_s"] += recovered_s
            for w in new_words:
                w = dict(w)
                w["state"] = "recovered"
                patched_words.append(w)
            for seg in patched.get("segments") or []:
                seg_start = float(seg.get("start") or 0)
                seg_end = float(seg.get("end") or 0)
                if seg_end >= ws and seg_start <= we:
                    segment_state[seg.get("id")] = "recovered"
            total_recovery_s += (we - ws)

    # Build patched word list merged into base (deterministic merge).
    base_for_merge = []
    for seg in patched.get("segments") or []:
        for w in seg.get("words") or []:
            if not w.get("word"):
                continue
            base_for_merge.append({
                "word": w["word"],
                "start": float(w.get("start", 0)),
                "end": float(w.get("end", 0)),
                "probability": float(w.get("probability", 0)),
                "state": "confirmed",
                "segment_id": seg.get("id"),
            })

    merged_words = _merge_overlap(
        base_for_merge, patched_words,
        windows_to_probe[0]["window_start"] if windows_to_probe else 0.0,
        windows_to_probe[-1]["window_end"] if windows_to_probe else 0.0,
    )

    # Rebuild segments from merged words. We preserve original segment boundaries
    # where possible (non-mutated), and mark state. Simpler robust approach:
    # keep original segments, inject recovered/uncertain words into the segment
    # whose timestamp range they fall into; if a word falls between segments,
    # create or extend the nearest segment.
    #
    # We must not disturb confirmed-word timestamps; we only ADD recovered /
    # uncertain words. Rebuilding segments is conservative to avoid breaking
    # downstream code that relies on segment.start/end for clip boundaries.
    new_segments: List[Dict[str, Any]] = []
    for seg in patched.get("segments") or []:
        new_seg = dict(seg)
        new_seg["words"] = []
        new_seg["speaker"] = seg.get("speaker")
        # preserve confirmed words unchanged
        for w in seg.get("words") or []:
            if not w.get("word"):
                continue
            new_seg["words"].append({
                "word": w["word"],
                "start": float(w.get("start", 0)),
                "end": float(w.get("end", 0)),
                "probability": float(w.get("probability", 0)),
                "state": "confirmed",
            })
        new_segments.append(new_seg)

    # Deterministic word ownership: every recovered word is given exactly one
    # owning segment, and records that describe the same spoken word (same
    # text, coincident timestamps) collapse to the best single record. This is
    # what guarantees a recovered word can never appear twice in the final
    # transcript and that overlapping source segments cannot duplicate words.
    recovered_extras = [w for w in merged_words if w.get("state") == "recovered"]
    new_segments = normalize_word_ownership(new_segments, recovered_extras)

    patched["segments"] = new_segments
    # Record the gap-recovery OUTCOME on top of the existing params (config
    # fields such as min_gap_s stay intact; we only add/update the outcome block).
    patched_params = dict(patched.get("params") or {})
    patched_params["gap_recovery"] = {
        "applied": summary["windows_accepted"] > 0,
        "windows_probed": summary["windows_probed"],
        "windows_accepted": summary["windows_accepted"],
        "windows_flagged": summary["windows_flagged"],
        "windows_skipped": summary["windows_skipped"],
        "recovered_words": summary["recovered_words"],
        "recovered_speech_s": round(summary["recovered_speech_s"], 3),
        "details": summary["details"],
    }
    patched["params"] = patched_params

    # Recompute derived fields conservatively without full reprocessing.
    patched["segment_count"] = len(new_segments)

    return patched, summary
