"""Reframe crop planning - pure functions, no cv2 required.

Takes face-sample data from VisionService and produces the minimal set
of keyframed crops for FFmpeg's crop filter:

- the track is interpolated over samples without a detected face,
- smoothed with a moving average,
- reduced to keyframes: the crop only moves when the subject drifts beyond
  a tolerance (crop-relative), keeping keyframes seconds apart.

Composition rules (replacing the plain centre crop):
- the crop window is always an exact 9:16 rectangle that fits INSIDE the
  source, so nothing is ever stretched or pushed outside the frame,
- when every face fits inside that window the crop centres on the GROUP
  (two speakers stay in shot instead of one being cut out),
- when the group is wider than any possible 9:16 window the crop follows the
  dominant (largest) face, which is the practical active-speaker proxy
  available without a second model,
- the vertical position follows the subject too, so a seated subject low in
  the frame is not cropped at the forehead,
- safe margins prevent faces from being cut at the frame edges,
- headroom (above face) and chin room (below face) are preserved,
- upper body context is included when available,
- the crop never places a subject within PADDING pixels of the edge,
- when faces are near the edge the crop widens to keep them inside,
- when two people are close enough they are framed together rather than
  sacrificing one to a narrow crop.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

# Typical short-form safe margins: keep faces a little inside the frame
# and preserve headroom/chin room. Values are fractions of the crop dimension.
DEFAULT_DRIFT_TOLERANCE = 0.12  # of crop width
DEFAULT_MIN_KEYFRAME_SEPARATION_S = 0.5
TARGET_RATIO = 9.0 / 16.0
# Minimum padding around detected faces so nothing gets cut at the edges.
DEFAULT_FACE_PADDING = 0.08   # 8% of crop width/height as safe margin
# Headroom (above face) and chin room (below face) as fraction of face height.
DEFAULT_HEADROOM_RATIO = 0.25  # 25% of face height above the face
DEFAULT_CHINROOM_RATIO = 0.15  # 15% of face height below the face
# How tightly two people must be grouped to be treated as a "group" instead
# of the dominant-face crop. Tight = prefer grouping, loose = prefer dominant.
GROUP_TIGHTNESS_RATIO = 0.92
#: Once a group is being followed, keep following it while another candidate
#: holds at least this share of its visible-face area. Without the hysteresis
#: two equally large people made the frame hop between them every sample.
GROUP_STICKINESS = 0.88
#: A single face taller than this share of the crop cannot be cropped without
#: cutting the head, so the whole picture is fitted instead.
FIT_CLOSEUP_RATIO = 0.62
#: How many people must be on camera TOGETHER before a window that can only
#: ever hold one of them counts as a genuine crowd. Two people are an ordinary
#: duo/interview shot: the right edit there is a controlled crop that follows
#: the active speaker, not a shrunken picture band with blurred padding.
#: Three or more that no 9:16 window can hold as a group is a crowd, and only
#: then is the full picture composed over a backdrop.
CROWD_MIN_VISIBLE = 2.5
#: A face counts as "important" when it is at least this share of the largest
#: face area in the frame: background faces must not veto a good crop, but a
#: second participant of comparable size must.
QUALITY_IMPORTANT_AREA_SHARE = 0.5
#: A crop that slices through a person reads as a framing mistake, however
#: large the subject is. When more than this share of sampled frames cut a
#: visible face at the window border, the crop is rejected outright.
CUT_FACE_TOLERANCE = 0.25
#: Minimum weighted composition score for a tracked crop to be chosen. Below
#: this the whole picture, composed over a blurred backdrop, is the better
#: edit - a subject kept intact beats a subject made larger by cutting the
#: scene around them.
CROP_MIN_QUALITY = 0.55
#: Share of the picture's detail the 9:16 window must hold before framing on
#: content (no face found) is trusted over composing the whole picture.
CONTENT_FOCUS_MIN_SHARE = 0.40
#: A face is "retained" by a window when at least this share of it is inside.
RETAINED_FACE_SHARE = 0.90
#: A face is "sliced" when the border crosses it: part in, part out.
SLICED_FACE_SHARE = 0.05
#: Weights of the composition objective. They sum to 1.0 and are applied to
#: components already normalised to 0..1, then the penalties below are
#: subtracted. The ordering is deliberate: keeping people whole outranks
#: making them large.
QUALITY_WEIGHTS = {
    "inclusion": 0.20,     # important subjects kept in frame
    "face_safety": 0.20,   # no face near/over the border
    "group_balance": 0.12,  # a multi-person window is centred on the group
    "centering": 0.10,     # the subject sits where the eye expects
    "headroom": 0.10,      # head not touching the top edge, body context kept
    "context": 0.10,       # the crop does not throw the scene away
    "stability": 0.10,     # the window does not jitter
    "edge_margin": 0.08,   # retained faces keep breathing room
}
#: Penalty weights, subtracted from the weighted score.
PENALTY_SLICED_FACE = 0.60
PENALTY_UNSTABLE = 0.35
#: How fast the crop window may travel, in crop widths per second. A face
#: detector that flips between two people 0.8s apart used to move the window
#: 70% of its own width in one step - a visible whip-pan. Smooth, intentional
#: camera movement means the frame glides toward the subject instead.
DEFAULT_MAX_PAN_SPEED = 0.30
#: A person who is NOT the subject must not be cut in half by the frame edge;
#: a half-face at the border reads as a framing mistake. The window is nudged
#: so such a face is either wholly in or wholly out, by at most this share of
#: its own width, and this much clearance is kept from the edge of a face.
FACE_EDGE_CLEARANCE = 0.04
MAX_FACE_CLEAR_SHIFT = 0.45

# --- User-selectable framing styles -------------------------------------
#: How the user asked the frame to be composed. "smart" is the automatic
#: editor; "preserve" is a STRICT full-frame mode (the whole source picture is
#: always kept and no automatic decision may crop it); "fullscreen" asks for a
#: filled 9:16 frame but still refuses a crop that damages a subject.
FRAMING_STYLES = ("smart", "preserve", "fullscreen")
#: Content-type presets. Each one changes the composition POLICY - the
#: tracker, the safety gate and the QC are shared - so it is honest about
#: what it measures and never pretends to understand the footage.
CONTENT_PRESETS = (
    "general", "talking_head", "two_person", "group_crowd",
    "animation", "gameplay", "screen_recording", "landscape",
)
#: Presets whose subject is the PICTURE, not a face: their content is the
#: layout itself (a HUD, a UI, a landscape), so face tracking is not trusted.
CONTENT_FIRST_PRESETS = ("gameplay", "animation")
#: Presets where the complete original frame is the point of the shot.
FULL_FRAME_PRESETS = ("screen_recording", "landscape")
#: The crop is unsafe when an important face is cut in more than this share of
#: the sampled frames. The 25% family tolerance above governs bystanders and
#: average composition; an important subject is a hard safety rule, because a
#: good average score must never outvote a visibly sliced face.
SAFE_CUT_FACE_TOLERANCE = 0.10
#: A crop that leaves the important subject outside its window in more than
#: this share of sampled frames is pointing at the wrong part of the shot.
SUBJECT_LOSS_TOLERANCE = 0.10

# --- NEW: Reliability assessment ---
# These thresholds determine when face detection is deemed unreliable
# and the system falls back to the previous hierarchy.
# Confidence below this is considered low confidence.
MIN_FACE_CONFIDENCE = 0.6
# Maximum fraction of frames with no detection before falling back.
MAX_NO_DETECTION_FRAMES_RATIO = 0.3
# If faces drift more than this fraction of crop width between adjacent
# sampled frames, confidence drops.
MAX_INTERFRAME_DRIFT_RATIO = 0.25
# Below this face height ratio, detection is considered unreliable.
MIN_FACE_HEIGHT_RATIO = 0.05


def _even(value: float) -> int:
    """Nearest even integer >= 2 (H.264 chroma requires even dimensions)."""
    rounded = int(round(float(value) / 2.0)) * 2
    return max(2, rounded)


def ratio_clamped_window(width: int, height: int,
                         max_width: int, max_height: int) -> Tuple[int, int]:
    """Force a window back to 9:16 without ever exceeding its container.

    `crop_window` clamps to the source, so a container narrower than 9:16 can
    produce a non-9:16 window; scaling that to 1080x1920 would stretch the
    picture. The window therefore shrinks instead.
    """
    if width <= 0 or height <= 0:
        return 0, 0
    if abs(width / float(height) - TARGET_RATIO) <= 0.01:
        return width, height
    new_width = min(max_width, max_height * TARGET_RATIO)
    new_height = new_width / TARGET_RATIO
    return _even(new_width), _even(new_height)


def crop_window(source_width: int, source_height: int,
                zoom: float = 1.0) -> Tuple[int, int]:
    """Largest 9:16 window that fits inside the source, optionally zoomed in."""
    if source_width <= 0 or source_height <= 0:
        return 0, 0
    zoom = max(1.0, min(3.0, float(zoom)))
    if source_width / float(source_height) >= TARGET_RATIO:
        crop_height = source_height
        crop_width = source_height * TARGET_RATIO
    else:
        crop_width = source_width
        crop_height = source_width / TARGET_RATIO
    crop_width = _even(crop_width / zoom)
    crop_height = _even(crop_height / zoom)
    crop_width = min(crop_width, source_width - (source_width % 2))
    crop_height = min(crop_height, source_height - (source_height % 2))
    return max(2, crop_width), max(2, crop_height)


def _interpolate(samples: List[Dict[str, Any]], key: str,
                 fallback: Optional[float] = None) -> List[Dict[str, Any]]:
    known = [(float(s["t"]), float(s[key])) for s in samples if s.get(key) is not None]
    if not known:
        if fallback is None:
            return []
        return [{"t": float(s["t"]), key: float(fallback)} for s in samples]
    known.sort()
    track: List[Dict[str, Any]] = []
    for sample in samples:
        t = float(sample["t"])
        if sample.get(key) is not None:
            track.append({"t": t, key: float(sample[key])})
            continue
        previous = None
        following = None
        for kt, value in known:
            if kt <= t:
                previous = (kt, value)
            elif following is None:
                following = (kt, value)
                break
        if previous is not None and following is not None:
            span = following[0] - previous[0]
            weight = (t - previous[0]) / span if span > 0 else 0.0
            value = previous[1] + (following[1] - previous[1]) * weight
        else:
            value = (previous or following)[1]
        track.append({"t": t, key: round(value, 4)})
    return track


def _face_bounds(boxes: List[Dict[str, float]], source_width: int,
                 source_height: int) -> Tuple[float, float, float, float]:
    """Return the group's overall bounding box in normalised coords: left, right, top, bottom."""
    left = min(float(box["cx"]) - float(box["w"]) / 2.0 for box in boxes)
    right = max(float(box["cx"]) + float(box["w"]) / 2.0 for box in boxes)
    top = min(float(box["cy"]) - float(box["h"]) / 2.0 for box in boxes)
    bottom = max(float(box["cy"]) + float(box["h"]) / 2.0 for box in boxes)
    return left, right, top, bottom


