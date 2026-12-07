"""FFmpeg render pipeline: editorial cut + 9:16 reframe + captions + post-QC.

Every render:
- works on a COPY of the source region (the original is only ever read),
- applies the clip's EDIT PLAN (dead air and filler removed, cuts landing only
  in pauses) instead of blindly encoding the raw window,
- composes a genuine 1080x1920 frame: the crop window is an exact 9:16
  rectangle that always fits inside the source (never a stretch, never an
  overflow), positioned by face tracking when it is available,
- burns captions on the EDIT timeline (word timings are remapped, so they stay
  in sync after pauses are removed) inside a platform safe area,
- runs a post-render QC pass that inspects the actual file - streams, audio,
  duration sync, captions, decode errors, black borders and extracted frames -
  before the render is marked complete.

Captions are ASS (libass via ffmpeg -vf/-filter_complex ass=).
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from core import paths
from core.fs import atomic_replace, render_disk_estimate, require_free_space
from core.errors import EngineError, InvalidParamsError
from services.jobs_service import JobCancelled
from services import editorial_service as editorial
from services.ffmpeg_service import sample_content_box
from services.crop_planner import (
    CONTENT_FIRST_PRESETS,
    CONTENT_PRESETS,
    FRAMING_STYLES,
    SAFE_CUT_FACE_TOLERANCE,
    SUBJECT_LOSS_TOLERANCE,
    build_track,
    choose_framing_mode,
    choose_reframe_mode,
    choose_subjectless_mode,
    composition_report,
    content_bounds,
    crop_filter_expression,
    crop_keyframes,
    crop_path_safety,
    crop_window,
    manual_crop_expression,
    repair_track_for_subjects,
    smooth_track,
    _reset_track_on_scene_change,
)

LOGGER = logging.getLogger("engine.render")

RENDER_SCHEMA_VERSION = 2
# Reframe strategies. The three user-facing FRAMING STYLES are "smart",
# "preserve" and "fullscreen"; "auto" is the legacy name for smart, and
# "face"/"center"/"manual" are explicit overrides that must keep behaving
# exactly as before (an explicit request is never second-guessed).
REFRAME_MODES = ("auto", "face", "center", "manual",
                 "smart", "preserve", "fullscreen")

#: Caption presets authored for the FINAL 1080x1920 frame (not the crop).
#: margin_v keeps text above the bottom UI strip of short-form platforms.
CAPTION_PRESETS: Dict[str, Dict[str, Any]] = {
    "clean": {
        "font_name": "Arial",
        "font_size": 54,
        "primary": "&H00FFFFFF",       # white
        "outline": "&H00000000",       # black
        "outline_width": 3,
        "shadow": 0,
        "bold": True,
        "uppercase": False,
        "margin_v": 260,
    },
    "bold": {
        "font_name": "Arial Black",
        "font_size": 60,
        "primary": "&H00FFFFFF",
        "outline": "&H00000000",
        "outline_width": 4,
        "shadow": 1,
        "bold": True,
        "uppercase": True,
        "margin_v": 280,
    },
    "subtitle": {
        "font_name": "Arial",
        "font_size": 46,
        "primary": "&H00FFFFFF",
        "outline": "&H00101010",
        "outline_width": 2,
        "shadow": 0,
        "bold": False,
        "uppercase": False,
        "margin_v": 200,
    },
    "minimal": {
        "font_name": "Arial",
        "font_size": 42,
        "primary": "&H00FFFFFF",
        "outline": "&H00000000",
        "outline_width": 2,
        "shadow": 0,
        "bold": False,
        "uppercase": False,
        "margin_v": 210,
    },
    "podcast": {
        # Opaque box behind the text keeps words readable over busy footage.
        "font_name": "Arial",
        "font_size": 48,
        "primary": "&H00FFFFFF",
        "outline": "&H00000000",
        "outline_width": 1,
        "shadow": 0,
        "bold": True,
        "uppercase": False,
        "margin_v": 240,
        "border_style": 3,
        "back_colour": "&H80000000",
    },
    "high_contrast": {
        "font_name": "Arial Black",
        "font_size": 58,
        "primary": "&H0000FFFF",       # yellow (BGR)
        "outline": "&H00000000",
        "outline_width": 5,
        "shadow": 2,
        "bold": True,
        "uppercase": True,
        "margin_v": 280,
    },
    "pop": {
        # Same look as bold, with a short scale-in so a new line lands with
        # emphasis instead of just appearing.
        "font_name": "Arial Black",
        "font_size": 62,
        "primary": "&H00FFFFFF",
        "outline": "&H00000000",
        "outline_width": 5,
        "shadow": 1,
        "bold": True,
        "uppercase": True,
        "margin_v": 280,
        "animation": r"{\fscx88\fscy88\t(0,140,\fscx100\fscy100)}",
    },
    "karaoke": {
        # Word-by-word highlight; the active word is recoloured as it is said.
        "font_name": "Arial Black",
        "font_size": 56,
        "primary": "&H00FFFFFF",
        "outline": "&H00000000",
        "outline_width": 4,
        "shadow": 1,
        "bold": True,
        "uppercase": True,
        "margin_v": 270,
        "karaoke": True,
        "highlight": "&H0000FFFF",
    },
}

#: Audio treatment for the rendered clip. "original" changes nothing beyond the
#: editor's manual gain; "clean" normalises loudness and removes rumble;
#: "enhanced" adds mild noise reduction for noisy rooms.
AUDIO_MODES = ("original", "clean", "enhanced")
LOUDNESS_TARGET_LUFS = -14.0

OUTPUT_WIDTH = 1080
OUTPUT_HEIGHT = 1920
TARGET_RATIO = 9.0 / 16.0

MAX_TOKENS_PER_CAPTION = 12       # a phrase, not a fixed word count
MAX_CAPTION_CHARS = 42            # both lines together
#: The close-up limit that forces the full-picture fallback lives in
#: crop_planner.choose_reframe_mode, which owns the decision and is tested there.
CAPTION_GAP_S = 0.35             # a pause this long ends a caption block
SENTENCE_END = ".!?\u2026"
SOFT_BREAK = ",;:\u2014\u2013"
# Words that must never END a caption line: leaving "the" or "because" hanging
# at the end of a line is the single most obvious amateur-caption tell.
DANGLING_WORDS = frozenset({
    "a", "an", "the", "and", "but", "or", "nor", "of", "to", "in", "on",
    "at", "for", "with", "from", "by", "as", "into", "onto", "than",
    "is", "are", "was", "were", "be", "been", "being", "am", "do", "does",
    "did", "have", "has", "had", "will", "would", "can", "could", "should",
    "that", "which", "who", "whom", "whose", "if", "so", "then", "because",
    "while", "when", "where", "my", "your", "his", "her", "their", "our",
    "its", "this", "these", "those", "i", "we", "you", "he", "she", "they",
    "it", "not", "no", "just", "very", "really", "about", "like",
})


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    rest = seconds % 60
    return f"{hours:d}:{minutes:02d}:{rest:05.2f}"


def caption_group_for_window(
    words: List[Dict[str, Any]],
    window_start: float,
    window_end: float,
    max_tokens: int = MAX_TOKENS_PER_CAPTION,
) -> List[List[Dict[str, Any]]]:
    """Split the words inside [window_start, window_end] into caption groups."""
    inside = [
        word for word in words
        if float(word.get("end", 0)) > window_start and float(word.get("start", 0)) < window_end
    ]
    groups: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    chars = 0
    for word in inside:
        token = str(word.get("word") or "").strip()
        if not token:
            continue
        if current and (len(current) >= max_tokens or chars + len(token) + 1 > MAX_CAPTION_CHARS):
            groups.append(current)
            current = []
            chars = 0
        current.append(word)
        chars += len(token) + 1
    if current:
        groups.append(current)
    return groups


def build_ass_header(style: Dict[str, Any], play_res_x: int, play_res_y: int) -> str:
    return "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_res_x}",
        f"PlayResY: {play_res_y}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, "
        "ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        (
            f"Style: Cap,{style['font_name']},{style['font_size']},"
            f"{style['primary']},&H000000FF,{style['outline']},"
            f"{style.get('back_colour', '&H00000000')},"
            f"{-1 if style['bold'] else 0},0,0,0,100,100,0,0,"
            f"{int(style.get('border_style', 1))},"
            f"{style['outline_width']},{style['shadow']},2,"
            f"{style.get('margin_h', 90)},{style.get('margin_h', 90)},"
            f"{style['margin_v']},1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text",
    ])


def _clean_token(text: str) -> str:
    return str(text or "").replace("{", "(").replace("}", ")").strip()


def _wrap_caption(tokens: List[str]) -> Optional[str]:
    """Lay a caption phrase out as one or two balanced, readable lines.

    A split is scored, not midpoint-guessed: ending a line on "the" or leaving
    a single orphan word on line two is penalised, and a break right after a
    comma or a clause word is preferred.
    """
    tokens = [token for token in tokens if token]
    if not tokens:
        return None
    if len(tokens) == 1:
        return tokens[0]
    total = sum(len(token) + 1 for token in tokens) - 1
    if len(tokens) <= 4 and total <= 24:
        return " ".join(tokens)          # comfortably one line
    best_split, best_cost = 1, None
    for split in range(1, len(tokens)):
        left, right = tokens[:split], tokens[split:]
        left_len = sum(len(token) + 1 for token in left) - 1
        right_len = sum(len(token) + 1 for token in right) - 1
        cost = abs(left_len - right_len) / max(1.0, float(total))
        if left[-1].lower() in DANGLING_WORDS:
            cost += 1.2
        if len(right) == 1:
            cost += 0.9                  # never strand one word on line two
        if len(right) == 2 and right_len < 7:
            cost += 0.35
        if left[-1][-1:] in SOFT_BREAK:
            cost -= 0.45                 # a clause boundary is a good place
        if right[0].lower() in ("and", "but", "so", "because", "then", "which"):
            cost -= 0.25
        if best_cost is None or cost < best_cost:
            best_split, best_cost = split, cost
    return (" ".join(tokens[:best_split]) + "\\N"
            + " ".join(tokens[best_split:]))


def _caption_text(text: str, style: Dict[str, Any]) -> str:
    """Safe, readable caption text: no control chars, max two wrapped lines."""
    cleaned = _clean_token(text)
    if style.get("uppercase"):
        cleaned = cleaned.upper()
    wrapped = _wrap_caption(cleaned.split()) or ""
    return str(style.get("animation") or "") + wrapped


def parse_ass_dialogues(ass_path: str) -> List[Dict[str, Any]]:
    """Read the caption events actually written to the .ass file.

    Used by post-render QC: the events that were burned are the events that
    get validated, not a reconstruction from the transcript.
    """
    events: List[Dict[str, Any]] = []
    try:
        with open(ass_path, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return events
    for line in lines:
        if not line.startswith("Dialogue:"):
            continue
        parts = line[len("Dialogue:"):].strip().split(",", 9)
        if len(parts) < 10:
            continue
        start = _ass_seconds(parts[1])
        end = _ass_seconds(parts[2])
        if end <= start:
            continue
        events.append({"start": start, "end": end, "text": parts[9].strip()})
    return events


def _ass_seconds(stamp: str) -> float:
    """"0:00:12.34" -> 12.34"""
    try:
        hours, minutes, rest = stamp.strip().split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(rest)
    except (ValueError, AttributeError):
        return 0.0


def _phrase_groups(words: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Group timed words into caption phrases a viewer can actually read.

    A caption breaks where a human would break it: at the end of a sentence,
    at a real pause, on a speaker change, or when the phrase would not fit on
    two lines. It never breaks on a fixed word count, which is what produced
    fragments like "well it turns out he" on a single card.
    """
    groups: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    chars = 0
    previous: Optional[Dict[str, Any]] = None

    def flush() -> None:
        nonlocal current, chars
        if current:
            groups.append(current)
        current, chars = [], 0

    for word in words:
        token = _clean_token(word.get("word"))
        if not token:
            continue
        if previous is not None and current:
            gap = float(word["start"]) - float(previous["end"])
            new_speaker = bool(previous.get("speaker") and word.get("speaker")
                               and previous["speaker"] != word["speaker"])
            if new_speaker or gap > 1.0 or (gap > CAPTION_GAP_S and len(current) >= 2):
                flush()
        if current:
            projected = chars + 1 + len(token)
            if (projected > MAX_CAPTION_CHARS
                    or len(current) >= MAX_TOKENS_PER_CAPTION):
                flush()
        current.append(word)
        chars += len(token) + 1
        previous = word
        # A finished sentence is a perfect place to end a card, as long as the
        # card already holds a readable amount of text.
        if token[-1:] in SENTENCE_END and len(current) >= 3:
            flush()
    flush()
    # A one-word card flashes and reads badly: fold it into a neighbour.
    merged: List[List[Dict[str, Any]]] = []
    for group in groups:
        if merged and len(group) == 1:
            merged[-1].extend(group)
        elif merged and len(merged[-1]) == 1:
            merged[-1].extend(group)
        else:
            merged.append(group)
    return merged