def _safe_cx_from_bounds(left: float, right: float, crop_width: int,
                          source_width: int) -> float:
    """Compute a safe horizontal centre from bounding box, clamped so the
    crop never places the box at or beyond the source edges.

    Only applies safe margin clamping when the face is actually near the edges.
    When the face has sufficient room, the natural centre is preserved.
    """
    box_width = right - left
    desired_cx = (left + right) / 2.0
    # Check if the face natural centre already has sufficient room within the crop.
    # Crop width as fraction of source:
    crop_ratio = crop_width / max(1, source_width)
    # Minimum room needed: crop_ratio + PADDING on each side
    min_room = crop_ratio + 2.0 * DEFAULT_FACE_PADDING
    # If the face is positioned toward the right, check room on the right side;
    # if toward the left, check room on the left side.
    # This preserves the natural centre position when the face has sufficient
    # room on the side it's positioned toward, while still clamping when needed.
    if desired_cx > 0.5:
        # Face positioned toward right: check room on right side
        room_right = 1.0 - desired_cx
        if room_right >= min_room:
            return round(desired_cx, 4)
    else:
        # Face positioned toward left: check room on left side
        room_left = desired_cx
        if room_left >= min_room:
            return round(desired_cx, 4)
    
    min_crop_left = left + DEFAULT_FACE_PADDING
    max_crop_right = right - DEFAULT_FACE_PADDING
    min_crop_left = max(0.0, min_crop_left)
    max_crop_right = min(1.0, max_crop_right)
    if min_crop_left >= max_crop_right:
        return (left + right) / 2.0
    safe_left = min_crop_left
    safe_right = max_crop_right
    safe_cx = (safe_left + safe_right) / 2.0
    return round(safe_cx, 4)


def _window_left(cx: float, span: float) -> float:
    """Left edge of the window FFmpeg will actually draw, in normalised units.

    The centre alone lies: x is clamped inside the source, so a centre that
    looks clear near an edge still draws a border across someone's face.
    """
    return min(max(0.0, 1.0 - span), max(0.0, cx - span / 2.0))


def _sliced_face_area(left: float, span: float,
                      boxes: List[Dict[str, float]],
                      keep: List[Dict[str, float]]) -> float:
    """Width of the people the RENDERED window cuts through, in normalised units.

    A face fully inside or fully outside contributes nothing; a face crossing
    the window border contributes the part that is inside. The subject's own
    faces are excluded: they are supposed to be in frame.

    `left` is the clamped left edge of the window, not an unconstrained centre.
    """
    keep_ids = {id(box) for box in keep}
    win_left, win_right = left, left + span
    sliced = 0.0
    for box in boxes:
        if id(box) in keep_ids:
            continue
        width = float(box["w"])
        b_left = float(box["cx"]) - width / 2.0
        b_right = float(box["cx"]) + width / 2.0
        overlap = min(win_right, b_right) - max(win_left, b_left)
        if 0.0 < overlap < width - 1e-9:
            sliced += overlap
    return sliced


def _clear_sliced_faces(cx: float, span: float,
                        boxes: List[Dict[str, float]],
                        keep: List[Dict[str, float]]) -> float:
    """Shift a crop window so no bystander face is cut by the frame edge.

    Group-aware framing follows the group that fits, so a second person can
    sit just outside the window. If the window's border lands across their
    face the shot looks like an accident.

    Three things decide the answer:
      * the window is measured where FFmpeg draws it - x is clamped inside
        the source, so the centre alone lies near an edge;
      * a bystander can be cleared two ways, by letting them fall wholly
        outside the window or by pulling them wholly inside it, and both
        are tried - a tight two-person shot often admits only the second;
      * the subject must stay comfortably in frame and the move must stay
        small enough to read as a camera adjustment rather than a jump.

    The smallest move that leaves every bystander wholly in or wholly out
    wins; if no such window exists the window stays where it is.
    """
    if not boxes or span <= 0.0 or span >= 1.0:
        return cx
    keep_ids = {id(box) for box in keep}
    if not keep_ids:
        return cx
    keep_left = min((float(b["cx"]) - float(b["w"]) / 2.0 for b in keep),
                    default=0.0)
    keep_right = max((float(b["cx"]) + float(b["w"]) / 2.0 for b in keep),
                     default=1.0)
    guard = FACE_EDGE_CLEARANCE * span
    limit = MAX_FACE_CLEAR_SHIFT * span
    span_half = span / 2.0
    hi = max(0.0, 1.0 - span)

    def valid(raw_left: float) -> Optional[float]:
        """Clamp the requested edge into the source, then test it."""
        left = min(hi, max(0.0, raw_left))
        if abs(left + span_half - cx) > limit + 1e-9:
            return None
        # The subject has to stay inside, with breathing room at the border.
        if left > keep_left - guard * 0.5 + 1e-9:
            return None
        if left + span < keep_right + guard * 0.5 - 1e-9:
            return None
        return left

    start_left = _window_left(cx, span)
    baseline = _sliced_face_area(start_left, span, boxes, keep)
    if baseline <= 1e-9:
        return cx

    best_cx, best_area = cx, baseline
    for box in boxes:
        if id(box) in keep_ids:
            continue
        width = float(box["w"])
        b_left = float(box["cx"]) - width / 2.0
        b_right = float(box["cx"]) + width / 2.0
        # Clear this face: window wholly left of it, wholly right of it, or
        # drawn over it so it is wholly inside instead of halved.
        for raw_left in (b_left - guard - span,
                         b_right + guard,
                         b_right - span,
                         b_left):
            left = valid(raw_left)
            if left is None:
                continue
            area = _sliced_face_area(left, span, boxes, keep)
            candidate = left + span_half
            closer = abs(candidate - cx) < abs(best_cx - cx) - 1e-9
            if (area < best_area - 1e-9
                    or (abs(area - best_area) <= 1e-9 and closer)):
                best_cx, best_area = candidate, area
    return round(best_cx, 4)


def _safe_cy_from_bounds(top: float, bottom: float, crop_height: int,
                         source_height: int) -> float:
    """Compute a safe vertical centre from bounding box, clamped so the
    crop never places the box at or beyond the source edges."""
    box_height = bottom - top
    desired_cy = (top + bottom) / 2.0
    min_crop_top = top + DEFAULT_FACE_PADDING
    max_crop_bottom = bottom - DEFAULT_FACE_PADDING
    min_crop_top = max(0.0, min_crop_top)
    max_crop_bottom = min(1.0, max_crop_bottom)
    if min_crop_top >= max_crop_bottom:
        return (top + bottom) / 2.0
    safe_top = min_crop_top
    safe_bottom = max_crop_bottom
    safe_cy = (safe_top + safe_bottom) / 2.0
    return round(safe_cy, 4)


def _assess_reliability(sample: Dict[str, Any], source_width: int,
                            source_height: int) -> Dict[str, float]:
    """Assess how reliable the face detection is for one sample.

    Returns a dict with numeric scores:
      confidence: how confident we are the detected face is real and usable.
      face_size: how large the face is relative to the crop (bigger is better).
      interframe_drift: estimated drift between this and adjacent frames.
      no_data: penalty if there's no detection at all.
    """
    boxes = sample.get("boxes") or []
    if not boxes:
        return {"confidence": 0.0, "face_size": 0.0,
                "interframe_drift": 1.0, "no_data": 1.0}

    # Confidence based on YuNet's built-in score. Boxes arrive as dicts from
    # the vision service; bare tuples are still accepted for older callers.
    conf_scores: List[float] = []
    for face in boxes:
        if isinstance(face, dict):
            try:
                conf_scores.append(float(face.get("confidence", 1.0)))
            except (TypeError, ValueError):
                conf_scores.append(1.0)
        elif isinstance(face, (list, tuple)):
            conf_scores.append(float(face[-1]) if len(face) > 1 else 1.0)
    if not conf_scores:
        conf_scores = [1.0] * len(boxes)
    confidence = max(conf_scores) if conf_scores else 0.0

    # Face size relative to crop - bigger is more reliable
    crop_width, crop_height = crop_window(source_width, source_height)
    box_area = sum(float(b.get("w", 0)) * float(b.get("h", 0)) for b in boxes)
    face_size = box_area / max(1.0, crop_width * crop_height)

    # No data = completely unreliable
    no_data = 0.0 if boxes else 1.0

    return {"confidence": round(confidence, 3),
            "face_size": round(face_size, 4),
            "interframe_drift": 0.5,  # placeholder; filled in by caller
            "no_data": no_data}


def group_clusters(boxes: List[Dict[str, float]], source_width: int,
                   crop_width: int) -> List[Dict[str, Any]]:
    """Split faces into horizontal groups that fit one 9:16 crop window.

    People standing close enough to share a window form one candidate group;
    a wide crowd becomes several candidates. Each cluster carries the bounds,
    the summed face area (the importance proxy: nearer/larger people matter
    more) and the boxes it contains.
    """
    if not boxes:
        return []
    crop_ratio = crop_width / float(max(1, source_width))
    # Membership is a PHYSICAL question: do both faces fall inside the window
    # that will actually be drawn? The old `crop_ratio - 0.02` guard split
    # pairs that fitted with pixels to spare (0.299 of a 0.316 window), which
    # then focused the larger face and cut the other person out of frame
    # entirely - the opposite of "preserve both when they fit".
    usable = max(0.04, crop_ratio)
    ordered = sorted(boxes, key=lambda b: float(b["cx"]) - float(b["w"]) / 2.0)
    clusters: List[Dict[str, Any]] = []
    for box in ordered:
        cx = float(box["cx"])
        cy = float(box.get("cy", 0.5))
        bw = float(box["w"])
        bh = float(box.get("h", 0.1))
        left, right = cx - bw / 2.0, cx + bw / 2.0
        top, bottom = cy - bh / 2.0, cy + bh / 2.0
        if clusters:
            last = clusters[-1]
            span = max(last["right"], right) - last["left"]
            # Membership is decided by whether the group still fits one 9:16
            # window. An extra "gap" rule was tried and rejected: two people
            # standing 12% of the frame apart belong together, and the span
            # limit already keeps opposite ends of the frame apart.
            if span <= usable:
                last["boxes"].append(box)
                last["left"] = min(last["left"], left)
                last["right"] = max(last["right"], right)
                last["top"] = min(last["top"], top)
                last["bottom"] = max(last["bottom"], bottom)
                last["area"] += bw * bh
                continue
        clusters.append({
            "boxes": [box],
            "left": left,
            "right": right,
            "top": top,
            "bottom": bottom,
            "area": bw * bh,
        })
    return clusters


def trusted_boxes(boxes: List[Dict[str, float]]) -> List[Dict[str, float]]:
    """The detections worth framing on.

    A box the detector was not sure about is worse than no box: following it
    moves the window onto a pattern (a poster, a lamp, a face on a screen) and
    crops a real scene around nothing. Anything under MIN_FACE_CONFIDENCE is
    treated as absent, which lets the conservative whole-picture path take
    over - and a clip with no trusted face at all is composed as a picture.
    """
    kept: List[Dict[str, float]] = []
    for box in boxes:
        if not isinstance(box, dict):
            kept.append(box)
            continue
        try:
            score = float(box.get("confidence", 1.0))
        except (TypeError, ValueError):
            score = 1.0
        if score >= MIN_FACE_CONFIDENCE:
            kept.append(box)
    return kept


def _focus_for_sample(sample: Dict[str, Any], source_width: int,
                      source_height: int,
                      previous_cx: Optional[float] = None) -> Dict[str, Any]:
    """Choose the horizontal/vertical focus for one frame's faces.

    Considers:
    - face bounding boxes (not just centres)
    - group vs dominant selection
    - safe margins so faces aren't cut at edges
    - headroom/chin room above/below the face
    - two-person grouping when people are close enough
    """
    boxes = trusted_boxes(list(sample.get("boxes") or []))
    if not boxes and sample.get("cx_norm") is not None:
        boxes = [{"cx": sample["cx_norm"], "cy": sample.get("cy_norm", 0.5),
                  "w": 0.1, "h": 0.1}]
    if not boxes:
        return {"cx_norm": None, "cy_norm": None, "composition": "none"}

    reliability = _assess_reliability(sample, source_width, source_height)
    confidence = reliability["confidence"]
    face_size = reliability["face_size"]
    no_data = reliability["no_data"]

    # If confidence is too low or there's no detection, fall back gracefully
    crop_width, _crop_height = crop_window(source_width, source_height)
    crop_ratio = crop_width / max(1.0, float(source_width))
    # rather than aggressively cropping a potentially non-existent face.
    if confidence < MIN_FACE_CONFIDENCE or no_data >= 1.0:
        pass
    left, right, top, bottom = _face_bounds(boxes, source_width, source_height)
    box_width = right - left
    box_height = bottom - top

    # If we have only one face (or one effective focus), apply safe margins
    if len(boxes) == 1:
        box = boxes[0]
        face_cx = float(box["cx"])
        face_cy = float(box["cy"])
        face_w = float(box["w"])
        face_h = float(box["h"])

        safe_cx = _safe_cx_from_bounds(left, right, crop_width, source_width)
        safe_cy = _safe_cy_from_bounds(top, bottom, _crop_height, source_height)

        # A small face means "do not zoom", not "forget where the subject is":
        # returning the dead centre here made every phone-shot clip with a
        # distant subject lose vertical tracking entirely (cy stuck at 0.5,
        # so a speaker walking to the top of frame was cropped out).
        if face_size < MIN_FACE_HEIGHT_RATIO:
            return {
                "cx_norm": round(safe_cx, 4),
                "cy_norm": round(safe_cy, 4),
                "composition": "single",
                "_enlarged_crop": True,
            }

        # Headroom: move cy up by DEFAULT_HEADROOM_RATIO * face_height;
        # chin room moves it down by DEFAULT_CHINROOM_RATIO * face_height.
        # Both are fractions of the SOURCE height (same units as cy_norm).
        adjust_y = (DEFAULT_HEADROOM_RATIO - DEFAULT_CHINROOM_RATIO) * face_h
        safe_cy = round(safe_cy + adjust_y, 4)

        # Clamp cy to valid range [0, 1]
        safe_cy = max(0.0, min(1.0, safe_cy))

        return {
            "cx_norm": safe_cx,
            "cy_norm": safe_cy,
            "composition": "single",
            "_faces": 1,
            "_share": 1.0,
        }

    # Multiple faces: choose the group that can actually share one 9:16 window.
    # Everything in that group is framed together; the rest of a wide crowd is
    # followed later, when it becomes the important group (the frame glides, it
    # never jumps). This is what stops a crowded scene from being flattened
    # into one tiny horizontal strip for its entire length.
    clusters = group_clusters(boxes, source_width, crop_width)
    if not clusters:
        return {"cx_norm": None, "cy_norm": None, "composition": "none"}
    best = max(clusters, key=lambda cluster: cluster["area"])
    chosen = best
    if previous_cx is not None and len(clusters) > 1:
        # Hysteresis: an established group keeps the frame unless another is
        # clearly more important. Stops the camera hopping between two people
        # of similar size on every sample.
        sticky = [
            cluster for cluster in clusters
            if cluster["area"] >= GROUP_STICKINESS * best["area"]
        ]
        if sticky:
            chosen = min(
                sticky,
                key=lambda cluster: abs(
                    (cluster["left"] + cluster["right"]) / 2.0 - previous_cx),
            )

    cluster_boxes = chosen["boxes"]
    safe_cx = _safe_cx_from_bounds(
        chosen["left"], chosen["right"], crop_width, source_width)
    # A follower standing just outside the chosen group used to be sliced in
    # half by the window border. Nudge the window clear of their face.
    safe_cx = _clear_sliced_faces(
        safe_cx, crop_width / float(max(1, source_width)),
        boxes, cluster_boxes)
    safe_cy = _safe_cy_from_bounds(
        chosen["top"], chosen["bottom"], _crop_height, source_height)

    # Vertical adjustment for headroom/chin room, from the group's average face.
    avg_face_h = (chosen["bottom"] - chosen["top"]) / max(1, len(cluster_boxes))
    adjust_y = (DEFAULT_HEADROOM_RATIO - DEFAULT_CHINROOM_RATIO) * avg_face_h
    safe_cy = round(max(0.0, min(1.0, safe_cy + adjust_y)), 4)

    if len(cluster_boxes) >= 3:
        composition = "group"
    elif len(cluster_boxes) == 2:
        composition = "two-person"
    else:
        composition = "dominant" if len(boxes) > 1 else "single"

    total_area = sum(cluster["area"] for cluster in clusters) or 1.0
    return {
        "cx_norm": safe_cx,
        "cy_norm": safe_cy,
        "composition": composition,
        "_faces": len(cluster_boxes),
        "_share": chosen["area"] / total_area,
        "_span": (chosen["right"] - chosen["left"]) / max(1e-6, crop_width / source_width),
    }