def build_ass_from_words(
    words: List[Dict[str, Any]],
    style: Dict[str, Any],
    clip_duration: Optional[float] = None,
) -> List[str]:
    """Caption events from an already-remapped word stream (edit timeline).

    Groups break at sentence pauses (a gap over 0.8s), on a speaker change, and
    on length, so a caption never spans a cut and never runs off the frame.
    """
    if not words:
        return []
    lines: List[str] = []
    groups = _phrase_groups(words)

    if style.get("karaoke"):
        for group in groups:
            lines.extend(_karaoke_events(group, style, clip_duration))
        return lines

    for group in groups:
        start = float(group[0]["start"])
        end = float(group[-1]["end"])
        if clip_duration is not None:
            start = max(0.0, min(float(clip_duration), start))
            end = max(0.0, min(float(clip_duration), end))
        if end - start < 0.25:
            end = start + 0.25
        text = " ".join(str(word.get("word") or "").strip() for word in group)
        text = _caption_text(text, style)
        if not text:
            continue
        lines.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,{text}"
        )
    return lines


def _karaoke_events(group: List[Dict[str, Any]], style: Dict[str, Any],
                    clip_duration: Optional[float]) -> List[str]:
    """One event per word, with the spoken word recoloured in place.

    Real karaoke: the line stays on screen while the highlight walks through it
    at the word's own timing, so the caption reads ahead instead of flashing.
    """
    tokens = [str(word.get("word") or "").strip().replace("{", "(").replace("}", ")")
              for word in group]
    if style.get("uppercase"):
        tokens = [token.upper() for token in tokens]
    tokens = [token for token in tokens if token]
    if not tokens:
        return []
    plain = " ".join(tokens)
    midpoint = len(tokens) // 2 if len(tokens) >= 3 and len(plain) > 18 else 0
    highlight = str(style.get("highlight") or "&H0000FFFF")
    primary = str(style.get("primary") or "&H00FFFFFF")
    prefix = str(style.get("animation") or "")
    events: List[str] = []
    for index, word in enumerate(group[:len(tokens)]):
        parts = [
            f"{{\\c{highlight}}}{token}{{\\c{primary}}}" if position == index else token
            for position, token in enumerate(tokens)
        ]
        if midpoint:
            text = " ".join(parts[:midpoint]) + "\\N" + " ".join(parts[midpoint:])
        else:
            text = " ".join(parts)
        start = float(word["start"])
        following = group[index + 1] if index + 1 < len(group) else None
        end = float(following["start"]) if following is not None else float(word["end"])
        end = max(end, start + 0.08)
        if clip_duration is not None:
            start = max(0.0, min(float(clip_duration), start))
            end = max(0.0, min(float(clip_duration), end))
        if end <= start:
            continue
        events.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,{prefix}{text}"
        )
    return events


def build_ass_events(
    segments: List[Dict[str, Any]],
    clip_start: float,
    clip_end: float,
    style: Dict[str, Any],
    target_height: int,
) -> List[str]:
    """Legacy (uncut) caption path: one Dialogue line per caption group.

    Kept for callers that pass a raw transcript window; the render pipeline
    uses `build_ass_from_words` so captions follow the EDIT timeline.
    """
    del target_height  # styles are authored for the final 1080x1920 frame
    lines: List[str] = []
    for segment in segments:
        seg_start = float(segment.get("start", 0))
        seg_end = float(segment.get("end", 0))
        if seg_end <= clip_start or seg_start >= clip_end:
            continue
        words = segment.get("words") or []
        groups = (caption_group_for_window(words, seg_start, seg_end)
                  if words else
                  [[{"word": str(segment.get("text") or "").strip(),
                     "start": max(seg_start, clip_start),
                     "end": min(seg_end, clip_end)}]])
        for group in groups:
            if not group:
                continue
            start = max(float(group[0]["start"]), clip_start) - clip_start
            end = min(float(group[-1]["end"]), seg_end, clip_end) - clip_start
            if end - start < 0.05:
                continue
            text = " ".join(str(word.get("word") or "").strip() for word in group).strip()
            if not text:
                continue
            if style["uppercase"]:
                text = text.upper()
            text = text.replace("{", "").replace("}", "")
            lines.append(
                f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,{text}"
            )
    return lines


def write_ass_file(
    path: str,
    segments: List[Dict[str, Any]],
    clip_start: float,
    clip_end: float,
    preset: str,
    play_res_x: int,
    play_res_y: int,
    keep: Optional[List[List[float]]] = None,
) -> int:
    """Write the ASS subtitle file and return the number of caption events.

    With a cut plan the transcript words are remapped onto the rendered
    timeline first; without one the legacy window path is used.
    """
    style = dict(CAPTION_PRESETS.get(preset, CAPTION_PRESETS["clean"]))
    header = build_ass_header(style, play_res_x, play_res_y)
    if keep:
        words = editorial.iter_words(segments)
        remapped = [
            word for word in editorial.remap_words(words, keep)
            if float(word["end"]) > 0.0
        ]
        duration = sum(float(end) - float(start) for start, end in keep)
        events = build_ass_from_words(remapped, style, duration)
    else:
        events = build_ass_events(segments, clip_start, clip_end, style, play_res_y)
    paths.ensure_dir(os.path.dirname(path))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(header + "\n" + "\n".join(events) + "\n")
    LOGGER.info("ASS captions written: %s (%d events)", path, len(events))
    return len(events)


# drawtext needs an explicit fontfile on this machine: without one FFmpeg
# falls back to fontconfig, which is absent and makes the filter segfault.
FONT_CANDIDATES = (
    os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", "arial.ttf"),
    os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", "segoeui.ttf"),
    os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", "verdana.ttf"),
)
OVERLAY_FONT_CACHE: Optional[str] = None


def find_overlay_font() -> Optional[str]:
    """First existing system font usable by drawtext, or None."""
    global OVERLAY_FONT_CACHE
    if OVERLAY_FONT_CACHE is not None:
        return OVERLAY_FONT_CACHE or None
    for candidate in FONT_CANDIDATES:
        if os.path.isfile(candidate):
            OVERLAY_FONT_CACHE = candidate
            return candidate
    OVERLAY_FONT_CACHE = ""
    LOGGER.warning("No system font found for text overlays; overlays disabled")
    return None