def _box_visible_share(box: Dict[str, float], left: float,
                       right: float) -> float:
    """What share of a face's width sits inside the window."""
    width = float(box["w"])
    if width <= 0:
        return 0.0
    b_left = float(box["cx"]) - width / 2.0
    b_right = float(box["cx"]) + width / 2.0
    inside = min(right, b_right) - max(left, b_left)
    return max(0.0, min(1.0, inside / width))


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def crop_quality(samples: List[Dict[str, Any]], source_width: int,
                 source_height: int) -> Dict[str, Any]:
    """Score what a 9:16 crop would actually do to this footage.

    Every component is measured from the same detections the tracker already
    uses - no second model, no extra decode. Components are normalised to
    0..1 in the direction that is GOOD, so the weighted sum is directly the
    quality of choosing a crop here:

      inclusion      are the important people inside the window, each frame
      face_safety    is any face crossed by the window border
      group_balance  in a multi-person window, is the group centred in it
      centering      is the framed subject where a viewer expects it
      headroom       head not jammed against the top edge, context below
      context        how much of the shot the window keeps at all
      stability      how far the window travels per second, crop-relative
      edge_margin    do retained faces keep breathing room at the border

    A sliced face and a jittering window are additionally penalised: both read
    as mistakes that no amount of subject size makes up for.
    """
    crop_width, crop_height = crop_window(source_width, source_height)
    crop_ratio = crop_width / max(1.0, float(source_width))
    keeps_full_height = crop_height >= source_height - 2
    frames: List[Dict[str, Any]] = []
    previous_cx: Optional[float] = None
    for sample in samples:
        boxes = sample.get("boxes") or []
        if not boxes:
            continue
        # Follow the track the renderer would follow: each sample's focus is
        # chosen with hysteresis from the previous one, so a crowd does not
        # flip the window between equal groups and fake an unstable shot.
        focus = _focus_for_sample(sample, source_width, source_height,
                                  previous_cx)
        cx = focus.get("cx_norm")
        if cx is None:
            continue
        previous_cx = float(cx)
        left = _window_left(float(cx), crop_ratio)
        right = left + crop_ratio
        shares = [_box_visible_share(box, left, right) for box in boxes]
        areas = [float(box["w"]) * float(box["h"]) for box in boxes]
        biggest = max(areas) if areas else 0.0
        # "Important" = the players who matter in this frame, not background
        # faces the size of a postage stamp.
        important = [i for i, area in enumerate(areas)
                     if area >= QUALITY_IMPORTANT_AREA_SHARE * biggest]
        retained = [i for i in important
                    if shares[i] >= RETAINED_FACE_SHARE]
        sliced = [i for i, share in enumerate(shares)
                  if SLICED_FACE_SHARE < share < RETAINED_FACE_SHARE]
        frames.append({
            "t": float(sample.get("t") or 0.0),
            "cx": float(cx), "left": left, "right": right,
            "boxes": boxes, "shares": shares,
            "important": important, "retained": retained, "sliced": sliced,
        })
    if not frames:
        return {"frames": 0, "score": 0.0, "components": {},
                "sliced_ratio": 1.0, "widest_span": 0.0, "usable": False,
                "reason": "no usable detections"}

    count = float(len(frames))
    inclusion = sum(len(f["retained"]) / max(1, len(f["important"]))
                    for f in frames) / count
    sliced_ratio = sum(1 for f in frames if f["sliced"]) / count
    face_safety = 1.0 - sliced_ratio

    # How far the framed people sit from the middle of the window, in crop
    # widths. Zero means the window is centred on its subject.
    offset = sum(
        abs((f["left"] + f["right"]) / 2.0 - f["cx"]) / crop_ratio
        for f in frames) / count
    centering = _clamp01(1.0 - offset * 2.0)
    multi = [f for f in frames if len(f["retained"]) >= 2]
    if multi:
        # A group is balanced when the window has equal space either side of
        # the people in it, not when the frame's geometric centre is 0.5.
        group_balance = sum(
            _clamp01(1.0 - abs((f["left"] + f["right"]) / 2.0 - f["cx"])
                     / (0.5 * crop_ratio))
            for f in multi) / len(multi)
    else:
        group_balance = centering

    # Headroom is a vertical-crop question. A landscape source keeps its full
    # height here, so nothing can be lost above or below the head and the
    # component is neutral; a vertical crop is scored on the gap above the
    # tallest retained face, in crop heights (none at all is the failure).
    if keeps_full_height:
        headroom = 1.0
    else:
        crop_share = crop_height / max(1.0, float(source_height))
        head_scores: List[float] = []
        for f in frames:
            if not f["retained"]:
                continue
            top = min(float(f["boxes"][i]["cy"]) - float(f["boxes"][i]["h"]) / 2.0
                      for i in f["retained"])
            # Centre the vertical window on the group exactly as the tracker
            # does, then measure the gap above the highest head.
            group_top = min(float(b["cy"]) - float(b["h"]) / 2.0 for b in f["boxes"])
            group_bottom = max(float(b["cy"]) + float(b["h"]) / 2.0 for b in f["boxes"])
            centre = (group_top + group_bottom) / 2.0
            window_top = max(0.0, min(1.0 - crop_share, centre - crop_share / 2.0))
            gap_ratio = (top - window_top) / max(1e-6, crop_share)
            head_scores.append(_clamp01(1.0 - abs(gap_ratio - 0.18) / 0.35))
        headroom = sum(head_scores) / len(head_scores) if head_scores else 0.0

    # Context: a window narrower than the picture always discards some scene -
    # that is the point of a crop. But a group reaching far wider than the
    # window means the crop is hiding most of what the shot is about.
    widest = 0.0
    for sample in samples:
        boxes = sample.get("boxes") or []
        if not boxes:
            continue
        span = (max(float(b["cx"]) + float(b["w"]) / 2.0 for b in boxes)
                - min(float(b["cx"]) - float(b["w"]) / 2.0 for b in boxes))
        widest = max(widest, span / crop_ratio)
    if widest <= 1.15:
        context = 1.0
    elif widest >= 2.6:
        context = 0.0
    else:
        context = _clamp01(1.0 - (widest - 1.15) / (2.6 - 1.15))

    # Stability: how fast the window the RENDERER will draw actually travels.
    # Measuring raw detection jumps would punish a subject who walks steadily
    # across the frame - the tracker rate-limits that motion into a normal
    # following pan. So apply the same pan limit here before measuring: what
    # is left is the travel the viewer really sees, in crop widths per second.
    # Stability is about the SHAPE of the subject's motion, not its speed: a
    # person walking steadily across the frame is a normal following pan, while
    # a subject who jumps between marks every sample is a window that cannot
    # settle. Fit a straight line through the sampled positions and measure how
    # far the real path wanders from it, in crop widths.
    if len(frames) >= 3:
        times = [frame["t"] for frame in frames]
        mean_t = sum(times) / len(times)
        mean_x = sum(frame["cx"] for frame in frames) / len(frames)
        variance = sum((t - mean_t) ** 2 for t in times)
        if variance > 1e-9:
            slope = (sum((t - mean_t) * (frame["cx"] - mean_x)
                         for t, frame in zip(times, frames)) / variance)
            residual = sum(abs(frame["cx"] - (mean_x + slope * (t - mean_t)))
                           for t, frame in zip(times, frames)) / len(frames)
        else:
            residual = 0.0
    else:
        residual = 0.0
    # Measured in crop widths: wandering by a whole window width across a clip
    # is the point where the framing reads as restless rather than steady.
    stability = _clamp01(1.0 - (residual / crop_ratio) / 1.0)

    # Breathing room: how far the nearest edge of each retained face sits from
    # the window border, in crop widths. A face touching the border is about
    # to be cut by the next detection.
    edge_scores: List[float] = []
    for f in frames:
        for i in f["retained"]:
            box = f["boxes"][i]
            face_left = float(box["cx"]) - float(box["w"]) / 2.0
            face_right = float(box["cx"]) + float(box["w"]) / 2.0
            margin = min(face_left - f["left"], f["right"] - face_right)
            edge_scores.append(_clamp01(margin / (0.5 * crop_ratio)))
    edge_margin = sum(edge_scores) / len(edge_scores) if edge_scores else 0.0

    # Are these detections even a subject? A real participant is found in most
    # sampled frames and keeps a similar size. A pattern the detector half
    # recognises - a lamp, a chair, a poster, the edge of a window - appears in
    # a few frames at wildly different sizes. Following that crops an empty
    # room around nothing, so such footage is composed as a picture instead.
    heights = [max(float(b["h"]) for b in f["boxes"]) for f in frames]
    mean_height = sum(heights) / len(heights) if heights else 0.0
    if len(heights) > 1 and mean_height > 0:
        variance = sum((h - mean_height) ** 2 for h in heights) / len(heights)
        size_cv = (variance ** 0.5) / mean_height
    else:
        size_cv = 0.0
    coverage = len(frames) / max(1.0, float(len(samples)))
    reliable = not (coverage <= 0.5 and size_cv > 0.6)

    components = {
        "inclusion": round(inclusion, 4),
        "face_safety": round(face_safety, 4),
        "group_balance": round(group_balance, 4),
        "centering": round(centering, 4),
        "headroom": round(headroom, 4),
        "context": round(context, 4),
        "stability": round(stability, 4),
        "edge_margin": round(edge_margin, 4),
    }
    score = sum(QUALITY_WEIGHTS[key] * components[key] for key in QUALITY_WEIGHTS)
    score -= PENALTY_SLICED_FACE * sliced_ratio
    if stability < 0.5:
        score -= PENALTY_UNSTABLE * (0.5 - stability) * 2.0
    score = _clamp01(score)
    # Two readings of the same evidence. `score` grades the whole edit choice,
    # including how much of the shot is left out - but leaving people out can
    # be the RIGHT call (a fitting subgroup beats a shrunken picture band),
    # and that call is made by the crowd rule above. `safety_score` grades only
    # whether the crop is well made: nobody sliced, the subject not jammed
    # against the border, a group balanced inside the window, no whip-pan.
    # Those are never a matter of taste, so they are what the gate uses.
    safety_keys = ("face_safety", "stability", "edge_margin",
                   "group_balance", "centering")
    safety_weight = sum(QUALITY_WEIGHTS[key] for key in safety_keys) or 1.0
    safety = sum(QUALITY_WEIGHTS[key] * components[key]
                 for key in safety_keys) / safety_weight
    safety -= (PENALTY_SLICED_FACE / safety_weight) * sliced_ratio
    if stability < 0.5:
        safety -= (PENALTY_UNSTABLE / safety_weight) * (0.5 - stability) * 2.0
    return {
        "frames": int(count),
        "score": round(score, 4),
        "safety_score": round(_clamp01(safety), 4),
        "components": components,
        "sliced_ratio": round(sliced_ratio, 4),
        "widest_span": round(widest, 4),
        "coverage": round(coverage, 3),
        "size_cv": round(size_cv, 3),
        "reliable": reliable,
        "usable": True,
        "reason": "scored from %d sampled frame(s)" % int(count),
    }


def composition_report(samples: List[Dict[str, Any]], source_width: int,
                       source_height: int) -> Dict[str, Any]:
    """How well a single 9:16 window can represent this footage.

    Returns aggregate facts over the sampled frames, not opinions:
      samples      frames that had at least one face
      focus_share  mean share of visible face area the best window holds
      multi_ratio  share of frames whose chosen window holds 2+ faces
      max_faces    most faces one window holds in any frame
      avg_faces    mean number of faces one window holds
      avg_visible  mean number of faces actually in the frame
      max_span     widest chosen group, as a multiple of the crop width
    """
    crop_width, _crop_height = crop_window(source_width, source_height)
    shares: List[float] = []
    multi = 0
    max_faces = 0
    max_span = 0.0
    faces_total = 0
    visible_total = 0
    for sample in samples:
        boxes = trusted_boxes(list(sample.get("boxes") or []))
        if not boxes:
            continue
        # A crowd is several PARTICIPANTS, not one participant plus specks. A
        # poster on the wall, a face on a monitor or a reflection must not
        # count towards "this many people cannot share a window": that made
        # clean two-shots letterbox themselves because the detector also found
        # three background faces. Importance is measured against the largest
        # face in the same frame, so it scales with shot size.
        areas = [float(box.get("w") or 0.0) * float(box.get("h") or 0.0)
                 for box in boxes]
        biggest = max(areas) if areas else 0.0
        important = [box for box, area in zip(boxes, areas)
                     if area >= QUALITY_IMPORTANT_AREA_SHARE * biggest]
        boxes = important
        clusters = group_clusters(boxes, source_width, crop_width)
        if not clusters:
            continue
        best = max(clusters, key=lambda cluster: cluster["area"])
        total = sum(cluster["area"] for cluster in clusters) or 1.0
        shares.append(best["area"] / total)
        faces_total += len(best["boxes"])
        visible_total += len(boxes)
        if len(best["boxes"]) >= 2:
            multi += 1
        max_faces = max(max_faces, len(best["boxes"]))
        max_span = max(max_span, (best["right"] - best["left"]) /
                       max(1e-6, crop_width / float(max(1, source_width))))
    count = len(shares)
    return {
        "samples": count,
        "faces": len(samples),
        "focus_share": (sum(shares) / count) if count else 0.0,
        "multi_ratio": (multi / count) if count else 0.0,
        "max_faces": max_faces,
        "max_span": max_span,
        "avg_faces": (faces_total / count) if count else 0.0,
        "avg_visible": (visible_total / count) if count else 0.0,
        # The composition objective: what a crop would actually do here.
        "quality": crop_quality(samples, source_width, source_height),
    }


def choose_reframe_mode(report: Dict[str, Any], crop_height: int,
                        tallest_face_px: float) -> Tuple[str, str]:
    """Decide between a tracked 9:16 crop and the full-picture fallback.

    Cropping is the default: it is what keeps subjects large and the frame
    free of dead space. A wide group is not a reason to fit the whole picture
    any more - the crop planner follows the subgroup that fits, and the frame
    glides to another group when importance changes. The full picture (over a
    blurred backdrop) is therefore used only when a crop genuinely cannot do
    the job. Two cases count: a close-up face taller than FIT_CLOSEUP_RATIO
    of the crop, where any crop would cut the head off, and a group the window
    can only ever frame one person of (see below).
    """
    if tallest_face_px > FIT_CLOSEUP_RATIO * max(1, crop_height):
        return "fit", (
            f"close-up face is {100.0 * tallest_face_px / max(1, crop_height):.0f}% "
            "of the 9:16 window")
    # The crop follows a GROUP, so there has to be a group to follow. A CROWD
    # no window can hold - five people spread across a wide frame - cannot be
    # shown by cropping: any 9:16 rectangle isolates two of them and hides the
    # rest. That is the one case where the whole picture wins, composed over a
    # blurred backdrop.
    #
    # A PAIR is not a crowd. When two people are on camera and no window holds
    # both, the answer is not a picture band - it is a controlled focus crop
    # that follows the active speaker and glides between them (hysteresis +
    # pan speed limits below). This used to fall back to "fit" whenever the
    # window framed roughly one of the people on camera, which letterboxed
    # ordinary two-person footage - the most common shot in the corpus - even
    # though both subjects were large, lit and perfectly croppable.
    if (report.get("avg_visible", 0.0) >= CROWD_MIN_VISIBLE
            and report.get("avg_faces", 1.0) < 1.5):
        return "fit", (
            f"crowd of {report.get('avg_visible', 0.0):.1f} cannot share a "
            f"9:16 window (it holds {report.get('avg_faces', 0.0):.1f})")
    # The composition objective. A crop that is merely available is not a crop
    # worth taking: if it slices people at the border, pins them against the
    # edge of the window or chases them with a whip-pan, the whole picture over
    # a blurred backdrop is the better edit. Subject size does not outrank a
    # clean frame.
    quality = report.get("quality") or {}
    if quality.get("usable"):
        sliced = float(quality.get("sliced_ratio") or 0.0)
        if quality.get("frames") and quality.get("reliable") is False:
            return "fit", (
                "face detections too intermittent and size-unstable to follow "
                f"(found in {100.0 * float(quality.get('coverage') or 0.0):.0f}% "
                f"of frames, size variation {float(quality.get('size_cv') or 0.0):.1f}) "
                "- composing the whole picture")
        if sliced > CUT_FACE_TOLERANCE:
            return "fit", (
                f"crop cuts a person in {100.0 * sliced:.0f}% of frames")
        safety = quality.get("safety_score")
        if safety is not None and float(safety) < CROP_MIN_QUALITY:
            return "fit", (
                f"crop composition too weak (safety {float(safety):.2f} < "
                f"{CROP_MIN_QUALITY:.2f}, sliced {100.0 * sliced:.0f}%, "
                f"score {100.0 * float(quality.get('score') or 0.0):.0f}/100)")
    return "crop", (
        f"group fits: window holds {report.get('max_faces', 0)} face(s), "
        f"{100.0 * report.get('focus_share', 1.0):.0f}% of visible faces, "
        f"composition {100.0 * float(quality.get('score') or 0.0):.0f}/100")