def _normalise_overlay(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Validate/clean one text overlay definition."""
    text = str(raw.get("text") or "").strip()
    return {
        "text": text[:120],
        "x": max(0, min(OUTPUT_WIDTH, int(raw.get("x", 60)))),
        "y": max(0, min(OUTPUT_HEIGHT, int(raw.get("y", 120)))),
        "size": max(12, min(160, int(raw.get("size", 64)))),
        "color": str(raw.get("color") or "white")[:20],
    }


def drawtext_filter(overlay: Dict[str, Any]) -> str:
    """Build one quoted drawtext filter. Empty string when unavailable."""
    font = find_overlay_font()
    if not font or not overlay.get("text"):
        return ""
    text = str(overlay["text"]).replace("\\", " ").replace(":", " ")
    text = text.replace("'", "").replace("%", "")
    vf = (
        "drawtext=" + _vf_quoted(f"fontfile={_ffescape(font)}")
        + ":text=" + _vf_quoted(text)
        + f":fontcolor={overlay.get('color') or 'white'}"
        + f":fontsize={overlay.get('size', 64)}"
        + f":x={overlay.get('x', 60)}"
        + f":y={overlay.get('y', 120)}"
        + ":box=1:boxcolor=black@0.55:boxborderw=12"
    )
    return vf


def _remap_cut_plan(clip: Dict[str, Any], words: List[Dict[str, Any]],
                    sentences: List[Dict[str, Any]],
                    allow_edge_shift: bool = True) -> Dict[str, Any]:
    """Use the stored edit plan when valid, otherwise plan the cut now.

    Re-planning at render time keeps older projects (discovered before the
    editorial layer existed) working without a migration.
    """
    start = float(clip["start"])
    end = float(clip["end"])
    stored = clip.get("edit_plan") or {}
    keep = stored.get("keep")
    valid = (
        isinstance(keep, list) and keep
        and all(isinstance(window, (list, tuple)) and len(window) == 2 for window in keep)
    )
    if valid:
        cleaned: List[List[float]] = []
        for window_start, window_end in keep:
            a = max(start, float(window_start))
            b = min(end, float(window_end))
            if b - a >= 0.2:
                cleaned.append([round(a, 3), round(b, 3)])
        if cleaned:
            total = sum(b - a for a, b in cleaned)
            return {
                **stored,
                "keep": cleaned,
                "kept_s": round(total, 2),
                "removed_s": round(max(0.0, (end - start) - total), 2),
                "cuts": len(cleaned) - 1,
                "applied": len(cleaned) > 1,
            }
    return editorial.build_cut_plan(start, end, words, sentences,
                                    allow_edge_shift=allow_edge_shift)


def _source_time_for(output_time: float, keep: List[List[float]]) -> float:
    """Map a time on the edited timeline back to the source timeline."""
    cursor = 0.0
    for start, end in keep:
        length = float(end) - float(start)
        if output_time <= cursor + length:
            return float(start) + (output_time - cursor)
        cursor += length
    return float(keep[-1][1]) if keep else output_time


def _segments_for_output(keep: List[List[float]], clip_start: float) -> List[Tuple[float, float]]:
    return [(float(a) - clip_start, float(b) - clip_start) for a, b in keep]


# ----------------------------------------------------------------------------
# Service
# ----------------------------------------------------------------------------
class RenderService:
    def __init__(self, settings_service, storage_service, projects_service,
                 ffmpeg_service, transcription_service, vision_service):
        self._settings = settings_service
        self._storage = storage_service
        self._projects = projects_service
        self._ffmpeg = ffmpeg_service
        self._transcription = transcription_service
        self._vision = vision_service

    # ------------------------------------------------------------------ paths
    def _output_dir(self, project_id: str) -> str:
        return paths.safe_join(self._storage.data_root, "output", project_id)

    def _render_path(self, project_id: str, render_id: str) -> str:
        return paths.safe_join(self._output_dir(project_id), f"{render_id}.mp4")

    def _meta_path(self, project_id: str, render_id: str) -> str:
        return paths.safe_join(self._output_dir(project_id), f"{render_id}.json")

    def list_renders(self, project_id: str) -> List[Dict[str, Any]]:
        """Newest-first render summaries (full detail via get_render)."""
        directory = self._output_dir(project_id)
        if not os.path.isdir(directory):
            return []
        renders: List[Dict[str, Any]] = []
        for entry in sorted(os.listdir(directory)):
            if not entry.endswith(".json"):
                continue
            try:
                with open(os.path.join(directory, entry), "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                if isinstance(data, dict):
                    renders.append({
                        "id": data.get("id"),
                        "clip_id": data.get("clip_id"),
                        # "clip" for a single-clip render, "editor" for a joined
                        # edit render produced by the Phase 5 editor.
                        "origin": data.get("origin") or "clip",
                        "created_at": data.get("created_at"),
                        "status": data.get("status"),
                        "elapsed_s": data.get("elapsed_s"),
                        "output": data.get("output") or {},
                        "qc": data.get("qc") or {},
                        "clip": data.get("clip") or {},
                        "plan": {
                            "reframe_mode": (data.get("plan") or {}).get("reframe_mode"),
                            "framing_style": (data.get("plan") or {}).get("framing_style"),
                            "content_preset": (data.get("plan") or {}).get("content_preset"),
                            "fallback": (data.get("plan") or {}).get("fallback"),
                            "fallback_reason": (data.get("plan") or {}).get("fallback_reason"),
                            "safety": (data.get("plan") or {}).get("safety"),
                            "captions": (data.get("plan") or {}).get("captions") or {},
                            "edit": (data.get("plan") or {}).get("edit") or {},
                        },
                    })
            except (OSError, json.JSONDecodeError):
                continue
        renders.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return renders

    def get_render(self, project_id: str, render_id: str) -> Dict[str, Any]:
        path = self._meta_path(project_id, render_id)
        if not os.path.isfile(path):
            raise EngineError(f"Unknown render: {render_id}", code="NOT_FOUND")
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    # ------------------------------------------------------------------- plan
    def _plan(self, project_id: str, clip: Dict[str, Any],
              options: Dict[str, Any]) -> Dict[str, Any]:
        """Build the full render plan: edit, reframe, captions, encode settings."""
        probe = self._ffmpeg.probe(clip["source_path"])
        video = probe.get("video") or {}
        source_width = int(video.get("width") or 0)
        source_height = int(video.get("height") or 0)
        if not source_width or not source_height:
            raise EngineError("Source has no readable video stream", code="INVALID_SOURCE")
        keep = clip.get("keep") or [[float(clip["start"]), float(clip["end"])]]
        output_duration = float(clip.get("duration_s") or 0.0)
        if output_duration <= 0:
            output_duration = sum(float(b) - float(a) for a, b in keep)

        track: List[Dict[str, Any]] = []
        detector = None
        samples: List[Dict[str, Any]] = []
        reframe_mode = str(options.get("reframe") or "auto")
        if reframe_mode not in REFRAME_MODES:
            raise InvalidParamsError(f"reframe must be one of {sorted(REFRAME_MODES)}")
        # What the caller asked for, before the plan rewrites it to the mode it
        # actually chose (kept so "auto" stays quality-first below).
        requested = reframe_mode
        # The user-facing framing style and content preset. "auto" is the
        # legacy spelling of Smart Auto; "face"/"center"/"manual" are explicit
        # overrides and keep their old behaviour untouched.
        if requested in ("auto", "smart"):
            style: Optional[str] = "smart"
        elif requested == "preserve":
            style = "preserve"
        elif requested == "fullscreen":
            style = "fullscreen"
        else:
            style = None
        content_preset = str(options.get("content_preset") or "general")
        if content_preset not in CONTENT_PRESETS:
            raise InvalidParamsError(
                f"content_preset must be one of {sorted(CONTENT_PRESETS)}")
        # Measure where the real picture lives: sources are routinely padded
        # with a few pixels of black, and cropping against the nominal frame
        # size upscaled that padding into a visible black pillar.
        content_rect: Optional[Dict[str, Any]] = None
        try:
            content_rect = self._ffmpeg.content_rect(
                clip["source_path"], output_duration)
        except Exception as exc:  # noqa: BLE001 - padding detection is optional
            LOGGER.info("Content-rectangle detection unavailable: %s", exc)
        content_x, _content_y, content_w, _content_h = content_bounds(
            source_width, source_height, content_rect)
        crop_width, crop_height = crop_window(content_w, _content_h)
        needs_tracking = source_width > crop_width + 2 or source_height > crop_height + 2
        fallback_reason = ""
        safety: Optional[Dict[str, Any]] = None
        # Preserve Full Frame is STRICT: no automatic decision may crop the
        # picture, so face analysis is not even consulted.
        if style == "preserve":
            reframe_mode = "fit"
            track = []
        # "face" forces tracking; the automatic styles track when the frame
        # has to move. Fallback is NOT a blind centre crop: when the detector
        # finds no face (hands, whiteboard, wide shot, tiny speaker) the frame
        # is composed on the picture's own structure, and only a genuinely
        # featureless frame stays centred.
        elif (style in ("smart", "fullscreen") or requested == "face") and needs_tracking:
            job = options.get("_job")
            relative = self._vision.sample_timestamps(
                output_duration,
                interval_s=float(options.get("sample_interval_s") or 0.8),
            )
            # Sample the EDIT timeline, read the matching source frames: this
            # is what aligns the crop with what the viewer sees. `keep` holds
            # ABSOLUTE source times, so the mapping already returns absolute
            # times - adding the clip start again would sample elsewhere.
            source_times = [_source_time_for(t, keep) for t in relative]
            if self._vision.info()["import_ok"]:
                try:
                    detector = self._vision.load_detector()
                    if job is not None:
                        job.update(progress=16.0,
                                   message=f"Sampling faces... {len(relative)} frames")
                    samples = self._vision.detect_faces_at(
                        detector, clip["source_path"], source_times)
                    for sample, output_t in zip(samples, relative):
                        sample["t"] = round(float(output_t), 3)
                    track = build_track(samples, source_width, source_height)
                    if track:
                        track = smooth_track(track, window=3)
                    # --- SCENE-CHANGE DETECTION AND TRACK RESET ---
                    # If the source has notable visual energy shifts between
                    # consecutive sampled frames, treat it as a scene change and
                    # reset the crop track so framing doesn't carry over from
                    # one scene to the next.
                    if len(track) >= 3:
                        track = _reset_track_on_scene_change(
                            track, samples, source_width, source_height)
                    # Composition: pick the group a 9:16 window can actually
                    # hold, then follow it. The full picture over a blurred
                    # backdrop is reserved for the two cases a crop cannot
                    # serve - a close-up too big to crop, and a real crowd the
                    # best window cannot represent. Everything else (including
                    # a three-person group spread across the frame) is cropped
                    # and tracked, so subjects stay large and the frame is not
                    # reduced to a strip of picture.
                    tallest = 0.0
                    for sample in samples:
                        for box in sample.get("boxes") or []:
                            tallest = max(tallest, float(box.get("h") or 0.0))
                    report = composition_report(samples, source_width, source_height)
                    content_first = (style == "smart"
                                     and content_preset in CONTENT_FIRST_PRESETS)
                    if requested == "face":
                        mode, reason = choose_reframe_mode(
                            report, crop_height, tallest * source_height)
                    elif content_first:
                        # Gameplay / animation: the picture IS the subject. A
                        # stylised face or a HUD is not a talking head, so the
                        # face track is not trusted; the content-focus path
                        # decides (and composes the whole picture if diffuse).
                        mode, reason = "content", (
                            f"{content_preset} preset: framing on picture content")
                    else:
                        mode, reason = choose_framing_mode(
                            style or "smart", content_preset, report, crop_height,
                            tallest * source_height)
                    quality = report.get("quality") or {}
                    LOGGER.info(
                        "Composition: %s (%s); style=%s preset=%s; crop window "
                        "holds %.1f face(s), %.0f%% of visible faces, widest "
                        "%.2f crop widths, quality %.2f/1.00",
                        mode, reason, style or requested, content_preset,
                        report["avg_faces"],
                        100.0 * report["focus_share"], report["max_span"],
                        float(quality.get("score") or 0.0))
                    if content_first:
                        # Hand over to the content-focus path below.
                        reframe_mode = "content"
                        track = []
                    elif mode == "fit":
                        reframe_mode = "fit"
                        track = []
                    elif mode == "crop":
                        # A tracked crop: the plan records what actually made
                        # the frame, not the style name that asked for it.
                        reframe_mode = "face"
                except Exception as exc:  # noqa: BLE001 - degrade, never fail
                    LOGGER.warning("Face tracking failed (%s) - framing on content", exc)
                    track = []
                if not track and reframe_mode != "fit":
                    focus = None
                    try:
                        focus = self._vision.detect_content_focus(
                            clip["source_path"], source_times)
                    except Exception as exc:  # noqa: BLE001
                        LOGGER.info("Content framing unavailable: %s", exc)
                    # The automatic styles are quality-first: when nothing
                    # reliable can be framed, the whole picture is composed
                    # over a blurred backdrop instead of guessing at a crop and
                    # cutting the content out of it. Fullscreen Crop prefers a
                    # filled frame, so it frames on content and only centres
                    # when the picture gives it nothing. An explicit "face"
                    # request keeps the old centre-crop fallback, because the
                    # caller asked for a tracked crop specifically.
                    if style in ("smart", "fullscreen"):
                        if style == "fullscreen":
                            if focus:
                                track = [{"t": round(float(t), 3),
                                          "cx_norm": focus["cx_norm"],
                                          "cy_norm": focus.get("cy_norm", 0.5),
                                          "composition": "content"} for t in relative]
                                reframe_mode = "content"
                                LOGGER.info(
                                    "No face found - fullscreen crop on picture "
                                    "content (cx=%.2f)", focus["cx_norm"])
                            else:
                                reframe_mode = "center"
                                LOGGER.info(
                                    "No face and no dominant region - centred "
                                    "fullscreen crop")
                        else:
                            mode, reason = choose_subjectless_mode(
                                source_width, source_height, focus)
                            LOGGER.info("No face found - %s: %s", mode, reason)
                            if mode == "fit" or not focus:
                                reframe_mode = "fit"
                                track = []
                            else:
                                track = [{"t": round(float(t), 3),
                                          "cx_norm": focus["cx_norm"],
                                          "cy_norm": focus.get("cy_norm", 0.5),
                                          "composition": mode} for t in relative]
                                reframe_mode = mode
                    elif focus:
                        track = [{"t": round(float(t), 3),
                                  "cx_norm": focus["cx_norm"],
                                  "cy_norm": focus.get("cy_norm", 0.5),
                                  "composition": "content"} for t in relative]
                        reframe_mode = "content"
                        LOGGER.info(
                            "No face found - framing on picture content "
                            "(cx=%.2f, window share %.2f)",
                            focus["cx_norm"], focus.get("window_share") or 0.0)
                    else:
                        reframe_mode = "center"
                        LOGGER.info(
                            "No face and no dominant region - using centre crop")
            else:
                reframe_mode = "center"
                LOGGER.info("Vision unavailable - using centre crop")

        keyframes = (
            crop_keyframes(track, source_width, source_height)
            if track else [{"t": 0.0, "cx_norm": 0.5, "cy_norm": 0.5}]
        )
        # --- subject safety on the DRAWN crop path -------------------------
        # The composition score grades each sample's own best window, but the
        # renderer draws the smoothed, keyframed, pan-limited path through
        # those samples. A window that clears a face at every sample can still
        # cut it halfway between two keyframes - which is exactly how a sliced
        # presenter reached a finished render. Audit what FFmpeg will actually
        # draw, try to move the window to keep the subjects whole, and only
        # then fall back to the full picture.
        if (style in ("smart", "fullscreen") and track
                and reframe_mode not in ("fit", "manual", "content", "center")):
            safety = crop_path_safety(
                keyframes, samples, source_width, source_height, content_rect)
            unsafe = bool(safety["face_frames"]) and (
                safety["sliced_ratio"] > SAFE_CUT_FACE_TOLERANCE
                or safety["missing_ratio"] > SUBJECT_LOSS_TOLERANCE)
            if unsafe:
                repaired_track, moved = repair_track_for_subjects(
                    track, samples, source_width, source_height, content_rect)
                if moved:
                    keyframes = crop_keyframes(
                        repaired_track, source_width, source_height)
                    track = repaired_track
                    safety = crop_path_safety(
                        keyframes, samples, source_width, source_height, content_rect)
                    unsafe = (safety["sliced_ratio"] > SAFE_CUT_FACE_TOLERANCE
                              or safety["missing_ratio"] > SUBJECT_LOSS_TOLERANCE)
                    LOGGER.info("Crop repair moved %d point(s): %s",
                                moved, safety["reason"])
            if unsafe:
                fallback_reason = str(safety.get("reason") or
                                      "the crop does not keep the subject whole")
                LOGGER.warning("Crop rejected by subject safety (%s) - "
                               "composing the whole picture", fallback_reason)
                reframe_mode = "fit"
                track = []
                keyframes = [{"t": 0.0, "cx_norm": 0.5, "cy_norm": 0.5}]
        if reframe_mode == "fit":
            # No crop at all: the encode step builds the fit composition.
            crop = {"filter": "", "keyframes": [],
                    "crop_width": source_width, "crop_height": source_height,
                    "content_rect": {"x": content_x, "y": _content_y,
                                     "width": content_w, "height": _content_h}}
        manual: Optional[Dict[str, Any]] = None
        if reframe_mode == "manual":
            # Phase 5 manual override: the editor supplies a position and a
            # zoom factor instead of a tracked face.
            x_norm = float(options.get("manual_x_norm", 0.5))
            y_norm = float(options.get("manual_y_norm", 0.5))
            zoom = float(options.get("manual_zoom", 1.0))
            if not 0.0 <= x_norm <= 1.0:
                raise InvalidParamsError("manual_x_norm must be between 0 and 1")
            if not 0.0 <= y_norm <= 1.0:
                raise InvalidParamsError("manual_y_norm must be between 0 and 1")
            if not 1.0 <= zoom <= 3.0:
                raise InvalidParamsError("manual_zoom must be between 1 and 3")
            manual = {"x_norm": round(x_norm, 4), "y_norm": round(y_norm, 4),
                      "zoom": round(zoom, 3)}
            crop = manual_crop_expression(x_norm, zoom, source_width, source_height,
                                          y_norm, content_rect)
        elif reframe_mode != "fit":
            # "fit" already set its (empty) crop above - never overwrite it.
            crop = crop_filter_expression(
                keyframes, source_width, source_height, output_duration,
                content_rect)
        del detector

        # Captions
        audio_mode = str(options.get("audio_mode") or "clean")
        if audio_mode not in AUDIO_MODES:
            raise InvalidParamsError(
                f"audio_mode must be one of {list(AUDIO_MODES)}")

        preset_name = str(options.get("caption_preset") or "clean")
        captions = {
            "enabled": bool(options.get("captions", True)),
            "preset": preset_name if preset_name in CAPTION_PRESETS else "clean",
        }
        compositions = sorted({str(p.get("composition")) for p in track if p.get("composition")})
        # The PROBE is the authority on whether the source has audio: a
        # project flag can be stale, and muxing an empty audio track over a
        # real recording would be a silent bug.
        source_audio = bool((probe.get("audio") or {}).get("codec"))
        return {
            "source": {
                "path": clip["source_path"], "width": source_width,
                "height": source_height, "has_audio": source_audio,
            },
            "output": {"width": OUTPUT_WIDTH, "height": OUTPUT_HEIGHT},
            "reframe_mode": reframe_mode,
            # What the USER asked for (smart / preserve / fullscreen, or a
            # legacy explicit mode). Persisted so review can show it.
            "framing_style": style or requested,
            "content_preset": content_preset,
            "requested_reframe": requested,
            "fallback_reason": fallback_reason,
            "safety": safety,
            "content_rect": {"x": content_x, "y": _content_y,
                             "width": content_w, "height": _content_h},
            "track_points": len(track),
            "compositions": compositions,
            "crop": crop,
            "captions": captions,
            "manual": manual,
            "edit": {
                "keep": [[round(float(a), 3), round(float(b), 3)] for a, b in keep],
                "cuts": max(0, len(keep) - 1),
                "removed_s": float(clip.get("edit_removed_s") or 0.0),
                "applied": len(keep) > 1,
            },
            "audio_gain_db": round(float(options.get("audio_gain_db") or 0.0), 2),
            "audio_mode": audio_mode,
            "overlays": [
                _normalise_overlay(o) for o in (options.get("overlays") or [])
                if isinstance(o, dict)
            ],
        }

    # ------------------------------------------------------------------ render
    def render(self, job, project: Dict[str, Any], clip: Dict[str, Any],
               options: Dict[str, Any]) -> Dict[str, Any]:
        project_id = project["id"]
        clip_id = str(clip.get("id") or "")
        if not clip_id:
            raise InvalidParamsError("clip id is required")
        source = project.get("source_media") or {}
        if not source.get("path") or not os.path.isfile(source["path"]):
            raise EngineError("Project has no source media on disk", code="INVALID_SOURCE")
        transcript = self._transcription.get_transcript(project_id)
        if transcript.get("status") != "ready":
            raise EngineError("Transcription must be complete before rendering", code="TRANSCRIPT_NOT_READY")

        requested_duration = float(clip.get("duration_s") or 0)
        if requested_duration <= 0:
            raise InvalidParamsError("clip duration_s must be positive")

        render_id = f"r-{time.strftime('%Y%m%d%H%M%S')}-{clip_id}"
        output_path = self._render_path(project_id, render_id)
        ass_path = output_path.replace(".mp4", ".ass")
        started = time.perf_counter()

        segments = transcript.get("segments") or []
        words = editorial.iter_words(segments)
        sentences = editorial.split_sentences(segments, words)
        if options.get("continuous_edit"):
            # Ranking and other narration-timed timelines own their exact
            # visual span; editorial silence removal would shorten the video
            # away from the narration it was planned around.
            cut_plan = {"keep": [[float(clip["start"]), float(clip["end"])]],
                        "applied": False, "cuts": 0, "removed_s": 0.0,
                        "kept_s": round(float(clip["end"]) - float(clip["start"]), 2)}
        else:
            cut_plan = _remap_cut_plan(
                clip, words, sentences,
                allow_edge_shift=not bool(options.get("exact_clip_bounds")))
        keep = cut_plan.get("keep") or [[float(clip["start"]), float(clip["end"])]]
        output_duration = sum(float(b) - float(a) for a, b in keep)
        if output_duration < 1.0:
            raise EngineError("The edit plan leaves less than a second of video",
                              code="INVALID_EDIT")

        options = dict(options)
        options["_job"] = job
        # A render with no explicit framing takes the PROJECT's saved style:
        # that is what makes the setting survive a restart and reach the
        # renderer instead of living in a dropdown.
        framing = project.get("framing") or {}
        if not options.get("reframe"):
            options["reframe"] = str(framing.get("style") or "auto")
        if not options.get("content_preset"):
            options["content_preset"] = str(framing.get("content_preset") or "general")
        job.update(progress=2.0, message="Planning edit, reframe and captions...")
        clip_for_plan = {
            **clip,
            "source_path": source["path"],
            "keep": keep,
            "duration_s": output_duration,
            "edit_removed_s": cut_plan.get("removed_s", 0.0),
            "source_has_audio": bool(source.get("has_audio")),
        }
        # One planned attempt, plus at most one automatic fallback: if a
        # fullscreen crop fails QC by cutting or losing a subject, the clip is
        # re-rendered as Preserve Full Frame rather than shipped damaged. An
        # explicit "face"/"manual" request is never second-guessed.
        plan: Dict[str, Any] = {}
        qc: Dict[str, Any] = {}
        caption_events = 0
        attempt_options = dict(options)
        fallback: Optional[Dict[str, Any]] = None
        for attempt in (0, 1):
            job.update(progress=2.0, message="Planning edit, reframe and captions..."
                       if attempt == 0 else "Re-planning with the full frame...")
            plan = self._plan(project_id, clip_for_plan, attempt_options)
            plan["edit"]["removed_s"] = round(float(cut_plan.get("removed_s") or 0.0), 2)
            plan["edit"]["reasons"] = list(cut_plan.get("reasons") or [])
            if fallback:
                plan["fallback"] = fallback

            # ASS file on the EDIT timeline (relative times), rendered over the crop.
            caption_events = 0
            if plan["captions"]["enabled"]:
                # Always caption on the EDIT timeline. Passing `keep=None` for an
                # uncut clip used to select the legacy window path, so captions
                # were grouped differently depending on whether dead air happened
                # to be removed - two visibly different caption styles in one
                # batch.
                caption_events = write_ass_file(
                    ass_path, segments, float(clip["start"]), float(clip["end"]),
                    plan["captions"]["preset"], OUTPUT_WIDTH, OUTPUT_HEIGHT,
                    keep=keep,
                )
            plan["captions"]["events"] = caption_events

            job.update(progress=20.0, message="Encoding (FFmpeg)...")
            # Refuse a render that cannot fit before FFmpeg allocates anything.
            # The estimate is an upper bound for the final file plus its ASS
            # sidecar; an interrupted encode still cleans up its own output.
            paths.ensure_dir(os.path.dirname(output_path))
            require_free_space(
                os.path.dirname(output_path),
                render_disk_estimate(output_duration), "render this clip")
            self._encode(job, plan, output_path, ass_path, keep, output_duration,
                         float(clip["start"]))

            if not os.path.isfile(output_path) or os.path.getsize(output_path) < 10_000:
                raise EngineError("Rendered file missing or suspiciously small",
                                  code="RENDER_FAILED")

            # Post-render QC: inspect the actual file, never trust the exit code.
            job.update(progress=94.0, message="Post-render quality check...")
            qc = self._quality_check(
                output_path, output_duration, plan, ass_path,
                caption_expected=bool(caption_events) or bool(
                    [w for w in words
                     if float(w["end"]) > float(clip["start"])
                     and float(w["start"]) < float(clip["end"])]),
            )
            if qc.get("passed") or attempt == 1:
                break
            if not self._composition_fallback_allowed(plan, qc):
                break
            fallback = {
                "from_mode": plan.get("reframe_mode"),
                "framing_style": plan.get("framing_style"),
                "reason": "; ".join(str(item) for item in (qc.get("hard_failures") or [])),
                "detail": str(qc.get("summary") or ""),
            }
            LOGGER.warning("Crop failed QC (%s) - re-rendering as Preserve Full Frame",
                           fallback["reason"])
            attempt_options = {**attempt_options, "reframe": "preserve"}
        elapsed = round(time.perf_counter() - started, 1)

        meta = {
            "schema_version": RENDER_SCHEMA_VERSION,
            "id": render_id,
            "project_id": project_id,
            "clip_id": clip_id,
            "clip": {"start": float(clip["start"]), "end": float(clip["end"]),
                     "duration_s": round(output_duration, 3),
                     "source_duration_s": requested_duration,
                     "score": clip.get("score"),
                     "text_preview": (clip.get("text_preview") or "")[:200]},
            "output": {
                "path": output_path,
                "size_bytes": os.path.getsize(output_path),
                "duration_s": qc.get("duration_s"),
                "width": qc.get("width"),
                "height": qc.get("height"),
            },
            "plan": plan,
            "qc": qc,
            "status": "completed" if qc["passed"] else "qc_failed",
            "elapsed_s": elapsed,
            "created_at": _now_iso(),
        }
        self._write_meta(project_id, meta)
        self._projects.set_renders_meta(project_id, {
            "status": "ready" if qc["passed"] else "qc_failed",
            "completed_at": _now_iso(),
            "last_render_id": render_id,
        })
        job.update(progress=100.0, message=f"Done: {render_id} ({qc['summary']})")
        return {
            "render_id": render_id,
            "status": meta["status"],
            "path": output_path,
            "size_bytes": meta["output"]["size_bytes"],
            "qc": qc,
            "duration_s": round(output_duration, 3),
            # The plan travels with the result so a caller that joins several
            # renders (the Phase 5 editor) can show how each one was made.
            "plan": plan,
            "elapsed_s": elapsed,
        }

    @staticmethod
    def _composition_fallback_allowed(plan: Dict[str, Any],
                                      qc: Dict[str, Any]) -> bool:
        """May a failed crop be re-rendered as the full picture?

        Only the automatic styles fall back, only when the plan actually chose
        a crop, and only for composition failures - the crop cut or lost a
        subject, or exposed a black border. An explicit face/manual request, a
        plan that already composes the full frame, and technical failures
        (wrong resolution, broken audio) are never silently re-framed.
        """
        if str(plan.get("framing_style")) not in ("smart", "fullscreen"):
            return False
        if str(plan.get("reframe_mode")) in ("fit", "manual"):
            return False
        failures = {str(item) for item in (qc.get("hard_failures") or [])}
        return bool(failures & {"subject cut off", "subject not visible",
                               "black borders"})

    # ----------------------------------------------------------------- encode
    def _encode(self, job, plan: Dict[str, Any], output_path: str,
                ass_path: str, keep: List[List[float]], output_duration: float,
                clip_start: float) -> None:
        """Render the keep-windows, crop to 9:16, burn captions, mux audio."""
        source = plan["source"]
        # A boundary repair can push the first keep-window a few frames before
        # the nominal clip start (never start mid-word), so seek there and
        # express every trim relative to it.
        seek_start = min(float(clip_start), float(keep[0][0]))
        windows = _segments_for_output(keep, seek_start)
        input_duration = max(float(keep[-1][1]), float(clip_start)) - seek_start
        has_audio = bool(source.get("has_audio"))

        parts: List[str] = []
        concat_inputs: List[str] = []
        for index, (start, end) in enumerate(windows):
            parts.append(
                f"[0:v]trim=start={start:.3f}:end={end:.3f},"
                f"setpts=PTS-STARTPTS[v{index}]"
            )
            if has_audio:
                parts.append(
                    f"[0:a]atrim=start={start:.3f}:end={end:.3f},"
                    f"asetpts=PTS-STARTPTS[a{index}]"
                )
                concat_inputs.extend([f"[v{index}]", f"[a{index}]"])
            else:
                concat_inputs.append(f"[v{index}]")
        if len(windows) > 1:
            if has_audio:
                parts.append(
                    "".join(concat_inputs)
                    + f"concat=n={len(windows)}:v=1:a=1[vcat][acat]"
                )
            else:
                parts.append(
                    "".join(concat_inputs)
                    + f"concat=n={len(windows)}:v=1:a=0[vcat]"
                )
        else:
            parts.append("[v0]null[vcat]")
            if has_audio:
                parts.append("[a0]anull[acat]")

        # Everything drawn ON the frame lives in this chain (captions, overlays).
        paint: List[str] = []
        if plan["captions"]["enabled"]:
            paint.append(f"ass={_vf_quoted(_ffescape(ass_path))}")
        overlays = [drawtext_filter(o) for o in plan.get("overlays") or [] if o.get("text")]
        paint.extend(overlays)

        if plan["crop"].get("filter"):
            # Normal 9:16 crop (static or tracked) upscaled to the output size.
            chain = [plan["crop"]["filter"],
                     f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:flags=lanczos",
                     "setsar=1"] + paint
            parts.append("[vcat]" + ",".join(chain) + "[vout]")
        else:
            # FIT composition: the whole picture, centred, over a blurred
            # version of itself. Used when the subject is too large to crop to
            # 9:16 without cutting the head off - cropping there produced an
            # unwatchable extreme close-up.
            parts.append("[vcat]split=2[fitbg][fitfg]")
            parts.append(
                f"[fitbg]scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:"
                "force_original_aspect_ratio=increase,"
                # gblur is present in both the GPL and LGPL FFmpeg builds;
                # boxblur is absent from the LGPL shared build. Two box-blur
                # passes at radius 26 are approximately sigma 22.
                f"crop={OUTPUT_WIDTH}:{OUTPUT_HEIGHT},gblur=sigma=22,"
                # eq is GPL-dependent in FFmpeg 9; colorlevels and hue are
                # available in every build and give the same dimmed backdrop.
                "colorlevels=rimax=0.90:gimax=0.90:bimax=0.90,hue=s=0.75[fitbgb]")
            parts.append(f"[fitfg]scale={OUTPUT_WIDTH}:-2:flags=lanczos,setsar=1[fitfgs]")
            parts.append("[fitbgb][fitfgs]overlay=(W-w)/2:(H-h)/2:shortest=1[vfit]")
            if paint:
                parts.append("[vfit]" + ",".join(paint) + "[vout]")
            else:
                parts.append("[vfit]null[vout]")

        command = [
            self._ffmpeg.ffmpeg_path(), "-hide_banner", "-loglevel", "error",
            "-ss", f"{seek_start:.3f}", "-t", f"{max(0.1, input_duration):.3f}",
            "-i", source["path"],
        ]
        if not has_audio:
            command += ["-f", "lavfi", "-t", f"{output_duration:.3f}",
                        "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
            parts.append(
                f"[1:a]atrim=0:{output_duration:.3f},asetpts=PTS-STARTPTS[acat]")
        gain = float(plan.get("audio_gain_db") or 0.0)
        audio_mode = str(plan.get("audio_mode") or "original")
        filters: List[str] = []
        if audio_mode in ("clean", "enhanced"):
            # Remove rumble below the voice band, then normalise loudness to the
            # social-platform target so every clip is equally audible. The
            # editor's manual gain is applied AFTER normalisation, so a -12 dB
            # note still means -12 dB.
            filters.append("highpass=f=80")
            if audio_mode == "enhanced":
                filters.append("afftdn=nf=-25")
            filters.append(f"loudnorm=I={LOUDNESS_TARGET_LUFS:g}:TP=-1.5:LRA=11")
            filters.append("aresample=48000")
        if abs(gain) > 0.001:
            filters.append(f"volume={gain:.2f}dB")
        parts.append("[acat]" + (",".join(filters) if filters else "anull") + "[aout]")

        command += [
            "-filter_complex", ";".join(parts),
            "-map", "[vout]", "-map", "[aout]",
            *self._ffmpeg.video_encoder_args(crf=20),
            "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-shortest", "-movflags", "+faststart",
            "-y", output_path,
        ]
        try:
            proc = subprocess.Popen(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
            )
        except OSError as exc:
            raise EngineError(f"Could not start ffmpeg: {exc}", code="EXTERNAL_TOOL") from exc
        stderr_tail = ""
        encode_started = time.perf_counter()
        try:
            while True:
                try:
                    proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    job.check_cancel()
                    elapsed_ratio = (time.perf_counter() - encode_started) / max(0.001, output_duration)
                    progress = 20.0 + min(0.72, elapsed_ratio) * (93.0 - 20.0)
                    job.update(progress=progress, message="Encoding (FFmpeg)...")
        except JobCancelled:
            proc.kill()
            raise
        finally:
            try:
                stderr_tail = proc.stderr.read()[-3000:] if proc.stderr else ""
                proc.stderr.close()
            except Exception:
                pass
        if proc.returncode != 0:
            try:
                os.unlink(output_path)
            except OSError:
                pass
            raise EngineError(
                f"FFmpeg render failed: {stderr_tail or proc.returncode}",
                code="RENDER_FAILED",
            )

    # --------------------------------------------------------------------- QC
    def _quality_check(self, output_path: str, expected_duration: float,
                       plan: Dict[str, Any], ass_path: str,
                       caption_expected: bool = False) -> Dict[str, Any]:
        """Validate the rendered file itself, not just FFmpeg's exit code."""
        issues: List[Dict[str, str]] = []
        hard_failures: List[str] = []
        try:
            probe = self._ffmpeg.probe(output_path)
        except EngineError as exc:
            return {"passed": False, "summary": "probe failed", "duration_s": 0.0,
                    "issues": [{"check": "probe", "detail": str(exc)}],
                    "hard_failures": ["probe failed"]}
        video = probe.get("video") or {}
        audio = probe.get("audio") or {}
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        duration = float(probe.get("duration_s") or 0)
        size = int(probe.get("size_bytes") or 0)

        if (width, height) != (OUTPUT_WIDTH, OUTPUT_HEIGHT):
            issues.append({"check": "resolution",
                           "detail": f"{width}x{height} != {OUTPUT_WIDTH}x{OUTPUT_HEIGHT}"})
            hard_failures.append("wrong resolution")
        if duration <= 0 or abs(duration - expected_duration) > max(0.8, expected_duration * 0.1):
            issues.append({"check": "duration",
                           "detail": f"{duration:.2f}s vs expected {expected_duration:.2f}s"})
            hard_failures.append("duration mismatch")
        if size < 10_000:
            issues.append({"check": "size", "detail": f"only {size} bytes"})
            hard_failures.append("file too small")

        # Playability: decode the whole file and count real errors.
        decode_errors = self._decode_errors(output_path)
        if decode_errors:
            issues.append({"check": "decode",
                           "detail": f"{decode_errors} decode error(s)"})
            hard_failures.append("corrupted frames")

        # Audio: required when the source has audio; also check A/V sync.
        source_has_audio = bool((plan.get("source") or {}).get("has_audio"))
        audio_checked = False
        if source_has_audio:
            if not audio.get("codec"):
                issues.append({"check": "audio", "detail": "no audio stream in the output"})
                hard_failures.append("audio missing")
            else:
                audio_checked = True
                audio_duration = float(audio.get("duration_s") or duration or 0)
                drift = abs(audio_duration - duration)
                if drift > max(0.35, duration * 0.03):
                    issues.append({"check": "av_sync",
                                   "detail": f"audio {audio_duration:.2f}s vs video {duration:.2f}s"})
                    hard_failures.append("audio/video drift")

        # Black frames (an encode failure signal, not "dark scene").
        blackdetect = self._blackdetect(output_path)
        if not blackdetect["passed"]:
            issues.extend(blackdetect["issues"])
            hard_failures.append("mostly black")

        # Captions: enabled and speech present must produce visible events.
        captions = plan.get("captions") or {}
        if captions.get("enabled") and caption_expected and int(captions.get("events") or 0) <= 0:
            issues.append({"check": "captions",
                           "detail": "captions enabled but no caption events were written"})
            hard_failures.append("captions missing")

        # Composition: black borders / off-frame content. In "fit" mode the
        # blurred backdrop is the intended composition, so bars are not a defect.
        border = ({} if plan.get("reframe_mode") == "fit"
                  else self._border_check(output_path))
        if border.get("issue"):
            issues.append(border["issue"])
            if border.get("severe"):
                hard_failures.append("black borders")

        # Frame inspection: is the subject actually inside the final frame?
        frames = self._frame_check(output_path, plan, duration)
        issues.extend(frames.get("issues") or [])
        if frames.get("subject_missing"):
            hard_failures.append("subject not visible")
        if frames.get("subject_cropped"):
            hard_failures.append("subject cut off")

        # Caption layout: measured from the events that were burned, rendered
        # in the final coordinate space (font, wrapping, safe area).
        caption_layout: Dict[str, Any] = {"checked": False, "events": 0}
        if captions.get("enabled") and os.path.isfile(ass_path):
            caption_layout = self._caption_layout_check(ass_path, plan, duration)
            issues.extend(caption_layout.get("issues") or [])
            hard_failures.extend(caption_layout.get("hard_failures") or [])

        passed = not hard_failures
        summary = f"{width}x{height}, {duration:.1f}s, {size // 1024} KB"
        if hard_failures:
            summary += ", FAILED: " + ", ".join(sorted(set(hard_failures)))
        elif issues:
            summary += f", {len(issues)} warning(s)"
        try:
            os.unlink(ass_path)
        except OSError:
            pass
        qc = {
            "passed": passed,
            "summary": summary,
            "issues": issues,
            "hard_failures": sorted(set(hard_failures)),
            "duration_s": round(duration, 3),
            "width": width,
            "height": height,
            "size_bytes": size,
            "audio": {
                "present": bool(audio.get("codec")),
                "checked": audio_checked,
                "codec": audio.get("codec"),
                "duration_s": audio.get("duration_s"),
            },
            "decode_errors": decode_errors,
            "captions": {"enabled": bool(captions.get("enabled")),
                         "events": int(captions.get("events") or 0),
                         "layout": caption_layout},
            "frames": frames.get("details") or {},
            "edit": (plan.get("edit") or {}),
        }
        LOGGER.info("Post-render QC %s: %s", os.path.basename(output_path), summary)
        return qc

    def _decode_errors(self, path: str) -> int:
        """Count genuine decode errors across the whole file."""
        command = [
            self._ffmpeg.ffmpeg_path(), "-hide_banner", "-v", "error",
            "-i", path, "-f", "null", "-",
        ]
        code, stderr = _run_capture(command, timeout=600)
        if code is None:
            return 1
        lines = [line for line in (stderr or "").splitlines() if line.strip()]
        return len(lines)

    def _blackdetect(self, path: str, threshold: float = 0.10) -> Dict[str, Any]:
        """Flag renders that are mostly black (a real encode failure signal).

        `pix_th` is the per-pixel luma below which a pixel counts as black
        (0-1, ffmpeg default 0.10) - NOT the fraction of black pixels.
        """
        command = [
            self._ffmpeg.ffmpeg_path(), "-hide_banner", "-i", path,
            "-vf", f"blackdetect=d=0.5:pix_th={threshold}",
            "-an", "-f", "null", "-",
        ]
        code, stderr = _run_capture(command, timeout=300)
        if code is None:
            return {"passed": False,
                    "issues": [{"check": "blackdetect", "detail": stderr}]}
        black_total = 0.0
        duration = 0.0
        for line in (stderr or "").splitlines():
            if "black_start" in line:
                match = re.search(r"black_start:(\d+(?:\.\d+)?) black_end:(\d+(?:\.\d+)?)", line)
                if match:
                    black_total += float(match.group(2)) - float(match.group(1))
            elif "Duration:" in line:
                match = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", line)
                if match:
                    duration = int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
        if duration <= 0:
            return {"passed": False, "issues": [{"check": "blackdetect", "detail": "could not read duration"}]}
        fraction = black_total / duration
        return {
            "passed": fraction < 0.5,
            "issues": ([{"check": "black_frames",
                         "detail": f"{fraction * 100:.0f}% of the render is black"}]
                       if fraction >= 0.5 else []),
        }

    def _caption_bbox(self, ass_path: str, moment: float,
                      duration: float) -> Optional[List[int]]:
        """Bounding box of the captions at `moment`, measured from the ASS file.

        The caption layer is rendered over a black frame in the FINAL 1080x1920
        coordinate space and FFmpeg's cropdetect reports where the text
        actually lands. That measures the real layout (font, wrapping, margins)
        instead of assuming the style was applied.
        """
        try:
            import numpy as np  # noqa: PLC0415 - optional at runtime
        except ImportError:
            return None
        length = max(1.0, float(duration) + 1.0)
        # Half-resolution grey frame: the text layer is exactly what a viewer
        # sees, and 540x960 keeps the read cheap while staying precise to 2px.
        probe_w, probe_h = OUTPUT_WIDTH // 2, OUTPUT_HEIGHT // 2
        command = [
            self._ffmpeg.ffmpeg_path(), "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i",
            f"color=c=black:s={OUTPUT_WIDTH}x{OUTPUT_HEIGHT}:r=10:d={length:.2f}",
            "-ss", f"{max(0.0, float(moment)):.3f}",
            "-vf", f"ass={_vf_quoted(_ffescape(ass_path))},"
                   f"scale={probe_w}:{probe_h}",
            "-frames:v", "1", "-an", "-f", "rawvideo", "-pix_fmt", "gray",
            "pipe:1",
        ]
        stdout = _run_capture_bytes(command, timeout=120)
        if not stdout:
            return None
        frame = np.frombuffer(stdout, dtype=np.uint8)
        if frame.size < probe_w * probe_h:
            return None
        frame = frame[: probe_w * probe_h].reshape(probe_h, probe_w)
        rows = np.where((frame > 30).any(axis=1))[0]
        columns = np.where((frame > 30).any(axis=0))[0]
        if rows.size == 0 or columns.size == 0:
            return [0, 0, 0, 0]
        x0 = int(columns[0]) * 2
        y0 = int(rows[0]) * 2
        width = (int(columns[-1]) - int(columns[0]) + 1) * 2
        height = (int(rows[-1]) - int(rows[0]) + 1) * 2
        return [x0, y0, width, height]

    def _caption_layout_check(self, ass_path: str, plan: Dict[str, Any],
                              duration: float) -> Dict[str, Any]:
        """Validate caption layout on the real events that were burned.

        Checks that captions exist, are actually rendered (a missing font or a
        broken filter yields blank frames), and stay inside the platform safe
        area instead of running off the frame.
        """
        result: Dict[str, Any] = {"checked": False, "events": 0,
                                  "issues": [], "hard_failures": [],
                                  "samples": []}
        dialogues = parse_ass_dialogues(ass_path)
        result["events"] = len(dialogues)
        if not dialogues:
            return result
        result["checked"] = True
        preset = str((plan.get("captions") or {}).get("preset") or "clean")
        style = CAPTION_PRESETS.get(preset) or CAPTION_PRESETS["clean"]
        margin_h = int(style.get("margin_h", 90))
        margin_v = int(style["margin_v"])
        if len(dialogues) > 4:
            picks = [dialogues[int(round(i * (len(dialogues) - 1) / 3.0))]
                     for i in range(4)]
        else:
            picks = dialogues
        blank = 0
        for event in picks:
            moment = (float(event["start"]) + float(event["end"])) / 2.0
            box = self._caption_bbox(ass_path, moment, duration)
            if box is None:
                continue
            x, y, width, height = box
            result["samples"].append({"t": round(moment, 2),
                                      "box": [x, y, width, height],
                                      "text": event["text"][:60]})
            if width < 8 or height < 8:
                blank += 1
                continue
            if x < 0 or y < 0 or x + width > OUTPUT_WIDTH or y + height > OUTPUT_HEIGHT:
                result["hard_failures"].append("captions outside the frame")
                result["issues"].append({
                    "check": "caption_overflow",
                    "detail": f"caption box {width}x{height} at {x},{y} leaves the "
                              f"{OUTPUT_WIDTH}x{OUTPUT_HEIGHT} frame",
                })
                continue
            if (x < margin_h - 40 or x + width > OUTPUT_WIDTH - margin_h + 40
                    or y + height > OUTPUT_HEIGHT - margin_v + 60):
                result["issues"].append({
                    "check": "caption_safe_area",
                    "detail": f"caption box {width}x{height} at {x},{y} is outside "
                              f"the safe area (margin {margin_h}/{margin_v})",
                })
            if height > float(style["font_size"]) * 3.4:
                result["issues"].append({
                    "check": "caption_lines",
                    "detail": f"caption block is {height}px tall "
                              f"(expect at most two lines)",
                })
        if result["samples"] and blank == len(result["samples"]):
            result["hard_failures"].append("captions not rendered")
            result["issues"].append({
                "check": "captions",
                "detail": "caption events exist but no caption pixels were "
                          "rendered (font missing?)",
            })
        return result

    def _border_check(self, path: str) -> Dict[str, Any]:
        """Detect accidental black/empty margins by measuring decoded frames."""
        box = sample_content_box(self._ffmpeg.ffmpeg_path(), path,
                                 OUTPUT_WIDTH, OUTPUT_HEIGHT,
                                 window_s=20.0, limit=20)
        if not box:
            return {}
        width, height = box["width"], box["height"]
        lost_w = OUTPUT_WIDTH - width
        lost_h = OUTPUT_HEIGHT - height
        if lost_w > 24 or lost_h > 24:
            severe = lost_w > OUTPUT_WIDTH * 0.15 or lost_h > OUTPUT_HEIGHT * 0.15
            return {
                "issue": {"check": "black_borders",
                          "detail": f"content occupies {width}x{height} inside "
                                    f"{OUTPUT_WIDTH}x{OUTPUT_HEIGHT}"},
                "severe": severe,
            }
        return {}

    def _frame_check(self, path: str, plan: Dict[str, Any],
                     duration: float) -> Dict[str, Any]:
        """Extract real frames and verify the subject is inside the frame."""
        info = self._vision.info()
        if not info.get("import_ok"):
            return {"details": {"checked": False, "reason": "opencv unavailable"}}
        details: Dict[str, Any] = {"checked": True, "samples": []}
        issues: List[Dict[str, str]] = []
        workdir = tempfile.mkdtemp(prefix="qc-", dir=os.path.dirname(path))
        frames: List[str] = []
        try:
            # A crop can cut a face between the three classic sample points -
            # the reproduced three-person defect happened at 8% of the clip,
            # where 20/50/80% never looked. Crop-mode renders are therefore
            # inspected across the whole timeline; the full-picture composition
            # cannot cut anyone, so it keeps the cheaper three samples.
            crop_mode = str(plan.get("reframe_mode")) != "fit"
            if duration >= 8:
                fractions = ((0.08, 0.2, 0.32, 0.44, 0.56, 0.68, 0.8, 0.92)
                             if crop_mode else (0.2, 0.5, 0.8))
            elif duration >= 3:
                fractions = ((0.15, 0.35, 0.5, 0.65, 0.85)
                             if crop_mode else (0.2, 0.5, 0.8))
            else:
                fractions = (0.5,)
            for index, fraction in enumerate(fractions):
                moment = max(0.0, min(duration - 0.05, duration * fraction))
                frame_path = os.path.join(workdir, f"f{index}.png")
                code, _stderr = _run_capture(
                    [self._ffmpeg.ffmpeg_path(), "-hide_banner", "-loglevel", "error",
                     "-ss", f"{moment:.3f}", "-i", path, "-frames:v", "1",
                     "-y", frame_path],
                    timeout=120,
                )
                if code == 0 and os.path.isfile(frame_path):
                    frames.append(frame_path)
            if not frames:
                return {"details": {"checked": False, "reason": "no frames extracted"}}
            import cv2  # noqa: PLC0415 - imported on demand, never at module load
            detector = None
            try:
                detector = self._vision.load_detector()
            except Exception:  # noqa: BLE001
                detector = None
            # Only a real FACE track can be expected to show a face in the
            # output. Content framing deliberately runs when no face exists,
            # so treating its track points as "a subject was tracked" made
            # every faceless-but-correct render fail QC.
            track_pointed = str(plan.get("reframe_mode")) == "face"
            face_hits = 0
            cropped_frames = 0
            for frame_path in frames:
                frame = cv2.imread(frame_path)
                if frame is None:
                    continue
                mean, std = float(frame.mean()), float(frame.std())
                record: Dict[str, Any] = {"mean": round(mean, 1), "std": round(std, 1)}
                if detector is not None:
                    scale = 320.0 / max(1.0, float(frame.shape[1]))
                    resized = cv2.resize(
                        frame, (320, max(1, int(round(frame.shape[0] * scale)))))
                    detector.setInputSize((resized.shape[1], resized.shape[0]))
                    _count, faces = detector.detect(resized)
                    centres = []
                    clipped = []
                    if faces is not None:
                        frame_w = max(1.0, float(resized.shape[1]))
                        frame_h = max(1.0, float(resized.shape[0]))
                        # YuNet emits implausible boxes on busy frames - one
                        # box spanning two people, or one the size of the
                        # whole frame. Treating those as faces marked correct
                        # renders "subject cut off".
                        plausible = [
                            face for face in faces
                            if float(face[-1]) >= 0.75
                            and 0.0 < float(face[3]) <= frame_h * 0.60
                            and 0.45 <= (float(face[2]) / max(1e-6, float(face[3]))) <= 1.9
                        ]
                        for face in plausible:
                            centres.append((float(face[0]) + float(face[2]) / 2.0) / frame_w)
                        # "Fit" composes the whole picture, so nothing is cut
                        # by the crop and an off-centre subject is normal.
                        if plan.get("reframe_mode") != "fit":
                            clipped = clipped_faces(plausible, frame_w, frame_h)
                    record["faces"] = len(centres)
                    if centres:
                        face_hits += 1
                        record["face_cx"] = round(sum(centres) / len(centres), 3)
                        if (plan.get("reframe_mode") != "fit"
                                and abs(record["face_cx"] - 0.5) > 0.33):
                            issues.append({"check": "composition",
                                           "detail": f"subject at {record['face_cx']:.0%} of "
                                                     "the frame width"})
                    if clipped:
                        record["clipped"] = clipped
                        cropped_frames += 1
                if std < 6:
                    issues.append({"check": "frame_detail",
                                   "detail": "a sampled frame is almost uniform "
                                             "(possible blank/black output)"})
                details["samples"].append(record)
            details["face_frames"] = face_hits
            details["cropped_frames"] = cropped_frames
            subject_missing = bool(track_pointed and detector is not None
                                   and frames and face_hits == 0)
            if subject_missing:
                issues.append({"check": "subject_visibility",
                               "detail": "face tracking found a subject in the source but "
                                         "no face is visible in the rendered frames"})
            subject_cropped = bool(cropped_frames)
            if subject_cropped:
                issues.append({"check": "subject_cropped",
                               "detail": f"a face is cut by the frame edge in "
                                         f"{cropped_frames} of {len(frames)} sampled "
                                         f"frames (crop placed off the subject)"})
            return {"details": details, "issues": issues,
                    "subject_missing": subject_missing,
                    "subject_cropped": subject_cropped}
        except Exception as exc:  # noqa: BLE001 - QC must never crash a good render
            LOGGER.warning("Frame QC skipped: %s", exc)
            return {"details": {"checked": False, "reason": str(exc)}}
        finally:
            for frame_path in frames:
                try:
                    os.unlink(frame_path)
                except OSError:
                    pass
            try:
                os.rmdir(workdir)
            except OSError:
                pass

    # ------------------------------------------------------------- persistence
    def _write_meta(self, project_id: str, meta: Dict[str, Any]) -> None:
        path = self._meta_path(project_id, meta["id"])
        paths.ensure_dir(os.path.dirname(path))
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, indent=2, ensure_ascii=False)
        atomic_replace(tmp, path)