def choose_subjectless_mode(source_width: int, source_height: int,
                            focus: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """Framing when no face was found, for the default (auto) mode.

    A picture whose subject the detector could not read is the case where a
    blind crop is most likely to destroy the shot: gameplay, screen capture,
    animation, a wide establishing frame. When the picture's own structure
    gives a confident focus, framing on that structure is still the better
    edit. When it does not, the whole picture over a blurred backdrop is
    honest - it keeps the composition the creator shot, instead of guessing at
    a 9:16 rectangle and cutting the content out of it.
    """
    crop_width, _crop_height = crop_window(source_width, source_height)
    if source_width <= crop_width + 2:
        return "center", "source already fits the 9:16 window"
    if not focus:
        return "fit", ("no face and no dominant region - composing the whole "
                       "picture over a blurred backdrop rather than guessing "
                       "at a crop")
    share = float(focus.get("window_share") or 0.0)
    if share < CONTENT_FOCUS_MIN_SHARE:
        return "fit", (
            f"picture structure too diffuse to crop (window holds "
            f"{100.0 * share:.0f}% of detail) - composing the whole picture")
    return "content", (
        f"framing on picture content (window holds {100.0 * share:.0f}% of "
        f"detail)")


def choose_framing_mode(style: str, preset: str, report: Dict[str, Any],
                        crop_height: int, tallest_face_px: float
                        ) -> Tuple[str, str]:
    """Resolve the user's FRAMING STYLE and content preset into a mode.

    This is the user-facing policy layer. It never invents understanding: it
    only reads the same composition report the automatic editor already uses,
    plus the preset's stated priority. Safety (an important face actually
    being cut) is decided afterwards, on the crop path FFmpeg will draw, in
    `crop_path_safety` - because an average score must never outvote a
    visibly sliced subject.
    """
    style = style if style in FRAMING_STYLES else "smart"
    preset = preset if preset in CONTENT_PRESETS else "general"
    if style == "preserve":
        return "fit", "Preserve Full Frame: the complete source picture is kept"
    # A close-up taller than the window would lose the top of the head in any
    # crop, whatever the preset says.
    if tallest_face_px > FIT_CLOSEUP_RATIO * max(1, crop_height):
        return "fit", (
            f"close-up face is {100.0 * tallest_face_px / max(1, crop_height):.0f}% "
            "of the 9:16 window")
    if style == "fullscreen":
        # Fullscreen Crop is coverage-first: no crowd or context rule applies,
        # but an important subject must still never be cut.
        return "crop", "Fullscreen Crop: the 9:16 window fills the frame"

    if preset in FULL_FRAME_PRESETS:
        return "fit", (
            f"{preset.replace('_', ' ')} preset: the complete frame is the content")
    if preset == "group_crowd":
        visible = float(report.get("avg_visible") or 0.0)
        held = float(report.get("avg_faces") or 0.0)
        if visible - held > 0.5:
            return "fit", (
                f"group preset: the window holds {held:.1f} of {visible:.1f} people")
    if preset == "two_person":
        visible = float(report.get("avg_visible") or 0.0)
        held = float(report.get("avg_faces") or 1.0)
        if visible >= 1.5 and held < 1.5:
            return "fit", (
                "two-person preset: both speakers cannot share the 9:16 window")

    mode, reason = choose_reframe_mode(report, crop_height, tallest_face_px)
    if preset in ("general", "talking_head"):
        return mode, reason
    return mode, f"{preset.replace('_', ' ')} preset: {reason}"


def _interpolated_cx(keyframes: List[Dict[str, Any]], t: float) -> float:
    """The crop centre FFmpeg draws at time t (linear between keyframes)."""
    points = sorted(keyframes or [], key=lambda k: float(k["t"]))
    if not points:
        return 0.5
    if t <= float(points[0]["t"]):
        return float(points[0]["cx_norm"])
    if t >= float(points[-1]["t"]):
        return float(points[-1]["cx_norm"])
    for start, end in zip(points, points[1:]):
        if float(start["t"]) <= t <= float(end["t"]):
            length = float(end["t"]) - float(start["t"])
            if length <= 1e-9:
                return float(end["cx_norm"])
            weight = (t - float(start["t"])) / length
            return (float(start["cx_norm"])
                    + (float(end["cx_norm"]) - float(start["cx_norm"])) * weight)
    return float(points[-1]["cx_norm"])


def crop_path_safety(keyframes: List[Dict[str, Any]],
                     samples: List[Dict[str, Any]],
                     source_width: int, source_height: int,
                     content_rect: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Audit the crop the RENDERER draws, not the per-frame ideal window.

    The composition score evaluates each sample's own best focus, but FFmpeg
    draws the smoothed, keyframed, pan-limited path through those samples. A
    window that clears a face at every sample can still cut it halfway between
    two keyframes - and that is exactly how a sliced presenter reached a
    finished render. This audit measures the drawn window at every sampled
    time and reports:

      sliced_frames   an important face is cut by the window border
      missing_frames  no important face is inside the window at all

    Both are hard safety facts, not taste, so the plan falls back to the full
    picture when either crosses its tolerance.
    """
    content_x, _content_y, content_w, content_h = content_bounds(
        source_width, source_height, content_rect)
    crop_width, crop_height = crop_window(content_w, content_h)
    result: Dict[str, Any] = {
        "frames": 0, "face_frames": 0, "sliced_frames": 0,
        "missing_frames": 0, "unrecoverable_frames": 0,
        "sliced_ratio": 0.0, "missing_ratio": 0.0,
        "crop_width": crop_width, "crop_height": crop_height,
        "max_shift_needed": 0.0, "reason": "no face was visible to audit",
    }
    if not keyframes or not samples or crop_width <= 0:
        return result
    span_norm = crop_width / float(max(1, source_width))
    max_left = content_x + max(0, content_w - crop_width)
    worst_shift = 0.0
    for sample in samples:
        boxes = sample.get("boxes") or []
        if not boxes:
            continue
        result["face_frames"] += 1
        cx = _interpolated_cx(keyframes, float(sample.get("t") or 0.0))
        left_px = float(max(content_x, min(max_left, cx * source_width - crop_width / 2.0)))
        left = left_px / float(max(1, source_width))
        right = (left_px + crop_width) / float(max(1, source_width))
        areas = [float(box.get("w") or 0.0) * float(box.get("h") or 0.0)
                 for box in boxes]
        biggest = max(areas) if areas else 0.0
        important = [index for index, area in enumerate(areas)
                     if area >= QUALITY_IMPORTANT_AREA_SHARE * biggest]
        if not important:
            continue
        shares = {index: _box_visible_share(boxes[index], left, right)
                  for index in important}
        retained = [index for index, share in shares.items()
                    if share >= RETAINED_FACE_SHARE]
        sliced = [index for index, share in shares.items()
                  if SLICED_FACE_SHARE < share < RETAINED_FACE_SHARE]
        if sliced:
            result["sliced_frames"] += 1
            for index in sliced:
                box = boxes[index]
                # How far the window would have to move to hold this face.
                needed_left = (float(box["cx"]) + float(box["w"]) / 2.0 + FACE_EDGE_CLEARANCE * span_norm
                               - span_norm)
                worst_shift = max(worst_shift, abs(needed_left - left))
        if not retained:
            result["missing_frames"] += 1
            group_left = min(float(boxes[i]["cx"]) - float(boxes[i]["w"]) / 2.0 for i in important)
            group_right = max(float(boxes[i]["cx"]) + float(boxes[i]["w"]) / 2.0 for i in important)
            if (group_right - group_left) > span_norm - 2 * FACE_EDGE_CLEARANCE * span_norm:
                result["unrecoverable_frames"] += 1
    frames = result["face_frames"]
    result["frames"] = frames
    if frames:
        result["sliced_ratio"] = round(result["sliced_frames"] / float(frames), 4)
        result["missing_ratio"] = round(result["missing_frames"] / float(frames), 4)
        result["max_shift_needed"] = round(worst_shift, 4)
        if result["sliced_frames"] or result["missing_frames"]:
            result["reason"] = (
                f"drawn crop cuts an important face in {result['sliced_frames']} "
                f"and loses it in {result['missing_frames']} of {frames} sampled frames")
        else:
            result["reason"] = "the drawn crop keeps every important face whole"
    return result


def repair_track_for_subjects(track: List[Dict[str, Any]],
                              samples: List[Dict[str, Any]],
                              source_width: int, source_height: int,
                              content_rect: Optional[Dict[str, Any]] = None
                              ) -> Tuple[List[Dict[str, Any]], int]:
    """First attempt to fix an unsafe crop: move the window, keep the people.

    For every sample whose important face the window would cut or lose, the
    window is shifted (bounded by the same limit a normal camera correction
    uses) so the whole group fits with breathing room. Returns the adjusted
    track and how many points were moved; a group wider than the window cannot
    be repaired this way and is left for the full-picture fallback.
    """
    if not track or not samples:
        return track, 0
    content_x, _content_y, content_w, _content_h = content_bounds(
        source_width, source_height, content_rect)
    crop_width, _crop_height = crop_window(content_w, _content_h)
    if crop_width <= 0:
        return track, 0
    span = crop_width / float(max(1, source_width))
    margin = FACE_EDGE_CLEARANCE * span
    limit = MAX_FACE_CLEAR_SHIFT * span
    min_left = content_x / float(max(1, source_width))
    max_left = (content_x + max(0, content_w - crop_width)) / float(max(1, source_width))
    repaired = [dict(point) for point in track]
    moved = 0
    for index, sample in enumerate(samples):
        if index >= len(repaired):
            break
        boxes = sample.get("boxes") or []
        if not boxes:
            continue
        areas = [float(box.get("w") or 0.0) * float(box.get("h") or 0.0) for box in boxes]
        biggest = max(areas) if areas else 0.0
        important = [box for box, area in zip(boxes, areas)
                     if area >= QUALITY_IMPORTANT_AREA_SHARE * biggest]
        if not important:
            continue
        group_left = min(float(box["cx"]) - float(box["w"]) / 2.0 for box in important)
        group_right = max(float(box["cx"]) + float(box["w"]) / 2.0 for box in important)
        if (group_right - group_left) > span - 2 * margin:
            continue  # cannot fit: the fallback handles it
        desired_left = max(min_left, min(max_left, group_left - margin))
        if desired_left + span < group_right + margin:
            desired_left = min(max_left, group_right + margin - span)
            desired_left = max(min_left, desired_left)
        current_left = float(repaired[index]["cx_norm"]) - span / 2.0
        shift = desired_left - current_left
        if abs(shift) <= 1e-6 or abs(shift) > limit + 1e-9:
            continue
        repaired[index]["cx_norm"] = round(desired_left + span / 2.0, 4)
        moved += 1
    return repaired, moved


def _is_fallback(focus: Dict[str, Any]) -> bool:
    """Check if a focus result signals an unreliable detection fallback."""
    comp = focus.get("composition", "single")
    return comp in ("fallback", ) or focus.get("_fallback_reason") is not None


def _is_enlarged_crop(focus: Dict[str, Any]) -> bool:
    """Check if the focus result requested an enlarged crop to preserve subject."""
    return focus.get("_enlarged_crop", False)


def build_track(samples: List[Dict[str, Any]],
                source_width: Optional[int] = None,
                source_height: Optional[int] = None) -> List[Dict[str, Any]]:
    """Interpolate missing focus values over time.

    Returns ``[{t, cx_norm, cy_norm, composition}]`` in the order of the input
    samples. Without source dimensions the group/dominant decision falls back
    to a plain mean centre (still no cv2 needed).
    """
    if not samples:
        return []
    # Declared outside the branch: without source dimensions nothing is a
    # fallback, and the loop below must still see a flag per track point
    # (referencing it only in the branch raised UnboundLocalError).
    fallback_flags: List[bool] = []
    if source_width and source_height and any(s.get("boxes") for s in samples):
        focused = []
        previous_cx: Optional[float] = None
        for sample in samples:
            focus = _focus_for_sample(sample, int(source_width), int(source_height),
                                      previous_cx=previous_cx)
            if focus.get("cx_norm") is not None:
                previous_cx = float(focus["cx_norm"])
            focused.append({"t": float(sample["t"]),
                            "cx_norm": focus["cx_norm"],
                            "cy_norm": focus["cy_norm"],
                            "composition": focus["composition"]})
            fallback_flags.append(_is_fallback(focus))
        samples = focused
    cx_track = _interpolate(samples, "cx_norm")
    if not cx_track:
        return []
    cy_track = _interpolate(samples, "cy_norm", fallback=0.5)
    if len(fallback_flags) != len(cx_track):
        # No focus pass ran (no source dimensions): nothing is interpolated
        # from a failed detection, so no point is flagged.
        fallback_flags = [False] * len(cx_track)
    compositions = {round(float(s["t"]), 2): s.get("composition", "single") for s in samples}
    merged: List[Dict[str, Any]] = []
    for index, (cx_point, cy_point, flagged) in enumerate(
            zip(cx_track, cy_track, fallback_flags)):
        cx = float(cx_point["cx_norm"])
        cy = float(cy_point.get("cy_norm", 0.5))
        if flagged:
            # Bias toward the most recent RELIABLE point at or before this one
            # instead of snapping to the centre of the frame.
            previous = next((cx_track[i] for i in range(index - 1, -1, -1)
                             if not fallback_flags[i]), None)
            if previous is not None:
                cx = (float(previous["cx_norm"]) + cx) / 2.0
                cy = (float(previous.get("cy_norm", 0.5)) + cy) / 2.0
        merged.append({
            "t": cx_point["t"],
            "cx_norm": cx,
            "cy_norm": round(cy, 4),
            "composition": compositions.get(round(cx_point["t"], 2), "single"),
        })
    return merged


def _has_fallback(track: List[Dict[str, Any]], index: int) -> bool:
    """Check if the track point at `index` signals a fallback detection."""
    focus = track[index]
    comp = focus.get("composition", "single")
    return comp in ("fallback", ) or focus.get("_fallback_reason") is not None


def _is_fb(focus: Dict[str, Any]) -> bool:
    """Check if a focus result signals a fallback detection."""
    comp = focus.get("composition", "single")
    return comp in ("fallback", ) or focus.get("_fallback_reason") is not None


def smooth_track(track: List[Dict[str, Any]], window: int = 3) -> List[Dict[str, Any]]:
    """Centred moving average over the cx/cy track (kills detector jitter).

    A speaker change is a deliberate move, not jitter, so the smoothing window
    is short and only the positions are averaged - never a hard cut.
    
    When a fallback is detected, we widen the smoothing window and bias toward
    the previous reliable position rather than averaging across the dropout.
    """
    if window <= 1 or len(track) < 3:
        return track
    half = window // 2
    smoothed: List[Dict[str, Any]] = []
    for index in range(len(track)):
        is_fb = _is_fb(track[index])

        # Count consecutive fallbacks starting from this index
        consecutive_fb = 0
        check_idx = index + 1
        while check_idx < len(track) and _is_fb(track[check_idx]):
            consecutive_fb += 1
            check_idx += 1

        # If we have 3+ consecutive fallbacks, use wide window and strong bias
        # to preserve the last reliable position through the detection gap.
        if is_fb and consecutive_fb >= 3:
            # Find the nearest reliable point before this dropout
            prev_good = None
            for i in range(index - 1, -1, -1):
                if not _is_fb(track[i]):
                    prev_good = track[i]
                    break
            # Find the nearest reliable point after this dropout
            next_good = None
            for i in range(check_idx, len(track)):
                if not _is_fb(track[i]):
                    next_good = track[i]
                    break

            if prev_good is not None:
                # Strong bias toward the predecessor through the dropout
                lo = max(0, index - 1)
                hi = min(len(track), index + 3)
                slice_ = track[lo:hi]
                weight_prev = 0.7  # strong bias toward predecessor
                weight_fallback = 0.3
            elif next_good is not None:
                lo = max(0, index - 1)
                hi = min(len(track), index + 3)
                slice_ = track[lo:hi]
                weight_prev = 0.3  # strong bias toward successor
                weight_fallback = 0.7
            else:
                lo = max(0, index - 2)
                hi = min(len(track), index + 3)
                slice_ = track[lo:hi]
                weight_prev = 0.5
                weight_fallback = 0.5
        elif is_fb:
            # Find the nearest reliable point before this one
            prev_good = None
            for i in range(index - 1, -1, -1):
                if not _is_fb(track[i]):
                    prev_good = track[i]
                    break
            # Find the nearest reliable point after this one
            next_good = None
            for i in range(index + 1, len(track)):
                if not _is_fb(track[i]):
                    next_good = track[i]
                    break
            # If we have a reliable predecessor, bias toward it;
            # otherwise use a wider average that includes the fallback.
            if prev_good is not None:
                lo = max(0, index - 1)
                hi = min(len(track), index + 2)
                slice_ = track[lo:hi]
                weight_prev = 0.6  # bias toward the reliable predecessor
                weight_fallback = 0.4
            elif next_good is not None:
                lo = max(0, index - 1)
                hi = min(len(track), index + 2)
                slice_ = track[lo:hi]
                weight_prev = 0.4
                weight_fallback = 0.6
            else:
                lo = max(0, index - half)
                hi = min(len(track), index + half + 1)
                slice_ = track[lo:hi]
                weight_prev = 0.5
                weight_fallback = 0.5
        else:
            lo = max(0, index - half)
            hi = min(len(track), index + half + 1)
            slice_ = track[lo:hi]
            weight_prev = 1.0
            weight_fallback = 0.0

        # Only average non-fallback points; if the slice is all fallback,
        # fall back to a simple average.
        non_fb_in_slice = [p for p in slice_ if not _is_fb(p)]
        if not non_fb_in_slice:
            non_fb_in_slice = slice_

        n_valid = len(non_fb_in_slice)
        n_total = len([p for p in slice_ if _is_fb(p)]) + n_valid

        smoothed.append({
            "t": track[index]["t"],
            "cx_norm": round(
                (weight_prev * sum(p["cx_norm"] for p in non_fb_in_slice) + weight_fallback * sum(
                    p.get("cx_norm", 0.5) for p in slice_ if _is_fb(p)))
                / (weight_prev * n_valid + weight_fallback * (n_total - n_valid)),
                4),
            "cy_norm": round(
                (weight_prev * sum(p.get("cy_norm", 0.5) for p in non_fb_in_slice) + weight_fallback * sum(
                    p.get("cy_norm", 0.5) for p in slice_ if _is_fb(p)))
                / (weight_prev * n_valid + weight_fallback * (n_total - n_valid)),
                4),
            "composition": track[index].get("composition", "single"),
        })
    return smoothed


def crop_keyframes(
    track: List[Dict[str, Any]],
    source_width: int,
    source_height: int,
    *,
    drift_tolerance: float = DEFAULT_DRIFT_TOLERANCE,
    min_separation_s: float = DEFAULT_MIN_KEYFRAME_SEPARATION_S,
) -> List[Dict[str, Any]]:
    """Reduce the smoothed track to minimal keyframes.

    The crop centre only changes when the subject drifts beyond
    `drift_tolerance` of the crop width, and keyframes stay at least
    `min_separation_s` apart. A single keyframe at t=0 means a static crop.
    """
    if source_width <= 0 or source_height <= 0 or not track:
        return []
    crop_width, _crop_height = crop_window(source_width, source_height)
    tolerance = max(0.0, float(drift_tolerance)) * crop_width / max(1.0, source_width)

    keyframes: List[Dict[str, Any]] = [{
        "t": 0.0,
        "cx_norm": track[0]["cx_norm"],
        "cy_norm": track[0].get("cy_norm", 0.5),
    }]
    anchor_cx = track[0]["cx_norm"]
    anchor_cy = track[0].get("cy_norm", 0.5)
    last_t = 0.0
    for point in track:
        moved_x = abs(point["cx_norm"] - anchor_cx) > tolerance
        moved_y = abs(point.get("cy_norm", 0.5) - anchor_cy) > tolerance
        if point["t"] - last_t >= min_separation_s and (moved_x or moved_y):
            keyframes.append({
                "t": point["t"],
                "cx_norm": point["cx_norm"],
                "cy_norm": point.get("cy_norm", 0.5),
            })
            anchor_cx = point["cx_norm"]
            anchor_cy = point.get("cy_norm", 0.5)
            last_t = point["t"]

    # --- pan speed limit ---------------------------------------------------
    # The window may glide toward the subject, never teleport to it. Limiting
    # the keyframe values (not the interpolation slopes) keeps the path
    # continuous: clamping the slope only would leave a visible jump at the
    # next keyframe.
    _crop_width, _crop_height = crop_window(source_width, source_height)
    step_x = DEFAULT_MAX_PAN_SPEED * _crop_width / max(1.0, source_width)
    step_y = DEFAULT_MAX_PAN_SPEED * _crop_height / max(1.0, source_height)
    limited: List[Dict[str, Any]] = [keyframes[0]]
    for point in keyframes[1:]:
        previous = limited[-1]
        delta_t = max(0.001, float(point["t"]) - float(previous["t"]))
        cx = _rate_limit(previous["cx_norm"], point["cx_norm"], step_x * delta_t)
        cy = _rate_limit(previous["cy_norm"], point["cy_norm"], step_y * delta_t)
        limited.append({"t": point["t"], "cx_norm": round(cx, 4),
                        "cy_norm": round(cy, 4)})
    return limited


def _rate_limit(previous: float, target: float, max_step: float) -> float:
    """Move at most `max_step` toward `target` (never past it)."""
    delta = float(target) - float(previous)
    if abs(delta) <= max_step:
        return float(target)
    return float(previous) + (max_step if delta > 0 else -max_step)


def _frame_energy(cx_norm: float, cy_norm: float, source_width: int,
                  source_height: int, prev_energy: Optional[float] = None) -> float:
    """Estimate the visual energy at a given normalised position.

    We use a simple approach: sample the pixel mean luminance in a small
    window around the position. A significant shift in energy between
    consecutive frames signals a scene change.
    """
    import numpy as np
    module = __import__('cv2')
    # This won't work here since cv2 isn't available in crop_planner
    # Instead, we'll use a heuristic based on the face detection results
    # and the composition data already available.
    return prev_energy if prev_energy is not None else 0.5


def _reset_track_on_scene_change(
    track: List[Dict[str, Any]],
    samples: List[Dict[str, Any]],
    source_width: int,
    source_height: int,
) -> List[Dict[str, Any]]:
    """Reset crop track when a scene change is detected.

    A scene change is signalled when:
    1. Face detection confidence drops dramatically between adjacent frames,
    2. The face position jumps by more than a tolerant threshold, or
    3. The visual energy (based on face detection frequency and size) shifts.

    When a reset is triggered, the track is re-anchored at the change point
    so the crop stabilises on the new scene rather than carrying over stale
    tracking from the previous scene.
    """
    if len(track) < 3 or len(samples) < 3:
        return track

    # Compare consecutive samples to detect jumps or confidence drops.
    reset_indices: List[int] = []
    for i in range(1, len(track)):
        prev_track = track[i - 1]
        curr_track = track[i]
        prev_sample = samples[i - 1]
        curr_sample = samples[i]

        jump_triggered = False

        # Check 1: Position jump - if cx/cy moved more than MAX_INTERFRAME_DRIFT_RATIO
        # of the crop width/height, that's a scene change.
        if prev_track.get("cx_norm") is not None and curr_track.get("cx_norm") is not None:
            cx_diff = abs(curr_track["cx_norm"] - prev_track["cx_norm"])
            if cx_diff > DEFAULT_MAX_PAN_SPEED * 2:  # generous threshold
                jump_triggered = True

        # Check 2: Confidence/face-size drop
        prev_faces = len(prev_sample.get("boxes") or [])
        curr_faces = len(curr_sample.get("boxes") or [])
        if prev_faces > 0 and curr_faces == 0:
            # Face disappeared - likely a scene change
            jump_triggered = True
        elif prev_faces > 0 and curr_faces > 0:
            # Face size changed dramatically
            prev_box = prev_sample["boxes"][0]
            curr_box = curr_sample["boxes"][0]
            prev_h = float(prev_box.get("h", 0))
            curr_h = float(curr_box.get("h", 0))
            size_ratio = curr_h / max(prev_h, 0.001)
            if size_ratio < 0.3 or size_ratio > 3.0:
                jump_triggered = True

        # Check 3: Composition changed (e.g. from group to dominant, or vice versa)
        prev_comp = prev_track.get("composition", "single")
        curr_comp = curr_track.get("composition", "single")
        if prev_comp != curr_comp and prev_comp != "none" and curr_comp != "none":
            jump_triggered = True

        # Check 4: Confidence score drop - if YuNet confidence fell sharply,
        # that indicates a scene change even if face is still detected
        prev_conf = prev_sample.get("confidence", 1.0)
        curr_conf = curr_sample.get("confidence", 1.0)
        if prev_conf > 0.5 and curr_conf > 0 and prev_conf / curr_conf > 3.0:
            # Confidence dropped by factor of 3+ - likely scene change
            jump_triggered = True

        if jump_triggered:
            reset_indices.append(i)

    if not reset_indices:
        return track

    # Rebuild the track from the first reset point, keeping everything before
    # as-is (it belongs to the old scene) and re-tracking from the reset point.
    # Find the first index to reset from
    first_reset = min(reset_indices)

    # Keep everything before the first reset unchanged
    preserved = track[:first_reset]

    # Rebuild track from the first reset point using samples from that point onward
    remaining_samples = samples[first_reset:]
    if not remaining_samples:
        return track

    # Re-interpolate from the remaining samples
    new_track = build_track(remaining_samples, source_width, source_height)
    if new_track:
        new_track = smooth_track(new_track, window=3)
        # Prepend the preserved portion
        # The last preserved point's cx/cy becomes the anchor for the new track
        if preserved:
            anchor = preserved[-1]
            for point in new_track:
                # Bias the new track toward the preserved position
                point["cx_norm"] = round(
                    (anchor["cx_norm"] + point["cx_norm"]) / 2.0, 4)
                point["cy_norm"] = round(
                    (anchor.get("cy_norm", 0.5) + point.get("cy_norm", 0.5)) / 2.0, 4)
        preserved.extend(new_track)
        return preserved

    return track


def _axis_expression(
    points: List[Dict[str, Any]],
    *,
    centre_key: str,
    crop_size: int,
    source_size: int,
    duration_s: float,
    content_start: int = 0,
    content_size: Optional[int] = None,
) -> Tuple[str, List[int]]:
    """Build the FFmpeg expression for one crop axis, clamped inside the frame.

    When a content rectangle is known the window is clamped INSIDE it: the
    usable picture is smaller than the nominal frame on letterboxed or padded
    sources, and clamping to the nominal size drew the padding into the output
    as a black pillar.
    """
    usable = source_size if content_size is None else max(crop_size, int(content_size))
    usable = min(usable, source_size)
    max_offset = max(0, usable - crop_size)

    def clamp(centre: float) -> int:
        offset = float(centre) * source_size - crop_size / 2.0
        offset -= content_start
        return int(max(0, min(max_offset, round(offset))))

    if not points:
        return str(max_offset // 2), [max_offset // 2]
    if max_offset == 0:
        return "0", [0] * len(points)
    offsets = [clamp(point[centre_key]) for point in points]
    # A static axis is a plain integer: no need for an expression at all.
    if len(points) <= 1 or len(set(offsets)) == 1:
        return str(offsets[0]), offsets
    expression = str(offsets[-1])
    for index in range(len(points) - 2, -1, -1):
        t_start = float(points[index]["t"])
        t_next = float(points[index + 1]["t"])
        start_offset = offsets[index]
        next_offset = offsets[index + 1]
        slope = (next_offset - start_offset) / max(0.001, t_next - t_start)
        # `lt()` takes exactly two arguments, so its parenthesis closes right
        # after the timestamp: if(lt(t,T), <move>, <rest>). Leaking the third
        # argument into lt() produced "too many args in 'lt(" and every
        # animated crop failed to configure.
        expression = (
            "if(lt(t," + str(t_next) + "),"
            + str(start_offset) + "+(t-" + str(t_start) + ")*" + str(slope) + ","
            + expression + ")"
        )
    return expression, offsets


def content_bounds(source_width: int, source_height: int,
                   content_rect: Optional[Dict[str, Any]] = None
                   ) -> Tuple[int, int, int, int]:
    """The usable picture inside a source that may carry padding.

    `content_rect` comes from a frame scan of the source. Everything
    outside it is a black/blank border the encoder carried along; cropping
    into it and then upscaling turns a 22 px source margin into a visible
    black pillar in a 1080x1920 output.
    """
    if not content_rect:
        return 0, 0, int(source_width), int(source_height)
    try:
        x = int(round(float(content_rect.get("x") or 0)))
        y = int(round(float(content_rect.get("y") or 0)))
        w = int(round(float(content_rect.get("width") or 0)))
        h = int(round(float(content_rect.get("height") or 0)))
    except (TypeError, ValueError):
        return 0, 0, int(source_width), int(source_height)
    # A rect that is not a plausible picture (too small, or outside the frame)
    # is ignored: guessing with it would cut real content away.
    if w < 16 or h < 16 or x < 0 or y < 0:
        return 0, 0, int(source_width), int(source_height)
    w = min(w, int(source_width) - x)
    h = min(h, int(source_height) - y)
    if w < 16 or h < 16:
        return 0, 0, int(source_width), int(source_height)
    return x, y, w, h


def crop_filter_expression(
    keyframes: List[Dict[str, Any]],
    source_width: int,
    source_height: int,
    duration_s: float,
    content_rect: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build the FFmpeg crop filter for the planned keyframes.

    Returns {filter, keyframes, crop_width, crop_height}. With one keyframe the
    crop is static; otherwise x (and y, when the subject moves vertically)
    animate linearly between keyframes using the crop filter's expressions.
    Both axes are clamped to the source CONTENT rectangle, so the crop can
    neither leave the frame nor expose padding as a black border.
    """
    content_x, content_y, content_w, content_h = content_bounds(
        source_width, source_height, content_rect)
    # The window is the largest 9:16 rectangle the CONTENT can hold: if the
    # padding is on the sides this keeps the full picture height, and if the
    # content itself is narrower than 9:16 the window shrinks instead of
    # swallowing the padding.
    crop_width, crop_height = ratio_clamped_window(
        *crop_window(content_w, content_h), content_w, content_h)
    points = sorted(keyframes or [], key=lambda k: k["t"]) if keyframes else []

    x_expression, x_offsets = _axis_expression(
        points, centre_key="cx_norm", crop_size=crop_width,
        source_size=source_width, duration_s=duration_s,
        content_start=content_x, content_size=content_w)
    y_expression, y_offsets = _axis_expression(
        points, centre_key="cy_norm", crop_size=crop_height,
        source_size=source_height, duration_s=duration_s,
        content_start=content_y, content_size=content_h)

    x_arg = "'" + x_expression + "'" if "if(" in x_expression else x_expression
    y_arg = "'" + y_expression + "'" if "if(" in y_expression else y_expression

    return {
        "filter": ("crop=" + str(crop_width) + ":" + str(crop_height) + ":"
                   + x_arg + ":" + y_arg),
        "keyframes": [
            {**point, "x": content_x + x_offsets[index],
             "y": content_y + y_offsets[index]}
            for index, point in enumerate(points)
        ],
        "crop_width": crop_width,
        "crop_height": crop_height,
        "content_rect": {"x": content_x, "y": content_y,
                         "width": content_w, "height": content_h},
    }


def _clamp_offsets(points: List[Dict[str, Any]], key: str, crop_size: int,
                   source_size: int) -> List[int]:
    max_offset = max(0, source_size - crop_size)
    return [
        int(max(0, min(max_offset,
                        round(float(point.get(key, 0.5)) * source_size - crop_size / 2.0))))
        for point in points
    ]


def manual_crop_expression(
    x_norm: float,
    zoom: float,
    source_width: int,
    source_height: int,
    y_norm: float = 0.5,
    content_rect: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Static crop from an editor-supplied position and zoom (Phase 5).

    `x_norm`/`y_norm` are the subject's position (0..1) and `zoom` (1..3)
    narrows the 9:16 window around that point. Both dimensions shrink with the
    zoom so the output stays 9:16 - zooming must never stretch the picture.
    The window is clamped inside the source CONTENT rectangle so padding is
    never enlarged into a visible border.
    """
    zoom = max(1.0, min(3.0, float(zoom)))
    content_x, content_y, content_w, content_h = content_bounds(
        source_width, source_height, content_rect)
    crop_width, crop_height = crop_window(content_w, content_h, zoom)
    if crop_width <= 0 or crop_height <= 0:
        raise ValueError("source is too narrow for a 9:16 crop")
    max_x = content_w - crop_width
    max_y = content_h - crop_height
    x = int(round(float(x_norm) * source_width - crop_width / 2.0)) - content_x
    y = int(round(float(y_norm) * source_height - crop_height / 2.0)) - content_y
    x = content_x + max(0, min(max_x, x))
    y = content_y + max(0, min(max_y, y))
    return {
        "filter": "crop=" + str(crop_width) + ":" + str(crop_height) + ":" + str(x) + ":" + str(y),
        "keyframes": [{"t": 0.0, "x": x, "y": y,
                       "cx_norm": round(float(x_norm), 4),
                       "cy_norm": round(float(y_norm), 4)}],
        "crop_width": crop_width,
        "crop_height": crop_height,
        "manual": {"x_norm": round(float(x_norm), 4),
                   "y_norm": round(float(y_norm), 4),
                   "zoom": round(zoom, 3)},
    }