def _run_capture(command: List[str], timeout: float) -> Tuple[Optional[int], str]:
    """Run a tool and return (exit code, stderr). None means it could not run.

    Uses Popen directly instead of subprocess.run so callers that inject a
    Popen double for the encode step (tests) still work for the QC passes.
    """
    try:
        proc = subprocess.Popen(
            command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
        )
    except OSError as exc:
        return None, str(exc)
    try:
        _stdout, stderr = proc.communicate(timeout=timeout)
        return proc.returncode, stderr or ""
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        return None, "timed out"


def clipped_faces(faces: Any, frame_w: float, frame_h: float) -> List[Dict[str, float]]:
    """Faces that touch the edge of the OUTPUT frame - i.e. cut by the crop.

    A 1px margin is not a composition: if a detected face reaches the border,
    the crop was placed off the subject and the viewer sees half a head.
    """
    if faces is None:
        return []
    clipped: List[Dict[str, float]] = []
    for face in faces:
        fx, fy, fw, fh = (float(face[0]), float(face[1]),
                          float(face[2]), float(face[3]))
        if fw <= 0 or fh <= 0:
            continue
        if (fx <= 1.0 or fy <= 1.0
                or fx + fw >= frame_w - 1.0 or fy + fh >= frame_h - 1.0):
            clipped.append({
                "cx": round((fx + fw / 2.0) / frame_w, 3),
                "cy": round((fy + fh / 2.0) / frame_h, 3),
                "left_gap": round(fx / frame_w, 3),
                "right_gap": round((frame_w - (fx + fw)) / frame_w, 3),
                "top_gap": round(fy / frame_h, 3),
                "bottom_gap": round((frame_h - (fy + fh)) / frame_h, 3),
            })
    return clipped


def _run_capture_bytes(command: List[str], timeout: float) -> Optional[bytes]:
    """Run a tool and return its raw stdout (used for rawvideo frames)."""
    try:
        proc = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        stdout, _stderr = proc.communicate(timeout=timeout)
        return stdout if proc.returncode == 0 else None
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        return None


def _ffescape(path: str) -> str:
    """Escape a Windows path for the ffmpeg ass= filter argument."""
    escaped = path.replace("\\", "/").replace(":", "\\:")
    escaped = escaped.replace("'", "\\'")
    return escaped


def _vf_quoted(filter_value: str) -> str:
    """Quote a filter argument so ':' and ',' survive the filtergraph parser.

    In -vf, a single-quoted section protects : and , from the filtergraph
    separator parser; ffmpeg strips the quotes before the filter sees it.
    """
    return "'" + filter_value + "'"
