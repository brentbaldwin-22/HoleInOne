"""AI-powered golf analysis. Step 2: find the address frame.

Camera is always behind the golfer; golfer hits toward a target away
from the camera. This module's only job (for now) is to identify the
single frame closest to ADDRESS — the golfer standing over the ball,
club at rest behind/next to the ball, just before takeaway begins.

Future steps will layer in ball-at-rest detection, impact frame, ball
tracking, and the dashed-overlay render — each verified before moving
on. The classical CV tracer in services/tracer.py is independent of
this module.
"""
from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import tracer_style

log = logging.getLogger("golfreelz.ai_tracer")

try:
    import cv2  # type: ignore
    HAS_CV = True
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore
    HAS_CV = False

try:
    import numpy as np  # type: ignore
    HAS_NP = True
except Exception:  # pragma: no cover
    np = None  # type: ignore
    HAS_NP = False

try:
    from anthropic import Anthropic  # type: ignore
    HAS_ANTHROPIC = True
except Exception:  # pragma: no cover
    Anthropic = None  # type: ignore
    HAS_ANTHROPIC = False


# Per the claude-api skill default. Override via env (TRACER_AI_MODEL)
# if a cheaper or different vision model is preferred — e.g. set to
# claude-haiku-4-5 for a ~5x cost reduction on this kind of routine
# vision task.
MODEL = os.environ.get("TRACER_AI_MODEL", "claude-opus-4-7")

# Number of frames sampled across the clip and sent to Claude in one
# multi-image API call. 12 gives Claude a clear timeline view of the
# whole swing while keeping per-request token usage bounded; with
# typical clips of 3-10 seconds that's ~one sample every 250-800 ms,
# dense enough to catch address even if it's brief.
N_FRAMES = 12

# Per-frame width sent to Claude for general use (impact/address pass).
# Anthropic auto-resizes images above ~1568 px on the long edge anyway;
# 640 px gives Claude clear visibility of the golfer's stance and club
# position without bloating payload.
FRAME_W = 640

# Per-frame width sent for the dedicated handedness call. Higher than
# FRAME_W because handedness reads off a very specific feature — the
# club shaft, which is just a few pixels wide. Extra resolution makes
# the shaft direction much easier for Claude to call.
HANDEDNESS_FRAME_W = 1024

# Impact-finder parameters. After address we sample N_IMPACT_CANDIDATES
# frames evenly across IMPACT_WINDOW_SECONDS of clip time. 2.0 s covers
# takeaway → top → downswing → impact for a normal-tempo swing across
# the typical frame rates (30 / 60 / 120 fps). The address frame is
# sent alongside as a REFERENCE, and each candidate has the ball's
# starting position drawn on it as a blue circle so Claude can pick
# the frame whose club shaft is closest to pointing at that circle.
N_IMPACT_CANDIDATES = 12
IMPACT_WINDOW_SECONDS = 2.0

HANDEDNESS_FROM_ADDRESS_PROMPT = (
    "You are looking at a single still frame of a golfer at ADDRESS — "
    "set up over the ball, just before takeaway. The camera is "
    "positioned BEHIND the target line, and the golfer is hitting "
    "AWAY from the camera (target is down the image, beyond the "
    "golfer).\n\n"
    "Your job: locate the golfer's HANDS and the GOLF BALL on the "
    "ground, then determine whether the golfer is RIGHT-handed or "
    "LEFT-handed from the shaft direction between them.\n\n"
    "Reason in this exact order — do NOT skip steps:\n"
    "Step 1. Locate the golfer's HANDS gripping the club (the upper "
    "end of the shaft). Note their approximate (x, y) pixel "
    "coordinates in the image. (Image dimensions are given in the "
    "user message; x=0 is left, y=0 is top.)\n"
    "Step 2. Locate the GOLF BALL on the ground. The ball is whatever "
    "the club shaft is pointing toward — at address the clubhead "
    "rests right against the ball, so the ball is at (or within a "
    "few pixels of) the lower end of the shaft. Report the ball's "
    "approximate (x, y) pixel coordinates. (If the clubhead obscures "
    "the ball, just use the clubhead position; that's the ball "
    "location for our purposes.)\n"
    "Step 3. Compare: ball_x vs hands_x.\n"
    "  - If ball_x < hands_x (ball is to the LEFT of the hands in "
    "the image), the shaft points down-and-LEFT, and the golfer is "
    "LEFT-handed.\n"
    "  - If ball_x > hands_x (ball is to the RIGHT of the hands in "
    "the image), the shaft points down-and-RIGHT, and the golfer is "
    "RIGHT-handed.\n"
    "This rule holds because the camera sits behind the target line. "
    "A right-handed golfer's ball rests in front of his lead (left) "
    "foot on his target side; from a behind-the-line camera that "
    "target side appears on the image-RIGHT, so the ball is RIGHT of "
    "the hands and the shaft points down-and-right. Left-handed is "
    "the mirror.\n\n"
    "Apply the comparison literally. Do NOT second-guess it with "
    "ball-position reasoning or assumptions about typical setups. "
    "The ball_x-vs-hands_x comparison IS the answer.\n\n"
    "Reply with ONE JSON object and nothing else:\n"
    "{\n"
    '  "hands_x": <int approximate pixel x of the hands>,\n'
    '  "hands_y": <int approximate pixel y of the hands>,\n'
    '  "ball_x": <int approximate pixel x of the ball on the ground>,\n'
    '  "ball_y": <int approximate pixel y of the ball on the ground>,\n'
    '  "shaft_direction": "down_left" | "down_right" | "vertical",\n'
    '  "handedness": "right" | "left" | "unknown",\n'
    '  "confidence": "high" | "medium" | "low",\n'
    '  "notes": "<≤25 word description of the two landmarks and the resulting shaft direction>"\n'
    "}\n"
    "Use 'unknown' only if the hands or ball are genuinely not "
    "visible enough to estimate their pixel coordinates."
)


ADDRESS_SYSTEM_PROMPT = (
    "You are analyzing still frames from a golf swing video. The camera "
    "is positioned BEHIND the golfer; the golfer hits toward a target "
    "that is away from the camera (down the page). Frames are presented "
    "in chronological order with their frame numbers shown in a text "
    "block immediately before each image.\n\n"
    "Your job: pick the SINGLE frame that best shows the golfer at "
    "ADDRESS — the moment he is set up over the ball, club resting "
    "behind or next to the ball, just before he starts his takeaway "
    "(backswing). Cues for address:\n"
    "- Golfer is stationary, feet planted, bent at the hips over the ball.\n"
    "- Club is at the ball or just behind it (NOT raised, NOT mid-swing).\n"
    "- Hands are at waist or thigh level, not lifted.\n"
    "- The shoulders / hips have not yet rotated for the swing.\n\n"
    "Do NOT pick:\n"
    "- A frame where the club is already moving (any part of backswing, "
    "downswing, impact, or follow-through).\n"
    "- A frame where the golfer is still walking up or hasn't set his "
    "stance yet.\n"
    "- A frame after the ball has been struck.\n\n"
    "If multiple frames look like address (the golfer may waggle the "
    "club or hold the address position for a moment), pick the LAST "
    "one immediately before the club starts moving back.\n\n"
    "Reply with ONE JSON object and nothing else:\n"
    "{\n"
    '  "address_frame": <int — must equal one of the labeled frame numbers>,\n'
    '  "confidence": "high" | "medium" | "low",\n'
    '  "notes": "<≤25 word reasoning citing why this frame over the others>"\n'
    "}\n"
    "Never invent a frame number; pick from the labels you were shown."
)


REFINE_IMPACT_FRAME_W = 768

# Ball-tracking pass parameters. After impact we step through every
# frame and ask Claude to locate the ball, until it leaves the view.
# Each frame is sent at BALL_TRACK_FRAME_W wide; 1568 is Anthropic's
# vision tile threshold — above that, images get internally resized
# without benefit, so we sit right at the sweet spot. Parallel calls
# keep wall time manageable across the typical 30-60 frame flight.
# Width we send the ROI crop at on the per-frame ball-track call.
# 1568 is Anthropic's vision-tile threshold — above that, images get
# internally resampled down to ~1568 anyway, so we were paying full
# vision-token tariff for upload but Claude saw the same pixels. Sit
# at the threshold to keep ball footprint maxed out without paying
# for resampled-away resolution.
BALL_TRACK_FRAME_W = 1568

# Adaptive contrast enhancement (CLAHE on the L channel of LAB) is
# applied to the cropped frame BEFORE it's JPEG-encoded for the API
# whenever the crop's grayscale standard deviation is below
# CLAHE_CONTRAST_THRESHOLD. This rescues ball detection on overcast
# / flat-lit clips where the white ball sits at near-equal luminance
# to the grey sky. Skipped on high-contrast scenes (bright day with
# blue sky) where boosting contrast would just amplify false-positive
# whites like clouds and flags.
CLAHE_CONTRAST_THRESHOLD = 45.0
CLAHE_CLIP_LIMIT = 2.0
CLAHE_TILE_SIZE = 8

# Default frame budget by source fps:
#   <50 fps : 20 consecutive frames (~0.4-0.7 s of flight at 30/60 fps)
#   50-100  : 40 consecutive frames (still every-frame, twice the
#             budget to cover the same wall-clock duration)
#   >100    : 40 frames sampled with STRIDE = 5 (every fifth frame,
#             200-frame span). Cost stays at 40 Claude calls; the
#             ball barely moves between consecutive frames at 120 fps
#             so sampling every other frame is wasteful — wider stride
#             covers ~1.7s of flight (vs ~0.7s in the lower buckets)
#             with the same API budget.
BALL_TRACK_MAX_FRAMES = 12
BALL_TRACK_MAX_FRAMES_HIGH_FPS = 40
BALL_TRACK_HIGH_FPS_THRESHOLD = 50.0
BALL_TRACK_VHIGH_FPS_THRESHOLD = 100.0
BALL_TRACK_VHIGH_FPS_STRIDE = 5
# <50 fps: 12 points every THIRD frame → 36-frame span (~1.2s at 30fps).
# Operator call: same 12 AI calls, half again more flight covered — the
# per-frame gaps get filled by the CV chain / fitted curve anyway.
BALL_TRACK_LOW_FPS_STRIDE = 3
BALL_TRACK_CONCURRENCY = 8

# Phase-2 retry sends a crop. Crop size is in NATIVE pixels (how much
# of the source frame around the prediction we hand to Claude); send
# size is the upscaled width we encode to JPEG before sending. The
# upscale turns a ~600 px region into a ~1024 px image — same content,
# more vision tiles, ball appears with ~1.7× more pixels per side.
BALL_TRACK_CROP_NATIVE_SIZE = 600
BALL_TRACK_CROP_SEND_W = 1568

# Phase-3 refinement: for every Phase 1/2 hit, do one more pass with
# a tighter crop centered on the reported position. Catches the
# "in the vicinity of the ball but not on it" failure mode where
# Claude found the right region but the click landed a few pixels
# off the actual speck. Crop is ~2.5× tighter than Phase 2, so the
# ball occupies a much larger share of the upscaled image — easier
# to pinpoint the exact pixel.
BALL_TRACK_REFINE_CROP_NATIVE_SIZE = 250
BALL_TRACK_REFINE_SEND_W = 1568
# Cap how far the refined position can move from the original. A
# big jump usually means Claude latched onto a distractor (cloud
# fragment, range ball on the ground); we'd rather keep the
# slightly-off Phase 1 hit than swap it for a confidently-wrong
# refinement.
BALL_TRACK_REFINE_MAX_DELTA_PX = 80
# Toggle: disable to skip Phase 3 entirely if API spend matters
# more than per-frame pixel precision.
BALL_TRACK_REFINEMENT_ENABLED = True

BALL_TRACK_REFINE_PROMPT = (
    "You are looking at a tightly zoomed crop of a single frame from "
    "a golf swing video. An earlier pass located what appears to be "
    "the airborne golf ball within this region. Your job: find the "
    "EXACT pixel position of the ball. The earlier identification "
    "may have been a few pixels off — your job is to refine it.\n\n"
    "Cues:\n"
    "- A small bright white spot OR (against bright sky) a small "
    "darker silhouette.\n"
    "- 5-15 pixels across after the crop's upscale.\n"
    "- May have slight motion blur in the direction of flight.\n"
    "- The ball is usually near the center of this crop (the earlier "
    "pass identified it from this region) but may not be exactly "
    "centered.\n\n"
    "If you can clearly see the airborne ball, return its exact "
    "(x, y) pixel coordinates in THIS image's coordinate system "
    "(top-left = 0,0). If you cannot find a ball in this crop, set "
    "found=false.\n\n"
    "Reply with ONE JSON object only:\n"
    "{\n"
    '  "found": true | false,\n'
    '  "x": <int>,\n'
    '  "y": <int>,\n'
    '  "confidence": "high" | "medium" | "low",\n'
    '  "notes": "<≤15 word description>"\n'
    "}"
)


BALL_TRACK_PROMPT = (
    "You are looking at a single still frame from a golf swing video. "
    "The ball was struck a fraction of a second ago and is now in "
    "flight, travelling AWAY from the camera and arcing upward toward "
    "the target.\n\n"
    "Your only job: locate the airborne golf BALL in this frame.\n\n"
    "Cues:\n"
    "- A small bright white spot (3-15 pixels across) or a short "
    "motion-blur streak in the direction of motion.\n"
    "- Against grass: white-on-green. Against sky: bright speck OR "
    "(overcast) a small darker silhouette.\n"
    "- The ball is rising as it flies, so it usually sits in the "
    "upper portion of the frame above the tee.\n"
    "- DO NOT confuse with: shoes, belt, hands, club head, range "
    "balls on the ground at the tee, leaves, flags, course markers, "
    "or clouds.\n\n"
    "If you cannot clearly see the airborne ball in this frame (it "
    "has left the frame, gone behind something, or is too small to "
    "pick out reliably), set found=false.\n\n"
    "Reply with ONE JSON object only:\n"
    "{\n"
    '  "found": true | false,\n'
    '  "x": <int pixel x, or null>,\n'
    '  "y": <int pixel y, or null>,\n'
    '  "confidence": "high" | "medium" | "low",\n'
    '  "notes": "<≤15 word description>"\n'
    "}"
)


REFINE_IMPACT_SYSTEM_PROMPT = (
    "You are looking at a tight cluster of candidate frames near the "
    "moment of IMPACT in a golf swing. The camera is behind the target "
    "line; the golfer is hitting AWAY from the camera. Frames are in "
    "chronological order, each preceded by a 'Frame N:' text block.\n\n"
    "Every candidate has a BLUE CIRCLE drawn on it at the ball's "
    "STARTING POSITION — the same pixel on every frame, so you can "
    "directly compare each candidate's clubhead to the circle.\n\n"
    "Two things to do in your reply:\n"
    "  1. Pick the SINGLE candidate whose CLUB SHAFT is closest to "
    "pointing at the blue circle — i.e., the clubhead is back at the "
    "ball (the bottom end of the shaft is on or right at the circle).\n"
    "  2. For that picked frame ONLY, report the (x, y) pixel "
    "coordinates of the golfer's HANDS (upper end of the shaft) and "
    "the CLUBHEAD (lower end of the shaft).\n\n"
    "Earlier candidates typically still have the clubhead above the "
    "ball (descending). Later candidates have the clubhead past the "
    "ball (follow-through). The winner is the transition point — "
    "clubhead on or nearest the circle. If two look equally close, "
    "pick the EARLIER one (true impact is the last pre-ball-leaving "
    "frame).\n\n"
    "Reply with ONE JSON object and nothing else:\n"
    "{\n"
    '  "impact_frame": <int — must equal one of the labeled candidate frame numbers>,\n'
    '  "hands_x": <int pixel x of the hands on the picked frame>,\n'
    '  "hands_y": <int pixel y of the hands on the picked frame>,\n'
    '  "clubhead_x": <int pixel x of the clubhead on the picked frame>,\n'
    '  "clubhead_y": <int pixel y of the clubhead on the picked frame>,\n'
    '  "confidence": "high" | "medium" | "low",\n'
    '  "notes": "<≤25 word reasoning about clubhead position relative to the blue circle>"\n'
    "}\n"
    "All (x, y) coordinates are in the IMAGE coordinate system of the "
    "frame you were shown (image dimensions are stated in the user "
    "message). Never invent a frame number; pick from the candidates "
    "shown."
)


IMPACT_SYSTEM_PROMPT = (
    "You are analyzing frames from a golf swing video. The camera is "
    "behind the target line and the golfer is hitting AWAY from the "
    "camera.\n\n"
    "The first image is a REFERENCE showing the golfer at ADDRESS, "
    "set up over the ball, just before takeaway. After the reference "
    "you will see a series of candidate frames from AFTER address, in "
    "chronological order, each preceded by a 'Frame N:' text block.\n\n"
    "Every candidate frame (and the reference) also has a BLUE CIRCLE "
    "drawn on it marking the ball's STARTING POSITION — the exact "
    "pixel where the ball was sitting at address. The blue circle is "
    "in the same image location on every frame, so you can directly "
    "compare each candidate's clubhead to the circle.\n\n"
    "Your job: pick the SINGLE candidate frame closest to IMPACT — "
    "the moment the clubhead has returned to the ball after the "
    "backswing and is just about to or just making contact.\n\n"
    "The swing progression is:\n"
    "  address (reference) → takeaway (club moves back) → top of "
    "backswing (club raised behind/above golfer) → downswing (club "
    "swinging back toward ball) → IMPACT → follow-through.\n\n"
    "IMPACT cues:\n"
    "- The clubhead is back AT the blue circle (or as close to it as "
    "any candidate shows).\n"
    "- The club shaft runs from the hands DOWN to the blue circle, "
    "roughly vertical or just past vertical — NOT raised behind the "
    "golfer, NOT high in the downswing.\n"
    "- The golfer's arms are extended down toward the ball; hips have "
    "rotated through.\n"
    "- The ball is either still visible at the blue circle or JUST "
    "struck (small motion blur near the circle).\n\n"
    "Do NOT pick:\n"
    "- A backswing frame (club raised behind/above the golfer).\n"
    "- An early downswing frame (club still high, clubhead well above "
    "the blue circle).\n"
    "- A post-impact frame where the ball is clearly gone and the "
    "clubhead has swung well past the blue circle.\n"
    "- A follow-through frame (club continuing across the golfer's "
    "body, clubhead nowhere near the circle).\n\n"
    "If the actual impact moment falls BETWEEN two candidates (the "
    "earlier one is mid-downswing and the next is already follow-"
    "through), pick the EARLIER of the two — true impact is the last "
    "pre-ball-leaving frame.\n\n"
    "Reply with ONE JSON object and nothing else:\n"
    "{\n"
    '  "impact_frame": <int — must equal one of the labeled candidate frame numbers>,\n'
    '  "confidence": "high" | "medium" | "low",\n'
    '  "notes": "<≤25 word reasoning citing where the clubhead is relative to the blue circle>"\n'
    "}\n"
    "Never invent a frame number; pick from the candidates shown."
)


def have_ai_tracer() -> bool:
    """True when the AI module can actually run end-to-end."""
    return HAS_CV and HAS_ANTHROPIC and bool(os.environ.get("ANTHROPIC_API_KEY"))


# The Anthropic SDK retries on 5xx by default but only twice, which
# isn't enough when the API is genuinely overloaded (HTTP 529). Six
# retries with the SDK's exponential backoff covers ~30 s of wait
# time, which rides out most transient overload spikes without making
# the pipeline feel hung.
ANTHROPIC_MAX_RETRIES = 6

# Models the per-run override is allowed to pick from. Lets the
# operator A/B Opus vs Haiku on the same clip without restarting the
# backend; anything outside this set falls back to the env-driven
# MODEL default.
SUPPORTED_MODELS = {"claude-opus-4-7", "claude-haiku-4-5"}


def _anthropic_client():
    """Construct an Anthropic client with our retry policy. Returns None
    if the SDK isn't installed (caller is expected to check have_ai_tracer
    first; this is a defensive fallback)."""
    if not HAS_ANTHROPIC:
        return None
    return Anthropic(max_retries=ANTHROPIC_MAX_RETRIES)


def _resolve_model(model_override: str | None = None) -> str:
    """Return the model id to use for an AI call. A non-empty
    `model_override` wins; anything not in SUPPORTED_MODELS is rejected
    so a typo doesn't silently route to the wrong endpoint. Falls back
    to the module-level MODEL default."""
    if model_override:
        if model_override in SUPPORTED_MODELS:
            return model_override
        log.warning(
            "ai_tracer: ignoring unsupported model_override %r; using %s",
            model_override, MODEL,
        )
    return MODEL


def _resolve_frame_picker_model(model_override: str | None = None) -> str:
    """Routes back to _resolve_model so the four frame-picker tasks run
    on whatever the operator picked (Opus by default). We tried Haiku
    here for cost — accuracy regressed too much in practice, so reverted.
    Kept the helper in place in case we want per-task model routing
    later (e.g. send handedness to Haiku but keep address on Opus)."""
    return _resolve_model(model_override)


def _maybe_apply_clahe(frame):
    """Run CLAHE on the frame's luma channel when the image looks low-
    contrast (overcast / flat lighting). Returns a (possibly enhanced)
    BGR ndarray and a boolean indicating whether the enhancement
    actually fired. Cheap when skipped (~1 ms for the std check) and
    cheap when applied (~5-10 ms for typical 1080p crops)."""
    if not HAS_CV or frame is None or frame.size == 0:
        return frame, False
    try:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    except Exception:
        return frame, False
    if HAS_NP:
        try:
            std_dev = float(np.std(gray))
        except Exception:
            std_dev = float(gray.std()) if hasattr(gray, "std") else 100.0
    else:
        std_dev = 100.0
    if std_dev >= CLAHE_CONTRAST_THRESHOLD:
        return frame, False
    try:
        lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)
        l_chan, a_chan, b_chan = cv2.split(lab)
        clahe = cv2.createCLAHE(
            clipLimit=CLAHE_CLIP_LIMIT,
            tileGridSize=(CLAHE_TILE_SIZE, CLAHE_TILE_SIZE),
        )
        l_eq = clahe.apply(l_chan)
        merged = cv2.merge((l_eq, a_chan, b_chan))
        enhanced = cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
        return enhanced, True
    except Exception:
        return frame, False


def _enhance_for_vision(img):
    """Prep a crop for a ball-finding vision call in poor light:
    CLAHE when the image is low-CONTRAST (overcast/flat, via
    _maybe_apply_clahe's std gate) plus a gamma lift when it's low-
    BRIGHTNESS (deep shadow, dusk) so a gray shadowed ball separates
    from the ground instead of vanishing into it. Well-lit crops pass
    through untouched. Never raises."""
    if not HAS_CV or img is None or getattr(img, "size", 0) == 0:
        return img
    try:
        out, _ = _maybe_apply_clahe(img)
        gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
        mean = float(gray.mean())
        if mean < 100.0 and HAS_NP:
            # Darker crop -> stronger lift. Gamma < 1 brightens
            # midtones/shadows without clipping highlights the way a
            # flat brightness add would.
            gamma = 0.6 if mean < 55.0 else (0.7 if mean < 80.0 else 0.8)
            lut = np.clip(
                ((np.arange(256) / 255.0) ** gamma) * 255.0, 0, 255,
            ).astype("uint8")
            out = cv2.LUT(out, lut)
        return out
    except Exception:  # noqa: BLE001
        return img


_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> dict | None:
    if not text:
        return None
    m = _JSON_OBJECT_RE.search(text)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    # Balanced-brace fallback: the greedy regex fails when prose or a
    # second brace follows the object (or the object is embedded in
    # text). Walk from each opening brace and take the first balanced,
    # parseable object.
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


def _sample_frame_indices(total_frames: int, n_samples: int) -> list[int]:
    """Pick n_samples evenly-spaced indices, avoiding the very first
    and last few frames where the golfer may not be in shot."""
    if total_frames <= 1:
        return [0]
    pad = max(1, total_frames // 20)
    lo = pad
    hi = max(pad + 1, total_frames - pad - 1)
    if hi <= lo:
        lo, hi = 0, total_frames - 1
    if n_samples <= 1:
        return [(lo + hi) // 2]
    step = (hi - lo) / float(n_samples - 1)
    out: list[int] = []
    for i in range(n_samples):
        idx = int(round(lo + i * step))
        idx = max(0, min(total_frames - 1, idx))
        if idx not in out:
            out.append(idx)
    return out


def _grab_frame(input_path: Path, frame_idx: int):
    """Return the raw BGR ndarray for one frame, or None on failure."""
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        return None
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_idx))
        ok, frame = cap.read()
        return frame if ok else None
    finally:
        cap.release()


def _grab_frames_jpegs(
    input_path: Path, indices: list[int], frame_w: int = FRAME_W,
) -> list[tuple[int, bytes]]:
    """Return (frame_idx, jpeg_bytes) for each requested index, resized
    to frame_w wide. Failed reads are skipped silently."""
    out: list[tuple[int, bytes]] = []
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        return out
    try:
        for idx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            h, w = frame.shape[:2]
            if w > frame_w:
                scale = frame_w / float(w)
                frame = cv2.resize(
                    frame, (frame_w, int(round(h * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
            if ok:
                out.append((idx, bytes(buf)))
    finally:
        cap.release()
    return out


def annotate_address_with_shaft(
    input_path: Path, address_frame_idx: int,
    handedness_info: dict, output_image_path: Path,
) -> bool:
    """Draw the shaft line + landmark dots Claude identified onto the
    native-resolution address frame and write it to output_image_path.
    Coordinates from `handedness_info` are in the SENT image space
    (typically HANDEDNESS_FRAME_W wide) and are scaled to native here.

    Returns True if a file was written, False otherwise (missing
    coordinates, frame extraction failure, encode failure).
    """
    if not HAS_CV:
        return False
    hx, hy = handedness_info.get("hands_x"), handedness_info.get("hands_y")
    bx, by = handedness_info.get("ball_x"), handedness_info.get("ball_y")
    sent_w = handedness_info.get("image_width") or 0
    sent_h = handedness_info.get("image_height") or 0
    if None in (hx, hy, bx, by) or sent_w <= 0 or sent_h <= 0:
        return False

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        return False
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(address_frame_idx))
        ok, frame = cap.read()
    finally:
        cap.release()
    if not ok or frame is None:
        return False

    nh, nw = frame.shape[:2]
    sx = nw / float(sent_w)
    sy = nh / float(sent_h)
    p_hands = (int(round(hx * sx)), int(round(hy * sy)))
    p_ball = (int(round(bx * sx)), int(round(by * sy)))

    # Halo behind the shaft for legibility on busy backgrounds.
    cv2.line(frame, p_hands, p_ball, (0, 0, 0), 8, cv2.LINE_AA)
    cv2.line(frame, p_hands, p_ball, (0, 230, 255), 4, cv2.LINE_AA)
    # Landmark dots.
    cv2.circle(frame, p_hands, 12, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.circle(frame, p_hands, 9, (0, 230, 255), -1, cv2.LINE_AA)
    cv2.circle(frame, p_ball, 12, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.circle(frame, p_ball, 9, (255, 80, 80), -1, cv2.LINE_AA)
    # Short text labels.
    cv2.putText(
        frame, "hands", (p_hands[0] + 14, p_hands[1] - 6),
        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA,
    )
    cv2.putText(
        frame, "hands", (p_hands[0] + 14, p_hands[1] - 6),
        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 230, 255), 1, cv2.LINE_AA,
    )
    cv2.putText(
        frame, "ball start", (p_ball[0] + 14, p_ball[1] + 18),
        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA,
    )
    cv2.putText(
        frame, "ball start", (p_ball[0] + 14, p_ball[1] + 18),
        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 80, 80), 1, cv2.LINE_AA,
    )
    ok = cv2.imwrite(
        str(output_image_path), frame,
        [int(cv2.IMWRITE_JPEG_QUALITY), 90],
    )
    return bool(ok)


def find_ball_at_address_cv(
    input_path: Path,
    address_frame_idx: int,
    target_w: int = 1024,
) -> dict:
    """Classical-CV ball-at-address detector. Cheap replacement for
    the handedness Claude call when all we need is the ball-at-rest
    pixel coords as a ball-tracking seed.

    Samples a handful of frames near address_frame_idx, runs tophat
    morphology + circularity filtering on each to find small bright
    blobs, and votes across frames so only a stationary white object
    (the ball) survives — scattered range balls in the foreground or
    a white tee marker that happens to look round don't get reinforced
    across frames the way the actual ball does.

    Returns a dict with the same fields detect_handedness_at_address
    fills for downstream consumers (ball_x/y, image_width/height) so
    the rest of the pipeline can treat the two interchangeably.
    handedness is left as 'unknown' since downstream no longer uses it.
    """
    info: dict = {
        "ok": False,
        "error": None,
        "handedness": "unknown",
        "confidence": None,
        "notes": None,
        "hands_x": None,
        "hands_y": None,
        "ball_x": None,
        "ball_y": None,
        "shaft_direction": None,
        "image_width": None,
        "image_height": None,
        "n_votes": 0,
        "method": "classical_cv",
        "model": None,
    }
    if not HAS_CV or not HAS_NP:
        info["error"] = "opencv or numpy not installed"
        return info

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        info["error"] = "could not open video"
        return info
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        # Sample five frames centered on the address frame. Address is
        # held for ~1 s before takeaway, so anything within +-15 frames
        # at 30 fps should still be the golfer over the ball.
        offsets = (-15, -8, 0, 8, 15)
        candidate_indices: list[int] = []
        for off in offsets:
            idx = max(0, min(total - 1, int(address_frame_idx) + off))
            if idx not in candidate_indices:
                candidate_indices.append(idx)

        per_frame_dets: list[tuple[int, int]] = []
        sent_w = 0
        sent_h = 0
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
        for idx in candidate_indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            h, w = frame.shape[:2]
            if w > target_w:
                scale = target_w / float(w)
                frame = cv2.resize(
                    frame, (target_w, int(round(h * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            sent_h, sent_w = frame.shape[:2]
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)
            _, mask = cv2.threshold(tophat, 50, 255, cv2.THRESH_BINARY)
            contours, _ = cv2.findContours(
                mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            for c in contours:
                area = float(cv2.contourArea(c))
                if area < 3.0 or area > 200.0:
                    continue
                peri = float(cv2.arcLength(c, True))
                if peri <= 0:
                    continue
                circ = 4.0 * math.pi * area / (peri * peri)
                if circ < 0.5:
                    continue
                (cx, cy), _r = cv2.minEnclosingCircle(c)
                # Ball sits on the ground — anything above ~40 % of the
                # frame is probably sky / golfer's torso, drop it.
                if cy < sent_h * 0.40:
                    continue
                per_frame_dets.append((int(round(cx)), int(round(cy))))
    finally:
        cap.release()

    info["image_width"] = sent_w
    info["image_height"] = sent_h
    if sent_w == 0:
        info["error"] = "could not extract any frames"
        return info
    if not per_frame_dets:
        info["error"] = "no ball-shaped blobs detected near address frame"
        return info

    # Cluster nearby detections — same ball appearing across multiple
    # frames must land within a few pixels of itself.
    clusters: list[list[int | float]] = []  # [count, sum_x, sum_y]
    CLUSTER_RADIUS_PX = 10
    for x, y in per_frame_dets:
        merged = False
        for c in clusters:
            ax = c[1] / c[0]
            ay = c[2] / c[0]
            if abs(x - ax) <= CLUSTER_RADIUS_PX and abs(y - ay) <= CLUSTER_RADIUS_PX:
                c[0] += 1
                c[1] += x
                c[2] += y
                merged = True
                break
        if not merged:
            clusters.append([1, float(x), float(y)])

    clusters.sort(key=lambda c: -c[0])
    best = clusters[0]
    votes = int(best[0])
    if votes < 2:
        info["error"] = (
            f"no ball candidate confirmed across nearby frames "
            f"(best cluster had {votes} vote, need >= 2)"
        )
        return info

    ball_x = int(round(best[1] / votes))
    ball_y = int(round(best[2] / votes))
    info["ok"] = True
    info["ball_x"] = ball_x
    info["ball_y"] = ball_y
    info["n_votes"] = votes
    info["confidence"] = "high" if votes >= 4 else ("medium" if votes >= 3 else "low")
    info["notes"] = (
        f"classical-CV tophat vote: ball at ({ball_x}, {ball_y}) in "
        f"{sent_w}x{sent_h} image, {votes}/{len(candidate_indices)} "
        f"sampled frames agreed"
    )
    log.info(
        "ai_tracer: find_ball_at_address_cv — addr=%d ball=(%d,%d) votes=%d/%d "
        "in %dx%d (no Claude call)",
        address_frame_idx, ball_x, ball_y, votes, len(candidate_indices),
        sent_w, sent_h,
    )
    return info


def _ball_present_near(
    input_path: Path,
    frame_idx: int,
    x: int,
    y: int,
    target_w: int = 1024,
    radius_px: int = 16,
) -> bool | None:
    """Is there a small bright ball-like blob within `radius_px` of
    (x, y) in the frame at `frame_idx`? Coords are in a target_w-wide
    normalised image — the same space find_ball_at_address_cv returns.
    Uses the identical tophat + circularity test so 'is the ball still
    here' is judged exactly like 'where is the ball'. Returns True /
    False, or None if the frame can't be read."""
    if not HAS_CV or not HAS_NP:
        return None
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        return None
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        idx = max(0, min(total - 1, int(frame_idx)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        h, w = frame.shape[:2]
        if w > target_w:
            scale = target_w / float(w)
            frame = cv2.resize(
                frame, (target_w, int(round(h * scale))),
                interpolation=cv2.INTER_AREA,
            )
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
        tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)
        _, mask = cv2.threshold(tophat, 50, 255, cv2.THRESH_BINARY)
        contours, _ = cv2.findContours(
            mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        r2 = float(radius_px * radius_px)
        for c in contours:
            area = float(cv2.contourArea(c))
            if area < 3.0 or area > 200.0:
                continue
            peri = float(cv2.arcLength(c, True))
            if peri <= 0:
                continue
            if (4.0 * math.pi * area / (peri * peri)) < 0.5:
                continue
            (cx, cy), _r = cv2.minEnclosingCircle(c)
            if (cx - x) ** 2 + (cy - y) ** 2 <= r2:
                return True
        return False
    finally:
        cap.release()


def ball_departed_for_swing(
    input_path: Path,
    peak_time_sec: float,
    fps: float,
    before_offset_sec: float = 1.5,
    after_offsets_sec: tuple[float, ...] = (1.8, 3.0),
    search_radius_px: int = 16,
    debug: dict | None = None,
) -> str:
    """Classify a candidate swing by what the ball did — this separates a
    real golf shot from a practice swing or non-golf motion, with no
    audio.

    Locates the ball at address (~before_offset_sec before the swing),
    then checks whether a ball-like blob is still at that exact spot a
    couple of seconds later. Returns one of:
      "departed"  — a ball was on the tee and is gone after → REAL shot
      "present"   — a ball is still on the tee after        → practice swing
      "no_ball"   — no ball found at address                → not a golf shot
                    (random motion, someone walking through frame, indoors)
      "uncertain" — a ball WAS found but the after-frame couldn't be read
                    → treat as a likely shot (don't drop on a glitch)
    """
    if not HAS_CV or not HAS_NP or not fps or fps <= 0:
        return "uncertain"
    addr_idx = max(0, int(round((peak_time_sec - before_offset_sec) * fps)))
    ball = find_ball_at_address_cv(input_path, addr_idx)
    if not ball.get("ok"):
        if debug is not None:
            debug.setdefault("ball_filter", []).append(
                {"peak_sec": round(peak_time_sec, 2), "result": "no_ball"}
            )
        return "no_ball"

    bx, by = int(ball["ball_x"]), int(ball["ball_y"])
    present_after = False
    checked = 0
    for off in after_offsets_sec:
        aidx = int(round((peak_time_sec + off) * fps))
        res = _ball_present_near(
            input_path, aidx, bx, by, radius_px=search_radius_px
        )
        if res is None:
            continue
        checked += 1
        if res:
            present_after = True
            break

    if checked == 0:
        if debug is not None:
            debug.setdefault("ball_filter", []).append(
                {"peak_sec": round(peak_time_sec, 2),
                 "ball_xy": [bx, by], "result": "uncertain"}
            )
        return "uncertain"

    result = "present" if present_after else "departed"
    if debug is not None:
        debug.setdefault("ball_filter", []).append({
            "peak_sec": round(peak_time_sec, 2),
            "ball_xy": [bx, by],
            "present_after": present_after,
            "result": result,
        })
    return result


# Keep a swing as a real shot only when the ball was confirmed to leave
# the tee — or a ball was present but the after-check glitched. "present"
# (practice swing, ball stayed) and "no_ball" (no golf ball at all) are
# dropped, so only actual golf shots reach Production.
_BALL_KEEP_RESULTS = {"departed", "uncertain"}


def filter_swings_by_ball_departure(
    input_path: Path,
    swings: list[dict],
    fps: float,
    debug: dict | None = None,
    keep_all: bool = False,
    drop_garbage: bool = False,
) -> list[dict]:
    """Classify each candidate swing by what the ball did and tag it with a
    `ball_verdict` ("departed" / "present" / "no_ball" / "uncertain").

    Every swing is tagged regardless, so the verdict is always available
    downstream (stored on the produced clip's diagnostics). What differs is
    whether non-shots are DROPPED:

    - `keep_all=False` (strict, the eventual production default): keep only
      real golf shots — a ball was on the tee and left it. Drops practice
      swings (ball stayed) and any motion with no ball at all. The risk: if
      the tee camera can't clearly see the ball (poor placement, occlusion),
      a legitimate shot is silently dropped.

    - `keep_all=True` (permissive, for course testing): keep every detected
      swing but still tag the verdict. Nothing is silently lost — we produce
      everything, see what the ball check thought of each, then tune the
      thresholds and flip back to strict once it's trustworthy.

    - `drop_garbage=True` (only meaningful with keep_all): a middle ground
      that weeds out CLEAR non-golf — a motion burst with no ball ever on the
      tee ("no_ball": someone walking through frame, indoor/kitchen motion) —
      while still keeping practice swings ("present") and shots the camera
      couldn't quite see the ball for ("uncertain"). This removes the
      "garbage" clips without reintroducing the strict-mode risk of dropping a
      real shot on a ball-not-visible glitch."""
    if not swings:
        return swings
    kept: list[dict] = []
    dropped = 0
    garbage = 0
    for sw in swings:
        peak = float(sw.get("peak_time_sec") or sw.get("start_sec") or 0.0)
        result = ball_departed_for_swing(input_path, peak, fps, debug=debug)
        # Tag every swing with the ball check's verdict so it rides along
        # to the produced clip's diagnostics, whether or not we drop it.
        sw["ball_verdict"] = result
        is_shot = result in _BALL_KEEP_RESULTS
        is_garbage = result == "no_ball"
        if keep_all:
            # Permissive: keep everything, EXCEPT clear garbage when the
            # garbage weeder is on (no ball ever = not golf).
            if drop_garbage and is_garbage:
                garbage += 1
                log.info(
                    "ai_tracer: swing@%.1fs dropped as garbage — no ball ever "
                    "on the tee (not golf)", peak,
                )
                continue
            kept.append(sw)
            if not is_shot:
                log.info(
                    "ai_tracer: swing@%.1fs kept (keep_all) — ball verdict=%s",
                    peak, result,
                )
        elif is_shot:
            kept.append(sw)
        else:
            dropped += 1
            log.info(
                "ai_tracer: swing@%.1fs dropped — %s", peak,
                "ball still on tee (practice swing)"
                if result == "present" else "no ball detected (not a shot)",
            )
    log.info(
        "ai_tracer: ball filter — kept %d of %d swings (dropped %d, garbage %d; "
        "keep_all=%s drop_garbage=%s)",
        len(kept), len(swings), dropped, garbage, keep_all, drop_garbage,
    )
    return kept


def detect_handedness_at_address(
    input_path: Path, address_frame_idx: int,
    frame_w: int = HANDEDNESS_FRAME_W,
    model: str | None = None,
    examples: list | None = None,
) -> dict:
    """Single-frame Claude call: given the picked address frame index,
    ask whether the golfer is right- or left-handed. Camera is assumed
    to be behind the golfer (which it always is per the upstream
    assumption).

    Returns::

        {
          "ok": bool,
          "error": str | None,
          "handedness": "right" | "left" | "unknown" | None,
          "confidence": "high" | "medium" | "low" | None,
          "notes": str | None,
          "model": str,
        }

    Never raises.
    """
    model = _resolve_frame_picker_model(model)
    info: dict = {
        "ok": False,
        "error": None,
        "handedness": None,
        "confidence": None,
        "notes": None,
        "hands_x": None,
        "hands_y": None,
        "ball_x": None,
        "ball_y": None,
        "shaft_direction": None,
        "image_width": None,
        "image_height": None,
        "model": model,
        "examples_used": [],
    }
    if not HAS_CV:
        info["error"] = "opencv not installed"
        return info
    if not HAS_ANTHROPIC:
        info["error"] = "anthropic SDK not installed"
        return info
    if not os.environ.get("ANTHROPIC_API_KEY"):
        info["error"] = "ANTHROPIC_API_KEY not set in environment"
        return info

    # Re-read the frame so we can record the actual sent width Claude
    # will see — used to make the hands_x / ball_x reasoning explicit.
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        info["error"] = "could not open video for handedness call"
        return info
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(address_frame_idx))
        ok, raw = cap.read()
    finally:
        cap.release()
    if not ok or raw is None:
        info["error"] = f"could not read address frame {address_frame_idx}"
        return info
    h, w = raw.shape[:2]
    if w > frame_w:
        scale = frame_w / float(w)
        raw = cv2.resize(
            raw, (frame_w, int(round(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
    sent_h, sent_w = raw.shape[:2]
    info["image_width"] = sent_w
    info["image_height"] = sent_h
    ok, buf = cv2.imencode(".jpg", raw, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if not ok:
        info["error"] = "could not jpeg-encode address frame"
        return info
    jpeg = bytes(buf)

    content: list[dict] = [
        {
            "type": "text",
            "text": (
                f"Address frame ({address_frame_idx}) from the clip. "
                f"Image is {sent_w}x{sent_h} pixels. "
                "Locate the hands and the golf ball, then determine handedness "
                "from ball_x vs hands_x as instructed. JSON only."
            ),
        },
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": base64.standard_b64encode(jpeg).decode("ascii"),
            },
        },
    ]

    # Few-shot prior: prepend operator-verified handedness examples
    # from this course before the task block above.
    if examples:
        from . import tracer_examples as _ex
        prior_blocks = _ex.example_blocks(examples, _ex.KIND_HANDEDNESS)
        if prior_blocks:
            content = prior_blocks + content
            info["examples_used"] = [
                {"lvu_id": e.lvu_id, "hole": e.hole_number} for e in examples
            ]

    client = _anthropic_client()
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=200,
            system=[{
                "type": "text",
                "text": HANDEDNESS_FROM_ADDRESS_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": content}],
        )
    except Exception as exc:
        log.warning("ai_tracer: handedness API call failed: %s", exc)
        info["error"] = f"api_failed: {exc}"
        return info

    text_chunks = [
        b.text for b in resp.content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)
    ]
    parsed = _extract_json("\n".join(text_chunks))
    if not parsed:
        info["error"] = "no_json_in_response"
        return info

    handedness = str(parsed.get("handedness") or "").lower()
    if handedness not in {"right", "left", "unknown"}:
        info["error"] = f"unexpected handedness value: {handedness!r}"
        return info
    info["ok"] = True
    info["handedness"] = handedness
    info["confidence"] = str(parsed.get("confidence") or "").lower() or None
    info["notes"] = str(parsed.get("notes") or "")[:300] or None
    for key in ("hands_x", "hands_y", "ball_x", "ball_y"):
        try:
            info[key] = int(parsed[key])
        except (KeyError, TypeError, ValueError):
            info[key] = None
    sd = str(parsed.get("shaft_direction") or "").lower()
    info["shaft_direction"] = sd if sd in {"down_left", "down_right", "vertical"} else None
    log.info(
        "ai_tracer: handedness at address frame %d — %s (%s) "
        "hands=(%s,%s) ball=(%s,%s) shaft=%s — %s",
        address_frame_idx, info["handedness"], info["confidence"],
        info["hands_x"], info["hands_y"], info["ball_x"], info["ball_y"],
        info["shaft_direction"], info["notes"],
    )
    return info


def find_address_frame(
    input_path: Path, output_image_path: Path | None = None,
    model: str | None = None,
    examples: list | None = None,
) -> dict:
    """Ask Claude which frame in the clip is the golfer at address.

    Returns a dict::

        {
          "ok": bool,
          "error": str | None,
          "address_frame": int | None,
          "confidence": "high" | "medium" | "low" | None,
          "notes": str | None,
          "model": str,
          "frames_sent": [int, ...],   # frame indices shown to Claude
          "saved_image": bool,         # True if output_image_path was written
        }

    If `output_image_path` is provided AND Claude returned a frame
    index, the full-resolution version of that frame is written to
    disk so the caller can serve it for display. Never raises — every
    failure path ends with ok=False + a descriptive error.
    """
    model = _resolve_frame_picker_model(model)
    info: dict = {
        "ok": False,
        "error": None,
        "address_frame": None,
        "confidence": None,
        "notes": None,
        "model": model,
        "frames_sent": [],
        "saved_image": False,
        "examples_used": [],
    }

    if not HAS_CV:
        info["error"] = "opencv not installed"
        return info
    if not HAS_ANTHROPIC:
        info["error"] = "anthropic SDK not installed"
        return info
    if not os.environ.get("ANTHROPIC_API_KEY"):
        info["error"] = "ANTHROPIC_API_KEY not set in environment"
        return info

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        info["error"] = "could not open video"
        return info
    try:
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    finally:
        cap.release()
    if total_frames <= 1:
        info["error"] = "video has no frames"
        return info

    indices = _sample_frame_indices(total_frames, N_FRAMES)
    frames = _grab_frames_jpegs(input_path, indices)
    if not frames:
        info["error"] = "could not extract any frames"
        return info
    candidate_frames = [idx for idx, _ in frames]
    info["frames_sent"] = candidate_frames
    log.info(
        "ai_tracer: address — sending %d frames %s of %d total @ %.1f fps to %s",
        len(frames), candidate_frames, total_frames, fps, model,
    )

    content: list[dict] = []
    if examples:
        from . import tracer_examples as _ex
        prior_blocks = _ex.example_blocks(examples, _ex.KIND_ADDRESS)
        if prior_blocks:
            content.extend(prior_blocks)
            info["examples_used"] = [
                {"lvu_id": e.lvu_id, "hole": e.hole_number} for e in examples
            ]
    content.append({
        "type": "text",
        "text": (
            f"Below are {len(frames)} frames from a {total_frames}-frame "
            f"clip at {fps:.1f} fps, in chronological order. Each image "
            "is preceded by its frame number."
        ),
    })
    for idx, jpeg in frames:
        content.append({"type": "text", "text": f"Frame {idx}:"})
        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": base64.standard_b64encode(jpeg).decode("ascii"),
            },
        })
    content.append({
        "type": "text",
        "text": (
            "Identify which of the labeled frame numbers shows the "
            f"golfer at ADDRESS, just before takeoff. Valid frame "
            f"numbers: {candidate_frames}. Respond with JSON only."
        ),
    })

    client = _anthropic_client()
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=256,
            system=[{
                "type": "text",
                "text": ADDRESS_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": content}],
        )
    except Exception as exc:
        log.warning("ai_tracer: address API call failed: %s", exc)
        info["error"] = f"api_failed: {exc}"
        return info

    text_chunks = [
        b.text for b in resp.content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)
    ]
    raw = "\n".join(text_chunks)
    parsed = _extract_json(raw)
    if not parsed:
        log.warning("ai_tracer: address — no JSON in response: %s", raw[:200])
        info["error"] = "no_json_in_response"
        return info

    try:
        addr = int(parsed.get("address_frame"))
    except (TypeError, ValueError):
        info["error"] = "could_not_parse_address_frame"
        return info
    # Snap to the nearest candidate if Claude returned something off-list.
    if addr not in candidate_frames:
        nearest = min(candidate_frames, key=lambda f: abs(f - addr))
        log.warning(
            "ai_tracer: address — Claude returned frame %d not in candidates; "
            "snapping to nearest candidate %d",
            addr, nearest,
        )
        addr = nearest
    if addr < 0 or addr >= total_frames:
        info["error"] = f"address_frame_out_of_range ({addr})"
        return info

    info["ok"] = True
    info["address_frame"] = addr
    info["confidence"] = str(parsed.get("confidence") or "").lower() or None
    info["notes"] = str(parsed.get("notes") or "")[:300] or None
    log.info(
        "ai_tracer: address — frame=%d confidence=%s notes=%s",
        addr, info["confidence"], info["notes"],
    )

    # Save the picked frame at native resolution so the UI can display it.
    if output_image_path is not None:
        full_frame = _grab_frame(input_path, addr)
        if full_frame is not None:
            ok = cv2.imwrite(
                str(output_image_path), full_frame,
                [int(cv2.IMWRITE_JPEG_QUALITY), 90],
            )
            info["saved_image"] = bool(ok)
        else:
            log.warning("ai_tracer: address — could not re-extract picked frame %d", addr)
    return info


def find_impact_frame_after_address(
    input_path: Path, address_frame_idx: int,
    ball_xy_sent: tuple[float, float] | None = None,
    ball_sent_dims: tuple[int, int] | None = None,
    output_image_path: Path | None = None,
    model: str | None = None,
    examples: list | None = None,
) -> dict:
    """Find the impact frame — when the clubhead has returned to the
    ball after the backswing.

    Pipeline:
      1. Sample N_IMPACT_CANDIDATES (12) frames evenly across
         [address+1, address+IMPACT_WINDOW_SECONDS] of clip time.
         2 s covers takeaway → top → downswing → impact at all
         typical frame rates.
      2. If `ball_xy_sent` + `ball_sent_dims` are provided (from the
         handedness pass), draw a BLUE CIRCLE at the ball's starting
         position on the address frame AND every candidate. Coords
         are scaled to native pixels internally.
      3. Send the address frame as a REFERENCE plus all candidates
         in a single multi-image API call. Claude picks the candidate
         whose clubhead is closest to the blue circle / address ball
         position.

    Returns the same shape as find_address_frame(). The written
    output_image_path file is the native-resolution impact frame
    with the same blue ball-circle drawn on it.
    """
    model = _resolve_frame_picker_model(model)
    info: dict = {
        "ok": False,
        "error": None,
        "impact_frame": None,
        "confidence": None,
        "notes": None,
        "model": model,
        "frames_sent": [],
        "saved_image": False,
        "examples_used": [],
    }

    if not HAS_CV:
        info["error"] = "opencv not installed"
        return info
    if not HAS_ANTHROPIC:
        info["error"] = "anthropic SDK not installed"
        return info
    if not os.environ.get("ANTHROPIC_API_KEY"):
        info["error"] = "ANTHROPIC_API_KEY not set in environment"
        return info

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        info["error"] = "could not open video"
        return info
    try:
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        native_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        native_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()
    if total_frames <= 1:
        info["error"] = "video has no frames"
        return info

    address_frame_idx = int(address_frame_idx)
    window_frames = max(1, int(round(fps * IMPACT_WINDOW_SECONDS)))
    lo = min(address_frame_idx + 1, total_frames - 1)
    hi = min(address_frame_idx + window_frames, total_frames - 1)
    if hi <= lo:
        info["error"] = (
            f"address frame {address_frame_idx} too close to end of clip "
            f"({total_frames} frames @ {fps:.1f} fps)"
        )
        return info
    n = N_IMPACT_CANDIDATES
    if hi - lo + 1 <= n:
        candidate_indices = list(range(lo, hi + 1))
    else:
        step = (hi - lo) / float(n - 1)
        candidate_indices = sorted({
            min(hi, max(lo, int(round(lo + i * step)))) for i in range(n)
        })
    info["frames_sent"] = candidate_indices

    # Resolve the ball position to native pixel coords. Callers pass
    # ball_xy_sent in whatever resolution their pass used (e.g. 1024px
    # from the handedness call); we scale it up to native here so the
    # circle lands on the right pixel of each candidate frame.
    ball_xy_native: tuple[float, float] | None = None
    if (
        ball_xy_sent is not None and ball_sent_dims is not None
        and ball_sent_dims[0] > 0 and ball_sent_dims[1] > 0
        and native_w > 0 and native_h > 0
    ):
        sw, sh = ball_sent_dims
        ball_xy_native = (
            float(ball_xy_sent[0]) * native_w / float(sw),
            float(ball_xy_sent[1]) * native_h / float(sh),
        )

    # Helper: extract a frame at native res, draw the blue ball-rest
    # circle on it (when ball coords are known), resize to FRAME_W,
    # and JPEG-encode for the API payload.
    def _annotated_jpeg(idx: int) -> bytes | None:
        local_cap = cv2.VideoCapture(str(input_path))
        if not local_cap.isOpened():
            return None
        try:
            local_cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = local_cap.read()
        finally:
            local_cap.release()
        if not ok or frame is None:
            return None
        if ball_xy_native is not None:
            bx = int(round(ball_xy_native[0]))
            by = int(round(ball_xy_native[1]))
            cv2.circle(frame, (bx, by), 18, (0, 0, 0), 5, cv2.LINE_AA)
            cv2.circle(frame, (bx, by), 16, (255, 60, 0), 4, cv2.LINE_AA)
        h, w = frame.shape[:2]
        if w > FRAME_W:
            scale = FRAME_W / float(w)
            frame = cv2.resize(
                frame, (FRAME_W, int(round(h * scale))),
                interpolation=cv2.INTER_AREA,
            )
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        return bytes(buf) if ok else None

    # Reference: the address frame itself (also with the blue circle).
    reference_jpeg = _annotated_jpeg(address_frame_idx)
    if reference_jpeg is None:
        info["error"] = f"could not extract address reference frame {address_frame_idx}"
        return info

    annotated_jpegs: list[tuple[int, bytes]] = []
    for idx in candidate_indices:
        jpeg = _annotated_jpeg(idx)
        if jpeg is not None:
            annotated_jpegs.append((idx, jpeg))

    if not annotated_jpegs:
        info["error"] = "could not extract any candidate frames"
        return info
    candidate_indices_actual = [idx for idx, _ in annotated_jpegs]

    log.info(
        "ai_tracer: impact — address=%d candidates=%s ball_native=%s",
        address_frame_idx, candidate_indices_actual, ball_xy_native,
    )

    content: list[dict] = []
    if examples:
        from . import tracer_examples as _ex
        prior_blocks = _ex.example_blocks(examples, _ex.KIND_IMPACT)
        if prior_blocks:
            content.extend(prior_blocks)
            info["examples_used"] = [
                {"lvu_id": e.lvu_id, "hole": e.hole_number} for e in examples
            ]
    content.extend([
        {
            "type": "text",
            "text": (
                f"REFERENCE — address frame (frame {address_frame_idx}). "
                "Golfer set up over the ball, just before takeaway. The "
                "blue circle marks the ball's starting position; the same "
                "circle is drawn on every candidate frame below."
            ),
        },
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": base64.standard_b64encode(reference_jpeg).decode("ascii"),
            },
        },
        {
            "type": "text",
            "text": (
                f"Now {len(annotated_jpegs)} candidate frames from AFTER "
                "address, in chronological order. Each is preceded by its "
                "frame number. Each candidate has the same blue circle at "
                "the ball's starting position so you can compare the "
                "clubhead's distance to it across frames."
            ),
        },
    ])
    for idx, jpeg in annotated_jpegs:
        content.append({"type": "text", "text": f"Frame {idx}:"})
        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": base64.standard_b64encode(jpeg).decode("ascii"),
            },
        })
    content.append({
        "type": "text",
        "text": (
            "Identify the IMPACT frame — the candidate whose clubhead "
            "is back at (or closest to) the blue circle. Valid frame "
            f"numbers: {candidate_indices_actual}. JSON only."
        ),
    })

    client = _anthropic_client()
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=300,
            system=[{
                "type": "text",
                "text": IMPACT_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": content}],
        )
    except Exception as exc:
        log.warning("ai_tracer: impact API call failed: %s", exc)
        info["error"] = f"api_failed: {exc}"
        return info

    text_chunks = [
        b.text for b in resp.content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)
    ]
    raw = "\n".join(text_chunks)
    parsed = _extract_json(raw)
    if not parsed:
        log.warning("ai_tracer: impact — no JSON in response: %s", raw[:200])
        info["error"] = "no_json_in_response"
        return info

    try:
        impact = int(parsed.get("impact_frame"))
    except (TypeError, ValueError):
        info["error"] = "could_not_parse_impact_frame"
        return info
    if impact not in candidate_indices_actual:
        nearest = min(candidate_indices_actual, key=lambda f: abs(f - impact))
        log.warning(
            "ai_tracer: impact — Claude returned frame %d not in candidates; "
            "snapping to nearest candidate %d",
            impact, nearest,
        )
        impact = nearest

    info["ok"] = True
    info["impact_frame"] = impact
    info["confidence"] = str(parsed.get("confidence") or "").lower() or None
    info["notes"] = str(parsed.get("notes") or "")[:300] or None
    log.info(
        "ai_tracer: impact — frame=%d confidence=%s notes=%s",
        impact, info["confidence"], info["notes"],
    )

    # Save the picked frame at native resolution with the same blue
    # ball-circle annotation drawn on it.
    if output_image_path is not None:
        full_frame = _grab_frame(input_path, impact)
        if full_frame is not None:
            if ball_xy_native is not None:
                bx = int(round(ball_xy_native[0]))
                by = int(round(ball_xy_native[1]))
                cv2.circle(full_frame, (bx, by), 22, (0, 0, 0), 5, cv2.LINE_AA)
                cv2.circle(full_frame, (bx, by), 20, (255, 60, 0), 4, cv2.LINE_AA)
            ok = cv2.imwrite(
                str(output_image_path), full_frame,
                [int(cv2.IMWRITE_JPEG_QUALITY), 90],
            )
            info["saved_image"] = bool(ok)
        else:
            log.warning("ai_tracer: impact — could not re-extract picked frame %d", impact)
    return info


def refine_impact_frame(
    input_path: Path, approximate_impact_idx: int,
    ball_xy_sent: tuple[float, float] | None,
    ball_sent_dims: tuple[int, int] | None,
    output_image_path: Path | None = None,
    model: str | None = None,
) -> dict:
    """Refine the impact frame to within ±5 of the initial estimate AND
    locate the shaft (hands + clubhead) on the picked frame in a single
    multi-image Claude call.

    Pipeline:
      1. Sample 11 frames [impact-5, impact-4, ..., impact+5], clipped
         to clip length.
      2. Draw the BLUE CIRCLE at the ball's starting position on every
         candidate (at native res, then resize for the API).
      3. Single Claude call: pick the candidate whose shaft points
         closest at the blue circle, AND report hands/clubhead pixel
         positions on that picked frame.
      4. If output_image_path is provided, write the refined impact
         frame at native res with both the blue ball circle AND the
         yellow shaft line overlaid on it.

    Returns dict with refined frame index, landmarks, confidence, notes,
    frames_sent, saved_image, image dimensions, and any error.
    """
    model = _resolve_frame_picker_model(model)
    info: dict = {
        "ok": False,
        "error": None,
        "impact_frame": None,
        "hands_x": None,
        "hands_y": None,
        "clubhead_x": None,
        "clubhead_y": None,
        "image_width": None,
        "image_height": None,
        "confidence": None,
        "notes": None,
        "model": model,
        "frames_sent": [],
        "saved_image": False,
    }

    if not HAS_CV:
        info["error"] = "opencv not installed"
        return info
    if not HAS_ANTHROPIC:
        info["error"] = "anthropic SDK not installed"
        return info
    if not os.environ.get("ANTHROPIC_API_KEY"):
        info["error"] = "ANTHROPIC_API_KEY not set in environment"
        return info

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        info["error"] = "could not open video"
        return info
    try:
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        native_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        native_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()
    if total_frames <= 1:
        info["error"] = "video has no frames"
        return info

    approximate_impact_idx = int(approximate_impact_idx)
    candidate_indices = sorted({
        max(0, min(total_frames - 1, approximate_impact_idx + off))
        for off in range(-5, 6)
    })
    info["frames_sent"] = candidate_indices

    # Resolve ball position to native pixel coords (so the circle lands
    # on the right pixel of each candidate at native res before resize).
    ball_xy_native: tuple[float, float] | None = None
    if (
        ball_xy_sent is not None and ball_sent_dims is not None
        and ball_sent_dims[0] > 0 and ball_sent_dims[1] > 0
        and native_w > 0 and native_h > 0
    ):
        sw, sh = ball_sent_dims
        ball_xy_native = (
            float(ball_xy_sent[0]) * native_w / float(sw),
            float(ball_xy_sent[1]) * native_h / float(sh),
        )

    # Extract + annotate each candidate; track the actual sent
    # dimensions so we can scale landmark coords back to native later.
    annotated_jpegs: list[tuple[int, bytes]] = []
    sent_dims: tuple[int, int] = (0, 0)
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        info["error"] = "could not re-open video"
        return info
    try:
        for idx in candidate_indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            if ball_xy_native is not None:
                bx = int(round(ball_xy_native[0]))
                by = int(round(ball_xy_native[1]))
                cv2.circle(frame, (bx, by), 18, (0, 0, 0), 5, cv2.LINE_AA)
                cv2.circle(frame, (bx, by), 16, (255, 60, 0), 4, cv2.LINE_AA)
            h, w = frame.shape[:2]
            if w > REFINE_IMPACT_FRAME_W:
                scale = REFINE_IMPACT_FRAME_W / float(w)
                frame = cv2.resize(
                    frame, (REFINE_IMPACT_FRAME_W, int(round(h * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            sent_dims = (frame.shape[1], frame.shape[0])
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 84])
            if ok:
                annotated_jpegs.append((idx, bytes(buf)))
    finally:
        cap.release()

    if not annotated_jpegs:
        info["error"] = "could not extract any candidate frames"
        return info
    candidate_indices_actual = [idx for idx, _ in annotated_jpegs]
    info["image_width"] = sent_dims[0]
    info["image_height"] = sent_dims[1]

    log.info(
        "ai_tracer: refine_impact — approx=%d candidates=%s ball_native=%s sent=%sx%s",
        approximate_impact_idx, candidate_indices_actual, ball_xy_native,
        sent_dims[0], sent_dims[1],
    )

    content: list[dict] = [{
        "type": "text",
        "text": (
            f"Below are {len(annotated_jpegs)} candidate frames near "
            f"impact (image size {sent_dims[0]}x{sent_dims[1]} px). "
            "Each has the same blue circle at the ball's starting "
            "position."
        ),
    }]
    for idx, jpeg in annotated_jpegs:
        content.append({"type": "text", "text": f"Frame {idx}:"})
        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": base64.standard_b64encode(jpeg).decode("ascii"),
            },
        })
    content.append({
        "type": "text",
        "text": (
            "Pick the impact frame (clubhead closest to the blue "
            "circle) AND report hands + clubhead pixel positions on "
            f"that frame. Valid frame numbers: {candidate_indices_actual}. "
            "JSON only."
        ),
    })

    client = _anthropic_client()
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=400,
            system=[{
                "type": "text",
                "text": REFINE_IMPACT_SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": content}],
        )
    except Exception as exc:
        log.warning("ai_tracer: refine_impact API call failed: %s", exc)
        info["error"] = f"api_failed: {exc}"
        return info

    text_chunks = [
        b.text for b in resp.content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)
    ]
    parsed = _extract_json("\n".join(text_chunks))
    if not parsed:
        info["error"] = "no_json_in_response"
        return info

    try:
        impact = int(parsed.get("impact_frame"))
    except (TypeError, ValueError):
        info["error"] = "could_not_parse_impact_frame"
        return info
    if impact not in candidate_indices_actual:
        nearest = min(candidate_indices_actual, key=lambda f: abs(f - impact))
        log.warning(
            "ai_tracer: refine_impact returned %d not in candidates; "
            "snapping to nearest %d", impact, nearest,
        )
        impact = nearest

    info["ok"] = True
    info["impact_frame"] = impact
    info["confidence"] = str(parsed.get("confidence") or "").lower() or None
    info["notes"] = str(parsed.get("notes") or "")[:300] or None
    for key in ("hands_x", "hands_y", "clubhead_x", "clubhead_y"):
        try:
            info[key] = int(parsed[key])
        except (KeyError, TypeError, ValueError):
            info[key] = None
    log.info(
        "ai_tracer: refine_impact — frame=%d conf=%s hands=(%s,%s) clubhead=(%s,%s) "
        "notes=%s",
        impact, info["confidence"],
        info["hands_x"], info["hands_y"], info["clubhead_x"], info["clubhead_y"],
        info["notes"],
    )

    # Save the refined impact frame at native res with both annotations:
    # the blue ball-rest circle AND the yellow shaft line.
    if output_image_path is not None:
        full_frame = _grab_frame(input_path, impact)
        if full_frame is not None:
            if ball_xy_native is not None:
                bx = int(round(ball_xy_native[0]))
                by = int(round(ball_xy_native[1]))
                cv2.circle(full_frame, (bx, by), 22, (0, 0, 0), 5, cv2.LINE_AA)
                cv2.circle(full_frame, (bx, by), 20, (255, 60, 0), 4, cv2.LINE_AA)
            sw, sh = sent_dims
            hx, hy = info["hands_x"], info["hands_y"]
            cx, cy = info["clubhead_x"], info["clubhead_y"]
            if (
                None not in (hx, hy, cx, cy) and sw > 0 and sh > 0
                and native_w > 0 and native_h > 0
            ):
                sx = native_w / float(sw)
                sy = native_h / float(sh)
                p_hands = (int(round(hx * sx)), int(round(hy * sy)))
                p_club = (int(round(cx * sx)), int(round(cy * sy)))
                cv2.line(full_frame, p_hands, p_club, (0, 0, 0), 8, cv2.LINE_AA)
                cv2.line(full_frame, p_hands, p_club, (0, 230, 255), 4, cv2.LINE_AA)
                cv2.circle(full_frame, p_hands, 12, (0, 0, 0), 3, cv2.LINE_AA)
                cv2.circle(full_frame, p_hands, 9, (0, 230, 255), -1, cv2.LINE_AA)
                cv2.circle(full_frame, p_club, 12, (0, 0, 0), 3, cv2.LINE_AA)
                cv2.circle(full_frame, p_club, 9, (255, 80, 80), -1, cv2.LINE_AA)
                cv2.putText(
                    full_frame, "hands", (p_hands[0] + 14, p_hands[1] - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA,
                )
                cv2.putText(
                    full_frame, "hands", (p_hands[0] + 14, p_hands[1] - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 230, 255), 1, cv2.LINE_AA,
                )
                cv2.putText(
                    full_frame, "clubhead", (p_club[0] + 14, p_club[1] + 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA,
                )
                cv2.putText(
                    full_frame, "clubhead", (p_club[0] + 14, p_club[1] + 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 80, 80), 1, cv2.LINE_AA,
                )
            ok = cv2.imwrite(
                str(output_image_path), full_frame,
                [int(cv2.IMWRITE_JPEG_QUALITY), 90],
            )
            info["saved_image"] = bool(ok)
        else:
            log.warning(
                "ai_tracer: refine_impact — could not re-extract picked frame %d", impact,
            )
    return info


def _refine_crop_call(
    idx: int,
    current_pos_native: tuple[int, int],
    native_frame,
    crop_size: int,
    client,
    model: str,
) -> tuple[int, dict]:
    """Phase-3 refinement: send a tight crop centered on the current
    ball position back to Claude for pixel-accurate refinement.

    `current_pos_native` is the (x, y) Claude returned from Phase 1
    or Phase 2, already in native-frame coords. The crop is
    `crop_size` native pixels wide/tall, centered on that point and
    clamped to the frame. Result is upscaled to BALL_TRACK_REFINE_SEND_W
    so the ball — typically ~5 px at native — covers ~30 px in the
    image Claude sees.

    Returns (idx, parsed_dict). On success the returned dict carries
    the refined coords already translated back to native-frame space
    (top-left origin); on failure it has an `_error` key.
    """
    nh, nw = native_frame.shape[:2]
    cx = int(current_pos_native[0])
    cy = int(current_pos_native[1])
    half = crop_size // 2
    x0 = max(0, cx - half)
    y0 = max(0, cy - half)
    x1 = min(nw, cx + half)
    y1 = min(nh, cy + half)
    if x1 <= x0 or y1 <= y0:
        return idx, {"_error": "empty crop"}
    crop = native_frame[y0:y1, x0:x1]
    crop, _ = _maybe_apply_clahe(crop)
    crop_h, crop_w = crop.shape[:2]
    send_target_w = BALL_TRACK_REFINE_SEND_W
    if crop_w > 0 and crop_w < send_target_w:
        scale_up = send_target_w / float(crop_w)
        send_w = send_target_w
        send_h = int(round(crop_h * scale_up))
        send_crop = cv2.resize(
            crop, (send_w, send_h), interpolation=cv2.INTER_CUBIC,
        )
    else:
        send_crop = crop
        send_w = crop_w
        send_h = crop_h
    ok, buf = cv2.imencode(".jpg", send_crop, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    if not ok:
        return idx, {"_error": "encode failed"}
    b64 = base64.standard_b64encode(bytes(buf)).decode("ascii")
    user_text = (
        f"Frame {idx} — REFINEMENT CROP. {send_w}x{send_h} px image "
        f"(a {crop_w}x{crop_h} px native region centered on the ball's "
        f"previously-identified position, upscaled for clarity). The "
        f"ball should be near the center but may not be exactly centered. "
        f"Return (x, y) in THIS image's coordinate system "
        f"(top-left = 0,0, width {send_w}, height {send_h}). JSON only."
    )
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=200,
            system=[{
                "type": "text",
                "text": BALL_TRACK_REFINE_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": b64,
                        },
                    },
                    {"type": "text", "text": user_text},
                ],
            }],
        )
    except Exception as exc:
        return idx, {"_error": str(exc)}
    text_chunks = [
        b.text for b in resp.content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)
    ]
    parsed = _extract_json("\n".join(text_chunks)) or {
        "_error": "no_json_in_response",
    }
    if (
        "_error" not in parsed and parsed.get("found")
        and parsed.get("x") is not None and parsed.get("y") is not None
    ):
        try:
            send_x = float(parsed["x"])
            send_y = float(parsed["y"])
        except (TypeError, ValueError):
            pass
        else:
            crop_x = send_x * (crop_w / float(send_w)) if send_w > 0 else send_x
            crop_y = send_y * (crop_h / float(send_h)) if send_h > 0 else send_y
            parsed["x"] = int(round(crop_x + x0))
            parsed["y"] = int(round(crop_y + y0))
            parsed["_native_coords"] = True
    return idx, parsed


def track_ball_after_impact(
    input_path: Path,
    impact_frame_idx: int,
    output_dir: Path,
    output_prefix: str,
    ball_xy_sent: tuple[float, float] | None = None,
    ball_sent_dims: tuple[int, int] | None = None,
    max_frames: int | None = None,
    send_width: int = BALL_TRACK_FRAME_W,
    concurrency: int = BALL_TRACK_CONCURRENCY,
    model: str | None = None,
) -> dict:
    """Track the ball forward frame-by-frame from `impact_frame_idx`.

    Two-phase strategy:
      Phase 1 — fan out up to `max_frames` parallel Claude calls, each
        asking for the ball's pixel coordinates on one frame. If the
        ball's at-rest position from address is supplied via
        ball_xy_sent + ball_sent_dims, it's passed as an initial hint
        (helpful on the first few frames where the ball is still near
        rest).
      Phase 2 — for every frame Claude couldn't find, look at the
        nearest neighbor where it WAS found. Re-query that frame in
        parallel with the neighbor position as a "look near here"
        hint. The ball doesn't move much frame-to-frame, so a rough
        anchor usually rescues a missed call.

    Every frame in the window gets a JPEG written to
    `output_dir / {output_prefix}_f{N}.jpg` — annotated with a yellow
    highlight ring when Claude found the ball, plain otherwise — so
    the operator can see exactly what was queried.

    Returns::

        {
          "ok": bool,
          "error": str | None,
          "frames": [
            {
              "frame": int,
              "found": bool,
              "x": int | None,    # native pixel x (None if not found)
              "y": int | None,    # native pixel y
              "confidence": str | None,
              "notes": str | None,
              "image_filename": str | None,    # always set if frame readable
              "retry": bool,                   # True iff found via the hint pass
            },
            ...
          ],
          "n_frames_processed": int,
          "n_frames_found": int,
          "n_frames_found_via_retry": int,
          "first_lost_run_start": int | None,
          "model": str,
        }
    """
    model = _resolve_model(model)
    info: dict = {
        "ok": False,
        "error": None,
        "frames": [],
        "n_frames_processed": 0,
        "n_frames_found": 0,
        "n_frames_found_via_retry": 0,
        "first_lost_run_start": None,
        "model": model,
    }

    if not HAS_CV:
        info["error"] = "opencv not installed"
        return info
    if not HAS_ANTHROPIC:
        info["error"] = "anthropic SDK not installed"
        return info
    if not os.environ.get("ANTHROPIC_API_KEY"):
        info["error"] = "ANTHROPIC_API_KEY not set in environment"
        return info

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        info["error"] = "could not open video"
        return info
    try:
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        clip_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    finally:
        cap.release()
    if total_frames <= 1:
        info["error"] = "video has no frames"
        return info

    # Resolve frame budget + stride from clip fps. Goal: roughly the
    # same wall-clock window of flight covered by ~20-40 Claude calls
    # regardless of source fps. The STRIDE is fps-derived even when the
    # caller overrides max_frames — a supplied max_frames used to force
    # stride 1, which bunched all the calls into consecutive frames right
    # at the launch (0.4s) instead of spreading them over the flight.
    if clip_fps > BALL_TRACK_VHIGH_FPS_THRESHOLD:
        stride = BALL_TRACK_VHIGH_FPS_STRIDE
        _default_max = BALL_TRACK_MAX_FRAMES_HIGH_FPS
    elif clip_fps >= BALL_TRACK_HIGH_FPS_THRESHOLD:
        stride = 1
        _default_max = BALL_TRACK_MAX_FRAMES_HIGH_FPS
    else:
        # <50 fps: 12 data points sampled every THIRD frame (stride 3),
        # so the same 12 Claude calls span 36 frames (~1.2s at 30fps).
        stride = BALL_TRACK_LOW_FPS_STRIDE
        _default_max = BALL_TRACK_MAX_FRAMES
    if max_frames is None:
        max_frames = _default_max
    log.info(
        "ai_tracer: ball_track — fps=%.1f → max_frames=%d, stride=%d "
        "(spanning %d frames)",
        clip_fps, max_frames, stride, max_frames * stride,
    )

    impact_frame_idx = int(impact_frame_idx)
    span = max_frames * stride
    last_frame = min(total_frames - 1, impact_frame_idx + span - 1)
    frame_indices = list(range(impact_frame_idx, last_frame + 1, stride))
    if not frame_indices:
        info["error"] = "no frames to process"
        return info
    info["n_frames_processed"] = len(frame_indices)
    log.info(
        "ai_tracer: ball_track — tracking %d frames [%d..%d] from impact",
        len(frame_indices), frame_indices[0], frame_indices[-1],
    )

    # Compute a "ball flight zone" ROI from the at-rest ball position
    # passed in by the caller. The ball arcs UP and across the frame
    # after impact, so anything below the ball's resting y AND outside
    # a generous horizontal band around the rest x is irrelevant —
    # cropping it out before sending each frame to Claude removes a
    # ton of distractor whites (range balls on the ground, shoes,
    # baskets, other golfers off to the side) and increases the ball's
    # pixel footprint as a fraction of the image. We don't crop side-
    # of-flight too aggressively because hooks/slices can drift.
    ball_xy_native: tuple[float, float] | None = None
    if (
        ball_xy_sent is not None and ball_sent_dims is not None
        and ball_sent_dims[0] > 0 and ball_sent_dims[1] > 0
    ):
        # Need the native frame dims; cheapest probe is one extra cap.
        _cap = cv2.VideoCapture(str(input_path))
        try:
            if _cap.isOpened():
                _nw = int(_cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                _nh = int(_cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                if _nw > 0 and _nh > 0:
                    ball_xy_native = (
                        float(ball_xy_sent[0]) * _nw / float(ball_sent_dims[0]),
                        float(ball_xy_sent[1]) * _nh / float(ball_sent_dims[1]),
                    )
        finally:
            _cap.release()

    roi: tuple[int, int, int, int] | None = None  # (x0, y0, x1, y1) in native px

    # Extract all frames once up front: keep both a resized JPEG (for
    # the API) and the native ndarray (for drawing the highlight when
    # the ball is found, without a second cv2.VideoCapture pass).
    # Also stash the per-frame native dims so retry / coord-translation
    # downstream can map sent-coords back to native through the ROI.
    frames_data: dict[int, tuple[bytes, int, int, "np.ndarray"]] = {}
    clahe_count = 0  # how many Phase-1 frames triggered the CLAHE boost
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        info["error"] = "could not re-open video"
        return info
    try:
        for idx in frame_indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            native_h, native_w = frame.shape[:2]
            # Lazily compute the ROI on the first successful frame
            # (we needed at least one read to know native dims for sure).
            if roi is None and ball_xy_native is not None:
                bx = int(round(float(ball_xy_native[0])))
                by = int(round(float(ball_xy_native[1])))
                # Horizontal: ±30% of frame width around ball x — gives
                # 60% of the frame as a centered band on the ball flight
                # zone. Tight enough to remove the side baskets / off-
                # frame golfers / parked carts but wide enough to handle
                # typical hooks and slices. Vertical: from image top
                # down to ball_y + 60 (buffer for the very first
                # impact frame where the ball might still be at rest,
                # plus margin for the highlight ring).
                half_w = int(native_w * 0.30)
                buffer_below = 60
                roi = (
                    max(0, bx - half_w),
                    0,
                    min(native_w, bx + half_w),
                    min(native_h, by + buffer_below),
                )
                log.info(
                    "ai_tracer: ball_track ROI = (%d,%d)→(%d,%d) "
                    "(%.0f%%×%.0f%% of %dx%d)",
                    roi[0], roi[1], roi[2], roi[3],
                    100 * (roi[2] - roi[0]) / native_w,
                    100 * (roi[3] - roi[1]) / native_h,
                    native_w, native_h,
                )
            # Apply ROI crop. The cropped region is what Claude sees;
            # we stash the FULL native frame for annotation later, and
            # the ROI offset (via x0/y0) is recovered from `roi` when
            # translating coords back.
            if roi is not None:
                x0, y0, x1, y1 = roi
                api_frame = frame[y0:y1, x0:x1]
            else:
                api_frame = frame
            # Adaptive CLAHE: rescues low-contrast (overcast) frames
            # where the white ball blends into a flat grey sky. No-op
            # on normal-contrast images so it's safe to leave on.
            api_frame, clahe_fired = _maybe_apply_clahe(api_frame)
            if clahe_fired:
                clahe_count += 1
            api_h, api_w = api_frame.shape[:2]
            if api_w > send_width:
                scale = send_width / float(api_w)
                resized = cv2.resize(
                    api_frame, (send_width, int(round(api_h * scale))),
                    interpolation=cv2.INTER_AREA,
                )
            elif api_w < send_width:
                # Up-sample to send_width — the ball is small in pixel
                # area; giving Claude a higher-res image lets the model
                # spend more vision tiles on the ball region.
                scale = send_width / float(api_w)
                resized = cv2.resize(
                    api_frame, (send_width, int(round(api_h * scale))),
                    interpolation=cv2.INTER_CUBIC,
                )
            else:
                resized = api_frame
            ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), 86])
            if ok:
                # Store sent dims (for coord translation) + native frame
                # (for native-res annotation).
                frames_data[idx] = (
                    bytes(buf),
                    resized.shape[1], resized.shape[0],
                    frame.copy(),
                )
    finally:
        cap.release()
    if not frames_data:
        info["error"] = "could not extract any frames"
        return info

    client = _anthropic_client()

    # Pre-compute the ball-at-rest hint in each frame's sent-coord space
    # so we can include it as initial context on Phase 1 calls. The
    # handedness pass recorded ball position at HANDEDNESS_FRAME_W; the
    # track pass sends at BALL_TRACK_FRAME_W. We scale via fractions to
    # avoid having to know the exact sent dimensions for each frame.
    rest_hint_fraction: tuple[float, float] | None = None
    if (
        ball_xy_sent is not None and ball_sent_dims is not None
        and ball_sent_dims[0] > 0 and ball_sent_dims[1] > 0
    ):
        rest_hint_fraction = (
            float(ball_xy_sent[0]) / float(ball_sent_dims[0]),
            float(ball_xy_sent[1]) / float(ball_sent_dims[1]),
        )

    def _hint_for_rest(sent_w: int, sent_h: int) -> str:
        if rest_hint_fraction is None:
            return ""
        hx = int(round(rest_hint_fraction[0] * sent_w))
        hy = int(round(rest_hint_fraction[1] * sent_h))
        return (
            f" The ball started at rest at approximately ({hx}, {hy}); "
            "soon after impact it is still near there, then arcs up and "
            "to one side as it flies."
        )

    def _query(idx: int, hint_text: str = "") -> tuple[int, dict]:
        jpeg_bytes, sent_w, sent_h, _native = frames_data[idx]
        b64 = base64.standard_b64encode(jpeg_bytes).decode("ascii")
        user_text = (
            f"Frame {idx}. Image size {sent_w}x{sent_h} px."
            f"{hint_text} Locate the airborne golf ball. JSON only."
        )
        try:
            resp = client.messages.create(
                model=model,
                max_tokens=200,
                system=[{
                    "type": "text",
                    "text": BALL_TRACK_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }],
                messages=[{
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": b64,
                            },
                        },
                        {"type": "text", "text": user_text},
                    ],
                }],
            )
        except Exception as exc:
            log.warning("ai_tracer: ball_track frame %d API failed: %s", idx, exc)
            return idx, {"_error": str(exc)}
        text_chunks = [
            b.text for b in resp.content
            if getattr(b, "type", None) == "text" and getattr(b, "text", None)
        ]
        parsed = _extract_json("\n".join(text_chunks))
        return idx, (parsed or {"_error": "no_json_in_response"})

    # --- Phase 1: parallel pass with the rest-position hint ---
    phase1_results: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        futures = []
        for idx in frames_data:
            _jb, sw, sh, _nf = frames_data[idx]
            futures.append(ex.submit(_query, idx, _hint_for_rest(sw, sh)))
        for fut in as_completed(futures):
            try:
                idx, parsed = fut.result()
                phase1_results[idx] = parsed
            except Exception as exc:
                log.warning("ai_tracer: ball_track phase-1 exception: %s", exc)

    # Extract sent-coord positions of frames found in Phase 1 — used as
    # hint anchors for Phase 2 retries on missed frames.
    found_sent: dict[int, tuple[int, int, int, int]] = {}
    for idx, parsed in phase1_results.items():
        if "_error" in parsed or not parsed.get("found"):
            continue
        sx, sy = parsed.get("x"), parsed.get("y")
        if sx is None or sy is None:
            continue
        try:
            sent_x, sent_y = int(sx), int(sy)
        except (TypeError, ValueError):
            continue
        _jb, sw, sh, _nf = frames_data[idx]
        found_sent[idx] = (sent_x, sent_y, sw, sh)
    log.info(
        "ai_tracer: ball_track phase-1 — found %d / %d frames",
        len(found_sent), len(frames_data),
    )

    # --- Phase 2: crop-and-zoom retry on missed frames ---
    # For each frame Phase 1 missed, predict the ball's position via
    # linear interpolation through the nearest found neighbors, crop a
    # ~600 px square out of the native frame centered on that
    # prediction, and ask Claude to find the ball in just that crop.
    # Going from a 1568×N image with a 5-px ball to a 600×600 crop
    # with the ball near center turns "needle in a haystack" into a
    # routine vision task.
    BALL_TRACK_CROP_SIZE = BALL_TRACK_CROP_NATIVE_SIZE
    retry_results: dict[int, dict] = {}
    retry_targets = [idx for idx in frames_data if idx not in found_sent]
    if found_sent and retry_targets:
        # Cost guard: only retry frames inside the [first_found, last_found]
        # window — beyond that the ball has clearly left the frame and the
        # retry burns tokens for no signal. Also cap total retries at
        # max(3, half of phase-1 hits) so phase 2's spend stays a small
        # fraction of phase 1's. Pick the interior gaps closest to a found
        # neighbor first since they're most likely to succeed.
        _found_keys = sorted(found_sent.keys())
        _first_found, _last_found = _found_keys[0], _found_keys[-1]
        retry_targets = [
            idx for idx in retry_targets
            if _first_found <= idx <= _last_found
        ]
        _retry_cap = max(3, len(found_sent) // 2)
        if len(retry_targets) > _retry_cap:
            def _gap_score(idx: int) -> int:
                return min(abs(idx - f) for f in _found_keys)
            retry_targets.sort(key=_gap_score)
            retry_targets = retry_targets[:_retry_cap]
            retry_targets.sort()
        log.info(
            "ai_tracer: ball_track phase-2 — capped %d candidate retries to %d "
            "(found=%d, range=[%d, %d])",
            sum(1 for idx in frames_data if idx not in found_sent),
            len(retry_targets), len(found_sent), _first_found, _last_found,
        )
    if found_sent and retry_targets:
        # Resolve every Phase-1 found position to NATIVE coords once,
        # so prediction math is in a single coordinate system.
        found_native: list[tuple[int, tuple[int, int]]] = []
        for fidx, (sx, sy, sw, sh) in found_sent.items():
            _jb, _isw, _ish, nf = frames_data[fidx]
            nh, nw = nf.shape[:2]
            found_native.append((
                fidx,
                (
                    int(round(sx * nw / float(sw))),
                    int(round(sy * nh / float(sh))),
                ),
            ))
        found_native.sort(key=lambda t: t[0])

        def _predict_native(target_idx: int) -> tuple[int, int] | None:
            """Predict the ball's native pixel position at `target_idx`.

            With ≥3 found points, fit a quadratic separately in x and y
            against frame index — the ball flies on a parabolic arc so
            this hugs the curve much more tightly than linear interp,
            especially near the apex. With 2 points, linear interpolate
            (clamped to the segment between them). With 1 point, return
            it. With 0, return None.
            """
            if not found_native:
                return None
            if len(found_native) >= 3 and HAS_NP:
                try:
                    frames = np.array([t[0] for t in found_native], dtype=float)
                    xs = np.array([t[1][0] for t in found_native], dtype=float)
                    ys = np.array([t[1][1] for t in found_native], dtype=float)
                    px = np.polyfit(frames, xs, 2)
                    py = np.polyfit(frames, ys, 2)
                    return (
                        int(round(float(np.polyval(px, target_idx)))),
                        int(round(float(np.polyval(py, target_idx)))),
                    )
                except Exception as exc:
                    log.warning(
                        "ai_tracer: parabolic prediction failed (%s), "
                        "falling back to linear", exc,
                    )
            # Fall through: 1-2 points, no numpy, or polyfit failed.
            prev_n = None
            next_n = None
            for fidx, fpos in found_native:
                if fidx < target_idx:
                    prev_n = (fidx, fpos)
                elif fidx > target_idx:
                    next_n = (fidx, fpos)
                    break
            if prev_n and next_n:
                pidx, (px_, py_) = prev_n
                nidx, (nx_, ny_) = next_n
                if nidx == pidx:
                    return (px_, py_)
                t = (target_idx - pidx) / float(nidx - pidx)
                return (
                    int(round(px_ + t * (nx_ - px_))),
                    int(round(py_ + t * (ny_ - py_))),
                )
            if prev_n:
                return prev_n[1]
            if next_n:
                return next_n[1]
            return None

        def _retry_crop(idx: int) -> tuple[int, dict]:
            pred = _predict_native(idx)
            if pred is None:
                return idx, {"_error": "no neighbor for prediction"}
            _jb, _sw, _sh, native_frame = frames_data[idx]
            nh, nw = native_frame.shape[:2]
            half = BALL_TRACK_CROP_SIZE // 2
            x0 = max(0, pred[0] - half)
            y0 = max(0, pred[1] - half)
            x1 = min(nw, pred[0] + half)
            y1 = min(nh, pred[1] + half)
            if x1 <= x0 or y1 <= y0:
                return idx, {"_error": "empty crop"}
            crop = native_frame[y0:y1, x0:x1]
            # Same adaptive contrast boost as the Phase-1 ROI: helps
            # the ball pop on overcast / flat-lit clips.
            crop, _ = _maybe_apply_clahe(crop)
            crop_h, crop_w = crop.shape[:2]
            # Upscale the crop before sending so the ball occupies a
            # larger pixel footprint AND Anthropic processes it with
            # more vision tiles (~3 instead of ~1). Same content, more
            # attention budget spent on it. Coords returned will be in
            # the upscaled image space — convert back below.
            send_target_w = BALL_TRACK_CROP_SEND_W
            if crop_w > 0 and crop_w < send_target_w:
                scale_up = send_target_w / float(crop_w)
                send_w = send_target_w
                send_h = int(round(crop_h * scale_up))
                send_crop = cv2.resize(
                    crop, (send_w, send_h), interpolation=cv2.INTER_CUBIC,
                )
            else:
                send_crop = crop
                send_w = crop_w
                send_h = crop_h
            ok, buf = cv2.imencode(".jpg", send_crop, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
            if not ok:
                return idx, {"_error": "crop encode failed"}
            b64 = base64.standard_b64encode(bytes(buf)).decode("ascii")
            user_text = (
                f"Frame {idx} — ZOOMED CROP. You are seeing a "
                f"{send_w}x{send_h} px image (a {crop_w}x{crop_h} region "
                f"of a {nw}x{nh} native frame, upscaled for clarity), "
                f"centered on the ball's predicted position. The ball "
                "should be NEAR THE CENTER of this image. The "
                "system-prompt rule about \"upper portion of the image\" "
                "does not apply here — find the ball wherever it is in "
                "this image. Return (x, y) in THIS image's coordinate "
                f"system (top-left = 0,0, width {send_w}, height {send_h}). "
                "JSON only."
            )
            try:
                resp = client.messages.create(
                    model=model,
                    max_tokens=200,
                    system=[{
                        "type": "text",
                        "text": BALL_TRACK_PROMPT,
                        "cache_control": {"type": "ephemeral"},
                    }],
                    messages=[{
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/jpeg",
                                    "data": b64,
                                },
                            },
                            {"type": "text", "text": user_text},
                        ],
                    }],
                )
            except Exception as exc:
                log.warning(
                    "ai_tracer: ball_track phase-2 frame %d API failed: %s", idx, exc,
                )
                return idx, {"_error": str(exc)}
            text_chunks = [
                b.text for b in resp.content
                if getattr(b, "type", None) == "text" and getattr(b, "text", None)
            ]
            parsed = _extract_json("\n".join(text_chunks)) or {
                "_error": "no_json_in_response",
            }
            # Translate returned coords: upscaled-image space → native
            # crop space → native frame. Flag the record so the
            # downstream save loop skips the usual sent→native scaling
            # (we already did the math here).
            if (
                "_error" not in parsed and parsed.get("found")
                and parsed.get("x") is not None and parsed.get("y") is not None
            ):
                try:
                    send_x = float(parsed["x"])
                    send_y = float(parsed["y"])
                except (TypeError, ValueError):
                    pass
                else:
                    crop_x = send_x * (crop_w / float(send_w)) if send_w > 0 else send_x
                    crop_y = send_y * (crop_h / float(send_h)) if send_h > 0 else send_y
                    parsed["x"] = int(round(crop_x + x0))
                    parsed["y"] = int(round(crop_y + y0))
                    parsed["_native_coords"] = True
                    parsed["_crop"] = {
                        "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                        "pred_x": pred[0], "pred_y": pred[1],
                        "send_w": send_w, "send_h": send_h,
                    }
            return idx, parsed

        with ThreadPoolExecutor(max_workers=concurrency) as ex:
            futures = [ex.submit(_retry_crop, idx) for idx in retry_targets]
            for fut in as_completed(futures):
                try:
                    idx, parsed = fut.result()
                    retry_results[idx] = parsed
                except Exception as exc:
                    log.warning("ai_tracer: ball_track phase-2 exception: %s", exc)
        n_retry_hits = sum(
            1 for p in retry_results.values()
            if "_error" not in p and p.get("found")
            and p.get("x") is not None and p.get("y") is not None
        )
        log.info(
            "ai_tracer: ball_track phase-2 retried %d frames; %d additional hits",
            len(retry_results), n_retry_hits,
        )

    # --- Save annotated images for every frame and build records ---
    output_dir.mkdir(parents=True, exist_ok=True)
    n_found = 0
    n_retry_found = 0
    consec_lost = 0
    first_lost_run_start: int | None = None
    for idx in sorted(frames_data):
        parsed1 = phase1_results.get(idx, {"_error": "missing"})
        parsed2 = retry_results.get(idx)
        # Prefer Phase 1 if it found the ball; else Phase 2 if it did.
        chosen = None
        via_retry = False
        if "_error" not in parsed1 and parsed1.get("found"):
            chosen = parsed1
        elif parsed2 is not None and "_error" not in parsed2 and parsed2.get("found"):
            chosen = parsed2
            via_retry = True
        elif "_error" not in parsed1:
            chosen = parsed1  # carries Claude's "not found" notes
        elif parsed2 is not None and "_error" not in parsed2:
            chosen = parsed2

        record: dict = {
            "frame": idx,
            "found": False,
            "x": None,
            "y": None,
            "confidence": None,
            "notes": None,
            "image_filename": None,
            "retry": False,
        }
        if chosen is not None:
            found_flag = bool(chosen.get("found"))
            record["found"] = found_flag
            record["confidence"] = str(chosen.get("confidence") or "").lower() or None
            record["notes"] = str(chosen.get("notes") or "")[:200] or None
            sx = chosen.get("x")
            sy = chosen.get("y")
            if found_flag and sx is not None and sy is not None:
                try:
                    sent_x = int(sx)
                    sent_y = int(sy)
                except (TypeError, ValueError):
                    sent_x = sent_y = None
                if sent_x is not None and sent_y is not None:
                    if chosen.get("_native_coords"):
                        # Phase 2 crop retries already translated to
                        # native-frame coords inside _retry_crop.
                        native_x = sent_x
                        native_y = sent_y
                    else:
                        # Phase 1: Claude saw a sent-w × sent-h image
                        # that may be a cropped ROI of the native
                        # frame. Translate sent → ROI → native:
                        #   roi-space x = sent_x * roi_w / sent_w
                        #   native x   = roi-space x + roi_x0
                        # When no ROI was applied, roi_x0/y0 = 0 and
                        # roi_w/h = native_w/h, which collapses to
                        # the previous direct sent → native scaling.
                        _jb, sw, sh, native_frame = frames_data[idx]
                        nh, nw = native_frame.shape[:2]
                        if roi is not None:
                            roi_x0, roi_y0, roi_x1, roi_y1 = roi
                            roi_w = roi_x1 - roi_x0
                            roi_h = roi_y1 - roi_y0
                        else:
                            roi_x0 = roi_y0 = 0
                            roi_w, roi_h = nw, nh
                        native_x = int(round(sent_x * roi_w / float(sw) + roi_x0))
                        native_y = int(round(sent_y * roi_h / float(sh) + roi_y0))
                    record["x"] = native_x
                    record["y"] = native_y
                    record["retry"] = via_retry

        # Always write a JPEG for this frame so the operator can see
        # what Claude was actually looking at, even when the ball was
        # not found. Annotated when found, plain otherwise. Also draw
        # the ROI rectangle so it's obvious which region of the full
        # frame was actually fed to Claude.
        _jb, sw, sh, native_frame = frames_data[idx]
        annotated = native_frame.copy()
        if roi is not None:
            rx0, ry0, rx1, ry1 = roi
            # Thin lime-green rectangle marking the cropped region.
            cv2.rectangle(annotated, (rx0, ry0), (rx1, ry1), (0, 0, 0), 4, cv2.LINE_AA)
            cv2.rectangle(annotated, (rx0, ry0), (rx1, ry1), (40, 220, 80), 2, cv2.LINE_AA)
        if record["found"] and record["x"] is not None and record["y"] is not None:
            ring_color = (0, 230, 255) if not record["retry"] else (255, 200, 0)
            cv2.circle(annotated, (record["x"], record["y"]), 22, (0, 0, 0), 5, cv2.LINE_AA)
            cv2.circle(annotated, (record["x"], record["y"]), 20, ring_color, 4, cv2.LINE_AA)
            cv2.circle(annotated, (record["x"], record["y"]), 4, ring_color, -1, cv2.LINE_AA)
        filename = f"{output_prefix}_f{idx:05d}.jpg"
        out_path = output_dir / filename
        ok = cv2.imwrite(
            str(out_path), annotated,
            [int(cv2.IMWRITE_JPEG_QUALITY), 88],
        )
        if ok:
            record["image_filename"] = filename
            if record["found"]:
                n_found += 1
                if via_retry:
                    n_retry_found += 1

        info["frames"].append(record)
        if record["found"]:
            consec_lost = 0
        else:
            consec_lost += 1
            if consec_lost == 3 and first_lost_run_start is None:
                first_lost_run_start = idx - 2

    info["n_frames_found"] = n_found
    info["n_frames_found_via_retry"] = n_retry_found
    info["first_lost_run_start"] = first_lost_run_start
    info["n_frames_clahe_enhanced"] = clahe_count
    info["ok"] = True
    log.info(
        "ai_tracer: ball_track — found ball in %d/%d frames; first_lost_run_start=%s",
        n_found, len(frame_indices), first_lost_run_start,
    )

    # --- Phase 3: precision refinement on found frames ---
    # Phase 1/2 already located the ball "near" its true position, but
    # at 1568×N a 5-pixel ball is easy to land "in the vicinity" rather
    # than ON. Re-query each found frame with a 250-px native crop
    # centered on the reported position so the ball occupies a much
    # larger share of the image — Claude can then pinpoint exact
    # pixels. Refined position is only accepted when it lands within
    # BALL_TRACK_REFINE_MAX_DELTA_PX of the original; bigger jumps
    # usually mean Claude latched onto a distractor in the crop.
    if BALL_TRACK_REFINEMENT_ENABLED and client is not None:
        refine_targets: list[tuple[int, tuple[int, int]]] = []
        for rec in info["frames"]:
            if not rec.get("found"):
                continue
            idx = rec["frame"]
            if idx not in frames_data:
                continue
            x = rec.get("x")
            y = rec.get("y")
            if x is None or y is None:
                continue
            refine_targets.append((int(idx), (int(x), int(y))))
        if refine_targets:
            refine_results: dict[int, dict] = {}
            with ThreadPoolExecutor(max_workers=concurrency) as ex:
                futures = []
                for idx, pos in refine_targets:
                    _jb, _sw, _sh, native_frame = frames_data[idx]
                    futures.append(ex.submit(
                        _refine_crop_call, idx, pos, native_frame,
                        BALL_TRACK_REFINE_CROP_NATIVE_SIZE, client, model,
                    ))
                for fut in as_completed(futures):
                    try:
                        idx, parsed = fut.result()
                        refine_results[idx] = parsed
                    except Exception as exc:
                        log.warning("ai_tracer: ball_track phase-3 exception: %s", exc)
            n_refined = 0
            n_refused = 0
            for rec in info["frames"]:
                idx = rec["frame"]
                refined = refine_results.get(idx)
                if not refined or "_error" in refined or not refined.get("found"):
                    continue
                new_x = refined.get("x")
                new_y = refined.get("y")
                if new_x is None or new_y is None:
                    continue
                try:
                    new_x = int(new_x); new_y = int(new_y)
                except (TypeError, ValueError):
                    continue
                dx = abs(new_x - rec["x"])
                dy = abs(new_y - rec["y"])
                if dx > BALL_TRACK_REFINE_MAX_DELTA_PX or dy > BALL_TRACK_REFINE_MAX_DELTA_PX:
                    n_refused += 1
                    continue
                rec["x"] = new_x
                rec["y"] = new_y
                rec["refined"] = True
                n_refined += 1
            info["n_frames_refined"] = n_refined
            info["n_frames_refine_refused"] = n_refused
            log.info(
                "ai_tracer: ball_track phase-3 — refined %d / refused %d "
                "of %d found frames",
                n_refined, n_refused, len(refine_targets),
            )

    return info


# Visual style for the final tracer-overlay render. Emulates the blue
# TV broadcast shot-tracer (Toptracer / ProTracer): a bright azure core
# stroke wrapped in a soft, blurred outer glow, tapering slightly toward
# the apex. Colors are BGR (OpenCV order).
TRACER_CORE_BGR = (255, 110, 40)         # bright broadcast blue (RGB 40,110,255)
TRACER_GLOW_BGR = (255, 170, 95)         # lighter blue, feeds the soft glow
TRACER_INNER_BGR = (255, 205, 150)       # pale-azure hot inner highlight
# Legacy aliases (kept so any external reference still resolves). The
# broadcast renderer no longer uses these directly.
TRACER_LINE_COLOR = TRACER_CORE_BGR
TRACER_LINE_HALO = (120, 40, 10)
# Tapered thickness: thicker at the resting-ball end of the line,
# narrower toward the apex / end-of-flight, so the line visually
# narrows as the ball flies away from the camera (broadcast tracer
# convention). Now scaled to frame height inside the renderer; these
# remain as the default taper ratio anchors.
TRACER_LINE_THICKNESS_START = 10
TRACER_LINE_THICKNESS_END = 1
TRACER_LINE_THICKNESS = TRACER_LINE_THICKNESS_START  # legacy alias
# Dash/gap constants kept for the classical tracer path; the AI
# editing-wizard renderer is now a continuous solid line so these
# are unused there.
TRACER_DASH_LEN = 14
TRACER_GAP_LEN = 10
TRACER_BALL_RING = (0, 230, 255)         # yellow — ball at current frame
TRACER_REST_RING = (255, 60, 0)          # blue — ball-at-rest marker

# Trajectory smoothing: a golf ball flies on a parabola, so we fit a
# quadratic in y vs frame and a line in x vs frame to the anchor
# points (rest position + every per-frame detection), then sample
# that fit at every integer frame to get the rendered tracer line.
# Anchors with residual > TRAJ_OUTLIER_PX after fit are dropped as
# misidentifications and the curve refits without them.
TRAJ_OUTLIER_PX = 80
TRAJ_OUTLIER_MAX_ITERS = 6
# How many frames before the impact frame the rest-position anchor
# sits. This was 2 -- the line began a beat before the swing struck.
# Now it starts ON the impact frame: the ball is at rest right up to
# the moment it is hit, so that is where and when the tracer begins,
# and the fit no longer has to reach two frames back to a point the
# flight model says nothing about.
REST_ANCHOR_FRAMES_BEFORE_IMPACT = 0


def _robust_quadratic_fit(
    anchors: list[tuple[int, int, int]],
    threshold_px: float = TRAJ_OUTLIER_PX,
    max_iters: int = TRAJ_OUTLIER_MAX_ITERS,
    pinned_indices: set[int] | None = None,
    weights: list[float] | None = None,
):
    """Fit y = a·f² + b·f + c and x = m·f + k to `anchors`
    (list of (frame, x, y)), iteratively dropping the anchor with the
    largest residual until every kept residual is ≤ threshold_px or
    fewer than 3 anchors remain.

    `pinned_indices` (e.g. {0} for the rest position) are excluded
    from outlier rejection — they're ground-truth anchors that the fit
    should always respect, even if their residual is large. They still
    contribute to the fit; they just can't be thrown out.

    `weights`, if provided, must be the same length as `anchors`. Used
    as the `w=` parameter to numpy's polyfit so high-confidence anchors
    can pull the curve toward themselves. Pinned anchors are typically
    weighted heavily so the fit passes through (or very near) them.

    Returns (x_coef, y_coef, rejected_indices_set) on success, or
    None when fewer than 3 anchors are usable or numpy is missing.
    """
    if not HAS_NP or len(anchors) < 3:
        return None
    pinned: set[int] = set(pinned_indices) if pinned_indices else set()
    rejected: set[int] = set()
    last_coefs = None
    for _ in range(max_iters):
        kept_idxs = [i for i in range(len(anchors)) if i not in rejected]
        if len(kept_idxs) < 3:
            break
        frames = np.array([anchors[i][0] for i in kept_idxs], dtype=float)
        xs = np.array([anchors[i][1] for i in kept_idxs], dtype=float)
        ys = np.array([anchors[i][2] for i in kept_idxs], dtype=float)
        if weights is not None:
            ws = np.array(
                [weights[i] for i in kept_idxs], dtype=float,
            )
            # polyfit chokes on all-zero weights; clamp to tiny positive
            ws = np.where(ws > 0, ws, 1e-3)
        else:
            ws = None
        try:
            y_coef = np.polyfit(frames, ys, 2, w=ws)
            # x quadratic on longer tracks: a full flight (ascent + apex
            # + descent) often reverses x direction in image coords —
            # forcing a straight-line x made the fit reject the descent
            # points as outliers. Short tracks keep the stabler linear x.
            x_deg = 2 if len(kept_idxs) >= 8 else 1
            x_coef = np.polyfit(frames, xs, x_deg, w=ws)
        except Exception:
            return None
        last_coefs = (x_coef, y_coef)
        x_pred = np.polyval(x_coef, frames)
        y_pred = np.polyval(y_coef, frames)
        residuals = np.sqrt((xs - x_pred) ** 2 + (ys - y_pred) ** 2)
        # Find the worst residual among NON-pinned anchors only — a
        # pinned anchor (the rest position) is allowed to have a large
        # residual without being thrown out.
        worst_local = -1
        worst_residual = -1.0
        for j, idx in enumerate(kept_idxs):
            if idx in pinned:
                continue
            r = float(residuals[j])
            if r > worst_residual:
                worst_residual = r
                worst_local = j
        if worst_local < 0:
            # All remaining anchors are pinned (or below threshold).
            return last_coefs[0], last_coefs[1], rejected
        if worst_residual > threshold_px and len(kept_idxs) > 3:
            rejected.add(kept_idxs[worst_local])
            continue
        return last_coefs[0], last_coefs[1], rejected
    # Loop fell out without converging — return the last successful fit
    # if it exists and we still have ≥3 anchors.
    kept_after = [i for i in range(len(anchors)) if i not in rejected]
    if last_coefs is None or len(kept_after) < 3:
        return None
    return last_coefs[0], last_coefs[1], rejected


def _bbox_of(boxes):
    """Union of (x0, y0, x1, y1) boxes, or None."""
    boxes = [b for b in boxes if b is not None]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _overlaps(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _visible_count(frame_idx, smoothed_points, reveal_sched) -> int:
    """How much of the line is shown on `frame_idx`.

    ONE RULE, TWO CALLERS. The frame loop reads it to composite onto
    the picture; the single pass reads it to draw the same prefix
    onto a transparent layer. Two copies of "how far has the tip
    got" is how an overlay and the clip it rides on come to disagree
    about where the ball is.

    With a reveal schedule the tip advances at the ball's own
    observed pace; without one it is plain frame gating. Returns a
    PREFIX LENGTH, because `visible` has always been a prefix of the
    smoothed points -- the schedule slices it and the fallback
    filters by a frame number that only ascends.
    """
    if not smoothed_points:
        return 0
    if reveal_sched is not None:
        _first, _last, _counts = reveal_sched
        if frame_idx < _first:
            return 0
        if frame_idx >= _last:
            return len(smoothed_points)
        return _counts[frame_idx - _first]
    if frame_idx >= smoothed_points[0][0]:
        n = 0
        for f, _x, _y in smoothed_points:
            if f > frame_idx:
                break
            n += 1
        return n
    return 0


class _TracerLayers:
    """The tracer's picture, built once and extended a segment at a time.

    WHY THIS EXISTS. `_draw_dashed_tracer` redrew the whole line on
    every frame: 106,151 `cv2.line` calls over one render, 222 per
    frame, plus a GaussianBlur and a fade map rebuilt from scratch
    each time. 56% of the render, and it is O(n^2) in the number of
    plotted points.

    IT NEVER HAD TO BE. `_fade` and `_core_t` read only
    `(offset_points + i) / full_n` -- a segment's ABSOLUTE position in
    the finished line. Nothing about a segment's appearance depends on
    where the head has got to, so frame N's picture is frame N-1's
    with one more segment on it. The layers are kept and extended; only
    the composite onto the live frame is per-frame work, because only
    the video underneath it changes.

    `visible` is always a PREFIX of the smoothed points -- the reveal
    schedule slices it, the fallback filters by a frame number that
    ascends -- so a prefix length is the whole state. That is what
    `draw(img, n)` takes.

    THE BLUR IS UPDATED IN PLACE, not recomputed. A Gaussian is local:
    a pixel of the result depends only on source within k//2, so
    re-blurring a rect grown by the kernel and keeping its middle is
    exactly what blurring the whole layer would have put there. The
    new segment covers a few tens of pixels, against a stroke that
    ends up spanning hundreds.
    """

    #: Read by the single pass to decide whether to make a screen
    #: layer at all. See `_BroadcastLayers.has_glow`.
    has_glow = True

    def __init__(self, h, w, pts_i, frames, full_n, base):
        self.ok = False
        if not HAS_NP or len(pts_i) < 2:
            return
        self.base = base
        self.full_n = full_n if (full_n and full_n > 1) else len(pts_i)
        self.pad = int(base * 8) + 12
        xs = [p[0] for p in pts_i]
        ys = [p[1] for p in pts_i]
        self.x0 = max(0, min(xs) - self.pad)
        self.y0 = max(0, min(ys) - self.pad)
        self.x1 = min(w, max(xs) + self.pad)
        self.y1 = min(h, max(ys) + self.pad)
        # ── AN EVEN BOX, BECAUSE ffmpeg WILL INSIST ───────────────
        #
        # The single pass crops the base picture to exactly this box
        # and screens the glow into it, and `crop` in a yuv420 chain
        # rounds its size DOWN to even -- chroma is subsampled, so
        # half a pixel is not a thing it can express. A 437-wide box
        # became a 436-wide crop and `blend` refused the two inputs:
        # "first input link top parameters (size 436x534) do not
        # match ... (size 437x534)".
        #
        # Fixed here rather than in the caller so the compositor and
        # the layer are the same box. Costs at most one row and one
        # column off a region that already carries eight times the
        # stroke width in padding.
        self.x1 -= (self.x1 - self.x0) % 2
        self.y1 -= (self.y1 - self.y0) % 2
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            return
        H, W = self.y1 - self.y0, self.x1 - self.x0
        self.shift = [(p[0] - self.x0, p[1] - self.y0) for p in pts_i]
        self.frames = list(frames)
        self.glow_raw = np.zeros((H, W, 3), np.uint8)
        self.glow = np.zeros((H, W, 3), np.uint8)
        self.line = np.zeros((H, W, 3), np.uint8)
        self.fade = np.zeros((H, W), np.float32)
        # The composite's two constants: what to keep of the frame, and
        # what to add. Both change only where a segment was added.
        self.inv = np.ones((H, W, 3), np.float32)
        self.premult = np.zeros((H, W, 3), np.float32)
        self.k = max(5, (int(base * 4) | 1))
        self.baked = 1          # segments are (i-1, i); none drawn yet
        self._g = None          # grouped runs, built once
        self.ok = True

    # ── a segment's fixed appearance ───────────────────────────────
    def _core_t(self, i):
        frac = max(0.0, min(1.0, i / float(self.full_n - 1)))
        return max(2, int(round(self.base * (1.50 + (0.50 - 1.50) * frac))))

    def _fade(self, i):
        gf = i / float(max(1, self.full_n - 1))
        if gf >= 0.35:
            return 1.0
        return 0.12 + 0.88 * (gf / 0.35)

    def _abucket(self, i):
        return max(0.2, min(1.0, round(self._fade(i) * 5) / 5.0))

    def _groups(self):
        """The same runs `_draw_dashed_tracer` builds, once.

        Consecutive segments sharing (alpha bucket, thickness) are ONE
        polyline. Per-segment `cv2.line` is not the same picture: it
        leaves a rounded cap at every sample joint, which reads as a
        beaded chain instead of a line. That is what the grouping was
        written to fix, and drawing it the cheap way here brought it
        straight back -- 127 levels of difference on the A/B.
        """
        if self._g is not None:
            return self._g

        def runs(key):
            out = []
            for i in range(1, len(self.shift)):
                if self.frames[i] - self.frames[i - 1] > 2:
                    out.append(None)        # a break, never joined
                    continue
                k = key(i)
                if out and out[-1] is not None and out[-1][0] == k \
                        and out[-1][1][-1] == i - 1:
                    out[-1][1].append(i)
                else:
                    out.append((k, [i]))
            return [g for g in out if g]

        self._g = (
            runs(lambda i: (self._abucket(i), self._core_t(i))),
            runs(lambda i: (self._abucket(i),
                            max(1, int(round(self._core_t(i) * 0.4))))),
        )
        return self._g

    def _gbox(self, idxs, pad):
        xs = [self.shift[i][0] for i in idxs] + [self.shift[idxs[0] - 1][0]]
        ys = [self.shift[i][1] for i in idxs] + [self.shift[idxs[0] - 1][1]]
        return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)

    def _poly(self, canvas, idxs, colour, thickness, upto):
        # Overlap one segment into the NEXT group, as the original
        # does: OpenCV's thick strokes have flat caps, so back-to-back
        # polylines on a curve leave a background wedge at every
        # boundary.
        ext = [i for i in idxs if i < upto]
        if not ext:
            return None
        _nx = ext[-1] + 1
        # NOT ACROSS A GAP. The original never could: the caller split
        # the points into runs before drawing, so the array simply had
        # no across-gap pair in it. This holds the whole list, so the
        # overlap has to check -- bridging the clipped apex is the flat
        # bar along the top of the screen that the gap rule exists to
        # prevent.
        if (_nx < min(len(self.shift), upto)
                and self.frames[_nx] - self.frames[_nx - 1] <= 2):
            ext.append(_nx)
        pts = np.array([self.shift[ext[0] - 1]]
                       + [self.shift[i] for i in ext], dtype=np.int32)
        cv2.polylines(canvas, [pts], False, colour, thickness, cv2.LINE_AA)
        return pts

    def _bake(self, n):
        """Bring the layers up to point index n (exclusive).

        Only the TAIL is redrawn: a group's picture is fixed, so
        everything before the last couple of groups is already right.
        Two groups rather than one because a polyline reaches one
        segment into its neighbour, so the join belongs to both.
        """
        if n <= self.baked:
            return
        core_g, inner_g = self._groups()
        lo = self.baked
        self.baked = n

        def touched(groups):
            # The group holding segment lo-1 and everything after it.
            # That is enough even though `_poly` reaches a segment
            # into its neighbour: the frame a new group's first
            # segment is baked, the previous group ends at exactly
            # lo-1 and is picked up here, so its highlight is
            # repainted over the new core's overlap.
            #
            # I widened this to lo-3 on a theory about those joins and
            # it changed nothing, because nothing was wrong: the
            # difference I was chasing was two H.264 encodes of the
            # same pixels. The drawing is identical at every prefix —
            # see `tracer_layers_test`.
            return [g for g in groups
                    if g[1][-1] >= lo - 1 and g[1][0] < n]

        _c, _i = touched(core_g), touched(inner_g)
        if not _c and not _i:
            return
        # ── THE TAIL IS REDRAWN, SO IT MUST FIRST BE ERASED ────────
        #
        # A group grows while it is the tail, so it is drawn again on
        # every frame until it is complete -- and `cv2.line` with
        # LINE_AA BLENDS with what is already there, so drawing the
        # same stroke twice is not drawing it once. Left alone it built
        # up: 110 levels against a cache that drew each group once.
        #
        # So the region is zeroed and everything in it drawn afresh.
        # The set is CLOSED first: a group that merely overlaps the box
        # would otherwise be redrawn with part of itself outside it,
        # over pixels it had already laid down -- the same accumulation
        # again, just moved. Growing the set until nothing new overlaps
        # makes the box exactly what is inside it. The curve passes
        # through any one group's box about once, so this settles at a
        # handful; in the worst case it is the whole line, which is
        # merely the old cost and still right.
        _pad = int(self.base * 3) + 8

        def _bx(g):
            return self._gbox(g[1], _pad)

        _sel = {id(g): g for g in (_c + _i)}
        _box = _bbox_of([_bx(g) for g in _sel.values()])
        if _box is not None:
            for _ in range(8):
                _add = [g for g in (core_g + inner_g)
                        if id(g) not in _sel and g[1][0] < n
                        and _overlaps(_bx(g), _box)]
                if not _add:
                    break
                for g in _add:
                    _sel[id(g)] = g
                _box = _bbox_of([_bx(g) for g in _sel.values()])
            H0, W0 = self.fade.shape[:2]
            zx0, zy0 = max(0, _box[0]), max(0, _box[1])
            zx1, zy1 = min(W0, _box[2]), min(H0, _box[3])
            if zx1 > zx0 and zy1 > zy0:
                self.line[zy0:zy1, zx0:zx1] = 0
                self.fade[zy0:zy1, zx0:zx1] = 0.0
                _ids = set(_sel)
                _c = [g for g in core_g if id(g) in _ids]
                _i = [g for g in inner_g if id(g) in _ids]
        box = [10 ** 9, 10 ** 9, -1, -1]

        def grow(pts, pad):
            if pts is None:
                return
            box[0] = min(box[0], int(pts[:, 0].min()) - pad)
            box[1] = min(box[1], int(pts[:, 1].min()) - pad)
            box[2] = max(box[2], int(pts[:, 0].max()) + pad)
            box[3] = max(box[3], int(pts[:, 1].max()) + pad)

        # The glow is per-segment in the original too, so it stays so.
        for i in range(max(1, lo), min(n, len(self.shift))):
            if self.frames[i] - self.frames[i - 1] > 2:
                continue
            a, b = self.shift[i - 1], self.shift[i]
            _t = self._core_t(i)
            _w = max(4, int(round(_t * 2.8)))
            cv2.line(self.glow_raw, a, b,
                     tuple(int(c * self._fade(i)) for c in TRACER_GLOW_BGR),
                     _w, cv2.LINE_AA)
            grow(np.array([a, b], dtype=np.int32), _w + 2)
        # CORES FIRST, THEN INNERS, which is the original's order and
        # the reason the highlight is never overpainted at a join.
        for (_a, t), idxs in _c:
            grow(self._poly(self.line, idxs, TRACER_CORE_BGR, t, n), t + 2)
        for (_a, t), idxs in _i:
            grow(self._poly(self.line, idxs, TRACER_INNER_BGR, t, n), t + 2)
        # The fade map, ascending alpha so an overlap keeps the higher
        # opacity -- again the original's rule.
        for (_a, t), idxs in sorted(_c, key=lambda g: g[0][0]):
            grow(self._poly(self.fade, idxs, float(_a), t + 6, n), t + 8)
        if box[2] < 0:
            return
        H, W = self.fade.shape[:2]
        bx0, by0 = max(0, box[0]), max(0, box[1])
        bx1, by1 = min(W, box[2]), min(H, box[3])
        if bx1 <= bx0 or by1 <= by0:
            return
        r = self.k // 2
        gx0, gy0 = max(0, bx0 - self.k), max(0, by0 - self.k)
        gx1, gy1 = min(W, bx1 + self.k), min(H, by1 + self.k)
        _b = cv2.GaussianBlur(self.glow_raw[gy0:gy1, gx0:gx1],
                              (self.k, self.k), 0)
        ix0, iy0 = max(bx0 - r, gx0), max(by0 - r, gy0)
        ix1, iy1 = min(bx1 + r, gx1), min(by1 + r, gy1)
        self.glow[iy0:iy1, ix0:ix1] = _b[iy0 - gy0:iy1 - gy0,
                                         ix0 - gx0:ix1 - gx0]
        _ll = self.line[by0:by1, bx0:bx1]
        _cov = _ll.max(axis=2).astype(np.float32) / 255.0
        _m = (_cov * self.fade[by0:by1, bx0:bx1])[..., None]
        self.inv[by0:by1, bx0:bx1] = 1.0 - _m
        self.premult[by0:by1, bx0:bx1] = _ll.astype(np.float32) * _m

    # ── THE SAME PICTURE, AS A LAYER RATHER THAN A COMPOSITE ──────
    #
    # `draw` blends the tracer onto a frame this process decoded. The
    # single pass does not decode anything: ffmpeg overlays the
    # tracer while it encodes the clip it was going to encode anyway.
    # So the two halves of what `draw` does come out separately, in
    # the forms ffmpeg's own filters take.
    #
    # BGR, NOT RGB. OpenCV's arrays are BGR and ffmpeg will read them
    # as `bgr24`/`bgra` directly, so there is no channel swap per
    # frame -- which at 1080p60 would be a copy of the whole box,
    # sixty times a second, to rearrange bytes neither end cares
    # about.
    def glow_bytes(self, n):
        """The glow, for a screen blend. No alpha: screen needs none."""
        if not self.ok:
            return None
        self._bake(max(2, int(n)))
        return self.glow.tobytes()

    def core_bytes(self, n, out=None):
        """The core and its alpha, for an ordinary overlay.

        `inv` is `1 - coverage*fade`, so the alpha the overlay wants
        is `255*(1 - inv)` -- the same number `draw` folds into its
        own arithmetic, read out instead of applied.
        """
        if not self.ok:
            return None
        self._bake(max(2, int(n)))
        H, W = self.fade.shape[:2]
        if out is None or out.shape != (H, W, 4):
            out = np.empty((H, W, 4), np.uint8)
        out[:, :, :3] = self.line
        np.multiply(1.0 - self.inv[:, :, 0], 255.0, out=self._abuf)
        np.clip(self._abuf, 0.0, 255.0, out=self._abuf)
        out[:, :, 3] = self._abuf.astype(np.uint8)
        return out

    @property
    def _abuf(self):
        """Scratch for the alpha, allocated once.

        A float array the size of the box, per frame, is the kind of
        allocation that does not show up in a profile as itself --
        it shows up as the whole render being slower than it should
        be.
        """
        if getattr(self, "_abuf_", None) is None:
            self._abuf_ = np.empty(self.fade.shape[:2], np.float32)
        return self._abuf_

    def draw(self, img, n):
        """Composite the first `n` points' tracer onto `img`."""
        if not self.ok or n < 2:
            return
        self._bake(n)
        xs = [p[0] for p in self.shift[:n]]
        ys = [p[1] for p in self.shift[:n]]
        H, W = self.fade.shape[:2]
        rx0 = max(0, min(xs) - self.pad)
        ry0 = max(0, min(ys) - self.pad)
        rx1 = min(W, max(xs) + self.pad)
        ry1 = min(H, max(ys) + self.pad)
        if rx1 <= rx0 or ry1 <= ry0:
            return
        roi = img[self.y0 + ry0:self.y0 + ry1, self.x0 + rx0:self.x0 + rx1]
        glow = self.glow[ry0:ry1, rx0:rx1]
        # Screen blend for the glow, exactly as before.
        cv2.bitwise_not(
            cv2.multiply(cv2.bitwise_not(roi), cv2.bitwise_not(glow),
                         scale=1.0 / 255.0),
            dst=roi)
        # And the core, with both halves of the alpha already folded in.
        roi[:] = (roi.astype(np.float32) * self.inv[ry0:ry1, rx0:rx1]
                  + self.premult[ry0:ry1, rx0:rx1]).astype(np.uint8)


class _BroadcastLayers:
    """One tapered ribbon, filled, straight alpha. No blur, no screen.

    WHAT TELEVISED COVERAGE ACTUALLY DRAWS: a single saturated band
    that is thick at the clubface and narrows to a few pixels at the
    ball, slightly transparent, antialiased, fading in over the first
    stretch so it does not sprout from the club as a hard-edged bar.
    No halo and no white inner core.

    WHY IT IS CHEAP, which is the other reason it exists. The glow
    is screened, and a screen blend cannot be done in yuv -- black
    there is Y=16 U=128 V=128, not zero, so an empty layer brightens
    the picture instead of leaving it alone. Going out to planar RGB
    and back is 5.23s of the glow's 12.90s, and the blend itself is
    the other 7.7s. A ribbon is ONE alpha layer over yuv420, which
    is the compositor the core already uses and the cheapest overlay
    ffmpeg has.

    THE GEOMETRY IS NOT ITS BUSINESS. Same points, same frames, same
    `full_n`, same breaks at a clipped apex, and the taper and the
    fade are anchored to the FULL line exactly as `_core_t` and
    `_fade` are -- so a point's appearance still does not depend on
    how far the tip has got, and the reveal is unchanged.

    REBUILT PER FRAME RATHER THAN EXTENDED, which is the one place
    this is less clever than `_TracerLayers`. A ribbon's two edges
    are offset curves, so an incrementally added quad shares an
    antialiased edge with the one before it and the seam shows where
    they blend twice. Refilling the visible prefix avoids that
    entirely, and it is affordable because a fill is proportional to
    the band's area and the band is thin: measured at well under
    what one Gaussian blur of the same box costs.
    """

    __slots__ = ("ok", "style", "bgr", "full_n", "pad", "x0", "y0", "x1",
                 "y1", "shift", "frames", "hw0", "hw1", "opacity",
                 "fade_frac", "fade_floor", "mask", "_rgba", "_n", "_runs")

    #: There is nothing to screen, so the single pass must not make a
    #: screen layer at all. An empty one still costs the blend.
    has_glow = False

    def __init__(self, h, w, pts_i, frames, full_n, base, style):
        self.ok = False
        if not HAS_NP or len(pts_i) < 2:
            return
        self.style = style
        self.bgr = tuple(int(c) for c in style.get("bgr", TRACER_CORE_BGR))
        self.opacity = float(style.get("opacity", 0.9))
        self.fade_frac = max(1e-3, float(style.get("fade_frac", 0.22)))
        self.fade_floor = float(style.get("fade_floor", 0.10))
        self.full_n = full_n if (full_n and full_n > 1) else len(pts_i)
        self.hw0, self.hw1 = tracer_style.scaled(style, h)
        # Padding is the widest the band gets, plus room for the
        # antialiased edge. Much less than the glow needs, which is
        # why this box is smaller and the overlay cheaper again.
        self.pad = int(math.ceil(max(self.hw0, self.hw1))) + 4
        xs = [p[0] for p in pts_i]
        ys = [p[1] for p in pts_i]
        self.x0 = max(0, min(xs) - self.pad)
        self.y0 = max(0, min(ys) - self.pad)
        self.x1 = min(w, max(xs) + self.pad)
        self.y1 = min(h, max(ys) + self.pad)
        # Even sides: see `_TracerLayers`. ffmpeg's `crop` rounds down
        # to even in a yuv420 chain and then refuses the mismatch.
        self.x1 -= (self.x1 - self.x0) % 2
        self.y1 -= (self.y1 - self.y0) % 2
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            return
        H, W = self.y1 - self.y0, self.x1 - self.x0
        self.shift = np.array([(p[0] - self.x0, p[1] - self.y0)
                               for p in pts_i], dtype=np.float64)
        self.frames = list(frames)
        self.mask = np.zeros((H, W), np.uint8)
        self._rgba = np.zeros((H, W, 4), np.uint8)
        self._rgba[:, :, 0] = self.bgr[0]
        self._rgba[:, :, 1] = self.bgr[1]
        self._rgba[:, :, 2] = self.bgr[2]
        self._n = -1
        self._runs = None
        self.ok = True

    # ── a point's fixed appearance, anchored to the whole line ─────
    def _frac(self, i):
        return max(0.0, min(1.0, i / float(self.full_n - 1)))

    def _hw(self, i):
        f = self._frac(i)
        return self.hw0 + (self.hw1 - self.hw0) * f

    def _alpha(self, i):
        f = self._frac(i)
        _fade = (1.0 if f >= self.fade_frac
                 else self.fade_floor
                 + (1.0 - self.fade_floor) * (f / self.fade_frac))
        return max(0.0, min(1.0, self.opacity * _fade))

    def _abucket(self, i):
        # THE BODY GETS EXACTLY THE CONFIGURED OPACITY. Quantising
        # the final alpha made 0.90 come out 0.875, so the number in
        # the style was not the number on the screen -- a setting
        # that lies by 3% is worse than one that is not offered.
        # Only the fade ramp is bucketed, into eight levels: fewer
        # and it beads, more and each band is a separate fill.
        f = self._frac(i)
        if f >= self.fade_frac:
            return self.opacity
        _fd = round((self.fade_floor + (1.0 - self.fade_floor)
                     * (f / self.fade_frac)) * 8) / 8.0
        return self.opacity * _fd

    def _contiguous(self):
        """Index spans with no gap in them, built once.

        The same rule every other path uses: more than two frames
        between samples is the clipped apex, and a band drawn across
        it is the flat bar along the top of the screen.
        """
        if self._runs is None:
            out, cur = [], [0]
            for i in range(1, len(self.shift)):
                if self.frames[i] - self.frames[i - 1] > 2:
                    out.append(cur)
                    cur = [i]
                else:
                    cur.append(i)
            out.append(cur)
            self._runs = [r for r in out if len(r) >= 2]
        return self._runs

    def _edges(self, span):
        """The band's two offset curves across one span of indices.

        The normal at a vertex is taken from a central difference, so
        the band's edges turn with the path instead of kinking at
        every sample.
        """
        p = self.shift[span]
        d = np.empty_like(p)
        if len(p) > 2:
            d[1:-1] = p[2:] - p[:-2]
        d[0] = p[1] - p[0]
        d[-1] = p[-1] - p[-2]
        _len = np.hypot(d[:, 0], d[:, 1])
        _len[_len < 1e-9] = 1e-9
        nx, ny = -d[:, 1] / _len, d[:, 0] / _len
        hw = np.array([self._hw(i) for i in span], dtype=np.float64)
        left = np.stack((p[:, 0] + nx * hw, p[:, 1] + ny * hw), axis=1)
        right = np.stack((p[:, 0] - nx * hw, p[:, 1] - ny * hw), axis=1)
        return left, right

    def _bake(self, n):
        """Refill the mask for the first `n` points."""
        n = max(0, min(int(n), len(self.shift)))
        if n == self._n:
            return
        self._n = n
        # Only what has been drawn can need erasing, and the prefix
        # only grows, so its own box covers everything from before.
        self.mask[:] = 0
        if n < 2:
            return
        # Ascending alpha, so where two bands touch the brighter wins
        # -- the rule the existing fade map already follows.
        _jobs = []
        for run in self._contiguous():
            _sp = [i for i in run if i < n]
            if len(_sp) < 2:
                continue
            # Split into alpha buckets, overlapping one vertex so the
            # bands meet instead of leaving a wedge between them.
            _start = 0
            for _k in range(1, len(_sp) + 1):
                _end = _k == len(_sp)
                if _end or self._abucket(_sp[_k]) != self._abucket(
                        _sp[_start]):
                    _seg = _sp[_start:_k + (0 if _end else 1)]
                    if len(_seg) >= 2:
                        _jobs.append((self._abucket(_sp[_start]), _seg))
                    _start = _k - 1 if not _end else _k
        for _a, _seg in sorted(_jobs, key=lambda j: j[0]):
            left, right = self._edges(_seg)
            poly = np.concatenate((left, right[::-1]), axis=0)
            # Eight fractional bits. Integer vertices make a fill's
            # edge step by a whole pixel, which on a near-vertical
            # band is exactly where the eye looks.
            cv2.fillPoly(self.mask,
                         [np.round(poly * 8.0).astype(np.int32)],
                         int(round(_a * 255)), cv2.LINE_AA, 3)

    # ── the two shapes the rest of the pipeline asks for ───────────
    def glow_bytes(self, n):
        """There is no glow. `has_glow` is the test; this is the net."""
        return None

    def core_bytes(self, n, out=None):
        """The ribbon as straight-alpha BGRA, for one `overlay`."""
        if not self.ok:
            return None
        self._bake(n)
        self._rgba[:, :, 3] = self.mask
        return self._rgba

    def draw(self, img, n):
        """The same picture, composited onto a decoded frame."""
        if not self.ok or n < 2:
            return
        self._bake(n)
        H, W = self.mask.shape[:2]
        _xs = self.shift[:n, 0]
        _ys = self.shift[:n, 1]
        rx0 = max(0, int(_xs.min()) - self.pad)
        ry0 = max(0, int(_ys.min()) - self.pad)
        rx1 = min(W, int(_xs.max()) + self.pad)
        ry1 = min(H, int(_ys.max()) + self.pad)
        if rx1 <= rx0 or ry1 <= ry0:
            return
        roi = img[self.y0 + ry0:self.y0 + ry1, self.x0 + rx0:self.x0 + rx1]
        a = (self.mask[ry0:ry1, rx0:rx1].astype(np.float32)
             / 255.0)[..., None]
        _col = np.array(self.bgr, dtype=np.float32)
        roi[:] = (roi.astype(np.float32) * (1.0 - a) + _col * a
                  ).astype(np.uint8)


def make_tracer_layers(h, w, pts_i, frames, full_n, base, style=None):
    """The layer object for a style. ONE PLACE DECIDES.

    Both the frame loop and the single pass call this, so a style is
    not something one of them can be drawing while the other is not.
    """
    _st = style if isinstance(style, dict) else tracer_style.get(style)
    if _st.get("kind") == "broadcast":
        return _BroadcastLayers(h, w, pts_i, frames, full_n, base, _st)
    return _TracerLayers(h, w, pts_i, frames, full_n, base)


def _draw_dashed_tracer(
    img,
    points: list[tuple[int, int]],
    *,
    total_points: int | None = None,
    start_thickness: int = TRACER_LINE_THICKNESS_START,
    end_thickness: int = TRACER_LINE_THICKNESS_END,
    offset_points: int = 0,
) -> None:
    """Draw a solid tapered polyline through `points`: drop shadow,
    soft glow, then a crisp core that FADES IN from the origin — the
    broadcast look (faint at the tee, solid toward the ball).
    No-op when fewer than 2 points are provided.

    `total_points` is the FULL final length of the polyline and
    `offset_points` is this run's starting index within it — both keep
    the taper and the fade anchored to the whole line while it builds
    frame-by-frame (and across gap-split runs).
    """
    if len(points) < 2:
        return
    h, w = img.shape[:2]
    full_n = total_points if (total_points and total_points > 1) else len(points)

    # Core stroke weight scales with frame height so the tracer reads the
    # same bold width at any resolution (broadcast lines are heavy). It
    # tapers from ~1.5x near the ball to ~0.5x at the apex so the line
    # thins as the ball flies away — the classic TV-tracer cue.
    base = max(3.5, h * 0.008)

    def _core_t(i: int) -> int:
        frac = max(0.0, min(1.0, (offset_points + i) / float(full_n - 1)))
        return max(2, int(round(base * (1.50 + (0.50 - 1.50) * frac))))

    # Fade-in over the first ~35% of the full line: near-transparent at
    # the resting ball, fully solid by a third of the flight.
    _FADE_SPAN = 0.35

    def _fade(i: int) -> float:
        gf = (offset_points + i) / float(max(1, full_n - 1))
        if gf >= _FADE_SPAN:
            return 1.0
        return 0.12 + 0.88 * (gf / _FADE_SPAN)

    pts_i = [(int(round(px)), int(round(py))) for px, py in points]
    xs = [p[0] for p in pts_i]
    ys = [p[1] for p in pts_i]

    if HAS_NP:
        # Padded ROI so the per-frame blur work stays cheap; covers the
        # shadow offset and the glow spread.
        glow_pad = int(base * 8) + 12
        x0 = max(0, min(xs) - glow_pad)
        y0 = max(0, min(ys) - glow_pad)
        x1 = min(w, max(xs) + glow_pad)
        y1 = min(h, max(ys) + glow_pad)
        if x1 > x0 and y1 > y0:
            roi = img[y0:y1, x0:x1]
            shifted = [(p[0] - x0, p[1] - y0) for p in pts_i]

            # --- Soft outer glow (screen blend), faded per segment ---------
            glow = np.zeros_like(roi)
            for i in range(1, len(shifted)):
                fcol = tuple(int(c * _fade(i)) for c in TRACER_GLOW_BGR)
                cv2.line(
                    glow, shifted[i - 1], shifted[i],
                    fcol, max(4, int(round(_core_t(i) * 2.8))),
                    cv2.LINE_AA,
                )
            k = max(5, (int(base * 4) | 1))  # odd kernel for GaussianBlur
            glow = cv2.GaussianBlur(glow, (k, k), 0)
            inv = cv2.multiply(
                cv2.bitwise_not(roi), cv2.bitwise_not(glow),
                scale=1.0 / 255.0,
            )
            cv2.bitwise_not(inv, dst=roi)

            # --- Crisp core on top, alpha-faded in buckets ------------------
            # Bright blue body + thin pale-azure centre highlight so the
            # stroke reads as a glossy tube. Segments are grouped into
            # opacity buckets and alpha-blended so the origin end is
            # genuinely translucent rather than just dimmer.
            buckets: dict[float, list[int]] = {}
            for i in range(1, len(shifted)):
                a = round(_fade(i) * 5) / 5.0
                buckets.setdefault(max(0.2, min(1.0, a)), []).append(i)
            # SOLID stroke: consecutive segments that share the same
            # (alpha bucket, thickness) are drawn as ONE polyline, and
            # the core pass fully completes before the highlight pass.
            # Per-segment cv2.line calls left a rounded cap at every
            # sample joint (and interleaved core/highlight overpainted
            # each other there), which read as a beaded "chain" instead
            # of one continuous line.
            def _runs_by(key_fn):
                groups: list[tuple[tuple, list[int]]] = []
                for i in range(1, len(shifted)):
                    k2 = key_fn(i)
                    if groups and groups[-1][0] == k2 and (
                        groups[-1][1][-1] == i - 1
                    ):
                        groups[-1][1].append(i)
                    else:
                        groups.append((k2, [i]))
                return groups

            def _poly(canvas, idxs, color, thickness):
                # Overlap one segment into the NEXT group: OpenCV's
                # thick strokes have flat caps, so back-to-back
                # polylines on a curve leave a background wedge at
                # every boundary — the last visible "tick" marks.
                ext = list(idxs)
                if ext[-1] + 1 < len(shifted):
                    ext.append(ext[-1] + 1)
                pts = np.array(
                    [shifted[ext[0] - 1]] + [shifted[i] for i in ext],
                    dtype=np.int32,
                )
                cv2.polylines(
                    canvas, [pts], False, color, thickness, cv2.LINE_AA,
                )

            def _abucket(i):
                return max(0.2, min(1.0, round(_fade(i) * 5) / 5.0))

            core_groups = _runs_by(lambda i: (_abucket(i), _core_t(i)))
            inner_groups = _runs_by(
                lambda i: (
                    _abucket(i), max(1, int(round(_core_t(i) * 0.4))),
                ),
            )
            # Render the full stroke on an OFFSCREEN layer, then
            # composite once with a per-pixel alpha (AA coverage x
            # fade). Any incremental blending on the live frame left
            # visible seams at group boundaries; overdraw on the
            # offscreen layer is invisible because compositing only
            # sees the finished stroke.
            line_layer = np.zeros_like(roi)
            for (_a, t), idxs in core_groups:
                _poly(line_layer, idxs, TRACER_CORE_BGR, t)
            for (_a, t), idxs in inner_groups:
                _poly(line_layer, idxs, TRACER_INNER_BGR, t)
            # AA-aware coverage of the stroke itself.
            cov = line_layer.max(axis=2).astype(np.float32) / 255.0
            # Fade values painted over the stroke area (wide, no AA —
            # coverage supplies the soft edges). Ascending order so an
            # overlap keeps the higher opacity.
            fade_map = np.zeros(roi.shape[:2], np.float32)
            for a in sorted({g[0][0] for g in core_groups}):
                for (a2, t), idxs in core_groups:
                    if abs(a2 - a) < 1e-6:
                        ext = list(idxs)
                        if ext[-1] + 1 < len(shifted):
                            ext.append(ext[-1] + 1)
                        pts = np.array(
                            [shifted[ext[0] - 1]]
                            + [shifted[i] for i in ext],
                            dtype=np.int32,
                        )
                        cv2.polylines(
                            fade_map, [pts], False, float(a), t + 6,
                        )
            m = (cov * fade_map)[..., None]
            roi[:] = (
                roi.astype(np.float32) * (1.0 - m)
                + line_layer.astype(np.float32) * m
            ).astype(np.uint8)
            return

    # numpy-less fallback: halo + core drawn directly, no shadow/alpha.
    for i in range(1, len(pts_i)):
        cv2.line(
            img, pts_i[i - 1], pts_i[i],
            TRACER_GLOW_BGR, _core_t(i) + 6, cv2.LINE_AA,
        )
    for i in range(1, len(pts_i)):
        cv2.line(
            img, pts_i[i - 1], pts_i[i],
            TRACER_CORE_BGR, _core_t(i), cv2.LINE_AA,
        )
    for i in range(1, len(pts_i)):
        it = max(1, int(round(_core_t(i) * 0.4)))
        cv2.line(
            img, pts_i[i - 1], pts_i[i],
            TRACER_INNER_BGR, it, cv2.LINE_AA,
        )


def flight_seconds_for_yardage(yards):
    """How long a carry of `yards` hangs in the air, in seconds.

    From the carry-time table the operator works to:

        200yd 6.2-6.8   175yd 5.6-6.1   150yd 5.0-5.4
        125yd 4.3-4.7   100yd 3.6-4.0    75yd 2.9-3.3

    Those midpoints sit on a straight line to within a twentieth of a
    second -- 3.1s at 75 yards, rising 0.0272s per yard -- so that is
    the whole model. It is a stand-in for a measurement: when the two
    cameras have both seen the shot the flight time is arithmetic off
    their clocks, and this is only for when they have not.

    Clamped either side, because a hole yardage can be missing, wrong,
    or a par 5.
    """
    try:
        y = float(yards)
    except (TypeError, ValueError):
        return None
    if y <= 0:
        return None
    return round(max(2.0, min(9.0, 3.1 + (y - 75.0) * 0.0272)), 2)


def predicted_landing(pts, fps, width, height, max_sec=12.0,
                      nominal_sec=3.5):
    """Where the tracked flight would come down, with nothing marked.

    A GUESS THE OPERATOR CAN DRAG, not an answer. The tracer editor is
    useless without an aim point -- there is no arc to look at and
    nothing to take hold of -- and "mark the landing on the green
    camera first" is a trip to another screen to answer a question the
    flight has already half-answered itself.

    THE MEASURED ANSWER, WHEN THE TRACK CAN GIVE ONE: continue the
    fitted parabola until the ball comes back DOWN to the height it was
    last seen at, which is the symmetric point of the flight's own
    curve. That point is ON the measured arc, which makes it the one
    guess that cannot look wrong -- the line drawn to it is exactly the
    line the measurement implies, and the operator is adjusting a real
    flight rather than correcting a fabrication.

    AND OTHERWISE, STILL A GUESS. Refusing was worse than guessing
    badly: a tracker that catches a dozen frames of a steep launch
    often measures no usable curvature at all -- the ball is close and
    fast and gravity has barely bent the image yet -- and the operator
    got a sentence instead of a handle, on the very swings that most
    needed one. So when the curvature is unusable, borrow one: pick the
    curvature that makes the rest of the flight last `nominal_sec`, and
    carry the measured direction and speed along it. Same shape, same
    launch, only the hang time assumed. When the ball is already
    falling there is no turn-over left to wait for, so it simply
    continues for a beat and lands.

    Returns (x, y), or None only when there is not enough track to have
    a direction at all.
    """
    import numpy as np

    if len(pts) < 2:
        return None
    _fps = float(fps or 30.0)
    f_a = pts[-1][0]
    win = list(pts[-60:])

    a = b = None
    vx0 = x_a = y_a = None
    if len(win) >= 6 and (win[-1][0] - win[0][0]) >= 8.0:
        t = np.array([p[0] - f_a for p in win], dtype=float)
        try:
            cy = np.polyfit(t, [float(p[2]) for p in win], 2)
            cx = np.polyfit(t, [float(p[1]) for p in win], 1)
            a, b = float(cy[0]), float(cy[1])
            vx0, x_a, y_a = float(cx[0]), float(cx[1]), float(cy[2])
        except Exception:  # noqa: BLE001
            a = b = None
    if a is None:
        # Too little to fit: the last hop is all the direction there is.
        _p, _q = win[-2], win[-1]
        _dt = float(_q[0] - _p[0]) or 1.0
        vx0 = (float(_q[1]) - float(_p[1])) / _dt
        b = (float(_q[2]) - float(_p[2])) / _dt
        x_a, y_a = float(_q[1]), float(_q[2])
        a = 0.0

    # y grows DOWNWARD in an image, so a ball under gravity has a > 0
    # and is still climbing while b < 0.
    if b < 0.0:
        # BORROWED CURVATURE when the measured one cannot turn the ball
        # over inside a plausible flight. -b/a is the time to come back
        # to this height, so the curvature that spends `nominal_sec`
        # doing it is -b/(nominal·fps).
        S = (-b / a) if a > 1e-6 else None
        if S is None or not (0.3 * _fps <= S <= max_sec * _fps):
            S = max(0.3 * _fps, min(max_sec * _fps, nominal_sec * _fps))
            a = -b / S
    else:
        # Already on the way down: nothing to wait for, so give it a
        # beat and put it where that lands.
        S = max(0.6 * _fps, min(max_sec * _fps, 1.2 * _fps))

    x = x_a + vx0 * S
    y = y_a + b * S + a * S * S

    # ON SCREEN, where it can be dragged: a handle off the edge of the
    # picture is no more use than no handle.
    m = 24.0
    x = max(m, min(float(width) - m, x))
    y = max(m, min(float(height) - m, y))

    # A GUESS ON TOP OF THE BALL IS NOT A GUESS. It happens on a shot
    # going almost straight up the frame: the symmetric point of that
    # flight is a few pixels from where the ball already is, and what
    # comes back is a dot rather than an arc. Send it on down the line
    # it was travelling instead -- a quarter of the picture, which is
    # about where a ball is when it reaches the horizon in a shot from
    # behind -- and let the operator pull it to the real spot.
    if math.hypot(x - x_a, y - y_a) < 0.08 * math.hypot(width, height):
        _v = math.hypot(vx0, b) or 1.0
        _reach = 0.25 * math.hypot(float(width), float(height))
        x = max(m, min(float(width) - m, x_a + (vx0 / _v) * _reach))
        y = max(m, min(float(height) - m, y_a + (b / _v) * _reach))
    return (round(x, 1), round(y, 1))


# HOW SMALL A STEP IS NOISE RATHER THAN MOTION, per axis, in pixels.
# A MOG2 centroid on a fading ball jitters about a pixel, so a chain
# whose last points move one or two is carrying no direction at all.
_STALL_STEP_PX = 2.0


def _join_tail(drawn: list, tail: list) -> list:
    """Hand over cleanly where the continuation begins.

    THE TAIL NOW STARTS EARLIER THAN THE CHAIN ENDS. `_drop_stalled_tail`
    throws away the trailing points that were not moving, so the
    continuation is measured from before them and its first frame
    lands inside the drawn chain. Appending it would put two points on
    the same frames -- the stalled ones the models just rejected AND
    the model's own -- and the renderer would draw a line out to each.

    The model's are the ones that were judged worth drawing, so the
    chain gives way to them.
    """
    if not tail:
        return list(drawn or [])
    _f0 = tail[0][0]
    return [q for q in (drawn or []) if q[0] < _f0] + list(tail)


def _drop_stalled_tail(pts: list) -> list:
    """The chain minus the trailing points that are not moving.

    THE LAST RELIABLE POINT IS NOT THE LAST POINT, and the tail models
    were the only ones that did not know it -- `bezier_continuation`
    has done this since it was written, for a flight whose blob was
    clipped by the frame edge and stopped moving while the ball went
    on.

    IT IS WORSE THAN A STALLED POSITION: it is a stalled DIRECTION.
    Measured on uploads 1082 and 1084, both ends of the chain sit at
    the noise floor for four or five frames and the x wobbles three
    pixels across them -- 1230,1230,1231,1231,1232,1233 on one,
    1373,1374,1374,1374,1375,1376 on the other. Fitting those in
    turns the hand-off heading from +90 degrees (still climbing) to
    -8 (already going right and down) on 1082, and from +83 to +3 on
    1084. A quarter turn, out of five points of jitter, and the
    continuation then leaves along it. That is the sharp turn at the
    top of every one of these clips.

    Never drops below two points, and never drops so much that there
    is no flight left to measure.
    """
    out = list(pts or [])
    n = 0
    while len(out) - n > max(2, len(out) // 2):
        a, b = out[-2 - n], out[-1 - n]
        if (abs(float(b[1]) - float(a[1])) <= _STALL_STEP_PX
                and abs(float(b[2]) - float(a[2])) <= _STALL_STEP_PX):
            n += 1
            continue
        break
    return out[:len(out) - n] if n else out


# HOW FAR APART THE TWO LEGS ARE HELD AT THE CREST, in pixels. This is
# the whole knob: raise it for a rounder top, lower it for a truer one.
# It is the distance stepped back along each leg from the vertex to
# place the fillet, so it is roughly the radius of the crest it draws.
# Measured on a 460px-leg spike: 40px takes a 80-degree vertex to 46,
# 80px takes it to 30 and reads as a proper top. Past that the cap
# below binds and nothing more happens.
CREST_BOW_PX = 90.0

# ...but never more than this share of the arc's own size, so a short
# tail is not given a crest wider than its flight.
_CREST_BOW_MAX_FRAC = 0.35   # ...of the SHORTER leg; see below
#
# 0.18 first, which on a real swing gave a 19px fillet: the predictive
# tail there BEGINS near the apex -- the tracked ball was followed most
# of the way up -- so the ascent side of the vertex is barely 100px of
# tail and the cap bound hard. A Bezier through (A, vertex, C) cannot
# overshoot the triangle those three make, so a larger share is still
# bounded by the legs themselves; it rounds more of the corner, not
# further from it.

# PAST THIS TURN, the crest reads as a corner rather than a top, and
# gets opened. Measured in degrees by `apex_sharpness`, which samples
# by distance along the line.
#
# TRIGGERED ON THE ANGLE, NOT ON THE SPEED. The first version fired
# when the drawn ball slowed below a pixel a frame, on the reasoning
# that a path whose speed reaches zero has a cusp. True, and it
# declines the case that actually gets complained about: rebuilt from
# a real swing's geometry -- a landing down on the green rather than
# back along the launch ray -- the ball keeps 1.2px a frame through a
# 40-degree crest. Sharp to the eye, and nowhere near stopped.
_CREST_MAX_TURN_DEG = 30.0

# ...AND the turn must be CONCENTRATED at one point rather than spread
# along the arc. See `apex_sharpness`. Without this the angle alone
# condemns good steep flights, which read ~40 degrees and are fine.
#
# SET FROM A REAL CLIP, NOT FROM THE TWO SYNTHETIC EXTREMES. A smooth
# parabola scores 0.33 and a hand-built spike 1.09, so 0.65 looked
# safely between them -- and the first real swing it met scored 0.64
# and was declined by a hundredth, on a tail whose drawn ball reached
# 0.00 px/frame. Field cases live in the middle, not at the ends.
_CREST_CONCENTRATION = 0.50

# A SECOND WAY IN, because concentration is a ratio and ratios are
# knife-edges. A drawn ball that comes to a complete stop has a cusp in
# space, full stop -- no real flight does that -- so a crest this slow
# is opened whatever the ratio says.
_CREST_DEAD_PX = 0.3


def _no(out, why, tail):
    """Decline, and say why where the caller will read it."""
    if isinstance(out, dict):
        out.update({"opened": False, "why": why})
    return tail


def open_crest(tail, bow_px: float = CREST_BOW_PX, out=None):
    """Hold the two legs apart where the drawn ball would otherwise stop.

    THE CUSP IS IN THE SPEED, NOT THE CURVE. `_ballistic_tail` solves
    along the flight and across it, and its across-axis starts at zero
    speed by definition -- so at the along-apex the ball's entire
    screen speed is |dv|/S, where dv is how far the landing sits across
    the launch ray. A tee camera looks down the hole, dv is small, and
    the measured speed at the crest reaches 0.00 px/frame: the path
    goes out along a ray and comes back down the same ray, converging
    to a point. That is a cusp in SPACE even though the curve is
    perfectly smooth in its parameter, which is why neither a different
    model nor a smoothing pass could touch it -- both were tried.

    Opening it means drawing a path the ball did not take. That is a
    decision, not a bug fix: a shot tracer is a drawing of a flight,
    and a drawing that reads as a spike is wrong even when it is
    faithful. So the licence is BOUNDED and it is spent only at the top.

        offset(u) = bow * tanh((u - u_c)/sigma) * sin^2(pi*u)

    along the normal to the flight at the crest, where u is the
    fraction of the way along the tail and u_c is the crest.

      - sin^2 is zero in VALUE and in SLOPE at both ends, so the
        hand-off still leaves exactly along the tracked ball and the
        landing is still exactly the landing. Neither measurement
        moves. This is the same guarantee `_shape_tail` relies on.
      - tanh is odd about the crest: the leg arriving is pushed one
        way, the leg leaving the other, so the two are held about
        `bow` apart instead of meeting at a point.
      - and at the crest itself tanh is zero but its SLOPE is not, so
        the ball now has a lateral speed exactly where it used to have
        none. That is what turns the vertex into a radius.

    Does nothing when the ball never slows enough to need it. Never
    raises; returns the original on anything it cannot read.
    """
    try:
        pts = [(int(p[0]), float(p[1]), float(p[2])) for p in (tail or [])]
    except (TypeError, ValueError, IndexError):
        return _no(out, "the tail could not be read as points", tail)
    n = len(pts)
    if n < 9 or bow_px <= 0:
        return _no(out, "too few points to fillet (%d)" % n, tail)

    # IS THERE A CORNER AT ALL? Measured the same way it is reported,
    # so the trigger and the number on the clip cannot disagree.
    _sharp = apex_sharpness(pts)
    if (_sharp.get("deg") or 0.0) <= _CREST_MAX_TURN_DEG:
        return _no(out, 'the arc already turns gently (%.0f\u00b0)'
                   % (_sharp.get('deg') or 0.0), tail)
    _conc = _sharp.get("concentration") or 0.0
    _slow = _sharp.get("min_speed_px")
    _dead = _slow is not None and _slow <= _CREST_DEAD_PX
    if _conc < _CREST_CONCENTRATION and not _dead:
        # Sharp, but the turn is SPREAD and the ball keeps moving --
        # that is a steep flight, not a corner, and bowing it would
        # damage a good arc. This is the check that matters: on angle
        # alone a perfectly smooth steep parabola reads 40 degrees and
        # would have been "repaired".
        return _no(out, 'the %.0f\u00b0 turn is spread along the arc, '
                   'not a corner (concentration %.2f)'
                   % (_sharp.get('deg') or 0.0, _conc), tail)

    # WHERE THE CORNER IS -- the sharpest point by the same measure
    # that decided there was one.
    #
    # THIS USED THE SLOWEST POINT, AND THE TWO ARE NOT THE SAME. On a
    # real swing's tail the slowest point sat at index 48 of 314, 96px
    # of travel from the hand-off, while the vertex was two hundred
    # points further on. The fillet would have been built in the wrong
    # place and sized off the wrong leg: a 17px bow where 60 was
    # wanted. The slowest point is the fallback, for a true cusp where
    # the sampler steps clean over the vertex and finds nothing.
    k = None
    _f_at = _sharp.get("at_frame")
    if _f_at is not None:
        k = next((i for i, q in enumerate(pts) if q[0] == _f_at), None)
    if k is None:
        _w = 3
        sp = []
        for i in range(n):
            a, b = pts[max(0, i - _w)], pts[min(n - 1, i + _w)]
            sp.append(math.hypot(b[1] - a[1], b[2] - a[2])
                      / max(1, b[0] - a[0]))
        k = min(range(n), key=lambda i: sp[i])
    # A crest at the very start or end is not a crest; it is the arc
    # running out of frames, and bowing there would tilt a measurement.
    if k < 2 or k > n - 3:
        return _no(out, "the sharpest point is at the very end of the "
                        "arc, which is the tail running out rather than "
                        "a crest", tail)

    # NEVER WIDER THAN THE SHORTER LEG.
    #
    # Measured against the whole arc first, which was wrong: on a
    # landing close to the hand-off the descent leg is a few dozen
    # pixels long, and a bow sized off the long ascent curled that
    # short leg into a hook. The licence has to fit the smaller of the
    # two things it is separating.
    _up = 0.0
    for a, b in zip(pts[:k], pts[1:k + 1]):
        _up += math.hypot(b[1] - a[1], b[2] - a[2])
    _dn = 0.0
    for a, b in zip(pts[k:], pts[k + 1:]):
        _dn += math.hypot(b[1] - a[1], b[2] - a[2])
    leg = min(_up, _dn)
    bow = min(float(bow_px), _CREST_BOW_MAX_FRAC * leg)
    if bow < 4.0:
        # Not enough room to open anything. Drawing a 2px kink in place
        # of a vertex is not an improvement, it is a different artefact.
        return _no(out, 'the shorter leg is only %.0fpx, no room to '
                   'fillet' % leg, tail)

    # ROUND THE CORNER, which is all this ever needed to be.
    #
    # Four shapes were tried before this one and every one of them was
    # a sideways OFFSET -- weighted by sin^2, by a Gaussian, by a held
    # tanh step, along one normal and then along each point's own. They
    # moved the legs about (up to 42px) and left the vertex exactly as
    # sharp, because shifting two lines sideways does not round the
    # place they meet. The pictures said so each time.
    #
    # A corner is rounded by a fillet: step back a fixed DISTANCE along
    # each leg from the vertex and replace what is between with a
    # quadratic Bezier through those two points, pulled by the vertex.
    #
    #     B(t) = (1-t)^2*A + 2(1-t)t*V + t^2*C
    #
    # It leaves A and arrives at C along the legs' own directions, so
    # there is no new corner at either join, and at t=0.5 it sits
    # halfway between V and the chord -- the vertex becomes an arc.
    #
    # BY DISTANCE, NOT BY FRAME COUNT. At the crest the ball crawls, so
    # a span of N frames there covers almost no ground; an earlier
    # attempt filleted +-2 frames and moved the line 1.4px.
    def _walk(start, step, want):
        i, acc = start, 0.0
        while 0 < i < n - 1 and acc < want:
            j = i + step
            acc += math.hypot(pts[j][1] - pts[i][1], pts[j][2] - pts[i][2])
            i = j
        return i

    i0 = _walk(k, -1, bow)
    i1 = _walk(k, +1, bow)
    if i1 - i0 < 4:
        return _no(out, 'the fillet span came out too short', tail)

    ax, ay = pts[i0][1], pts[i0][2]
    vx, vy = pts[k][1], pts[k][2]
    cx, cy = pts[i1][1], pts[i1][2]
    # NOT `out` -- that is the caller's record, and naming the working
    # list the same thing shadowed it, so every successful fillet
    # reported nothing at all. The decline paths worked, which made it
    # look like the fillet simply never fired.
    work = list(pts)
    span = float(i1 - i0)
    for j in range(i0 + 1, i1):
        t = (j - i0) / span
        w0, w1, w2 = (1 - t) ** 2, 2 * (1 - t) * t, t * t
        work[j] = (pts[j][0],
                  w0 * ax + w1 * vx + w2 * cx,
                  w0 * ay + w1 * vy + w2 * cy)
    res = [(f, int(round(x)), int(round(y))) for f, x, y in work]
    # BOTH NUMBERS, WHERE THEY EXIST. Everything downstream measures
    # the FINISHED tail, so the produce report and its log line can
    # only ever say how the crest came out -- never whether anything
    # was done to it, or how bad it was before. This is the one place
    # that holds both.
    _after = apex_sharpness(res)
    if isinstance(out, dict):
        # SO IT CAN BE SAID WHERE IT IS READ. The produce log is a
        # different logger with a different prefix, and asking an
        # operator to know that is not an answer.
        out.update({
            "opened": True,
            "before_deg": _sharp.get("deg"),
            "after_deg": _after.get("deg"),
            "fillet_px": round(bow, 1),
            "at": [int(round(vx)), int(round(vy))],
        })
    log.info(
        "tracer crest: opened a %.0f° vertex to %.0f° with a %.0fpx "
        "fillet at f%d (%.0f,%.0f) — turn was concentrated %.2f, now "
        "%.2f; the hand-off and the landing did not move",
        _sharp["deg"], _after.get("deg") or -1.0, bow, pts[k][0],
        vx, vy, _sharp.get("concentration") or -1.0,
        _after.get("concentration") or -1.0,
    )
    return res


# WHY THERE IS NO APEX REPAIR HERE, having tried two.
#
# The crest is sharp because the drawn ball STOPS there. Measured on a
# ballistic tail: 0.17px a frame at the top against 9px a frame at the
# hand-off, and 0.00 on the tighter cases. A path whose speed reaches
# zero has a cusp in SPACE even while the curve is perfectly smooth in
# its parameter, which is why both repairs failed and failed
# differently:
#
#   - Solving in screen x and y instead of along/across (so y may turn
#     over while x carries the ball through the top) declines in
#     exactly the cases that are sharp and matches the old model
#     everywhere else. No curve can hit both measured ends AND open the
#     crest: the horizontal spread that would round it is not in the
#     data.
#
#   - Smoothing the polyline near the crest moves it by a pixel or
#     three and sometimes makes the measurement worse. 3-point
#     averaging edits the PARAMETRISATION, and the parametrisation was
#     never the problem -- these tails are polynomials, already smooth
#     in their parameter.
#
# Opening the crest means bowing the descent leg away from the ascent
# leg: drawing a path the ball did not take, deliberately and within a
# stated bound. That is a product decision about what a tracer is for,
# not a modelling detail, so it is not made quietly here.


def _ballistic_tail(pts, target_xy, fps, width, height, max_sec=12.0,
                    land_frame=None):
    """Extend the tracked flight's own parabola to the landing.

    The blob detector loses the ball mid-flight, a long way short of the
    ground. The landing is known -- marked on the green camera and
    mapped into this frame, or dragged there by the operator -- so the
    gap between them is not a guess about WHERE, only about HOW. And
    how is not a free choice: the ball is in the air, so the arc has to
    be the one gravity draws, continuing the one already measured.

    MEASURED IN THE FLIGHT'S OWN FRAME, not in the screen's. Fit the
    tracked points, take the velocity at the hand-off, and turn the
    picture so that velocity points along one axis:

        ALONG  the ball leaves at the speed it was measured at and
               slows as it flies away from the camera, arriving at the
               landing exactly when the clocks say it lands.
        ACROSS the ball starts with no sideways speed at all -- across
               is defined by where it was going -- so this is a pure
               parabola, curvature alone, and its curvature is whatever
               brings it to the landing.

    Which means the arc LEAVES ALONG THE TRACK by construction: there
    is nothing in the model that can put a corner at the hand-off, and
    the whole shape is one parabola hung on the direction the ball was
    already travelling. Turning the picture is also what makes it work
    on shots that go up the frame rather than across it. Solving in
    screen x, as this did, divides by a horizontal speed that is nearly
    zero on exactly those shots -- and refuses outright whenever the
    landing sits behind the ball in x, which is common enough on a
    camera looking down the line, and every one of those refusals
    dropped the tracer to a fallback curve.

    HOW LONG IS LEFT IS USUALLY NOT A GUESS AT ALL. Both cameras stamp
    wall-clock, so when the landing frame is known we know the exact
    instant the ball came down, and the exact instant of the last
    tracked point; S is the difference. Failing that, the distance to
    the landing over the measured speed.

    Returns [(frame, x, y), ...] not including the starting point, or
    None when the measurement cannot support it -- a landing BEHIND the
    ball along its own direction of travel, mostly, which is not an
    extension of anything. The caller draws an arc through it instead.
    """
    import numpy as np

    if not target_xy or len(pts) < 4:
        return None
    # SEE _drop_stalled_tail. Five points of centroid jitter at the top
    # of the climb were setting the hand-off heading.
    pts = _drop_stalled_tail(pts)
    if len(pts) < 4:
        return None
    tx, ty = float(target_xy[0]), float(target_xy[1])
    f_a = pts[-1][0]

    # THE WHOLE TRACKED FLIGHT, not the tail of it. The flight is one
    # parabola, so every point measures the same motion, and a short
    # lever arm is what ruins a fit. Over a track with ~1px of jitter,
    # fitting the last dozen points misses the curvature by about half;
    # thirty of them miss it by four percent.
    win = list(pts[-60:])
    if len(win) < 6:
        return None
    t = np.array([p[0] - f_a for p in win], dtype=float)
    if t[-1] - t[0] < 8.0:
        return None
    try:
        cy = np.polyfit(t, [float(p[2]) for p in win], 2)
        cx = np.polyfit(t, [float(p[1]) for p in win], 2)
    except Exception:  # noqa: BLE001
        return None
    # Leave from the FITTED position and the FITTED velocity at the
    # hand-off, not from the raw last detection: that point carries the
    # same jitter as every other one, and here it would be baked into a
    # solve that runs for the rest of the flight.
    x_a, y_a = float(cx[2]), float(cy[2])
    vx0, vy0 = float(cx[1]), float(cy[1])
    _v = math.hypot(vx0, vy0)
    if _v < 0.4:
        return None
    ux, uy = vx0 / _v, vy0 / _v      # along the flight
    nx, ny = -uy, ux                 # across it

    # The landing, in the flight's frame.
    dxt, dyt = tx - x_a, ty - y_a
    du = dxt * ux + dyt * uy         # how far ahead it is
    dv = dxt * nx + dyt * ny         # how far to the side

    _fps = float(fps or 30.0)
    _lo, _hi = 0.15 * _fps, max_sec * _fps
    # A MEASURED DURATION IS NOT A GUESS AND GETS A LONGER LEASH. Both
    # Pis stamp wall-clock, so when the landing frame is known the
    # flight time is arithmetic -- and the cap exists only to catch
    # nonsense. Eight seconds caught a real one: a tee shot 252 frames
    # in the air at 30fps came to 8.4s and was refused.
    if land_frame is not None:
        _hi = max(_hi, 20.0 * _fps)

    S = None
    if land_frame is not None:
        _s = float(land_frame) - float(f_a)
        if _lo <= _s <= _hi:
            S = _s
    if S is None:
        # NO CLOCK, so the duration has to be derived, and best from the
        # thing measured best. Horizontal speed is a slope over the
        # whole track and the target's x says how far there is to go,
        # so x is the clock whenever x carries a real share of the
        # motion -- and then ITS ANSWER STANDS. An implausible one is a
        # REFUSAL, not a reason to go asking something else: if the
        # horizontal says the ball needs a minute to reach that target,
        # the target is wrong, and a second opinion that likes it is
        # how a bad calibration gets drawn confidently.
        if abs(vx0) > 1e-3 and abs(vx0) >= 0.25 * _v:
            _s = (tx - x_a) / vx0
            if not (_lo <= _s <= _hi):
                return None
            S = _s
        else:
            # x cannot time it -- a shot going straight up the frame --
            # so dividing by it would be dividing by noise. The
            # distance along the flight over the speed along it, and
            # failing that the vertical: the ball is on its way UP past
            # a landing barely above it, so the distance left is tiny
            # and the time left is not.
            for _s in (du / _v if du > 1.0 else None,
                       _vertical_time(cy, y_a, ty)):
                if _s is not None and _lo <= _s <= _hi:
                    S = _s
                    break
    if S is None:
        return None

    n = int(round(S))
    if n < 2:
        return None

    # ALONG: leaves at the measured speed and reaches the landing at S.
    # A ball in the air is a quadratic here too -- gravity has a
    # component along the flight as well as across it -- so this is the
    # physical model and on an ordinary shot it is exact:
    #
    #     a(s) = v·s + qa·s²,  qa = (du - v·S) / S²
    #
    # It is allowed to turn over. On a steep shot seen from behind the
    # ball really does climb away and come back down the same line, and
    # a model forbidden from doing that has to bend sideways instead.
    qa = (du - _v * S) / (S * S)

    # ACROSS: no initial speed by definition -- across is defined by
    # where the ball was going -- so a pure parabola whose curvature is
    # whatever reaches the landing.
    #
    # THE BALL MAY NOT RISE INTO THE GROUND. Gravity's component across
    # the flight is `ux` (the across-axis is the flight turned a
    # quarter turn, so straight down projects onto it by exactly that),
    # so a falling arc has `dv` on the same side. A landing on the
    # other side would draw a ball curving upward for the whole of its
    # flight: the mark or the calibration is wrong, and a confident arc
    # drawn from it would hide that.
    if dv * ux < -1.0:
        return None
    qv = dv / (S * S)

    # THE ARC MAY NOT DOUBLE BACK HORIZONTALLY. A golf ball travels one
    # way across the frame until it lands; a fit over a noisy window
    # has no such scruples, and a quadratic asked to absorb the
    # perspective decay of a ball flying away bends so hard it comes
    # back on itself. That is the hairpin, and it is a horizontal
    # thing: vertically the arc MUST be free to turn over, which is
    # what a flight does.
    _dirx = 1.0 if (tx - x_a) >= 0 else -1.0
    _guard_x = abs(tx - x_a) > 4.0

    # The decay alternative, for when the quadratic drags x backwards:
    #
    #     a(s) = du·(1 - (1 - s/S)^k),  k = v·S/du
    #
    # which starts at 0 with slope v, ends exactly on du, and is
    # monotone for any k > 0 -- so it cannot reverse, by construction
    # rather than by a guard.
    _k = (_v * S) / du if abs(du) > 1e-6 else 0.0

    out = []
    for _model in ("quadratic", "decay"):
        if _model == "decay" and not (0.05 < _k < 40.0):
            return None
        out, px, _bad = [], x_a, False
        for i in range(1, n + 1):
            s = float(i)
            if _model == "decay":
                # Clamped at zero because n is S ROUNDED: on a flight of
                # 224.6 frames the last step is 225, the base goes
                # slightly negative, and a negative base to a fractional
                # power is a complex number in Python -- which surfaces
                # later as a comparison between an int and a complex, a
                # long way from here.
                a_s = du * (1.0 - max(0.0, 1.0 - s / S) ** _k)
            else:
                a_s = _v * s + qa * s * s
            v_s = qv * s * s
            bx = x_a + ux * a_s + nx * v_s
            by = y_a + uy * a_s + ny * v_s
            if _guard_x and (bx - px) * _dirx < -0.5:
                _bad = True
                break
            px = bx
        # OFF THE TOP IS NOT THE END OF THE FLIGHT. On a wedge from a
        # camera this close behind, the ball leaves the frame on the way
        # up, spends a second or two out of view, and comes back down to
        # a green near the horizon.
        #
        # THE POINTS OUT OF VIEW ARE KEPT. They used to be dropped, on
        # the reasoning that nothing can be drawn there -- but the
        # renderer joins consecutive points with a straight segment, and
        # dropping the middle of the flight does not remove it, it
        # replaces it with a chord. Measured on upload 68 swing 1: the
        # ball left the top at f595 and came back at f730, and the line
        # ran up to the edge, jogged 34px sideways along it, and came
        # back down -- the unnatural wiggle at the top of the frame,
        # drawn between two points a hundred and thirty-five frames
        # apart. Kept, the segment is geometrically the real flight and
        # OpenCV clips it at the frame edge, so the line simply leaves
        # the picture and returns.
            out.append((f_a + i, int(round(bx)), int(round(by))))
        if not _bad:
            break
    if _bad or len(out) < 2:
        return None
    return out


def _vertical_time(cy, y_a, ty):
    """Frames until the ball falls back to the landing's height.

    From the vertical fit alone: y grows DOWNWARD in an image, so a ball
    under gravity has a positive curvature and

        a·S² + b·S + (y_a - ty) = 0

    has two roots -- the ball passing that height on the way up, and
    passing it again on the way down. The descending one is the answer;
    the other is a moment the ball is about to have.

    Returns None when the fit has no downward curvature to solve with,
    or when the arc tops out above the landing and never gets down to
    it -- which means the measurement disagrees with the mark, and
    believing it anyway draws a line that stops in mid-air.
    """
    a, b = float(cy[0]), float(cy[1])
    if a <= 1e-6:
        return None
    disc = b * b - 4.0 * a * (y_a - ty)
    if disc < 0:
        return None
    return (-b + math.sqrt(disc)) / (2.0 * a)


# HOW BIG THE CONTINUATION'S ARC IS, as a share of how far the ball
# would travel if it kept its measured speed for the whole flight.
#
# IT SETS THE HAND-OFF, which is what the eye reads as the tracer
# "taking over". Measured on d3prod-1082: a tail with 140 frames to
# cover a 464px arc averages 3.3px a frame against a hand-off of
# 15.5, so the drawn ball decelerated fivefold the instant the model
# took over. 0.35 was that. 0.60 makes the same flight a 671px arc at
# 4.8px a frame, with the crest at y=99 instead of y=195 -- the ball
# climbs most of the way out of the picture, which is where a struck
# ball goes, and the turn happens near the top edge rather than in
# open sky in the middle of the frame.
#
# IT DOES NOT BROADEN THE TURN ITSELF, and raising it hoping for that
# is chasing the wrong number: the heading swing at the crest comes
# from the launch and arrival directions being nearly opposite, and
# goes UP with a longer arc (66 degrees a frame at 0.35, 73 at 0.60)
# because the head is moving faster through it. What it buys is the
# hand-off and the height.
#
# 0.85, BECAUSE 0.60 STILL CRESTED INSIDE THE PICTURE. At y=62 the
# turn was at the top of the frame but still in it, and a turn you
# can see on a ball struck straight away from the camera is a
# hairpin whatever its radius -- the two legs overlap because the
# flight really does come back down beside itself. At 0.85 the crest
# is off the top: the line leaves the picture and returns, which is
# what the eye reads as a ball going up. The points above the frame
# are kept and OpenCV clips the segments, so nothing is drawn along
# the edge -- see the note in the loop below.
ARC_REACH_FRAC = 0.85
# Caps, as shares of the frame's longer side. The reach above is
# allowed to want more than the picture can hold; these are what
# actually bound the drawing. At 0.9/0.5 the old factor saturated at
# 0.53, so raising it past that did nothing at all.
ARC_SPAN_CAP_FRAC = 1.40
ARC_HANDLE_CAP_FRAC = 0.70


# HOW LONG A FLIGHT THE MEASURED CURVATURE MAY BE CARRIED ACROSS, in
# frames. A fitted second derivative enters the answer as 0.5·a·S², so
# the error in `a` is magnified by half the square of the flight: over
# 212 frames that is 22,472x, and a chain of 34 points with a pixel of
# jitter cannot support it. 90 frames is 1.5s at 60fps -- long enough
# to cover the join and the first part of the climb, which is what
# this model is for, and short enough that the magnification is 4,050
# rather than 22,472.
#
# NOT A MEASURED NUMBER. It is a floor under a known failure. The
# input dump in `_extend_to_target` exists to replace it with one.
_CURVED_MAX_FRAMES = 90


def _curved_tail(pts, target_xy, fps, width, height, land_frame=None):
    """Continue the chain's own CURVATURE, not just its direction.

    THE CHAIN IS ALREADY TURNING WHEN THE TRACK ENDS. A shot that
    slices is bending throughout, and the measured points show it --
    on upload 1082 the chain reports 4.34px of bend over 34 points.
    Both other models throw that away. `_arc_tail` takes a linear
    regression of the tail, which is a straight tangent by
    construction, so the drawn line leaves straight and only turns at
    the end; `_ballistic_tail` does fit a quadratic, but then solves
    for its own curvature from the landing and discards the measured
    one. Either way the continuation stops slicing at the hand-off and
    starts again later, which is the kink an operator sees as "the
    tracer looks straighter until the turn".

    A chain measures three things, not two: where the ball is, where
    it is going, and how it is turning. Match all three and the join
    is invisible -- the drawn line carries on bending exactly as the
    measured one was.

        x(s) = x0 + vx·s + ½·ax·s² + kx·s³

    x0, vx and ax come from a quadratic fit of the track. kx is the
    only free term and it is set by the landing:

        kx = (tx - x0 - vx·S - ½·ax·S²) / S³

    A CUBIC CORRECTION IS THE RIGHT SHAPE for this because s³ is
    negligible early and dominant late: the first part of the tail
    follows the measurement almost exactly, and the pull toward the
    landing arrives gradually over the rest. A quadratic correction
    would bend it from the first frame, which is the thing being
    fixed.

    No easing. One point per frame of real time, so the pacing is
    whatever the model gives -- slowing into the apex and picking up
    after it, because that is what the physics does.

    Returns [(frame, x, y), ...] after the starting point, or None.
    """
    import numpy as np

    if not target_xy or len(pts) < 6:
        return None
    pts = _drop_stalled_tail(pts)          # see _ballistic_tail
    if len(pts) < 6:
        return None
    tx, ty = float(target_xy[0]), float(target_xy[1])
    f_a = pts[-1][0]

    # THE WHOLE TRACKED FLIGHT, for the same reason _ballistic_tail
    # uses it: curvature is a second derivative and a short lever arm
    # is what ruins one. Over a track with ~1px of jitter, fitting a
    # dozen points misses the curvature by about half.
    win = list(pts[-60:])
    if len(win) < 8:
        return None
    t = np.array([p[0] - f_a for p in win], dtype=float)
    if t[-1] - t[0] < 10.0:
        return None
    try:
        cx = np.polyfit(t, [float(p[1]) for p in win], 2)
        cy = np.polyfit(t, [float(p[2]) for p in win], 2)
    except Exception:  # noqa: BLE001
        return None
    x0, y0 = float(cx[2]), float(cy[2])
    vx, vy = float(cx[1]), float(cy[1])
    ax, ay = 2.0 * float(cx[0]), 2.0 * float(cy[0])
    if math.hypot(vx, vy) < 0.4:
        return None

    _fps = float(fps or 30.0)
    S = None
    if land_frame is not None:
        _s = float(land_frame) - float(f_a)
        if 4.0 <= _s <= 20.0 * _fps:
            S = _s
    if S is None:
        _L = math.hypot(tx - x0, ty - y0)
        _v = math.hypot(vx, vy)
        if _v > 0.05:
            _s = _L / _v
            if 4.0 <= _s <= 20.0 * _fps:
                S = _s
    if S is None:
        return None

    kx = (tx - x0 - vx * S - 0.5 * ax * S * S) / (S ** 3)
    ky = (ty - y0 - vy * S - 0.5 * ay * S * S) / (S ** 3)

    # THE CORRECTION MUST NOT RUN THE EARLY FLIGHT. The whole claim of
    # this model is that the first part of the tail is the measurement
    # carried on; if the cubic term already dominates a quarter of the
    # way in, the landing disagrees with what was measured and this is
    # not the model to reconcile them -- the arc is.
    _q = S / 4.0
    _meas = math.hypot(vx * _q + 0.5 * ax * _q * _q,
                       vy * _q + 0.5 * ay * _q * _q)
    _corr = math.hypot(kx * _q ** 3, ky * _q ** 3)
    if _meas < 1.0 or _corr > 0.6 * _meas:
        return None

    n = int(round(S))
    if n < 2:
        return None
    out = []
    for i in range(1, n + 1):
        s = float(i)
        bx = x0 + vx * s + 0.5 * ax * s * s + kx * s ** 3
        by = y0 + vy * s + 0.5 * ay * s * s + ky * s ** 3
        # Kept when out of view, for the reason _ballistic_tail gives:
        # dropping the middle of a flight replaces it with a chord.
        out.append((f_a + i, int(round(bx)), int(round(by))))
    if len(out) < 2:
        return None
    return out


def _arc_tail(pts, target_xy, fps, width, height, land_frame=None):
    """A smooth arc from the last tracked point to the landing.

    THE CONTINUATION IS NEVER ALLOWED A CORNER. What the MOG2 track
    shows is the ball; the continuation is a drawing of the rest of the
    same flight, so it has to leave the last tracked point along the
    direction the ball was ALREADY travelling, arc over, and come down
    on the landing. Anything that starts at an angle to the track reads
    as two lines stuck together.

    A CUBIC WITH BOTH ENDS AIMED, because the geometry cannot be relied
    on to be convenient. The obvious constructions -- a parabola through
    the chord, a quadratic with a control point along it -- can only
    leave along the ball's direction while the landing is somewhere
    ahead of it. It often is not: a marked landing can sit behind the
    ball horizontally (a shot that turns over in this view, an aim point
    dragged back across the frame), and every one of those drew the
    corner in the screenshots. A cubic has a handle at each end:

        P1 = A + v̂·d,   P2 = B - â·d

    so it leaves along the measured velocity v̂ WHATEVER the landing
    does, and arrives along â -- down and forward, the way a ball
    arrives -- so the descent looks like a descent rather than a line
    running into a dot. Both handles are a bounded fraction of the
    distance, which is what stops a cubic looping.

    Returns [(frame, x, y), ...] after the starting point, or None.
    """
    if not target_xy or len(pts) < 2:
        return None
    pts = _drop_stalled_tail(pts)          # see _ballistic_tail
    if len(pts) < 2:
        return None
    tx, ty = float(target_xy[0]), float(target_xy[1])
    f_a, x_a, y_a = pts[-1][0], float(pts[-1][1]), float(pts[-1][2])

    # The ball's velocity at the hand-off, over as long a lever arm as
    # the track allows -- a two-point difference is jitter, not a
    # direction, and this direction is the whole point.
    win = list(pts[-12:])
    if len(win) >= 4:
        n_w = len(win)
        t0 = float(win[0][0])
        _ts = [float(q[0]) - t0 for q in win]
        _tm = sum(_ts) / n_w
        _den = sum((t - _tm) ** 2 for t in _ts) or 1.0
        vx0 = sum((t - _tm) * float(q[1]) for t, q in zip(_ts, win)) / _den
        vy0 = sum((t - _tm) * float(q[2]) for t, q in zip(_ts, win)) / _den
    else:
        vx0 = float(pts[-1][1]) - float(pts[-2][1])
        vy0 = float(pts[-1][2]) - float(pts[-2][2])
    _v = math.hypot(vx0, vy0)
    if _v < 1e-6:
        return None
    vux, vuy = vx0 / _v, vy0 / _v

    L = math.hypot(tx - x_a, ty - y_a)
    if L < 8.0:
        return None

    _fps = float(fps or 30.0)
    # HOW LONG IT IS IN THE AIR. The clocks first -- that is measured --
    # then the time the ball's own speed says it needs, then a plain
    # second and a half.
    S = None
    if land_frame is not None:
        _s = float(land_frame) - float(f_a)
        if 4.0 <= _s <= 20.0 * _fps:
            S = _s
    if S is None and _v > 0.05:
        _s = L / _v
        if 4.0 <= _s <= 20.0 * _fps:
            S = _s
    if S is None:
        S = 1.5 * _fps
    n = int(round(max(4.0, min(20.0 * _fps, S))))

    # HOW A BALL ARRIVES: falling, still going the way it was going.
    # Mostly down, with a little of the ball's own horizontal travel, so
    # the last part of the arc drops onto the landing instead of sliding
    # into it sideways.
    # Mostly down, but carrying a good share of the direction the shot
    # is actually travelling: a landing that arrives straight down turns
    # the last part of the arc into a plunge, which is the one place a
    # smooth curve still reads as bent.
    _ax = (tx - x_a) / L * 0.9
    _ay = (ty - y_a) / L * 0.9 + 1.0
    _al = math.hypot(_ax, _ay) or 1.0
    _ax, _ay = _ax / _al, _ay / _al

    # HANDLE LENGTHS COME FROM THE FLIGHT, NOT FROM THE CHORD. A
    # fraction of the distance to the landing looks reasonable and is
    # wrong in the case that matters: when the landing sits close to
    # where the ball was last seen but the clocks say it is eight
    # seconds in the air, the ball goes a long way UP and comes back,
    # and a handle scaled to a 74px chord drew a 25px stub over 250
    # frames. Scale it by what the ball was doing -- its speed and the
    # time it has left -- and cap it by the frame, which is the only
    # thing that really bounds a drawing.
    #
    # HOW LONG each handle is decides how tightly the curve bends where
    # they meet. About four tenths of the span each is the shape of a
    # single natural arc; much longer and the two pull against each
    # other into an S with a hard bend in the middle of it. The span
    # here is not the chord but the greater of the chord and how far
    # the ball would actually travel -- that is what lets the arc go
    # up and come back when the landing sits close to where the ball
    # was last seen.
    _reach = ARC_REACH_FRAC * _v * S
    _span = max(L, min(_reach, ARC_SPAN_CAP_FRAC * max(width, height)))
    d1 = max(12.0, min(0.45 * _span, ARC_HANDLE_CAP_FRAC * max(width, height)))
    d2 = max(12.0, min(0.30 * L + 0.55 * d1, 0.45 * max(width, height)))

    def _ctrl(_d1, _d2):
        return ((x_a + vux * _d1, y_a + vuy * _d1),
                (tx - _ax * _d2, ty - _ay * _d2))

    def _at(t, p1, p2):
        mt = 1.0 - t
        return ((mt ** 3) * x_a + 3 * (mt ** 2) * t * p1[0]
                + 3 * mt * (t ** 2) * p2[0] + (t ** 3) * tx,
                (mt ** 3) * y_a + 3 * (mt ** 2) * t * p1[1]
                + 3 * mt * (t ** 2) * p2[1] + (t ** 3) * ty)

    # THE HORIZONTAL REVERSAL IS NOT THE FAULT, and clamping it out
    # was tried here and is wrong. _ballistic_tail refuses to reverse
    # -- "that is the hairpin, and it is a horizontal thing" -- and
    # that is right for a quadratic absorbing perspective decay. But a
    # ball struck nearly straight away from this camera genuinely does
    # climb away and come back down beside its own line, and forbidding
    # it here collapses the arc: shortening the launch handle until x
    # was monotone turned a 500px arc over the top into a 115px stub
    # along the chord. The shape was the one thing about this curve
    # that was already right.
    p1, p2 = _ctrl(d1, d2)
    p1x, p1y = p1
    p2x, p2y = p2

    # PACED LIKE A BALL, NOT EASED DOWN TO A STOP.
    #
    # This advanced the curve parameter by 1-(1-u)^1.35, which is
    # monotonically decelerating: the head left at 8.9px a frame,
    # collapsed to 1.1, and arrived at 1.0. A ball flying away from
    # the camera does slow -- but it slows INTO the apex and picks up
    # again on the way down, and an ease that only ever slows cannot
    # do the second half.
    #
    # So: walk the curve by ARC LENGTH, at a rate that dips in the
    # middle and recovers. s(u) = u + a·sin(2πu)/2π has speed
    # 1 + a·cos(2πu) -- fastest at both ends, slowest at the crest,
    # smooth throughout and exactly 1 on average, so the flight still
    # takes the n frames the clocks gave it.
    _N = 240
    _fine = [_at(j / float(_N), p1, p2) for j in range(_N + 1)]
    _cum = [0.0]
    for j in range(_N):
        _cum.append(_cum[-1] + math.hypot(_fine[j + 1][0] - _fine[j][0],
                                          _fine[j + 1][1] - _fine[j][1]))
    _total = _cum[-1] or 1.0
    _a = 0.55

    def _t_at_length(target_len):
        lo, hi = 0, _N
        while lo < hi:
            mid = (lo + hi) // 2
            if _cum[mid] < target_len:
                lo = mid + 1
            else:
                hi = mid
        if lo == 0:
            return 0.0
        _span_l = _cum[lo] - _cum[lo - 1]
        _f = 0.0 if _span_l <= 0 else (target_len - _cum[lo - 1]) / _span_l
        return (lo - 1 + _f) / float(_N)

    out = []
    for i in range(1, n + 1):
        u = i / float(n)
        frac = u + _a * math.sin(2.0 * math.pi * u) / (2.0 * math.pi)
        t = _t_at_length(max(0.0, min(1.0, frac)) * _total)
        bx, by = _at(t, p1, p2)
        # KEPT EVEN WHEN OUT OF VIEW -- see _ballistic_tail. Dropping
        # the part of the arc above the frame does not remove it, it
        # replaces it with a straight chord along the top edge between
        # the two points either side of the hole.
        out.append((f_a + i, int(round(bx)), int(round(by))))
    if len(out) < 2:
        return None
    return out


def apex_sharpness(tail, step_px: float = 24.0, _depth: int = 0) -> dict:
    """How hard the drawn arc turns at its sharpest, and where.

    SAMPLED BY DISTANCE ALONG THE LINE, NOT BY FRAME. The first version
    of this read the line every six frames and was measuring integer
    rounding, not shape: at the crest of a ballistic tail the ball
    crawls -- 0.17px a frame on a measured case -- so six frames is one
    pixel, consecutive samples step (1,0) then (0,-1), and that reads as
    a 90-degree corner between two one-pixel steps. Every sharp number
    it reported in the regime it was built for was noise.

    Walking a fixed distance fixes that: `step_px` apart along the
    polyline, so each sampled segment is long enough that a half-pixel
    of rounding cannot swing its direction. It is also what the eye
    does -- a crest looks sharp because the line turns a lot over a
    short DISTANCE, whatever the ball's clock was doing.

    A tracer corners when the landing sits near the launch ray. See
    `_ballistic_tail`: its across-axis starts at zero speed, so at the
    along-apex the whole screen speed is |dv|/S and the radius of
    curvature is R = dv^2/(2*v*S), which on a camera looking down the
    hole falls to nothing. See the note above `_ballistic_tail`
    for why there is no repair here yet.

    Returns {deg, at_frame, xy, step_px, min_speed_px}. `min_speed_px`
    is the slowest the drawn ball ever moves, per frame -- the crawl is
    half of what reads as a spike and no angle can show it. Never
    raises.
    """
    out = {"deg": None, "at_frame": None, "xy": None,
           "step_px": float(step_px), "min_speed_px": None,
           "concentration": None}
    try:
        pts = [(int(p[0]), float(p[1]), float(p[2])) for p in (tail or [])]
    except (TypeError, ValueError, IndexError):
        return out
    if len(pts) < 3:
        return out

    # The slowest the ball moves, which no turn angle can report.
    _sp = [math.hypot(b[1] - a[1], b[2] - a[2]) / max(1, b[0] - a[0])
           for a, b in zip(pts, pts[1:])]
    if _sp:
        out["min_speed_px"] = round(min(_sp), 3)

    # Resample at roughly `step_px` of travel.
    P = [pts[0]]
    acc = 0.0
    for a, b in zip(pts, pts[1:]):
        acc += math.hypot(b[1] - a[1], b[2] - a[2])
        if acc >= float(step_px):
            P.append(b)
            acc = 0.0
    if P[-1] is not pts[-1]:
        P.append(pts[-1])
    if len(P) < 3:
        return out

    worst = -1.0
    for i in range(1, len(P) - 1):
        ax, ay = P[i][1] - P[i - 1][1], P[i][2] - P[i - 1][2]
        bx, by = P[i + 1][1] - P[i][1], P[i + 1][2] - P[i][2]
        la, lb = math.hypot(ax, ay), math.hypot(bx, by)
        # A segment shorter than half a step is the leftover at the end
        # of the walk; its direction is not trustworthy.
        if la < 0.5 * step_px or lb < 0.5 * step_px:
            continue
        c = max(-1.0, min(1.0, (ax * bx + ay * by) / (la * lb)))
        d = math.degrees(math.acos(c))
        if d > worst:
            worst = d
            out["at_frame"] = P[i][0]
            out["xy"] = [int(round(P[i][1])), int(round(P[i][2]))]
    if worst >= 0:
        out["deg"] = round(worst, 1)

    # IS THE TURN CONCENTRATED, OR SPREAD? This is what tells a spike
    # from a steep-but-smooth arc, and the angle alone cannot: a good
    # parabola rebuilt from a real swing reads ~40 degrees at this
    # stride and looks perfect.
    #
    # Read the same line at four times the stride. On a real flight the
    # turn is distributed, so a longer step sweeps through more of it
    # and the angle GROWS -- measured 12.5 degrees at 24px against 38.4
    # at 96px, a ratio of 0.33. On a spike the whole turn happens at
    # one vertex, so every stride reports the same thing -- 79.7
    # against 73.0, a ratio of 1.09. Nothing else separated them.
    if _depth <= 0 and out["deg"] is not None:
        wide = apex_sharpness(pts, step_px=float(step_px) * 4.0,
                              _depth=1).get("deg")
        if wide:
            out["concentration"] = round(out["deg"] / wide, 2)
    return out


def _shape_tail(tail, lift=0.0, at=0.5):
    """Reshape a tail: how HIGH it goes, and WHERE it peaks.

    THE OPERATOR'S HAND ON THE ARC. The measured part of the flight is
    the tracked ball and is not up for negotiation; the tail is a model,
    and models are sometimes flat, or steep, or peak in the wrong place
    in a way the eye can see and the maths cannot.

    WORKED PERPENDICULAR TO THE FLIGHT, not up and down the screen. The
    curve is split into how far along the straight line from its start
    to its end each point sits, and how far off that line it sits -- the
    hump, which for any sensible arc is a single smooth rise and fall.
    The along part is never touched: that is the ball's progress, and
    its timing. Only the hump is edited.

        h(u) = (hump(u) + lift·sin²(πu)) · (1 + c·sin(πu)·(2u−1))

    `lift` adds height. `c`, from `at`, tilts the hump -- damping the
    early half and amplifying the late one, or the reverse -- which is
    what moves the crest of the flight earlier or later.

    NOTHING HERE IS RESAMPLED, and that is the point. An earlier version
    slid the crest by reading the hump at a warped position, which meant
    interpolating a polyline: every read landed between two points and
    left a small slope discontinuity, invisible at a gentle setting and
    a spike at a strong one. Multiplying leaves the curve as smooth as
    it was.

    NEITHER KNOB CAN TILT THE JOIN. The hump is zero at both ends, so
    the multiplier cannot move those points however large it gets, and
    the added bump is sin², which is zero in value AND slope at each
    end. The continuation therefore still leaves the tracked ball along
    the direction the ball was travelling, whatever the handle is set
    to -- which is the whole reason the arc is built the way it is.
    """
    n = len(tail)
    if n < 3 or (not lift and abs(at - 0.5) < 1e-3):
        return tail
    a = max(0.08, min(0.92, float(at)))
    c = (a - 0.5) * 3.0
    ax, ay = float(tail[0][1]), float(tail[0][2])
    dx, dy = float(tail[-1][1]) - ax, float(tail[-1][2]) - ay
    L = math.hypot(dx, dy)
    if L < 1e-6:
        return tail
    # A HUMP BIGGER THAN THE FLIGHT IS A LOOP. The handle is dragged in
    # screen pixels and a flight can be short in them, so the limit has
    # to come from the arc rather than from a constant.
    _lim = max(20.0, 0.45 * L)
    lift = max(-_lim, min(_lim, float(lift)))
    ux, uy = dx / L, dy / L
    # The perpendicular, chosen to point UP the screen so that a
    # positive lift raises the arc whichever way the shot is going.
    nx, ny = -uy, ux
    if ny > 0:
        nx, ny = -nx, -ny

    # PARAMETERISED BY FRAME, not by position in the list. The tails
    # emit one point per frame of the flight and are free to run off
    # the top of the picture, so a list index is a position in a
    # drawing while a frame is a moment in a flight. Only the second
    # puts the crest where the ball actually peaks.
    _f0 = float(tail[0][0])
    _fl = (float(tail[-1][0]) - _f0) or 1.0

    out = []
    for q in tail:
        u = (float(q[0]) - _f0) / _fl
        along = (float(q[1]) - ax) * ux + (float(q[2]) - ay) * uy
        perp = (float(q[1]) - ax) * nx + (float(q[2]) - ay) * ny
        h = perp + lift * (math.sin(math.pi * u) ** 2)
        h *= 1.0 + c * math.sin(math.pi * u) * (2.0 * u - 1.0)
        # floor(v + 0.5), not round(): Python rounds a half to the
        # nearest EVEN and JavaScript rounds it up, and the browser runs
        # this same formula to show the operator what will be drawn. One
        # pixel apart on a half is still two answers.
        out.append((
            q[0],
            int(math.floor(ax + ux * along + nx * h + 0.5)),
            int(math.floor(ay + uy * along + ny * h + 0.5)),
        ))
    return out


# HOW MUCH SIDEWAYS TRAVEL BEFORE ITS SIGN IS WORTH ANYTHING. Measured
# over the last dozen tracked points. A shot 3 degrees off vertical --
# an ordinary drive on a camera behind the tee -- moves about ten pixels
# across in that window, and which way is as much jitter as flight.
_TAIL_DOWNRANGE_MIN_PX = 12.0

# ...AND HOW FAR THE WRONG WAY IS STILL JUST A SHOT THAT CURVES. The
# tracked part of a flight is its first second; a fade does most of its
# work in the four after that, so the landing sitting somewhat the other
# side of the last tracked point is ordinary golf rather than a
# contradiction.
_TAIL_BACK_SLACK_PX = 60.0


# HOW FAR ABOVE THE PICTURE AN APEX MAY SIT, as a fraction of frame
# height. A high shot really does leave the top of the frame, so some
# overshoot is honest; this bounds how much.
#
# WHY IT IS NEEDED AT ALL. The ballistic model extrapolates the image
# velocity of the tracked points, and image velocity is not world
# velocity: perspective compresses the ball's apparent rise as it goes
# away, so a steep early climb keeps climbing in the model long after
# the real ball has turned over. Measured on upload 826, a 145-yard par
# 3 whose tracked flight moved 18px sideways: the fit put the apex at
# y=-1676 on a 1080-tall frame, more than one and a half frames above
# the picture. It drew 363 frames, nearly all of them off-screen, so the
# tracer appeared to go straight up and never come back -- which is
# exactly what it did.
#
# The arc model does not have this failure: it is a cubic between two
# known points, so its apex is bounded by the chord it spans.
# ...BUT HEIGHT IS NOT WHAT WENT WRONG ON 826, AND IT WAS REFUSING
# REAL SHOTS FOR IT.
#
# A ball hit off a tee at a 145-yard par 3 goes UP, out of the top of
# the picture, and comes back down. The camera cannot see the middle
# of that and does not need to: an apex above the frame is what a real
# tee shot looks like from behind. At 0.6 of a frame this refused
# every one of them, fell through to `_arc_tail` -- a cubic bounded by
# the chord it spans, which is to say an arc bent to stay in shot --
# and drew a line visibly averted from the chain it was continuing.
# Reported as exactly that: "we don't need to avert the tracer away
# from the actual chain so we can see the arc."
#
# What actually failed on 826 was that almost NONE of the tail was in
# shot: 363 frames drawn, nearly all of them off-screen, so the line
# went up and the clip ended before it came back. That is a visibility
# problem, and it is measured directly below. The ceiling stays only
# as a runaway bound -- an apex several frames up is a fit that has
# stopped describing a golf ball.
_APEX_MAX_ABOVE_FRAC = 2.5
# AND THE TEST THAT ACTUALLY SEPARATES THEM: DOES IT COME BACK?
#
# "The tracer appeared to go straight up and never come back" is what
# 826 was, in the words of the comment above, and coming back is a
# thing that can be checked directly. A tee shot that leaves the top
# of the picture and falls to the target ENDS in shot. One that does
# not end in shot has not been drawn, whatever its apex was.
#
# Measured on fixtures built from both: a real 145-yard tee shot whose
# apex sits a frame above the picture has about 16% of its tail in
# view, and 826 has 2%. So a fraction alone separates them only by a
# hair, and a quarter -- the first number tried here -- refuses the
# real one. The floor is kept as a backstop for a tail that happens to
# land its last point in frame after spending the whole flight
# outside, and set well below what a tall shot costs.
_TAIL_MIN_VISIBLE_FRAC = 0.05


def _apex_above_frame_px(tail) -> float:
    """How far above the top of the frame the tail's highest point sits."""
    if not tail:
        return 0.0
    return max(0.0, -min(float(p[2]) for p in tail))


def _tail_visible_frac(tail, width, height) -> float:
    """What share of the drawn tail lands inside the picture."""
    if not tail:
        return 0.0
    _w, _h = float(width or 0), float(height or 0)
    if _w <= 0 or _h <= 0:
        return 1.0
    _in = sum(1 for p in tail
              if 0.0 <= float(p[1]) <= _w and 0.0 <= float(p[2]) <= _h)
    return _in / float(len(tail))


def _tail_refused(tail, width, height, kind: str) -> bool:
    """Is this tail unusable as a drawing? Says why when it is.

    TWO QUESTIONS, AND ONLY ONE OF THEM IS ABOUT HEIGHT. A tee shot
    goes out of the top of the picture and comes back; that is what
    the shot looks like and refusing it drew an arc bent to stay in
    shot instead. What cannot be drawn is a tail the camera never
    sees -- 826's 363 frames with nearly none of them in the picture
    -- and a tail whose apex is several frames up, which has stopped
    describing a golf ball at all.
    """
    _above = _apex_above_frame_px(tail)
    _vis = _tail_visible_frac(tail, width, height)
    _cap = _APEX_MAX_ABOVE_FRAC * float(height or 1)
    _w, _h = float(width or 0), float(height or 0)
    _ends_in = (_w <= 0 or _h <= 0
                or (0.0 <= float(tail[-1][1]) <= _w
                    and 0.0 <= float(tail[-1][2]) <= _h))
    if _above > _cap:
        log.info(
            "tracer tail: the %s apex sits %.0fpx above a %.0fpx frame "
            "(limit %.0fpx) — that is not a golf ball any more",
            kind, _above, float(height or 0), _cap)
        return True
    if not _ends_in:
        log.info(
            "tracer tail: the %s tail ends at (%.0f, %.0f), outside a "
            "%.0fx%.0f frame — it goes up and never comes back",
            kind, float(tail[-1][1]), float(tail[-1][2]), _w, _h)
        return True
    if _vis < _TAIL_MIN_VISIBLE_FRAC:
        log.info(
            "tracer tail: only %.0f%% of the %s tail is in shot (needs "
            "%.0f%%) — the camera never sees this flight",
            _vis * 100.0, kind, _TAIL_MIN_VISIBLE_FRAC * 100.0)
        return True
    log.info(
        "tracer tail: %s accepted — apex %.0fpx above the frame, %.0f%% "
        "of it in shot", kind, _above, _vis * 100.0)
    return False


def _extend_to_target(pts, target_xy, fps, width, height,
                      land_frame=None, apex_lift=0.0,
                      apex_at=0.5, crest_out=None):
    """(points continuing `pts` to `target_xy`, model, why not).

    The third value is the whole point of the signature: every refusal
    below is a sentence an operator can act on -- calibrate the hole,
    re-plot the descent, check the landing -- and until now all three
    lived in a server log nobody standing on a tee box can read. What
    reached the screen was a tracer that stopped in mid-air with no
    explanation, which is indistinguishable from a broken renderer.

    Two ways to draw the rest of the flight, and both leave the last
    tracked point along the direction the ball was already going --
    there is no third way that draws a corner.

    The measured arc first (see _ballistic_tail): x and y fitted over
    the tracked flight, the duration taken from the two cameras' clocks,
    the curvature whatever gets the ball to the marked landing in that
    time. When the measurement cannot support it -- too short a track,
    a landing the fitted horizontal says is behind us, a fit with no
    downward curvature to solve with -- the arc through the chord
    (_arc_tail) draws the same flight from the same velocity without
    needing any of that to hold.

    WHAT USED TO BE HERE was a quadratic Bezier with its control point
    40% along the straight line to the target. It is what drew the hard
    angle at the hand-off: a control point on the chord pulls the curve
    off the ball's direction immediately, and the sharper the geometry
    the sharper the corner.

    ONE FUNCTION BECAUSE THERE ARE TWO RENDER PATHS. The line is built
    either by interpolating the operator's own clicks or by sampling a
    fitted parabola, and produce uses the second. The continuation
    lived in the first, so every produced clip came back with the
    tracer stopping exactly where it always had, however carefully the
    aim had been computed upstream.
    """
    # NO LANDING, NO CONTINUATION. There was briefly a free-flight tail
    # here that kept the parabola going for a nominal flight time when
    # nothing had been marked -- it fixed the frozen line, and the
    # operator's verdict on seeing it was that a guessed continuation is
    # worse than a short honest one. It is easy to see why: the
    # extrapolation is fitted over a third of a second of two-pixel blob
    # and then asked to run for six, so where it goes is decided by the
    # noise in the last few detections rather than by the shot.
    #
    # So the line stops where the measurement stops. A tracer that ends
    # early is obviously incomplete and says so; a tracer drawn
    # confidently to the wrong place does not.
    if target_xy is None:
        return [], None, ("no landing to fly to — the tracer stops where "
                          "the ball was last tracked")
    if len(pts) < 2:
        return [], None, ("the flight is a single point, so there is no "
                          "heading to continue along")
    # A BALL DOES NOT REVERSE DOWNRANGE. It reverses VERTICALLY on every
    # single shot, which is the entire point of the continuation.
    #
    # This guard used to measure the landing against the ball's full
    # heading, and refuse anything behind it. On a shot going up the
    # frame -- a tee camera behind the golfer, which is most of them --
    # the last tracked heading points UP, and the landing is always
    # BELOW it, because the blob detector loses the ball on the way up
    # and the ball comes down afterwards. So the normal case measured as
    # "490px behind the direction of travel" and was refused as
    # impossible. It was the guard that was impossible: it forbade the
    # parabola from turning over, which is the one thing a flight does.
    #
    # What a ball genuinely cannot do is set off downrange and arrive
    # back the other way. So only the HORIZONTAL sense is tested, and
    # only when the flight has enough sideways travel for its sign to
    # mean anything -- on a shot 3 degrees off vertical the horizontal
    # component is noise, and noise must not decide whether a tracer is
    # drawn. Shots curve, so a landing on the wrong side by less than
    # `_TAIL_BACK_SLACK_PX` is a fade, not a contradiction.
    #
    # Everything the old test was really protecting against is still
    # covered downstream, and by models rather than by a heuristic:
    # `_ballistic_tail` refuses a landing that would need the ball to
    # curve upward for its whole flight and refuses an arc that doubles
    # back horizontally, and `_turns_back_on_itself` catches a loop
    # whichever model drew it.
    # THE EXACT INPUTS, ONCE, SO THIS CAN BE REPRODUCED OFF THE CLIP.
    #
    # Three changes to the tail models shipped against a guess at what
    # these were, and the guess was wrong about which model even ran.
    # A tail is a pure function of the chain, the target, the duration
    # and the frame size: with these four in the log it can be rebuilt
    # exactly on a laptop, and a shape can be argued about before a
    # render rather than after one.
    try:
        _dump = ";".join("%d,%d,%d" % (int(q[0]), round(float(q[1])),
                                       round(float(q[2])))
                         for q in pts[-40:])
        log.info(
            "tracer tail inputs: fps=%.3f frame=%dx%d target=%s "
            "land_frame=%s chain(last %d of %d)=%s",
            float(fps or 0.0), int(width or 0), int(height or 0),
            ("%.1f,%.1f" % (float(target_xy[0]), float(target_xy[1])))
            if target_xy else None,
            (int(land_frame) if land_frame is not None else None),
            min(40, len(pts)), len(pts), _dump,
        )
    except Exception:  # noqa: BLE001
        pass

    _pw = list(pts[-12:])
    if len(_pw) >= 2:
        _vx = float(_pw[-1][1]) - float(_pw[0][1])
        _vy = float(_pw[-1][2]) - float(_pw[0][2])
        _vm = math.hypot(_vx, _vy)
        _dx = float(target_xy[0]) - float(pts[-1][1])
        _dy = float(target_xy[1]) - float(pts[-1][2])
        if _vm > 1e-6:
            _du = (_dx * _vx + _dy * _vy) / _vm
            _dv = (_dx * -_vy + _dy * _vx) / _vm
            # THE TURN THE TAIL IS BEING ASKED TO MAKE, on the record.
            # Still logged -- it is the number every "why did the tracer
            # bend" argument needs -- but it no longer decides anything
            # on its own. A large turn is what a shot photographed from
            # behind LOOKS like, not evidence of a bad landing.
            _turn = math.degrees(math.atan2(abs(_dv), _du)) if _du else 90.0
            log.info(
                "tracer tail: target is %.0fpx along the flight's heading, "
                "%.0fpx across it (a %.0f degree turn), and %.0fpx "
                "downrange of a flight that moved %.0fpx sideways",
                _du, _dv, _turn, _dx, _vx,
            )
        if (abs(_vx) >= _TAIL_DOWNRANGE_MIN_PX
                and _dx * _vx < 0.0
                and abs(_dx) > _TAIL_BACK_SLACK_PX):
            log.info(
                "tracer tail: the flight moved %.0fpx sideways and the "
                "landing is %.0fpx the OTHER way — a ball does not come "
                "back downrange, so no continuation is drawn", _vx, _dx,
            )
            return [], None, (
                f"the flight was moving {abs(_vx):.0f}px "
                f"{'right' if _vx > 0 else 'left'} across the frame and the "
                f"landing is {abs(_dx):.0f}px to the "
                f"{'left' if _dx < 0 else 'right'} of where the ball was "
                f"last seen — a ball does not come back downrange, so the "
                f"line stops rather than hooking across. Either the landing "
                f"is mapped to the wrong place or the flight points at the "
                f"end are not the ball")
    # THE CHAIN'S OWN CURVATURE FIRST.
    #
    # THIS ORDER IS THE POINT, and putting it second was a mistake that
    # cost a day of re-renders changing nothing. `_ballistic_tail`
    # succeeds on a steep shot seen from behind -- it is written to,
    # "it is allowed to turn over" -- so every fix made to the models
    # BEHIND it was unreachable on exactly the clips that needed them.
    # Three commits of pacing, reach and curvature produced byte-for-
    # byte identical output because this line won every time.
    #
    # And what it draws is the complaint. It takes the fitted position
    # and velocity at the hand-off and throws the fitted ACCELERATION
    # away, solving for its own curvature from the landing instead --
    # so a chain that is visibly slicing hands over to a line that
    # stops slicing. Then its ALONG component turns over, which puts
    # the ball back down its own launch ray: the narrow hairpin, with
    # all the sideways motion acquired late because ACROSS starts at
    # zero speed by construction.
    #
    # `_curved_tail` matches position, velocity AND curvature and still
    # lands on the mark at the right time -- strictly more of the
    # measurement than the model below uses. It declines when its cubic
    # correction would dominate the early flight, and the apex and loop
    # guards sit behind both, so a shot it cannot do falls through to
    # exactly what drew it before.
    # ONLY WHILE THE MEASURED CURVATURE IS WORTH EXTRAPOLATING.
    #
    # Tried first and unconditionally, this made upload 1082 WORSE: a
    # 212-frame tail at a fitted second derivative is 0.5·a·S² with S²
    # of 44,944, so an `a` measured off a 34-point chain with a pixel
    # of jitter moves the far end of the flight by hundreds of pixels.
    # The model is right about the JOIN and wrong about the rest, and
    # at that length the rest is almost all of it.
    #
    # So it gets the flights short enough for the extrapolation to
    # mean something, and the ballistic fit -- which solves curvature
    # from the landing and is bounded by construction -- keeps the
    # long ones. This is a floor under a known failure, not a measured
    # threshold; see the dump below, which is there to replace it with
    # one.
    _S_hint = (float(land_frame) - float(pts[-1][0])
               if land_frame is not None else None)
    tail = None
    kind = "ballistic"
    if _S_hint is not None and 4.0 <= _S_hint <= _CURVED_MAX_FRAMES:
        tail = _curved_tail(pts, target_xy, fps, width, height,
                            land_frame=land_frame)
        kind = "curved"
        if tail and _tail_refused(tail, width, height, "curvature-matched"):
            tail = None
        if tail and _turns_back_on_itself(tail):
            log.info("tracer tail: the curvature-matched arc curls back "
                     "on itself — trying the ballistic fit instead")
            tail = None
    elif _S_hint is not None:
        log.info("tracer tail: %.0f-frame flight is too long to carry "
                 "the measured curvature (limit %d) — ballistic fit",
                 _S_hint, _CURVED_MAX_FRAMES)
    if not tail:
        tail = _ballistic_tail(pts, target_xy, fps, width, height,
                               land_frame=land_frame)
        kind = "ballistic"
    # AN ARC THE CAMERA CANNOT SEE IS NOT A DRAWING. A fit that throws
    # its apex a frame and a half above the picture spends the whole
    # flight off-screen and reads as a line going straight up and never
    # coming back.
    if tail and _tail_refused(tail, width, height, kind):
        tail = None
    if tail and _turns_back_on_itself(tail):
        log.info("tracer tail: the %s arc curls back on itself — "
                 "trying the arc through the chord instead", kind)
        tail = None
    if not tail:
        tail = _arc_tail(pts, target_xy, fps, width, height,
                         land_frame=land_frame)
        kind = "arc"
        if tail and _tail_refused(tail, width, height, "arc"):
            tail = None
        if tail and _turns_back_on_itself(tail):
            log.warning("tracer tail: every model curls back on itself "
                        "— drawing no continuation rather than a loop")
            tail = None
    if not tail:
        return [], None, (
            "both continuation models curled back on themselves, so no "
            "line was drawn rather than a loop. The flight time or the "
            "landing is wrong")
    # THE CREST LAST, after the operator's own shaping, so what it
    # measures is the line that will actually be drawn. It declines
    # unless the turn is both sharp AND concentrated at one point --
    # a steep flight is not a corner. See `open_crest`.
    return (open_crest(_shape_tail(tail, apex_lift, apex_at),
                       out=crest_out), kind, None)


# A BALL DOES NOT FLY IN A LOOP.
#
# A parabola turns one way and keeps turning it, so the tangent of a
# real flight sweeps monotonically and never far. 200 degrees is chosen
# to allow the one big turn a flight genuinely makes -- a steep shot seen
# from behind the tee climbs away and comes back down almost the same
# line, which is a reversal of nearly 180 -- while rejecting the curl.
#
# This exists because the models are SOLVERS: `_ballistic_tail` has to
# reach the landing in S frames whatever S is, so a wrong duration does
# not make it fail, it makes it draw something absurd. The horizontal
# guard inside it only fires when the landing is more than a few pixels
# sideways, so on a shot straight up the frame -- exactly the shape this
# went wrong on -- nothing was watching.
_TAIL_MAX_TURN_DEG = 200.0


def _turns_back_on_itself(tail, max_turn_deg: float = _TAIL_MAX_TURN_DEG):
    """Does this polyline curl back on itself?

    NET turning, not the sum of the absolute turns, and measured on a
    COARSE sample of the line. Both of those matter and the first
    version got both wrong, rejecting an ordinary parabola.

    The points are whole pixels, so on a slow stretch consecutive steps
    are a staircase and each little step's direction jitters by tens of
    degrees. Summing absolute turns accumulates that jitter into
    hundreds of degrees of "turning" that is nothing but rounding.
    Signed turning cancels it -- the jitter is symmetric -- and a curve
    that genuinely bends one way still adds up.

    Sampling coarsely removes most of it before it starts: over a chord
    spanning a twentieth of the line, quantisation is a rounding error
    on a long vector rather than the whole vector.
    """
    if not tail or len(tail) < 8:
        return False
    step = max(1, len(tail) // 24)
    pts = tail[::step]
    if len(pts) < 4:
        return False
    total = 0.0
    prev = None
    for a, b in zip(pts, pts[1:]):
        dx, dy = float(b[1] - a[1]), float(b[2] - a[2])
        if math.hypot(dx, dy) < 1e-6:
            continue
        ang = math.degrees(math.atan2(dy, dx))
        if prev is not None:
            total += (ang - prev + 180.0) % 360.0 - 180.0
        prev = ang
    return abs(total) > max_turn_deg


def _clip_point_to_frame(ax, ay, bx, by, w, h):
    """Point where segment A(inside)->B(outside) crosses the frame
    rect boundary — used to run the tracer exactly to the screen edge
    instead of stopping at the last in-frame sample."""
    t_min = 1.0
    if bx != ax:
        for edge in (0.0, float(w - 1)):
            t = (edge - ax) / (bx - ax)
            if 0.0 < t < t_min:
                yy = ay + (by - ay) * t
                if 0.0 <= yy <= h - 1:
                    t_min = t
    if by != ay:
        for edge in (0.0, float(h - 1)):
            t = (edge - ay) / (by - ay)
            if 0.0 < t < t_min:
                xx = ax + (bx - ax) * t
                if 0.0 <= xx <= w - 1:
                    t_min = t
    return ax + (bx - ax) * t_min, ay + (by - ay) * t_min


def _lsq_quad(us, vs):
    """Least-squares quadratic v = c0 + c1*u + c2*u^2, or None.

    Plain Python: `np` is optional in this module and this runs on a
    few dozen numbers.
    """
    n = len(us)
    if n < 3:
        return None
    s0 = float(n)
    s1 = sum(us)
    s2 = sum(u * u for u in us)
    s3 = sum(u ** 3 for u in us)
    s4 = sum(u ** 4 for u in us)
    t0 = sum(vs)
    t1 = sum(v * u for v, u in zip(vs, us))
    t2 = sum(v * u * u for v, u in zip(vs, us))
    m = ((s0, s1, s2), (s1, s2, s3), (s2, s3, s4))

    def _det3(a):
        return (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
                - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))

    d = _det3(m)
    if abs(d) < 1e-9:
        return None
    t = (t0, t1, t2)
    out = []
    for col in range(3):
        mc = tuple(
            tuple(t[r] if c == col else m[r][c] for c in range(3))
            for r in range(3)
        )
        out.append(_det3(mc) / d)
    return out[0], out[1], out[2]


#: Frames of already-drawn arc read to estimate where it was going.
#:
#: WHY IT IS THIS LONG. The drawn points are rounded to whole pixels,
#: and a three-point difference is mostly that rounding: on a test
#: parabola it put the tip 31px off the curve half a second out,
#: because a 1px wobble over 4 frames reads as a real acceleration.
#: A least-squares quadratic over ~20 frames averages the rounding
#: away and holds the curve to under a pixel.
ARC_READ_FRAMES = 21


def _arc_continuation(drawn, upto_frame, width, height,
                      win=ARC_READ_FRAMES):
    """Carry an already-drawn arc on along its own curve.

    THE CURVE IT ALREADY IS, sampled further -- not a new one aimed
    somewhere else. `_extend_to_target` carried the line toward where
    the other camera said the ball came down, which is a different
    endpoint and bent the arc on #2074 and #2071. This reads the
    speed and curvature off the last frames DRAWN and keeps going:
    constant acceleration, which is what a ball in flight does and
    what the parabola branch fits anyway.

    Anchored on the last drawn point rather than on the fit's value
    there, so the continuation leaves the line exactly where the line
    stops and cannot open a kink at the join.

    Stops at `upto_frame`, or at the frame edge, whichever comes
    first. Returns [] when there is not enough drawn arc to read a
    curvature off.
    """
    if not drawn or upto_frame is None:
        return []
    # CONTIGUOUS RUN AT THE END ONLY. A gap means the arc went off the
    # top and came back, and differencing across the hole would read
    # the jump as a velocity.
    tail = [drawn[-1]]
    for q in reversed(drawn[:-1]):
        if int(tail[0][0]) - int(q[0]) != 1:
            break
        tail.insert(0, q)
        if len(tail) >= win:
            break
    if len(tail) < 9:
        return []
    f0 = int(tail[-1][0])
    us = [float(int(q[0]) - f0) for q in tail]
    cx = _lsq_quad(us, [float(q[1]) for q in tail])
    cy = _lsq_quad(us, [float(q[2]) for q in tail])
    if cx is None or cy is None:
        return []
    x0, y0 = float(tail[-1][1]), float(tail[-1][2])
    out = []
    # NOT ASSUMED INSIDE. The sampling loops append a point clipped
    # to the frame edge as the arc leaves, so the last drawn point
    # can be sitting on the boundary -- and claiming it was inside
    # made the first continued point "clip" from an outside anchor,
    # which returns a point still outside.
    prev = (x0, y0, 0 <= x0 < width and 0 <= y0 < height)
    if not prev[2]:
        return []
    # WHERE THIS CURVE TURNS OVER, in the same parameter it is sampled
    # in. The arc is carried on by the speed and curvature of the
    # frames just drawn, and a quadratic read off a climbing ball will
    # eventually crest and come back down. Drawing that descent would
    # be inventing the part of the flight this camera never saw -- so
    # the continuation stops where the ball stops climbing, and the
    # clock is no longer the only thing standing between a carried arc
    # and a line sweeping back across the frame.
    _crest_u = _quad_crest_frame(cy[2], cy[1])
    for f in range(f0 + 1, int(upto_frame) + 1):
        u = float(f - f0)
        if _crest_u is not None and u > _crest_u:
            break
        x = x0 + cx[1] * u + cx[2] * u * u
        y = y0 + cy[1] * u + cy[2] * u * u
        inside = 0 <= x < width and 0 <= y < height
        if not inside:
            # Run to the edge and stop. There is nothing honest to
            # draw past it and no re-entry to predict.
            if prev[2]:
                cxr, cyr = _clip_point_to_frame(
                    prev[0], prev[1], x, y, width, height)
                out.append((f, int(round(cxr)), int(round(cyr))))
            break
        out.append((f, int(round(x)), int(round(y))))
        prev = (x, y, inside)
    return out


def _quad_crest_frame(a, b, origin=0.0):
    """The frame a quadratic in SCREEN Y stops rising on, or None.

    Image y grows downward, so a ball climbing has y decreasing and a
    positive second-order term means it turns round and comes back
    down. That turn is the vertex, and it is the only thing a carried
    arc must never cross.

    This is the whole safety argument for letting the arc run on. The
    danger has never been length as such -- it is that "a parabola
    carried far enough comes back down and sweeps the frame", which is
    a statement about the VERTEX and was being bounded with a clock.
    Bounding it with the vertex itself is both safer and lets the line
    reach the cut, which is what it is for.

    `a` and `b` are the quadratic and linear coefficients in whatever
    parameter the caller is using; `origin` shifts the answer back onto
    absolute frames for callers whose parameter starts at zero.
    """
    try:
        _a, _b = float(a), float(b)
    except (TypeError, ValueError):
        return None
    # a <= 0 is a ball still climbing, or a straight line. Nothing to
    # protect against: it never turns.
    if _a <= 0:
        return None
    return float(origin) + (-_b / (2.0 * _a))


def _arc_extend_to(last_drawn_frame, write_end, fps, crest_frame=None):
    """The last frame the arc may be drawn on, or None for no change.

    Two bounds, and they are the whole safety argument: never past
    the cut, because nobody sees those frames, and never more than
    `TRACER_ARC_EXTEND_SEC`, because a parabola carried far enough
    comes back down and sweeps the frame.
    """
    if TRACER_ARC_EXTEND_SEC <= 0 or write_end is None or not fps:
        return None
    _want = min(int(write_end),
                int(last_drawn_frame)
                + int(round(TRACER_ARC_EXTEND_SEC * float(fps))))
    # ...AND NEVER PAST ITS OWN CREST. See `_quad_crest_frame`: the
    # thing to be afraid of is the curve turning over, not the clock.
    if crest_frame is not None:
        try:
            _want = min(_want, int(math.floor(float(crest_frame))))
        except (TypeError, ValueError, OverflowError):
            pass
    return _want if _want > int(last_drawn_frame) else None


def _arc_capped_by(frm, to, write_end, fps, crest_frame, asked_for):
    """WHICH BOUND ACTUALLY STOPPED THE LINE, from the numbers.

    "A number to raise, not a mystery to re-produce against" is only
    true if the number named is the one that bound. Worked out here
    rather than asserted by the caller, because the caller that knows
    least about why it stopped is the one that stopped it.
    """
    if int(to) >= int(write_end):
        return "the cut"
    if crest_frame is not None:
        try:
            if int(to) >= int(math.floor(float(crest_frame))) - 1:
                return "its own crest"
        except (TypeError, ValueError, OverflowError):
            pass
    # SHORT OF WHAT IT WAS ALLOWED: the curve stopped itself. Either it
    # crested (the continuation breaks at its vertex) or it ran off the
    # frame. Both are the arc's own doing and neither is the clock.
    if asked_for is not None and int(to) < int(asked_for):
        return "its own curve"
    return "TRACER_ARC_EXTEND_SEC"


def _arc_extend_record(frm, to, write_end, fps, crest_frame=None,
                       asked_for=None):
    """What was drawn beyond what was measured, for the record.

    `asked_for` is the frame `_arc_extend_to` allowed. When the drawing
    stopped SHORT of it the curve stopped itself -- it crested, or it
    left the frame -- and saying "TRACER_ARC_EXTEND_SEC" there names a
    bound that was never reached. The hand-plotted branch does exactly
    that: `_arc_continuation` breaks at its own vertex, so the clock
    was not what stopped it and the record must not say it was.
    """
    return {
        "measured_to_frame": int(frm),
        "drawn_to_frame": int(to),
        "frames": int(to) - int(frm),
        "sec": round((int(to) - int(frm)) / float(fps), 3),
        "cut_at_frame": int(write_end),
        # WHETHER IT WAS ENOUGH. Capped short of the cut means the
        # line still finishes early and the bound is why -- a number
        # to raise, not a mystery to re-produce against.
        "reached_the_cut": bool(int(to) >= int(write_end)),
        "capped_by": _arc_capped_by(frm, to, write_end, fps,
                                    crest_frame, asked_for),
    }


# HOW FAR AHEAD OF THE BALL THE DRAWN TIP RUNS, as a multiple of its
# observed progress. 1.0 is the ball's own pace.
#
# THE TIP IS NOT THE BALL. The flight is timed to the other camera's
# clock and the tee half is cut where the green half begins, so on a
# long shot the cut arrives with the arc only part drawn -- the line
# stops in mid-air, which reads as the tracer being too slow, because
# next to it the real ball has already gone. Running the tip ahead
# covers more of the arc in the SAME frames: the geometry, the
# duration and the cut are all untouched, only how much of the line is
# uncovered on each one.
#
# IT IS A CEILING, NOT A SETTING, and that is the correction. As a
# fixed multiplier it ran the tip ahead whether the cut needed it or
# not, so on a shot the cut DID leave room for, the tip reached the
# end of the curve at 1/1.2 of the way through and then sat there --
# the "tracer stops moving just before we cut to the green". A knob
# set for the worst case was being applied to every case.
#
# `_tip_reveal_schedule` now fits the pace to the frames actually
# left before the cut (`arrive_by`) and this bounds how far it may be
# sped up. So raising it only changes the shots that need it, the
# ones where the cut still comes before the arc is covered; it does
# nothing to the ones that already arrive in time. 1.0 would mean
# the tip never runs ahead at all.
TRACER_PACE = 1.2

#: The tip is never drawn SLOWER than the ball it is tracking. Where
#: the cut comes after the line's last point there is nothing left to
#: uncover, and stretching the reveal to fill the time would put the
#: tip behind a ball still visible beside it -- trading a line that
#: stops early for one that is wrong the whole way down.
TRACER_PACE_FLOOR = 1.0

#: HOW FAR THE REVEAL MAY BE PLAYED SLOWER so its tip arrives on the
#: last tee frame instead of early, as a multiple of the arc's own
#: span.
#:
#: THE HOLD THIS ENDS. The schedule runs from the arc's first frame to
#: its LAST, and `_visible_count` shows the whole curve from that
#: frame on. Where the cut comes later, the tip finishes at the end of
#: the line and the line is then static for the rest of the tee half:
#: 0.35s on a cut 21 frames late, 1.02s on one 61 frames late,
#: measured. "there is still the slight pause on the ascent tracer
#: before we cut", and before that, "the ascent tracer stops before
#: the cut over to the green view. almost a full second in this case."
#:
#: THE FLOOR ABOVE CANNOT REACH IT. It bounds the PACE, which is how
#: much of the curve each frame uncovers; the frames themselves still
#: run out at the arc's last one. Dropping the floor would uncover
#: less of the curve by then and make the tip jump the rest in a
#: single frame. So the span is stretched instead -- same samples,
#: same curve, same first and last count, each count simply landing
#: on a later frame.
#:
#: WHY IT IS BOUNDED AT ALL. A reveal stretched without limit puts the
#: tip behind a ball that is still big and obvious just off the tee --
#: what `TRACER_PACE_FLOOR` was written to prevent, and it is a fair
#: objection for the first half-second of a flight. At 1.6 the tip is
#: never slower than about two thirds of the ball, which covers the
#: worst hold reported (1.51x) with room, and a cut further out than
#: that arrives early and holds the remainder.
#:
#: 1.0 disables it and restores the hold.
TRACER_REVEAL_STRETCH_MAX = 1.6

#: HOW MUCH OF THE STRETCH IS SPENT LATE RATHER THAN EVENLY.
#:
#: The stretch above spreads its slack uniformly, so the tip runs at
#: the same fraction of the ball's speed the whole way -- including
#: the half-second off the tee where the ball is big, fast and right
#: there to be compared against. "the tee tracer is moving just a
#: little too slow."
#:
#: `TRACER_PACE_FLOOR` was written against exactly that: a tip behind
#: a visible ball. The slack has to go somewhere, but it does not
#: have to go there. Near the crest the ball is a few pixels moving
#: at about one of them a frame, and nobody can tell a reveal that
#: lingers from a ball that is lingering anyway.
#:
#: So the time map is tilted instead of straight: u -> u + B*u*(1-u).
#: It still starts at 0 and ends at 1, so the tip arrives on the cut
#: exactly as before and the arc is unchanged; only its share per
#: frame moves. The slope runs from 1+B at the start to 1-B at the
#: end, which is the whole of the effect and the reason it is bounded
#: by a constant rather than a power -- a power law's slope at zero
#: is unbounded, and the first frames off the tee are the ones that
#: can least afford a surprise.
#:
#: At 0.3 a reveal stretched 1.25x leaves the tee at 1.04x the ball's
#: own pace, which is what it did before the stretch existed. 0
#: disables the tilt and restores the even spread.
TRACER_REVEAL_FRONT_BIAS = 0.3

#: HOW FAR THE DRAWN ARC MAY BE CARRIED PAST THE LAST MEASURED OR
#: PLOTTED FRAME, in seconds. 0 disables it.
#:
#: "Just have the draw arc go further." Re-pacing the reveal stopped
#: the line FREEZING before the cut, but where the points run out
#: first it still finishes early and waits -- and no pace fixes that,
#: because there is no more line to uncover.
#:
#: THIS IS NOT THE EXTENDER, and the difference is the whole reason
#: it is allowed to exist. `_extend_to_target` carried the curve
#: toward where the OTHER camera said the ball came down: a different
#: endpoint, which bent the line right in its last half second on
#: #2074 and #2071 -- "we should never use the extender". This
#: carries the arc on along ITS OWN curve: the fitted branch samples
#: the same parabola at later frames, and the hand-plotted branch,
#: which draws a spline with no opinion past its last point, reads
#: the speed and curvature off the frames just drawn. Nothing is
#: re-aimed and no second model is consulted; the arc simply does not
#: stop being drawn while the clip is still on it.
#:
#: BOUNDED THREE WAYS, because a parabola carried far enough comes
#: back down and sweeps the frame: never past the cut (frames nobody
#: sees), never more than this many seconds, and never past an apex
#: that apex-truncation chose -- that safeguard is about a plateau
#: faking a descent and has nothing to do with this.
#:
#: 0.5 -> 2.5, BECAUSE THE CLOCK WAS NEVER THE RIGHT GUARD. 0.5s was
#: chosen to keep a carried parabola from reaching its vertex, and it
#: does that by stopping the line early EVERY time, including on the
#: shots where the vertex is nowhere near. #2170 swing 1002: the arc
#: finishes and sits frozen for most of a second while the clip is
#: still on the tee -- "the ascent tracer stops before the cut over to
#: the green view. almost a full second in this case."
#:
#: The vertex is now bounded directly, in both branches, by the curve
#: being drawn (see `_quad_crest_frame`), so the thing this number was
#: standing in for is handled where it actually lives. What is left is
#: a backstop: the cut normally binds first, and this stops a wildly
#: wrong `write_end` from asking for a ten-second carry.
TRACER_ARC_EXTEND_SEC = 2.5


def _tip_reveal_schedule(
    samples: list[tuple[int, int, int]],
    anchors: list[tuple[int, int, int]],
    pace: float = None,
    arrive_by: int | None = None,
) -> tuple[int, int, list[int]] | None:
    """Per-frame reveal counts so the drawn tip follows the ball's
    OBSERVED progress along the smooth curve.

    The parametric render samples the fitted parabola once per integer
    frame with a linear x(f) — i.e. constant apparent speed for the
    whole flight. A real shot is heavily front-loaded on screen (huge
    px/frame right after impact, tiny near the apex from distance +
    perspective), so a constant-rate tip visibly LAGS the ball early
    and catches up late. The anchors carry the true timing: project
    each one onto the sampled curve and reveal samples piecewise-
    linearly between those (frame → curve index) knots — geometry stays
    the smooth parabola, timing follows the ball.

    Returns (first_frame, last_frame, counts) where counts[i] is the
    number of samples visible at frame first_frame+i; before
    first_frame nothing shows, from last_frame on everything shows.
    None = not enough signal, caller keeps the constant-rate timing."""
    if len(samples) < 3 or len(anchors) < 2:
        return None
    xs = [p[1] for p in samples]
    ys = [p[2] for p in samples]

    def _proj(x: float, y: float) -> int:
        best, best_d = 0, None
        for j in range(len(samples)):
            d = (xs[j] - x) ** 2 + (ys[j] - y) ** 2
            if best_d is None or d < best_d:
                best_d, best = d, j
        return best

    # Knots: (source frame, curve sample index), strictly increasing in
    # both. Start at the first sample (the launch/rest point); anchors
    # whose projection runs backward (jitter, near-apex cluster) are
    # skipped rather than allowed to rewind the tip.
    knots: list[tuple[int, int]] = [(int(samples[0][0]), 0)]
    for fa, xa, ya in sorted(anchors, key=lambda a: a[0]):
        j = _proj(float(xa), float(ya))
        if int(fa) > knots[-1][0] and j > knots[-1][1]:
            knots.append((int(fa), j))
    # PAST THE LAST ANCHOR, THE SAMPLES ARE THEIR OWN TIMING. The
    # continuation to the landing is emitted one point per frame of the
    # real flight, so it already knows when each point happens -- but
    # the knots above come only from TRACKED points, so the schedule
    # ended where the blob detector did and every remaining sample was
    # revealed on that one frame. The tip jumped to the green instead
    # of flying there, which reads as the tracer sprinting.
    for j in range(knots[-1][1] + 1, len(samples)):
        fj = int(samples[j][0])
        if fj > knots[-1][0]:
            knots.append((fj, j))
    if len(knots) < 2:
        return None
    first_f = knots[0][0]
    last_f = knots[-1][0]
    counts: list[int] = []
    for (f1, j1), (f2, j2) in zip(knots, knots[1:]):
        for f in range(f1, f2):
            t = (f - f1) / float(f2 - f1)
            counts.append(int(round(j1 + t * (j2 - j1))) + 1)
    # From the last knot's frame on, the whole curve is visible (any
    # tail past the final anchor's projection appears with it).
    counts.append(len(samples))
    # ── FIT THE PACE TO THE FRAMES THERE ACTUALLY ARE ────────────
    #
    # THE COMPLAINT THIS FIXES: the line stops moving a split second
    # before the cut. A fixed 1.2 runs the tip 20% ahead, so it
    # reaches the end of the curve at 1/1.2 -- 83% -- of the way
    # through, and `_ease_reveal` says what happens next in as many
    # words: "a pace that would run past the end finishes early and
    # holds". On a five-second tee half that hold is 0.8s of a static
    # line while the clip plays on.
    #
    # Running ahead was never the goal. It was a way of covering the
    # arc before a cut that arrives too soon, and the right amount
    # depends entirely on when that cut is -- which the caller knows
    # and this function did not ask.
    #
    #   cut at or after the last point -> pace 1.0: the tip tracks
    #     the ball and finishes exactly where the line does, with no
    #     overshoot to hold through.
    #   cut before the last point -> speed up by just enough to reach
    #     the end on the last frame shown, and no more.
    #
    # NOT EXTENDED, NOT SLOWED. The line is the same line; this is
    # only how much of it is uncovered on each frame. Nothing is
    # drawn past the last plotted point, and the floor keeps the tip
    # from ever falling behind the ball to fill time.
    _p = TRACER_PACE if pace is None else float(pace)
    if pace is None and arrive_by is not None and int(arrive_by) > first_f:
        _span = float(last_f - first_f)
        _avail = float(int(arrive_by) - first_f)
        if _span > 0 and _avail > 0:
            _p = max(TRACER_PACE_FLOOR, min(_p, _span / _avail))
    eased = _ease_reveal(counts, samples, _p)
    # ── A GAP RESETS THE TIP, IT DOES NOT JUST PAUSE IT ───────────
    #
    # TRACER_PACE deliberately runs the tip ahead of the ball, which is
    # right while there is line to run along. Across a hole in the
    # samples there is none -- the renderer breaks the polyline there
    # (`_groups`), so nothing joins the two sides.
    #
    # Holding the count across the gap is not enough on its own. The
    # easing above has already spent those frames, so the moment the
    # hold lifts the tip reappears wherever the budget had got to --
    # measured on the synthetic re-entry case, 499px down the descent
    # in a single frame, which is worse than the artefact it was meant
    # to fix.
    #
    # So on the far side the tip is re-derived from the samples' own
    # frames: it may show a sample once that sample's frame has
    # arrived, and no sooner. The descent then re-enters at the top
    # edge and falls at the ball's real pace. The run-ahead is given
    # up for the rest of the flight, which is the honest trade -- a
    # tip cannot run ahead of a ball it has only just re-acquired
    # without putting the jump straight back.
    _gaps = [j for j in range(1, len(samples))
             if samples[j][0] - samples[j - 1][0] > 2]
    if _gaps:
        # samples_by_frame[f - first_f] = how many samples have arrived
        _arrived, _k = [], 0
        for i in range(len(eased)):
            _f = first_f + i
            while _k < len(samples) and int(samples[_k][0]) <= _f:
                _k += 1
            _arrived.append(_k)
        for j in _gaps:
            _until = int(samples[j][0])
            for i in range(len(eased)):
                if first_f + i < _until:
                    eased[i] = min(eased[i], j)      # hold at the exit
                else:
                    eased[i] = min(eased[i], _arrived[i])
    # ── AND IF THE CUT IS LATER THAN THE LINE, PLAY IT SLOWER ─────
    #
    # "we know our cut frames so the mappings need to go to the last
    # tee frame." They did not: the schedule ends on the arc's own
    # last frame and `_visible_count` shows everything from there on,
    # so a cut even half a second later left the line sitting still
    # while the shot played out underneath it.
    #
    # The finished schedule is resampled over the longer span. Every
    # count it had, in the order it had them, just spread over more
    # frames -- which is why this comes AFTER the easing and after the
    # gap holds: whatever shape those chose is preserved and merely
    # played slower, rather than re-decided on a different grid.
    #
    # NOTHING NEW IS DRAWN. The samples are not touched and the last
    # count is still the whole curve; see TRACER_REVEAL_STRETCH_MAX
    # for why the stretch is bounded.
    # `pace is None` FOR THE SAME REASON THE FITTING ABOVE HAS IT. A
    # caller that names its own pace has said how fast to uncover the
    # line and is not to be second-guessed; a test pins that.
    if (pace is None and arrive_by is not None
            and TRACER_REVEAL_STRETCH_MAX > 1.0 and len(eased) >= 2):
        _cut = int(arrive_by)
        _span = last_f - first_f
        if _cut > last_f and _span > 0:
            _reach = min(_cut, first_f
                         + int(_span * TRACER_REVEAL_STRETCH_MAX))
            _n = _reach - first_f + 1
            if _n > len(eased):
                _slow = []
                _bias = max(0.0, min(1.0, TRACER_REVEAL_FRONT_BIAS))
                for k in range(_n):
                    _u = k / float(_n - 1)
                    # TILTED, NOT SCALED: see TRACER_REVEAL_FRONT_BIAS.
                    # Ends at _u = 1 whatever the bias, so the tip
                    # still arrives on the cut.
                    _u = _u + _bias * _u * (1.0 - _u)
                    _t = _u * (len(eased) - 1)
                    _lo = min(int(_t), len(eased) - 1)
                    _hi = min(_lo + 1, len(eased) - 1)
                    _slow.append(int(round(
                        eased[_lo] + (_t - _lo)
                        * (eased[_hi] - eased[_lo]))))
                for i in range(1, len(_slow)):
                    _slow[i] = max(_slow[i], _slow[i - 1])
                _slow[-1] = len(samples)
                eased, last_f = _slow, _reach
    return first_f, last_f, eased


# THE SLOWEST THE DRAWN TIP MAY CRAWL, in pixels per source frame.
#
# WHY IT IS NEEDED. Measured on upload 1082's produced clip, counting
# lit tracer pixels per output frame: the line grows 100px a frame off
# the tee, then ZERO for 0.8 SECONDS, then 35. The dead stretch is the
# screen apex. A ball flying away from the lens genuinely lingers
# there -- its real motion falls to about a pixel a frame -- and at a
# 4px line width that reads as the tracer stopping. True, and it looks
# broken.
#
# A FLOOR, NOT A POWER, and the difference is the whole lesson. The
# first version raised every frame's share to 0.5, which lifted the
# apex from 1.00px a frame to 1.97 -- but it took 42% off the LAUNCH
# (13.7 to 7.9) and added 34% to the descent (2.68 to 3.58). The
# ascent came out slower than the descent, which is backwards for a
# golf shot and exactly what the operator saw.
#
# Lifting only the frames below the floor costs a third as much: at
# 2.5 the apex reaches 2.13, the launch gives up 13% (13.7 to 11.9)
# and the descent is left alone (2.68 to 2.75).
#
# IT IS A PRESENTATION CHOICE AND NOT A MEASUREMENT. The ball's
# timing still shapes the curve and still comes from the clocks; this
# is only how fast the line is uncovered along it. 0 disables.
TIP_MIN_ADVANCE_PX = 2.5


def _ease_reveal(counts: list, samples: list,
                 pace: float = 1.0) -> list:
    """Redistribute the reveal so the apex does not stand still.

    Zero-sum by construction: same frames, same curve, same first and
    last count. Only the share each frame gets changes -- a frame
    crawling at a pixel is lifted to the floor, and the renormalising
    takes that back from every frame in proportion, which is a few
    percent each rather than a third off the strike.
    """
    if TIP_MIN_ADVANCE_PX <= 0 or len(counts) < 4 or len(samples) < 4:
        return counts
    try:
        cum = [0.0]
        for j in range(1, len(samples)):
            # A GAP IS NOT LENGTH. When the ball leaves the top of the
            # frame there are no samples until it returns, and the two
            # either side of the hole can be a long way apart across
            # the top -- 154px on the clip this was measured from. The
            # renderer never draws that: `_groups` breaks the polyline
            # wherever the frames jump, precisely so the clipped apex
            # does not become a flat bar along the top edge.
            #
            # Billing those pixels as curve length spent the tip's
            # whole budget on a stretch nothing draws. The tip crossed
            # the hole 36 frames before the ball did, then dumped the
            # change into the descent -- 170px in a single frame, which
            # is the re-entry "jumping down too far" an operator sees.
            if samples[j][0] - samples[j - 1][0] > 2:
                cum.append(cum[-1])
                continue
            cum.append(cum[-1] + math.hypot(
                float(samples[j][1]) - float(samples[j - 1][1]),
                float(samples[j][2]) - float(samples[j - 1][2])))
        total = cum[-1]
        if total <= 1.0:
            return counts

        def _len_at(c):
            return cum[min(max(int(c) - 1, 0), len(cum) - 1)]

        w = []
        for i in range(len(counts)):
            _d = _len_at(counts[i]) - (_len_at(counts[i - 1]) if i else 0.0)
            # ONLY THE CRAWLING FRAMES ARE LIFTED. Everything already
            # moving keeps its own share, so the strike off the tee
            # stays a strike and the descent is not inflated to pay
            # for the apex.
            w.append(max(_d, TIP_MIN_ADVANCE_PX))
        _sw = sum(w) or 1.0
        out, acc = [], 0.0
        for i in range(len(counts)):
            acc += w[i]
            # THE PACE BELONGS HERE, IN DISTANCE, not on the index
            # counts afterwards.
            #
            # Scaling the finished counts was the first attempt and it
            # made the complaint worse. Index and distance are not
            # proportional -- the samples bunch up at the crest, where
            # the ball crawls -- so doubling the INDEX advance doubles
            # the pixels off the tee and barely moves the tip at the
            # apex. The fast part got faster, the crawl stayed a crawl,
            # and the unevenness that was already there was amplified.
            #
            # Here every frame's share of the ARC is multiplied, so the
            # tip speeds up by the same percentage everywhere, crest
            # included. Clamped at the full length: a pace that would
            # run past the end finishes early and holds, which is the
            # honest consequence of asking for it.
            _want = min(total, float(pace) * total * acc / _sw)
            lo, hi = 0, len(cum) - 1
            while lo < hi:
                mid = (lo + hi) // 2
                if cum[mid] < _want:
                    lo = mid + 1
                else:
                    hi = mid
            out.append(max(1, min(lo + 1, len(samples))))
        # Monotone, and the last frame still shows the whole curve.
        for i in range(1, len(out)):
            out[i] = max(out[i], out[i - 1])
        out[-1] = len(samples)
        return out
    except Exception:  # noqa: BLE001
        return counts


def render_tracer_video(
    input_path: Path,
    output_path: Path,
    ball_rest_xy_native: tuple[float, float] | None,
    impact_frame_idx: int,
    track_frames: list[dict],
    target_xy: tuple[float, float] | None = None,
    target_frame: int | None = None,
    write_start: int | None = None,
    write_end: int | None = None,
    rest_verified: bool = False,
    apex_lift: float = 0.0,
    apex_at: float = 0.5,
    projected_frames: set | None = None,
    layers_only: bool = False,
    size_hint: "tuple[int, int, float] | None" = None,
    style: "str | dict | None" = None,
) -> dict:
    """Render an MP4 of the source video with a progressive dashed
    tracer line overlaid.

    The line stops at the parabola's apex (its mathematical vertex)
    unless the last kept anchor sits visually below the apex by at
    least DESCENT_THRESHOLD_PX — the signal that the operator (or
    AI) actually confirmed the ball coming back down. Without that
    signal we'd rather end at the peak than draw a "phantom descent"
    produced by the parabola fit's vertex landing between marks the
    operator placed near the apex.

    The tracer:
      - Starts at the ball's at-rest position (anchored at the impact
        frame so the line begins right where the ball was struck).
      - Extends through each subsequent frame's found ball position.
      - Holds the last-known geometry on frames where the ball wasn't
        found, so the line doesn't flicker.
      - A small blue ring continuously marks the at-rest position so
        the operator can see where the ball started.
      - A yellow ring on the current frame marks the live ball location
        when the tracker has one.

    `track_frames` is the per-frame list from track_ball_after_impact:
    each entry has `frame`, `found`, and (when found) native pixel
    `x`/`y`.

    Returns::

        {
          "ok": bool,
          "error": str | None,
          "n_points": int,      # length of the rendered tracer line
          "frame_range": [int, int] | None,
          "fps": float | None,
          "saved_path": str | None,
        }

    The written file is H.264 at `H264_CRF_INTERMEDIATE`, via
    `FrameWriter`. It USED TO BE raw mp4v from OpenCV, and this
    docstring used to make the caller responsible for transcoding it
    before a browser saw it -- a rule every caller had to remember
    about a file that is re-encoded two or three more times anyway.
    It is playable as written now, so the obligation is gone rather
    than merely satisfied.

    Without ffmpeg `FrameWriter` falls back to the old mp4v writer,
    and `transcode_for_web` still recognises and fixes that.
    """
    info: dict = {
        "ok": False,
        "error": None,
        "n_points": 0,
        "frame_range": None,
        "fps": None,
        "saved_path": None,
    }
    # ── WHICH TRACER, RESOLVED ONCE ───────────────────────────────
    #
    # The caller may name a style, hand one over whole, or say
    # nothing and get the deployment's own. Resolved here so the
    # frame loop and the layers branch below cannot end up drawing
    # two different lines from the same call.
    _style = (style if isinstance(style, dict)
              else (tracer_style.get(style) if style
                    else tracer_style.current()))
    info["style"] = _style.get("name")

    if not HAS_CV:
        info["error"] = "opencv not installed"
        return info

    # ── EVERYTHING ABOVE THE FRAME LOOP IS GEOMETRY ────────────────
    #
    # The ~1000 lines between here and the writer -- the fit, the
    # outlier rejection, the apex, the reveal schedule, the clipping
    # at the frame edges -- touch the video for exactly three
    # numbers: its frame rate and its size. Nothing else in them
    # reads a pixel.
    #
    # Which is what makes `layers_only` possible. The single-pass
    # produce needs the tracer as an overlay to hand ffmpeg, not as a
    # video: the same geometry, drawn onto transparency instead of
    # onto frames this function would otherwise decode and encode on
    # its own. Measured, that decode and encode is 16.6s of a 24.5s
    # stage, for a line that takes under a second to draw.
    #
    # So with a size hint there is no capture at all, and the
    # arithmetic below is unchanged and shared rather than copied --
    # a second implementation of where a tracer goes is how the
    # overlay and the clip come to disagree.
    cap = None
    if layers_only and size_hint is not None:
        width, height, fps = (int(size_hint[0]), int(size_hint[1]),
                              float(size_hint[2]) or 30.0)
    else:
        cap = cv2.VideoCapture(str(input_path))
        if not cap.isOpened():
            info["error"] = "could not open source video"
            return info
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    info["fps"] = float(fps)

    # Build {frame_idx: (x, y, is_manual)} for every successfully-located
    # ball. Manual entries are operator-confirmed: the fit treats them
    # as pinned ground truth (never rejected, heavily weighted).
    points_by_frame: dict[int, tuple[int, int, bool]] = {}
    # AI-PLOTTED LAUNCH POINTS. The vision model looked at the ball frame
    # by frame through the motion-blur zone right after impact — the part
    # of the flight the pixel tracker is worst at and where MOG2 sees only
    # body motion. They are the best evidence we have for where the flight
    # begins, so they are treated as ground truth alongside the operator's
    # own clicks: never outlier-rejected, and weighted so the fitted curve
    # goes through them rather than averaging them against motion dots.
    # (Kept separate from the `manual` flag, which ALSO switches the
    # renderer into operator-plot mode — that would throw away the rest of
    # the flight.)
    priority_frames: set[int] = set()
    # PROJECTED POINTS ARE NOT EVIDENCE, SO THEY DO NOT GET A VOTE.
    #
    # Where the caller has carried a line on past the last measurement --
    # a Bezier to a landing, or the measured ray continued off the top of
    # the frame -- those points are a projection, not something a camera
    # saw. Fed into the fit below as ordinary anchors they do not merely
    # extend the curve, they RESHAPE it: one global quadratic is solved
    # over measured and projected together, so a long projected tail
    # drags the measured section off the ball's actual track. That is the
    # opposite of the rule, which is that we never veer from the MOG2
    # path.
    #
    # So they are held out of the fit entirely and drawn afterwards, in
    # frame order, exactly where the caller put them. They continue the
    # line; they cannot bend it.
    _proj_frames: set[int] = {int(f) for f in (projected_frames or set())}
    _projected: list[tuple[int, int, int]] = []
    for rec in track_frames or []:
        if not rec.get("found"):
            continue
        x = rec.get("x")
        y = rec.get("y")
        f = rec.get("frame")
        if f is None or x is None or y is None:
            continue
        if int(f) in _proj_frames or rec.get("projected"):
            try:
                _projected.append((int(f), int(x), int(y)))
            except (TypeError, ValueError):
                pass
            continue
        try:
            points_by_frame[int(f)] = (int(x), int(y), bool(rec.get("manual", False)))
            if rec.get("source") in ("launch", "ai") or rec.get("priority"):
                priority_frames.add(int(f))
        except (TypeError, ValueError):
            continue

    # The full ordered list of tracer anchors: rest position first,
    # then every found-ball position in chronological order. We also
    # track which anchor indices came from manual edits so they can
    # be pinned + weighted in the fit.
    anchors: list[tuple[int, int, int]] = []  # (frame, x, y)

    def _append_projected(sp: list) -> list:
        """Continue the drawn line with the caller's projected points,
        joined smoothly.

        Only points BEYOND the fitted section are taken: the fit may
        already have been truncated at the apex, and a projection
        starting behind that would jump backwards.

        THE JOIN HAS TO BE INVISIBLE, and appending the caller's points
        raw does not manage it. Two things go wrong. The fitted section
        ends at polyval's prediction while the projection starts from
        the last MEASURED point, so the line steps sideways; and the two
        arrive at different angles, so it corners. Measured on a real
        flight: a 50 degree turn at the seam, plainly visible as a kink.
        On top of that the projection is rounded to whole pixels per
        frame, and at two or three pixels a frame that rounding is a
        staircase, worth 25 degrees a step on its own.

        So the tail is REBUILT rather than appended, as a chain of
        steps: it starts at the exact point the drawn curve ends, and
        each step is the caller's own step for that frame, with the
        first few rotated from the angle the drawn curve arrives at
        toward the angle the projection wants. Position and direction
        are continuous, and the steps are accumulated in floating point
        so the rounding staircase never compounds.

        A chain, specifically, and not a curve fitted to the same
        constraints. Fitting a quadratic through the drawn end WITH the
        drawn end's velocity is the obvious thing and it fails badly:
        the fitted curve leaves at around five pixels a frame while a
        projection of a receding ball crawls at two, so the curvature
        needed to reconcile them turns the line right around. That drew
        a hairpin at the top of the frame. Interpolating between two
        steps that point the same way cannot reverse.
        """
        if not _projected:
            return sp
        _f_end = max((int(p[0]) for p in sp), default=None)
        _tailp = sorted(
            (p for p in _projected
             if _f_end is None or int(p[0]) > _f_end),
            key=lambda p: p[0],
        )
        if not _tailp:
            return sp
        if not sp or not HAS_NP or len(_tailp) < 2:
            return list(sp) + _tailp
        try:
            # The angle the drawn line ARRIVES at, off the last few
            # points rather than the last two: two whole-pixel points on
            # a slow stretch give a direction that is mostly rounding.
            _base = sp[-5:] if len(sp) >= 5 else list(sp)
            _bf = np.array([float(p[0]) for p in _base])
            _ux = _uy = 0.0
            if len(_base) >= 2 and _bf[-1] > _bf[0]:
                _ax = float(np.polyfit(
                    _bf, np.array([float(p[1]) for p in _base]), 1)[0])
                _ay = float(np.polyfit(
                    _bf, np.array([float(p[2]) for p in _base]), 1)[0])
                _an = math.hypot(_ax, _ay)
                if _an > 0:
                    _ux, _uy = _ax / _an, _ay / _an
            _BLEND = 6           # frames to turn from one into the other
            _px = float(sp[-1][1])
            _py = float(sp[-1][2])
            _prev = None
            _out = []
            for _i, _p in enumerate(_tailp):
                _gap = 1
                if _prev is None:
                    _vx = float(_p[1]) - float(sp[-1][1])
                    _vy = float(_p[2]) - float(sp[-1][2])
                    _gap = max(1, int(_p[0]) - int(sp[-1][0]))
                else:
                    _vx = float(_p[1]) - _prev[0]
                    _vy = float(_p[2]) - _prev[1]
                _prev = (float(_p[1]), float(_p[2]))
                _vn = math.hypot(_vx, _vy)
                if _i < _BLEND and _vn > 0 and (_ux or _uy):
                    # w=0 leaves along the drawn line, w=1 is entirely
                    # the caller's step. The step LENGTH is the
                    # caller's throughout -- only the angle is eased.
                    _w = (_i + 1) / float(_BLEND + 1)
                    _mx = (1.0 - _w) * _ux * _vn + _w * _vx
                    _my = (1.0 - _w) * _uy * _vn + _w * _vy
                    _mn = math.hypot(_mx, _my)
                    if _mn > 0:
                        _vx, _vy = _mx * _vn / _mn, _my * _vn / _mn
                # BRIDGE THE HOLE, ALONG THE STEP THAT IS ACTUALLY
                # TAKEN. The fitted section can stop several frames
                # short of where the projection starts -- the apex and
                # descent rules both trim it -- and the first step then
                # covers that whole gap in one go: a 10.8px segment
                # among 3px neighbours, at its own angle, which reads as
                # a notch. So it is spread over the frames it spans --
                # and spread AFTER the blend above, not before. Bridging
                # the raw step and then landing on the blended one put a
                # 56 degree corner at the last bridged point, which is
                # worse than the notch it replaced.
                if _gap > 1:
                    for _g in range(1, _gap):
                        _out.append((
                            int(sp[-1][0]) + _g,
                            int(round(_px + _vx * _g / _gap)),
                            int(round(_py + _vy * _g / _gap)),
                        ))
                _px += _vx
                _py += _vy
                _out.append((int(_p[0]), int(round(_px)), int(round(_py))))
            return list(sp) + _out
        except Exception:  # noqa: BLE001
            return list(sp) + _tailp

    manual_anchor_idxs: set[int] = set()
    rest_anchor_frame: int | None = None
    rest_added = False

    def _launch_origin() -> tuple[int, int] | None:
        """Physics-implied launch point: extrapolate the earliest flight
        detections linearly BACK to the impact frame. When the resting
        ball was never found (or the anchor is a wrist-position
        fallback), this is where the tracer should visually begin — on
        the flight line at the ground, not mid-body on the golfer."""
        if not HAS_NP:
            return None
        pts = sorted(points_by_frame.items())[:6]
        if len(pts) < 3:
            return None
        fs = [float(f) for f, _ in pts]
        if fs[-1] - fs[0] < 1:
            return None
        xs = [float(p[0]) for _, p in pts]
        ys = [float(p[1]) for _, p in pts]
        try:
            cx = np.polyfit(fs, xs, 1)
            cy = np.polyfit(fs, ys, 1)
        except Exception:  # noqa: BLE001
            return None
        f0 = float(int(impact_frame_idx))
        ox = float(np.polyval(cx, f0))
        oy = float(np.polyval(cy, f0))
        # The origin is on the ground: never ABOVE the first detection.
        oy = max(oy, ys[0])
        ox = min(max(ox, 0.0), float(width - 1))
        oy = min(max(oy, 0.0), float(height - 1))
        return int(round(ox)), int(round(oy))

    if ball_rest_xy_native is not None:
        rest_anchor_frame = max(
            0, int(impact_frame_idx) - REST_ANCHOR_FRAMES_BEFORE_IMPACT,
        )
        rx = int(round(float(ball_rest_xy_native[0])))
        ry = int(round(float(ball_rest_xy_native[1])))
        # Guard: the resting-ball anchor is pinned, weighted 10x, and the
        # rendered curve is forced to START exactly on it — so a mis-
        # detected rest (the AI latching onto a bright object off to the
        # side, e.g. a white sign / backboard / reflection) drags the whole
        # tracer origin there, with no per-frame card to reveal it. Only
        # trust the rest when it's spatially consistent with the real ball
        # track: the ball starts AT rest and the first captured detection is
        # right after impact, so rest should sit near the track. If it's far
        # from EVERY detected position, it's almost certainly wrong — drop it
        # and let the line begin at the first real detection instead.
        manual_pts = [(x, y) for (x, y, m) in points_by_frame.values() if m]
        ref_pts = manual_pts or [
            (x, y) for (x, y, _m) in points_by_frame.values()
        ]
        drop_rest = False
        # rest_verified = the departure walk WATCHED the ball sit on this
        # exact spot frame by frame and saw it leave, which also gave us
        # the impact frame. When we have that, the start point is settled
        # and NOTHING below gets to move it. The two guards that follow
        # both reason from the tracked points — and the tracked points are
        # the weak part when the launch is blurred and tracking only locks
        # on far up the flight. Measured on a real swing: rest verified by
        # departure, nearest detection 592px away, guard limit 485px, so
        # the correct anchor was discarded and the line started 592px up
        # the arc.
        if len(ref_pts) >= 2 and not rest_verified:
            diag = math.hypot(width, height) or 1.0
            # Generous threshold: a real ball can rise a long way before the
            # tracker first locks on, so only reject a rest that's WILDLY off
            # (a bright sign / backboard / reflection halfway across frame).
            max_off = 0.33 * diag
            nearest = min(math.hypot(rx - dx, ry - dy) for dx, dy in ref_pts)
            if nearest > max_off:
                drop_rest = True
                info["rest_anchor_dropped"] = {
                    "xy": [rx, ry],
                    "nearest_detection_px": round(float(nearest), 1),
                    "threshold_px": round(max_off, 1),
                }
                log.info(
                    "ai_tracer: dropped resting-ball anchor at (%d,%d) — "
                    "%.0fpx from nearest ball detection (> %.0f) — starting "
                    "line at the ball's launch point instead",
                    rx, ry, nearest, max_off,
                )
        if drop_rest:
            rest_anchor_frame = None  # no longer a valid anchor-0 rest
        else:
            # LAUNCH-ORIGIN CORRECTION: the anchor may be a WRIST
            # fallback (rest ball never found) — plausible enough to
            # survive the wild-offset guard above, but visually wrong:
            # the tracer starts mid-body instead of at the ball. The
            # flight itself tells us where it began — if the anchor
            # sits well ABOVE the extrapolated launch point or far off
            # the flight line, relocate it to the physics-implied
            # origin. A genuinely-found rest agrees with the
            # extrapolation and passes through untouched.
            #
            # Skipped entirely for a departure-verified rest: this exists
            # to rescue a WRIST fallback that never saw a ball, and a spot
            # we watched the ball leave is not that.
            _orig = None if rest_verified else _launch_origin()
            if _orig is not None:
                _diag = math.hypot(width, height) or 1.0
                _above = _orig[1] - ry  # >0 => anchor is above the origin
                _dist = math.hypot(rx - _orig[0], ry - _orig[1])
                if _above > 0.05 * height or _dist > 0.12 * _diag:
                    info["rest_anchor_relocated"] = {
                        "from": [rx, ry],
                        "to": [_orig[0], _orig[1]],
                        "above_px": round(float(_above), 1),
                        "dist_px": round(float(_dist), 1),
                    }
                    log.info(
                        "ai_tracer: start anchor at (%d,%d) disagrees "
                        "with the flight's launch origin (%d,%d) — "
                        "relocating the tracer start to the origin",
                        rx, ry, _orig[0], _orig[1],
                    )
                    rx, ry = _orig
            # THE BALL CANNOT BE ON THE TEE AND IN THE AIR AT THE SAME
            # INSTANT, and it was being told exactly that.
            #
            # `REST_ANCHOR_FRAMES_BEFORE_IMPACT` is 0, so the rest
            # anchor lands on `impact_frame_idx` -- and the ascent
            # produce passes the frame MOG2 FIRST SAW THE BALL AIRBORNE
            # as that. On a swing where the departure watch never
            # concluded they are the same number, so the fit was given
            # the ball at the tee and 240px up the flight at one frame.
            #
            # Everything that looks wrong in the finished clip follows
            # from that one contradiction. Measured on event 349: the
            # three lowest tracked points were thrown out as outliers,
            # the y-curvature needed to climb 240px in a single frame
            # put a FAKE APEX inside the tracked range at f3665, the
            # apex truncation then stopped the line three dots early,
            # and approaching that fake apex the curve flattened and ran
            # sideways -- a tracer visibly curving right over a chain of
            # dots that is dead straight.
            #
            # So when the anchor is not strictly before the flight, it
            # is moved back by the flight's OWN measured speed over the
            # gap it has to cross. The ball is faster near the tee than
            # where it was tracked, so this errs on the early side --
            # the line starts a fraction before the strike rather than
            # asking the curve to do something impossible. Same swing,
            # anchor moved back: nothing rejected, every dot drawn, the
            # line within 8px of all of them, and the apex back out at
            # f3680 where it belongs.
            _tp = sorted(points_by_frame.items())[:6]
            if _tp and rest_anchor_frame is not None \
                    and rest_anchor_frame >= _tp[0][0]:
                _f1, (_x1, _y1, _m1) = _tp[0]
                _sp = 0.0
                if len(_tp) >= 2:
                    _df = float(_tp[-1][0] - _tp[0][0])
                    if _df > 0:
                        _sp = math.hypot(
                            _tp[-1][1][0] - _x1, _tp[-1][1][1] - _y1) / _df
                _gap = math.hypot(rx - _x1, ry - _y1)
                _back = 1
                if _sp > 0.5 and _gap > 0:
                    _back = max(1, min(90, int(round(_gap / _sp))))
                log.info(
                    "ai_tracer: the rest anchor sat on f%d, the same frame "
                    "as the first tracked point %.0fpx away — moving it "
                    "back %d frame(s) to f%d at the flight's own %.1fpx/"
                    "frame, so the fit is not asked to be in two places "
                    "at once",
                    rest_anchor_frame, _gap, _back, _f1 - _back, _sp,
                )
                info["rest_anchor_backdated"] = {
                    "from_frame": int(rest_anchor_frame),
                    "to_frame": int(_f1 - _back),
                    "gap_px": round(float(_gap), 1),
                    "flight_px_per_frame": round(float(_sp), 2),
                }
                rest_anchor_frame = max(0, int(_f1) - _back)
            anchors.append((rest_anchor_frame, rx, ry))
            rest_added = True
    else:
        # No rest anchor at all — synthesize one at the extrapolated
        # launch origin so the tracer still starts at the ball's
        # departure point instead of popping in at the first detection.
        _orig = _launch_origin()
        if _orig is not None:
            rest_anchor_frame = max(
                0, int(impact_frame_idx) - REST_ANCHOR_FRAMES_BEFORE_IMPACT,
            )
            info["rest_anchor_synthesized"] = {"xy": [_orig[0], _orig[1]]}
            log.info(
                "ai_tracer: no rest anchor — starting the tracer at the "
                "extrapolated launch origin (%d,%d)", _orig[0], _orig[1],
            )
            anchors.append((rest_anchor_frame, _orig[0], _orig[1]))
            rest_added = True
    # Manual points MERGE with the auto-detected ones: the operator's
    # clicks are pinned ground truth (never rejected, 10x weight in the
    # fit) but the auto points stay in — the common workflow is mapping
    # a few frames the detector missed (e.g. the blurred launch) while
    # keeping the detector's good arc. The old behaviour dropped EVERY
    # auto point the moment one manual existed, so two early clicks
    # rendered as a tiny spline through just those clicks and the whole
    # detected flight vanished from the tracer.
    has_manual = any(m for (_x, _y, m) in points_by_frame.values())
    n_auto_pts = sum(1 for (_x, _y, m) in points_by_frame.values() if not m)
    priority_anchor_idxs: set[int] = set()
    for f in sorted(points_by_frame):
        x, y, is_manual = points_by_frame[f]
        if is_manual:
            manual_anchor_idxs.add(len(anchors))
        elif f in priority_frames:
            priority_anchor_idxs.add(len(anchors))
        anchors.append((f, x, y))

    # Fit a smooth parabola through the anchors with iterative outlier
    # rejection. The rendered line is sampled from the fit at every
    # integer frame — a single quadratic — so the result is always a
    # smooth parabola. A bad click (operator or AI) that breaks the
    # parabolic shape gets thrown out before it can yank the curve;
    # legitimate marks with small click jitter just blend into the
    # fit.
    smoothed_points: list[tuple[int, int, int]] = []  # (frame, x, y)
    last_kept_frame_global: int | None = None
    # Set only when the arc was carried past the last measured or
    # plotted frame. See `TRACER_ARC_EXTEND_SEC`.
    _arc_extended_to: dict | None = None
    rejected_frames: set[int] = set()
    # Observed-progress tip timing (parametric-fit renders only) —
    # (first_frame, last_frame, per-frame visible counts). None keeps
    # the plain f<=frame_idx reveal.
    reveal_sched: tuple[int, int, list[int]] | None = None

    # When the operator has manually plotted the trajectory, draw the line
    # straight THROUGH their points (per-frame linear interpolation between
    # consecutive plotted anchors) instead of the parametric x=linear /
    # y=quadratic parabola. That model assumes a down-the-line shot whose x
    # moves monotonically; a ball hit up-and-over (x goes one way then back)
    # can't be represented as a straight-line x, so the descent rendered on
    # the wrong side of the golfer. Interpolating through the marks honours
    # exactly what was plotted — up AND down, on the correct side.
    # Manual-ONLY render (Catmull spline through the clicks) applies only
    # when the operator plotted the entire path themselves and there are
    # no auto points to blend with — e.g. a shot the detector missed
    # completely, or an up-and-over flight the parametric fit can't
    # represent. With auto points present, manual marks act as pinned
    # anchors inside the robust fit instead.
    manual_render = False
    if has_manual and n_auto_pts == 0 and len(anchors) >= 2:
        # Draw a SMOOTH Catmull-Rom spline through the plotted anchors.
        # It still passes through every plotted point, but curves smoothly
        # between them instead of connecting them with straight segments
        # (which read as a squiggly, kinked line).
        manual_render = True
        pts = sorted(anchors, key=lambda a: a[0])
        n = len(pts)
        _mprev = None  # (x, y, inside) for frame-edge clipping

        def _catmull(p0, p1, p2, p3, t):
            # Standard Catmull-Rom basis; p1→p2 is the drawn segment,
            # p0/p3 are the neighbouring points that set its tangents.
            t2 = t * t
            t3 = t2 * t
            return 0.5 * (
                (2.0 * p1)
                + (-p0 + p2) * t
                + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
            )

        for i in range(n - 1):
            f1, x1, y1 = pts[i]
            f2, x2, y2 = pts[i + 1]
            _, x0, y0 = pts[i - 1] if i >= 1 else pts[i]
            _, x3, y3 = pts[i + 2] if i + 2 < n else pts[i + 1]
            span = f2 - f1
            if span <= 0:
                continue
            for ff in range(f1, f2):
                t = (ff - f1) / float(span)
                xi = float(_catmull(x0, x1, x2, x3, t))
                yi = float(_catmull(y0, y1, y2, y3, t))
                inside = 0 <= xi < width and 0 <= yi < height
                if inside:
                    if _mprev is not None and not _mprev[2]:
                        cxr, cyr = _clip_point_to_frame(
                            xi, yi, _mprev[0], _mprev[1], width, height,
                        )
                        smoothed_points.append(
                            (ff, int(round(cxr)), int(round(cyr))),
                        )
                    smoothed_points.append(
                        (ff, int(round(xi)), int(round(yi))),
                    )
                elif _mprev is not None and _mprev[2]:
                    cxr, cyr = _clip_point_to_frame(
                        _mprev[0], _mprev[1], xi, yi, width, height,
                    )
                    smoothed_points.append(
                        (ff, int(round(cxr)), int(round(cyr))),
                    )
                _mprev = (xi, yi, inside)
        f_last, x_last, y_last = pts[-1]
        if 0 <= x_last < width and 0 <= y_last < height:
            smoothed_points.append((f_last, x_last, y_last))

        # ── AND IT KEEPS BEING DRAWN UNTIL THE CUT ────────────────
        #
        # "Just have the draw arc go further." A Catmull-Rom spline
        # has no opinion past its last point, so the arc is carried
        # on by the speed and curvature of the frames just drawn --
        # the operator's own plotted arc, continued, bounded by the
        # cut and by `TRACER_ARC_EXTEND_SEC`.
        #
        # THIS IS NOT THE EXTENDER BELOW. That one aimed at a marked
        # landing and bent the line to reach it; this one changes
        # nothing about where the arc is going.
        _to = _arc_extend_to(f_last, write_end, fps)
        if _to is not None:
            _cont = _arc_continuation(
                smoothed_points, _to, width, height)
            if _cont:
                _arc_extended_to = _arc_extend_record(
                    f_last, _cont[-1][0], write_end, fps,
                    asked_for=_to)
                smoothed_points.extend(_cont)

        # ── AND IT IS NOT AIMED AT THE LANDING ────────────────────
        #
        # Distinct from the continuation just above, which carries the
        # arc on along its own curve and changes nothing about where
        # that curve is going. THIS is the extender, and it stays off.
        #
        # This continued past the last plotted point toward the marked
        # landing on a Bezier, which is right when the points came from
        # MOG2 and it lost the ball -- the first part of the flight is
        # measured and the rest has to be carried somehow.
        #
        # It is wrong when a PERSON drew the line. On #2074 swing 1001
        # the operator plotted 281 frames, f1141 to f1426, all the way
        # over the apex and down the far side; the render then carried
        # it further still and bent it right, toward a landing the
        # drawn arc had already answered. "The whole point of drawing
        # the flight arc is that we don't need the app to guess."
        #
        # So on this branch the line ends where the plotting ended. The
        # tee half is cut at the cutover anyway, which is normally
        # earlier again -- and where it is not, a line that stops is
        # honest in a way an invented continuation is not.
        _crest = {}
        _tail, _bt, _twhy = [], None, (
            "the operator plotted this flight; it ends where they "
            "stopped rather than being extrapolated")
        if not _tail:
            info["tail"] = {
                "kind": None, "frames": 0, "why": _twhy,
                "target": ([round(float(target_xy[0]), 1),
                            round(float(target_xy[1]), 1)]
                           if target_xy is not None else None),
                "land_frame": (int(target_frame)
                               if target_frame is not None else None),
            }
            log.info("tracer tail: none drawn — %s", _twhy)
        if _tail:
            # WHICH MODEL DREW IT. Three can, they disagree about the
            # shape, and "why does this one slice and that one not"
            # is unanswerable without the name.
            log.info("tracer tail: %s model drew %d frame(s), apex y=%d",
                     _bt, len(_tail), min(q[2] for q in _tail))
            smoothed_points = _join_tail(smoothed_points, _tail)
            # THE SAME NUMBERS THE OTHER BRANCH RECORDS. This one is
            # what the wizard's own render goes through, and leaving it
            # blank meant a swing rendered here had no aim point and no
            # tail to show the operator afterwards -- the editor would
            # open on nothing and look broken.
            info["tail"] = {
                "kind": _bt,
                "frames": len(_tail),
                "from_frame": int(_tail[0][0] - 1),
                "to_frame": int(_tail[-1][0]),
                "target": ([round(float(target_xy[0]), 1),
                            round(float(target_xy[1]), 1)]
                           if target_xy is not None else None),
                "land_frame": (int(target_frame)
                               if target_frame is not None else None),
                "apex_y": int(min(p[2] for p in _tail)),
                # HOW HARD IT TURNS AT ITS SHARPEST. See
                # `apex_sharpness`: a corner at the top passes
                # both existing guards and is the thing a tracer
                # must never do, so it travels with every clip.
                "sharpness": apex_sharpness(_tail),
                    # The tip pace this clip was drawn at, so the
                    # produce log can say it on the line the
                    # operator reads rather than the renderer's own.
                    "pace": TRACER_PACE,
                    # What `open_crest` did, or why it did not --
                    # carried here so the produce log can say it
                    # on the line the operator already reads,
                    # rather than on a second logger.
                    "crest": dict(_crest) if _crest else None,
                "end_xy": [int(_tail[-1][1]), int(_tail[-1][2])],
                "apex_lift": round(float(apex_lift), 1),
                "apex_at": round(float(apex_at), 3),
                "points": [[int(x), int(y)] for _f, x, y
                           in _tail[::max(1, len(_tail) // 40)]]
                + [[int(_tail[-1][1]), int(_tail[-1][2])]],
            }
            log.info(
                "tracer tail (manual): %s, %d frames from f%d toward %s",
                _bt, len(_tail), pts[-1][0],
                (f"({target_xy[0]:.0f}, {target_xy[1]:.0f})"
                 if target_xy is not None
                 else "no target — free flight to the frame edge"),
            )

        last_kept_frame_global = (
            smoothed_points[-1][0] if smoothed_points else None
        )

    # The rest position AND every manual click are immune to outlier
    # rejection — the operator's plotted points are ground truth, so the
    # fitted curve is forced to keep (and hug) them instead of tossing
    # them as "outliers" relative to a fit the AI points had skewed.
    rest_is_anchor_zero = rest_added
    # AI launch points are pinned alongside the operator's clicks: the
    # request is that nothing overrides them, so they must survive outlier
    # rejection even when the MOG2 dots outnumber them.
    pinned_set: set[int] = set(manual_anchor_idxs) | priority_anchor_idxs
    if rest_is_anchor_zero:
        pinned_set.add(0)
    if not pinned_set:
        pinned_set = None  # type: ignore[assignment]
    if len(anchors) > 1:
        # Rest = 10×, manual = 10×, AI-detected = 1×. The bumped
        # weight on the rest + manual marks keeps the fitted parabola
        # within a few pixels of every confirmed point instead of
        # averaging them out with the AI detections.
        weight_list = []
        for i in range(len(anchors)):
            if (rest_is_anchor_zero and i == 0) or i in manual_anchor_idxs:
                weight_list.append(10.0)
            elif i in priority_anchor_idxs:
                # Same standing as a confirmed point — the curve goes
                # THROUGH the AI plot, it doesn't average it against
                # foliage flicker.
                weight_list.append(10.0)
            else:
                weight_list.append(1.0)
    else:
        weight_list = None
    fit = (
        None if manual_render
        else _robust_quadratic_fit(
            anchors, pinned_indices=pinned_set, weights=weight_list,
        )
    )
    if fit is not None:
        x_coef, y_coef, rejected_indices = fit
        rejected_frames = {anchors[i][0] for i in rejected_indices}
        kept = [a for i, a in enumerate(anchors) if i not in rejected_indices]
        kept_indices = [
            i for i in range(len(anchors)) if i not in rejected_indices
        ]

        # Re-fit constrained to pass EXACTLY through the rest anchor.
        # The unconstrained weighted fit lands the parabola "near" the
        # rest (weight=10x) but not on it; pinning the first rendered
        # point to the exact rest pixel then created a visible kink
        # between that pinned point and polyval's prediction at the
        # next frame. Constraining the curve through the rest moves
        # the math, not the geometry: every rendered point comes from
        # polyval and the line starts exactly on the ball with no
        # discontinuity.
        if (
            rest_is_anchor_zero and HAS_NP and len(kept) >= 3
            and rest_anchor_frame is not None and 0 in kept_indices
            # Both degrees are handled below now, each constrained at its
            # own degree, so a quadratic x is no longer clobbered and no
            # longer a reason to skip starting the line on the ball.
            and len(x_coef) in (2, 3)
        ):
            try:
                f0 = float(rest_anchor_frame)
                x0_rest = float(anchors[0][1])
                y0_rest = float(anchors[0][2])
                kept_frames = np.array([k[0] for k in kept], dtype=float)
                kept_xs = np.array([k[1] for k in kept], dtype=float)
                kept_ys = np.array([k[2] for k in kept], dtype=float)
                if weight_list is not None:
                    kept_ws = np.array(
                        [weight_list[i] for i in kept_indices],
                        dtype=float,
                    )
                else:
                    kept_ws = np.ones(len(kept), dtype=float)
                kept_ws = np.where(kept_ws > 0, kept_ws, 1e-3)
                sqrt_w = np.sqrt(kept_ws)
                # Substitute c = y0 - a·f0² - b·f0 into y = a·f² + b·f + c
                # → (y - y0) = a·(f² - f0²) + b·(f - f0). Standard
                # weighted lstsq on a/b, then back out c.
                u_q = (kept_frames**2 - f0**2) * sqrt_w
                v_q = (kept_frames - f0) * sqrt_w
                A_q = np.column_stack([u_q, v_q])
                b_q = (kept_ys - y0_rest) * sqrt_w
                sol_q, *_ = np.linalg.lstsq(A_q, b_q, rcond=None)
                a_q = float(sol_q[0])
                b_q_coef = float(sol_q[1])
                c_q = y0_rest - a_q * f0 * f0 - b_q_coef * f0
                y_coef = np.array([a_q, b_q_coef, c_q])
                # Same substitution for x, at whatever degree the main
                # fit chose. It used to handle only the linear case and
                # skip the whole refit otherwise -- so on any flight
                # curving enough to need a quadratic x, the constraint
                # never ran and the line did not start on the ball at
                # all. Measured on a real one: it began 40px away, with
                # the ball sitting there in plain view beside it.
                if len(x_coef) == 3:
                    A_x = np.column_stack([
                        (kept_frames**2 - f0**2) * sqrt_w,
                        (kept_frames - f0) * sqrt_w,
                    ])
                    sol_x, *_ = np.linalg.lstsq(
                        A_x, (kept_xs - x0_rest) * sqrt_w, rcond=None,
                    )
                    a_x = float(sol_x[0])
                    b_x_coef = float(sol_x[1])
                    x_coef = np.array([
                        a_x, b_x_coef,
                        x0_rest - a_x * f0 * f0 - b_x_coef * f0,
                    ])
                else:
                    # x = m·f + k constrained by x0 = m·f0 + k.
                    v_x = (kept_frames - f0) * sqrt_w
                    b_x = (kept_xs - x0_rest) * sqrt_w
                    sol_x, *_ = np.linalg.lstsq(
                        v_x[:, None], b_x, rcond=None,
                    )
                    m_x = float(sol_x[0])
                    k_x = x0_rest - m_x * f0
                    x_coef = np.array([m_x, k_x])
            except Exception as exc:
                log.warning(
                    "ai_tracer: rest-constrained refit failed (%s) — "
                    "falling back to unconstrained fit",
                    exc,
                )
        if kept:
            first_frame = kept[0][0]
            last_kept_frame = kept[-1][0]
            # Always originate the drawn line at the struck ball. When the
            # rest anchor was missing or dropped (or the AI's first ball
            # detection is already well into the flight), kept[0] sits up in
            # the air — extend the sampled range back to just before impact
            # so the fitted parabola is drawn from the ball's launch point on
            # the ground, not from wherever tracking first locked on. With a
            # valid rest anchor this is a no-op (kept[0] already sits there).
            launch_frame = max(
                0, int(impact_frame_idx) - REST_ANCHOR_FRAMES_BEFORE_IMPACT,
            )
            if not manual_render and launch_frame < first_frame:
                first_frame = launch_frame
            # Apex truncation: stop the line at the parabola's vertex
            # unless the operator marked CLEAR descent past it. In
            # image coords y grows downward, so the vertex of a > 0
            # is the visual peak.
            #
            # Even in wizard mode we apply this: when manual marks
            # plateau near the peak (several marks at similar y) the
            # math places the vertex BETWEEN them and the polyval
            # samples between those marks dip slightly past it on the
            # way back up — a "phantom descent" the operator didn't
            # mark. Detecting genuine descent: the last anchor sits
            # visually below the predicted apex by at least
            # DESCENT_THRESHOLD_PX. If so the operator confirmed the
            # ball coming down and we render through; if not we stop
            # at the apex frame.
            a_y = float(y_coef[0])
            b_y = float(y_coef[1])
            render_end = last_kept_frame
            DESCENT_THRESHOLD_PX = 30.0
            # Apex truncation is a safeguard for AUTO detections that
            # plateau near the peak. When the operator has manually
            # plotted the arc, they've explicitly told us where the ball
            # goes (up AND down) — render the whole plotted trajectory
            # and never truncate.
            if a_y > 1e-6 and not has_manual:
                apex_frame_f = -b_y / (2.0 * a_y)
                apex_y_predicted = float(np.polyval(y_coef, apex_frame_f))
                last_anchor_y = float(kept[-1][2])
                user_marked_descent = (
                    last_anchor_y > apex_y_predicted + DESCENT_THRESHOLD_PX
                )
                if (
                    not user_marked_descent
                    and first_frame < apex_frame_f < last_kept_frame
                ):
                    render_end = int(round(apex_frame_f))
            # ── AND IT IS DRAWN WHILE THE CLIP IS STILL ON IT ──
            #
            # `render_end` is where the measuring stopped. The cut is
            # where the watching stops, and when the second is later
            # than the first the line sits finished on screen for the
            # difference. Sampling the same parabola over those
            # frames is not a new claim about the ball -- it is the
            # claim the fit already makes, drawn for as long as
            # anybody is looking. See `TRACER_ARC_EXTEND_SEC`.
            # NOT WHERE APEX TRUNCATION STOPPED IT. That safeguard is
            # about a plateau of marks faking a descent, and carrying
            # the curve past the vertex would draw the very descent
            # it exists to withhold. Only a line that stopped because
            # the measuring stopped is carried on.
            _apex_stopped = render_end != last_kept_frame
            if not _apex_stopped:
                # ITS OWN CREST, computed from the very parabola about
                # to be sampled. The apex check above only asks whether
                # the curve had ALREADY turned by `render_end`; without
                # this, carrying it further could cross the vertex and
                # draw the descent that check exists to withhold --
                # which is exactly why the clock bound had to be short.
                _crest = _quad_crest_frame(y_coef[0], y_coef[1])
                _to = _arc_extend_to(render_end, write_end, fps,
                                     crest_frame=_crest)
                if _to is not None:
                    _arc_extended_to = _arc_extend_record(
                        render_end, _to, write_end, fps,
                        crest_frame=_crest)
                    render_end = _to
            last_kept_frame_global = render_end
            # Render every frame at the parabola's prediction — one
            # smooth quadratic from rest to render_end. When the
            # rest-constrained refit above succeeded, polyval at the
            # first frame returns the exact rest pixel by construction,
            # so the line starts on the ball with no kink.
            #
            # SKIP (don't break on) points the parabola predicts outside
            # the frame: a shot that peaks at the very top edge dips
            # briefly off-screen near the apex, and breaking there killed
            # the entire line "on the way up". Skipping lets it draw up to
            # the edge and resume on the descent.
            _prev_raw = None  # (x, y, inside)
            for f in range(first_frame, render_end + 1):
                xf = float(np.polyval(x_coef, f))
                yf = float(np.polyval(y_coef, f))
                inside = 0 <= xf < width and 0 <= yf < height
                if inside:
                    if _prev_raw is not None and not _prev_raw[2]:
                        # Re-entry: start the run exactly ON the frame
                        # edge, not at the first in-frame sample.
                        cxr, cyr = _clip_point_to_frame(
                            xf, yf, _prev_raw[0], _prev_raw[1],
                            width, height,
                        )
                        smoothed_points.append(
                            (f, int(round(cxr)), int(round(cyr))),
                        )
                    smoothed_points.append(
                        (f, int(round(xf)), int(round(yf))),
                    )
                elif _prev_raw is not None and _prev_raw[2]:
                    # Exit: run the line to the frame edge before the
                    # off-screen gap.
                    cxr, cyr = _clip_point_to_frame(
                        _prev_raw[0], _prev_raw[1], xf, yf,
                        width, height,
                    )
                    smoothed_points.append(
                        (f, int(round(cxr)), int(round(cyr))),
                    )
                _prev_raw = (xf, yf, inside)

            # ── AND IT IS NOT AIMED AT THE LANDING ──────────────────
            #
            # Not to be read as "the line stops at the last measured
            # frame": `_arc_extend_to` above carries it on along this
            # same parabola until the cut. What stays off is AIMING
            # it somewhere, which is what this did.
            #
            # This ran `_extend_to_target`: take the curve just
            # sampled, and carry it on toward where the other camera
            # says the ball came down. The argument for it was that
            # MOG2 gives the first part of a flight and loses the ball
            # -- against trees, against sky, off the top of the frame
            # -- while the landing is known, so a measured fragment
            # could be carried to a known endpoint.
            #
            # It is a guess either way, and it reads as one: on #2074
            # and again on #2071 it bent the line right in its last
            # half second, on swings where the operator had plotted
            # the flight themselves and the line had nothing left to
            # learn. "We should never use the extender."
            #
            # THE EARLIER FIX WAS HALF OF THIS ONE. `manual_render`
            # ends the line where the plotting ends, but that branch
            # needs `n_auto_pts == 0` -- a plot with so much as one
            # MOG2 dot beside it comes HERE instead, where the manual
            # anchors are pinned inside the fit and the tail was still
            # drawn. #2071 swing 1002 is exactly that: 282 plotted
            # frames, MOG2 points as well, and the extender ran.
            #
            # So no branch of this renderer invents a continuation.
            # The line ends at the last frame something was measured
            # or plotted on, and the clip is cut before that anyway --
            # the cutover is a second before the OTHER camera picks
            # the ball up, which is earlier than the ascent's own end.
            # A line that simply stops is honest in a way an invented
            # continuation is not.
            _crest = {}
            # ── A REASON, NOT A RECITAL ───────────────────────────
            #
            # This was a fixed string ending "the clip cuts to the
            # green before the line runs out", printed on every clip
            # whether or not the cut came first. On the clip it was
            # read off, the line ended 61 frames BEFORE the cut and
            # the log said the opposite -- which is a day spent
            # looking for a pacing bug in the half of the code that
            # was working.
            #
            # So the second clause is measured. The first is true
            # unconditionally and stays as it is.
            _twhy = ("a tracer is not extended past the last frame the "
                     "ball was measured or plotted on")
            try:
                _lp = (int(smoothed_points[-1][0]) if smoothed_points
                       else None)
                if _lp is None or write_end is None:
                    pass
                elif _lp >= int(write_end):
                    _twhy += ("; the clip cuts to the green at frame "
                              "%d, before the line runs out at %d"
                              % (int(write_end), _lp))
                else:
                    _twhy += ("; the line's last point is frame %d and "
                              "the clip runs to %d, so the reveal is "
                              "stretched over the %d frames between "
                              "rather than the line being carried "
                              "there" % (_lp, int(write_end),
                                         int(write_end) - _lp))
            except (TypeError, ValueError, IndexError):
                pass
            _tail, _bt = [], None
            if _tail:
                smoothed_points = _join_tail(smoothed_points, _tail)
                # RECORDED, NOT JUST LOGGED. Every round of "the tracer
                # still looks wrong" cost a produce, a screenshot and a
                # guess, because the numbers that decided the shape --
                # how long the flight was, where it was aimed, which
                # model drew it -- existed only in a log nobody at the
                # course can read. They travel with the swing now.
                info["tail"] = {
                    "kind": _bt,
                    "frames": len(_tail),
                    "from_frame": int(_tail[0][0] - 1),
                    "to_frame": int(_tail[-1][0]),
                    "target": ([round(float(target_xy[0]), 1),
                                round(float(target_xy[1]), 1)]
                               if target_xy is not None else None),
                    "land_frame": (int(target_frame)
                                   if target_frame is not None else None),
                    "apex_y": int(min(p[2] for p in _tail)),
                    # HOW HARD IT TURNS AT ITS SHARPEST. See
                    # `apex_sharpness`: a corner at the top passes
                    # both existing guards and is the thing a tracer
                    # must never do, so it travels with every clip.
                    "sharpness": apex_sharpness(_tail),
                    # The tip pace this clip was drawn at, so the
                    # produce log can say it on the line the
                    # operator reads rather than the renderer's own.
                    "pace": TRACER_PACE,
                    # What `open_crest` did, or why it did not --
                    # carried here so the produce log can say it
                    # on the line the operator already reads,
                    # rather than on a second logger.
                    "crest": dict(_crest) if _crest else None,
                    "end_xy": [int(_tail[-1][1]), int(_tail[-1][2])],
                    "apex_lift": round(float(apex_lift), 1),
                    "apex_at": round(float(apex_at), 3),
                    # THE TAIL ITSELF, so the editor can show what was
                    # actually drawn rather than its own idea of it.
                    # Subsampled: a hundred-frame tail is a hundred
                    # points nobody can see the difference between.
                    "points": [[int(x), int(y)] for _f, x, y
                               in _tail[::max(1, len(_tail) // 40)]]
                    + [[int(_tail[-1][1]), int(_tail[-1][2])]],
                }
                log.info(
                    "tracer tail (fit): %s, %d frames f%d->f%d toward %s, "
                    "land_frame=%s, apex y=%d",
                    _bt, len(_tail), _tail[0][0] - 1, _tail[-1][0],
                    (f"({target_xy[0]:.0f}, {target_xy[1]:.0f})"
                     if target_xy is not None
                     else "no target — free flight to the frame edge"),
                    target_frame, info["tail"]["apex_y"],
                )
            else:
                # RECORDED EVEN WITH NO TARGET. This arm used to run only
                # when something had been aimed at, so the one case an
                # operator actually asks about -- the line stopping in
                # mid-air -- left no record at all and the wizard showed
                # a blank where the explanation belongs.
                info["tail"] = {
                    "kind": None, "frames": 0, "why": _twhy,
                    "target": ([round(float(target_xy[0]), 1),
                                round(float(target_xy[1]), 1)]
                               if target_xy is not None else None),
                    "land_frame": (int(target_frame)
                                   if target_frame is not None else None),
                }
                log.info("tracer tail (fit): none drawn — %s", _twhy)

            # The projection goes on AFTER the fitted curve and BEFORE
            # the reveal schedule, for the reason given just above: a
            # schedule built from the shorter list draws the tail and
            # then never uncovers it.
            smoothed_points = _append_projected(smoothed_points)

            # Observed-progress timing: reveal the curve at the ball's
            # actual per-frame pace (front-loaded) instead of the fit's
            # constant rate, which visibly lagged the ball off the tee.
            # `write_end` is the last frame the clip shows -- the
            # cutover. The schedule paces itself to arrive there.
            reveal_sched = _tip_reveal_schedule(
                smoothed_points, kept, arrive_by=write_end)
        log.info(
            "ai_tracer: tracer fit — %d anchors, %d rejected as outliers, "
            "%d smoothed render points (parabola)%s",
            len(anchors), len(rejected_indices), len(smoothed_points),
            (
                # NOT THE CONSTANT. `TRACER_PACE` is the ceiling the
                # fitting starts from, not what any clip got: the
                # schedule lowers it to reach a cut that comes late
                # and stretches its span to reach one that comes
                # later still. Printing the ceiling made every clip
                # look like it ran 20% ahead.
                f", tip timing remapped over {len(reveal_sched[2])} "
                f"frames, tip reaches "
                + ("frame %d, no cut given" % reveal_sched[1]
                   if write_end is None
                   else "the cut" if reveal_sched[1] >= int(write_end)
                   else "frame %d of the cut at %d"
                        % (reveal_sched[1], int(write_end)))
                if reveal_sched else ""
            ),
        )
    elif not manual_render:
        # Not enough anchors for a stable fit (or numpy missing).
        # Fall back to the raw point-to-point line. (Skipped in
        # manual_render mode — smoothed_points is already built by
        # interpolating through the operator's plotted points above.)
        smoothed_points = _append_projected(list(anchors))
        log.info(
            "ai_tracer: tracer — falling back to raw %d anchors (no fit)",
            len(anchors),
        )

    # DESCENT CAP (operator's rule): the drawn descent never drops more
    # than 2/3 of the ascent height. The ball lands far downrange, so a
    # line reaching back toward tee-ground level reads wrong — stop it
    # about where a broadcast tracer would.
    #
    # EXCEPTION: when the flight exits the TOP of the frame and
    # re-enters on the way down, the true apex is off-screen — the
    # visible "apex" is just the frame edge, so the 2/3 math would chop
    # the descent mid-air. Skip the cap and draw the descent to the end
    # of the mapped points. Detected by a frame gap in the samples (the
    # off-screen stretch is skipped during sampling) or by the highest
    # sample hugging the top edge.
    if smoothed_points:
        _fs_seq = [int(p[0]) for p in smoothed_points]
        _went_off_top = any(
            b - a > 2 for a, b in zip(_fs_seq, _fs_seq[1:])
        ) or min(float(p[2]) for p in smoothed_points) < 0.04 * height
    else:
        _went_off_top = False
    # AND THE CAP DOES NOT APPLY TO A FLIGHT WITH A KNOWN END.
    #
    # This exists because a continuation with nowhere to go was a guess,
    # and a guessed parabola dives back down to tee-ground level in the
    # foreground, which reads as obviously wrong. Cutting it at two
    # thirds of the ascent was the least-bad answer to a line that had
    # no business being drawn that far.
    #
    # A tail aimed at `target_xy` is not that. Its far end is a marked
    # landing (or the flag), carried into this frame by the hole's
    # mapping -- a real place downrange, up near the horizon, which the
    # curve settles onto rather than diving past. Capping it deleted
    # exactly the segment the whole feature exists to draw, which is why
    # the tracer kept coming back looking untouched however the aim was
    # computed: it was computed, appended, and then truncated away again.
    if smoothed_points and not _went_off_top and target_xy is not None:
        info["descent_cap_skipped"] = "aimed at a marked target"
    if smoothed_points and not _went_off_top and target_xy is None:
        _rest_y_ref = (
            float(ball_rest_xy_native[1])
            if ball_rest_xy_native is not None
            else float(smoothed_points[0][2])
        )
        _ys_s = [float(p[2]) for p in smoothed_points]
        _apex_y_s = min(_ys_s)
        _ascent_h = _rest_y_ref - _apex_y_s
        if _ascent_h > 60:
            _cut_y = _apex_y_s + (2.0 / 3.0) * _ascent_h
            _apex_i = _ys_s.index(_apex_y_s)
            _cut_i = None
            for j in range(_apex_i + 1, len(smoothed_points)):
                if float(smoothed_points[j][2]) > _cut_y:
                    _cut_i = j
                    break
            if _cut_i is not None and _cut_i >= 2:
                info["descent_capped"] = {
                    "cut_frame": int(smoothed_points[_cut_i][0]),
                    "cut_y": round(_cut_y, 1),
                    "n_dropped": len(smoothed_points) - _cut_i,
                }
                smoothed_points = smoothed_points[:_cut_i]
                last_kept_frame_global = smoothed_points[-1][0]

    if _arc_extended_to is not None:
        # ON THE RECORD, because this one changes what is DRAWN and
        # not merely when. A line the operator did not plot that far
        # has to be attributable to a decision, with its bound named,
        # or the next "the tracer looks wrong" costs a produce and a
        # guess all over again.
        info["arc_extended"] = _arc_extended_to
    info["n_points"] = len(smoothed_points)
    if smoothed_points:
        info["frame_range"] = [int(smoothed_points[0][0]), int(smoothed_points[-1][0])]
        # HOW FAR THE DRAWN LINE SITS FROM THE MEASURED BALL. The whole
        # question of whether the tracer follows the MOG2 path or merely
        # resembles it is answered by this number, and until it was
        # reported the only way to ask was to produce a clip and squint
        # at it. Worst and typical distance, in pixels, from every
        # measured point to the nearest point actually drawn.
        _dev = []
        for _f, _mx, _my, _ in (
                (f, p[0], p[1], p[2]) for f, p in points_by_frame.items()):
            _best = None
            for _sf, _sx, _sy in smoothed_points:
                _d = ((_sx - _mx) ** 2 + (_sy - _my) ** 2) ** 0.5
                if _best is None or _d < _best:
                    _best = _d
            if _best is not None:
                _dev.append(_best)
        if _dev:
            _dev.sort()
            info["measured_dev_px"] = {
                "n": len(_dev),
                "max": round(_dev[-1], 1),
                "median": round(_dev[len(_dev) // 2], 1),
            }
        # AND HOW SMOOTH IT IS. The sharpest corner in the drawn line,
        # in degrees, over segments long enough for the angle to mean
        # anything. A kink at the seam between the fitted curve and its
        # continuation is the one artefact that reads instantly as
        # broken, and it is cheap to measure and expensive to eyeball.
        _turn, _turn_at = 0.0, None
        for _a, _b, _c in zip(smoothed_points, smoothed_points[1:],
                              smoothed_points[2:]):
            _v1 = (_b[1] - _a[1], _b[2] - _a[2])
            _v2 = (_c[1] - _b[1], _c[2] - _b[2])
            _n1 = math.hypot(*_v1)
            _n2 = math.hypot(*_v2)
            if _n1 < 1.5 or _n2 < 1.5:
                continue
            _cs = max(-1.0, min(1.0, (_v1[0] * _v2[0]
                                      + _v1[1] * _v2[1]) / (_n1 * _n2)))
            _ang = math.degrees(math.acos(_cs))
            if _ang > _turn:
                _turn, _turn_at = _ang, int(_b[0])
        if _turn_at is not None:
            info["max_turn_deg"] = round(_turn, 1)
            info["max_turn_frame"] = _turn_at

    # ── H.264, NOT mp4v ────────────────────────────────────────────
    #
    # THIS FILE IS GENERATION 1 of a produced clip, and it was the
    # worst link in the chain: `cv2.VideoWriter(fourcc="mp4v")` is
    # MPEG-4 Part 2 through a wrapper with no quality setting at all.
    # The composite, the distance plate and the intro overlay then
    # re-compressed it in turn, so three later encodes spent their
    # bits on this one's blocking instead of on the picture -- in sky
    # and grass gradients under a tracer, which is where that codec
    # is weakest and what every one of these clips is of.
    #
    # Same three methods, so nothing else in this function changed.
    # See `FrameWriter`: it falls back to the old cv2 writer when
    # ffmpeg is missing, and it is no slower -- a quarter of the bytes
    # reach the disk, which pays for the better encode.
    # ── OR HAND THE LAYERS BACK AND ENCODE NOTHING ────────────────
    #
    # The geometry is finished; what follows is decoding the source,
    # compositing onto each frame and encoding the result. The single
    # pass does none of that -- ffmpeg overlays the layers while it
    # encodes the clip it was going to encode anyway -- so this is
    # where that caller gets off.
    #
    # `_visible_count` is the loop's own rule for how much of the
    # line is shown on a given frame, lifted out so both callers read
    # it from one place.
    if layers_only:
        _lay = (make_tracer_layers(
            height, width,
            [(int(round(x)), int(round(y))) for _f, x, y in smoothed_points],
            [f for f, _x, _y in smoothed_points],
            len(smoothed_points), max(3.5, height * 0.008), _style)
            if smoothed_points else None)
        info["layers"] = _lay if (_lay is not None and _lay.ok) else None
        info["style"] = _style.get("name")
        info["has_glow"] = bool(getattr(_lay, "has_glow", True))
        # WHEN THE LINE STOPS GROWING, so a clip whose tracer still
        # freezes before the cut says which of the two reasons it is.
        #
        # Re-pacing closes the gap the pace itself opened. It cannot
        # close the one left when the PLOTTED POINTS run out before
        # the cutover -- the line ends where the plotting ended, by
        # the standing rule -- and that is a cut to move, not a pace
        # to fit. Without these two numbers the operator sees one
        # symptom and cannot tell which.
        if reveal_sched is not None:
            _rf, _rl, _rc = reveal_sched
            _at = next((_rf + _i for _i, _n in enumerate(_rc)
                        if _n >= len(smoothed_points)), _rl)
            # ── TWO DIFFERENT FACTS, KEPT APART ──────────────
            #
            # Where the POINTS stop and where the REVEAL stops are not
            # the same frame any more: the reveal is stretched to the
            # cut where the points end before it. Both were read off
            # the schedule's `_rl`, so stretching it made
            # `points_end_early` report the span instead of the points
            # -- it said the points reached the cut on every clip,
            # which is the one thing the field exists to deny.
            _pend = (int(smoothed_points[-1][0]) if smoothed_points
                     else int(_rl))
            info["reveal"] = {
                "first_frame": int(_rf),
                "last_point_frame": _pend,
                # WHERE THE UNCOVERING STOPS, which is `_rl` and is
                # the frame `_visible_count` shows the whole curve
                # from. On a cut past the last point these differ by
                # however far the reveal was stretched.
                "reveal_ends_frame": int(_rl),
                "full_at_frame": int(_at),
                "cut_at_frame": (None if write_end is None
                                 else int(write_end)),
                "holds_frames": (None if write_end is None
                                 else max(0, int(write_end) - int(_at))),
                # Frames are what the schedule deals in; seconds are
                # what the complaint was phrased in.
                "holds_sec": (None if write_end is None or not fps
                              else round(max(0, int(write_end) - int(_at))
                                         / float(fps), 3)),
                # WHY IT HOLDS, when it does: the points stopped
                # before the cut did. Re-pacing cannot help that one.
                "points_end_early": (None if write_end is None
                                     else bool(_pend < int(write_end))),
            }
        info["visible_count"] = (
            lambda f: _visible_count(f, smoothed_points, reveal_sched))
        info["points"] = len(smoothed_points)
        info["ok"] = info["layers"] is not None
        # `in` IS NOT THE TEST. `info` is seeded with "error": None at
        # the top, so asking whether the key exists always said yes
        # and a failure came back with no reason on it -- which is the
        # one thing a caller cannot work from.
        if not info["ok"] and not info.get("error"):
            info["error"] = ("no tracer geometry to draw"
                             if not smoothed_points
                             else "the tracer layers could not be built")
        if cap is not None:
            cap.release()
        return info

    from .video import FrameWriter as _FrameWriter
    writer = _FrameWriter(output_path, fps, (width, height))
    if not writer.isOpened():
        cap.release()
        info["error"] = "VideoWriter failed to open output path"
        return info

    # Built on the first frame that draws, then extended. See
    # `_TracerLayers`.
    _tlayers = None
    rest_xy: tuple[int, int] | None = None
    if ball_rest_xy_native is not None:
        rest_xy = (
            int(round(float(ball_rest_xy_native[0]))),
            int(round(float(ball_rest_xy_native[1]))),
        )

    try:
        frame_idx = 0
        # SKIP TO THE SWING RATHER THAN DECODING UP TO IT.
        #
        # This loop used to `read()` from frame zero and throw away
        # everything before `write_start`. A swing thirty seconds into an
        # upload meant ~900 frames fully decoded -- demuxed, decoded,
        # colour-converted and copied into a numpy array -- so that all
        # of them could be dropped on the next line, to write the ~360
        # that are the clip. Most of the decode was discarded.
        #
        # Seeking is what the rest of this module already does; this loop
        # was the one place that walked. Trusted only when the capture
        # confirms it landed exactly where it was asked, because a render
        # that is off by a few frames draws the tracer at the wrong
        # moments, which is far worse than being slow. When it will not
        # confirm, walk from zero as before but with `grab()`, which
        # demuxes and decodes without converting or allocating a frame
        # nothing is going to look at.
        _skip_to = int(write_start or 0)
        if _skip_to > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, float(_skip_to))
            if int(cap.get(cv2.CAP_PROP_POS_FRAMES) or -1) == _skip_to:
                frame_idx = _skip_to
            else:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0.0)
                frame_idx = 0
                while frame_idx < _skip_to and cap.grab():
                    frame_idx += 1
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            # Output window: only WRITE frames in [write_start, write_end]
            # so a multi-swing / long source renders just the selected
            # swing's segment instead of the whole clip (fast + short clip).
            if write_end is not None and frame_idx > write_end:
                break
            if write_start is not None and frame_idx < write_start:
                frame_idx += 1
                continue
            # Draw the tracer once we've reached the impact frame. With a
            # reveal schedule, the tip advances at the ball's observed
            # per-frame pace along the curve; otherwise plain frame gating.
            # THE SAME RULE THE SINGLE PASS READS. See
            # `_visible_count`: this was its only implementation, and
            # the overlay needs the identical prefix or the line on
            # the clip and the line in the layer are different lines.
            visible = smoothed_points[
                :_visible_count(frame_idx, smoothed_points, reveal_sched)]
            if visible:
                # Split into contiguous-frame runs. Off-screen (above the
                # top edge) apex points are skipped during sampling, which
                # leaves a frame gap; drawing one polyline across that gap
                # bridged the clipped ascent-top to the descent-top with a
                # flat horizontal bar across the top of the screen. Break
                # the line at the gap instead so a shot that peaks at/above
                # the top edge shows the ascent and descent reaching the
                # edge rather than a flat plateau.
                runs: list[tuple[int, list[tuple[int, int]]]] = []
                cur: list[tuple[int, int]] = []
                cur_start = 0
                prev_f = None
                for vi, (f, x, y) in enumerate(visible):
                    if prev_f is not None and (f - prev_f) > 2:
                        if len(cur) >= 2:
                            runs.append((cur_start, cur))
                        cur = []
                    if not cur:
                        cur_start = vi
                    cur.append((x, y))
                    prev_f = f
                if len(cur) >= 2:
                    runs.append((cur_start, cur))
                # ── ONE PICTURE, EXTENDED, NOT REDRAWN ─────────────
                #
                # `visible` is always a PREFIX of the smoothed points,
                # and a segment's thickness and fade depend only on
                # its absolute position in the finished line -- so
                # frame N's tracer is frame N-1's with one more
                # segment on it. `_TracerLayers` keeps the layers and
                # extends them; the per-frame work is the composite
                # onto the live frame, which is the only thing that
                # actually differs. The runs above still decide where
                # the line breaks; the layers apply the same rule.
                #
                # Falls back to the old redraw if the layers could not
                # be built, so a shape nobody anticipated costs speed
                # rather than the tracer.
                if _tlayers is None and smoothed_points:
                    _tlayers = make_tracer_layers(
                        height, width,
                        [(int(round(x)), int(round(y)))
                         for _f, x, y in smoothed_points],
                        [f for f, _x, _y in smoothed_points],
                        len(smoothed_points),
                        max(3.5, height * 0.008),
                        _style,
                    )
                if _tlayers is not None and _tlayers.ok:
                    _tlayers.draw(frame, len(visible))
                else:
                    for run_off, run in runs:
                        # Pass the full final point count AND this
                        # run's start index so the taper and the
                        # origin fade-in stay anchored to the whole
                        # line as it builds frame-by-frame.
                        _draw_dashed_tracer(
                            frame, run,
                            total_points=len(smoothed_points),
                            offset_points=run_off,
                        )
                # Resting-ball indicator at the origin removed too — operator
                # wants nothing but the smoothed tracer line in the final
                # production output. rest_xy is still threaded through the
                # pipeline for the debug image / future use.
            # Per-frame ball ring removed for production output. The
            # smoothed tracer polyline is enough on its own; the ring
            # used to "pop" frame-to-frame which read as visual noise.
            # The resting-ball indicator (drawn above on the first
            # render frame) and the debug-image overlays are untouched.
            writer.write(frame)
            frame_idx += 1
    finally:
        cap.release()
        writer.release()

    info["ok"] = True
    info["saved_path"] = str(output_path)
    info["n_outliers_rejected"] = len(rejected_frames)
    info["rejected_frames"] = sorted(rejected_frames)
    return info


# Sample rate used when extracting audio for impact detection. 22050 Hz
# gives us ~45 µs precision — plenty to resolve a club-on-ball
# transient (a few ms wide) to the right video frame even at 120 fps.
AUDIO_SAMPLE_RATE = 22050

# Smoothing window for the RMS envelope, ~10 ms — wide enough to
# average out one-sample crackle but narrow enough to preserve the
# sharp leading edge of the impact transient.
AUDIO_ENVELOPE_WINDOW_MS = 10
# Attack times are measured from this multiple of the median envelope
# when 10% of the peak would fall below it. 2.0 sits clear of ordinary
# ambient excursions without eating into a real impact's rise. See the
# block in detect_swings_from_audio for why a peak-relative reference
# alone silently rejected quiet strikes.
AUDIO_ATTACK_NOISE_MULT = 2.0


def _attack_at(envelope, i, v, median, attack_lookback):
    """How long this peak took to rise, in seconds.

    ONE COPY, because it is measured in two places now: for the peaks
    that cleared the gate, and for the loudest ones that did not when
    the readout has to explain an empty result. Two copies of a filter
    that already fooled everybody once is not worth the lines saved.

    Returns `(attack_lookback + 1) / rate` when it cannot be measured
    at all -- see the sentinel note at the call site. The caller tells
    the two apart by comparing against that same value, which is why
    this never returns None.
    """
    attack_ref = max(0.10 * v, AUDIO_ATTACK_NOISE_MULT * median)
    # TOO CLOSE TO THE FLOOR TO MEAN ANYTHING. When the reference
    # reaches half the peak there is no rise left to time, so the
    # answer would be noise either way. Say so rather than guess.
    # Below the gate this is the NORMAL case rather than a rare one:
    # it binds whenever v < 4 * median, and a peak under the gate is
    # quiet by definition. So a below-gate peak usually reports "could
    # not measure", which is the honest answer and the reason those
    # peaks are shown for their RATIO rather than their rise.
    if attack_ref >= 0.5 * v:
        return float(attack_lookback + 1) / float(AUDIO_SAMPLE_RATE)
    start_look = max(0, i - attack_lookback)
    # np.argwhere is slow per-peak, but the lookback window is small
    # (a few hundred samples). Walk back to the most recent
    # sub-reference crossing.
    attack_samples = None
    for k in range(i - 1, start_look - 1, -1):
        if float(envelope[k]) < attack_ref:
            attack_samples = i - k
            break
    if attack_samples is None:
        attack_samples = attack_lookback + 1  # never fell below — fail.
    return attack_samples / float(AUDIO_SAMPLE_RATE)


def _loudest_maxima(envelope, k=8, min_gap=1):
    """The k loudest local maxima, ignoring any threshold.

    FOR THE READOUT WHEN NOTHING CLEARED THE GATE. `raw_peaks` only
    ever looks where `above` is true, so a clip that fails the gate
    outright produces no peaks at all and the page could say only
    that the gate was not met -- never how CLOSE anything came, which
    is the one number that says whether to lower it or to go and look
    at the microphone.

    Vectorised on purpose. The gated sweep walks a handful of indices;
    this one has to consider every sample, and at 22050 Hz a 40 s clip
    is 880k of them.

    Same shape test as the gated sweep -- at least as large as its
    neighbours 1, 3 and 5 samples out -- then greedy pick by loudness
    with `min_gap` samples between, so eight entries describe eight
    moments rather than one transient eight times.
    """
    e = np.asarray(envelope, dtype=float)
    n = e.size
    if n < 11:
        return []
    c = e[5:n - 5]
    m = ((c >= e[4:n - 6]) & (c >= e[6:n - 4])
         & (c >= e[2:n - 8]) & (c >= e[8:n - 2])
         & (c >= e[0:n - 10]) & (c >= e[10:n]))
    idx = np.nonzero(m)[0] + 5
    if idx.size == 0:
        return []
    order = idx[np.argsort(-e[idx])]
    out = []
    for i in order:
        if len(out) >= int(k):
            break
        if any(abs(int(i) - j) < int(min_gap) for j in out):
            continue
        out.append(int(i))
    return sorted(out)

# Minimum peak-to-median ratio for us to trust the audio peak as a
# real impact. Below this we treat the audio as too noisy to
# identify a clear "thwack" and fall back to the AI vision path.
AUDIO_MIN_PEAK_OVER_MEDIAN = 25.0

# Minimum audio peak-to-median ratio used by the *swing detector*
# (detect_swings_from_audio / detect_swings_combined) when scanning a
# long recording for club-on-ball impacts. Lower = more sensitive;
# catches quiet USB-mic recordings but admits more false positives.
# Higher = fewer spurious detections but may miss soft impacts.
# Tune this as you calibrate with real course footage.
# Changed from 5.0 → 3.0 to handle quiet USB mic captures where the
# impact transient is clear but the peak/median ratio is modest.
SWING_AUDIO_MIN_PEAK_RATIO = 3.0

# ── 4-signal heuristic tunables ──────────────────────────────────────────────
# These constants drive detect_swings_combined's per-candidate gate logic.
# All are also exposed as keyword arguments so you can override per-call
# without editing this file. Change here to shift the global default.

# Maximum rise-time (attack) for a valid impact transient.  Already
# enforced by detect_swings_from_audio; replicated here as a named
# constant so the log output references the same value.
SWING_AUDIO_MAX_RISE_MS: float = 30.0

# Maximum ring-out: how long (ms) the envelope stays above 20 % of the
# peak amplitude after the peak.  A real "thwack" decays in < 150 ms;
# a ball drop on a hard floor, a hand clap, or a voice sustains longer.
SWING_AUDIO_MAX_DURATION_MS: float = 200.0

# Minimum spectral centroid (Hz) of the 100 ms window around the peak,
# computed after the 1.5 kHz high-pass.  Club-on-ball is broadband and
# produces a centroid >> 3 kHz; footsteps and low-frequency thuds sit
# below.  Set to 0.0 to disable this sub-check entirely.
SWING_AUDIO_MIN_SPECTRAL_CENTROID_HZ: float = 1500.0

# How far back from the impact timestamp to require sustained motion
# (backswing window).  A typical golf swing takes 0.5–1.0 s from
# address-to-takeaway to impact.
SWING_BACKSWING_WINDOW_S: float = 0.7

# How far forward from the impact timestamp to require sustained motion
# (follow-through window).  Real swings continue 0.3–0.8 s post-impact.
SWING_FOLLOWTHROUGH_WINDOW_S: float = 0.4

# Minimum motion signal at the EXACT impact moment, expressed as a
# multiple of the clip's median motion.  A ball drop has ~1× median
# at the moment of the sound; a real swing spikes much higher.
SWING_MIN_MOTION_RATIO: float = 2.0

# Minimum mean motion ratio (vs. clip median) required within the
# backswing and follow-through windows.  Lower than SWING_MIN_MOTION_RATIO
# because the arc is sustained but not necessarily peaked.
SWING_MOTION_FLOOR_RATIO: float = 1.2

# Visual impact lands a few frames before the audio envelope peak: sound
# from the strike has to travel ~5–15 m of air to the mic (≈30 ms /
# ~1 frame at 30 fps), and the smoothed envelope's max sits a few ms
# after the leading edge of the transient. Two frames back is a good
# default for typical phone-mic distances; tune up if the mic was very
# far from the tee, down if it was on the player.
AUDIO_IMPACT_PRE_PEAK_FRAMES = 2


def find_impact_via_audio(
    input_path: Path,
    fps: float,
    min_ratio: float | None = None,
    highpass_hz: float = 1500.0,
) -> dict:
    """Locate impact from the audio track.

    A struck golf ball produces a sharp, isolated transient ("thwack")
    that's typically the loudest moment in the clip by a wide margin.
    We extract mono PCM via ffmpeg, compute a short-window RMS
    envelope, find the peak, sanity-check it against the median
    envelope value (so background noise / music / wind doesn't fool
    us), and convert the peak's timestamp to a frame index using the
    supplied `fps`.

    Returns::

        {
          "ok": bool,
          "error": str | None,
          "impact_frame": int | None,
          "confidence": "high" | "medium" | "low" | None,
          "method": "audio",
          "peak_time_sec": float | None,
          "peak_value": float | None,
          "median_envelope": float | None,
          "ratio": float | None,           # peak_value / median_envelope
          "duration_sec": float | None,
        }

    Never raises. Returns ok=False with a descriptive `error` whenever
    we can't run (ffmpeg missing, no audio stream, empty audio, etc.)
    or can't find a clear peak.
    """
    info: dict = {
        "ok": False,
        "error": None,
        "impact_frame": None,
        "confidence": None,
        "method": "audio",
        "peak_time_sec": None,
        "peak_value": None,
        "median_envelope": None,
        "ratio": None,
        "duration_sec": None,
        "highpass_hz": float(highpass_hz) if highpass_hz and highpass_hz > 0 else 0.0,
    }

    if not HAS_NP:
        info["error"] = "numpy not installed"
        return info
    if shutil.which("ffmpeg") is None:
        info["error"] = "ffmpeg not on PATH"
        return info
    if fps is None or fps <= 0:
        info["error"] = "invalid fps"
        return info

    # Extract mono PCM int16 audio at AUDIO_SAMPLE_RATE Hz to stdout.
    # -vn skips video, -ac 1 forces mono, -f s16le emits raw PCM.
    # Apply the same 1.5 kHz high-pass filter the test-cut detector
    # uses so the peak/median ratio reported here is comparable to
    # what the operator sees on the long-upload audio detector. Without
    # it, voices / rumble pump the median up and a real thwack reads
    # as ×8-10 instead of ×80-150.
    audio_filter_args: list[str] = []
    if highpass_hz and highpass_hz > 0:
        audio_filter_args = ["-af", f"highpass=f={float(highpass_hz)}"]
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-v", "error",
                "-i", str(input_path),
                "-vn", "-ac", "1",
                "-ar", str(AUDIO_SAMPLE_RATE),
                *audio_filter_args,
                "-f", "s16le", "-",
            ],
            capture_output=True, timeout=60, check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        info["error"] = f"ffmpeg failed: {exc}"
        return info
    if proc.returncode != 0:
        info["error"] = f"ffmpeg returned {proc.returncode}: {proc.stderr.decode('utf-8', 'ignore')[:200]}"
        return info
    raw = proc.stdout
    if not raw:
        info["error"] = "no audio data extracted (clip may have no audio track)"
        return info

    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        info["error"] = "empty audio buffer"
        return info
    info["duration_sec"] = float(samples.size) / AUDIO_SAMPLE_RATE

    # RMS-ish envelope: |x| then moving average with a short window.
    # |x| (rather than x²) keeps the units intuitive (peak-amplitude
    # ratios) and is good enough for finding the loudest transient.
    abs_samples = np.abs(samples)
    win = max(1, int(AUDIO_SAMPLE_RATE * AUDIO_ENVELOPE_WINDOW_MS / 1000.0))
    if abs_samples.size <= win:
        info["error"] = "audio too short for envelope"
        return info
    kernel = np.ones(win, dtype=np.float32) / float(win)
    envelope = np.convolve(abs_samples, kernel, mode="same")

    peak_idx = int(np.argmax(envelope))
    peak_value = float(envelope[peak_idx])
    median = float(np.median(envelope))
    info["peak_value"] = peak_value
    info["median_envelope"] = median
    if median <= 0:
        # Mostly-silent audio; no useful baseline. Treat the loudest
        # sample as impact only if it's well above 0.
        if peak_value < 0.05:
            info["error"] = "audio is silent / has no impact transient"
            return info
        ratio = float("inf")
    else:
        ratio = peak_value / median
    info["ratio"] = ratio if ratio != float("inf") else None
    effective_min_ratio = (
        float(min_ratio) if min_ratio is not None else AUDIO_MIN_PEAK_OVER_MEDIAN
    )
    info["min_ratio_used"] = effective_min_ratio
    if ratio < effective_min_ratio:
        info["error"] = (
            f"audio peak/median ratio too low ({ratio:.1f} < "
            f"{effective_min_ratio}); audio likely noisy or "
            "lacks a clear impact"
        )
        return info

    peak_time = peak_idx / float(AUDIO_SAMPLE_RATE)
    info["peak_time_sec"] = float(peak_time)
    audio_peak_frame = int(round(peak_time * fps))
    # Visual impact lands a few frames before the audio envelope peak
    # (see AUDIO_IMPACT_PRE_PEAK_FRAMES comment). Clamp to 0 so we don't
    # go negative on short clips with impact near the very start.
    adjusted_frame = max(0, audio_peak_frame - AUDIO_IMPACT_PRE_PEAK_FRAMES)
    info["audio_peak_frame"] = audio_peak_frame
    info["pre_peak_offset_frames"] = int(AUDIO_IMPACT_PRE_PEAK_FRAMES)
    info["impact_frame"] = adjusted_frame
    # Confidence buckets — gated at >=30 by AUDIO_MIN_PEAK_OVER_MEDIAN
    # above, so "low" is unreachable here. Kept for downstream code
    # that branches on the label.
    if ratio >= 60:
        info["confidence"] = "high"
    else:
        info["confidence"] = "medium"

    info["ok"] = True
    log.info(
        "ai_tracer: audio impact — frame=%d (audio_peak=%d - %d) t=%.3fs "
        "peak=%.3f median=%.3f ratio=%.1f confidence=%s",
        info["impact_frame"], audio_peak_frame, AUDIO_IMPACT_PRE_PEAK_FRAMES,
        peak_time, peak_value, median, ratio,
        info["confidence"],
    )
    return info


def detect_swings_from_motion(
    input_path: Path,
    fps: float | None = None,
    sample_height: int = 180,
    min_swing_sec: float = 0.5,
    max_swing_sec: float = 3.5,
    min_separation_sec: float = 5.0,
    before_motion_sec: float = 3.5,
    after_motion_sec: float = 5.0,
    motion_ratio: float = 4.0,
    debug: dict | None = None,
) -> list[dict]:
    """Find every swing in a long tee-side video by scanning for bursts
    of high pixel motion.

    The tee camera is essentially static between swings — the player
    stands almost still during setup, then the swing produces a ~0.8 s
    burst of huge frame-to-frame motion. We decode the video at low
    resolution (`sample_height` px tall, grayscale), compute the mean
    absolute difference between consecutive frames, smooth that signal,
    threshold against the median, and group contiguous high-motion runs.

    Returns the same shape as detect_swings_from_audio so the rest of
    the pipeline can swallow it interchangeably:

        [
          {
            "peak_time_sec": float,   # time of max motion in the burst
            "start_sec": float,       # max(0, burst_start - before_motion_sec)
            "end_sec": float,         # min(duration, burst_end + after_motion_sec)
            "ratio": float,           # burst-peak motion / median motion
            "confidence": "high" | "medium" | "low",
            "burst_duration_sec": float,
          },
          ...
        ]

    Empty list when opencv / numpy is missing, the video has < 2 frames,
    or no motion bursts pass the duration + amplitude gates. Never
    raises.
    """
    if debug is not None:
        debug.update({
            "reason": None,
            "motion_ratio_used": float(motion_ratio),
            "sample_height": int(sample_height),
            "min_swing_sec": float(min_swing_sec),
            "max_swing_sec": float(max_swing_sec),
        })

    if not HAS_CV or not HAS_NP:
        log.info("ai_tracer: detect_swings_from_motion — missing opencv / numpy")
        if debug is not None:
            debug["reason"] = "opencv or numpy not installed"
        return []

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        log.warning("ai_tracer: detect_swings_from_motion — cannot open %s", input_path)
        if debug is not None:
            debug["reason"] = "could not open video"
        return []

    try:
        src_fps = float(fps) if fps else float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if src_fps <= 0:
            src_fps = 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total_frames <= 2:
            if debug is not None:
                debug["reason"] = f"video has only {total_frames} frame(s)"
            return []

        # We don't need full-rate motion — 10 Hz is plenty to find ~1 s
        # swing bursts and keeps the scan fast on long videos.
        target_hz = 10.0
        step = max(1, int(round(src_fps / target_hz)))
        effective_hz = src_fps / step

        diffs: list[float] = []
        prev_gray = None
        idx = -1
        kept = 0
        while True:
            idx += 1
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if idx % step != 0:
                continue
            h, w = frame.shape[:2]
            if h > sample_height:
                scale = sample_height / float(h)
                new_w = max(1, int(round(w * scale)))
                frame = cv2.resize(frame, (new_w, sample_height), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if prev_gray is not None:
                d = cv2.absdiff(gray, prev_gray)
                diffs.append(float(d.mean()))
            prev_gray = gray
            kept += 1
    finally:
        cap.release()

    if len(diffs) < 4:
        if debug is not None:
            debug["reason"] = f"only {len(diffs)} usable frame diffs"
        return []

    motion = np.asarray(diffs, dtype=np.float32)
    # Smooth with a ~300 ms window so we get one peak per swing instead
    # of jitter from individual frames.
    smooth_win = max(1, int(round(0.3 * effective_hz)))
    if smooth_win > 1 and smooth_win < motion.size:
        kernel = np.ones(smooth_win, dtype=np.float32) / float(smooth_win)
        motion = np.convolve(motion, kernel, mode="same")

    median = float(np.median(motion))
    if median <= 1e-6:
        median = 1e-6
    threshold = median * motion_ratio
    above = motion > threshold

    # Walk contiguous True runs. Each run = one motion burst.
    duration_sec = (len(diffs) - 1) / effective_hz if effective_hz > 0 else 0.0
    bursts: list[tuple[int, int, int, float]] = []  # (start_i, end_i, peak_i, peak_v)
    i = 0
    n = above.size
    while i < n:
        if not above[i]:
            i += 1
            continue
        j = i
        while j < n and above[j]:
            j += 1
        # [i, j) is one above-threshold run.
        seg = motion[i:j]
        peak_off = int(np.argmax(seg))
        bursts.append((i, j - 1, i + peak_off, float(seg[peak_off])))
        i = j

    # Duration filter — real swings last ~0.6–2 s. Drop sub-blip
    # (twitches, single-frame flashes) and over-long runs (someone
    # walking through frame, camera bump, panning).
    accepted: list[tuple[int, int, int, float]] = []
    for s_i, e_i, p_i, p_v in bursts:
        burst_sec = (e_i - s_i) / effective_hz if effective_hz > 0 else 0.0
        if burst_sec < min_swing_sec or burst_sec > max_swing_sec:
            continue
        accepted.append((s_i, e_i, p_i, p_v))

    def _populate_debug(n_final: int) -> None:
        if debug is None:
            return
        ranked = sorted(bursts, key=lambda t: -t[3])[:10]
        # Downsample the motion waveform for plotting. Peak-preserving
        # (max per bin) so a ~0.8s swing burst survives decimation to a
        # few hundred points. Map index i -> t = i/(len-1) * duration_sec.
        _series = motion
        _max_pts = 600
        if _series.size > _max_pts:
            _bin = int(np.ceil(_series.size / _max_pts))
            _pad = (-_series.size) % _bin
            if _pad:
                _series = np.concatenate(
                    [_series, np.full(_pad, _series[-1], dtype=_series.dtype)]
                )
            _series = _series.reshape(-1, _bin).max(axis=1)
        debug["motion_series"] = [round(float(v), 4) for v in _series]
        debug.update({
            "effective_hz": float(effective_hz),
            "duration_sec": float(duration_sec),
            "n_motion_samples": int(motion.size),
            "median_motion": float(median),
            "threshold": float(threshold),
            "min_motion": float(motion.min()),
            "max_motion": float(motion.max()),
            "n_raw_bursts": len(bursts),
            "n_duration_ok": len(accepted),
            "n_final": int(n_final),
            "top_raw_bursts": [
                {
                    "start_sec": round(s_i / effective_hz, 2) if effective_hz else 0.0,
                    "end_sec": round(e_i / effective_hz, 2) if effective_hz else 0.0,
                    "duration_sec": round((e_i - s_i) / effective_hz, 2) if effective_hz else 0.0,
                    "peak_sec": round(p_i / effective_hz, 2) if effective_hz else 0.0,
                    "peak_ratio": round(p_v / median, 2) if median > 0 else None,
                    "passes_duration": (
                        min_swing_sec <= ((e_i - s_i) / effective_hz if effective_hz else 0) <= max_swing_sec
                    ),
                }
                for s_i, e_i, p_i, p_v in ranked
            ],
        })

    if not accepted:
        log.info(
            "ai_tracer: detect_swings_from_motion — %d raw bursts, 0 passed "
            "duration filter [%.1f, %.1f] s (median=%.4f threshold=%.4f)",
            len(bursts), min_swing_sec, max_swing_sec, median, threshold,
        )
        _populate_debug(0)
        return []

    # Non-max suppression — collapse bursts whose peaks land within
    # min_separation_sec of each other (e.g. practice swing + real
    # swing in quick succession) keeping the louder one.
    accepted.sort(key=lambda t: -t[3])
    chosen_peaks: list[int] = []
    keep: list[tuple[int, int, int, float]] = []
    min_sep = int(min_separation_sec * effective_hz)
    for s_i, e_i, p_i, p_v in accepted:
        if any(abs(p_i - cp) < min_sep for cp in chosen_peaks):
            continue
        chosen_peaks.append(p_i)
        keep.append((s_i, e_i, p_i, p_v))
    keep.sort(key=lambda t: t[2])

    segments: list[dict] = []
    for s_i, e_i, p_i, p_v in keep:
        start_t = s_i / effective_hz
        end_t = e_i / effective_hz
        peak_t = p_i / effective_hz
        ratio = p_v / median if median > 0 else float("inf")
        if ratio >= 12:
            conf = "high"
        elif ratio >= 6:
            conf = "medium"
        else:
            conf = "low"
        segments.append({
            "peak_time_sec": float(peak_t),
            "start_sec": float(max(0.0, start_t - before_motion_sec)),
            "end_sec": float(min(duration_sec, end_t + after_motion_sec)),
            "ratio": float(ratio) if ratio != float("inf") else None,
            "confidence": conf,
            "burst_duration_sec": float(end_t - start_t),
        })

    log.info(
        "ai_tracer: detect_swings_from_motion — %d swings (raw=%d duration_ok=%d) "
        "duration=%.1fs median_motion=%.4f threshold=%.4f hz=%.1f",
        len(segments), len(bursts), len(accepted),
        duration_sec, median, threshold, effective_hz,
    )
    _populate_debug(len(segments))
    return segments


_FIND_RESTING_BALL_PROMPT = (
    "You are looking at ONE frame from a golf tee camera positioned behind "
    "the golfer. Decide whether a golf ball is sitting AT REST on the "
    "ground / mat / tee — a small, roughly round, usually white ball that is "
    "stationary and ready to be hit. It may be partially hidden by the club "
    "head resting behind it. Do NOT count a ball in flight, balls in a "
    "bucket, distant range balls, or the hole. CRITICALLY: do NOT count "
    "white shoes, socks, shoe trim, tee markers, sprinkler heads, signs or "
    "any other white object — a golf ball is TINY (typically under 2% of "
    "the image width) and perfectly round; if the white thing is attached "
    "to the golfer or bigger than a few pixels, it is not the ball. "
    "IMPORTANT: in shadow, overcast light, or at dusk the ball may look "
    "GRAY or dull rather than bright white — judge by its small size, "
    "round shape, and position on the ground near the golfer's feet, not "
    "by whiteness alone. When "
    "unsure, answer present=false. Reply with JSON only:\n"
    '{"present": true|false, "x": <int pixel x or null>, '
    '"y": <int pixel y or null>, "confidence": "high"|"medium"|"low"}\n'
    "Coordinates are pixels in THIS image (top-left = 0,0)."
)


# WHAT A STRIKE LOOKS LIKE IN MOTION, as opposed to a shoe walking off.
#
# Measured on a real strike, foreground area in a box around the ball:
# 0.6% at rest, peaking 2.7% one frame after the ball leaves, back under
# 0.5% five frames later. A golfer's shoe over the same frames: 2.3%,
# climbing to 17% ten frames later and still 15% twenty frames after
# that.
#
# The trap is that the shoe's peak is SIX TIMES BIGGER than the strike's.
# Anything keyed to how much motion there is picks the shoe. What
# separates them is shape -- a strike is an impulse and a walk is a
# plateau -- and timing: the burst from a strike is at the departure,
# because the club is what causes both, while a shoe's motion peaks long
# after the detector lost the blob.
# ONE MEASUREMENT, not three. The first version of this voted on fall,
# width and lag, two of three carrying it, and that rule threw away a
# real swing: on a labelled strike the fall was 868x -- the strongest
# reading in the whole set -- and it lost 1-2 to a wide peak and a
# 0.2s lag. Scored against six labelled strikes and two known false
# positives, fall separates them on its own and the other two only add
# ways to be wrong:
#
#   real strikes   868, 250, 124, 84, 50   (one more too quiet to score)
#   shoe walking off                  3.6
#   ball someone walked past          0.9
#
# 15 sits in the middle of a fourteen-fold gap. Width and lag are still
# reported -- they are useful to look at -- but they no longer vote.
BURST_FALL_MIN = 15.0


def impact_burst_profile(
    input_path: Path,
    xy: tuple[float, float],
    dep_frame: int,
    fps: float,
    box_frac: float = 0.12,
    warmup_frames: int = 150,
    after_frames: int = 60,
) -> dict:
    """Foreground area around a spot, through a candidate impact.

    A struck ball is not the only thing that moves at impact: the club
    is travelling at its fastest, it takes turf with it, and all of that
    lands in the same few frames in the same small box. A ball that
    merely stopped being detected -- a shoe that walked away, a club
    head lifted, a ball picked up -- has motion too, but a different
    shape.

    Returns {ok, frames, area, dep_frame, reason}, where `area` is the
    fraction of the box that is foreground, one value per frame.
    Never raises.
    """
    out: dict = {"ok": False, "frames": [], "area": [],
                 "dep_frame": int(dep_frame), "reason": None}
    if not HAS_CV:
        out["reason"] = "opencv not installed"
        return out
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        out["reason"] = "could not open video"
        return out
    try:
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        if h <= 0 or w <= 0:
            out["reason"] = "video reports no frame size"
            return out
        half = max(12, int(round(0.5 * float(box_frac) * h)))
        cx, cy = int(round(xy[0])), int(round(xy[1]))
        x0, x1 = max(0, cx - half), min(w, cx + half)
        y0, y1 = max(0, cy - half), min(h, cy + half)
        if x1 - x0 < 8 or y1 - y0 < 8:
            out["reason"] = "spot is at the frame edge"
            return out

        # MOG2 needs to have seen the scene before it can call anything
        # foreground, so the model is warmed on frames BEFORE the window
        # and those frames are not reported.
        lo = max(0, int(dep_frame) - int(warmup_frames))
        report_from = max(0, int(dep_frame) - 40)
        hi = int(dep_frame) + int(after_frames)
        mog = cv2.createBackgroundSubtractorMOG2(
            history=200, varThreshold=25, detectShadows=False,
        )
        kernel = np.ones((3, 3), np.uint8)
        cap.set(cv2.CAP_PROP_POS_FRAMES, lo)
        f = lo
        while f <= hi:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            fg = mog.apply(frame)
            fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, kernel)
            if f >= report_from:
                box = fg[y0:y1, x0:x1]
                out["frames"].append(f)
                out["area"].append(float((box > 0).mean()))
            f += 1
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"burst profile failed: {exc}"
        return out
    finally:
        cap.release()

    out["ok"] = len(out["frames"]) >= 20
    if not out["ok"]:
        out["reason"] = "not enough frames around the departure to judge"
    return out


def judge_impact_burst(profile: dict, fps: float) -> dict:
    """Does this departure look like a strike, or like something leaving?

    Three measurements, all of shape rather than size:

      fall   peak divided by where it settles back to. A strike is an
             impulse and comes back down; a walk is a step and does not.
      width  how many frames sit above half the peak.
      lag    how far the peak is from the departure. The club is what
             makes the ball leave AND makes the burst, so on a strike
             they are the same instant.

    Returns {verdict, fall, width_sec, lag_sec, peak, ...}. `verdict` is
    "strike", "sustained" (something moved away rather than was hit), or
    "quiet" (nothing happened here at all). Never raises.
    """
    out: dict = {"verdict": None, "reason": None}
    fr = list(profile.get("frames") or [])
    ar = list(profile.get("area") or [])
    if not profile.get("ok") or len(fr) < 20:
        out["verdict"] = None
        out["reason"] = profile.get("reason") or "no burst profile"
        return out
    dep = int(profile.get("dep_frame") or 0)
    idx = {f: i for i, f in enumerate(fr)}
    at = lambda f: ar[idx[f]] if f in idx else None  # noqa: E731

    win = [f for f in range(dep - 2, dep + 11) if f in idx]
    if not win:
        out["verdict"] = None
        out["reason"] = "departure is outside the profile"
        return out
    peak = max(at(f) for f in win)
    peak_f = next(f for f in win if at(f) == peak)
    base_vals = [at(f) for f in range(dep - 25, dep - 4) if f in idx]
    settle_vals = [at(f) for f in range(peak_f + 15, peak_f + 36) if f in idx]
    base = float(np.median(base_vals)) if base_vals else 0.0
    settle = float(np.median(settle_vals)) if settle_vals else 0.0
    wide = [f for f in fr if dep - 10 <= f <= dep + 45 and at(f) >= peak / 2.0]
    width_f = (max(wide) - min(wide) + 1) if wide else 0

    out.update({
        "peak": round(peak * 100, 2),
        "base": round(base * 100, 2),
        "settle": round(settle * 100, 2),
        "fall": round(peak / max(settle, 1e-4), 1),
        "width_sec": round(width_f / max(1.0, fps), 3),
        "lag_sec": round((peak_f - dep) / max(1.0, fps), 3),
        "peak_frame": int(peak_f),
    })

    # A strike has to actually disturb something. Below this the box is
    # simply quiet and there is nothing to judge either way -- which is
    # a real answer, not a failure: a clean lie on a mat throws no turf.
    if peak < 0.004:
        out["verdict"] = "quiet"
        out["reason"] = (
            f"almost no motion at the departure (peak {out['peak']}% of the "
            f"box) — nothing here says strike or says otherwise"
        )
        return out

    if out["fall"] >= BURST_FALL_MIN:
        out["verdict"] = "strike"
        out["reason"] = (
            f"burst looks like a strike: peaks {out['peak']}% of the box "
            f"{out['lag_sec']:+}s from the departure and drops back to "
            f"{out['settle']}% ({out['fall']}x), {out['width_sec']}s wide"
        )
    else:
        out["verdict"] = "sustained"
        out["reason"] = (
            f"motion here does not look like a strike: peaks {out['peak']}% "
            f"and is still {out['settle']}% twenty frames later — only "
            f"{out['fall']}x down, where a strike is 50x or more. Something "
            f"moved away rather than was hit"
        )
    return out


def verify_rest_and_impact(
    input_path: Path,
    rest_xy: tuple[float, float],
    approx_impact_frame: int,
    fps: float,
    debug_dir: Path | None = None,
    debug_prefix: str = "anchorchk",
    window_sec: float = 1.0,
    # HOW FAR FORWARD TO WATCH. The window used to be symmetric, which
    # spent half its frames before the ball could possibly have gone: the
    # scan's estimate is the LAST FRAME THE BALL WAS SEEN, so the strike
    # is at or after it, never before. And the estimate can be early by
    # more than a second -- the ball flickers out of detection while the
    # golfer stands over it, the track ends there, and the real strike
    # comes several seconds later. Watching only +1s reported "the ball
    # never left" for shots that plainly did.
    forward_sec: float = 4.0,
    # HOW LONG A DEPARTURE HAS TO LAST to be a strike rather than the
    # club sitting in front of the ball at address. 1.5s is longer than
    # any address occlusion measured (the worst was 0.3s of a 15-frame
    # gap at 50fps) and far shorter than the gap after a real strike,
    # which is the rest of the clip.
    stay_gone_sec: float = 1.5,
) -> dict:
    """Pixel-verify and TIGHTEN the two anchors the tracers lean on —
    no API calls, one sequential decode of ~2s of video.

    1) SNAP: vision ball coordinates are ±a-few-px after downscale →
       native scaling. On the pre-impact frames, find the small bright
       cluster nearest the claimed rest position (within ~15px) and
       snap to its centroid.
    2) DEPARTURE: watch the rest patch across [impact-1s, impact+1s].
       The ball is a bright blob that is THERE before the strike and
       GONE after — the first frame it stays absent (3+ consecutive,
       riding out the clubhead passing over) is impact to ~±1 frame.
       If the patch never had a ball, or the ball never leaves, the
       claimed rest position (or the swing) is wrong — verified=False
       and callers keep their original anchors.

    Writes a debug film-strip (each patch crop bordered green=ball
    present / red=absent, departure frame flagged) when debug_dir is
    set. Returns {available, verified, rest_xy, snapped, snap_px,
    impact_frame, impact_delta, present_ratio_pre, reason, image}.
    Never raises."""
    out = {
        "available": False, "verified": None,
        "rest_xy": [float(rest_xy[0]), float(rest_xy[1])],
        "snapped": False, "snap_px": None,
        "impact_frame": None, "impact_delta": None,
        "present_ratio_pre": None, "reason": None, "image": None,
        "image_mog2": None,
    }
    if not HAS_CV or not HAS_NP:
        out["reason"] = "opencv/numpy not installed"
        return out
    try:
        cap = cv2.VideoCapture(str(input_path))
        if not cap.isOpened():
            out["reason"] = "could not open video"
            return out
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(fps or 30.0)
        imp = int(approx_impact_frame)
        r = max(10, int(round(0.015 * h)))  # ball scale
        # WIDE crop: the claimed rest position can be off by 50-100px
        # (vision downscale error, operator click) — search an 8r
        # half-size neighborhood (~260px square at 1080p) so the real
        # ball is in view even when the claim is well off. The
        # ball-sized area cap + nearest-to-claim selection keep bigger
        # bright objects from hijacking the snap. Clamp at frame edges
        # instead of bailing (the ball usually sits low in the frame).
        m = 8 * r
        cx0, cy0 = float(rest_xy[0]), float(rest_xy[1])
        x0, x1 = max(0, int(cx0 - m)), min(w, int(cx0 + m + 1))
        y0, y1 = max(0, int(cy0 - m)), min(h, int(cy0 + m + 1))
        if x1 - x0 < 3 * r or y1 - y0 < 3 * r:
            out["reason"] = "rest patch clipped by frame edge"
            cap.release()
            return out
        ccx, ccy = cx0 - x0, cy0 - y0  # claimed centre, crop coords
        f_lo = max(0, imp - int(round(float(window_sec) * fps)))
        f_hi = imp + int(round(float(forward_sec) * fps))
        crops: dict[int, "np.ndarray"] = {}
        cap.set(cv2.CAP_PROP_POS_FRAMES, f_lo)
        for f in range(f_lo, f_hi + 1):
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            crops[f] = cv2.cvtColor(fr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        cap.release()
        if len(crops) < 10:
            out["reason"] = "window too short / read failed"
            return out
        out["available"] = True

        # Baseline = clearly pre-impact frames (up to impact - 0.35s).
        _pre_end = imp - int(round(0.35 * fps))
        base_fs = [f for f in crops if f <= _pre_end]
        if len(base_fs) < 4:
            base_fs = sorted(crops)[: max(4, len(crops) // 4)]
        base = np.median(
            np.stack([crops[f].astype(np.float32) for f in base_fs]), axis=0,
        ).astype(np.uint8)

        def _bright_centroid(g, tx, ty):
            """Centroid of the small bright cluster nearest (tx, ty),
            or None. Ball-sized only: the absolute-pixel area cap keeps
            shoes / tee markers / bright patio from qualifying in the
            wide crop."""
            mean = float(g.mean())
            thr = max(mean + 25.0, float(np.percentile(g, 92)))
            mask = (g >= thr).astype(np.uint8)
            n, lbl, stats_, cent = cv2.connectedComponentsWithStats(mask)
            best = None
            for i in range(1, n):
                area = int(stats_[i, cv2.CC_STAT_AREA])
                if area < 4 or area > (1.8 * r) ** 2:
                    continue
                d = ((cent[i][0] - tx) ** 2
                     + (cent[i][1] - ty) ** 2) ** 0.5
                if best is None or d < best[0]:
                    best = (d, float(cent[i][0]), float(cent[i][1]), area)
            return best  # (dist_to_target, cx, cy, area) | None

        # SNAP on the baseline composite: nearest ball-sized bright
        # cluster to the CLAIMED position, anywhere in the wide crop.
        snap = _bright_centroid(base, ccx, ccy)
        scx, scy = float(ccx), float(ccy)
        if snap is not None and snap[0] <= 6.0 * r:
            scx, scy = snap[1], snap[2]
            out["snapped"] = True
            out["snap_px"] = float(round(float(snap[0]), 1))
            out["rest_xy"] = [
                float(round(x0 + scx, 1)),
                float(round(y0 + scy, 1)),
            ]

        # Per-frame ball presence at the SNAPPED spot.
        def _present(g):
            b = _bright_centroid(g, scx, scy)
            if b is None:
                return False
            return b[0] <= r * 0.8

        present = {f: _present(g) for f, g in crops.items()}
        _fs_all = sorted(crops)
        _head = _fs_all[: max(6, int(round(0.4 * fps)))]
        pre_ratio = max(
            sum(1 for f in base_fs if present[f]) / max(1, len(base_fs)),
            sum(1 for f in _head if present[f]) / max(1, len(_head)),
        )
        out["present_ratio_pre"] = round(pre_ratio, 2)
        if pre_ratio < 0.6:
            out["verified"] = False
            out["reason"] = (
                f"no steady ball at the claimed rest spot before impact "
                f"(present {int(pre_ratio * 100)}% of baseline frames) — "
                f"rest position likely wrong"
            )
        else:
            # DEPARTURE: first frame absent and STAYS absent 3 frames
            # (clubhead passing over occludes 1-2 frames at most).
            fs_sorted = sorted(crops)
            # A STRUCK BALL DOES NOT COME BACK, and that -- not the
            # length of the gap -- is what tells a strike from a hidden
            # ball. The old rule accepted three absent frames on the
            # theory that "the clubhead passing over occludes 1-2 frames
            # at most". That is true of the clubhead passing THROUGH. It
            # is badly wrong at ADDRESS, where the sole sits behind the
            # ball for as long as the player stands there: measured on
            # one clip, the ball vanished at f346, came back at f361,
            # stayed visible through f441, and only actually left at
            # f449. The old rule called f346 impact -- two seconds early,
            # on a ball that was still sitting on the tee.
            #
            # So a candidate departure has to stay departed. Anything
            # that reappears was being hidden, not hit.
            stay_gone = max(6, int(round(stay_gone_sec * fps)))
            dep = None
            late_dep = None
            for i, f in enumerate(fs_sorted[:-2]):
                # Scan the WHOLE window (not just past the baseline) —
                # the impact estimate can run late (pose peak), putting
                # the true departure well before it.
                if f < fs_sorted[0] + 3:
                    continue
                if present[f]:
                    continue
                if not any(present.get(f - k, False) for k in (1, 2, 3, 4)):
                    continue
                after = [g for g in fs_sorted if f < g <= f + stay_gone]
                if len(after) < max(6, stay_gone // 3):
                    # Too close to the end of the window to tell a
                    # strike from an occlusion. Saying "impact" here is
                    # a guess wearing a measurement's clothes.
                    late_dep = f if late_dep is None else late_dep
                    continue
                back = sum(1 for g in after if present[g])
                if back > max(1, int(0.10 * len(after))):
                    continue
                dep = f
                break
            if dep is None and late_dep is not None:
                # It went, but too near the end of the window to prove it
                # stayed gone. Different failure from "it never moved",
                # and the fix is a longer window, not a different spot.
                out["verified"] = False
                out["late_departure_frame"] = int(late_dep)
                out["reason"] = (
                    f"ball left the rest spot at f{late_dep}, too close to "
                    f"the end of the {forward_sec:.0f}s window to confirm "
                    f"it stayed gone — widen forward_sec to tell a strike "
                    f"from the club sitting in front of it"
                )
            elif dep is None:
                out["verified"] = False
                out["reason"] = (
                    f"ball never left the rest spot for "
                    f"{stay_gone_sec:.1f}s in the "
                    f"{window_sec:.0f}s before / {forward_sec:.0f}s after "
                    f"the estimated impact (practice swing, a ball that "
                    f"was picked up rather than struck, an estimate "
                    f"further out than this window, or the club merely "
                    f"covering it at address)"
                )
            else:
                out["verified"] = True
                out["impact_frame"] = int(dep)
                out["impact_delta"] = int(dep - imp)
                out["reason"] = (
                    f"ball departed the rest spot at f{dep} "
                    f"({dep - imp:+d} vs estimate)"
                )
                # WAS IT HIT, OR DID IT JUST LEAVE? Everything above only
                # establishes that something ball-shaped stopped being
                # there. A shoe that stood still and then walked off
                # passes every one of those tests. What a strike has that
                # a departure does not is the strike itself -- the club
                # at its fastest, the turf it takes with it -- all inside
                # a few frames of the same small box.
                try:
                    _bp = impact_burst_profile(
                        input_path, (float(out["rest_xy"][0]),
                                     float(out["rest_xy"][1])), int(dep), fps,
                    )
                    _bj = judge_impact_burst(_bp, fps)
                    out["burst"] = _bj
                    if _bj.get("verdict") == "sustained":
                        # This is the false positive the check exists for.
                        out["verified"] = False
                        out["reason"] = (
                            f"something left the spot at f{dep}, but it was "
                            f"not struck — {_bj['reason']}"
                        )
                    elif _bj.get("verdict") == "strike":
                        out["reason"] += f"; {_bj['reason']}"
                except Exception as exc:  # noqa: BLE001
                    # Corroboration, not a dependency.
                    log.debug("impact burst check failed: %s", exc)
                    out["burst"] = {"verdict": None, "reason": f"failed: {exc}"}

        # Debug film-strip — SHOW THE WORK: each patch crop bordered by
        # its presence verdict, the departure frame flagged.
        if debug_dir is not None:
            try:
                fs_sorted = sorted(crops)
                step = max(1, len(fs_sorted) // 30)
                sel = fs_sorted[::step]
                if out.get("impact_frame") is not None:
                    for extra in range(
                        out["impact_frame"] - 2, out["impact_frame"] + 3,
                    ):
                        if extra in crops and extra not in sel:
                            sel.append(extra)
                    sel = sorted(set(sel))
                _cw = crops[fs_sorted[0]].shape[1]
                Z = 1 if _cw >= 100 else (2 if _cw >= 60 else 3)
                tiles = []
                for f in sel:
                    g = crops[f]
                    t = cv2.cvtColor(
                        cv2.resize(
                            g, (g.shape[1] * Z, g.shape[0] * Z),
                            interpolation=cv2.INTER_NEAREST,
                        ),
                        cv2.COLOR_GRAY2BGR,
                    )
                    col = (0, 200, 0) if present.get(f) else (0, 0, 230)
                    cv2.rectangle(
                        t, (0, 0), (t.shape[1] - 1, t.shape[0] - 1), col, 3,
                    )
                    if out.get("impact_frame") == f:
                        cv2.rectangle(
                            t, (4, 4), (t.shape[1] - 5, t.shape[0] - 5),
                            (0, 255, 255), 3,
                        )
                    cv2.circle(
                        t, (int(scx * Z), int(scy * Z)), int(r * 0.8 * Z),
                        (255, 200, 0), 1, cv2.LINE_AA,
                    )
                    cv2.putText(
                        t, str(f), (4, 16), cv2.FONT_HERSHEY_SIMPLEX,
                        0.42, (255, 255, 255), 1, cv2.LINE_AA,
                    )
                    tiles.append(t)
                per_row = 10
                rows = []
                for i in range(0, len(tiles), per_row):
                    row = tiles[i:i + per_row]
                    while len(row) < per_row:
                        row.append(np.zeros_like(tiles[0]))
                    rows.append(cv2.hconcat(row))
                strip = cv2.vconcat(rows)
                bar = np.zeros((56, strip.shape[1], 3), np.uint8)
                _lbl = (
                    f"anchor check @ rest ({out['rest_xy'][0]:.0f},"
                    f"{out['rest_xy'][1]:.0f}) "
                    f"[{x1 - x0}x{y1 - y0}px window]"
                    + (
                        f" snapped {out['snap_px']}px" if out["snapped"]
                        else " (no snap)"
                    )
                    + f" - {out['reason']}"
                )
                cv2.putText(
                    bar, _lbl, (8, 22), cv2.FONT_HERSHEY_SIMPLEX,
                    0.52, (255, 255, 255), 1, cv2.LINE_AA,
                )
                cv2.putText(
                    bar,
                    "green=ball present, red=absent, yellow box=departure "
                    "(impact), ring=watched spot",
                    (8, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.46,
                    (180, 180, 180), 1, cv2.LINE_AA,
                )
                img = cv2.vconcat([bar, strip])
                name = f"{debug_prefix}.jpg"
                cv2.imwrite(
                    str(Path(debug_dir) / name), img,
                    [int(cv2.IMWRITE_JPEG_QUALITY), 88],
                )
                out["image"] = name
                # MOG2 twin of the same tiles (frame-diff heat).
                out["image_mog2"] = _write_anchor_mog2_strip(
                    crops, sel, base, (scx, scy), r,
                    out.get("impact_frame"), debug_dir, debug_prefix,
                    "pixel anchor check (MOG2 view)",
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("anchor check: debug strip failed: %s", exc)
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("verify_rest_and_impact failed: %s", exc)
        out["reason"] = str(exc)
        return out


# Model for the anchor-verification vision calls (film-strip "which
# frame does the ball leave?" lookups). Spotting a ~7px ball across
# dozens of tiles proved beyond the fast tier on real footage (it
# answered the last tile / missed the ring correction), so default to
# Sonnet — still only ~1-2 cents per swing. Override via env.
ANCHOR_AI_MODEL = os.environ.get("ANCHOR_AI_MODEL", "claude-sonnet-5")

_ANCHOR_STRIP_PROMPT = (
    "You are looking at film strips of small crops from a FIXED golf "
    "camera. Every tile shows the SAME patch of ground across "
    "consecutive video frames; each tile's frame number is printed at "
    "its top-left. A golf ball sits at rest near the cyan ring (the "
    "ring may be slightly OFF the actual ball).\n"
    "You may receive two versions of the same tiles:\n"
    "- PHOTO tiles (natural colors): the raw crops. The ball is a "
    "small round dot, bright white in sunlight — but when the "
    "golfer's SHADOW passes over it, it turns dim gray and is easy "
    "to miss while still sitting at the same spot. A dim, shadowed "
    "ball at the spot counts as PRESENT.\n"
    "- HEAT tiles (false-color / colormap): frame-difference against "
    "the pre-swing baseline. After the ball truly departs, its exact "
    "vacated spot glows as a small persistent hot dot. A moving "
    "shadow glows as a LARGE diffuse region — ignore broad glows, "
    "trust only the small localized one at the spot.\n"
    "Procedure:\n"
    "1. Find the ball in the earliest PHOTO tiles — the small round "
    "dot nearest the ring. That location is THE SPOT for every later "
    "judgment; report it as ball_x_pct/ball_y_pct.\n"
    "2. Work BACKWARD from the final tile: find the LAST tile where "
    "the ball is visible at the spot — bright OR shadow-dimmed. A "
    "club head or body briefly covering the spot is occlusion, not "
    "departure: if the ball shows at the spot in any later tile, it "
    "had not left.\n"
    "3. departure_frame = the first tile AFTER that where the spot is "
    "empty and stays empty through the end.\n"
    "Choose only printed frame numbers. Respond with JSON only:\n"
    "{\"ball_visible_initially\": true|false,"
    " \"ball_x_pct\": number|null, \"ball_y_pct\": number|null,"
    " \"last_present_frame\": int|null,"
    " \"departure_frame\": int|null, \"confidence\": 0.0-1.0}\n"
    "ball_x_pct/ball_y_pct = the ball centre in the FIRST tile as "
    "percentages (0-100) of that tile's width/height (null if no ball "
    "is visible initially). Both frame fields null only if the ball "
    "is still at its spot in the final tiles. Your ENTIRE reply must "
    "be that single JSON object — no text before or after it."
)


def _dep_from_answer(data: dict, strip_frames: list[int]) -> int | None:
    """Departure frame from a strip answer. Prefer the model's explicit
    departure_frame; else derive it as the tile AFTER last_present_frame
    — models are more reliable at pointing to the ball being there
    (positive evidence) than at naming the first empty tile."""
    dep = data.get("departure_frame")
    try:
        dep = int(dep) if dep is not None else None
    except (TypeError, ValueError):
        dep = None
    if dep is None:
        lp = data.get("last_present_frame")
        try:
            lp = int(lp) if lp is not None else None
        except (TypeError, ValueError):
            lp = None
        if lp is not None and lp < strip_frames[-1]:
            later = [f for f in strip_frames if f > lp]
            if later:
                dep = later[0]
    return dep


def _anchor_strip_image(
    crops: dict, frames: list[int], ring_xy: tuple[float, float], r: int,
    highlight: int | None = None, per_row: int = 10,
):
    """Numbered tile grid of rest-patch crops (BGR) — the image sent to
    the vision model and saved as the debug artifact."""
    tiles = []
    for f in frames:
        t = crops[f].copy()
        cv2.circle(
            t, (int(ring_xy[0]), int(ring_xy[1])), int(r * 0.9),
            (255, 200, 0), 2, cv2.LINE_AA,
        )
        if highlight == f:
            cv2.rectangle(
                t, (3, 3), (t.shape[1] - 4, t.shape[0] - 4),
                (0, 255, 255), 3,
            )
        cv2.rectangle(
            t, (0, 0), (t.shape[1] - 1, t.shape[0] - 1), (90, 90, 90), 1,
        )
        cv2.putText(
            t, str(f), (5, 22), cv2.FONT_HERSHEY_SIMPLEX,
            0.7, (0, 0, 0), 4, cv2.LINE_AA,
        )
        cv2.putText(
            t, str(f), (5, 22), cv2.FONT_HERSHEY_SIMPLEX,
            0.7, (255, 255, 255), 2, cv2.LINE_AA,
        )
        tiles.append(t)
    rows = []
    for i in range(0, len(tiles), per_row):
        row = tiles[i:i + per_row]
        while len(row) < per_row:
            row.append(np.zeros_like(tiles[0]))
        rows.append(cv2.hconcat(row))
    return cv2.vconcat(rows)


def _anchor_mog2_tiles(crops: dict, frames: list[int], base_gray) -> dict:
    """Frame-diff (MOG2-style) twins of the photo tiles: per-frame
    absdiff against the pre-impact baseline, amplified and TURBO-
    colormapped so the ball's presence/absence pops as motion energy.
    Accepts gray or BGR crops; returns {frame: BGR tile}."""
    tiles: dict[int, "np.ndarray"] = {}
    for f in frames:
        c = crops[f]
        g = c if c.ndim == 2 else cv2.cvtColor(c, cv2.COLOR_BGR2GRAY)
        diff = cv2.absdiff(g, base_gray)
        amp = np.clip(diff.astype(np.int32) * 4, 0, 255).astype(np.uint8)
        tiles[f] = cv2.applyColorMap(amp, cv2.COLORMAP_TURBO)
    return tiles


def _write_anchor_mog2_strip(
    crops: dict, dbg_fs: list[int], base_gray, ring, r,
    highlight, debug_dir: Path, debug_prefix: str, label: str,
) -> str | None:
    """Build + save the MOG2 twin of an anchor debug strip. Returns the
    filename or None. Never raises."""
    try:
        mog_tiles = _anchor_mog2_tiles(crops, dbg_fs, base_gray)
        strip = _anchor_strip_image(
            mog_tiles, dbg_fs, ring, r, highlight=highlight,
        )
        bar = np.zeros((34, strip.shape[1], 3), np.uint8)
        cv2.putText(
            bar,
            f"{label} - frame-diff vs pre-impact baseline (TURBO): tiles "
            "stay dark while the ball rests; the VACATED spot lights up "
            "from the departure frame on",
            (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
            (255, 255, 255), 1, cv2.LINE_AA,
        )
        name = f"{debug_prefix}-mog2.jpg"
        cv2.imwrite(
            str(Path(debug_dir) / name), cv2.vconcat([bar, strip]),
            [int(cv2.IMWRITE_JPEG_QUALITY), 88],
        )
        return name
    except Exception as exc:  # noqa: BLE001
        log.warning("anchor mog2 strip failed: %s", exc)
        return None


def _anchor_strip_ask(client, imgs, extra_text: str, model: str) -> dict | None:
    """Strip image(s) → one JSON round trip. `imgs` may be a single
    array or a list — MULTIPLE smaller images beat one big grid: the
    API budgets resolution per image, so chunking keeps each tile (and
    the few-pixel ball) legible instead of downscaling 30 tiles into
    mush. Returns parsed dict or None."""
    if not isinstance(imgs, (list, tuple)):
        imgs = [imgs]
    content = [{"type": "text", "text": extra_text + " JSON only."}]
    for img in imgs:
        send = img
        if send.shape[1] > 1568:
            sc = 1568.0 / send.shape[1]
            send = cv2.resize(
                send, (1568, int(round(send.shape[0] * sc))),
                interpolation=cv2.INTER_AREA,
            )
        ok, buf = cv2.imencode(
            ".jpg", send, [int(cv2.IMWRITE_JPEG_QUALITY), 88],
        )
        if not ok:
            return None
        content.append({
            "type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg",
                "data": base64.standard_b64encode(bytes(buf)).decode("ascii"),
            },
        })
    resp = client.messages.create(
        model=model,
        max_tokens=500,
        system=[{
            "type": "text",
            "text": _ANCHOR_STRIP_PROMPT,
            "cache_control": {"type": "ephemeral"},
        }],
        messages=[{"role": "user", "content": content}],
    )
    text = "".join(
        c.text for c in resp.content if getattr(c, "type", None) == "text"
    )
    parsed = _extract_json(text)
    if parsed is None:
        log.warning(
            "anchor strip ask: unparseable answer (stop=%s): %.300s",
            getattr(resp, "stop_reason", None), text,
        )
    return parsed


_ANCHOR_SNAP_PROMPT = (
    "One cropped frame from a FIXED golf camera, zoomed on the spot "
    "where a golf ball is resting near the cyan ring. The ball is a "
    "small ROUND object: bright white in sunlight, but gray or even "
    "nearly BLACK in shadow or backlight - judge by the round shape, "
    "not brightness.\n"
    "Respond with JSON only:\n"
    "{\"present\": true|false, \"x_pct\": number|null,"
    " \"y_pct\": number|null}\n"
    "x_pct/y_pct = the ball centre as percentages (0-100) of this "
    "image when present. Your ENTIRE reply must be that JSON object."
)

_ANCHOR_FRAME_PROMPT = (
    "You are watching one exact SPOT on a golf tee from a fixed "
    "camera. Image 1 is the REFERENCE: the golf ball is sitting at "
    "the spot inside the cyan ring - note exactly what it looks like "
    "there (it may be white, gray, or nearly black in shadow). "
    "Image 2 shows the SAME spot a moment later.\n"
    "Question: comparing image 2 with image 1, is that ball STILL "
    "sitting at the spot? The club head or the golfer may briefly "
    "cover it. Judge the round ball-shaped object at the ring - if "
    "the same round object from image 1 is still there, it is "
    "present, no matter how dim.\n"
    "Respond with JSON only: {\"present\": true|false}. Your ENTIRE "
    "reply must be that JSON object."
)


class _AnchorApiError(RuntimeError):
    pass


def verify_rest_and_impact_ai(
    input_path: Path,
    rest_xy: tuple[float, float],
    approx_impact_frame: int,
    fps: float,
    debug_dir: Path | None = None,
    debug_prefix: str = "anchorai",
    window_sec: float = 1.5,
    model: str | None = None,
    start_frame: int | None = None,
    end_frame: int | None = None,
) -> dict:
    """AI anchor check, SEQUENTIAL version (operator's design).

    Start at the BEFORE frame where the ball is known to be resting
    (the practice classifier's 'before' capture), confirm + snap the
    ball there with one look, then walk forward asking 'is the ball
    still at the spot?' one crop at a time — stride 3 with an
    occlusion check (club covering the ball for a frame or two), then
    a frame-exact backward refine at the first confirmed absence. The
    moment departure is confirmed we STOP; no other frames are
    examined. Same contract as before: {available, verified, rest_xy,
    snapped, snap_px, impact_frame, impact_delta, reason, image,
    image_mog2, engine='ai', api_error}."""
    out = {
        "available": False, "verified": None,
        "rest_xy": [float(rest_xy[0]), float(rest_xy[1])],
        "snapped": False, "snap_px": None,
        "impact_frame": None, "impact_delta": None,
        "present_ratio_pre": None, "reason": None, "image": None,
        "image_mog2": None, "engine": "ai", "api_error": False,
    }
    if not HAS_CV or not HAS_NP:
        out["reason"] = "opencv/numpy not installed"
        return out
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        out["reason"] = "ANTHROPIC_API_KEY not set"
        out["api_error"] = True
        return out
    try:
        cap = cv2.VideoCapture(str(input_path))
        if not cap.isOpened():
            out["reason"] = "could not open video"
            return out
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(fps or 30.0)
        imp = int(approx_impact_frame)
        r = max(10, int(round(0.015 * h)))
        m = 8 * r
        cx0, cy0 = float(rest_xy[0]), float(rest_xy[1])
        x0, x1 = max(0, int(cx0 - m)), min(w, int(cx0 + m + 1))
        y0, y1 = max(0, int(cy0 - m)), min(h, int(cy0 + m + 1))
        if x1 - x0 < 3 * r or y1 - y0 < 3 * r:
            out["reason"] = "rest patch clipped by frame edge"
            cap.release()
            return out
        f_lo = (
            max(0, int(start_frame)) if start_frame is not None
            else max(0, imp - int(round(float(window_sec) * fps)))
        )
        f_hi = imp + int(round(float(window_sec) * fps))
        # The classifier's AFTER frame is a hard bound — the ball IS
        # gone by then. Extending the window to it means an early pose
        # peak (waggle detected as the swing) can't strand the walk
        # before the real strike ('never left' with a visibly departed
        # ball).
        if end_frame is not None:
            f_hi = max(f_hi, int(end_frame))
        crops: dict[int, "np.ndarray"] = {}
        cap.set(cv2.CAP_PROP_POS_FRAMES, f_lo)
        for f in range(f_lo, f_hi + 1):
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            crops[f] = fr[y0:y1, x0:x1].copy()
        cap.release()
        if len(crops) < 6:
            out["reason"] = "window too short / read failed"
            return out
        out["available"] = True
        fs_sorted = sorted(crops)
        f_hi = fs_sorted[-1]
        ring = [cx0 - x0, cy0 - y0]
        client = _anthropic_client()
        use_model = model or ANCHOR_AI_MODEL

        checked: dict[int, bool] = {}  # frame -> present (walk record)

        # TIGHT tiles for the AI: a ~10-ball-radii window around the
        # ring, upscaled 2x — in the wide crop a shadowed ball is a
        # ~10px smudge the model can't resolve reliably.
        TIGHT = 5 * r

        def _tight_tile(f: int):
            rcx, rcy = ring
            tx0 = max(0, int(rcx - TIGHT))
            ty0 = max(0, int(rcy - TIGHT))
            tx1 = min(crops[f].shape[1], int(rcx + TIGHT))
            ty1 = min(crops[f].shape[0], int(rcy + TIGHT))
            t = crops[f][ty0:ty1, tx0:tx1].copy()
            # Shadow/low-light lift so a dull gray ball stays visible.
            t = _enhance_for_vision(t)
            t = cv2.resize(
                t, (t.shape[1] * 2, t.shape[0] * 2),
                interpolation=cv2.INTER_CUBIC,
            )
            cv2.circle(
                t, (int((rcx - tx0) * 2), int((rcy - ty0) * 2)),
                int(r * 0.9 * 2), (255, 200, 0), 2, cv2.LINE_AA,
            )
            cv2.putText(
                t, str(f), (5, 26), cv2.FONT_HERSHEY_SIMPLEX,
                0.8, (0, 0, 0), 4, cv2.LINE_AA,
            )
            cv2.putText(
                t, str(f), (5, 26), cv2.FONT_HERSHEY_SIMPLEX,
                0.8, (255, 255, 255), 2, cv2.LINE_AA,
            )
            return t, (tx0, ty0, tx1 - tx0, ty1 - ty0)

        def _jpeg(img) -> bytes:
            ok2, buf = cv2.imencode(
                ".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 90],
            )
            if not ok2:
                raise _AnchorApiError("jpeg encode failed")
            return bytes(buf)

        def _call(system_text: str, user_text: str, imgs) -> dict:
            content = [{"type": "text", "text": user_text}]
            for im in imgs:
                content.append({
                    "type": "image", "source": {
                        "type": "base64", "media_type": "image/jpeg",
                        "data": base64.standard_b64encode(
                            _jpeg(im),
                        ).decode("ascii"),
                    },
                })
            last = None
            for attempt in range(2):
                if attempt:
                    time.sleep(1.0)
                try:
                    resp = client.messages.create(
                        model=use_model,
                        max_tokens=150,
                        system=[{
                            "type": "text",
                            "text": system_text,
                            "cache_control": {"type": "ephemeral"},
                        }],
                        messages=[{"role": "user", "content": content}],
                    )
                except Exception as exc:  # noqa: BLE001
                    last = f"api_failed: {exc}"
                    continue
                text = "".join(
                    c.text for c in resp.content
                    if getattr(c, "type", None) == "text"
                )
                data = _extract_json(text)
                if data is not None:
                    return data
                last = "no parseable answer"
            raise _AnchorApiError(last or "no answer")

        # Reference tile: the before frame with the ball KNOWN present.
        # Every presence check COMPARES against it — spot-the-difference
        # on a zoomed pair is far more reliable than detecting a dim
        # gray ball outright. Rebuilt after the snap so the ring (and
        # tile centre) sit exactly on the ball.
        ref_tile = None

        def _present(f: int) -> bool:
            if f in checked:
                return checked[f]
            cur, _box = _tight_tile(f)
            ans = _call(
                _ANCHOR_FRAME_PROMPT,
                f"Image 1 = reference (ball present). Image 2 = "
                f"Frame {f}. JSON only.",
                [ref_tile, cur],
            )
            p = bool(ans.get("present"))
            checked[f] = p
            return p

        # 1. CONFIRM + SNAP on the before frame: the ball is known to
        # sit here; the answer's position corrects an off ring.
        _snap_tile, _snap_box = _tight_tile(f_lo)
        first = _call(
            _ANCHOR_SNAP_PROMPT,
            f"Frame {f_lo}. JSON only.",
            [_snap_tile],
        )
        checked[f_lo] = bool(first.get("present"))
        if not first.get("present"):
            out["verified"] = False
            out["reason"] = (
                "AI sees no ball at the claimed rest spot on the "
                "before frame - rest position likely wrong"
            )
        else:
            try:
                px, py = float(first.get("x_pct")), float(first.get("y_pct"))
                if 0.0 <= px <= 100.0 and 0.0 <= py <= 100.0:
                    bx = x0 + _snap_box[0] + px / 100.0 * _snap_box[2]
                    by = y0 + _snap_box[1] + py / 100.0 * _snap_box[3]
                    d = ((bx - cx0) ** 2 + (by - cy0) ** 2) ** 0.5
                    if 2.0 < d <= 6.0 * r:
                        out["rest_xy"] = [round(bx, 1), round(by, 1)]
                        out["snapped"] = True
                        out["snap_px"] = float(round(d, 1))
                        ring[0], ring[1] = bx - x0, by - y0
            except (TypeError, ValueError):
                pass
            ref_tile, _ = _tight_tile(f_lo)

            # 2. WALK forward until the ball is confirmed gone.
            stride = 3
            last_present = f_lo
            dep = None
            f = f_lo + stride
            while f <= f_hi:
                if f not in crops:
                    break
                if _present(f):
                    last_present = f
                    f += stride
                    continue
                # Absent — persistence check rides out a club briefly
                # covering the ball.
                fc = min(f + 3, f_hi)
                if fc != f and fc in crops and _present(fc):
                    last_present = fc
                    f = fc + stride
                    continue
                # Confirmed gone: frame-exact backward refine.
                dep = f
                for g in range(last_present + 1, f):
                    if g in crops and not _present(g):
                        dep = g
                        break
                break
            if dep is None:
                out["verified"] = False
                out["reason"] = (
                    "AI walk: ball never left the rest spot in the "
                    "window (practice swing, or impact estimate far off)"
                )
            else:
                out["verified"] = True
                out["impact_frame"] = int(dep)
                out["impact_delta"] = int(dep - imp)
                out["reason"] = (
                    f"AI walk: ball gone at f{dep} ({dep - imp:+d} vs "
                    f"estimate, {len(checked)} frames checked)"
                )

        # Debug strip (Debug-button runs only): the frames the walk
        # actually looked at, green=present / red=absent, departure
        # boxed — plus the MOG2 twin.
        if debug_dir is not None and checked:
            try:
                sel = sorted(checked)
                tiles = []
                for f in sel:
                    t = crops[f].copy()
                    cv2.circle(
                        t, (int(ring[0]), int(ring[1])), int(r * 0.9),
                        (255, 200, 0), 2, cv2.LINE_AA,
                    )
                    col = (0, 200, 0) if checked[f] else (0, 0, 230)
                    cv2.rectangle(
                        t, (0, 0), (t.shape[1] - 1, t.shape[0] - 1),
                        col, 3,
                    )
                    if out.get("impact_frame") == f:
                        cv2.rectangle(
                            t, (4, 4), (t.shape[1] - 5, t.shape[0] - 5),
                            (0, 255, 255), 3,
                        )
                    cv2.putText(
                        t, str(f), (5, 22), cv2.FONT_HERSHEY_SIMPLEX,
                        0.7, (0, 0, 0), 4, cv2.LINE_AA,
                    )
                    cv2.putText(
                        t, str(f), (5, 22), cv2.FONT_HERSHEY_SIMPLEX,
                        0.7, (255, 255, 255), 2, cv2.LINE_AA,
                    )
                    tiles.append(t)
                per_row = 10
                rows = []
                for i in range(0, len(tiles), per_row):
                    rowt = tiles[i:i + per_row]
                    while len(rowt) < per_row:
                        rowt.append(np.zeros_like(tiles[0]))
                    rows.append(cv2.hconcat(rowt))
                strip = cv2.vconcat(rows)
                bar = np.zeros((40, strip.shape[1], 3), np.uint8)
                cv2.putText(
                    bar,
                    (
                        f"AI anchor walk [{use_model}] - only the "
                        f"frames checked are shown; {out['reason']}"
                    ),
                    (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.52,
                    (255, 255, 255), 1, cv2.LINE_AA,
                )
                name = f"{debug_prefix}.jpg"
                cv2.imwrite(
                    str(Path(debug_dir) / name),
                    cv2.vconcat([bar, strip]),
                    [int(cv2.IMWRITE_JPEG_QUALITY), 88],
                )
                out["image"] = name
                _pre = fs_sorted[: max(4, len(fs_sorted) // 6)]
                _base_g = np.median(
                    np.stack([
                        cv2.cvtColor(
                            crops[f], cv2.COLOR_BGR2GRAY,
                        ).astype(np.float32)
                        for f in _pre
                    ]),
                    axis=0,
                ).astype(np.uint8)
                out["image_mog2"] = _write_anchor_mog2_strip(
                    crops, sel, _base_g, (ring[0], ring[1]), r,
                    out.get("impact_frame"), debug_dir, debug_prefix,
                    "AI anchor walk (MOG2 view)",
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("anchor walk: debug strip failed: %s", exc)
        return out
    except _AnchorApiError as exc:
        out["reason"] = str(exc)
        out["api_error"] = True
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("verify_rest_and_impact_ai failed: %s", exc)
        out["reason"] = str(exc)
        return out


_LAUNCH_PLOT_PROMPT = (
    "You are tracking a golf ball FRAME BY FRAME right after it was "
    "struck. Each request shows ONE video frame, cropped around where "
    "the ball is expected. The cyan ring marks the ball's position in "
    "the PREVIOUS frame (or its resting spot before the strike).\n"
    "Find the ball NOW: a small round dot or a motion-blurred "
    "streak - bright white in sunlight, but possibly gray or dark "
    "when in shadow or backlit - farther along its flight path than "
    "the ring. Early "
    "flight is FAST - the ball may be far from the ring, often high "
    "in the crop. The club head/shaft may also be in frame - the ball "
    "is the round or streaked WHITE object, not the club. For a "
    "streak, give its centre.\n"
    "Respond with JSON only:\n"
    "{\"found\": true|false, \"x_pct\": number|null,"
    " \"y_pct\": number|null, \"note\": string}\n"
    "x_pct/y_pct = the ball centre as percentages (0-100) of THIS "
    "image's width/height. found=false if no ball is visible in this "
    "crop. Your ENTIRE reply must be that single JSON object — no "
    "text before or after it."
)


_LAUNCH_REST_SQUARE_PROMPT = (
    "You are looking at a ZOOMED crop of the ground in front of a golfer, "
    "taken from a camera behind them, at the moment of impact. Somewhere "
    "in this crop is a golf ball sitting AT REST on the ground — small, "
    "roughly round, usually white. FIND IT.\n"
    "Guidance:\n"
    "- The ball is TINY. Look for a small round spot with its own shadow, "
    "not for a large white shape.\n"
    "- In shadow or overcast light it reads GRAY or dull, not bright "
    "white. Judge by size, roundness and its shadow, not by whiteness.\n"
    "- The club head or shaft may be next to or partly over it. The ball "
    "is the round object, not the club.\n"
    "- Ignore white shoes, socks, shoe trim, tee markers, sprinkler heads "
    "and signs. Anything attached to the golfer is not the ball.\n"
    "- This crop was chosen to contain the ball, so a ball is almost "
    "certainly present. Give your best single location rather than "
    "declining; found=false only if you genuinely cannot see one.\n"
    "Respond with JSON only:\n"
    "{\"found\": true|false, \"x_pct\": number|null,"
    " \"y_pct\": number|null, \"note\": string}\n"
    "x_pct/y_pct = the ball centre as percentages (0-100) of THIS "
    "image's width/height. Your ENTIRE reply must be that single JSON "
    "object — no text before or after it."
)


# HOW WIDE THE FIRST LOOKS STAY, in ball radii, when a box aimed them.
# Wide enough that a ball drifting across the line of play is still in
# the columns; narrow enough that the ball is a visible fraction of the
# picture, which is the whole reason for aiming at all.
FIRST_LOOK_WIDE_R = 14.0

# AND HOW FAR UP THEY REACH PER LOOK, in ball radii. Nothing here knows
# the launch speed, so this is the generous end of how far a struck
# ball climbs in one step.
FIRST_LOOK_CLIMB_R = 18.0


def plot_launch_frames_ai(
    input_path: Path,
    rest_xy: tuple[float, float],
    impact_frame: int,
    fps: float,
    n_frames: int = 6,
    debug_dir: Path | None = None,
    debug_prefix: str = "ailaunch",
    model: str | None = None,
    first_rect: tuple[int, int, int, int] | None = None,
    step: int = 1,
) -> dict:
    """AI tracks the ball frame by frame for the first few frames after
    impact - the motion-blur zone where the pixel launch tracker
    struggles most. SEQUENTIAL calls, one small crop per frame: each
    crop is centred on the previous find extrapolated by velocity (the
    early ball can cross a fixed window in 1-2 frames, which is exactly
    how the first single-shot version lost it). The crop widens on a
    miss, like the operator's adaptive-square tracker. MOG2 owns the
    flight after these frames.

    `step` spaces the frames out: 1 is every frame, 3 is the impact
    frame and then every third. A struck ball barely moves between two
    consecutive frames at 60fps, so consecutive crops buy five pictures
    of nearly the same instant; spacing them covers the same number of
    API calls over four times as much of the climb. The velocity below
    is per STEP, not per frame, which is what the next crop is placed
    from -- so nothing else has to know.

    Returns {available, points: [{frame,x,y}], n_found, image, reason,
    frame_log, api_error, step}. Never raises."""
    out = {
        "available": False, "points": [], "n_found": 0,
        "image": None, "reason": None, "frame_log": [],
        "api_error": False,
        # THE BALL AT ADDRESS, when `first_rect` asked for it. Kept
        # apart from `points`: those are the flight, and the ball
        # sitting on the tee is not a point of the flight -- it is
        # where the flight starts from.
        "rest": None,
    }
    if not HAS_CV or not HAS_NP:
        out["reason"] = "opencv/numpy not installed"
        return out
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        out["reason"] = "ANTHROPIC_API_KEY not set"
        out["api_error"] = True
        return out
    try:
        cap = cv2.VideoCapture(str(input_path))
        if not cap.isOpened():
            out["reason"] = "could not open video"
            return out
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        r = max(10, int(round(0.015 * h)))
        rx, ry = float(rest_xy[0]), float(rest_xy[1])
        # Operator's spec: the impact frame itself, then every `step`th
        # after it, `n_frames` pictures in all.
        f_first = int(impact_frame)
        _step = max(1, int(step))
        frames = list(range(f_first, f_first + _step * int(n_frames), _step))
        out["step"] = _step
        fulls: dict[int, "np.ndarray"] = {}
        # READ FORWARD, KEEP WHAT IS WANTED. Seeking to each wanted
        # frame is a seek per picture into a long clip; decoding
        # straight through a dozen frames and dropping the ones between
        # is cheaper and, on a B-framed stream, is the only way the
        # frame numbers are reliable. The old loop read CONSECUTIVE
        # frames and filed them under stepped keys, which would have
        # labelled f+1 as f+3.
        cap.set(cv2.CAP_PROP_POS_FRAMES, f_first)
        _want = set(frames)
        _f = f_first
        while _f <= frames[-1]:
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            if _f in _want:
                fulls[_f] = fr
            _f += 1
        cap.release()
        if len(fulls) < 2:
            out["reason"] = "could not read post-impact frames"
            return out
        out["available"] = True
        frames = sorted(fulls)
        client = _anthropic_client()
        use_model = model or ANCHOR_AI_MODEL

        pts: list[dict] = []
        tiles: list[tuple[int, "np.ndarray", str]] = []  # (f, tile, status)
        prev = (rx, ry)      # last known ball position (native)
        vel: tuple[float, float] | None = None
        misses = 0
        api_fails = 0
        for i, f in enumerate(frames):
            fr = fulls[f]
            if i == 0 and first_rect is not None:
                # ZOOM SQUARE. On the impact frame we are not chasing a
                # ball in flight — we are finding the one sitting on the
                # ground — so look in the caller's box and nowhere else.
                # No ring is drawn: nothing is known yet, and a ring at a
                # guessed position (the pose hands) is exactly what made
                # the model answer "at the ring" or give up. The box is
                # used for this one frame; every frame after it tracks
                # from what was found here.
                bx0 = max(0, int(first_rect[0]))
                by0 = max(0, int(first_rect[1]))
                bx1 = min(w, bx0 + int(first_rect[2]))
                by1 = min(h, by0 + int(first_rect[3]))
            elif vel is None and first_rect is not None and not pts:
                # STILL LOOKING FOR THE FIRST ONE, AND WE KNOW WHERE TO
                # LOOK. The operator's rule, in their words: look in
                # the box "for the first couple until we find a ball
                # and then follow it from there".
                #
                # What this replaces reached for the whole frame
                # instead. With nothing found, the branch below widens
                # a rest-anchored region by 4r across and 12r up on
                # every miss, so by the third look the crop is the full
                # height of the picture and a ball is three pixels in
                # it — measured on #1280, where four looks in a row
                # came back "model: not found" and the fifth picked a
                # cloud edge. A box that was right the first time does
                # not become wrong because the model missed; what
                # changes is only that the ball is further up the same
                # path.
                #
                # So: keep the box's columns, and open it UPWARD by how
                # far the ball could have climbed by this look. Nothing
                # here knows the launch speed, so the reach is a
                # multiple of the look number -- generous, and still an
                # order of magnitude tighter than the whole frame.
                _bx0, _by0, _bw0, _bh0 = (int(first_rect[0]),
                                          int(first_rect[1]),
                                          int(first_rect[2]),
                                          int(first_rect[3]))
                # THE BALL GOES UP, SO THE REACH GOES UP. Widening at
                # the same rate was measured against the fallback this
                # replaces and LOST by the third look -- 896x720 where
                # the thing it was fixing searched 832x754. A ball
                # leaving a tee barely moves across the picture; the
                # width only has to cover the model's own error, so it
                # creeps where the height climbs.
                _wx = (max(_bw0, int(FIRST_LOOK_WIDE_R * r))
                       * (1.0 + 0.5 * misses))
                # CENTRED ON THE REST ONCE THE REST IS KNOWN. The zoom
                # square may have found the ball a little off the box's
                # middle, and the ball leaves from where it SAT, not
                # from the centre of the rectangle somebody aimed at
                # it. `rx` is the caller's seed until that find
                # replaces it, so this is the box's centre either way
                # and the measured spot as soon as there is one.
                _cx = rx if out.get("rest") is not None else _bx0 + _bw0 / 2.0
                bx0 = max(0, int(_cx - _wx / 2.0))
                bx1 = min(w, int(_cx + _wx / 2.0))
                # The ball only ever goes UP from the tee, so the box
                # grows up and keeps its floor: the ground under the
                # ball stays in the picture, which is the context that
                # tells the model what it is looking at.
                _floor = (ry + _bh0 / 2.0 if out.get("rest") is not None
                          else float(_by0 + _bh0))
                by1 = min(h, int(_floor))
                by0 = max(0, int(by1 - _bh0 - FIRST_LOOK_CLIMB_R * r
                                 * (i + 0.5 * misses)))
            elif vel is None:
                # No lock yet and nowhere told us where to look: the
                # ball is SOMEWHERE up the launch path and only gets
                # HIGHER each frame — keep the region anchored at the
                # rest but reach taller and wider on every miss instead
                # of re-searching the same ground.
                _wx = (14 + 4 * misses) * r
                _up = (30 + 12 * misses) * r
                bx0 = max(0, int(rx - _wx))
                bx1 = min(w, int(rx + _wx))
                by0 = max(0, int(ry - _up))
                by1 = min(h, int(ry + 4 * r))
            else:
                # Operator's floor: never zoom tighter than ~22 ball
                # radii (the over-tight 10r crops cut the ball out of
                # frame / lost all context right after the first find).
                half = int((22 + 4 * misses) * r)
                pcx, pcy = prev[0] + vel[0], prev[1] + vel[1]
                bx0 = max(0, int(pcx - half))
                bx1 = min(w, int(pcx + half))
                by0 = max(0, int(pcy - half))
                by1 = min(h, int(pcy + half))
            # A BOX TOO SMALL IS PADDED, NOT DROPPED. This used to skip
            # the look entirely, and the look it skipped most was the
            # first one -- the zoom square, the only frame that can
            # establish where the ball is. A tee-box overlap or a
            # distant golfer routinely gives a box under 3r tall, and
            # the montage then showed four flight frames with no
            # address frame and no explanation, while every frame after
            # it fell back to searching the whole picture.
            #
            # Growing it about its own centre is strictly better than
            # not asking: the box was aimed by something that knew
            # where the ball was, and padding keeps that aim.
            if bx1 - bx0 < 3 * r:
                _c = (bx0 + bx1) / 2.0
                bx0, bx1 = max(0, int(_c - 1.6 * r)), min(w, int(_c + 1.6 * r))
            if by1 - by0 < 3 * r:
                _c = (by0 + by1) / 2.0
                by0, by1 = max(0, int(_c - 1.6 * r)), min(h, int(_c + 1.6 * r))
            if bx1 - bx0 < 3 * r or by1 - by0 < 3 * r:
                # Only reachable on a frame smaller than the minimum
                # crop, which is a different problem entirely.
                out["frame_log"].append(
                    {"frame": f, "status": "crop clipped off-frame"},
                )
                misses += 1
                continue
            crop = fulls[f][by0:by1, bx0:bx1].copy()
            # Shadow/low-light lift so a dull gray ball stays visible.
            crop = _enhance_for_vision(crop)
            ring = (prev[0] - bx0, prev[1] - by0)
            t = crop.copy()
            _draw_ring = not (i == 0 and first_rect is not None)
            if _draw_ring and 0 <= ring[0] < t.shape[1] and 0 <= ring[1] < t.shape[0]:
                cv2.circle(
                    t, (int(ring[0]), int(ring[1])), int(r * 0.9),
                    (255, 200, 0), 2, cv2.LINE_AA,
                )
            cv2.putText(
                t, str(f), (5, 26), cv2.FONT_HERSHEY_SIMPLEX,
                0.8, (0, 0, 0), 4, cv2.LINE_AA,
            )
            cv2.putText(
                t, str(f), (5, 26), cv2.FONT_HERSHEY_SIMPLEX,
                0.8, (255, 255, 255), 2, cv2.LINE_AA,
            )
            ok, buf = cv2.imencode(
                ".jpg", t, [int(cv2.IMWRITE_JPEG_QUALITY), 90],
            )
            if not ok:
                out["frame_log"].append(
                    {"frame": f, "status": "jpeg encode failed"},
                )
                misses += 1
                continue
            data = None
            err = None
            for _attempt in range(2):
                if _attempt:
                    time.sleep(1.0)
                try:
                    resp = client.messages.create(
                        model=use_model,
                        max_tokens=300,
                        system=[{
                            "type": "text",
                            # The zoom-square frame is a different
                            # question — a ball sitting still on grass,
                            # not a blur in flight near a ring. Same JSON
                            # shape so the parsing below is unchanged.
                            "text": (
                                _LAUNCH_REST_SQUARE_PROMPT
                                if (i == 0 and first_rect is not None)
                                else _LAUNCH_PLOT_PROMPT
                            ),
                            "cache_control": {"type": "ephemeral"},
                        }],
                        messages=[
                            {"role": "user", "content": [
                                {
                                    "type": "text",
                                    "text": (
                                        (
                                            f"Frame {f}. This crop is the "
                                            f"ground in front of the "
                                            f"golfer. Find the golf ball "
                                            f"at rest on it. Crop origin "
                                            f"({bx0},{by0}) size "
                                            f"{bx1 - bx0}x{by1 - by0}. "
                                            "JSON only."
                                        )
                                        if (i == 0 and first_rect is not None)
                                        else
                                        f"Frame {f}. Crop origin "
                                        f"({bx0},{by0}) size "
                                        f"{bx1 - bx0}x{by1 - by0}. "
                                        "JSON only."
                                    ),
                                },
                                {"type": "image", "source": {
                                    "type": "base64",
                                    "media_type": "image/jpeg",
                                    "data": base64.standard_b64encode(
                                        bytes(buf),
                                    ).decode("ascii"),
                                }},
                            ]},
                        ],
                    )
                except Exception as exc:  # noqa: BLE001
                    err = f"api_failed: {exc}"
                    continue
                text = "".join(
                    c.text for c in resp.content
                    if getattr(c, "type", None) == "text"
                )
                data = _extract_json(text)
                if data:
                    break
                err = "no parseable answer"
                log.warning(
                    "ai launch plot f%d: unparseable (stop=%s): %.200s",
                    f, getattr(resp, "stop_reason", None), text,
                )
            status = None
            accepted = None
            if data is None:
                status = err or "no answer"
                api_fails += 1
            elif not data.get("found"):
                status = f"model: not found ({data.get('note') or ''})"
            else:
                try:
                    px = float(data.get("x_pct"))
                    py = float(data.get("y_pct"))
                except (TypeError, ValueError):
                    px = py = -1.0
                if not (0.0 <= px <= 100.0 and 0.0 <= py <= 100.0):
                    status = f"gated: bad pct ({px:.0f},{py:.0f})"
                else:
                    nx = bx0 + px / 100.0 * (bx1 - bx0)
                    ny = by0 + py / 100.0 * (by1 - by0)
                    d_rest = ((nx - rx) ** 2 + (ny - ry) ** 2) ** 0.5
                    d_prev_rest = (
                        ((prev[0] - rx) ** 2 + (prev[1] - ry) ** 2) ** 0.5
                    )
                    if i == 0 and first_rect is not None:
                        # THE ZOOM SQUARE IS LOOKING FOR THE BALL AT
                        # REST, so the rest gates cannot apply to it:
                        # "still on the tee" is the correct answer
                        # here, and gating on it would throw away the
                        # one find this frame exists to make. Measured
                        # against WHAT, besides -- `rest_xy` is only
                        # the caller's seed for where to look when it
                        # does not know where the ball is.
                        #
                        # What is found becomes the rest, and every
                        # frame after this one is gated against it.
                        accepted = (nx, ny)
                        status = "found (the ball at address)"
                    elif d_rest < 1.2 * r:
                        status = "gated: still on the tee"
                    elif pts and d_rest <= d_prev_rest - 2 * r:
                        status = "gated: moving back toward the tee"
                    elif pts and ny > prev[1] + 3 * r:
                        status = "gated: dropping (club?)"
                    else:
                        accepted = (nx, ny)
                        status = "found"
            if accepted is not None:
                nx, ny = accepted
                if i == 0 and first_rect is not None:
                    # The anchor, not a point of the flight. It
                    # REPLACES the caller's seed, so every crop and
                    # every gate after this is measured from where the
                    # ball actually was.
                    rx, ry = nx, ny
                    out["rest"] = {"frame": f, "x": int(round(nx)),
                                   "y": int(round(ny))}
                elif pts:
                    vel = (nx - prev[0], ny - prev[1])
                elif out.get("rest") is not None:
                    # THE REST IS KNOWN AND IT IS EXACTLY ONE STEP
                    # BACK, so the step is the velocity. The damping
                    # below is for a caller-supplied rest, which may be
                    # several frames of travel away from the first
                    # find; halving a measured step would aim every
                    # later crop short.
                    vel = (nx - rx, ny - ry)
                else:
                    # First find: velocity from the rest, damped (the
                    # find may be 2+ frames of travel from rest).
                    vel = ((nx - rx) / 2.0, (ny - ry) / 2.0)
                prev = (nx, ny)
                misses = 0
                if not (i == 0 and first_rect is not None):
                    pts.append({
                        "frame": f, "x": int(round(nx)),
                        "y": int(round(ny)),
                    })
            else:
                misses += 1
                if vel is not None:
                    prev = (prev[0] + vel[0], prev[1] + vel[1])
            out["frame_log"].append({"frame": f, "status": status})
            # Tile for the debug strip = the crop actually searched.
            t2 = t
            if accepted is not None:
                cv2.circle(
                    t2, (int(accepted[0] - bx0), int(accepted[1] - by0)),
                    int(r * 1.2), (255, 0, 255), 2, cv2.LINE_AA,
                )
            cv2.rectangle(
                t2, (0, 0), (t2.shape[1] - 1, t2.shape[0] - 1),
                (0, 200, 0) if accepted is not None else (0, 0, 230), 3,
            )
            cv2.putText(
                t2, status[:38], (5, t2.shape[0] - 8),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3, cv2.LINE_AA,
            )
            cv2.putText(
                t2, status[:38], (5, t2.shape[0] - 8),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1,
                cv2.LINE_AA,
            )
            tiles.append((f, t2, status))

        out["points"] = pts
        out["n_found"] = len(pts)
        # HOW MANY FRAMES WERE THE FLIGHT'S TO FIND. With a zoom
        # square the first one is the ball at address, so "3 of 5"
        # against a ceiling of 4 reads as a worse result than it is.
        _n_flight = len(frames) - (1 if first_rect is not None else 0)
        if pts:
            out["reason"] = (
                f"AI plotted {len(pts)}/{_n_flight} launch frames"
                + (", and found the ball at address"
                   if out.get("rest") else "")
                + (f", every {_step} frames" if _step > 1 else "")
            )
        elif out.get("rest") is not None:
            out["reason"] = (
                "AI found the ball at address but saw it on none of the "
                f"{_n_flight} frames after it"
            )
        elif api_fails >= len(frames):
            out["reason"] = "api_failed on every launch frame"
            out["api_error"] = True
        else:
            out["reason"] = "AI saw no ball in the launch frames"

        if debug_dir is not None and tiles:
            try:
                TH = 340
                norm = []
                for _f, t2, _st in tiles:
                    sc = TH / float(t2.shape[0])
                    norm.append(cv2.resize(
                        t2, (max(1, int(round(t2.shape[1] * sc))), TH),
                        interpolation=cv2.INTER_AREA,
                    ))
                strip = cv2.hconcat(norm)
                bar = np.zeros((34, strip.shape[1], 3), np.uint8)
                cv2.putText(
                    bar,
                    (
                        f"AI launch plot [{use_model}] f{frames[0]}-"
                        f"{frames[-1]} - {out['reason']} (magenta=AI "
                        "pick, ring=previous position, box follows the "
                        "ball and widens on a miss)"
                    ),
                    (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    (255, 255, 255), 1, cv2.LINE_AA,
                )
                name = f"{debug_prefix}.jpg"
                cv2.imwrite(
                    str(Path(debug_dir) / name),
                    cv2.vconcat([bar, strip]),
                    [int(cv2.IMWRITE_JPEG_QUALITY), 88],
                )
                out["image"] = name
            except Exception as exc:  # noqa: BLE001
                log.warning("ai launch plot: debug strip failed: %s", exc)
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("plot_launch_frames_ai failed: %s", exc)
        out["reason"] = str(exc)
        return out


def track_launch_from_rest(
    input_path: Path,
    rest_xy: tuple[float, float],
    impact_frame: int,
    fps: float,
    debug_dir: Path | None = None,
    debug_prefix: str = "launchtrk",
    max_seconds: float = 4.0,
    seed_points: list | None = None,
) -> dict:
    """Adaptive launch tracker (operator-designed; pure pixels, no AI).

    Seeded at the PINNED rest ball + departure frame. The viewing
    square starts with the ball in its BOTTOM THIRD (centred left-
    right) — the ball is about to go UP. Each frame: find the moving
    ball-sized blob in the square (frame differencing);
      found  -> mark it, advance a frame, move the square along the
                ball's velocity, SHRINK back toward base size;
      missed -> advance a frame, keep extrapolating, WIDEN the square
                until it's found again.
    Stops after ~18 consecutive misses, the 4s cap, or the square
    leaving the frame. While ascending the ball rides the bottom third
    of the square; once descending, the top third (the square always
    looks ahead of the motion).

    Returns {available, points: [{frame,x,y}], n_found, boxes, image,
    reason}. When debug_dir is set, writes a film-strip of the moving
    square per frame (green border=found with the ball dotted,
    red=missed, box size labelled) — the work, visible. Never raises."""
    out = {
        "available": False, "points": [], "n_found": 0,
        "boxes": [], "image": None, "reason": None,
    }
    if not HAS_CV or not HAS_NP:
        out["reason"] = "opencv/numpy not installed"
        return out
    try:
        cap = cv2.VideoCapture(str(input_path))
        if not cap.isOpened():
            out["reason"] = "could not open video"
            return out
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(fps or 30.0)
        r = max(10, int(round(0.015 * h)))   # ball scale
        m0 = 8 * r                            # base box half-size
        f0 = int(impact_frame)
        f_end = f0 + int(round(float(max_seconds) * fps))
        rx, ry = float(rest_xy[0]), float(rest_xy[1])

        # Seeded continuation (the AI launch plot hands off here): start
        # right AFTER the last seed point with its position + velocity,
        # so the tracker CONTINUES the frame sequence instead of
        # re-covering the AI's frames — the debug strips read as one
        # AI→MOG2 chain.
        _seeds = sorted(
            (
                p for p in (seed_points or [])
                if p.get("frame") is not None
                and p.get("x") is not None and p.get("y") is not None
            ),
            key=lambda p: int(p["frame"]),
        )
        _start_prev = int(_seeds[-1]["frame"]) if _seeds else max(0, f0 - 1)

        cap.set(cv2.CAP_PROP_POS_FRAMES, _start_prev)
        ok, prev = cap.read()
        if not ok or prev is None:
            out["reason"] = "could not read pre-impact frame"
            cap.release()
            return out
        prev_g = cv2.cvtColor(prev, cv2.COLOR_BGR2GRAY)

        last_x, last_y, last_f = rx, ry, f0 - 1
        vx = vy = None
        _n_seeded = len(_seeds)
        if _seeds:
            last_x = float(_seeds[-1]["x"])
            last_y = float(_seeds[-1]["y"])
            last_f = int(_seeds[-1]["frame"])
            if len(_seeds) >= 2:
                _pa, _pb = _seeds[-2], _seeds[-1]
                _dfr = max(1, int(_pb["frame"]) - int(_pa["frame"]))
                vx = (float(_pb["x"]) - float(_pa["x"])) / _dfr
                vy = (float(_pb["y"]) - float(_pa["y"])) / _dfr
        recent_marks: list = [
            (int(p["frame"]), float(p["x"]), float(p["y"]))
            for p in _seeds[-4:]
        ]  # last few FOUND marks — the operator's
        # 'marks nearly on top of each other' apex signal is their NET
        # drift over the window (single-hop spacing is jitter-inflated
        # by diff-crescent centroids exactly when true motion is tiny)
        scale = 1.0
        consec_miss = 0
        ref_found_g = prev_g  # gray at the last FOUND frame (apex diffing)
        apex_anchor = None  # position where apex mode engaged — a real
        # hang stays near it; the lowering club glides hundreds of px
        tiles = []  # (frame, crop_bgr, found, fx, fy, bw, bh)
        # last_f+1 == f0 unseeded; continues after the AI points seeded.
        f = last_f + 1
        while f <= f_end:
            ok, cur = cap.read()
            if not ok or cur is None:
                out["reason"] = "end of video"
                break
            cur_g = cv2.cvtColor(cur, cv2.COLOR_BGR2GRAY)
            gap = f - last_f
            # APEX MODE (operator insight): when the found marks land
            # nearly on top of each other, the ball is topping out —
            # its per-frame motion approaches zero and plain frame
            # differencing goes blind. Hold the box tight on the last
            # position, diff against the LAST FOUND frame (slow drift
            # accumulates into a visible blob), drop the motion-per-
            # frame demands, and be extra patient before giving up.
            _vm_now = (
                (vx * vx + vy * vy) ** 0.5 if vx is not None else None
            )
            _net_pf = None
            if len(recent_marks) >= 3:
                _f0m, _x0m, _y0m = recent_marks[0]
                _f1m, _x1m, _y1m = recent_marks[-1]
                if _f1m > _f0m:
                    _net_pf = (
                        ((_x1m - _x0m) ** 2 + (_y1m - _y0m) ** 2) ** 0.5
                        / (_f1m - _f0m)
                    )
            # Threshold 6px/f: mark jitter (diff-crescent centroids)
            # inflates measured drift by ~2-3px on a genuinely slow
            # ball, so 4.0 left a dead zone where neither apex mode nor
            # normal-mode gates would accept the real ball.
            apex_mode = (
                (_net_pf is not None and _net_pf < 6.0)
                or (_vm_now is not None and _vm_now < 6.0)
            )
            if apex_mode:
                scale = 1.0  # never widen at apex — drift hunts sparkle
                if apex_anchor is None:
                    apex_anchor = (last_x, last_y)
            else:
                apex_anchor = None
            pred_x = last_x + (vx * gap if vx is not None else 0.0)
            pred_y = last_y + (vy * gap if vy is not None else 0.0)
            bw = bh = int(2 * m0 * scale)
            # Directional bias: the square looks AHEAD of the motion —
            # ball in the bottom third while ascending (or unknown),
            # top third once descending.
            if apex_mode:
                # Topping out: the ball is about to reverse — look both
                # ways (centred), not up.
                y0 = int(pred_y - bh / 2.0)
            elif vy is not None and vy > 2.0:
                y0 = int(pred_y - bh / 3.0)
            else:
                y0 = int(pred_y - 2.0 * bh / 3.0)
            x0 = int(pred_x - bw / 2.0)
            x0 = max(0, min(w - bw, x0)) if bw <= w else 0
            y0 = max(0, min(h - bh, y0)) if bh <= h else 0
            x1, y1 = min(w, x0 + bw), min(h, y0 + bh)
            if x1 - x0 < 3 * r or y1 - y0 < 3 * r:
                out["reason"] = "square left the frame"
                break
            crop_g = cur_g[y0:y1, x0:x1]
            _base_g = ref_found_g if apex_mode else prev_g
            diff = cv2.absdiff(crop_g, _base_g[y0:y1, x0:x1])
            _thr = 12 if apex_mode else 20  # faint apex/descent blob
            mask = (diff >= _thr).astype(np.uint8)
            mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
            n, lbl, stats_, cent = cv2.connectedComponentsWithStats(mask)
            _crop_mean = float(crop_g.mean())
            best = None
            for i in range(1, n):
                area = int(stats_[i, cv2.CC_STAT_AREA])
                if area < 3 or area > (3.5 * r) ** 2:
                    continue  # not ball-sized motion
                # SHAPE gate (operator's f484 catch): the club shaft
                # sweeps up through the ball's corridor right after
                # impact — its motion component is a long thin STREAK
                # (small area, huge extent) with the head at its tip.
                # A ball's diff blob can only be as long as its own
                # blur (speed x gap + diameter); anything longer is
                # club, not ball.
                _cw_ = int(stats_[i, cv2.CC_STAT_WIDTH])
                _ch_ = int(stats_[i, cv2.CC_STAT_HEIGHT])
                _dim_cap = 2 * r + 1.6 * max(
                    20.0, (_vm_now or 30.0) * gap,
                )
                if max(_cw_, _ch_) > _dim_cap:
                    continue
                cx_, cy_ = float(cent[i][0]) + x0, float(cent[i][1]) + y0
                # The vacated rest spot keeps firing as motion for ~10
                # frames (background ghost) — never the ball.
                if ((cx_ - rx) ** 2 + (cy_ - ry) ** 2) ** 0.5 < 1.5 * r:
                    continue
                # BALL-likeness during LOCK-ON only (first finds): the
                # ball must be a small BRIGHT blob, which rejects shirt
                # and arm motion near the golfer. Once the trajectory is
                # established the direction/step gates carry precision —
                # and against bright sky the ball is NOT brighter than
                # the crop average (real miss at f493: dark-trees crop
                # turned sky-white and the gate killed the visible ball,
                # then the widened box chained canopy sparkle instead).
                if len(out["points"]) + _n_seeded < 3 or apex_mode:
                    # Also required in APEX mode: diffing against the
                    # last-found frame lights up the VACATED old spot
                    # (dark background now) as well as the ball — the
                    # ball is the bright one.
                    _px = int(round(cx_ - x0)); _py = int(round(cy_ - y0))
                    _p5 = crop_g[
                        max(0, _py - 2):_py + 3, max(0, _px - 2):_px + 3,
                    ]
                    _margin = 8.0 if apex_mode else 15.0
                    if (
                        _p5.size == 0
                        or float(_p5.mean()) < _crop_mean + _margin
                    ):
                        continue
                if vx is None:
                    # FIRST find: the ball just launched — it must be
                    # ABOVE the rest spot and clearly displaced from it
                    # (an up-cone, like the rest-lock's seed).
                    if cy_ > ry - 2.0:
                        continue
                    if abs(cx_ - rx) > (ry - cy_) + 60.0:
                        continue
                elif apex_mode:
                    # Topping out: accept only a small drift near the
                    # last mark — no direction demand (it reverses
                    # here), no minimum step (there barely is one).
                    _sm = ((cx_ - last_x) ** 2
                           + (cy_ - last_y) ** 2) ** 0.5
                    if _sm > 45.0:
                        continue
                    # A real hang stays near where it topped out; the
                    # golfer lowering the club glides the ring hundreds
                    # of px down the shaft and body. Cap total apex
                    # drift — genuine descent accelerates, leaves apex
                    # mode, and continues under normal gates.
                    if apex_anchor is not None:
                        _ad = ((cx_ - apex_anchor[0]) ** 2
                               + (cy_ - apex_anchor[1]) ** 2) ** 0.5
                        if _ad > 140.0:
                            continue
                    # ISOLATED-DOT test: a flying ball is alone in the
                    # frame; a candidate on the shaft / body / shorts
                    # sits inside a larger bright structure.
                    _px2 = int(round(cx_ - x0)); _py2 = int(round(cy_ - y0))
                    _n0y = max(0, _py2 - 3 * r)
                    _n1y = min(crop_g.shape[0], _py2 + 3 * r)
                    _n0x = max(0, _px2 - 3 * r)
                    _n1x = min(crop_g.shape[1], _px2 + 3 * r)
                    _neigh = crop_g[_n0y:_n1y, _n0x:_n1x]
                    _pb = crop_g[
                        max(0, _py2 - 2):_py2 + 3,
                        max(0, _px2 - 2):_px2 + 3,
                    ]
                    if _neigh.size and _pb.size:
                        # Structure = nearby pixels about as bright as
                        # the candidate itself (mean-relative floors
                        # count background noise texture instead).
                        _thr_iso = float(_pb.mean()) - 15.0
                        _nb = int((_neigh >= _thr_iso).sum())
                        if _nb > max(150, int(1.2 * r * r)):
                            continue
                else:
                    # Aim by trajectory: the hop from the last plot
                    # point must roughly agree with the velocity (flight
                    # never u-turns), stay within a velocity-scaled
                    # accept radius of the prediction, AND make real
                    # progress (near-static canopy sparkle produces
                    # ball-sized flickers that sit still).
                    _sx, _sy = cx_ - last_x, cy_ - last_y
                    _sm = (_sx ** 2 + _sy ** 2) ** 0.5
                    _vm = (vx ** 2 + vy ** 2) ** 0.5
                    if _vm > 6.0 and _sm > 1.0:
                        if (_sx * vx + _sy * vy) < 0.2 * _sm * _vm:
                            continue
                    if _vm > 10.0 and _sm < 0.3 * _vm * gap:
                        continue  # anti-sparkle: fast flight only
                d = ((cx_ - pred_x) ** 2 + (cy_ - pred_y) ** 2) ** 0.5
                if vx is not None:
                    _vm = (vx ** 2 + vy ** 2) ** 0.5
                    if d > max(40.0, 2.2 * _vm * gap):
                        continue
                if best is None or d < best[0]:
                    best = (d, cx_, cy_, area)
            found = best is not None
            fx = fy = None
            if found:
                _, fx, fy, _a = best
                nvx = (fx - last_x) / max(1, gap)
                nvy = (fy - last_y) / max(1, gap)
                recent_marks.append((f, float(fx), float(fy)))
                if len(recent_marks) > 6:
                    recent_marks.pop(0)
                # First hop from rest can be huge (launch) — take it;
                # afterwards smooth so one noisy hit can't yank aim.
                if vx is None:
                    vx, vy = nvx, nvy
                else:
                    vx, vy = 0.5 * vx + 0.5 * nvx, 0.5 * vy + 0.5 * nvy
                last_x, last_y, last_f = fx, fy, f
                ref_found_g = cur_g
                out["points"].append({
                    "frame": int(f), "x": round(float(fx), 1),
                    "y": round(float(fy), 1),
                })
                scale = max(1.0, scale * 0.75)
                consec_miss = 0
            else:
                consec_miss += 1
                scale = min(3.0, scale * 1.35)
            out["boxes"].append({
                "frame": int(f), "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                "found": bool(found),
            })
            _crop_bgr = cur[y0:y1, x0:x1].copy()
            _heat_bgr = _crop_bgr.copy()
            _mm = mask > 0
            _heat_bgr[_mm] = (
                0.35 * _heat_bgr[_mm] + np.array([0, 0, 165])
            ).clip(0, 255).astype(np.uint8)
            tiles.append((f, _crop_bgr, _heat_bgr, found, fx, fy, x0, y0))
            _miss_limit = 48 if apex_mode else 18
            if consec_miss >= _miss_limit:
                out["reason"] = (
                    f"lost the ball ({consec_miss} straight misses)"
                )
                break
            prev_g = cur_g
            f += 1
        cap.release()
        out["available"] = True
        out["n_found"] = len(out["points"])
        if out["reason"] is None:
            out["reason"] = f"tracked to the {max_seconds:.0f}s cap"
        if out["n_found"] == 0:
            out["reason"] = "never re-found the ball after departure"

        if debug_dir is not None and tiles:
            try:
                sel = tiles[:150]  # EVERY frame (capped for sanity)
                TW = 130

                def _render_strip(use_heat: bool) -> "np.ndarray":
                    rendered = []
                    for (tf, crop_p, crop_h, found, fx, fy, bx0, by0) in sel:
                        crop = crop_h if use_heat else crop_p
                        ch, cw = crop.shape[:2]
                        z = TW / float(cw)
                        t = cv2.resize(crop, (TW, max(1, int(ch * z))))
                        col = (0, 200, 0) if found else (0, 0, 230)
                        cv2.rectangle(
                            t, (0, 0),
                            (t.shape[1] - 1, t.shape[0] - 1), col, 2,
                        )
                        if found and fx is not None:
                            cv2.circle(
                                t,
                                (int((fx - bx0) * z), int((fy - by0) * z)),
                                max(3, int(r * z)), (0, 255, 255), 1,
                                cv2.LINE_AA,
                            )
                        cv2.putText(
                            t, f"{tf}", (3, 13), cv2.FONT_HERSHEY_SIMPLEX,
                            0.38, (255, 255, 255), 1, cv2.LINE_AA,
                        )
                        cv2.putText(
                            t, f"{cw}px", (3, t.shape[0] - 4),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.34,
                            (200, 200, 200), 1, cv2.LINE_AA,
                        )
                        rendered.append(t)
                    mh = max(t.shape[0] for t in rendered)
                    rendered = [
                        cv2.copyMakeBorder(
                            t, 0, mh - t.shape[0], 0, 0,
                            cv2.BORDER_CONSTANT, value=(0, 0, 0),
                        )
                        for t in rendered
                    ]
                    per_row = 12
                    rows = []
                    for i in range(0, len(rendered), per_row):
                        row = rendered[i:i + per_row]
                        while len(row) < per_row:
                            row.append(np.zeros_like(rendered[0]))
                        rows.append(cv2.hconcat(row))
                    strip = cv2.vconcat(rows)
                    bar = np.zeros((34, strip.shape[1], 3), np.uint8)
                    cv2.putText(
                        bar,
                        (
                            f"launch tracker from rest "
                            f"({rx:.0f},{ry:.0f}) @ f{f0} - "
                            f"{out['n_found']} found, {out['reason']} | "
                            f"square moves with the ball; widens on miss, "
                            f"shrinks on find"
                            + (" | RED TINT = motion mask" if use_heat else "")
                        ),
                        (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                        (255, 255, 255), 1, cv2.LINE_AA,
                    )
                    return cv2.vconcat([bar, strip])

                name = f"{debug_prefix}.jpg"
                cv2.imwrite(
                    str(Path(debug_dir) / name), _render_strip(False),
                    [int(cv2.IMWRITE_JPEG_QUALITY), 86],
                )
                out["image"] = name
                # Heat variant — the SAME tiles with the frame-diff
                # motion mask tinted red (what the tracker actually
                # looked at), toggled from the debug UI.
                name_h = f"{debug_prefix}-heat.jpg"
                cv2.imwrite(
                    str(Path(debug_dir) / name_h), _render_strip(True),
                    [int(cv2.IMWRITE_JPEG_QUALITY), 86],
                )
                out["image_heat"] = name_h
            except Exception as exc:  # noqa: BLE001
                log.warning("launch tracker: debug strip failed: %s", exc)
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("track_launch_from_rest failed: %s", exc)
        out["reason"] = str(exc)
        return out


def find_resting_ball(
    input_path: Path,
    frame_idx: int,
    frame_w: int = 1024,
    model: str | None = None,
    crop_center: tuple[float, float] | None = None,
    crop_frac: float = 0.45,
    crop_rect: tuple[int, int, int, int] | None = None,
) -> dict:
    """Single-frame Claude vision call: is there a golf ball AT REST, and
    where? Returns {present, x, y, confidence, error} with x/y in NATIVE
    pixels. Never raises. This is the same 'Claude can see the ball'
    capability the tracer uses in flight, pointed at the resting ball.

    crop_center (native px, e.g. the golfer's hands from the pose detector)
    zooms the call in: only a crop_frac-sized box around that point is sent.
    On a wide tee shot the ball is ~4px in the downscaled full frame —
    routinely invisible to the model even when it's plainly in the picture.
    Cropping to the golfer makes the ball several times larger. Returned
    coords are mapped back to full-frame native pixels."""
    out = {
        "present": False, "x": None, "y": None, "confidence": None,
        "error": None, "crop_box": None,
    }
    if not HAS_CV:
        out["error"] = "opencv not installed"
        return out
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        out["error"] = "ANTHROPIC_API_KEY not set"
        return out
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        out["error"] = "could not open video"
        return out
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_idx))
        ok, raw = cap.read()
    finally:
        cap.release()
    if not ok or raw is None:
        out["error"] = f"could not read frame {frame_idx}"
        return out
    h, w = raw.shape[:2]
    crop_x0 = crop_y0 = 0
    if crop_rect is not None and w > 0 and h > 0:
        # Caller-supplied search box (x, y, w, h) in native pixels — used
        # when the caller knows the geometry better than a centred crop
        # can express it. The assumed-impact path builds this from the
        # pose: left edge at the hands, top just above them, bottom below
        # the feet, squared off. The hands are only a REFERENCE for where
        # to look; the ball is whatever we find inside the box.
        _rx = max(0, min(w - 8, int(crop_rect[0])))
        _ry = max(0, min(h - 8, int(crop_rect[1])))
        _rw = max(16, min(w - _rx, int(crop_rect[2])))
        _rh = max(16, min(h - _ry, int(crop_rect[3])))
        crop_x0, crop_y0 = _rx, _ry
        raw = raw[_ry:_ry + _rh, _rx:_rx + _rw]
        h, w = raw.shape[:2]
        out["crop_box"] = [crop_x0, crop_y0, w, h]
    elif crop_center is not None and w > 0 and h > 0:
        cw = max(64, int(round(w * crop_frac)))
        # Taller than wide: the ball can sit well below the hands
        # (address, backswing frames), so the box needs vertical reach.
        ch = max(64, int(round(h * min(1.0, crop_frac * 1.7))))
        cx = int(round(float(crop_center[0])))
        cy = int(round(float(crop_center[1])))
        crop_x0 = max(0, min(w - cw, cx - cw // 2))
        # The hands are ALWAYS above the ball — anchor the box so the
        # hint sits ~15% from its TOP, leaving ~85% of the height below
        # for the ground and the ball (covers hands-high backswing
        # frames). A wrist-CENTERED box spent half its pixels on trees
        # and clipped the ball at its bottom edge.
        crop_y0 = max(0, min(h - ch, cy - int(0.15 * ch)))
        raw = raw[crop_y0:crop_y0 + ch, crop_x0:crop_x0 + cw]
        h, w = raw.shape[:2]
        out["crop_box"] = [crop_x0, crop_y0, w, h]
    # Shadow / low-light lift BEFORE the resize so a gray shadowed ball
    # keeps its contrast against the ground.
    raw = _enhance_for_vision(raw)
    # Downscale big frames — but also UPSCALE small crops (distant/high
    # camera): the ball goes from a ~5px smudge to a ~12px disc and the
    # API spends more vision tiles on it. Capped so we never blow a tiny
    # crop into mush.
    if w > frame_w:
        scale = frame_w / float(w)
    elif w and w < frame_w:
        scale = min(frame_w / float(w), 2.5)
    else:
        scale = 1.0
    if scale != 1.0:
        raw = cv2.resize(
            raw, (int(w * scale), int(h * scale)),
            interpolation=cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC,
        )
    ok, buf = cv2.imencode(".jpg", raw, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    if not ok:
        out["error"] = "jpeg encode failed"
        return out
    client = _anthropic_client()
    try:
        resp = client.messages.create(
            model=_resolve_frame_picker_model(model),
            max_tokens=150,
            system=[{
                "type": "text",
                "text": _FIND_RESTING_BALL_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": [
                {"type": "text", "text": f"Frame {frame_idx}. JSON only."},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(bytes(buf)).decode("ascii"),
                }},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"api_failed: {exc}"
        return out
    text = "".join(
        c.text for c in resp.content if getattr(c, "type", None) == "text"
    )
    data = _extract_json(text) or {}
    out["present"] = bool(data.get("present"))
    out["confidence"] = data.get("confidence")
    if out["present"] and data.get("x") is not None and data.get("y") is not None:
        try:
            out["x"] = int(round(float(data["x"]) / scale)) + crop_x0
            out["y"] = int(round(float(data["y"]) / scale)) + crop_y0
        except (TypeError, ValueError):
            pass
    return out


def _white_blob_at(input_path: Path, frame_idx: int, x: int, y: int) -> bool | None:
    """Cheap pixel check: does the marked point actually look like a golf
    ball — a small cluster of notably-bright pixels near (x, y)? Guards the
    practice-swing verdict against the vision call latching onto a tee
    marker / leaf / shadow: a misdetected static object would otherwise sit
    "unmoved" across the swing and wrongly classify a real shot as practice.
    Returns True/False, or None when the frame can't be read (no opinion)."""
    try:
        cap = cv2.VideoCapture(str(input_path))
        try:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(max(0, frame_idx)))
            ok, frame = cap.read()
        finally:
            cap.release()
        if not ok or frame is None:
            return None
        h, w = frame.shape[:2]
        r = max(12, int(0.015 * ((w * w + h * h) ** 0.5)))
        x0, x1 = max(0, int(x) - r), min(w, int(x) + r + 1)
        y0, y1 = max(0, int(y) - r), min(h, int(y) + r + 1)
        if x1 - x0 < 6 or y1 - y0 < 6:
            return None
        gray = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        if not HAS_NP:
            return None
        mean = float(gray.mean())
        # "Bright" relative to the local patch — works in shade and sun.
        thr = max(mean + 25.0, float(np.percentile(gray, 92)))
        mask = gray >= thr
        n_bright = int(mask.sum())
        area = gray.shape[0] * gray.shape[1]
        # A ball is a SMALL bright cluster: some bright pixels, but only a
        # small fraction of the patch. A white shoe / sock / marker fills
        # far more of it (false positive: part of a white shoe was marked
        # as the ball while the golfer walked).
        if n_bright < 4 or n_bright > 0.22 * area:
            return False
        ys, xs = np.nonzero(mask)
        cy, cx = float(ys.mean()), float(xs.mean())
        # Cluster centred reasonably near the marked point.
        return (
            abs(cx - (gray.shape[1] / 2.0)) <= r * 0.8
            and abs(cy - (gray.shape[0] / 2.0)) <= r * 0.8
        )
    except Exception:  # noqa: BLE001
        return None


_JUDGE_SWING_HEAT_PROMPT = (
    "You are looking at a MOTION-HEAT visualization from a fixed golf "
    "camera: one video frame with accumulated motion overlaid in color "
    "(blue/cyan = pixels that moved only briefly, green/yellow/orange/red "
    "= progressively more constant motion). Still objects and people who "
    "did not move keep their ordinary colors and carry NO heat.\n"
    "The camera stands BEHIND the hitting area and looks down the hole, "
    "so a swing is seen from behind or at a slight angle - not side-on.\n"
    "Question: does this show a GOLFER SWINGING A GOLF CLUB during this "
    "window?\n"
    "WHAT A SWING LOOKS LIKE FROM THIS ANGLE:\n"
    "- a COMPACT, BRIGHT figure (orange/red) that stays in one spot - the "
    "body turning in place, not travelling across the ground;\n"
    "- and rising from it, a THIN COOLER EXTENSION in blue/cyan/green: "
    "the club. Seen down the line it is usually a NARROW VERTICAL PLUME "
    "or blade above and beside the head, NOT a wide sweeping fan - the "
    "arc points away from the camera and is foreshortened into a sliver. "
    "It may be only a few pixels wide and taller than the golfer.\n"
    "- sometimes a dotted trail of brief blue motion leaving the scene "
    "(the ball). Its absence means nothing: the ball is often invisible "
    "against sky.\n"
    # REMOVED, 7 Nov: "A bright compact figure with a thin plume above
    # it IS a swing, even with no fan shape anywhere in the picture."
    #
    # It went in to stop the judge insisting on a fan -- down the line
    # the club arc is foreshortened into a sliver and demanding a fan
    # was costing real swings. It overshot into a sufficiency claim,
    # and a sufficiency claim about a blob with an edge is a very low
    # bar. It is the line that passed the 150x199 near-square orange
    # mass on 5 Nov, described back to us as "a compact hot figure
    # with a cooler plume extending upward consistent with a club
    # arc" -- a fair reading of the picture against this sentence.
    #
    # The bullets above still describe the plume and still say the
    # fan is not required, so the thing it was added for survives;
    # what goes is the instruction to treat the plume as proof.
    # THE PLUME IS REQUIRED. Note what this is NOT: the line removed
    # above said a plume was SUFFICIENT ("a figure with a plume IS a
    # swing"), which let any blob with an edge through. This says it
    # is NECESSARY, which is the operator's own rule after looking at
    # a day of them: "it doesn't have the club plume above the
    # golfer's head. that is key."
    #
    # WATCH THIS ONE. Clip 1735 is a swing they confirmed, and its
    # heat is a fan spreading SIDEWAYS from the body rather than an
    # obvious spike above the head. If this wording starts refusing
    # real swings that is where it will show first.
    "THE CLUB HAS TO SHOW ABOVE THE HEAD. The one reliable mark of a "
    "swing from this angle is a thin cooler extension rising ABOVE the "
    "top of the golfer's head - the club at the top of the backswing or "
    "coming through. Heat that stays at or below shoulder height, or "
    "spreads sideways from the body without rising above the head, is "
    "NOT a swing: that is a waggle, a practice stroke, a bag being "
    "lifted, or somebody turning round. Answer false when nothing "
    "rises above the head.\n"
    # MAKE IT COMMIT. The judge kept reporting "a cooler plume
    # extending upward consistent with a club arc" about pictures
    # whose heat stops at waist height -- an impression of the right
    # shape rather than something it had located. Being made to name
    # the height is harder to do vaguely, and it makes the `reason`
    # auditable: the operator can look at the picture and see
    # immediately whether the sentence is true of it.
    "SAY WHERE THE HIGHEST HEAT IS, and do not report a club above the "
    "head unless you can actually trace a narrow extension that is "
    "clearly HIGHER than the top of the figure. A fan or smear beside "
    "the body is not above the head however far it spreads. In "
    "`reason`, name the height of the highest heat relative to the "
    "golfer - 'above the head', 'at shoulder height' or 'at waist "
    "height' - and answer FALSE for the last two.\n"
    "Answer false for: a person WALKING (a smeared blob strung out along "
    "the direction of travel, with no vertical extension above it), "
    "someone bending to tee up or pick up a ball (heat low down, nothing "
    "above head height), foliage or tree shimmer (scattered speckle, no "
    "figure), or an empty scene. Other people standing around carrying no "
    "heat are irrelevant - judge the figure that IS hot.\n"
    'Reply with JSON only:\n{"is_swing": true|false, '
    '"confidence": "high"|"medium"|"low", "reason": "<one short sentence>"}'
)


_TRACE_BALL_PATH_PROMPT = (
    "You are looking at a MOTION-HEAT visualization from a fixed golf tee "
    "camera: one video frame with accumulated motion overlaid in color "
    "(blue = pixels that moved only BRIEFLY, green/yellow/orange/red = "
    "progressively more constant motion).\n"
    "A struck golf ball leaves a very distinctive mark on this map: a "
    "line of small BLUE dots or dashes, evenly spaced, running away from "
    "the golfer and off the edge of the frame. It is blue because the "
    "ball touches each pixel for only one or two frames. The dots are "
    "spaced widest near the golfer and get CLOSER TOGETHER further along "
    "the path as the ball slows and the perspective compresses.\n"
    "TRACE THAT TRAIL. Give an ordered list of points along it, starting "
    "nearest the golfer and ending where it leaves the frame or fades "
    "out. 5-12 points is plenty.\n"
    "Do NOT trace: the fan of thin streaks sweeping around the golfer "
    "(that is the club shaft), the warm blob of the golfer's body, "
    "foliage shimmer at the tops of trees (scattered, not a line), or "
    "anything that does not read as an evenly-spaced line of dots.\n"
    "If there is no such trail, say found=false rather than guessing.\n"
    "Reply with JSON only:\n"
    '{"found": true|false, "points": [{"x_pct": number, "y_pct": number}], '
    '"confidence": "high"|"medium"|"low", "note": "<one short sentence>"}\n'
    "x_pct/y_pct are percentages (0-100) of THIS image's width/height."
)


def trace_ball_path_ai(image_path, model: str | None = None) -> dict:
    """Ask the vision model to TRACE the ball's dotted trail on a motion-
    heat composite.

    The same judge that recognises a swing can also point at the ball's
    path, and on this map the trail is the most legible thing in the
    picture — an evenly-spaced line of blue dots leaving the frame, which
    no pixel chain has to be assembled to see. It gives an independent
    read on where the flight went, useful both as a corridor for the dot
    chain and as a check on it.

    Returns {available, found, points_pct, confidence, note, error} with
    points as percentages; the caller maps them onto its own frame.
    Never raises."""
    out = {
        "available": False, "found": None, "points_pct": [],
        "confidence": None, "note": None, "error": None,
    }
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        out["error"] = "ANTHROPIC_API_KEY not set"
        return out
    try:
        data = Path(image_path).read_bytes()
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"could not read image: {exc}"
        return out
    try:
        client = _anthropic_client()
        resp = client.messages.create(
            model=_resolve_frame_picker_model(model),
            max_tokens=700,
            system=[{
                "type": "text",
                "text": _TRACE_BALL_PATH_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": [
                {"type": "text", "text": "JSON only."},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(data).decode("ascii"),
                }},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"api_failed: {exc}"
        return out
    text = "".join(
        c.text for c in resp.content if getattr(c, "type", None) == "text"
    )
    parsed = _extract_json(text) or {}
    out["available"] = True
    out["found"] = bool(parsed.get("found"))
    out["confidence"] = parsed.get("confidence")
    out["note"] = parsed.get("note")
    pts = []
    for p in (parsed.get("points") or []):
        try:
            xp, yp = float(p["x_pct"]), float(p["y_pct"])
        except (TypeError, ValueError, KeyError):
            continue
        if 0.0 <= xp <= 100.0 and 0.0 <= yp <= 100.0:
            pts.append({"x_pct": xp, "y_pct": yp})
    out["points_pct"] = pts
    if out["found"] and not pts:
        out["found"] = False
        out["note"] = (out["note"] or "") + " (claimed a trail but gave no usable points)"
    return out


_JUDGE_SWING_FRAMES_PROMPT = (
    "You are judging whether a golfer SWUNG A CLUB, from a fixed "
    "course camera that stands BEHIND the hitting area and looks down "
    "the hole.\n"
    "You get two pictures.\n"
    "PICTURE 1 is SIX ORDINARY VIDEO FRAMES in a 3x2 grid, read left "
    "to right then top to bottom, labelled with their frame number and "
    "their time relative to the suspected impact: about -1.20s "
    "(address), -0.60s, -0.20s (late backswing), 0.00s (the strike), "
    "+0.20s and +0.60s (follow-through and finish). They are cropped "
    "around the golfer standing in the tee zone, so the candidate "
    "fills the tile.\n"
    "PICTURE 2 is a MOTION-HEAT map of the same moment: one frame with "
    "accumulated motion overlaid in color (blue/cyan = moved briefly, "
    "green/yellow/orange/red = moved through more of the window). It "
    "tells you WHERE the motion was. It does not tell you what the "
    "thing is -- that is what the frames are for.\n"
    "Question: do these show a GOLFER SWINGING A GOLF CLUB?\n"
    "DECIDE FROM THE FRAMES FIRST. Look for an actual person holding a "
    "club, and for the club to TRAVEL A LONG WAY between the tiles.\n"
    "A WAGGLE IS NOT A SWING, and this is the mistake to avoid. A "
    "golfer standing over the ball moving the clubhead a few inches - "
    "waggling, pressing forward, re-gripping, shuffling their feet - "
    "changes position between tiles and is NOT a swing. So does "
    "someone leaning on a club. For a real swing the club goes UP to "
    "around shoulder height or beyond in at least one tile and DOWN "
    "through the ball in another: across the frames the club "
    "should sweep through most of a circle, not jiggle.\n"
    "If every tile shows the clubhead at or near the ball, answer "
    "false however confident the heat map looks.\n"
    "Use the heat map only to locate the motion and to confirm it was "
    "sustained rather than a flicker.\n"
    "Answer FALSE when: you cannot make out a person at all; you can "
    "see a person but no club and no posture change; the moving thing "
    "is a cart, a mower, a bag or a camera/exposure shift rather than "
    "a human figure; someone is walking, bending to tee up, or "
    "retrieving a ball; or the motion is foliage.\n"
    "A HEAT BLOB IS NOT EVIDENCE OF A GOLFER. If the frames do not "
    "show a person with a club, answer false whatever shape the heat "
    "map makes.\n"
    "Say in `reason` what you actually saw in the FRAMES.\n"
    # ── AND WHICH WAY ROUND THEY STAND ──────────────────────────────
    #
    # A SEPARATE QUESTION, ASKED LAST, AND IT MUST NOT MOVE THE FIRST
    # ONE. The swing verdict above is tuned and A/B-tested against
    # real clips; this rides along on a call that is being made
    # anyway, so it is close to free, but a model that starts
    # reasoning about stance before it answers `is_swing` is a
    # different judge from the one that was measured.
    #
    # `handed` IS NOT PART OF THE VERDICT. Nothing downstream may
    # refuse a swing because the handedness was unclear -- "unknown"
    # is a first-class answer and the common one when the golfer is
    # side-on or small in frame.
    "SEPARATELY, and only after you have decided `is_swing`: which "
    "way round does the golfer stand? A RIGHT-handed golfer swings "
    "with the club travelling right-to-left from this camera's view "
    "and finishes with their chest turned to the LEFT of where they "
    "started; a LEFT-handed golfer is the mirror of that. Use the "
    "address tile and the finish tile. Answer \"unknown\" freely -- a "
    "guess is worse than nothing here, and this never changes "
    "`is_swing`.\n"
    # ── AND WHETHER A BALL IS THERE AT ALL ──────────────────────────
    #
    # NOT TO LOCATE IT -- to contradict us. The ball check is OpenCV
    # and knows nothing about this call; it reports "no ball
    # identified" while this model writes "golfer at address" in the
    # same panel, and nothing joins those two sentences up. One word
    # here does: if the model can see a ball on the grass and the
    # detector cannot, that is a measurement about the DETECTOR.
    #
    # Deliberately not asked for coordinates. A vision model's pixel
    # positions are not reliable enough to narrow a search to a box,
    # and a confidently wrong box turns "could not find it" into
    # "definitely not there". The box comes from the stance; this
    # says whether to believe a null result.
    "ALSO SEPARATELY: look at the ADDRESS TILE ONLY -- the FIRST "
    "tile, top-left, labelled about -1.20s. Can you see the golf ball "
    "sitting on the grass? It is small and pale, on the ground near "
    "the golfer's feet, on the target side of their stance.\n"
    # ── WHERE, IN THE ONE FRAME OF REFERENCE A MODEL CAN HOLD ───────
    #
    # FRACTIONS OF THAT TILE, not pixels of anything. The tile is a
    # crop of the frame at whatever scale fitted the grid, so pixel
    # coordinates would be in a space that exists nowhere else and
    # would have to be guessed at twice. A fraction is scale-free: the
    # caller maps it back through the crop rectangle it already has.
    #
    # ONE TILE, NAMED, because the picture is a 3x2 grid and "where is
    # the ball" over the whole grid is a different and harder
    # question -- the ball is gone from four of the six tiles.
    "If you can see it, give `ball_xy` as [x, y] FRACTIONS of that "
    "tile: [0, 0] is its top-left corner and [1, 1] its bottom-right. "
    "Be as precise as you can. If you cannot see a ball, or are not "
    "sure which pale speck is the ball, give null -- a guess here is "
    "worse than nothing, because it will be searched and believed. "
    "None of this may change `is_swing`.\n"
    'Reply with JSON only:\n{"is_swing": true|false, '
    '"confidence": "high"|"medium"|"low", "reason": "<one short '
    'sentence>", "handed": "right"|"left"|"unknown", '
    '"ball_seen": true|false|"unknown", '
    '"ball_xy": [<x>, <y>]|null}'
)


# ---- the "audio 2" judge -------------------------------------------

# THE OPERATOR'S OWN INSTRUCTION, 8 Nov, kept verbatim. It is a
# different question from _JUDGE_SWING_FRAMES_PROMPT, not a revision
# of it: four classes instead of a boolean, a 0-100 confidence, and
# the audio measurements handed over as evidence rather than used to
# weigh the answer afterwards. Both live here so the two processes can
# be run over the same clip and compared, which is the whole point of
# audio 2 being a separate entry in the dropdown.
#
# NOT EDITED. Where it differs from house style -- the all-caps
# shouting elsewhere in this file, the explicit "answer FALSE" rules
# -- that is deliberate: it is the operator's wording, and rewording
# it would make a comparison between the two processes a comparison
# between two of my paraphrases.
_JUDGE_SWING_AUDIO2_PROMPT = (
    "You are the GolfReelz golf swing verification system.\n"
    "Your task is to determine whether the provided images show a REAL "
    "golf swing occurring at approximately the time of the detected "
    "audio impact.\n"
    "You will receive:\n"
    "\n"
    "* One MOG2 motion heatmap.\n"
    "* Six chronological video frames captured around the audio peak.\n"
    "* The time offset of each frame relative to the audio peak.\n"
    "* The audio peak's signal-to-noise ratio and attack duration.\n"
    "\n"
    "Evaluation rules:\n"
    "\n"
    "1. Identify a golfer within the designated tee-box region.\n"
    "2. Look for visual evidence of a golf swing, including backswing, "
    "downswing, impact position, or follow-through.\n"
    "3. Compare the chronological frames to determine whether the "
    "golfer's position changes consistently with a swing.\n"
    "4. Determine whether the motion is temporally consistent with the "
    "detected audio impact.\n"
    "5. Use the MOG2 heatmap only as supporting evidence. Do not infer "
    "a swing solely from colorful motion patterns.\n"
    "6. Do not assume that a golfer holding a club is swinging.\n"
    "7. Do not claim to see a club or ball unless it is actually "
    "distinguishable.\n"
    "8. Do not invent intermediate movements that are not visible in "
    "the supplied frames.\n"
    "9. If the golfer is too small, obscured, or the frames are "
    "inconclusive, return UNCERTAIN rather than guessing.\n"
    "\n"
    "Classification:\n"
    "\n"
    "* CONFIRMED_SWING: Clear visual evidence of a golf swing aligned "
    "with the audio event.\n"
    "* PROBABLE_SWING: Visual evidence strongly suggests a swing, but "
    "the sequence is incomplete.\n"
    "* NOT_SWING: No convincing evidence of a golf swing, or the motion "
    "clearly represents another activity.\n"
    "* UNCERTAIN: Insufficient visual information to make a reliable "
    "determination.\n"
    "\n"
    "A complete backswing, downswing and follow-through do not all "
    "need to be visible. Golf swings happen rapidly, and sampled "
    "frames may miss individual phases. Look for meaningful changes "
    "in the golfer's hands, arms, club position, body rotation or "
    "posture between frames. Use the MOG2 motion pattern as "
    "supporting evidence. A cyan plume rising above the head is the "
    "biggest indicator of a real golf swing. The plume just above the "
    "head with a dotted ball trail arcing into the sky is almost "
    "assuredly a swing. If the audio has a sharp impact signature "
    "and the visual evidence is consistent with a swing, classify as "
    "PROBABLE_SWING even when individual phases are not clearly "
    "captured.\n"
    "\n"
    "OCCLUSION HANDLING\n"
    "Multiple golfers may be visible, and a playing partner may "
    "partially block the golfer hitting the ball.\n"
    "\n"
    "* Identify all visible people in the tee area.\n"
    "* Determine which person is most likely performing the swing.\n"
    "* Do not assume the most visible or closest person is the golfer "
    "hitting.\n"
    "* Evaluate changes in the hands, arms, club, torso and posture of "
    "the swinging golfer, even if partially obscured.\n"
    "* Do not classify NOT_SWING solely because a playing partner "
    "blocks portions of the swing.\n"
    "* A complete swing does not need to be visible in every frame.\n"
    "* When a strong audio impact coincides with visible motion "
    "consistent with a swing, partial occlusion should not "
    "automatically prevent a PROBABLE_SWING classification.\n"
    "* If the golfer is too obscured to establish meaningful motion, "
    "return UNCERTAIN rather than NOT_SWING.\n"
    "\n"
    "Return structured JSON containing:\n"
    "\n"
    "* classification\n"
    "* golfer_visible\n"
    "* swing_motion_visible\n"
    "* impact_alignment\n"
    "* confidence (0-100)\n"
    "* explanation (maximum 40 words)\n"
    "\n"
    "Base your confidence on visual evidence, not merely the strength "
    "of the audio trigger.\n"
)

# HOW THE FOUR CLASSES BECOME THE BOOLEAN the rest of the pipeline
# runs on. UNCERTAIN is None and not False, which is the same rule
# every other judge here follows: "could not tell" has always meant
# upload, because a verification that cannot be had must never cost a
# swing.
AUDIO2_CLASSES = {
    "CONFIRMED_SWING": True,
    "PROBABLE_SWING": True,
    "NOT_SWING": False,
    "UNCERTAIN": None,
}


def judge_swing_audio2(frames_path, image_path, *, ratio=None,
                       attack_ms=None, offsets=None, frames=None,
                       ball_left=None, model: str | None = None) -> dict:
    """The audio-2 judge: five frames, the heat map, and the numbers.

    Returns the usual {is_swing, confidence, reason} so the page and
    the gates keep working, PLUS the structured fields the operator's
    prompt asks for: classification, golfer_visible,
    swing_motion_visible, impact_alignment, confidence_pct.

    `confidence` is mapped to the high/medium/low band the rest of the
    codebase speaks, but note that NOTHING downstream weighs it for
    audio 2 -- see the caller. The band is for display.

    Never raises.
    """
    out = {"available": False, "is_swing": None, "confidence": None,
           "reason": None, "saw": "audio2: heat + 5 frames",
           "classification": None, "golfer_visible": None,
           "swing_motion_visible": None, "impact_alignment": None,
           "confidence_pct": None}
    if not frames_path or not Path(frames_path).exists():
        out["reason"] = "audio 2 needs the five frames and none were built"
        return out
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        out["reason"] = "ANTHROPIC_API_KEY not set"
        return out
    try:
        fdata = Path(frames_path).read_bytes()
        hdata = Path(image_path).read_bytes()
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"could not read images: {exc}"
        return out
    # THE MEASUREMENTS THE PROMPT PROMISES. It tells the model it will
    # receive the frame offsets and the audio numbers, so they have to
    # actually arrive -- a prompt that lists evidence it is not given
    # invites the model to imagine it.
    _offs = list(offsets or (-1.20, -0.60, -0.20, 0.0, 0.20, 0.60))
    # SAY HOW MANY THERE ARE rather than hardcoding "six": a clip that
    # starts less than 1.2s before the peak has no address frame, and
    # telling the model to look for one that is not there is how a
    # judge comes to describe a picture it was never sent.
    # NUMBERED BY THEIR FRAME IN THE CLIP, and the same numbers are
    # drawn on the tiles. Saying "frame 1840" only helps if the model
    # and whoever reads its answer agree which tile that is; both read
    # it off the picture. Falls back to the position in the strip when
    # the caller has no frame numbers to give.
    _fr = list(frames or [])
    _lab = [("frame %d" % _fr[_i]) if _i < len(_fr) else ("frame %d" % (_i + 1))
            for _i in range(len(_offs))]
    _facts = ["The %d frames are in reading order, left to right and "
              "top to bottom. Each tile is labelled with its frame "
              "number in the clip and its offset from the audio peak: "
              % len(_offs)
              + ", ".join("%s at %+.2fs" % (_lab[_i], _o)
                          for _i, _o in enumerate(_offs)) + "."]
    _facts.append("Audio signal-to-noise ratio: %s."
                  % ("x%.1f" % float(ratio) if ratio else "not measured"))
    _facts.append("Audio attack duration: %s."
                  % ("%.1f ms" % float(attack_ms) if attack_ms
                     else "not measured"))
    # THE BALL, WHEN IT COULD BE READ AT ALL. Measured, not guessed:
    # a small round bright thing on the turf, off every detected
    # body, holding the same spot across the frames before the
    # strike. None means it could not be identified clearly, and the
    # model is told nothing rather than told "no ball" -- an
    # obstructed ball must not read as an absent one.
    if ball_left is True:
        _facts.append(
            "A golf ball was clearly identified on the ground before the "
            "strike, in the same spot across the early frames, and is "
            "absent from every frame after it. A ball does not leave a "
            "tee by itself.")
    elif ball_left is False:
        _facts.append(
            "A golf ball was clearly identified on the ground before the "
            "strike and is STILL THERE in the frames after it. That does "
            "not by itself rule out a swing -- the strike can fall later "
            "than the audio peak -- but nothing was hit away in these "
            "frames.")
    try:
        client = _anthropic_client()
        resp = client.messages.create(
            model=_resolve_frame_picker_model(model),
            max_tokens=400,
            system=[{
                "type": "text",
                "text": _JUDGE_SWING_AUDIO2_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": [
                {"type": "text", "text": "The MOG2 motion heatmap:"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(hdata).decode("ascii"),
                }},
                {"type": "text",
                 "text": "The five chronological video frames:"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(fdata).decode("ascii"),
                }},
                {"type": "text", "text": "\n".join(_facts)},
                {"type": "text", "text": "JSON only."},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"api_failed: {exc}"
        return out
    text = "".join(
        c.text for c in resp.content if getattr(c, "type", None) == "text"
    )
    parsed = _extract_json(text) or {}
    out["available"] = True
    _cls = str(parsed.get("classification") or "").strip().upper()
    out["classification"] = _cls or None
    out["is_swing"] = AUDIO2_CLASSES.get(_cls)
    for _k in ("golfer_visible", "swing_motion_visible",
               "impact_alignment"):
        out[_k] = parsed.get(_k)
    try:
        out["confidence_pct"] = max(0, min(100, int(parsed["confidence"])))
    except Exception:  # noqa: BLE001
        out["confidence_pct"] = None
    _p = out["confidence_pct"]
    out["confidence"] = (None if _p is None else
                         "high" if _p >= 80 else
                         "medium" if _p >= 50 else "low")
    out["reason"] = parsed.get("explanation") or parsed.get("reason")
    return out


_BALL_BOX_PROMPT = (
    "These are SIX ZOOMED CROPS of one small patch of grass beside a "
    "golfer on a tee, in time order, labelled with their time "
    "relative to the strike: about -1.20s, -0.60s, -0.20s, 0.00s "
    "(the strike), +0.20s and +0.60s. The crop is only a few dozen "
    "pixels across in the original video, so it is blown up about "
    "ten times and will look blocky. That is expected.\n"
    "A golf ball teed on this grass is a SMALL PALE ROUND SPECK, a "
    "few blocks across at this zoom. It does not move at all in the "
    "frames before the strike, and after the strike it is GONE.\n"
    "THE MOST RELIABLE SIGN IS THAT IT VANISHES. Compare the early "
    "tiles with the late ones: something pale that sits in exactly "
    "the same place in the first tiles and is absent from the last "
    "ones is the ball. Something pale in every tile is not -- that "
    "is a daisy, a pitch mark, a tee marker or a bright blade.\n"
    "Answer in FRACTIONS of one tile: [0, 0] is a tile's top-left "
    "corner and [1, 1] its bottom-right. All the tiles show the same "
    "patch, so one position describes the ball in all of them.\n"
    "If you cannot see anything that sits still and then vanishes, "
    "say seen=false and give null. A guess is worse than nothing "
    "here: it will be searched and believed.\n"
    'Reply with JSON only:\n{"seen": true|false, "xy": [<x>, <y>]|null, '
    '"gone_after": true|false, "confidence": "high"|"medium"|"low", '
    '"reason": "<one short sentence>"}'
)


def ball_in_box(strip_path, model: str | None = None) -> dict:
    """Where is the ball, asked of a picture that is only the box.

    A SECOND, NARROWER QUESTION, AND A SECOND PICTURE. The swing judge
    is shown crops around the GOLFER, which is right for a question
    about a body and a club and hopeless for one about a three-pixel
    ball: asked where the ball was, it answered with a point on the
    golfer's legs, above the trigger zone entirely. That is a fair
    reading of a picture in which the ball cannot be seen.

    Here the whole image is the strip of grass a teed ball can be in,
    at roughly ten times the scale, and the question leans on the one
    cue that survives blockiness -- a pale speck that does not move
    and then is not there.

    Returns {available, seen, xy, gone_after, confidence, reason}.
    `xy` is a fraction of ONE TILE, which the caller maps back through
    the box it cut. Never raises.
    """
    out = {"available": False, "seen": None, "xy": None,
           "gone_after": None, "confidence": None, "reason": None}
    if not strip_path or not Path(strip_path).exists():
        out["reason"] = "no box strip to look at"
        return out
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        out["reason"] = "ANTHROPIC_API_KEY not set"
        return out
    try:
        data = Path(strip_path).read_bytes()
        client = _anthropic_client()
        resp = client.messages.create(
            model=_resolve_frame_picker_model(model),
            max_tokens=220,
            system=[{
                "type": "text",
                "text": _BALL_BOX_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(data).decode("ascii"),
                }},
                {"type": "text", "text": "JSON only."},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"api_failed: {exc}"
        return out
    text = "".join(
        c.text for c in resp.content if getattr(c, "type", None) == "text"
    )
    parsed = _extract_json(text) or {}
    out["available"] = True
    if isinstance(parsed.get("seen"), bool):
        out["seen"] = parsed["seen"]
    if isinstance(parsed.get("gone_after"), bool):
        out["gone_after"] = parsed["gone_after"]
    out["confidence"] = parsed.get("confidence")
    out["reason"] = parsed.get("reason")
    # FRACTIONS, AND ONLY IF THEY ARE FRACTIONS. Same validation as
    # the swing judge's: a model answering pixels is answering a
    # different question and must not steer a search.
    _xy = parsed.get("xy")
    if isinstance(_xy, (list, tuple)) and len(_xy) == 2:
        try:
            _x, _y = float(_xy[0]), float(_xy[1])
            if 0.0 <= _x <= 1.0 and 0.0 <= _y <= 1.0:
                out["xy"] = [round(_x, 4), round(_y, 4)]
        except (TypeError, ValueError):
            pass
    return out


def judge_swing_with_frames(frames_path, image_path,
                            model: str | None = None) -> dict:
    """The swing judge, shown real frames as well as the heat map.

    WHY A SECOND FUNCTION rather than a flag on the first. The two
    take different pictures and ask different questions, and the
    rig, Test Cut and pi-agent/judge_bench.py all have to be able to
    run BOTH over the same clip and compare. Folding them together would
    make "which one answered" a thing you had to reconstruct from the
    arguments.

    Falls back to the heat-only judge when no strip could be built, so
    a caller never loses a verdict for want of frames.

    Returns the same dict as judge_swing_heat_image, plus `saw` naming
    which prompt answered. Never raises.
    """
    out = {"available": False, "is_swing": None, "confidence": None,
           "reason": None, "saw": "frames+heat"}
    if not frames_path or not Path(frames_path).exists():
        _o = judge_swing_heat_image(image_path, model=model)
        _o["saw"] = "heat only (no strip)"
        return _o
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        out["reason"] = "ANTHROPIC_API_KEY not set"
        return out
    try:
        fdata = Path(frames_path).read_bytes()
        hdata = Path(image_path).read_bytes()
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"could not read images: {exc}"
        return out
    try:
        client = _anthropic_client()
        resp = client.messages.create(
            model=_resolve_frame_picker_model(model),
            max_tokens=200,
            system=[{
                "type": "text",
                "text": _JUDGE_SWING_FRAMES_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": [
                {"type": "text", "text": "PICTURE 1 - the frames:"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(fdata).decode("ascii"),
                }},
                {"type": "text", "text": "PICTURE 2 - the motion-heat map:"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(hdata).decode("ascii"),
                }},
                {"type": "text", "text": "JSON only."},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"api_failed: {exc}"
        return out
    text = "".join(
        c.text for c in resp.content if getattr(c, "type", None) == "text"
    )
    parsed = _extract_json(text) or {}
    out["available"] = True
    if isinstance(parsed.get("is_swing"), bool):
        out["is_swing"] = parsed["is_swing"]
    out["confidence"] = parsed.get("confidence")
    out["reason"] = parsed.get("reason")
    # ONLY THE THREE WORDS IT WAS OFFERED. A model that answers
    # "right-handed" or "righty" or "R" would otherwise reach the
    # page as a fourth value nothing renders.
    _h = str(parsed.get("handed") or "").strip().lower()
    out["handed"] = _h if _h in ("right", "left") else None
    # TRUE/FALSE ONLY. "unknown", a missing key and anything else all
    # mean the same thing here -- no opinion -- and must not read as
    # "the model says there is no ball", which is a real claim.
    _bs = parsed.get("ball_seen")
    out["ball_seen"] = _bs if isinstance(_bs, bool) else None
    # FRACTIONS, AND ONLY IF THEY ARE FRACTIONS. A model that answers
    # pixels, a string, three numbers or something off the tile is
    # answering a different question, and the caller must not map
    # whatever it said into a search window.
    out["ball_xy"] = None
    _bxy = parsed.get("ball_xy")
    if isinstance(_bxy, (list, tuple)) and len(_bxy) == 2:
        try:
            _bx, _by = float(_bxy[0]), float(_bxy[1])
            if 0.0 <= _bx <= 1.0 and 0.0 <= _by <= 1.0:
                out["ball_xy"] = [round(_bx, 4), round(_by, 4)]
        except (TypeError, ValueError):
            pass
    return out


def judge_swing_heat_image(image_path, model: str | None = None) -> dict:
    """One Claude vision call: does this motion-heat composite look like a
    golfer swinging a club? The operator A/B-tested this against the
    ray-counting heuristic and the model read the gestalt correctly where
    the heuristic inverted (walking ghost kept, real fans dropped).
    Returns {available, is_swing (bool|None), confidence, reason}.
    Never raises."""
    out = {"available": False, "is_swing": None, "confidence": None, "reason": None}
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        out["reason"] = "ANTHROPIC_API_KEY not set"
        return out
    try:
        data = Path(image_path).read_bytes()
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"could not read image: {exc}"
        return out
    try:
        client = _anthropic_client()
        resp = client.messages.create(
            model=_resolve_frame_picker_model(model),
            max_tokens=150,
            # NO SAMPLING CONTROL HERE, AND IT IS NOT AN OVERSIGHT.
            #
            # The rig and Test Cut reach this same function with the
            # same prompt, the same model and -- verified on upload
            # 1203, composites side by side -- the same picture, and
            # still returned opposite verdicts. The only thing left
            # that could differ was the sampling, so this call was
            # pinned with `temperature=0`.
            #
            # The model rejects it: 400 invalid_request_error,
            # "`temperature` is deprecated for this model". And a
            # judge that 400s answers `is_swing: null`, which the rig
            # is required to treat as "could not tell" and upload on --
            # so the pin did not make the verdict steady, it stopped
            # there being a verdict at all. Every clip went up
            # unjudged.
            #
            # Leave it out. The judge samples, two calls on a borderline
            # composite can disagree, and that is a fact about this
            # judge rather than a bug in either caller. The lever for
            # a composite the judge keeps getting wrong is the prompt
            # or the composite, not the sampling.
            system=[{
                "type": "text",
                "text": _JUDGE_SWING_HEAT_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": [
                {"type": "text", "text": "JSON only."},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(data).decode("ascii"),
                }},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"api_failed: {exc}"
        return out
    text = "".join(
        c.text for c in resp.content if getattr(c, "type", None) == "text"
    )
    parsed = _extract_json(text) or {}
    out["available"] = True
    if isinstance(parsed.get("is_swing"), bool):
        out["is_swing"] = parsed["is_swing"]
    out["confidence"] = parsed.get("confidence")
    out["reason"] = parsed.get("reason")
    return out


def classify_swing_shot(
    input_path: Path,
    peak_time_sec: float,
    fps: float,
    leads: tuple = (1.5, 1.0, 0.5),
    after_sec: float = 1.5,
    move_tol_frac: float = 0.06,
    hint_xy: tuple[float, float] | None = None,
) -> dict:
    """Real shot vs practice swing, by ball departure.

    A real swing makes a resting ball leave; a practice/air swing / whiff
    does not. Find the resting ball BEFORE the swing (trying each lead in
    turn — the club can hide it at 1.5s but not nearer the top) and check
    whether it's gone AFTER (club has followed through, so the spot is
    clear). Verdict:
      * no ball before        -> practice (air swing)
      * ball before, gone after -> real (ball departed)
      * ball before, still there after (same spot) -> practice (not struck)

    Returns {verdict: 'real'|'practice'|'unknown', reason, before, after}.
    'unknown' when the AI ball isn't available (no key) — callers should
    treat unknown as keep, never drop a real swing on a missing key."""
    if not (HAS_CV and HAS_ANTHROPIC and os.environ.get("ANTHROPIC_API_KEY")):
        return {"verdict": "unknown", "reason": "AI ball unavailable",
                "before": None, "after": None}

    # hint_xy (the golfer's hands from the pose detector) zooms every ball
    # look-up to the golfer instead of scanning the full wide frame — on a
    # course tee shot the ball is otherwise a ~4px dot the model misses.
    # 0.28 crop (tighter than the old 0.45) + the finder's crop upscale
    # makes a course-distance ball ~4x its old pixel footprint.
    _hint = tuple(hint_xy) if hint_xy else None
    _cf = 0.28
    before = None
    probe = None  # last absent look-up, kept so the debug UI can show it
    _errs: list[str] = []  # vision-call FAILURES (rate limit, network) —
    # must never masquerade as "looked and saw no ball"
    for lead in leads:
        t_b = max(0.0, float(peak_time_sec) - lead)
        r = find_resting_ball(
            input_path, int(t_b * fps), crop_center=_hint, crop_frac=_cf,
        )
        if r.get("error"):
            _errs.append(str(r["error"]))
        if r.get("present") and r.get("x") is not None:
            before = {
                "present": True, "x": r["x"], "y": r["y"],
                "t": round(t_b, 2), "lead": lead, "confidence": r.get("confidence"),
                "crop_box": r.get("crop_box"),
            }
            break
        probe = {
            "present": False, "x": None, "y": None,
            "t": round(t_b, 2), "lead": lead, "crop_box": r.get("crop_box"),
        }
    # Every zoomed look missed. The zoom crop is aimed at the pose wrist
    # point — if that point was garbled (pose dropout near the blurred
    # peak), the crop may not even contain the ball. One full-frame retry
    # at the nearest lead so a bad hint can't guarantee a miss.
    if before is None and _hint is not None:
        t_b = max(0.0, float(peak_time_sec) - leads[-1])
        r = find_resting_ball(input_path, int(t_b * fps))
        if r.get("error"):
            _errs.append(str(r["error"]))
        if r.get("present") and r.get("x") is not None:
            before = {
                "present": True, "x": r["x"], "y": r["y"],
                "t": round(t_b, 2), "lead": leads[-1],
                "confidence": r.get("confidence"), "crop_box": None,
            }
    before_out = before or probe

    t_a = float(peak_time_sec) + after_sec
    # Center the after-look on the FOUND ball when we have it — the
    # question is "is it still on that spot", so aim the tight crop
    # there, not at the wrist.
    _after_center = (
        (float(before["x"]), float(before["y"])) if before else _hint
    )
    ra = find_resting_ball(
        input_path, int(t_a * fps), crop_center=_after_center, crop_frac=_cf,
    )
    if ra.get("error"):
        _errs.append(str(ra["error"]))
    after = {
        "present": bool(ra.get("present") and ra.get("x") is not None),
        "x": ra.get("x"), "y": ra.get("y"), "t": round(t_a, 2),
        "confidence": ra.get("confidence"), "crop_box": ra.get("crop_box"),
    }

    # Decision matrix, biased so a DETECTION FAILURE can never kill a real
    # shot — "practice" (the verdict that drops the swing from production)
    # requires positive evidence: a credible resting ball still sitting
    # there after the swing.
    #
    #   before found + after gone            -> real (ball departed)
    #   before found + after same spot       -> practice (not struck)
    #   before found + after different spot  -> unknown (re-teed ball vs a
    #        spare ball lying nearby — ambiguous either way, keep). NOTE:
    #        this used to say REAL ("ball moved"), which mislabelled
    #        placing/teeing the ball as a shot.
    #   before missed + after found          -> practice (a ball sat there
    #        through the swing; the address look-up just missed it)
    #   before missed + after gone           -> unknown (we never saw a
    #        ball at all — can't judge; used to say practice, which
    #        dropped real swings whenever the address probe failed)
    #
    # Any "practice" additionally pixel-verifies the marked point actually
    # looks like a white ball; a non-ball latch (tee marker / leaf) would
    # sit "unmoved" across every swing and silently kill real shots.
    if before is None and not after["present"]:
        if _errs:
            # The look-ups didn't fail to SEE a ball — the calls
            # themselves failed. Say so, loudly: an API rate-limit
            # looks exactly like "no ball" otherwise and sends the
            # operator hunting a detection bug that isn't there.
            log.warning(
                "classify_swing_shot: %d ball look-up call(s) FAILED: %s",
                len(_errs), _errs[0],
            )
            return {
                "verdict": "unknown",
                "reason": (
                    f"ball look-up calls FAILED ({_errs[0][:120]}) — "
                    f"not a detection miss; can't judge, keeping"
                ),
                "errors": _errs[:3],
                "before": before_out, "after": after,
            }
        return {
            "verdict": "unknown",
            "reason": "couldn't find a ball before or after — can't judge, keeping",
            "before": before_out, "after": after,
        }
    if before is None and after["present"]:
        a_ok = _white_blob_at(input_path, int(after["t"] * fps), after["x"], after["y"])
        if a_ok is False:
            return {
                "verdict": "unknown",
                "reason": "marked point doesn't look like a ball — not trusting it",
                "before": before_out, "after": after,
            }
        return {
            "verdict": "practice",
            "reason": "ball still resting after the swing (not struck)",
            "before": before_out, "after": after,
        }
    if not after["present"]:
        # Verify the BEFORE mark actually looks like a ball before
        # asserting a real shot — a white shoe marked as the "ball" while
        # the golfer walks away also reads as found-then-gone.
        b_ok = _white_blob_at(
            input_path, int(before["t"] * fps), before["x"], before["y"],
        )
        if b_ok is False:
            return {
                "verdict": "unknown",
                "reason": "before mark doesn't look like a ball — not "
                          "trusting 'departed' verdict",
                "before": before_out, "after": after,
            }
        return {"verdict": "real", "reason": "ball departed",
                "before": before_out, "after": after}

    # Ball found both before and after — same spot means not struck.
    try:
        cap = cv2.VideoCapture(str(input_path))
        w = float(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920.0)
        h = float(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080.0)
        cap.release()
    except Exception:  # noqa: BLE001
        w, h = 1920.0, 1080.0
    diag = (w * w + h * h) ** 0.5
    dist = ((before["x"] - after["x"]) ** 2 + (before["y"] - after["y"]) ** 2) ** 0.5
    if dist <= move_tol_frac * diag:
        b_ok = _white_blob_at(input_path, int(before["t"] * fps), before["x"], before["y"])
        a_ok = _white_blob_at(input_path, int(after["t"] * fps), after["x"], after["y"])
        if b_ok is False or a_ok is False:
            return {
                "verdict": "unknown",
                "reason": "marked point doesn't look like a ball — not trusting 'unmoved' verdict",
                "before": before_out, "after": after,
            }
        return {"verdict": "practice", "reason": "ball still at rest (not struck)",
                "before": before_out, "after": after}
    return {
        "verdict": "unknown",
        "reason": "resting ball visible after the swing at a different spot "
                  "(re-teed vs spare ball — ambiguous), keeping",
        "before": before_out, "after": after,
    }


def detect_swings_from_ai_ball(
    input_path: Path,
    fps: float | None = None,
    roi: dict | None = None,
    sample_every_sec: float = 1.3,
    max_frames: int = 20,
    min_rest_sec: float = 1.0,
    min_separation_sec: float = 4.0,
    before_sec: float = 3.5,
    after_sec: float = 5.0,
    model: str | None = None,
    debug: dict | None = None,
) -> list[dict]:
    """Find swings by using Claude to recognize the RESTING ball, then
    detecting when it departs. Samples the clip every ~sample_every_sec (cap
    max_frames Claude calls), asks Claude for the resting ball per frame,
    builds a presence timeline, and calls a swing where the ball was present
    (in the ROI) then vanished. Coarse in time but robust where classical
    white-blob detection fails (club occlusion, lighting). Costs one Claude
    call per sampled frame. Never raises."""
    if debug is not None:
        debug.update({"reason": None, "method": "ai_resting_ball", "available": False})
    if not HAS_CV:
        if debug is not None:
            debug["reason"] = "opencv not installed"
        return []
    if not HAS_ANTHROPIC or not os.environ.get("ANTHROPIC_API_KEY"):
        if debug is not None:
            debug["reason"] = "ANTHROPIC_API_KEY not set on this deployment"
        return []
    if debug is not None:
        debug["available"] = True

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        if debug is not None:
            debug["reason"] = "could not open video"
        return []
    try:
        src_fps = float(fps) if fps else float(cap.get(cv2.CAP_PROP_FPS) or 0.0) or 30.0
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    finally:
        cap.release()
    if total <= 1 or src_fps <= 0:
        if debug is not None:
            debug["reason"] = "video too short"
        return []
    duration = total / src_fps

    # Evenly spaced sample frame indices, capped at max_frames.
    n = min(max_frames, max(2, int(duration / max(0.3, sample_every_sec)) + 1))
    idxs = [int(round(k * (total - 1) / (n - 1))) for k in range(n)]

    def _in_roi(x, y):
        if not roi or x is None or y is None or not fw or not fh:
            return True
        rx0 = float(roi.get("x", 0.0)) * fw
        ry0 = float(roi.get("y", 0.0)) * fh
        rx1 = rx0 + float(roi.get("w", 1.0)) * fw
        ry1 = ry0 + float(roi.get("h", 1.0)) * fh
        return rx0 <= x <= rx1 and ry0 <= y <= ry1

    samples = []  # (t, present_in_roi, x, y)
    for fi in idxs:
        r = find_resting_ball(input_path, fi, model=model)
        present = bool(r.get("present")) and _in_roi(r.get("x"), r.get("y"))
        samples.append((fi / src_fps, present, r.get("x"), r.get("y")))

    # Departures: a present run (>= min_rest) that ends with the ball gone.
    departures = []  # (t_departure, x, y)
    run_start = None
    last_pos = (None, None)
    for k, (t, present, x, y) in enumerate(samples):
        if present:
            if run_start is None:
                run_start = t
            last_pos = (x, y)
        else:
            if run_start is not None and (t - run_start) >= min_rest_sec:
                # ball was resting, now gone → departure at previous sample
                dep_t = samples[k - 1][0] if k > 0 else t
                departures.append((dep_t, last_pos[0], last_pos[1]))
            run_start = None

    departures.sort(key=lambda d: d[0])
    kept = []
    for d in departures:
        if kept and d[0] - kept[-1][0] < min_separation_sec:
            continue
        kept.append(d)

    segments = []
    for t_dep, x, y in kept:
        segments.append({
            "peak_time_sec": float(t_dep),
            "start_sec": float(max(0.0, t_dep - before_sec)),
            "end_sec": float(min(duration, t_dep + after_sec)),
            "confidence": "medium",
            "ball_x": x,
            "ball_y": y,
        })

    n_present = sum(1 for _t, p, _x, _y in samples if p)
    log.info(
        "ai_tracer: detect_swings_from_ai_ball — %d swings, ball seen in %d/%d "
        "sampled frames",
        len(kept), n_present, len(samples),
    )
    if debug is not None:
        debug.update({
            "duration_sec": float(duration),
            "n_samples": len(samples),
            "n_ball_seen": n_present,
            "n_departures": len(kept),
            "samples": [
                {"t": round(t, 2), "present": bool(p),
                 "x": (int(x) if x is not None else None),
                 "y": (int(y) if y is not None else None)}
                for t, p, x, y in samples
            ],
            "peaks": [round(float(t), 2) for t, _x, _y in kept],
        })
    return segments


# Where skin stops and turf starts, in OpenCV hue. Measured across two
# clips: bare legs 5-21, turf 23-38 in golden light and 35-45 in flat
# light. Everything at or above this is eligible to be grass; everything
# below it is eligible to be skin.
SKIN_HUE_MAX = 20


# HOW MUCH OF THE RING AROUND A BLOB MAY BE SOMETHING OTHER THAN GRASS
# BEFORE IT COUNTS AS ATTACHED, as a fraction of the full circle. 0.28 is
# about 100 degrees.
#
# CONTIGUOUS is the whole point, and it is what a fraction cannot say. A
# ball at the edge of a divot, beside a tee peg, or half in its own
# shadow has non-grass scattered around it and is still a ball sitting
# on the ground. A shoe has more shoe on one side; a knee has more leg.
# The difference is not how much non-grass there is, it is whether it
# is all in ONE PLACE -- which is what "connected to something" means
# when the only thing you can measure is a ring of pixels.
# Measured on synthetic turf patches: a ball on clean grass, beside a
# tee peg, beside a divot and in its own shadow all score 0.000, because
# none of that is a STEM. The smallest shoe tried scores 0.194 and a knee
# 0.333. 0.17 sits between with room on both sides, and it is placed
# nearer the shoe end on purpose: a shoe kept is one bad clip, a ball
# rejected is a shot nobody gets.
_ATTACH_ARC_MAX = 0.17
_ATTACH_BINS = 36


def _ring_attachment(hsv, mask, cx: float, cy: float, rad: float):
    """The largest unbroken arc of non-grass around a blob, 0..1.

    A resting ball is an ISLAND: turf on every side, all the way round.
    Whatever else is ball-white and ball-sized in a tee box -- the bright
    toe of a shoe, a sunlit knuckle, a clubhead -- is a piece of
    something larger, and the rest of that something occupies a
    continuous sector of the ring.

    Returns (arc_fraction, bins_attached) so a caller can report the
    number as well as act on it.
    """
    h, w = mask.shape[:2]
    r_out = 3.2 * rad
    x0, x1 = max(0, int(cx - r_out)), min(w, int(cx + r_out) + 1)
    y0, y1 = max(0, int(cy - r_out)), min(h, int(cy + r_out) + 1)
    if x1 - x0 < 5 or y1 - y0 < 5 or rad <= 0:
        return 0.0, 0        # at the crop edge there is no ring to read
    yy, xx = np.ogrid[y0:y1, x0:x1]
    dx = xx - cx
    dy = yy - cy
    d2 = dx * dx + dy * dy
    ring = (d2 >= (1.8 * rad) ** 2) & (d2 <= r_out ** 2)
    if int(ring.sum()) <= 0:
        return 0.0, 0
    sub = hsv[y0:y1, x0:x1]
    _h, _s, _v = sub[:, :, 0], sub[:, :, 1], sub[:, :, 2]
    # GRASS, by the same reading the rest of this file uses: green-ish
    # hue with real saturation. Turf goes golden in late light, so the
    # band is wide -- this is deciding "is this the ground" and being
    # wrong towards grass only ever keeps a candidate.
    grass = (_h >= 20) & (_h <= 95) & (_s >= 40)
    attached = ((mask[y0:y1, x0:x1] > 0) | ~grass) & ring
    ang = np.arctan2(dy, dx)
    bins = ((ang + np.pi) / (2 * np.pi) * _ATTACH_BINS).astype(np.int32)
    bins = np.clip(bins, 0, _ATTACH_BINS - 1)
    hot = np.zeros(_ATTACH_BINS, dtype=bool)
    for b in range(_ATTACH_BINS):
        m = ring & (bins == b)
        n = int(m.sum())
        if n <= 0:
            continue
        hot[b] = (float((attached & m).sum()) / n) > 0.5
    if not hot.any():
        return 0.0, 0
    if hot.all():
        return 1.0, _ATTACH_BINS
    # Longest run, wrapping: a shoe's stem does not care where bin 0 is.
    run = best = 0
    for b in list(range(_ATTACH_BINS)) * 2:
        run = run + 1 if hot[b] else 0
        best = max(best, run)
    best = min(best, _ATTACH_BINS)
    return round(best / float(_ATTACH_BINS), 3), int(best)


def _sits_on_grass(hsv, mask, cx: float, cy: float, rad: float,
                   min_grass: float = 0.8, max_white: float = 0.25,
                   max_skin: float = 0.12) -> bool:
    """Is this A SMALL WHITE BALL ON GREEN GRASS, or part of a person?

    That sentence is the whole specification, and the second half of it
    does work the first half cannot. Size and roundness describe the blob
    alone, so they cannot tell a ball from the bright toe of a shoe or a
    sunlit patch of knee -- those are ball-sized and ball-shaped in their
    own right. What separates them is what SURROUNDS them: a ball has
    grass on every side, a toe has more shoe, a knee has more leg.

    Samples the ring between 1.8x and 3.2x the blob's radius and asks for
    two things: mostly grass, and not mostly more white. Skipped at the
    crop edge, where there is no ring to read.
    """
    h, w = mask.shape[:2]
    r_out = 3.2 * rad
    x0, x1 = max(0, int(cx - r_out)), min(w, int(cx + r_out) + 1)
    y0, y1 = max(0, int(cy - r_out)), min(h, int(cy + r_out) + 1)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return True  # at the crop edge, no evidence either way
    yy, xx = np.ogrid[y0:y1, x0:x1]
    d2 = (xx - cx) ** 2 + (yy - cy) ** 2
    ring = (d2 >= (1.8 * rad) ** 2) & (d2 <= r_out ** 2)
    n = int(ring.sum())
    if n <= 0:
        return True
    if (float(((mask[y0:y1, x0:x1] > 0) & ring).sum()) / n) > max_white:
        return False
    sub = hsv[y0:y1, x0:x1]
    # SKIN NEARBY IS DISQUALIFYING, and it is asked separately from
    # "is there grass". A specular highlight on a sunlit knee is
    # ball-white and ball-sized, and when it sits near the EDGE of the
    # leg its ring is mostly grass -- so counting grass alone lets it
    # through. Skin has a narrow hue and real saturation, and none of it
    # belongs anywhere near a ball at rest.
    # HUE 20, NOT 25, and the difference is a whole course.
    #
    # Measured on late-afternoon footage where the turf reads golden
    # rather than green: the grass around a ball is hue 23-38, and bare
    # legs in the same frame are hue 5-21. A boundary at 25 therefore
    # runs THROUGH the turf -- 91% of the ring around a resting ball was
    # classified as skin and the ball was rejected for sitting on a
    # person, on every frame of the clip. At 20 the two separate with
    # room to spare.
    #
    # Same failure as the saturation floor before it: a colour constant
    # tuned on one clip's light, correct until the sun moved.
    skin = (
        (sub[:, :, 0] <= SKIN_HUE_MAX)
        & (sub[:, :, 1] >= 40) & (sub[:, :, 2] >= 90)
    )
    if (float((skin & ring).sum()) / n) > max_skin:
        return False
    # Grass is identified by HUE. Measured on real tee footage, the ring
    # around a ball is 100% green by hue -- and only 7% of it clears a
    # saturation floor of 60, because real turf on an overcast day sits
    # at S 43-63 (median 54), not the vivid green of a colour picker.
    # That floor rejected the ball on every frame of every clip.
    #
    # The S floor is kept only to exclude grey and white, which have no
    # hue worth trusting, and is set far below anything turf does.
    #
    # The BAR is high (80%) because a real ball's ring measures 100%
    # grass, so there is room, and because the thing it has to exclude --
    # a lit toe on a shoe -- is only distinguishable by how much of its
    # surroundings is NOT grass.
    grass = (
        (sub[:, :, 0] >= SKIN_HUE_MAX) & (sub[:, :, 0] <= 95)
        & (sub[:, :, 1] >= 25)
    )
    return (float((grass & ring).sum()) / n) >= min_grass


def _gate_ball_blob(c, mask, hsv, scale: float, r_lo: float, r_hi: float,
                    circularity_min: float, aspect_max: float,
                    extent_min: float):
    """Every test a blob must pass to be a ball, in one place.

    Returns (ok, reason, meas). ONE implementation, because the swing
    test's "why was my ball rejected?" probe runs this same function: a
    diagnosis that re-implements the gates it is explaining drifts away
    from them and then confidently reports the wrong answer.
    """
    (cx, cy), rad = cv2.minEnclosingCircle(c)
    rn = rad / scale  # native px
    bx, by, bw, bh = cv2.boundingRect(c)
    meas = {
        "x_work": float(cx), "y_work": float(cy),
        "radius_native_px": round(float(rn), 2),
        "box_px": [int(bw), int(bh)],
    }
    if bw <= 0 or bh <= 0:
        return False, "degenerate", meas
    # COUNT THE PIXELS. cv2.contourArea measures the polygon through the
    # CENTRES of the boundary pixels, so it undercounts small blobs badly
    # -- a 13-pixel ball comes back as 8.0. At 720p a ball is ~2px of
    # radius, which is exactly where that error lives.
    a = float(cv2.countNonZero(mask[by:by + bh, bx:bx + bw]))
    aspect = max(bw, bh) / float(min(bw, bh))
    meas.update({
        "pixels": int(a),
        "aspect": round(float(aspect), 2),
        "extent": round(float(a / float(bw * bh)), 2) if bw * bh else None,
        "circularity": (
            round(float(a / (np.pi * rad * rad)), 2) if rad > 0 else None
        ),
    })
    if a <= 0:
        return False, "empty", meas
    if rn < r_lo:
        return False, "too small", meas
    if rn > r_hi:
        return False, "too big", meas
    # A BALL IS AS WIDE AS IT IS TALL. A shoe is not. Asked only of blobs
    # with enough pixels to have an aspect: on a 2x1 blob the ratio is
    # 2.0 whatever the blob is, so below that it rejects balls, not shoes.
    if rad >= 1.5 and aspect > aspect_max:
        return False, "not square (elongated)", meas
    # ROUNDNESS AND FILL ARE ONLY ASKED OF BLOBS BIG ENOUGH TO HAVE A
    # SHAPE. Below ~3px of radius a ball is a dozen pixels on a square
    # grid: it cannot be round, and demanding it throws away a
    # correctly-detected ball.
    if rad >= 3.0:
        circ_area = np.pi * rad * rad
        if circ_area <= 0 or (a / circ_area) < circularity_min:
            return False, "not round", meas
        if (a / float(bw * bh)) < extent_min:
            return False, "does not fill its box", meas
    # NOT CONNECTED TO ANYTHING. A ball is an island; a shoe's bright toe
    # has the rest of the shoe behind it and a knuckle has the rest of a
    # hand. Measured as the longest unbroken arc of the ring that is not
    # turf, so a ball beside a divot or a tee peg -- scattered non-grass,
    # no stem -- is untouched by it.
    _arc, _bins = _ring_attachment(hsv, mask, cx, cy, rad)
    meas["attach_arc"] = _arc
    if _arc > _ATTACH_ARC_MAX:
        return False, (f"attached to something — {round(_arc * 360)}deg of "
                       f"the ring around it is not grass, in one piece"), meas
    if not _sits_on_grass(hsv, mask, cx, cy, rad):
        return False, "not surrounded by grass", meas
    return True, None, meas


def find_departures_at_spot(
    input_path: Path,
    rest_xy: tuple[float, float],
    fps: float,
    min_present_sec: float = 1.0,
    min_gone_sec: float = 0.4,
    ball_r_px: float | None = None,
    debug: dict | None = None,
) -> list[dict]:
    """Every frame the ball leaves THIS spot, from one pass at full rate.

    The scan that finds WHERE the ball is answers WHEN it left very
    badly, and the two failures are different in kind. Acquisition can
    afford to be picky -- it only has to succeed on some frames to locate
    the ball. Departure cannot: the moment the ball flickers out of the
    picky detector for longer than the occlusion tolerance, the track
    dies and that instant is reported as the strike. Measured on a real
    clip, that put the departure 914 frames -- eighteen seconds -- before
    the actual one, and no size of search window around a number that
    wrong will find the right answer.

    So once the position is known, stop asking whether the thing there
    looks like a ball. It IS the ball; the only question is whether it is
    still there. This walks the whole clip watching one small patch and
    asks that question and nothing else, which is both far more robust
    and cheaper than the scan -- a 40px patch instead of a full frame.

    Presence is a top-hat: brighter than its immediate surroundings,
    which holds whatever the light does. A departure is a run of
    presence at least min_present_sec long followed by min_gone_sec of
    absence. Every departure in the clip is returned, because a golfer
    re-tees in the same footprint and each of those is a shot.

    Returns [{frame, sec, rest_sec}]. Never raises.
    """
    out: list[dict] = []
    if debug is not None:
        debug.update({"reason": None, "method": "spot_walk"})
    if not HAS_CV or not HAS_NP:
        if debug is not None:
            debug["reason"] = "opencv or numpy not installed"
        return out
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        if debug is not None:
            debug["reason"] = "could not open video"
        return out
    try:
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        fps = float(fps or cap.get(cv2.CAP_PROP_FPS) or 30.0) or 30.0
        if not w or not h:
            if debug is not None:
                debug["reason"] = "could not read the frame size"
            return out
        r = float(ball_r_px or max(2.0, 0.0035 * h))
        # Big enough that the ball stays inside it if the rest position is
        # a few pixels off, small enough that the golfer's shoes are not.
        m = max(12, int(round(8.0 * r)))
        cx, cy = float(rest_xy[0]), float(rest_xy[1])
        x0, x1 = max(0, int(cx - m)), min(w, int(cx + m + 1))
        y0, y1 = max(0, int(cy - m)), min(h, int(cy + m + 1))
        if x1 - x0 < 6 or y1 - y0 < 6:
            if debug is not None:
                debug["reason"] = "the rest spot is at the frame edge"
            return out
        pcx, pcy = cx - x0, cy - y0
        ker = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE,
            (int(max(5, min(31, round(6 * r)))) | 1,) * 2,
        )
        # Only the middle of the patch counts: a bright thing at the edge
        # is the club, a shoe, or the next ball, not this one.
        yy, xx = np.ogrid[0:y1 - y0, 0:x1 - x0]
        core = ((xx - pcx) ** 2 + (yy - pcy) ** 2) <= (max(3.0, 2.0 * r)) ** 2

        peaks: list[int] = []
        while True:
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            g = cv2.cvtColor(fr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
            th = cv2.morphologyEx(g, cv2.MORPH_TOPHAT, ker)
            peaks.append(int(th[core].max()))
    finally:
        cap.release()

    if not peaks:
        if debug is not None and not debug.get("reason"):
            debug["reason"] = "no frames read"
        return out

    # THE THRESHOLD IS MEASURED AT THIS SPOT, NOT CHOSEN.
    #
    # Measured on a real clip: the ball reads 105 while it sits, 12-28 the
    # instant it is struck, and then 49-52 for the rest of the clip --
    # a shadow edge, a divot, the tee. A fixed floor of 30 called that
    # residue "ball present" 13 frames after the strike, the gap was too
    # short to count, and the departure was lost. No fixed number
    # separates 105 from 52 on one clip and works on the next, because
    # both values move with the light and the turf.
    #
    # Otsu splits this spot's own two states -- ball there, ball not --
    # wherever they happen to fall. The absolute floor only guards a clip
    # where the ball never appears at all, so there are no two states to
    # find and Otsu would invent a split in the noise.
    _v = np.array(peaks, dtype=np.uint8).reshape(-1, 1)
    _otsu, _ = cv2.threshold(_v, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    thr = max(float(_otsu), 25.0)
    present = [p >= thr for p in peaks]

    need_on = max(1, int(round(min_present_sec * fps)))
    need_off = max(2, int(round(min_gone_sec * fps)))
    n = len(present)
    run_start = None
    i = 0
    while i < n:
        if present[i]:
            if run_start is None:
                run_start = i
            i += 1
            continue
        # a gap: how long?
        j = i
        while j < n and not present[j]:
            j += 1
        gap = j - i
        if run_start is not None and (i - run_start) >= need_on and gap >= need_off:
            out.append({
                "frame": int(i),
                "sec": round(i / fps, 3),
                "rest_sec": round((i - run_start) / fps, 2),
            })
        if gap >= need_off:
            run_start = None
        i = j

    if debug is not None:
        debug.update({
            "n_frames": n,
            "n_present": int(sum(present)),
            "present_ratio": round(sum(present) / float(n), 3),
            "patch_px": [x1 - x0, y1 - y0],
            "present_threshold": round(float(thr), 1),
            "peak_when_present": (
                int(np.median([p for p in peaks if p >= thr]))
                if any(p >= thr for p in peaks) else None
            ),
            "ball_r_px": round(r, 2),
            "departures": out,
        })
        if not out:
            debug["reason"] = (
                "the ball was seen at this spot in "
                f"{100.0 * sum(present) / n:.0f}% of frames but never went "
                f"missing for {min_gone_sec}s after sitting for "
                f"{min_present_sec}s"
            )
    log.info(
        "ai_tracer: find_departures_at_spot (%.0f,%.0f) -> %d departure(s) "
        "over %d frames", cx, cy, len(out), len(present),
    )
    return out


def ball_candidates_in_frame(
    frame,
    roi: dict | None = None,
    expect_radius_px: float | None = None,
    white_v_min: int = 80,
    white_s_max: int = 85,
    tophat_min: int = 40,
    circularity_min: float = 0.45,
    aspect_max: float = 1.6,
    extent_min: float = 0.5,
    r_lo_frac: float = 0.0012,
    r_hi_frac: float = 0.0075,
) -> list[tuple[float, float, float]]:
    """Every ball-shaped white blob on grass in ONE frame.

    Lifted out of detect_swings_from_ball's per-frame loop so a second
    caller can ask the same question of a different set of frames. It is
    the same crop, the same upscale, the same white top-hat and the same
    gates -- factored, not reimplemented, because a second copy of this
    would drift from the first the way Debug3 drifted from produce.

    Returns [(x, y, radius)] in NATIVE frame pixels, inside `roi`.
    """
    if not HAS_CV or frame is None:
        return []
    h, w = frame.shape[:2]
    ox = oy = 0
    scale = 1.0
    work = frame
    if roi:
        _mx = 0.02
        rx0 = int(max(0, (float(roi.get("x", 0.0)) - _mx) * w))
        ry0 = int(max(0, (float(roi.get("y", 0.0)) - _mx) * h))
        rx1 = int(min(w, (float(roi.get("x", 0.0))
                          + float(roi.get("w", 1.0)) + _mx) * w))
        ry1 = int(min(h, (float(roi.get("y", 0.0))
                          + float(roi.get("h", 1.0)) + _mx) * h))
        if rx1 - rx0 < 8 or ry1 - ry0 < 8:
            rx0, ry0, rx1, ry1 = 0, 0, w, h
        work = frame[ry0:ry1, rx0:rx1]
        ox, oy = rx0, ry0
        _want_r = expect_radius_px if expect_radius_px else 0.0025 * h
        if _want_r < 2.5:
            scale = float(min(4.0, 4.0 / max(0.5, _want_r)))
            work = cv2.resize(work, None, fx=scale, fy=scale,
                              interpolation=cv2.INTER_LINEAR)
    else:
        scale = 720.0 / h if h > 720 else 1.0
        if scale != 1.0:
            work = cv2.resize(frame, (max(1, int(w * scale)), int(h * scale)),
                              interpolation=cv2.INTER_AREA)

    r_lo = max(0.8, r_lo_frac * h)
    r_hi = max(r_lo + 0.5, r_hi_frac * h)
    if expect_radius_px:
        r_lo = max(0.8, float(expect_radius_px) * 0.55)
        r_hi = max(r_lo + 0.5, float(expect_radius_px) * 1.9)

    hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)
    _ks = int(max(7, min(41, round(6.0 * max(1.0, r_hi * scale)))))
    _ks |= 1
    _th = cv2.morphologyEx(
        hsv[:, :, 2], cv2.MORPH_TOPHAT,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_ks, _ks)),
    )
    mask = (
        (_th >= int(tophat_min))
        & (hsv[:, :, 1] <= int(white_s_max))
        & (hsv[:, :, 2] >= int(white_v_min))
    ).astype(np.uint8) * 255
    if scale == 1.0:
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    out: list[tuple[float, float, float]] = []
    bx0 = by0 = 0.0
    bx1, by1 = float(w), float(h)
    if roi:
        bx0 = float(roi.get("x", 0.0)) * w
        by0 = float(roi.get("y", 0.0)) * h
        bx1 = bx0 + float(roi.get("w", 1.0)) * w
        by1 = by0 + float(roi.get("h", 1.0)) * h
    for c in cnts:
        ok, _why, meas = _gate_ball_blob(
            c, mask, hsv, scale, r_lo, r_hi,
            circularity_min, aspect_max, extent_min,
        )
        if not ok:
            continue
        nx = ox + meas["x_work"] / scale
        ny = oy + meas["y_work"] / scale
        if not (bx0 <= nx <= bx1 and by0 <= ny <= by1):
            continue
        out.append((nx, ny, meas["radius_native_px"]))
    return out


# A club shaft is a BRIGHT thin line, not a dark one. This looks obvious
# in a still and is easy to get backwards from memory -- a blackhat
# (dark-line) filter on this footage returns nothing at all, on any
# frame, because a chrome shaft in daylight is the brightest narrow thing
# in the lower half of the picture. Top-hat is the operator; measured
# response on a real address frame is 30-60 over the turf around it.
_CLUB_KERNEL_PX = 9        # > shaft width (~4px at 1280 from behind the tee)
_CLUB_TOPHAT_MIN = 12
_CLUB_MIN_LEN_PX = 35
_CLUB_NEAR_PX = 22.0
_CLUB_ANGLE_LO_DEG = 20.0
# A CLUB AT ADDRESS LEANS. The golfer stands to the side of the ball, so
# from behind the tee the shaft comes in at a slant -- measured 56 deg on
# the reference address. A club held vertical is one being LEANED ON
# while its owner stands about, and that was the single worst false
# positive on that clip: a shaft standing at 87 deg with no ball under it
# scored higher than the real address. 75 separates them with room.
_CLUB_ANGLE_HI_DEG = 75.0


def club_segments_in_frame(
    frame,
    tophat_min: int = _CLUB_TOPHAT_MIN,
    min_len_px: int = _CLUB_MIN_LEN_PX,
) -> list[tuple[int, int, int, int]]:
    """Every long bright straight line in the frame, as (x1,y1,x2,y2).

    RUN THIS ON THE WHOLE FRAME. Cropping to the band around one
    candidate is the obvious optimisation and it breaks the test:
    HoughLinesP samples points at random, so on a small crop of dense
    tree-line texture the speckle chains into "lines" that never survive
    the competition of a full-frame accumulator. Measured on one clip, a
    patch of trees went from 0 hits in 26 frames full-frame to 16 hits on
    the crop. The Hough costs ~0.1s per 1280x720 frame; pay it, and share
    one call between every spot asking about that frame.
    """
    if not HAS_CV or frame is None:
        return []
    try:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        k = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (_CLUB_KERNEL_PX, _CLUB_KERNEL_PX)
        )
        th = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, k)
        _, mask = cv2.threshold(th, int(tophat_min), 255, cv2.THRESH_BINARY)
        lines = cv2.HoughLinesP(
            mask, 1, np.pi / 180.0,
            threshold=25, minLineLength=int(min_len_px), maxLineGap=8,
        )
    except Exception:  # noqa: BLE001
        return []
    if lines is None:
        return []
    # OpenCV hands these back as (N,1,4); flatten so callers can unpack.
    segs = [tuple(int(v) for v in seg) for seg in lines.reshape(-1, 4)]
    return [_club_extend_down(mask, s) for s in segs]


def _club_extend_down(mask, seg, max_reach: int = 70, gap: int = 4):
    """Push a segment's lower end down the shaft until the brightness stops.

    Hough returns whatever run of pixels crossed its threshold, which on
    a shaft is usually a piece of the middle -- so the "lower end" it
    reports can sit 140px above the clubhead. That matters, because the
    whole test is "does this line STOP at the ball", and a line that
    stops in mid-air will happily stop at whatever blob is up there.
    Following the same mask down to where it actually runs out turns
    every fragment of one shaft into the same answer: the clubhead.
    """
    x1, y1, x2, y2 = seg
    (bx, by), (tx, ty) = ((x1, y1), (x2, y2)) if y1 > y2 else ((x2, y2), (x1, y1))
    run = math.hypot(bx - tx, by - ty)
    if run < 1.0:
        return seg
    dx, dy = (bx - tx) / run, (by - ty) / run
    h, w = mask.shape[:2]
    last, miss = 0, 0
    for step in range(1, int(max_reach) + 1):
        px, py = bx + dx * step, by + dy * step
        lit = False
        for o in (-2, -1, 0, 1, 2):
            # Perpendicular of (dx, dy) is (-dy, dx).
            ix, iy = int(round(px - dy * o)), int(round(py + dx * o))
            if 0 <= ix < w and 0 <= iy < h and mask[iy, ix]:
                lit = True
                break
        if lit:
            last, miss = step, 0
        else:
            miss += 1
            if miss > gap:
                break
    if not last:
        return seg
    return (int(tx), int(ty), int(round(bx + dx * last)), int(round(by + dy * last)))


def club_points_at(
    segments,
    x: float,
    y: float,
    near_px: float = _CLUB_NEAR_PX,
    min_len_px: float = _CLUB_MIN_LEN_PX,
) -> int:
    """How many of `segments` look like a club addressing the ball at (x,y).

    A club at address is a long line whose LOWER end stops at the ball and
    whose upper end is well away from it, leaning rather than vertical --
    a golfer stands to the side, so the shaft comes in at 20-85 degrees
    from horizontal. A mow stripe, a bunker edge or a shadow either fails
    the lean test or does not end at the candidate.
    """
    n = 0
    for x1, y1, x2, y2 in segments:
        (bx, by), (tx, ty) = ((x1, y1), (x2, y2)) if y1 > y2 else ((x2, y2), (x1, y1))
        run = math.hypot(tx - bx, ty - by)
        if run < min_len_px:
            continue
        ang = abs(math.degrees(math.atan2(by - ty, abs(tx - bx) + 1e-9)))
        if not (_CLUB_ANGLE_LO_DEG <= ang <= _CLUB_ANGLE_HI_DEG):
            continue
        if math.hypot(bx - x, by - y) <= near_px:
            n += 1
    return n


def score_spots_by_club(
    input_path: Path,
    spots: list[dict],
    fps: float | None = None,
    # HOW LONG BEFORE THE BALL LEFT TO LOOK. The address is the last
    # thing that happens to a ball before it is struck, so the window
    # ends where the spot was last seen holding one. 2.5s covers a quick
    # player (measured 1.2s standing over it on the reference clip) with
    # room for the walk-in.
    look_back_sec: float = 2.5,
    sample_hz: float = 10.0,
    max_frames_per_spot: int = 40,
    near_px: float = _CLUB_NEAR_PX,
) -> dict:
    """Which of these spots had a club come down and stop on it.

    THE PROBLEM THIS SOLVES. There is often more than one ball on a tee,
    and persistence cannot tell them apart -- on the clip this was built
    from, a ball lying loose on the turf held 57 votes of 120 while the
    ball actually being played held 45, so votes alone picked the wrong
    one. Neither is the wrong shape or the wrong colour. What makes one
    of them the ball is that a golfer is standing over it with a club.

    LOCAL, NOT GLOBAL, and this is the whole design. Asked as "was a club
    ever seen at this pixel anywhere in the clip" the test fails: over a
    52-second clip at 4Hz the played ball scored 8 hits and a bright
    patch in the tree line scored 14, because a swing sweeps a shaft
    across half the frame and 211 chances is enough for anything to be
    hit once. Asked over the 2.5 seconds before THIS spot last held a
    ball -- which is when its address would have to be, if it had one --
    the played ball hits on a third of frames and the loose ball and the
    scenery hit on none. Each spot is therefore scored in its own window,
    on its own frames, and the number that matters is the RATE.

    A SCORE, NOT A GATE. A ball can be teed and struck without the club
    ever being held still enough to be seen, and a shot found with no
    club is still a shot. This writes `club_hits`, `club_frames` and
    `club_rate` onto each spot and sorts by rate; a caller that wants a
    hard filter applies one, but nothing here throws a spot away.

    Never raises.
    """
    out: dict = {"ok": False, "n_frames": 0, "reason": None}
    if not HAS_CV or not spots:
        out["reason"] = "opencv not installed" if not HAS_CV else "no spots"
        return out
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        out["reason"] = "could not open video"
        return out
    for sp in spots:
        sp["club_hits"] = 0
        sp["club_frames"] = 0
        sp["club_rate"] = 0.0
    try:
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        _fps = float(fps or cap.get(cv2.CAP_PROP_FPS) or 30.0)
        if _fps <= 1.0:
            _fps = 30.0
        step = max(1, int(round(_fps / max(1.0, float(sample_hz)))))
        span = int(round(float(look_back_sec) * _fps))

        # One frame is usually wanted by several spots -- balls on the
        # same tee leave at nearly the same time. Building the union
        # first means the Hough runs once per frame however many spots
        # asked for it, and the reads stay in forward order.
        want: dict[int, list[dict]] = {}
        for sp in spots:
            lsf = sp.get("last_seen_frame")
            if lsf is None:
                continue
            hi = int(lsf)
            lo = max(0, hi - span)
            idxs = list(range(lo, hi + 1, step))[-int(max_frames_per_spot):]
            sp["club_frames"] = len(idxs)
            for fi in idxs:
                if 0 <= fi < max(1, n_frames):
                    want.setdefault(fi, []).append(sp)

        for fi in sorted(want):
            cap.set(cv2.CAP_PROP_POS_FRAMES, fi)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            out["n_frames"] += 1
            segs = club_segments_in_frame(frame)
            if not segs:
                continue
            for sp in want[fi]:
                if club_points_at(segs, sp.get("x", 0), sp.get("y", 0),
                                  near_px=near_px):
                    sp["club_hits"] += 1
    finally:
        cap.release()

    for sp in spots:
        n = int(sp.get("club_frames") or 0)
        sp["club_rate"] = round(int(sp["club_hits"]) / n, 3) if n else 0.0
    spots.sort(key=lambda z: (-float(z.get("club_rate") or 0.0),
                              -int(z.get("votes") or 0)))
    best = spots[0] if spots else None
    out["ok"] = bool(best and best.get("club_hits"))
    out["reason"] = (
        f"club seen at ({best['x']},{best['y']}) on {best['club_hits']} of "
        f"the {best['club_frames']} frame(s) before it emptied "
        f"({best['club_rate']:.0%})"
        if out["ok"] else
        f"no club found at any of {len(spots)} spot(s)"
    )
    return out


def roi_corners_px(roi: dict, frame_w: int, frame_h: int):
    """The four corners of a tee box in pixels, honouring `angle`.

    A tee box is a rectangle on the GROUND, and the ground is not
    parallel to the bottom of the frame -- a camera set up beside the
    tee sees the deck running away at a slant. An upright box that
    covers a slanted tee has to be tall enough to hold both ends, and
    everything it gains in height it spends on turf nobody tees off,
    which is where the false candidates come from.

    `angle` is degrees clockwise about the box centre. Absent or zero
    gives the plain upright rectangle, so every box drawn before this
    existed still means what it meant.
    """
    x = float(roi.get("x", 0.0)) * frame_w
    y = float(roi.get("y", 0.0)) * frame_h
    w = float(roi.get("w", 1.0)) * frame_w
    h = float(roi.get("h", 1.0)) * frame_h
    cx, cy = x + w / 2.0, y + h / 2.0
    a = math.radians(float(roi.get("angle") or 0.0))
    ca, sa = math.cos(a), math.sin(a)
    pts = []
    for dx, dy in ((-w / 2, -h / 2), (w / 2, -h / 2),
                   (w / 2, h / 2), (-w / 2, h / 2)):
        pts.append((cx + dx * ca - dy * sa, cy + dx * sa + dy * ca))
    return pts


def roi_bbox_fractions(roi: dict) -> dict:
    """The upright box that CONTAINS a possibly-angled one, as fractions.

    Cropping and upscaling want an axis-aligned rectangle; the angle is
    then applied as a test on what comes back, so the detector still
    sees a normal patch and nothing has to learn about rotation.
    """
    if not roi or not float(roi.get("angle") or 0.0):
        return roi
    pts = roi_corners_px(roi, 1000, 1000)
    xs = [p[0] / 1000.0 for p in pts]
    ys = [p[1] / 1000.0 for p in pts]
    x0, x1 = max(0.0, min(xs)), min(1.0, max(xs))
    y0, y1 = max(0.0, min(ys)), min(1.0, max(ys))
    return {"x": x0, "y": y0,
            "w": max(0.01, x1 - x0), "h": max(0.01, y1 - y0)}


def roi_contains_px(roi: dict, px: float, py: float,
                    frame_w: int, frame_h: int) -> bool:
    """Is this pixel inside the tee box, angle and all?"""
    if not roi:
        return True
    ang = float(roi.get("angle") or 0.0)
    x = float(roi.get("x", 0.0)) * frame_w
    y = float(roi.get("y", 0.0)) * frame_h
    w = float(roi.get("w", 1.0)) * frame_w
    h = float(roi.get("h", 1.0)) * frame_h
    if not ang:
        return x <= px <= x + w and y <= py <= y + h
    cx, cy = x + w / 2.0, y + h / 2.0
    a = math.radians(-ang)          # rotate the POINT back, not the box
    dx, dy = px - cx, py - cy
    rx = dx * math.cos(a) - dy * math.sin(a)
    ry = dx * math.sin(a) + dy * math.cos(a)
    return abs(rx) <= w / 2.0 and abs(ry) <= h / 2.0


def people_mask_in_frame(frame, min_h_frac: float = 0.10,
                         work_scale: float = 0.5):
    """Where the people are in this frame, as a mask. None if none found.

    NOT motion. The person who matters most here is a golfer standing
    perfectly still over the ball, and a motion detector calls that
    background. This is shape and colour instead: regions that are
    neither turf nor sky, tall rather than wide, at least a tenth of the
    frame high.

    Dilated hard downwards, because the shoes and the shadow they cast
    are the blobs that beat a golf ball in every vote it is entered in.
    """
    if not HAS_CV or frame is None:
        return None
    try:
        full_h, full_w = frame.shape[:2]
        # WORK SMALL. Everything here -- the HSV convert, a 15x15 close,
        # connected components, a 9x25 dilate -- runs over the whole
        # frame to answer "is this pixel a person", which does not need
        # full resolution: a person is at least a tenth of the frame
        # high, so at half scale they are still tens of pixels tall.
        # Measured 13.9ms full-frame against 1.8ms at half, and the mask
        # is dilated by 25 pixels afterwards anyway, so a boundary
        # landing one pixel differently changes nothing.
        if 0.1 < work_scale < 1.0:
            frame = cv2.resize(frame, (max(8, int(full_w * work_scale)),
                                       max(8, int(full_h * work_scale))),
                               interpolation=cv2.INTER_AREA)
        h, w = frame.shape[:2]
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        turf = (H >= 25) & (H <= 90) & (S >= 40)
        sky = (V >= 170) & (S <= 60)
        not_ground = ((~turf) & (~sky)).astype(np.uint8) * 255
        not_ground = cv2.morphologyEx(
            not_ground, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8),
        )
        n, lab, st, _c = cv2.connectedComponentsWithStats(not_ground, 8)
        out = np.zeros((h, w), np.uint8)
        hit = False
        for i in range(1, n):
            bh = int(st[i, cv2.CC_STAT_HEIGHT])
            bw = int(st[i, cv2.CC_STAT_WIDTH])
            if bh >= min_h_frac * h and bh >= bw:
                out[lab == i] = 255
                hit = True
        if not hit:
            return None
        out = cv2.dilate(out, np.ones((9, 25), np.uint8))
        if (h, w) != (full_h, full_w):
            out = cv2.resize(out, (full_w, full_h),
                             interpolation=cv2.INTER_NEAREST)
        return out
    except Exception:  # noqa: BLE001
        return None


def _spot_obscured(frame, x: int, y: int, r: int = 4,
                   drop: float = 18.0) -> bool:
    """Is something sitting on this pixel that is not the grass?

    Compares a small disc at the spot against a ring of turf around it.
    Darker by `drop` grey levels means something is over it -- a club
    sole, a shadow, a shoe. Never raises; a failure reads as "clear",
    because the alternative is a watch that never ends.
    """
    try:
        h, w = frame.shape[:2]
        if not (r <= x < w - r and r <= y < h - r):
            return False
        g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        inner = g[y - r:y + r + 1, x - r:x + r + 1]
        R = 5 * r
        y0, y1 = max(0, y - R), min(h, y + R + 1)
        x0, x1 = max(0, x - R), min(w, x + R + 1)
        ring = g[y0:y1, x0:x1]
        if inner.size == 0 or ring.size == 0:
            return False
        return float(np.median(ring)) - float(np.median(inner)) >= drop
    except Exception:  # noqa: BLE001
        return False


# HOW CLOSE IS THE SAME BALL, when the two sightings END TOGETHER.
#
# The position clusterer runs at 8px on a running mean, so a ball whose
# detected centre drifts a few pixels while it sits can spawn a second
# cluster a shade further than that -- and then a third. Measured on one
# clip: (618,575), (610,575) and (610,577) were three candidates for one
# ball, spanning 8px, all departing on f5945.
#
# A ball is 2-3px across here, so this is a couple of ball widths. Two
# DIFFERENT balls that close together, both leaving on the same frame,
# is not a thing that happens on a tee.
_SAME_BALL_PX = 14.0
# And how nearly together "together" is. One frame of slack, because the
# departure walk starts from each sighting's own last frame.
_SAME_GONE_FRAMES = 2


def _merge_close_sightings(spots, cluster_px: float, gap_frames: int,
                           fps: float) -> None:
    """Join sightings of one ball that the scan split into several.

    TWO WAYS TO BE THE SAME BALL, and only one of them was handled.

    SEQUENTIAL: the ball blinks out and comes back, so the second
    sighting starts after the first ends. That is the `gap` test.

    OVERLAPPING: the ball never went anywhere, but its detected centre
    drifted a few pixels and the clusterer opened a second cluster
    alongside the first. Then the two sightings run CONCURRENTLY and the
    gap is negative, so the sequential test skipped them and the table
    showed one ball three times -- (618,575), (610,575) and (610,577),
    all departing on f5945.

    Overlapping sightings that end on the same frame are one ball. The
    departure frame is what makes that safe to say: two balls a few
    pixels apart that both leave on the same frame is not a thing that
    happens on a tee, whereas one ball detected three times is exactly
    what a drifting centroid looks like.

    Mutates and re-sorts `spots` in place.
    """
    if not spots:
        return

    def _same_ball(a, b):
        _d = ((a["x"] - b["x"]) ** 2 + (a["y"] - b["y"]) ** 2) ** 0.5
        # Sequential: close, and the second picks up where the first
        # left off.
        if _d <= cluster_px:
            _gap = int(b["first_frame"]) - int(a["last_frame"])
            if 0 <= _gap <= gap_frames:
                return "sequential"
        # IN BALL WIDTHS, NOT PIXELS. A fixed number is wrong on the
        # next camera: the same drift is twice the pixels when the
        # camera is half the distance away. Five ball widths, floored at
        # the constant so a tiny measured radius cannot make it useless.
        _r = max(float(a.get("radius") or 0.0), float(b.get("radius") or 0.0))
        if _d > max(_SAME_BALL_PX, 5.0 * _r):
            return None
        # Overlapping, and gone at the same moment.
        _ov = (int(b["first_frame"]) <= int(a["last_frame"])
               and int(a["first_frame"]) <= int(b["last_frame"]))
        _ga, _gb = a.get("gone_frame"), b.get("gone_frame")
        if _ov and _ga is not None and _gb is not None \
                and abs(int(_ga) - int(_gb)) <= _SAME_GONE_FRAMES:
            return "overlapping"
        return None

    merged = True
    while merged:
        merged = False
        spots.sort(key=lambda z: int(z.get("first_frame") or 0))
        for i in range(len(spots) - 1):
            a = spots[i]
            for j in range(i + 1, len(spots)):
                b = spots[j]
                _how = _same_ball(a, b)
                if _how is None:
                    continue
                # THE LONGER SIGHTING IS THE BALL. On an overlapping
                # pair the shorter one is the drift -- a few frames the
                # detector spent calling the same ball a slightly
                # different pixel -- so the position and the first
                # sighting come from whichever saw it for longer, not
                # from whichever happened to sort first.
                if _how == "overlapping" and int(b.get("votes") or 0) > int(
                        a.get("votes") or 0):
                    a["x"], a["y"] = b["x"], b["y"]
                    a["radius"] = b.get("radius", a.get("radius"))
                a["first_frame"] = min(int(a["first_frame"]),
                                       int(b["first_frame"]))
                a["first_sec"] = round(
                    a["first_frame"] / max(1e-6, fps), 2)
                a["last_frame"] = max(int(a["last_frame"]),
                                      int(b["last_frame"]))
                a["last_sec"] = round(a["last_frame"] / max(1e-6, fps), 2)
                a["votes"] = int(a["votes"]) + int(b["votes"])
                a["held_sec"] = round(
                    (a["last_frame"] - int(a["first_frame"]))
                    / max(1e-6, fps), 2)
                # The later sighting is the one that saw it go -- and
                # on an overlapping pair they saw it go together, so
                # either answer is the same answer.
                if b.get("gone_frame") is not None:
                    a["gone_frame"] = b.get("gone_frame")
                    a["gone_sec"] = b.get("gone_sec")
                    a["blocked_frames"] = int(b.get("blocked_frames") or 0)
                    a["still_blocked"] = bool(b.get("still_blocked"))
                if b.get("descent") and not a.get("descent"):
                    a["descent"] = b["descent"]
                    a["confirmed_swing"] = True
                for k in ("first_image", "last_image"):
                    if b.get(k) and not a.get(k):
                        a[k] = b[k]
                a["merged_sightings"] = int(a.get("merged_sightings") or 1) + 1
                spots.pop(j)
                merged = True
                break
            if merged:
                break
    spots.sort(key=lambda z: (-float(z.get("held_sec") or 0.0),
                              -int(z.get("votes") or 0)))


def _confirm_departures(input_path, spots, roi=None, expect_radius_px=None,
                        max_frames: int = 150, fps: float = 30.0,
                        # AN ABSOLUTE CEILING, not a rolling one.
                        #
                        # `max_frames` is a ROLLING deadline: every
                        # confirmed sighting pushes it out by another
                        # full watch, which is right -- a ball that
                        # blinks back into view has not gone. But it
                        # means the watch is not bounded by max_frames at
                        # all. Measured on a 433-frame window with
                        # max_frames=100: 25,307 decodes over 24 spots,
                        # ~1,050 each, because anything that keeps being
                        # seen walks to the end of the file.
                        #
                        # A caller that scanned a WINDOW has already said
                        # nothing past it matters. This lets it say so to
                        # the watch as well.
                        watch_until: int | None = None) -> None:
    """Walk forward from each last sighting until the spot is clear AND empty.

    Fills `gone_frame` / `gone_sec` (the first frame the ball can honestly
    be called gone), `blocked_frames` (how long something stood in front
    of it first), and `still_blocked` when the watch ran out with a body
    still over the pixel. Mutates `spots`. Never raises.
    """
    if not HAS_CV or not spots:
        return
    try:
        cap = cv2.VideoCapture(str(input_path))
        if not cap.isOpened():
            return
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        for sp in spots:
            sp["gone_frame"] = None
            sp["gone_sec"] = None
            sp["blocked_frames"] = 0
            sp["still_blocked"] = False
            start = int(sp.get("last_frame") or 0) + 1
            if start >= n_frames or w <= 0 or h <= 0:
                continue
            # A patch around the spot, as fractions -- the detector sizes
            # the ball off the frame it is handed, so it must be handed a
            # whole frame with an roi and never a bare crop.
            pad = 60
            x0, y0 = max(0, sp["x"] - pad), max(0, sp["y"] - pad)
            x1, y1 = min(w, sp["x"] + pad), min(h, sp["y"] + pad)
            patch_roi = {"x": x0 / w, "y": y0 / h,
                         "w": (x1 - x0) / w, "h": (y1 - y0) / h}

            # ── IS IT STILL THERE, asked WITHOUT asking "is it a ball" ──
            #
            # `ball_candidates_in_frame` is an ACQUISITION gate. It has to
            # be picky, because it is looking at a whole tee box and must
            # not return shoes, hats and daisies. Every one of its tests
            # is about establishing that an unknown blob is a ball.
            #
            # None of that applies here. The position is already known --
            # this spot was clustered from dozens of sightings -- and the
            # only question left is whether the thing is still on it. Run
            # the acquisition gate anyway and it will, sooner or later,
            # say no for a reason that has nothing to do with the ball
            # having gone. Measured on the clip that prompted this: from
            # f1984 the ball is plainly back on the tee and stays there
            # until it is struck at f2027, and the gate rejected it on
            # every one of those frames as "not surrounded by grass" --
            # 74% grass in its ring against a bar of 80%, because the
            # ball reads a shade smaller at that moment (r 2.55 rather
            # than 3.37) so the ring drew in tight over the tee's own
            # shadow. The departure came back as f1923, 104 frames early,
            # from a ball that was visible in the picture the whole time.
            #
            # So ask the cheap, position-only question instead: is the
            # pixel brighter than the turf immediately around it. Same
            # measure `find_departures_at_spot` uses, and the same
            # argument -- once you know where it is, stop re-litigating
            # what it is. Measured at this spot: 52-59 while the ball
            # sits, 5-11 with the clubhead over it, 7 falling to 2 the
            # frame after the strike. The two states are not close.
            _r_px = float(expect_radius_px or sp.get("r") or 0.0)
            if _r_px < 1.0:
                _r_px = max(2.0, 0.0035 * h)
            _m = max(12, int(round(8.0 * _r_px)))
            px0, px1 = max(0, sp["x"] - _m), min(w, sp["x"] + _m + 1)
            py0, py1 = max(0, sp["y"] - _m), min(h, sp["y"] + _m + 1)
            _ker = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE,
                (int(max(5, min(31, round(6.0 * _r_px)))) | 1,) * 2,
            )
            _yy, _xx = np.ogrid[0:py1 - py0, 0:px1 - px0]
            _core = (((_xx - (sp["x"] - px0)) ** 2
                      + (_yy - (sp["y"] - py0)) ** 2)
                     <= max(3.0, 2.0 * _r_px) ** 2)

            def _peak(fr, _p=(py0, py1, px0, px1), _k=_ker, _c=_core):
                try:
                    g = cv2.cvtColor(fr[_p[0]:_p[1], _p[2]:_p[3]],
                                     cv2.COLOR_BGR2GRAY)
                    return int(cv2.morphologyEx(
                        g, cv2.MORPH_TOPHAT, _k)[_c].max())
                except Exception:  # noqa: BLE001
                    return 0

            # THE THRESHOLD IS MEASURED AT THIS SPOT, NOT CHOSEN. How
            # bright this ball reads on this turf in this light is
            # answered by the frames it was last certainly in -- the ones
            # that produced `last_frame`. A fixed number cannot separate
            # 59 from 7 on one clip and 105 from 52 on the next.
            _cal0 = max(0, int(sp.get("last_frame") or 0) - 14)
            _on = 0
            if px1 - px0 >= 3 and py1 - py0 >= 3:
                cap.set(cv2.CAP_PROP_POS_FRAMES, _cal0)
                for _ in range(int(sp.get("last_frame") or 0) - _cal0 + 1):
                    _ok, _fr = cap.read()
                    if not _ok or _fr is None:
                        break
                    _on = max(_on, _peak(_fr))
            # A little over half of "clearly there". High enough that a
            # divot or the tee's own shadow left behind after the strike
            # does not read as the ball -- that residue measured 49 where
            # the ball measured 105 -- and low enough that the ball
            # coming back out from behind the clubhead does.
            thr_present = max(0.55 * float(_on), 20.0)
            sp["present_peak"] = int(_on)
            sp["present_threshold"] = round(float(thr_present), 1)

            cap.set(cv2.CAP_PROP_POS_FRAMES, start)
            blocked = 0
            empty_run = 0
            empty_from = start
            covered = False
            dim_run = 0
            dim_max = 150
            # TWO DIFFERENT QUESTIONS, TWO DIFFERENT NUMBERS. They were
            # one number, and that is what broke when the watch was
            # lengthened.
            #
            # `max_frames` is PATIENCE: how long to keep watching a spot
            # something is standing over. It wants to be long, because a
            # player who waits out the group ahead stands over the ball
            # for a while, and the operator asked for ten seconds.
            #
            # `settle` is PROOF: how much continuous clear-and-empty
            # establishes that the ball has gone. It wants to be SHORT,
            # because once it is met the question is closed. Tying proof
            # to patience meant a 384-frame departure could be undone by
            # one bright blip eight seconds later -- somebody walking
            # through the tee box lit the pixel for ten frames at f830,
            # the empty run reset, and a ball struck at f448 was reported
            # gone at f844. Four seconds of an empty, uncovered spot is
            # not something a struck ball comes back from; anything
            # appearing there afterwards is the next ball, which is
            # exactly what the gap rule exists to separate.
            settle = min(int(max_frames), 200)
            pm = None
            pm_age = 0
            f = start
            # The clock runs from the LAST sighting, not from the first,
            # so a ball that blinks back into view buys another full
            # watch rather than inheriting the remainder of the old one.
            deadline = start + int(max_frames)
            _ceiling = (n_frames if watch_until is None
                        else min(n_frames, int(watch_until) + 1))
            while f < min(_ceiling, deadline):
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                # A PERSON DOES NOT TELEPORT. Recomputing the people
                # mask every frame of a 150-frame watch is the single
                # biggest cost in this scan; a body moves a few pixels in
                # a twentieth of a second and the mask is dilated by 25
                # anyway. The club, which does move that fast, is caught
                # by _spot_obscured below and that is recomputed every
                # frame.
                if pm_age <= 0:
                    pm = people_mask_in_frame(frame)
                    pm_age = 3
                pm_age -= 1
                covered = bool(
                    pm is not None
                    and 0 <= sp["y"] < pm.shape[0] and 0 <= sp["x"] < pm.shape[1]
                    and pm[sp["y"], sp["x"]]
                )
                # A CLUBHEAD IS NOT PERSON-SHAPED. The body of a golfer at
                # address is above the ball, not on it -- what actually
                # covers the pixel is the sole of the club, which the
                # people mask has no reason to catch. Measured on a
                # labelled clip that cost 104 frames: the spot read as
                # clear and empty two seconds before the ball was struck.
                #
                # So the pixel also counts as blocked when it stops
                # looking like the grass around it. Once the ball has
                # really gone the spot is turf again and this lets go.
                if not covered:
                    covered = _spot_obscured(frame, sp["x"], sp["y"])
                here = [
                    c for c in ball_candidates_in_frame(
                        frame, roi=patch_roi,
                        expect_radius_px=expect_radius_px)
                    if ((c[0] - sp["x"]) ** 2 + (c[1] - sp["y"]) ** 2) <= 12 ** 2
                ]
                # LOOK FOR THE BALL FIRST, ALWAYS. The covered tests
                # above are guesses about whether something is in the
                # way; SEEING the ball is not a guess. Testing covered
                # first and skipping the ball check when it fired meant
                # a ball plainly visible during the backswing never got
                # the chance to reset the watch -- the spot reads as
                # slightly dark while the club is near it, so the frames
                # where the ball comes back were exactly the frames the
                # ball was never looked for. Measured on a labelled
                # swing: 56 frames counted as blocked, the ball findable
                # in several of them, and the departure reported 65
                # frames before the strike.
                if here:
                    # It was only hidden. Extend the sighting and keep going.
                    sp["last_frame"] = f
                    sp["last_sec"] = round(f / max(1e-6, fps), 2)
                    sp["held_sec"] = round(
                        (f - int(sp["first_frame"])) / max(1e-6, fps), 2)
                    blocked = 0
                    empty_run = 0
                    dim_run = 0
                    deadline = f + int(max_frames)
                    f += 1
                    continue
                # STILL BRIGHT AT THE PIXEL. The acquisition gate said no,
                # but the spot is still lit the way the ball lit it -- so
                # the ball is there and the gate is the thing that is
                # wrong. That is evidence of PRESENCE, so it moves the
                # last sighting and clears the empty run, exactly as a
                # confirmed sighting does.
                #
                # It does NOT extend the deadline. A confirmed sighting is
                # allowed to buy another full watch; this weaker signal is
                # not, or a divot bright enough to squeak over the
                # threshold would walk the watch to the end of the clip
                # and swallow the next ball teed on the same spot. The
                # window stays bounded and the run-at-the-end fallback
                # below still names the right departure frame.
                #
                # AND IT ONLY BRIDGES A GAP. Presence alone cannot carry
                # a sighting indefinitely: a pixel that is simply bright
                # -- a patch of sky through the tree line, a painted
                # marker -- clears the threshold on every frame forever,
                # and three such spots kept their watch alive for all 500
                # frames and reported twenty-second "balls" that were
                # never there. So it may bridge, at most, `dim_max`
                # frames without the real detector confirming the ball
                # again. The clubhead-at-address case this exists for
                # measured 104 consecutive frames; a spot that needs
                # three seconds of faith is not a ball.
                if _peak(frame) >= thr_present and dim_run < dim_max:
                    dim_run += 1
                    sp["last_frame"] = f
                    sp["last_sec"] = round(f / max(1e-6, fps), 2)
                    sp["held_sec"] = round(
                        (f - int(sp["first_frame"])) / max(1e-6, fps), 2)
                    sp["dim_sightings"] = int(sp.get("dim_sightings") or 0) + 1
                    blocked += 1
                    empty_run = 0
                    f += 1
                    continue
                # ONE MISSED FRAME IS NOT A DEPARTURE. The detector
                # flickers on a three-pixel ball -- on a labelled clip a
                # single dropped frame ended the watch 104 frames before
                # the ball was actually struck, with the ball plainly
                # visible again the next frame. Gone means gone for a
                # run of clear frames, and the departure is the start of
                # that run rather than whichever frame happened to miss.
                # DO NOT STOP ON AN EMPTY RUN -- WATCH THE WHOLE WINDOW.
                # A short run of empty frames means nothing. On a labelled
                # clip the ball vanished at f344, stayed unfindable for
                # fifty-six frames, and was back at f410 -- still sitting
                # on the tee it was struck off at f448. Calling it gone
                # after a quarter-second of silence was wrong by 104
                # frames, and so was calling it gone after twelve.
                #
                # The run is recorded, never acted on. The ball is gone
                # only if the ENTIRE remaining window passes without it
                # returning, and the departure is the start of that final
                # run rather than whichever frame first missed it.
                if covered:
                    # Nothing visible, and something is over the spot --
                    # that is not evidence of a departure either way.
                    blocked += 1
                    f += 1
                    continue
                if empty_run == 0:
                    empty_from = f
                empty_run += 1
                # AND MOVE ON. Every other path out of this loop
                # increments f before its `continue`; this one fell
                # through to the bottom of the while body, where there
                # was nothing. So the moment the ball went missing the
                # frame counter froze while the reads carried on, and
                # every later frame was attributed to the frame it
                # stopped on -- which is why a ball plainly visible
                # again through the backswing could never move
                # `last_frame` past the frame it first vanished on.
                f += 1
                # A SETTLED EMPTY RUN IS THE ANSWER, and the walk has to
                # end there. Extending the deadline on ANY later sighting let
                # the watch absorb the NEXT ball teed on the same spot and
                # run to the end of the clip: measured 1,582 iterations to
                # resolve a departure seventeen frames away, which is
                # where this scan's time was going. It is also wrong --
                # that later sighting is a different ball, which is
                # exactly what the gap rule in the main scan exists to
                # separate.
                if empty_run >= settle:
                    sp["gone_frame"] = int(empty_from)
                    sp["gone_sec"] = round(int(empty_from) / max(1e-6, fps), 2)
                    break
            # The window ran out. If it ended on a run of clear, empty
            # frames, the start of that run is the departure.
            if empty_run and not covered:
                sp["gone_frame"] = int(empty_from)
                sp["gone_sec"] = round(int(empty_from) / max(1e-6, fps), 2)
            sp["blocked_frames"] = int(blocked)
            sp["still_blocked"] = bool(sp["gone_frame"] is None and blocked)
        cap.release()
    except Exception as exc:  # noqa: BLE001
        log.debug("confirm departures failed: %s", exc)


def scan_resting_balls(
    input_path: Path,
    roi: dict | None = None,
    fps: float | None = None,
    sample_hz: float = 5.0,
    cluster_px: float = 8.0,
    # TWO BALLS ON ONE SPOT ARE TWO BALLS. Golfers tee up in the same
    # place all morning, so clustering on position alone merged a ball
    # struck at f266 with a different one teed at f1100 and reported a
    # single candidate that "sat" for twenty seconds. A gap longer than
    # this ends the sighting and starts a new one -- which is what makes
    # "first seen" and "last seen" mean anything.
    # Only used when confirm_frames is 0; otherwise the gap follows the
    # watch. Two numbers that mean "the same ball, briefly hidden" are
    # one number, and keeping them apart is how the table came to
    # contradict its own caption.
    gap_sec: float = 3.0,
    # How long to keep watching a spot after the ball stops being visible
    # before accepting that it has gone. A clubhead at address hides it
    # for as long as the player stands there, and 150 frames -- three
    # seconds at 50fps -- turned out to be tight: a player who waits out
    # a group ahead can stand over the ball longer than that. 500 gives
    # ten seconds, which also sets the gap below, so one number decides
    # both "still hidden" and "same ball".
    confirm_frames: int = 500,
    min_votes: int = 3,
    max_spots: int = 24,
    expect_radius_px: float | None = None,
    exclude_people: bool = True,
    # LOOK AT A FEW HUNDRED FRAMES INSTEAD OF SIX THOUSAND. When the
    # caller already knows roughly when the ball left -- the ascent
    # sweep hands over a departure frame -- the ball it wants was
    # sitting there in the seconds immediately before, and every other
    # frame in the video is cost with no answer in it. `(lo, hi)` in
    # frames, inclusive; None scans the whole file as before.
    window: tuple[int, int] | None = None,
    # WHERE THE CALLER ALREADY THINKS THE BALL IS, in pixels across.
    # Changes which candidates survive `max_spots`, and nothing else --
    # see the sort below. None keeps the longest-sit ranking.
    near_x: float | None = None,
) -> dict:
    """Every ball that SAT somewhere: where, first seen, last seen.

    A RESTING BALL IS INVISIBLE TO A MOTION DETECTOR. That is the whole
    reason this exists separately. MOG2 calls anything that does not move
    background, so a ball on a tee contributes nothing to it -- the
    motion panel's kept blobs land on sleeves and hats and hat brims and
    never once on the ball, which is sitting there in plain sight. This
    asks the appearance question instead: a small whitish round thing on
    green, in the same pixel, in many frames.

    PEOPLE ARE EXCLUDED, NOT FOLLOWED. Earlier versions anchored the
    search to the golfer's feet, which was the right instinct about the
    wrong thing: shoes and their shadows are what beat a ball in any
    vote, so they must go -- but anchoring to them means one bad guess
    about which player is which moves the whole search. Masking people
    out of the tee box removes the shoes and leaves everything either
    side of them still searchable, and it does not care which golfer is
    which.

    Returns {ok, spots, n_sampled, reason}. Each spot carries `x`, `y`,
    `radius`, `votes`, `first_frame`, `last_frame` and their seconds, so
    "it appeared here and then it went" is a readable sentence rather
    than an inference. Never raises.
    """
    out: dict = {"ok": False, "spots": [], "n_sampled": 0, "reason": None}
    if not HAS_CV:
        out["reason"] = "opencv not installed"
        return out
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        out["reason"] = "could not open video"
        return out
    # Set before the try so the merge below cannot NameError on a scan
    # that fell over partway through.
    _fps = float(fps or 30.0) or 30.0
    gap_frames = max(1, int(confirm_frames)
                     or int(round(float(gap_sec) * _fps)))
    try:
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        _fps = float(fps or cap.get(cv2.CAP_PROP_FPS) or 30.0)
        if _fps <= 1.0:
            _fps = 30.0
        step = max(1, int(round(_fps / max(0.5, float(sample_hz)))))
        fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        angled = bool(roi and float(roi.get("angle") or 0.0))
        crop_roi = roi_bbox_fractions(roi) if angled else roi
        gap_frames = max(step, int(confirm_frames)
                         or int(round(float(gap_sec) * _fps)))
        # [sum_x, sum_y, sum_r, votes, first, last, closed, sx2, sy2]
        #
        # THE SQUARES ARE FOR STILLNESS. A teed ball does not move: every
        # sighting of it lands on the same pixel, give or take the
        # camera's own shake. A shoe under a player waiting to hit
        # shuffles, and a clubhead is only ever briefly in one place --
        # so how far the sightings scatter around their own average
        # separates them, and nothing else here asks that question. Kept
        # as running sums so it costs nothing per sighting.
        clusters: list = []
        f = seen = 0
        w_hi = None
        if window:
            _lo, _hi = int(window[0]), int(window[1])
            if n_frames > 0:
                _hi = min(_hi, n_frames - 1)
            _lo = max(0, min(_lo, _hi))
            # Land on a multiple of `step` so the `f % step` sampling
            # below keeps its phase after the seek; otherwise a window
            # starting at, say, f=1001 samples nothing until it happens
            # to cross a multiple.
            _lo -= _lo % step
            if _lo > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, float(_lo))
            f, w_hi = _lo, _hi
        while True:
            if w_hi is not None and f > w_hi:
                break
            # DECODE ONLY WHAT WE LOOK AT. Nine frames in ten are skipped
            # at this sample rate, and grab() advances the stream without
            # doing the colour conversion read() pays for -- half the
            # cost, for frames whose pixels are never touched.
            if f % step:
                if not cap.grab():
                    break
                f += 1
                continue
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            seen += 1
            pm = people_mask_in_frame(frame) if exclude_people else None
            for (x, y, r) in ball_candidates_in_frame(
                    frame, roi=crop_roi, expect_radius_px=expect_radius_px):
                # The crop was the upright box that CONTAINS the tee
                # box; if the tee box is angled, the corners of that
                # crop are turf nobody tees off.
                if angled and not roi_contains_px(roi, x, y, fw, fh):
                    continue
                if pm is not None:
                    iy, ix = int(round(y)), int(round(x))
                    if (0 <= iy < pm.shape[0] and 0 <= ix < pm.shape[1]
                            and pm[iy, ix]):
                        continue
                for cl in clusters:
                    if cl[6]:
                        continue        # already closed by a gap
                    if (((cl[0] / cl[3] - x) ** 2
                         + (cl[1] / cl[3] - y) ** 2) ** 0.5) <= cluster_px:
                        if (f - cl[5]) > gap_frames:
                            cl[6] = True          # that ball is gone
                            continue
                        cl[0] += x
                        cl[1] += y
                        cl[2] += r
                        cl[3] += 1
                        cl[5] = f
                        cl[7] += x * x
                        cl[8] += y * y
                        break
                else:
                    clusters.append([x, y, r, 1.0, f, f, False,
                                     x * x, y * y])
            f += 1
    except Exception as exc:  # noqa: BLE001
        out["reason"] = f"scan failed: {exc}"
        return out
    finally:
        cap.release()

    spots = [
        {
            "x": int(round(cl[0] / cl[3])), "y": int(round(cl[1] / cl[3])),
            "radius": round(cl[2] / cl[3], 2), "votes": int(cl[3]),
            "first_frame": int(cl[4]), "last_frame": int(cl[5]),
            "first_sec": round(int(cl[4]) / _fps, 2),
            "last_sec": round(int(cl[5]) / _fps, 2),
            "held_sec": round((int(cl[5]) - int(cl[4])) / _fps, 2),
            # HOW FAR THE SIGHTINGS SCATTERED, in pixels. Reported, not
            # gated -- a number nobody has seen on real footage yet
            # should not be deciding anything, and the last time a
            # sensible-sounding gate went in untested it cost real
            # detections. It is here so the table can show a ball at half
            # a pixel beside a shoe at four, and the threshold can then
            # be set from those two columns rather than from reasoning.
            "wobble_px": round(float(
                (max(0.0, cl[7] / cl[3] - (cl[0] / cl[3]) ** 2)
                 + max(0.0, cl[8] / cl[3] - (cl[1] / cl[3]) ** 2)) ** 0.5
            ), 2),
        }
        for cl in clusters if cl[3] >= min_votes
    ]
    # Longest sit first. A teed ball waits while its owner addresses it;
    # a speck that flickers for a second is something else.
    spots.sort(key=lambda z: (-z["held_sec"], -z["votes"]))
    if near_x is not None:
        # THE CALLER KNOWS WHERE TO LOOK, so rank by that instead.
        #
        # This ordering decides which candidates survive the trim, and
        # the trim decides how many get the expensive departure watch.
        # Ranking by how long each SAT is right when nothing is known
        # about the shot -- but the ascent path traced a chain back to a
        # point on the tee line, and the ball it wants is the one
        # nearest that point, which need not be the one that sat
        # longest. Ranking by held_sec and then trimming can therefore
        # throw the answer away before it is ever watched.
        spots.sort(key=lambda z: (abs(int(z["x"]) - int(near_x)),
                                  -z["held_sec"]))
    out["spots"] = spots[:int(max_spots)]

    # IS IT GONE, OR IS SOMETHING STANDING IN FRONT OF IT?
    #
    # The last frame a ball was SEEN is not the frame it left. A golfer
    # addressing it puts a clubhead behind it and their own body over
    # it, and the ball stops being visible while it is still sitting
    # there -- measured on labelled clips, up to 108 frames early, which
    # is two seconds of a swing that had not happened yet.
    #
    # So after the last sighting we keep watching the pixel at full rate
    # and wait for a frame that is BOTH clear of people and empty of
    # ball. That frame is the first honest moment the ball can be called
    # gone. If it reappears instead, the sighting simply continues.
    if out["spots"]:
        _confirm_departures(
            input_path, out["spots"], roi=roi,
            expect_radius_px=expect_radius_px,
            max_frames=confirm_frames, fps=_fps,
            # A WINDOWED SCAN GETS A WINDOWED WATCH. Without this the
            # window bounds only the sampling pass, and the watch below
            # then reads to the end of the file for every spot that
            # keeps being seen -- which is most of them, and which is
            # how a 433-frame window came to cost 25,307 decodes.
            watch_until=(None if not window
                         else int(window[1]) + int(confirm_frames)),
        )
        # MERGE AGAIN, NOW THAT THE FRAMES ARE RIGHT.
        #
        # The gap rule that separates two balls teed on one spot runs
        # during clustering, on 5Hz samples, using whatever the sampler
        # had last seen. The confirm pass then walks each sighting
        # forward at full rate and moves its last frame -- so a pair
        # split on what looked like a long gap can end up 94 frames
        # apart in the table, which is INSIDE the rule they were split
        # by, and reads (correctly) as a bug.
        #
        # Applying the same rule a second time against the corrected
        # frames is what makes the table agree with the sentence printed
        # underneath it.
        _merge_close_sightings(out["spots"], cluster_px=cluster_px,
                               gap_frames=gap_frames, fps=_fps)
    out["n_sampled"] = seen
    out["n_frames"] = n_frames
    out["fps"] = round(_fps, 2)
    out["ok"] = bool(out["spots"])
    out["reason"] = (
        f"{len(out['spots'])} resting-ball candidate(s) across {seen} "
        f"sampled frame(s)" if out["spots"] else
        f"nothing sat still and ball-shaped in {seen} sampled frame(s)"
    )
    return out


def find_rest_spots_by_persistence(
    input_path: Path,
    fps: float | None = None,
    window: tuple[int, int] | None = None,
    n_samples: int = 60,
    # Pass this instead of n_samples to sample at a fixed CADENCE. A
    # fixed count is wrong on a long clip: 60 samples over 52 seconds is
    # one every 0.9s, and a ball that sits for four seconds gets four
    # chances -- fewer than the minimum vote once a body crosses it. At
    # 5Hz the same ball gets twenty.
    sample_hz: float | None = None,
    max_samples: int = 400,
    roi: dict | None = None,
    expect_radius_px: float | None = None,
    cluster_px: float = 6.0,
    min_votes: int = 4,
    max_spots: int = 6,
) -> dict:
    """Where a ball SAT, found across frames instead of within one.

    THE OCCLUSION PROBLEM. This camera is behind the tee and people
    stand and walk between it and the ball. The per-frame detector asks
    "is there a ball in this picture", so a frame with someone in front
    of it is a frame with no ball, and if that is the frame we looked at,
    the ball is simply not found. Measured on a real clip: the ball
    scores 107 against its surroundings when visible and 0 when a body
    crosses it -- the detector is not weak, it is blindfolded.

    But the ball is the one white thing in shot that DOES NOT MOVE. It
    sits for seconds while everything blocking it walks past. So this
    asks a different question -- "what has been a ball at the same pixel,
    across many frames" -- and a body crossing costs it votes rather than
    the answer. On that clip, with 55% of frames occluded, this still
    found the ball at 26 votes of 60.

    A median-of-frames plate was the other candidate and is worse: it
    also erases movers, but it fails hard once the ball is hidden in half
    the samples, where this degrades smoothly.

    IT DOES NOT DECIDE WHICH SPOT IS THE BALL, and must not. Persistence
    is what a tee marker has MORE of than a golf ball -- on that same
    clip the top-voted spot was a static object with 60/60 while the ball
    had 26. What separates them is that the ball leaves and the marker
    does not, which find_departures_at_spot already tests. This finds
    places worth testing; that decides.

    Returns {ok, spots: [{x, y, votes, n_samples, radius}], reason}.
    Never raises.
    """
    out: dict = {"ok": False, "spots": [], "n_samples": 0, "reason": None}
    if not HAS_CV:
        out["reason"] = "opencv not installed"
        return out
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        out["reason"] = "could not open video"
        return out
    try:
        n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        f_lo, f_hi = window if window else (0, max(0, n_frames - 1))
        f_lo = max(0, int(f_lo))
        f_hi = min(max(f_lo + 1, int(f_hi)), max(1, n_frames - 1))
        n = max(4, int(n_samples))
        if sample_hz:
            _fps = float(fps or cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if _fps <= 1.0:
                _fps = 30.0
            n = int(round(((f_hi - f_lo) / _fps) * float(sample_hz))) + 1
            n = max(4, min(n, int(max_samples)))
        idxs = [
            int(round(f_lo + (f_hi - f_lo) * i / float(n - 1)))
            for i in range(n)
        ]
        # (sum_x, sum_y, sum_r, votes) per cluster, merged on the fly so
        # a long window does not hold every detection in memory.
        clusters: list[list[float]] = []
        seen = 0
        for fi in idxs:
            cap.set(cv2.CAP_PROP_POS_FRAMES, fi)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            seen += 1
            for (x, y, r) in ball_candidates_in_frame(
                frame, roi=roi, expect_radius_px=expect_radius_px,
            ):
                for cl in clusters:
                    cx, cy = cl[0] / cl[3], cl[1] / cl[3]
                    if ((cx - x) ** 2 + (cy - y) ** 2) ** 0.5 <= cluster_px:
                        cl[0] += x
                        cl[1] += y
                        cl[2] += r
                        cl[3] += 1
                        cl[4] = max(cl[4], fi)
                        break
                else:
                    clusters.append([x, y, r, 1.0, float(fi)])
    finally:
        cap.release()

    out["n_samples"] = seen
    spots = [
        {
            "x": int(round(cl[0] / cl[3])),
            "y": int(round(cl[1] / cl[3])),
            "radius": round(cl[2] / cl[3], 2),
            "votes": int(cl[3]),
            "n_samples": seen,
            # Same meaning the scan gives its `t`: the last sampled frame
            # this spot still held a ball. The caller walks back from it.
            "last_seen_frame": int(cl[4]),
        }
        for cl in clusters if cl[3] >= min_votes
    ]
    spots.sort(key=lambda z: -z["votes"])
    out["spots"] = spots[:max_spots]
    out["ok"] = bool(out["spots"])
    out["reason"] = (
        f"{len(out['spots'])} spot(s) held a ball across {seen} sampled "
        f"frame(s)"
        + (f", best {out['spots'][0]['votes']} vote(s)" if out["spots"] else "")
        if seen else "no frames could be read"
    )
    return out


def detect_swings_from_ball(
    input_path: Path,
    fps: float | None = None,
    sample_hz: float = 15.0,
    # A TEED BALL SITS. Measured on real clips: the ball rests 11.9s and
    # 26.7s before it is struck, while the false positives -- a shoe on a
    # walking golfer, a bare leg, a tee marker the golfer briefly stood in
    # front of -- rest 1.1s to 1.7s. The gap is an order of magnitude, so
    # this is the cheapest discriminator available and it needs no new
    # machinery.
    min_rest_sec: float = 2.0,
    occlusion_tol_sec: float = 1.5,
    # How long the spot must stay empty for the departure to count as a
    # strike rather than a brief occlusion.
    return_window_sec: float = 2.5,
    min_separation_sec: float = 4.0,
    before_sec: float = 3.5,
    after_sec: float = 5.0,
    # A FLOOR, not the test. Only rules out genuinely dark pixels; the
    # discrimination is done by tophat_min below, which is relative to
    # the surroundings and so does not care what the light is doing.
    white_v_min: int = 80,
    # A golf ball is ACHROMATIC -- measured S~5 in every light. Sunlit
    # skin is S~68. 85 is loose enough for a ball picking up a green cast
    # off the grass, and skin is dealt with precisely by the hue test in
    # _sits_on_grass rather than bluntly here.
    white_s_max: int = 85,
    # How much brighter than its surroundings a ball has to be. Measured
    # response for a real 3px ball is 78-155 across the whole range of
    # daylight, so 40 is a wide margin under the worst case.
    tophat_min: int = 40,
    # Size is expressed in NATIVE PIXELS now, not as a fraction of a
    # working frame whose resolution the caller cannot see. See the size
    # limits in the loop below.
    circularity_min: float = 0.45,
    aspect_max: float = 1.6,
    extent_min: float = 0.5,
    expect_radius_px: float | None = None,
    stationary_tol_frac: float = 0.018,
    roi: dict | None = None,
    # Ask "why was the ball at THIS pixel not found?" -- native px. The
    # blob nearest it is followed through the same gates every other blob
    # goes through, and the gate that turned it away is counted.
    probe_xy: tuple[float, float] | None = None,
    probe_radius_px: float = 25.0,
    debug: dict | None = None,
) -> list[dict]:
    """Find swings by tracking a resting white ball that suddenly departs.

    A real golf shot is the one event that makes a stationary ball leave:
    the ball sits still on the mat, then is struck and vanishes from that
    spot. Practice swings, walk-bys and ball pickups don't produce that
    signature, so counting ball departures gives the correct swing count —
    and hands the ball position + impact frame to the tracer for free.

    v2 — occlusion-tolerant. From behind the golfer the club sole settles
    behind the ball at address and partially (or briefly fully) hides it, so
    the ball is rarely visible cleanly for a full second at a stretch. Two
    changes handle that:
      * circularity_min is relaxed so a partially-occluded *crescent* of the
        ball still counts (the club covering part of it doesn't drop the
        detection), and
      * a track survives being unmatched for up to occlusion_tol_sec (the ball
        flickering behind the moving club) and only DEPARTS after a sustained
        absence longer than that — i.e. the real impact, when it's gone for
        good. Rest is measured as the span (first→last sighting), tolerating
        internal occlusion gaps.

    The caller (produce-debug) then motion-gates departures: only a departure
    that coincides with a swing motion burst counts, which separates "club
    arrived at address" from "ball actually struck".

    Returns the same segment shape as detect_swings_from_motion (plus
    ball_x / ball_y / rest_sec). Empty + a debug reason on any failure;
    never raises.
    """
    if debug is not None:
        debug.update({"reason": None, "method": "ball_departure"})
    if not HAS_CV or not HAS_NP:
        if debug is not None:
            debug["reason"] = "opencv or numpy not installed"
        return []

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        if debug is not None:
            debug["reason"] = "could not open video"
        return []

    samples: list[tuple[float, list[tuple[float, float, float]]]] = []
    frame_shape: tuple[int, int] | None = None
    n_cand_total = 0   # white/round/size-passing blobs before the ROI gate
    n_cand_in_roi = 0  # ... that also fell inside the ROI
    n_drop_shape = 0   # white + right size, but not ball-SHAPED (shoes)
    n_drop_size = 0    # white + ball-shaped, but not the pinned ball size
    n_drop_touch = 0   # ball-like, but not surrounded by grass (skin/shoe)
    # (x, y, inside_box) in native px, for the diagnostic overlay. The
    # flag is the whole point: a ball sitting just OUTSIDE the drawn box
    # and a ball that failed a filter are the same "not found" in the
    # counts and completely different problems.
    sample_cands: list[tuple[int, int, int]] = []
    r_lo = r_hi = None  # the accepted radius window, in native px
    probe = {
        "n_frames": 0, "n_no_blob": 0, "n_accepted": 0,
        "rejected_by": {}, "samples": [], "pixel": [],
    }
    try:
        src_fps = float(fps) if fps else float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if src_fps <= 0:
            src_fps = 30.0
        step = max(1, int(round(src_fps / sample_hz)))
        eff_hz = src_fps / step
        idx = -1
        while True:
            idx += 1
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if idx % step != 0:
                continue
            t = idx / src_fps
            h, w = frame.shape[:2]
            frame_shape = (h, w)
            # SIZE LIMITS IN REAL PIXELS, not as a fraction of whatever
            # the working frame happens to be. When the hole has been
            # calibrated this is the measured ball and a narrow window
            # around it; otherwise it is a generous range derived from
            # the frame height, which still excludes a shoe.
            if expect_radius_px:
                r_lo, r_hi = 0.6 * expect_radius_px, 1.7 * expect_radius_px
            else:
                # 0.006*h is a ~6.5px radius at 1080p -- 13px across,
                # already generous for a ball and well under a shoe.
                r_lo, r_hi = max(0.8, 0.0010 * h), 0.006 * h


            # WORK AT NATIVE RESOLUTION INSIDE THE BOX.
            #
            # This function used to resize every frame to 360p and then
            # ask for blobs of at least 0.00002 of the frame area. On
            # 1080p footage that is a 3x downscale and a 4.6px^2 floor,
            # and a golf ball is ~8px across natively -> 2.7px at 360p
            # -> ~5.6px^2 if it survives the INTER_AREA blend with the
            # grass around it, which it largely does not. The 3x3
            # MORPH_OPEN below then erodes ~1px off every edge, which
            # erases a 2.7px blob and does nothing to a 10px one.
            #
            # So the pipeline was systematically deleting balls and
            # keeping shoes -- not because the thresholds were wrong but
            # because the ball had been thrown away before they ran.
            #
            # Cropping to the box at full resolution is also CHEAPER than
            # resizing the whole frame: the box is a small part of the
            # picture, and it is the only part that can contain a ball.
            if roi:
                _mx = 0.02  # a little margin so a ball on the edge is not clipped
                rx0 = int(max(0, (float(roi.get("x", 0.0)) - _mx) * w))
                ry0 = int(max(0, (float(roi.get("y", 0.0)) - _mx) * h))
                rx1 = int(min(w, (float(roi.get("x", 0.0))
                                  + float(roi.get("w", 1.0)) + _mx) * w))
                ry1 = int(min(h, (float(roi.get("y", 0.0))
                                  + float(roi.get("h", 1.0)) + _mx) * h))
                if rx1 - rx0 < 8 or ry1 - ry0 < 8:
                    rx0, ry0, rx1, ry1 = 0, 0, w, h
                work = frame[ry0:ry1, rx0:rx1]
                ox, oy = rx0, ry0
                # UPSCALE THE CROP. At 720p a ball is 3-4px across and
                # its thresholded core is a 3x3 square: minEnclosingCircle
                # calls that a radius of 1.0, which is under any sane
                # floor, and no shape can be measured from nine pixels.
                # There is no threshold that fixes this -- the geometry
                # is simply not there at that scale.
                #
                # Enlarging the crop puts it back. Cubic interpolation
                # spreads the ball across enough pixels to have a radius
                # and a shape again, and because the box is a small part
                # of a frame this costs almost nothing -- a 222x88 box at
                # 3x is 666x264, far less than the full frame it replaced.
                # Everything downstream divides by `scale`, so the
                # numbers stay in native pixels.
                # Only when the ball is genuinely too small to measure.
                # Enlarging a frame that did not need it buys nothing and
                # costs the artefacts below.
                _want_r = (
                    expect_radius_px if expect_radius_px else 0.0025 * h
                )
                scale = 1.0
                if _want_r < 2.5:
                    scale = float(min(4.0, 4.0 / max(0.5, _want_r)))
                    # LINEAR, not CUBIC. Cubic overshoots at a hard edge,
                    # and the overshoot along a sunlit leg against grass
                    # is exactly a bright, low-saturation pixel -- it
                    # MANUFACTURES white blobs where the picture had a
                    # boundary. Linear cannot overshoot.
                    work = cv2.resize(
                        work, None, fx=scale, fy=scale,
                        interpolation=cv2.INTER_LINEAR,
                    )
            else:
                # No box: the whole frame, but only down to 720 tall.
                # 360 was small enough to erase the thing being looked
                # for.
                scale = 720.0 / h if h > 720 else 1.0
                work = (
                    cv2.resize(
                        frame, (max(1, int(w * scale)), int(h * scale)),
                        interpolation=cv2.INTER_AREA,
                    )
                    if scale != 1.0 else frame
                )
                ox = oy = 0

            hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)
            # BRIGHTER THAN THE GRASS AROUND IT, not brighter than a
            # number. An absolute V floor encodes the lighting of
            # whatever clip it was tuned on: measured on a 3px ball, V is
            # 245 in sun, 192 under cloud, 158 late in the day and 128 in
            # shade. A floor of 170 therefore deletes the ball outright
            # for half the golfing day -- not as a rejection anyone can
            # see in the counts, but by never entering the mask at all.
            #
            # A white top-hat asks the question that survives the light:
            # how much brighter is this than its immediate surroundings.
            # On the same four frames it answers 155/114/96/78 -- always
            # decisive. And because the opening keeps anything LARGER
            # than the kernel, a shoe is flattened by the same operation
            # that keeps the ball, so it suppresses big bright objects
            # for free.
            _ks = int(max(7, min(41, round(6.0 * max(1.0, r_hi * scale)))))
            _ks |= 1  # odd
            _th = cv2.morphologyEx(
                hsv[:, :, 2], cv2.MORPH_TOPHAT,
                cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_ks, _ks)),
            )
            mask = (
                (_th >= int(tophat_min))
                & (hsv[:, :, 1] <= int(white_s_max))
                & (hsv[:, :, 2] >= int(white_v_min))
            ).astype(np.uint8) * 255
            # Denoise WITHOUT eating the ball: at native resolution a ball
            # is several pixels across, so a 3x3 open removes speckle and
            # leaves the ball. It is skipped entirely on a downscaled
            # frame, where it would take the ball with the speckle.
            if scale == 1.0:
                mask = cv2.morphologyEx(
                    mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)
                )
            cnts, _ = cv2.findContours(
                mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )

            cands: list[tuple[float, float, float]] = []
            _probe_best = None  # (dist, ok, reason, meas) nearest the probe
            for c in cnts:
                ok, why, meas = _gate_ball_blob(
                    c, mask, hsv, scale, r_lo, r_hi,
                    circularity_min, aspect_max, extent_min,
                )
                nx = ox + meas["x_work"] / scale
                ny = oy + meas["y_work"] / scale
                # THE PROBE. When the operator has clicked a ball and
                # asked why it was not found, follow the blob nearest
                # that click through the very same gates, and report
                # which one turned it away.
                if probe_xy is not None:
                    _d = ((nx - probe_xy[0]) ** 2 + (ny - probe_xy[1]) ** 2) ** 0.5
                    if _d <= probe_radius_px and (
                        _probe_best is None or _d < _probe_best[0]
                    ):
                        _probe_best = (_d, ok, why, meas)
                if not ok:
                    if why in ("too small", "too big"):
                        n_drop_size += 1
                    elif why == "not surrounded by grass":
                        n_drop_touch += 1
                    elif why not in ("degenerate", "empty"):
                        n_drop_shape += 1
                    continue
                n_cand_total += 1
                # The crop above already IS the box, but it is taken with
                # a margin, so it can still hand back something just
                # outside -- which is exactly the interesting case.
                _in_box = True
                if roi:
                    bx0 = float(roi.get("x", 0.0)) * w
                    by0 = float(roi.get("y", 0.0)) * h
                    bx1 = bx0 + float(roi.get("w", 1.0)) * w
                    by1 = by0 + float(roi.get("h", 1.0)) * h
                    _in_box = (bx0 <= nx <= bx1 and by0 <= ny <= by1)
                if len(sample_cands) < 400:
                    sample_cands.append((int(nx), int(ny), int(_in_box)))
                if not _in_box:
                    continue
                n_cand_in_roi += 1
                cands.append((nx, ny, meas["radius_native_px"]))
            if probe_xy is not None:
                probe["n_frames"] += 1
                if _probe_best is None:
                    # Nothing survived thresholding there at all -- so
                    # report what the PIXELS are, which is the only thing
                    # left to look at.
                    probe["n_no_blob"] += 1
                    _px = int((probe_xy[0] - ox) * scale), int((probe_xy[1] - oy) * scale)
                    if 0 <= _px[1] < hsv.shape[0] and 0 <= _px[0] < hsv.shape[1]:
                        _h, _s_, _v = hsv[_px[1], _px[0]]
                        probe["pixel"].append(
                            {"h": int(_h), "s": int(_s_), "v": int(_v),
                             "tophat": int(_th[_px[1], _px[0]])}
                        )
                else:
                    _d, ok, why, meas = _probe_best
                    if ok:
                        probe["n_accepted"] += 1
                    else:
                        probe["rejected_by"][why] = (
                            probe["rejected_by"].get(why, 0) + 1
                        )
                    if len(probe["samples"]) < 8:
                        probe["samples"].append(
                            dict(meas, t=round(t, 2), accepted=bool(ok),
                                 reason=why, dist_px=round(float(_d), 1))
                        )
            samples.append((t, cands))
    finally:
        cap.release()

    if not samples or frame_shape is None:
        if debug is not None and not debug.get("reason"):
            debug["reason"] = "no usable frames"
        return []

    h, w = frame_shape
    tol = stationary_tol_frac * float((h * h + w * w) ** 0.5)
    tracks: list[dict] = []
    departures: list[tuple[float, float, float, float]] = []  # (t, x, y, rest_dur)

    for t, cands in samples:
        used: set[int] = set()
        for tr in tracks:
            if not tr["alive"]:
                continue
            best, bestd = None, tol
            for ci, (cx, cy, _r) in enumerate(cands):
                if ci in used:
                    continue
                d = ((cx - tr["x"]) ** 2 + (cy - tr["y"]) ** 2) ** 0.5
                if d < bestd:
                    bestd, best = d, ci
            if best is not None:
                cx, cy, _r = cands[best]
                used.add(best)
                tr["x"] = 0.7 * tr["x"] + 0.3 * cx
                tr["y"] = 0.7 * tr["y"] + 0.3 * cy
                tr["last_t"] = t
                tr["hits"] += 1
            elif t - tr["last_t"] >= occlusion_tol_sec:
                rest_dur = tr["last_t"] - tr["first_t"]
                if rest_dur >= min_rest_sec:
                    departures.append((tr["last_t"], tr["x"], tr["y"], rest_dur))
                tr["alive"] = False
        for ci, (cx, cy, _r) in enumerate(cands):
            if ci in used:
                continue
            tracks.append(
                {"x": cx, "y": cy, "first_t": t, "last_t": t, "hits": 1, "alive": True}
            )

    # IT LEFT AND IT DID NOT COME BACK.
    #
    # A struck ball is gone for good. Everything else that "departs" is
    # really just briefly hidden: a tee marker the golfer walked in front
    # of is still sitting there ten frames later, and its track only died
    # because nothing matched it for a moment. Checking the spot AFTER
    # the departure separates the two with no new detection work -- the
    # samples are already in hand.
    _returned = 0
    _permanent: list[tuple[float, float, float, float]] = []
    for d in departures:
        t_dep, dx, dy, _rest = d
        # A WINDOW, not the rest of the clip. The golfer re-tees in the
        # same footprint a few seconds later, and that second ball is a
        # new shot, not the first one coming back. What is being excluded
        # is the thing that reappears almost immediately -- a marker the
        # golfer stepped in front of, back in view within a second.
        came_back = any(
            ((cx - dx) ** 2 + (cy - dy) ** 2) ** 0.5 < tol
            for t, cands in samples
            if t_dep + 0.3 < t <= t_dep + return_window_sec
            for cx, cy, _r in cands
        )
        if came_back:
            _returned += 1
            continue
        _permanent.append(d)
    departures = _permanent

    departures.sort(key=lambda d: d[0])
    kept: list[tuple[float, float, float, float]] = []
    for d in departures:
        if kept and d[0] - kept[-1][0] < min_separation_sec:
            if d[3] > kept[-1][3]:
                kept[-1] = d
            continue
        kept.append(d)

    duration = samples[-1][0]
    segments: list[dict] = []
    for t_dep, x, y, rest_dur in kept:
        conf = "high" if rest_dur >= 1.5 else ("medium" if rest_dur >= 0.8 else "low")
        segments.append(
            {
                "peak_time_sec": float(t_dep),
                "start_sec": float(max(0.0, t_dep - before_sec)),
                "end_sec": float(min(duration, t_dep + after_sec)),
                "confidence": conf,
                "ball_x": float(x),
                "ball_y": float(y),
                "rest_sec": round(float(rest_dur), 2),
            }
        )

    log.info(
        "ai_tracer: detect_swings_from_ball — %d departures (raw=%d) "
        "duration=%.1fs hz=%.1f",
        len(kept), len(departures), duration, eff_hz,
    )
    n_rested = sum(
        1 for tr in tracks if (tr["last_t"] - tr["first_t"]) >= min_rest_sec
    )
    if debug is not None:
        debug.update(
            {
                "eff_hz": float(eff_hz),
                "duration_sec": float(duration),
                "n_departures": len(kept),
                "n_raw_departures": len(departures),
                "n_returned": _returned,
                # Diagnostics — where detection fell down when nothing is found:
                #   n_cand_total 0  -> ball not passing white/size filter
                #   in_roi 0        -> ball outside the drawn box
                #   n_rested 0      -> nothing held still >= min_rest_sec
                "n_cand_total": n_cand_total,
                "n_cand_in_roi": n_cand_in_roi,
                # Shoes and other white-but-wrong-shaped blobs, counted so
                # "it found nothing" can be told apart from "it threw the
                # ball away as the wrong shape".
                "n_drop_shape": n_drop_shape,
                "n_drop_size": n_drop_size,
                "n_drop_touch": n_drop_touch,
                "expect_radius_px": expect_radius_px,
                "accept_radius_px": (
                    [round(r_lo, 2), round(r_hi, 2)]
                    if r_lo is not None else None
                ),
                "native_scan": bool(roi),
                "probe": probe if probe_xy is not None else None,
                "work_scale": round(float(scale), 2) if r_lo is not None else None,
                "n_tracks": len(tracks),
                "n_rested": n_rested,
                "min_rest_sec": float(min_rest_sec),
                "roi": roi,
                "sample_cands": sample_cands,
                "departures": [
                    {
                        "t": round(float(t), 2),
                        "x": round(float(x)),
                        "y": round(float(y)),
                        "rest_sec": round(float(rd), 2),
                    }
                    for t, x, y, rd in kept
                ],
            }
        )
    return segments


def compute_motion_trace(
    input_path: Path,
    fps: float | None = None,
    target_hz: float = 30.0,
    sample_height: int = 180,
    smooth_sec: float = 0.12,
    motion_ratio: float = 4.0,
    max_pts: int = 900,
) -> dict | None:
    """Full-rate motion trace for the DEBUG chart only.

    Same mean-pixel-difference signal as detect_swings_from_motion, but
    sampled at target_hz (default the full 30 Hz) instead of 10 Hz, so a
    ~33 ms downswing peak can't fall between samples and get aliased away —
    which made physically-identical swings plot at wildly different heights.
    Returns {series, hz, duration_sec, median, threshold} for plotting, or
    None if it can't run. Does not affect swing detection.
    """
    if not HAS_CV or not HAS_NP:
        return None
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        return None
    try:
        src_fps = float(fps) if fps else float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if src_fps <= 0:
            src_fps = 30.0
        step = max(1, int(round(src_fps / target_hz)))
        eff_hz = src_fps / step
        diffs: list[float] = []
        prev = None
        idx = -1
        while True:
            idx += 1
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if idx % step != 0:
                continue
            h, w = frame.shape[:2]
            if h > sample_height:
                sc = sample_height / float(h)
                frame = cv2.resize(
                    frame, (max(1, int(w * sc)), sample_height),
                    interpolation=cv2.INTER_AREA,
                )
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if prev is not None:
                diffs.append(float(cv2.absdiff(gray, prev).mean()))
            prev = gray
    finally:
        cap.release()

    if len(diffs) < 4:
        return None
    motion = np.asarray(diffs, dtype=np.float32)
    win = max(1, int(round(smooth_sec * eff_hz)))
    if 1 < win < motion.size:
        motion = np.convolve(motion, np.ones(win, np.float32) / win, mode="same")
    median = float(np.median(motion)) or 1e-6
    threshold = median * motion_ratio
    duration = (len(diffs) - 1) / eff_hz if eff_hz > 0 else 0.0
    series = motion
    if series.size > max_pts:
        b = int(np.ceil(series.size / max_pts))
        pad = (-series.size) % b
        if pad:
            series = np.concatenate([series, np.full(pad, series[-1], series.dtype)])
        series = series.reshape(-1, b).max(axis=1)
    return {
        "series": [round(float(v), 4) for v in series],
        "hz": float(eff_hz),
        "duration_sec": float(duration),
        "median": float(median),
        "threshold": float(threshold),
    }


def detect_swings_from_audio(
    input_path: Path,
    fps: float | None = None,
    min_separation_sec: float = 6.0,
    before_impact_sec: float = 4.5,
    after_impact_sec: float = 9.0,
    min_peak_ratio: float = 6.0,
    highpass_hz: float = 1500.0,
    max_attack_sec: float = 0.030,
    absolute_threshold_floor: float = 0.001,
    debug: dict | None = None,
    _cache_out: dict | None = None,
) -> list[dict]:
    """Find every club-on-ball impact in a long video by scanning its
    audio for sharp transients, then return one swing window per
    impact.

    Returns a list of segment dicts shaped like the manual-segments
    JSON the long-upload endpoint already accepts, but with no
    hole_number filled in (caller assigns those):

        [
          {
            "peak_time_sec": float,
            "start_sec": float,        # max(0, peak - before_impact_sec)
            "end_sec": float,          # min(duration, peak + after_impact_sec)
            "ratio": float,            # peak / median envelope
            "confidence": "high" | "medium" | "low",
          },
          ...
        ]

    Empty list when no audio, no peaks above threshold, or ffmpeg /
    numpy unavailable. Never raises.
    """
    if debug is not None:
        debug.update({
            "reason": None,
            "min_peak_ratio_used": float(min_peak_ratio),
            "min_separation_sec": float(min_separation_sec),
            "highpass_hz_used": float(highpass_hz),
            "max_attack_sec_used": float(max_attack_sec),
        })

    if not HAS_NP or shutil.which("ffmpeg") is None:
        log.info("ai_tracer: detect_swings_from_audio — missing numpy / ffmpeg")
        if debug is not None:
            debug["reason"] = "numpy or ffmpeg not installed"
        return []
    # High-pass before envelope extraction: a club-on-ball strike has
    # most of its energy > 1.5 kHz (the sharp 'crack'). Voices peak
    # 200-2 kHz, train rumble / wind / engine noise sit below 200 Hz.
    # Filtering at 1.5 kHz collapses those false-positive sources
    # while preserving the impact transient.
    audio_filter_args: list[str] = []
    if highpass_hz and highpass_hz > 0:
        audio_filter_args = ["-af", f"highpass=f={float(highpass_hz)}"]
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-v", "error",
                "-i", str(input_path),
                "-vn", "-ac", "1",
                "-ar", str(AUDIO_SAMPLE_RATE),
                *audio_filter_args,
                "-f", "s16le", "-",
            ],
            capture_output=True, timeout=120, check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        log.warning("ai_tracer: detect_swings ffmpeg failed: %s", exc)
        if debug is not None:
            debug["reason"] = f"ffmpeg failed: {exc}"
        return []
    if proc.returncode != 0 or not proc.stdout:
        log.info(
            "ai_tracer: detect_swings — no audio (rc=%d, stderr=%s)",
            proc.returncode,
            proc.stderr.decode("utf-8", "ignore")[:120],
        )
        if debug is not None:
            debug["reason"] = "no audio stream"
        return []
    samples = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        if debug is not None:
            debug["reason"] = "empty audio buffer"
        return []
    duration_sec = float(samples.size) / AUDIO_SAMPLE_RATE
    win = max(1, int(AUDIO_SAMPLE_RATE * AUDIO_ENVELOPE_WINDOW_MS / 1000.0))
    if samples.size <= win:
        if debug is not None:
            debug["reason"] = f"audio shorter than envelope window ({win} samples)"
        return []
    kernel = np.ones(win, dtype=np.float32) / float(win)
    envelope = np.convolve(np.abs(samples), kernel, mode="same")
    median = float(np.median(envelope))
    # Expose raw audio data to callers that need it for further signal
    # analysis (e.g. detect_swings_combined's ring-out / spectral checks).
    if _cache_out is not None:
        _cache_out["envelope"] = envelope
        _cache_out["samples"] = samples
        _cache_out["sr"] = int(AUDIO_SAMPLE_RATE)
        _cache_out["median"] = float(median)
        _cache_out["duration_sec"] = duration_sec
    raw_threshold = median * min_peak_ratio
    # Safety net for nearly-silent clips: without this, a clip with
    # almost no audio would have a tiny median and any digital noise
    # spike would become a huge ratio. The default (0.001) almost
    # never binds on a real recording but prevents nonsense on empty
    # ones. 0.02 (the old value) was tuned for un-filtered audio
    # where median ~ 0.013; with the 1.5 kHz high-pass it drops to
    # ~0.003 and the floor would dominate the ratio knob.
    threshold = max(raw_threshold, float(absolute_threshold_floor))
    threshold_floor_hit = threshold > raw_threshold
    min_sep = int(min_separation_sec * AUDIO_SAMPLE_RATE)
    if debug is not None:
        debug.update({
            "duration_sec": round(duration_sec, 2),
            "median_envelope": median,
            "threshold": threshold,
            "threshold_floor": float(absolute_threshold_floor),
            "threshold_floor_hit": threshold_floor_hit,
        })

    # Two-pass peak finder. First pass: every local maximum above
    # threshold. Second pass: greedy non-max suppression within
    # min_separation — keep the loudest peak in each cluster.
    above = envelope > threshold
    n = envelope.size
    # Raw peaks tagged with attack time: (pos, peak_value, attack_sec,
    # passes_attack). Attack time = (peak_pos - last sample below the
    # attack reference within a look-back window) / sample_rate. A
    # real club-on-ball impact rises from noise to peak in < 20 ms.
    #
    # DO NOT EXPECT THIS TO REJECT TALKING. This comment used to claim
    # voices "ramp up over 50+ ms", and that is true of speech only
    # until the 1.5 kHz high-pass above has run. The filter strips the
    # vowels -- the slow, low-frequency, genuinely sustained part --
    # and leaves the consonants, which are plosives and sibilants and
    # impulsive by construction. Measured on upload 1258 (back tees):
    # two real swings attack in 6.7-8.8 ms and 5.3-9.4 ms, and the
    # people talking at 52.14s and 58.41s attack in 7.7-13.7 ms. The
    # two are indistinguishable by rise time.
    #
    # The frequency filter and the shape filter therefore work against
    # each other: the first one exists to remove voices, and it hands
    # the second one exactly the sharp part of them. On that clip only
    # AMPLITUDE separated swing from speech (x30.0 and x9.7 against
    # x7.2, x6.8 and x5.1), which is min_peak_ratio's job, not this
    # filter's. What this filter still earns its place for is rumble,
    # wind and engine noise, which stay sustained in any band.
    #
    # THE REFERENCE MUST SIT ABOVE THE NOISE FLOOR, and for five
    # months it did not. It was a flat `0.10 * peak`: a fraction of
    # the PEAK, compared against an envelope whose floor is ABSOLUTE.
    # So how measurable a strike was depended on how loud it was --
    #
    #   x30 strike -> reference 3.0x median, well clear of the floor,
    #                 crossing found, attack 7 ms, kept
    #   x9.7 strike -> reference 0.97x median, i.e. AT the floor. An
    #                 envelope essentially never dips below its own
    #                 median inside the 90 ms window, so no crossing
    #                 was found and the peak was scored
    #                 `attack_lookback + 1` and dropped as "sustained".
    #
    # The filter was rejecting impacts for being QUIET, not for being
    # slow, and silently: both outcomes produced the same number. Upload
    # 1258 (back tees) is the case that exposed it -- two real swings,
    # the x30 kept and the x9.7 dropped, and EVERY rejected peak in the
    # readout reported exactly 90.0 ms. One value, never a spread, is
    # what a failure sentinel looks like and what a measurement does
    # not. tools/audio_attack_test.py holds the shape constant and
    # varies only amplitude, so this cannot regress unnoticed.
    #
    # Floor the reference at AUDIO_ATTACK_NOISE_MULT x median. A loud
    # peak is unaffected (0.10 * v already clears it); a quiet one
    # measures the rise from just above the ambience, which is the
    # thing the filter was always trying to ask about. A genuinely
    # sustained sound still never crosses, so it is still rejected --
    # now for the right reason.
    max_attack_samples = max(1, int(max_attack_sec * AUDIO_SAMPLE_RATE))
    attack_lookback = max(win, max_attack_samples * 3)
    # THE VALUE THAT MEANS "NO ANSWER", named so the readout can say so.
    # It used to be printed as though it were a measurement, which is
    # how a filter rejecting quiet strikes went unnoticed: every drop
    # showed the same 90.0 ms and nobody reads one number as a tell.
    attack_sentinel_sec = float(attack_lookback + 1) / float(AUDIO_SAMPLE_RATE)
    raw_peaks: list[tuple[int, float, float, bool]] = []
    for i in range(5, n - 5):
        if not above[i]:
            continue
        v = float(envelope[i])
        if not (
            v >= envelope[i - 1] and v >= envelope[i + 1]
            and v >= envelope[i - 3] and v >= envelope[i + 3]
            and v >= envelope[i - 5] and v >= envelope[i + 5]
        ):
            continue
        attack_sec = _attack_at(envelope, i, v, median, attack_lookback)
        passes_attack = attack_sec <= max_attack_sec
        raw_peaks.append((i, v, attack_sec, passes_attack))

    n_raw = len(raw_peaks)
    attack_filtered = [(p, v) for p, v, _a, ok in raw_peaks if ok]
    if debug is not None:
        debug["n_raw_peaks"] = n_raw
        debug["n_after_attack"] = len(attack_filtered)
    if not attack_filtered:
        log.info(
            "ai_tracer: detect_swings — %d raw peaks, 0 passed attack filter "
            "(<= %dms); median=%.4f threshold=%.4f",
            n_raw, int(max_attack_sec * 1000), median, threshold,
        )
        if debug is not None:
            # NOTHING CLEARED THE GATE AT ALL -> SAY HOW CLOSE IT CAME.
            # The gated sweep looks only where `above` is true, so this
            # case produced no peaks and the readout could say only
            # that the bar was not met. "The loudest thing in this clip
            # was x2.9" and "the loudest was x3.9" call for completely
            # different actions -- one is a gate to lower, the other is
            # a microphone to go and look at -- and the old line could
            # not tell them apart. Asked for from the field: "can we
            # show where the peak was and the xaudio at the peak? even
            # if it doesn't meet the threshold."
            _loudest = None
            if not n_raw and median > 0:
                _bg = []
                for _i in _loudest_maxima(
                        envelope, k=8,
                        min_gap=max(1, int(0.25 * AUDIO_SAMPLE_RATE))):
                    _v = float(envelope[_i])
                    _a = _attack_at(envelope, _i, _v, median,
                                    attack_lookback)
                    _bg.append({
                        "peak_sec": round(_i / float(AUDIO_SAMPLE_RATE), 2),
                        "ratio": round(_v / median, 2),
                        "attack_ms": round(_a * 1000, 1),
                        "attack_measured": _a < attack_sentinel_sec - 1e-9,
                    })
                debug["below_gate_peaks"] = _bg
                if _bg:
                    _loudest = max(_bg, key=lambda q: q["ratio"])
                    debug["loudest_ratio"] = _loudest["ratio"]
                    debug["loudest_sec"] = _loudest["peak_sec"]
            debug["reason"] = (
                f"{n_raw} raw peak(s) but none had attack <= {int(max_attack_sec*1000)}ms"
                if n_raw else
                (f"nothing reached the ×{min_peak_ratio} gate — the loudest "
                 f"was ×{_loudest['ratio']} at {_loudest['peak_sec']}s, so a "
                 f"gate under ×{_loudest['ratio']} would have caught it "
                 f"(noise floor={median:.4f}, gate={threshold:.4f})"
                 if _loudest else
                 f"no local maxima above threshold (median={median:.4f}, "
                 f"threshold={threshold:.4f}, min_peak_ratio={min_peak_ratio})")
            )
            debug["n_after_nms"] = 0
            # Surface raw peaks anyway so the operator can see why they
            # all failed (which were too slow).
            top = sorted(raw_peaks, key=lambda t: -t[1])[:15]
            top_sorted_by_time = sorted(top, key=lambda t: t[0])
            debug["top_peaks"] = [
                {
                    "peak_sec": round(pos / float(AUDIO_SAMPLE_RATE), 2),
                    "ratio": round(float(v) / median, 2) if median > 0 else None,
                    "attack_ms": round(a * 1000, 1),
                    "attack_measured": a < attack_sentinel_sec - 1e-9,
                    "passes_attack": ok,
                    "kept": False,
                }
                for pos, v, a, ok in top_sorted_by_time
            ]
        return []

    # Sort by amplitude desc, then walk; for each candidate peak, if
    # we haven't already accepted a peak within ±min_sep samples, take
    # this one.
    attack_filtered.sort(key=lambda t: -t[1])
    accepted_positions: list[int] = []
    for pos, _v in attack_filtered:
        if any(abs(pos - acc) < min_sep for acc in accepted_positions):
            continue
        accepted_positions.append(pos)
    accepted_positions.sort()

    if debug is not None:
        kept_set = set(accepted_positions)
        # Top 15 from ALL raw peaks (including attack-rejected) so the
        # operator can see which were dropped for being too slow vs.
        # which survived through NMS.
        top = sorted(raw_peaks, key=lambda t: -t[1])[:15]
        top_sorted_by_time = sorted(top, key=lambda t: t[0])
        debug["n_after_nms"] = len(accepted_positions)
        debug["top_peaks"] = [
            {
                "peak_sec": round(pos / float(AUDIO_SAMPLE_RATE), 2),
                "ratio": round(float(v) / median, 2) if median > 0 else None,
                "attack_ms": round(a * 1000, 1),
                "attack_measured": a < attack_sentinel_sec - 1e-9,
                "passes_attack": ok,
                "kept": pos in kept_set,
            }
            for pos, v, a, ok in top_sorted_by_time
        ]

    # THE ATTACK TRAVELS WITH THE SWING, not only with the rejected
    # peaks in `debug`. It is the measurement that separates a strike
    # from range noise on this course -- confirmed strikes rise in
    # 9-14 ms, the false positives in 22-27 ms -- so the operator
    # reading a detected swing needs it beside the ratio, and tuning
    # max_attack_ms from the ratio alone is guesswork.
    attack_by_pos = {pos: (a, ok) for pos, _v, a, ok in raw_peaks}

    segments: list[dict] = []
    for pos in accepted_positions:
        peak_t = pos / float(AUDIO_SAMPLE_RATE)
        peak_value = float(envelope[pos])
        ratio = (peak_value / median) if median > 0 else float("inf")
        _a, _ok = attack_by_pos.get(pos, (None, None))
        if ratio >= 15:
            conf = "high"
        elif ratio >= 8:
            conf = "medium"
        else:
            conf = "low"
        segments.append({
            "peak_time_sec": float(peak_t),
            "start_sec": max(0.0, peak_t - before_impact_sec),
            "end_sec": min(duration_sec, peak_t + after_impact_sec),
            "ratio": float(ratio) if ratio != float("inf") else None,
            "confidence": conf,
            "attack_ms": (round(_a * 1000, 1) if _a is not None else None),
            # False means the rise never crossed the reference, so this
            # is "could not measure", not "measured as slow" -- a
            # distinction that once hid a filter dropping quiet strikes.
            "attack_measured": (None if _a is None
                                else _a < attack_sentinel_sec - 1e-9),
            "max_attack_ms": round(max_attack_sec * 1000, 1),
        })
    log.info(
        "ai_tracer: detect_swings — %d swing windows from audio "
        "(duration=%.1fs median=%.4f threshold=%.4f)",
        len(segments), duration_sec, median, threshold,
    )
    return segments


def _build_motion_array(
    input_path: Path,
    fps: float | None = None,
    sample_height: int = 180,
    target_hz: float = 10.0,
) -> "tuple[np.ndarray | None, float, float, float]":
    """Decode a video at low resolution and return a smoothed frame-diff
    motion timeseries.

    Returns ``(motion_array, effective_hz, median_motion, duration_sec)``.
    Returns ``(None, 0.0, 0.0, 0.0)`` when opencv / numpy is unavailable
    or the video cannot be opened.  Never raises.

    The returned array is the same signal used internally by
    detect_swings_from_motion, factored out so that
    detect_swings_combined can index into it directly for per-candidate
    signal checks without running the full motion detector again.
    """
    if not HAS_CV or not HAS_NP:
        return None, 0.0, 0.0, 0.0
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        return None, 0.0, 0.0, 0.0
    try:
        src_fps = float(fps) if fps else float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if src_fps <= 0:
            src_fps = 30.0
        step = max(1, int(round(src_fps / target_hz)))
        effective_hz = src_fps / step
        diffs: list[float] = []
        prev_gray = None
        idx = -1
        while True:
            idx += 1
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if idx % step != 0:
                continue
            h, w = frame.shape[:2]
            if h > sample_height:
                scale = sample_height / float(h)
                new_w = max(1, int(round(w * scale)))
                frame = cv2.resize(
                    frame, (new_w, sample_height), interpolation=cv2.INTER_AREA
                )
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if prev_gray is not None:
                d = cv2.absdiff(gray, prev_gray)
                diffs.append(float(d.mean()))
            prev_gray = gray
    finally:
        cap.release()

    if len(diffs) < 4:
        return None, 0.0, 0.0, 0.0
    motion = np.asarray(diffs, dtype=np.float32)
    smooth_win = max(1, int(round(0.3 * effective_hz)))
    if smooth_win > 1 and smooth_win < motion.size:
        kernel = np.ones(smooth_win, dtype=np.float32) / float(smooth_win)
        motion = np.convolve(motion, kernel, mode="same")
    median = float(np.median(motion))
    if median <= 1e-6:
        median = 1e-6
    duration_sec = (len(diffs) - 1) / effective_hz if effective_hz > 0 else 0.0
    return motion, float(effective_hz), median, duration_sec


def detect_swings_combined(
    input_path: Path,
    fps: float | None = None,
    audio_min_peak_ratio: float = SWING_AUDIO_MIN_PEAK_RATIO,
    motion_ratio: float = 2.0,
    pair_window_sec: float = 3.0,
    before_impact_sec: float = 4.5,
    after_impact_sec: float = 9.0,
    audio_max_rise_ms: float = SWING_AUDIO_MAX_RISE_MS,
    audio_max_duration_ms: float = SWING_AUDIO_MAX_DURATION_MS,
    audio_min_spectral_centroid_hz: float = SWING_AUDIO_MIN_SPECTRAL_CENTROID_HZ,
    backswing_window_s: float = SWING_BACKSWING_WINDOW_S,
    followthrough_window_s: float = SWING_FOLLOWTHROUGH_WINDOW_S,
    min_motion_ratio_at_impact: float = SWING_MIN_MOTION_RATIO,
    motion_floor_ratio: float = SWING_MOTION_FLOOR_RATIO,
    debug: dict | None = None,
) -> list[dict]:
    """4-signal heuristic swing detector.

    Each audio candidate is evaluated against four independent gates.
    All hard gates must pass for an event to be accepted. Every
    candidate's per-signal outcome is logged so failures are easy to
    diagnose from server logs or the ``debug`` dict.

    Gate 1 — Sharp audio transient
        1a. Attack (rise time) ≤ audio_max_rise_ms.  This is already
            enforced upstream by detect_swings_from_audio's built-in
            attack filter, so only candidates that cleared it arrive
            here.  The gate is recorded as always-OK in the report.
        1b. Ring-out duration ≤ audio_max_duration_ms.  After the
            envelope peak, we measure how long the envelope stays above
            20 % of the peak value.  A real "thwack" decays in < 150 ms;
            a ball dropped on a hard floor, a hand clap, or voice
            sustains longer.
        1c. Spectral centroid ≥ audio_min_spectral_centroid_hz (Hz).
            Computed via rfft on the 100 ms window around the peak
            (after the 1.5 kHz high-pass already applied).  Club-on-ball
            is broadband; footsteps / clothing rustle / low thuds sit
            below 2.5 kHz.  Set audio_min_spectral_centroid_hz=0 to
            disable this sub-gate.

    Gate 2 — Motion at impact
        The raw frame-diff signal at the audio peak timestamp must be
        ≥ min_motion_ratio_at_impact × clip_median_motion.  A ball drop
        produces almost zero motion at the moment of the sound; a real
        swing produces a large spike.

    Gate 3 — Backswing + follow-through
        Mean motion in the window [peak − backswing_window_s, peak]
        must be ≥ motion_floor_ratio × clip_median AND mean motion in
        [peak, peak + followthrough_window_s] must also clear that
        floor.  Ensures the event is a true arc, not a sudden audio
        transient from something off-screen or a single-frame camera bump.

    Gate 4 — Person in swing zone (soft / log-only)
        Checks whether the audio peak falls inside a motion burst from
        detect_swings_from_motion (within ±pair_window_sec).  Logged but
        NOT a hard rejection gate — no person-tracking is available yet,
        so this is a best-effort coarse spatial sanity check.

    Motion-only fallback
        Activated only when audio detection returns zero candidates
        (quiet mic, no audio track, lossy codec stripped audio, etc.).
        Motion bursts from detect_swings_from_motion are passed through
        a lightweight Gate 3 check (burst duration covers backswing and
        follow-through windows) and returned.  This path is kept strictly
        separate from the 4-signal path so the two strategies don't
        interfere.
    """
    log.info(
        "ai_tracer: detect_swings_combined — tunables: "
        "audio_min_peak_ratio=%.1f audio_max_rise_ms=%.0f "
        "audio_max_duration_ms=%.0f audio_min_spectral_centroid_hz=%.0f "
        "backswing_window_s=%.2f followthrough_window_s=%.2f "
        "min_motion_ratio_at_impact=%.1f motion_floor_ratio=%.1f "
        "pair_window_sec=%.1f before_impact_sec=%.1f after_impact_sec=%.1f",
        audio_min_peak_ratio, audio_max_rise_ms,
        audio_max_duration_ms, audio_min_spectral_centroid_hz,
        backswing_window_s, followthrough_window_s,
        min_motion_ratio_at_impact, motion_floor_ratio,
        pair_window_sec, before_impact_sec, after_impact_sec,
    )

    audio_debug: dict = {}
    motion_debug: dict = {}
    audio_cache: dict = {}

    # ── Source 1: audio candidates ────────────────────────────────────
    audio_windows = detect_swings_from_audio(
        input_path,
        fps=fps,
        min_peak_ratio=audio_min_peak_ratio,
        max_attack_sec=audio_max_rise_ms / 1000.0,
        before_impact_sec=before_impact_sec,
        after_impact_sec=after_impact_sec,
        debug=audio_debug,
        _cache_out=audio_cache,
    )

    # ── Source 2: motion burst list (for Gate 4 / fallback) ───────────
    motion_windows = detect_swings_from_motion(
        input_path,
        fps=fps,
        motion_ratio=motion_ratio,
        debug=motion_debug,
    )

    # ── Source 3: raw motion timeseries (for Gates 2 & 3) ────────────
    motion_array, motion_hz, motion_median, _motion_dur = _build_motion_array(
        input_path, fps=fps, sample_height=180,
    )

    # Unpack audio cache (populated by detect_swings_from_audio via _cache_out)
    envelope: "np.ndarray | None" = audio_cache.get("envelope")
    raw_samples: "np.ndarray | None" = audio_cache.get("samples")
    audio_sr: int = int(audio_cache.get("sr", AUDIO_SAMPLE_RATE))

    # ── 4-signal evaluation of each audio candidate ───────────────────
    accepted_windows: list[dict] = []
    candidate_reports: list[dict] = []
    # Tally how many candidates each hard gate killed (a single candidate
    # can fail multiple gates; all are counted independently).
    rejection_counts: dict[str, int] = {
        "audio_transient": 0,
        "motion_intensity": 0,
        "backswing": 0,
        "followthrough": 0,
    }

    for aw in audio_windows:
        peak_t = aw.get("peak_time_sec")
        if peak_t is None:
            continue
        peak_t = float(peak_t)

        report: dict = {
            "peak_sec": round(peak_t, 2),
            "audio_ratio": round(float(aw.get("ratio") or 0.0), 1),
        }

        # Gate 1a — attack (pre-filtered; always True here) ──────────
        report["s1a_attack_ok"] = True

        # Gate 1b — ring-out duration ─────────────────────────────────
        s1b_duration_ok: bool = True
        ring_out_ms: float | None = None
        if envelope is not None and audio_sr > 0:
            pk_s = max(0, min(int(round(peak_t * audio_sr)), len(envelope) - 1))
            pk_val = float(envelope[pk_s])
            ring_threshold = pk_val * 0.20
            look_ahead = min(len(envelope), pk_s + int(0.350 * audio_sr))
            ring_end = pk_s
            for k in range(pk_s, look_ahead):
                if float(envelope[k]) >= ring_threshold:
                    ring_end = k
            ring_out_ms = (ring_end - pk_s) / float(audio_sr) * 1000.0
            if audio_max_duration_ms > 0:
                s1b_duration_ok = ring_out_ms <= audio_max_duration_ms
        report["s1b_ring_out_ms"] = (
            round(ring_out_ms, 1) if ring_out_ms is not None else None
        )
        report["s1b_duration_ok"] = s1b_duration_ok

        # Gate 1c — spectral centroid (broadband check) ───────────────
        s1c_broadband_ok: bool = True
        spectral_centroid_hz: float | None = None
        if (
            raw_samples is not None
            and HAS_NP
            and audio_sr > 0
            and audio_min_spectral_centroid_hz > 0
        ):
            hw = int(0.050 * audio_sr)
            s0 = max(0, int(round(peak_t * audio_sr)) - hw)
            s1_ = min(len(raw_samples), int(round(peak_t * audio_sr)) + hw)
            window = raw_samples[s0:s1_]
            if window.size >= 8:
                magnitudes = np.abs(np.fft.rfft(window))
                freqs = np.fft.rfftfreq(window.size, d=1.0 / audio_sr)
                denom = float(np.sum(magnitudes)) + 1e-10
                spectral_centroid_hz = float(np.sum(freqs * magnitudes) / denom)
                s1c_broadband_ok = spectral_centroid_hz >= audio_min_spectral_centroid_hz
        report["s1c_spectral_centroid_hz"] = (
            round(spectral_centroid_hz, 0)
            if spectral_centroid_hz is not None else None
        )
        report["s1c_broadband_ok"] = s1c_broadband_ok

        # Gate 2 — motion magnitude at impact ─────────────────────────
        s2_motion_ok: bool = True
        motion_at_impact_ratio: float | None = None
        if motion_array is not None and motion_hz > 0 and motion_median > 0:
            m_idx = max(0, min(
                int(round(peak_t * motion_hz)), len(motion_array) - 1
            ))
            motion_at_impact_ratio = float(motion_array[m_idx]) / motion_median
            s2_motion_ok = motion_at_impact_ratio >= min_motion_ratio_at_impact
        report["s2_motion_at_impact_ratio"] = (
            round(motion_at_impact_ratio, 2)
            if motion_at_impact_ratio is not None else None
        )
        report["s2_motion_ok"] = s2_motion_ok

        # Gate 3a — backswing motion ───────────────────────────────────
        s3a_backswing_ok: bool = True
        backswing_mean_ratio: float | None = None
        if motion_array is not None and motion_hz > 0 and motion_median > 0:
            bs_end = max(0, int(round(peak_t * motion_hz)))
            bs_start = max(0, int(round((peak_t - backswing_window_s) * motion_hz)))
            if bs_end > bs_start:
                bs_mean = float(np.mean(motion_array[bs_start:bs_end]))
                backswing_mean_ratio = bs_mean / motion_median
                s3a_backswing_ok = backswing_mean_ratio >= motion_floor_ratio
        report["s3a_backswing_mean_ratio"] = (
            round(backswing_mean_ratio, 2)
            if backswing_mean_ratio is not None else None
        )
        report["s3a_backswing_ok"] = s3a_backswing_ok

        # Gate 3b — follow-through motion ─────────────────────────────
        s3b_ft_ok: bool = True
        ft_mean_ratio: float | None = None
        if motion_array is not None and motion_hz > 0 and motion_median > 0:
            ft_start = int(round(peak_t * motion_hz))
            ft_end = min(
                len(motion_array),
                int(round((peak_t + followthrough_window_s) * motion_hz)),
            )
            if ft_end > ft_start:
                ft_mean = float(np.mean(motion_array[ft_start:ft_end]))
                ft_mean_ratio = ft_mean / motion_median
                s3b_ft_ok = ft_mean_ratio >= motion_floor_ratio
        report["s3b_ft_mean_ratio"] = (
            round(ft_mean_ratio, 2) if ft_mean_ratio is not None else None
        )
        report["s3b_ft_ok"] = s3b_ft_ok

        # Gate 4 — person in swing zone (soft / log-only) ─────────────
        # Proximity check: does a motion burst from detect_swings_from_motion
        # land within ±pair_window_sec of this audio peak?  Logged only;
        # does not affect the hard_pass decision.
        s4_person_ok: bool | None = None
        s4_dt: float | None = None
        for mw in motion_windows:
            m_t = mw.get("peak_time_sec")
            if m_t is None:
                continue
            dt = abs(peak_t - float(m_t))
            if s4_dt is None or dt < s4_dt:
                s4_dt = dt
        if s4_dt is not None:
            s4_person_ok = s4_dt <= pair_window_sec
        report["s4_person_in_zone_ok"] = s4_person_ok
        report["s4_nearest_burst_dt_sec"] = (
            round(s4_dt, 2) if s4_dt is not None else None
        )

        # ── Decision ──────────────────────────────────────────────────
        # Hard gates: S1b, S1c, S2, S3a, S3b.
        # S1b + S1c together form the "audio_transient" gate.
        # Soft (logged only): S4.
        audio_transient_pass = s1b_duration_ok and s1c_broadband_ok
        hard_pass = (
            audio_transient_pass
            and s2_motion_ok
            and s3a_backswing_ok
            and s3b_ft_ok
        )
        report["hard_pass"] = hard_pass
        candidate_reports.append(report)

        # Rise time: scan backward from the peak sample until the envelope
        # drops below 10 % of the peak value (max 200 ms lookback).
        rise_ms_int: int = 0
        if envelope is not None and audio_sr > 0:
            _pk_s = max(0, min(int(round(peak_t * audio_sr)), len(envelope) - 1))
            _pk_val = float(envelope[_pk_s])
            _lookback = max(0, _pk_s - int(0.200 * audio_sr))
            _rise_start = _pk_s
            for _j in range(_pk_s, _lookback, -1):
                if float(envelope[_j]) < _pk_val * 0.10:
                    _rise_start = _j
                    break
            rise_ms_int = max(0, int(round(
                (_pk_s - _rise_start) / float(audio_sr) * 1000.0
            )))

        log.info(
            "swing candidate t=%.2fs: "
            "audio_transient=%s(rise=%dms,dur=%dms,centroid=%.0fHz) "
            "motion_at_impact=%s(ratio=%.2f) "
            "backswing=%s followthrough=%s in_roi=%s -> %s",
            peak_t,
            "OK" if audio_transient_pass else "FAIL",
            rise_ms_int,
            int(round(ring_out_ms)) if ring_out_ms is not None else -1,
            spectral_centroid_hz if spectral_centroid_hz is not None else -1.0,
            "OK" if s2_motion_ok else "FAIL",
            motion_at_impact_ratio if motion_at_impact_ratio is not None else -1.0,
            "OK" if s3a_backswing_ok else "FAIL",
            "OK" if s3b_ft_ok else "FAIL",
            "OK" if s4_person_ok else ("FAIL" if s4_person_ok is False else "?"),
            "ACCEPTED" if hard_pass else "REJECTED",
        )

        # Track per-gate rejection tallies for the end-of-loop summary.
        if not hard_pass:
            if not audio_transient_pass:
                rejection_counts["audio_transient"] += 1
            if not s2_motion_ok:
                rejection_counts["motion_intensity"] += 1
            if not s3a_backswing_ok:
                rejection_counts["backswing"] += 1
            if not s3b_ft_ok:
                rejection_counts["followthrough"] += 1

        if hard_pass:
            accepted_windows.append(aw)

    # ── Rejection summary (logged when all audio candidates fail) ─────
    if audio_windows and not accepted_windows:
        breakdown = ", ".join(
            f"{gate}={count}"
            for gate, count in rejection_counts.items()
            if count > 0
        ) or "unknown"
        log.info(
            "no swings detected: %d candidate(s) considered, "
            "rejected by: %s",
            len(audio_windows),
            breakdown,
        )

    # ── Motion-only fallback (separate code path) ─────────────────────
    # Triggered ONLY when audio returns zero candidates.  Audio with
    # candidates that all failed the 4-signal gates does NOT fall back —
    # if audio found events and they all failed the gates, we trust the
    # gates and return nothing (operator can lower thresholds via constants
    # or per-call kwargs and reprocess).
    used_fallback = False
    if not audio_windows and motion_windows:
        log.info(
            "ai_tracer: detect_swings_combined — audio returned 0 candidates; "
            "entering motion-only fallback (%d motion bursts)",
            len(motion_windows),
        )
        fallback_accepted: list[dict] = []
        for mw in motion_windows:
            m_peak_t = float(mw.get("peak_time_sec", 0.0))
            burst_dur = float(mw.get("burst_duration_sec") or 0.0)
            # Approximate burst start/end from burst_duration_sec.
            burst_start_t = m_peak_t - burst_dur / 2.0
            burst_end_t = m_peak_t + burst_dur / 2.0
            # Gate 3 analogue: require meaningful pre- and post-impact span.
            fb_backswing_ok = (m_peak_t - burst_start_t) >= (backswing_window_s * 0.5)
            fb_ft_ok = (burst_end_t - m_peak_t) >= (followthrough_window_s * 0.5)
            fb_pass = fb_backswing_ok and fb_ft_ok
            log.info(
                "ai_tracer: motion-only candidate t=%.2fs burst=%.2fs "
                "backswing_check=%s followthrough_check=%s → %s",
                m_peak_t, burst_dur,
                "OK" if fb_backswing_ok else "FAIL",
                "OK" if fb_ft_ok else "FAIL",
                "ACCEPT" if fb_pass else "REJECT",
            )
            if fb_pass:
                fallback_accepted.append(mw)

        if fallback_accepted:
            accepted_windows = fallback_accepted
            used_fallback = True
        else:
            # All motion bursts failed Gate 3 — return them unfiltered so
            # the operator can diagnose from logs rather than get nothing.
            log.info(
                "ai_tracer: motion-only fallback Gate 3 rejected all %d bursts; "
                "returning unfiltered so operator can diagnose",
                len(motion_windows),
            )
            accepted_windows = list(motion_windows)
            used_fallback = True

    if debug is not None:
        debug["audio"] = audio_debug
        debug["motion"] = motion_debug
        debug["combined"] = {
            "before_impact_sec": float(before_impact_sec),
            "after_impact_sec": float(after_impact_sec),
            "fallback": "motion_only" if used_fallback else None,
            "n_audio_candidates": len(audio_windows),
            "n_motion_windows": len(motion_windows),
            "n_accepted": len(accepted_windows),
            "rejection_counts": dict(rejection_counts),
            "tunables": {
                "audio_min_peak_ratio": float(audio_min_peak_ratio),
                "audio_max_rise_ms": float(audio_max_rise_ms),
                "audio_max_duration_ms": float(audio_max_duration_ms),
                "audio_min_spectral_centroid_hz": float(audio_min_spectral_centroid_hz),
                "backswing_window_s": float(backswing_window_s),
                "followthrough_window_s": float(followthrough_window_s),
                "min_motion_ratio_at_impact": float(min_motion_ratio_at_impact),
                "motion_floor_ratio": float(motion_floor_ratio),
                "pair_window_sec": float(pair_window_sec),
            },
            "candidates": candidate_reports,
        }

    log.info(
        "ai_tracer: detect_swings_combined — accepted %d / %d audio candidates "
        "(motion_bursts=%d fallback=%s)",
        len(accepted_windows), len(audio_windows), len(motion_windows),
        "motion_only" if used_fallback else "none",
    )
    return accepted_windows


def run_full_ai_tracer_pipeline(
    input_path: Path,
    output_dir: Path,
    output_prefix: str,
    model: str | None = None,
    impact_frame_override: int | None = None,
    ball_track_max_frames_override: int | None = None,
    ball_at_rest_override: tuple[float, float] | None = None,
    manual_ball_positions: list[dict] | None = None,
    handedness_override: str | None = None,
    examples_by_kind: dict | None = None,
    rest_anchor_fallback: tuple[float, float] | None = None,
    render_video: bool = True,
    ball_track_enabled: bool = True,
) -> dict:
    """Run the complete AI tracer pipeline (address → handedness →
    impact → refine → ball-track → tracer render) on a single clip.

    Writes intermediate JPEGs and the final tracer MP4 into
    `output_dir`, prefixed with `output_prefix`. Returns a dict with
    every stage's raw output plus paths to the files it wrote and a
    computed `cutover_time_sec` (when the rendered tracer ends in
    clip-time, plus a 1s buffer) for downstream dual-camera composite
    use.

    Optional manual overrides — used by the /admin/clips/ai page so an
    operator can correct the AI's output without re-uploading:

    - `impact_frame_override`: int frame index. Bypasses audio impact
      detection and the AI vision fallback; address frame is derived
      from this (impact − 1.5 s) too.
    - `ball_track_max_frames_override`: int. Overrides the per-fps
      default in track_ball_after_impact (e.g. 12 → 20 to keep
      tracking a long flight).
    - `ball_at_rest_override`: (x, y) in NATIVE pixel coords. Bypasses
      the handedness Claude call; ball_xy_sent + ball_sent_dims get
      set from this directly.
    - `manual_ball_positions`: [{"frame": int, "x": int, "y": int},…]
      in NATIVE pixel coords. Merged into ball_track frames after AI
      tracking — overrides existing entries for matching frame
      numbers and inserts new entries for frames AI missed entirely.
      Each manual entry is flagged `manual: true` in the result.

    Never raises. The router that calls this is responsible for
    transcoding the tracer MP4 to H.264 for browser playback if it
    plans to display it directly, and for constructing public URLs.
    """
    result: dict = {
        "ok": False,
        "error": None,
        "address": None,
        "address_image_path": None,
        "handedness": None,
        "impact": None,
        "impact_refined": None,
        "impact_image_path": None,
        "ball_track": None,
        "ball_track_frames": [],
        "tracer_video_info": None,
        "tracer_video_path": None,
        "cutover_time_sec": None,
        "fps": None,
        "ball_rest_xy_native": None,
        "ball_xy_sent": None,
        "ball_sent_dims": None,
    }

    if not HAS_CV:
        result["error"] = "opencv not installed"
        return result
    # AI is only REQUIRED when a Claude call can actually happen: the
    # ball track (if enabled), impact detection (no override), or the
    # resting-ball fallback (no override). A fully-pinned swing with the
    # track disabled runs the whole pipeline with zero API calls.
    _may_need_api = (
        ball_track_enabled
        or impact_frame_override is None
        or ball_at_rest_override is None
    )
    if _may_need_api and not HAS_ANTHROPIC:
        result["error"] = "anthropic SDK not installed"
        return result
    if _may_need_api and not os.environ.get("ANTHROPIC_API_KEY"):
        result["error"] = "ANTHROPIC_API_KEY not set in environment"
        return result

    output_dir.mkdir(parents=True, exist_ok=True)

    # Probe fps up front — both the audio-first address shortcut below
    # and downstream impact / track passes need it.
    from .video import probe_fps as _probe_fps
    fps_val = _probe_fps(input_path) or 30.0
    result["fps"] = fps_val

    # --- Step 0: audio impact (used both to derive the address frame
    # and to short-circuit AI impact detection downstream) ---
    # Manual impact_frame_override bypasses this entirely.
    if impact_frame_override is not None:
        audio_impact_info = {
            "ok": False,
            "error": "manual override active",
            "method": "manual_override",
            "impact_frame": int(impact_frame_override),
        }
    else:
        audio_impact_info = find_impact_via_audio(input_path, fps_val)

    # --- Step 1: address frame ---
    # When audio impact is confident (ratio >= AUDIO_MIN_PEAK_OVER_MEDIAN
    # = 25 after high-pass), skip the find_address_frame Claude call.
    # A golf swing from address to impact is < ~1.5 s; the golfer
    # holds address for at least a beat. So address ≈ impact − 1.5 s
    # is a safe heuristic that avoids the $0.05/clip API call.
    # Manual override path derives the same way from the supplied
    # impact frame.
    address_image_path = output_dir / f"{output_prefix}_address.jpg"
    address_info: dict
    if impact_frame_override is not None:
        addr_idx = max(0, int(impact_frame_override) - int(round(1.5 * fps_val)))
        if HAS_CV:
            try:
                cap = cv2.VideoCapture(str(input_path))
                cap.set(cv2.CAP_PROP_POS_FRAMES, addr_idx)
                ok_read, frame = cap.read()
                cap.release()
                if ok_read and frame is not None:
                    cv2.imwrite(str(address_image_path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            except Exception as exc:  # pragma: no cover
                log.warning("ai_tracer: manual-override address frame grab failed: %s", exc)
        address_info = {
            "ok": True,
            "error": None,
            "address_frame": addr_idx,
            "confidence": "manual",
            "notes": (
                f"derived from manual impact override frame "
                f"{int(impact_frame_override)} − {int(round(1.5 * fps_val))}f"
            ),
            "model": None,
            "frames_sent": [],
            "saved_image": address_image_path.exists(),
            "method": "manual_derived",
        }
        log.info(
            "ai_tracer: address frame derived from manual impact override — addr=%d (impact=%d)",
            addr_idx, int(impact_frame_override),
        )
    elif audio_impact_info.get("ok") and audio_impact_info.get("impact_frame") is not None:
        addr_idx = max(0, int(audio_impact_info["impact_frame"]) - int(round(1.5 * fps_val)))
        if HAS_CV:
            try:
                cap = cv2.VideoCapture(str(input_path))
                cap.set(cv2.CAP_PROP_POS_FRAMES, addr_idx)
                ok_read, frame = cap.read()
                cap.release()
                if ok_read and frame is not None:
                    cv2.imwrite(str(address_image_path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            except Exception as exc:  # pragma: no cover
                log.warning("ai_tracer: audio-derived address frame grab failed: %s", exc)
        address_info = {
            "ok": True,
            "error": None,
            "address_frame": addr_idx,
            "confidence": "high",
            "notes": (
                f"derived from audio impact frame "
                f"{audio_impact_info['impact_frame']} − {int(round(1.5 * fps_val))}f "
                f"(1.5s @ {fps_val:.1f}fps)"
            ),
            "model": None,
            "frames_sent": [],
            "saved_image": address_image_path.exists(),
            "method": "audio_derived",
        }
        log.info(
            "ai_tracer: address frame derived from audio impact — addr=%d (impact=%d - %.1fs)",
            addr_idx, int(audio_impact_info["impact_frame"]), 1.5,
        )
    else:
        # No override and no confident audio: derive a conservative
        # address anyway (0.5s into the clip — produce cuts put impact
        # ~2s in, so the vision-impact window [addr+1, addr+2s] still
        # covers it). The find_address_frame vision call is retired
        # per operator: address is always impact-1.5s when impact is
        # known, and never worth an Opus call when it isn't.
        addr_idx = max(0, int(round(0.5 * fps_val)))
        if HAS_CV:
            try:
                cap = cv2.VideoCapture(str(input_path))
                cap.set(cv2.CAP_PROP_POS_FRAMES, addr_idx)
                ok_read, frame = cap.read()
                cap.release()
                if ok_read and frame is not None:
                    cv2.imwrite(
                        str(address_image_path), frame,
                        [int(cv2.IMWRITE_JPEG_QUALITY), 92],
                    )
            except Exception as exc:  # pragma: no cover
                log.warning(
                    "ai_tracer: heuristic address frame grab failed: %s",
                    exc,
                )
        address_info = {
            "ok": True, "error": None, "address_frame": addr_idx,
            "confidence": "low",
            "notes": "heuristic 0.5s fallback (vision address retired)",
            "model": None, "frames_sent": [],
            "saved_image": address_image_path.exists(),
            "method": "heuristic",
        }
    result["address"] = address_info
    if address_image_path.exists():
        result["address_image_path"] = address_image_path
    if not address_info.get("ok") or address_info.get("address_frame") is None:
        result["error"] = f"address: {address_info.get('error', 'no address frame')}"
        return result
    addr_idx = int(address_info["address_frame"])

    # --- Step 2: handedness + landmarks ---
    # Manual ball_at_rest_override bypasses the Claude handedness call;
    # we synthesize a handedness_info dict with the operator-supplied
    # ball position in native pixel coords and let downstream code
    # treat the native frame size as "what we sent to Claude" — no
    # coord-space conversion needed.
    if ball_at_rest_override is not None:
        nw, nh = 0, 0
        if HAS_CV:
            cap = cv2.VideoCapture(str(input_path))
            try:
                if cap.isOpened():
                    nw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                    nh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            finally:
                cap.release()
        handedness_info = {
            "ok": True,
            "error": None,
            "handedness": (
                handedness_override
                if handedness_override in ("right", "left", "unknown")
                else "unknown"
            ),
            "ball_x": int(ball_at_rest_override[0]),
            "ball_y": int(ball_at_rest_override[1]),
            "image_width": nw,
            "image_height": nh,
            "confidence": "manual",
            "method": "manual_override",
            "model": None,
            "notes": "ball-at-rest position supplied by operator",
        }
        log.info(
            "ai_tracer: ball-at-rest overridden — (%d, %d) in %dx%d native",
            int(ball_at_rest_override[0]), int(ball_at_rest_override[1]), nw, nh,
        )
    else:
        # Vision handedness call retired per operator (handedness
        # doesn't matter downstream; the ball position comes from the
        # found-ball override or the resting-ball fallback at step 6).
        handedness_info = {
            "ok": True, "error": None,
            "handedness": (
                handedness_override
                if handedness_override in ("right", "left", "unknown")
                else "unknown"
            ),
            "ball_x": None, "ball_y": None,
            "image_width": None, "image_height": None,
            "confidence": None, "method": "retired",
            "model": None,
            "notes": "vision handedness call retired",
        }
    result["handedness"] = handedness_info
    if handedness_info.get("ok") and handedness_info.get("method") != "manual_override":
        annotate_address_with_shaft(
            input_path, addr_idx, handedness_info, address_image_path,
        )

    # Extract ball-rest position in handedness sent-image coords for
    # downstream impact / track passes.
    ball_xy_sent = None
    ball_sent_dims = None
    if handedness_info.get("ok"):
        bx = handedness_info.get("ball_x")
        by = handedness_info.get("ball_y")
        sw = handedness_info.get("image_width")
        sh = handedness_info.get("image_height")
        if bx is not None and by is not None and sw and sh:
            ball_xy_sent = (float(bx), float(by))
            ball_sent_dims = (int(sw), int(sh))
    result["ball_xy_sent"] = ball_xy_sent
    result["ball_sent_dims"] = ball_sent_dims

    # --- Step 3: impact ---
    impact_info: dict | None = None

    # Step 3-manual: operator supplied an explicit impact frame —
    # bypass audio AND AI vision detection.
    if impact_frame_override is not None:
        impact_info = {
            "ok": True,
            "error": None,
            "impact_frame": int(impact_frame_override),
            "confidence": "manual",
            "notes": f"impact frame {int(impact_frame_override)} set manually by operator",
            "method": "manual",
            "model": None,
            "frames_sent": [],
            "audio": audio_impact_info,
        }

    # Step 3a: audio impact (already computed above; reuse)
    if impact_info is None and audio_impact_info.get("ok"):
        audio_frame = audio_impact_info.get("impact_frame")
        if audio_frame is not None and audio_frame >= addr_idx:
            ratio_str = (
                f" (×{audio_impact_info['ratio']:.1f})"
                if audio_impact_info.get("ratio") is not None else ""
            )
            peak_str = (
                f" at {audio_impact_info['peak_time_sec']:.3f}s"
                if audio_impact_info.get("peak_time_sec") is not None else ""
            )
            offset = audio_impact_info.get("pre_peak_offset_frames") or 0
            offset_str = f" − {offset}f" if offset else ""
            impact_info = {
                "ok": True,
                "error": None,
                "impact_frame": int(audio_frame),
                "confidence": audio_impact_info.get("confidence"),
                "notes": f"audio peak{peak_str}{ratio_str}{offset_str}",
                "method": "audio",
                "model": None,
                "frames_sent": [],
                "audio": audio_impact_info,
            }
        else:
            audio_impact_info["error"] = (
                f"audio peak at frame {audio_frame} precedes address "
                f"frame {addr_idx}"
            )
            audio_impact_info["ok"] = False

    # --- Step 3b: AI vision impact (fallback) ---
    if impact_info is None:
        impact_info = find_impact_frame_after_address(
            input_path, addr_idx,
            ball_xy_sent=ball_xy_sent,
            ball_sent_dims=ball_sent_dims,
            output_image_path=None,
            model=model,
            examples=(examples_by_kind or {}).get("impact"),
        )
        impact_info["method"] = "ai_vision"
        impact_info["audio"] = audio_impact_info
    result["impact"] = impact_info
    if not impact_info.get("ok") or impact_info.get("impact_frame") is None:
        result["error"] = f"impact: {impact_info.get('error', 'no impact')}"
        return result

    # --- Step 4: refined impact + shaft on impact frame ---
    # When step 3 succeeded via audio (ratio >= AUDIO_MIN_PEAK_OVER_MEDIAN
    # = 25 after high-pass), trust the audio frame directly and skip
    # both the refine_impact_frame Claude call AND the AI-vision
    # fallback. Audio gives sub-frame impact timing once the high-pass
    # filter is in; the refine call's hands / clubhead landmarks
    # aren't used downstream by ball tracking, so the call was pure
    # cost. We still produce an impact-frame JPG via cv2 so the
    # frontend can show what we picked.
    impact_image_path = output_dir / f"{output_prefix}_impact.jpg"
    if impact_info.get("method") in ("audio", "manual"):
        if HAS_CV:
            try:
                cap = cv2.VideoCapture(str(input_path))
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(impact_info["impact_frame"]))
                ok_read, frame = cap.read()
                cap.release()
                if ok_read and frame is not None:
                    cv2.imwrite(str(impact_image_path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            except Exception as exc:  # pragma: no cover
                log.warning("ai_tracer: audio-impact frame grab failed: %s", exc)
        refined_impact_info = {
            "ok": True,
            "error": None,
            "impact_frame": int(impact_info["impact_frame"]),
            "hands_x": None, "hands_y": None,
            "clubhead_x": None, "clubhead_y": None,
            "confidence": impact_info.get("confidence"),
            "notes": "skipped refine — audio impact trusted",
            "method": "audio_trusted",
            "model": None,
            "frames_sent": [],
        }
    else:
        refined_impact_info = refine_impact_frame(
            input_path, int(impact_info["impact_frame"]),
            ball_xy_sent=ball_xy_sent,
            ball_sent_dims=ball_sent_dims,
            output_image_path=impact_image_path,
            model=model,
        )
    result["impact_refined"] = refined_impact_info
    if impact_image_path.exists():
        result["impact_image_path"] = impact_image_path
    if not refined_impact_info.get("ok") or refined_impact_info.get("impact_frame") is None:
        result["error"] = (
            f"refined_impact: {refined_impact_info.get('error', 'no refined impact')}"
        )
        return result

    # --- Step 5: per-frame ball tracking ---
    track_prefix = f"{output_prefix}_track"
    if not ball_track_enabled:
        # AI ball track disabled (operator: the launch tracker +
        # rest-lock supply the flight now). NOT deleted — flip
        # settings.ai_ball_track_enabled / AI_BALL_TRACK_ENABLED to
        # bring it back.
        ball_track_info = {
            "ok": True, "error": None, "frames": [],
            "n_frames_found": 0, "n_frames_processed": 0,
            "skipped": "ai ball track disabled",
        }
        log.info("ai_tracer: ball track SKIPPED (disabled by config)")
    else:
        ball_track_info = track_ball_after_impact(
            input_path,
            int(refined_impact_info["impact_frame"]),
            output_dir=output_dir,
            output_prefix=track_prefix,
            ball_xy_sent=ball_xy_sent,
            ball_sent_dims=ball_sent_dims,
            max_frames=int(ball_track_max_frames_override)
                if ball_track_max_frames_override is not None else None,
            model=model,
        )

    # Step 5b: merge operator-supplied manual ball positions into the
    # AI-tracked frames. Existing entries with the same frame number
    # get overridden (ball coords + found=True + confidence=manual);
    # missing frames get a brand-new entry inserted in frame order.
    if manual_ball_positions:
        frames_list = ball_track_info.get("frames") or []
        by_frame = {
            int(rec["frame"]): rec
            for rec in frames_list if rec.get("frame") is not None
        }
        n_override = 0
        n_inserted = 0
        for manual in manual_ball_positions:
            try:
                fnum = int(manual.get("frame"))
                mx = int(manual.get("x"))
                my = int(manual.get("y"))
            except (TypeError, ValueError, KeyError):
                continue
            if fnum in by_frame:
                rec = by_frame[fnum]
                prior_note = rec.get("notes") or ""
                rec["x"] = mx
                rec["y"] = my
                rec["found"] = True
                rec["confidence"] = "manual"
                rec["manual"] = True
                rec["notes"] = (
                    f"manual override (was: {prior_note})"
                    if prior_note else "manual override"
                )
                n_override += 1
            else:
                frames_list.append({
                    "frame": fnum,
                    "found": True,
                    "x": mx,
                    "y": my,
                    "confidence": "manual",
                    "notes": "manually added by operator",
                    "manual": True,
                    "retry": False,
                    "image_filename": None,
                })
                n_inserted += 1
        frames_list.sort(key=lambda r: int(r.get("frame") or 0))
        ball_track_info["frames"] = frames_list
        ball_track_info["n_manual_override"] = n_override
        ball_track_info["n_manual_inserted"] = n_inserted
        log.info(
            "ai_tracer: merged %d manual ball position(s) — %d override, %d inserted",
            n_override + n_inserted, n_override, n_inserted,
        )

    result["ball_track"] = ball_track_info
    for rec in (ball_track_info.get("frames") or []):
        result["ball_track_frames"].append({
            "frame": rec.get("frame"),
            "found": rec.get("found"),
            "x": rec.get("x"),
            "y": rec.get("y"),
            "confidence": rec.get("confidence"),
            "notes": rec.get("notes"),
            "retry": rec.get("retry", False),
            "manual": rec.get("manual", False),
            "image_filename": rec.get("image_filename"),
        })

    # --- Step 6: render tracer overlay video ---
    ball_rest_xy_native: tuple[float, float] | None = None
    if ball_xy_sent and ball_sent_dims:
        cap = cv2.VideoCapture(str(input_path))
        try:
            if cap.isOpened():
                nw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                nh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                if nw > 0 and nh > 0:
                    ball_rest_xy_native = (
                        ball_xy_sent[0] * nw / ball_sent_dims[0],
                        ball_xy_sent[1] * nh / ball_sent_dims[1],
                    )
        finally:
            cap.release()
    # The tracer must ALWAYS start from where the ball is struck. When the
    # handedness call didn't hand back a ball position, fall back to a
    # dedicated resting-ball vision call on the address frame so we still
    # get a ground anchor instead of the line starting mid-flight at the
    # first tracked point. (Uses the operator override when one was given.)
    if ball_rest_xy_native is None and ball_at_rest_override is None:
        rb = find_resting_ball(input_path, int(addr_idx), model=model)
        if rb.get("present") and rb.get("x") is not None and rb.get("y") is not None:
            ball_rest_xy_native = (float(rb["x"]), float(rb["y"]))
            result["ball_rest_source"] = "find_resting_ball_fallback"
            log.info(
                "ai_tracer: rest anchor via fallback find_resting_ball at "
                "address frame %s → (%s,%s)",
                addr_idx, rb["x"], rb["y"],
            )
        elif rest_anchor_fallback is not None:
            # Vision couldn't see the ball (backlit / dark ground). Anchor
            # the line at the caller-supplied point — the golfer's hands at
            # impact from the pose detector — so it starts at the strike
            # instead of picking up mid-flight.
            ball_rest_xy_native = (
                float(rest_anchor_fallback[0]), float(rest_anchor_fallback[1]),
            )
            result["ball_rest_source"] = "pose_wrist_fallback"
            log.info(
                "ai_tracer: rest anchor via pose-hands fallback → (%.0f,%.0f)",
                rest_anchor_fallback[0], rest_anchor_fallback[1],
            )
    result["ball_rest_xy_native"] = ball_rest_xy_native

    if not render_video:
        # Caller renders its own video from the returned track (e.g. the
        # wizard's ai_mog2 engine, which re-renders a windowed clip with
        # MOG2-extended points). Skipping the full-length render here
        # saves a whole read+write+transcode pass on long sources.
        result["ok"] = True
        log.info(
            "ai_tracer: pipeline complete (render skipped) for %s — "
            "addr=%s impact=%s tracked=%d/%d",
            input_path.name, addr_idx,
            refined_impact_info.get("impact_frame"),
            (ball_track_info or {}).get("n_frames_found", 0),
            (ball_track_info or {}).get("n_frames_processed", 0),
        )
        return result

    tracer_path = output_dir / f"{output_prefix}_ai_tracer.mp4"
    tracer_info = render_tracer_video(
        input_path, tracer_path,
        ball_rest_xy_native=ball_rest_xy_native,
        impact_frame_idx=int(refined_impact_info["impact_frame"]),
        track_frames=ball_track_info.get("frames") or [],
    )
    result["tracer_video_info"] = tracer_info
    if tracer_info.get("ok"):
        # cv2.VideoWriter strips audio. Mux the original input clip's
        # audio track back in so the deliverable plays with sound.
        from .video import mux_audio_into_video as _mux_audio
        try:
            audio_ok = _mux_audio(tracer_path, input_path)
            if not audio_ok:
                log.info(
                    "ai_tracer: pipeline — audio mux skipped/failed for %s "
                    "(source may have no audio)", tracer_path.name,
                )
        except Exception as exc:
            log.warning("ai_tracer: audio mux raised: %s", exc)
        result["tracer_video_path"] = tracer_path
        # Cutover time for dual-camera composite: when the rendered
        # smoothed line ends (last sampled frame in source-clip
        # frame-index space), plus a 1-second pause so the viewer
        # registers the tracer apex before the cut to the green
        # camera. frame_range is in clip-relative frame indices so
        # we just divide by fps.
        rng = tracer_info.get("frame_range")
        if rng and fps_val > 0:
            result["cutover_time_sec"] = float(rng[1]) / fps_val + 1.0

    result["ok"] = True
    log.info(
        "ai_tracer: pipeline complete for %s — addr=%s impact=%s "
        "tracked=%d/%d cutover=%.2fs",
        input_path.name, addr_idx,
        refined_impact_info.get("impact_frame"),
        (ball_track_info or {}).get("n_frames_found", 0),
        (ball_track_info or {}).get("n_frames_processed", 0),
        result["cutover_time_sec"] or 0.0,
    )
    return result


# ── which of these is the ball? ────────────────────────────────────────
#
# THE ONE THING THE PLATES CANNOT DO. The resting-ball search compares
# the green before a shot with the green once it has settled and reports
# what is newly on the putting surface. When that is one blob it is the
# answer and nothing here is needed. When it is several -- a partner who
# also hit in, a shadow that crawled, a towel somebody dropped -- the
# search has no way to tell which was the shot, and it refuses rather
# than guessing, because a prize measured off a guess is worse than no
# measurement.
#
# Refusing is right and it is also a dead end. This resolves it the only
# way it can be resolved: by looking.
#
# WHY A MODEL IS THE RIGHT TOOL *HERE* AND NOT FOR THE SEARCH ITSELF.
# Vision models are poor at pixel coordinates -- this file already
# records it, at `_snap_to_ball`: "the claimed rest position can be off
# by 50-100px". On a green that is tens of feet, and it is why the
# search is a differencing measurement rather than a judgement. But this
# is not a measurement. The candidates arrive WITH exact coordinates
# already; the question is which index, among three or four, is a golf
# ball. That is judgement, which is what the model is good at, and its
# weak axis does not enter into it.
BALL_PICKER_PROMPT = (
    "You are looking at two frames from a fixed camera pointed at a golf "
    "green: the same view before a shot was played and after the ball "
    "came to rest.\n\n"
    "Numbered rings mark things that are present in the AFTER frame and "
    "were not present in the BEFORE frame. Exactly one of them may be a "
    "golf ball that has just come to rest. The others are things like a "
    "shadow that moved, a sprinkler head now catching the light, a "
    "person, a towel, a ball mark, or a patch of turf that changed "
    "brightness.\n\n"
    "A golf ball at rest is small, round, uniformly bright, sits ON the "
    "grass with a short shadow, and does not have the soft or ragged "
    "edges of a shadow or the elongation of a person or a mowing line.\n\n"
    "Reply with JSON only:\n"
    '  {\"ball\": <ring number>, \"confidence\": <0..1>, '
    '\"why\": \"<one short sentence>\"}\n'
    "If none of them is a golf ball, or you cannot tell them apart, "
    'reply {\"ball\": null, \"confidence\": 0, \"why\": \"...\"}. '
    "Saying you cannot tell is a useful answer and is strongly "
    "preferred over a guess: this feeds a closest-to-the-pin "
    "measurement, and a confident wrong ring is far more damaging than "
    "an admitted uncertainty."
)

# BELOW THIS WE DO NOT TAKE THE ANSWER. The caller's fallback is to
# refuse, which is a correct outcome; a model that is unsure is not an
# improvement on it.
BALL_PICKER_MIN_CONFIDENCE = 0.6


def pick_ball_among(jpeg: bytes, n_candidates: int,
                    model_override: str | None = None) -> dict:
    """Which numbered ring is the golf ball? 1-based, or None.

    `jpeg` is the before/after pair with the candidates ringed and
    numbered on the after panel -- the same picture an operator would
    be shown, which is the point: if a person could not tell from it,
    the model is not being asked anything fairer.

    Returns {"index": int|None, "confidence": float, "why": str,
             "error": str|None}. Never raises: the caller's fallback is
    to refuse to measure, and an AI outage must not become an outage of
    the thing that works without it.
    """
    info: dict = {"index": None, "confidence": 0.0, "why": "", "error": None,
                  "model": None}
    if n_candidates < 2:
        info["error"] = "nothing to choose between"
        return info
    if not have_ai_tracer():
        info["error"] = "no AI configured"
        return info
    client = _anthropic_client()
    if client is None:
        info["error"] = "anthropic SDK not installed"
        return info
    model = _resolve_model(model_override)
    info["model"] = model
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=200,
            system=[{
                "type": "text",
                "text": BALL_PICKER_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": [
                {"type": "text", "text": (
                    f"BEFORE is the left panel, AFTER is the right. "
                    f"Rings 1 to {n_candidates} are on the AFTER panel. "
                    "Which ring is the golf ball? JSON only.")},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(jpeg).decode("ascii"),
                }},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("ai_tracer: ball picker call failed: %s", exc)
        info["error"] = f"api_failed: {exc}"
        return info

    parsed = _extract_json("\n".join(
        b.text for b in resp.content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)
    ))
    if not parsed:
        info["error"] = "no_json_in_response"
        return info
    info["why"] = str(parsed.get("why") or "")[:200]
    try:
        info["confidence"] = max(0.0, min(1.0, float(
            parsed.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        info["confidence"] = 0.0
    _idx = parsed.get("ball")
    if _idx is None:
        info["error"] = "model declined to choose"
        return info
    try:
        _idx = int(_idx)
    except (TypeError, ValueError):
        info["error"] = f"unusable index {parsed.get('ball')!r}"
        return info
    # A RING THAT DOES NOT EXIST is not an answer. Models do occasionally
    # name a fifth candidate out of four, and taking it modulo anything
    # would turn a clear failure into a plausible wrong ball.
    if not (1 <= _idx <= n_candidates):
        info["error"] = f"index {_idx} is outside 1..{n_candidates}"
        return info
    if info["confidence"] < BALL_PICKER_MIN_CONFIDENCE:
        info["error"] = (f"confidence {info['confidence']:.2f} below "
                         f"{BALL_PICKER_MIN_CONFIDENCE}")
        return info
    info["index"] = _idx
    return info


# ── the ball at rest, straight from two colour frames ──────────────────
#
# WHY THIS REPLACED A WORKING PIPELINE. The plate comparison that came
# before it is a careful piece of machinery -- median plates, exposure
# matching, persistence, an operator-traced outline -- and on this green
# it kept producing an answer that needed explaining. The operator's
# verdict was blunt and correct: "if i ask claude ai or chatgpt, it can
# identify the ball on the green every time."
#
# It can, because a ball at rest on mown grass is one of the things a
# vision model is genuinely good at, and because the question "what is
# in the second picture that was not in the first" is a question about
# meaning rather than about pixel arithmetic. A median plate has to be
# told what counts as the green; a model can see it.
#
# THE ONE THING IT IS NOT GOOD AT is exactly where it lands. This file
# already records it: a claimed rest position can be off by 50-100px
# after the downscale, which on a green is tens of feet. So the model is
# asked for the ball and the answer is then SNAPPED to the real bright
# blob nearest it. The model says which object; the pixels say where.
BALL_AT_REST_PROMPT = (
    "You are looking at two colour frames from a fixed camera pointed "
    "at a golf green. BEFORE was taken just before a shot was played. "
    "AFTER was taken once the ball had landed and come to rest.\n\n"
    "WHERE IS THE GOLF BALL ON THE GREEN in the AFTER frame?\n\n"
    "Two conditions, and BOTH must hold:\n"
    "  1. It is ON THE PUTTING SURFACE — the smooth mown green itself, "
    "not the fringe, the apron, a bunker, the rough or the fairway.\n"
    "  2. It is NOT THERE IN THE BEFORE FRAME. Compare the two frames "
    "at that exact spot before you answer.\n\n"
    "A ball that is already on the green in BEFORE belongs to somebody "
    "else and is NOT the answer, however clearly you can see it. "
    "Neither is anything off the putting surface, however ball-like. "
    "If the only ball you can find fails either condition, say you "
    "could not find one.\n\n"
    "Give its position in the AFTER frame in pixels, with (0,0) at the "
    "top-left.\n\n"
    "Reply with JSON only:\n"
    '  {\"x\": <int>, \"y\": <int>, \"on_green\": <true|false>, '
    '\"confidence\": <0..1>, \"why\": \"<one short sentence>\"}\n'
    "If no ball arrived on the green between the two frames, reply "
    '{\"x\": null, \"y\": null, \"on_green\": false, '
    '\"confidence\": 0, \"why\": \"...\"}. Saying you cannot see '
    "one is a useful answer: this feeds a closest-to-the-pin "
    "measurement, and a confident wrong position is worse than an "
    "admitted miss."
)

# Below this the answer is not taken; the caller falls back.
BALL_AT_REST_MIN_CONFIDENCE = 0.5

# HOW FAR THE SNAP MAY REACH, in pixels at 1080p. Sized from this
# file's own measurement of vision localisation error (50-100px) with
# room over it. Wider and the snap starts finding the flagstick.
SNAP_RADIUS_PX = 60

# The ball, in pixels of area at 1080p. Generous at the top end because
# the front of a green is a great deal closer than the back of it.
SNAP_MIN_AREA = 2
SNAP_MAX_AREA = 400

# HOW MUCH BRIGHTER THAN ITS SURROUNDINGS a blob has to be to be a
# ball. THE BUNKER IS WHY. Sand is as bright as a golf ball and a green
# has acres of it, so brightness alone snapped an answer 80px sideways
# into a bunker and reported it with confidence. A ball on grass is an
# ISOLATED bright dot -- its immediate surroundings are dark. A bright
# patch of sand sits in more sand, and fails this where no threshold on
# brightness alone ever could.
SNAP_MIN_LOCAL_CONTRAST = 18.0

# A BALL IS ROUND, AND A FLAGSTICK IS NOT. Area alone does not separate
# them: a stick two pixels wide and sixty long is 120px, comfortably
# inside the ball range, and it is the brightest thing on most greens.
# Without this the snap walks the answer onto the pin -- caught by the
# test that puts a flagstick in the frame and aims the model near it.
SNAP_MAX_ASPECT = 3.0


# HOW FAR APART THE GRIDLINES GO, in pixels. Close enough that a cell
# is a small part of a green, far enough that the labels stay legible
# after the API's own downscale.
GRID_STEP_PX = 200


# HOW CLOSE TO THE FRAME'S OWN SIZE A CROP HAS TO BE before cropping is
# not worth doing. A green that fills the picture gains nothing from
# being cut out of it, and a crop that is nearly the whole frame costs
# an interpolation for no extra detail.
CROP_MAX_AREA_FRAC = 0.75

# HOW FAR OUTSIDE THE OUTLINE THE CROP REACHES, as a fraction of the
# green's own size. The outline is drawn by hand on a live view and is
# not a survey; a ball on the collar, or a foot over the line, has to
# still be in the picture or the model is being asked about a green
# that has been trimmed to exclude the answer.
CROP_PAD_FRAC = 0.10

# THE LONG EDGE A CROP IS SCALED UP TO, in pixels.
#
# WHY SCALE UP AT ALL. The model is not being given new information --
# the pixels are the pixels -- but it does not see pixels. It sees a
# fixed budget of visual tokens spread over whatever it is handed, and
# on a 1920x1080 tee-to-green frame most of that budget is spent on
# sky, treeline and rough. Cutting the frame down to the putting
# surface spends the same budget on the green, and a ball at the back
# of it goes from a smudge inside one token's patch to something with
# a shape.
#
# 2560 is just under the 2,576px long edge the high-resolution tier
# accepts without downscaling (Claude 4.7 and later; the standard tier
# is 1,568px and will fit this down itself, which still leaves the
# ball bigger than it was in the full frame, because the sky is gone).
# Capped at 2x in `_crop_to_green` so a small crop is not interpolated
# into mush.
CROP_TARGET_LONG_EDGE = 2560
CROP_MAX_UPSCALE = 2.0


def _crop_to_green(img, polygon, drawn_at=None):
    """The putting surface, padded and scaled up. (view, x0, y0, scale).

    Returns the frame unchanged as (img, 0, 0, 1.0) when there is no
    outline, when the outline is most of the frame already, or when
    anything about it does not parse -- this is an accuracy
    improvement, not a dependency, and a camera with no green drawn on
    it must still get an answer.
    """
    if polygon is None:
        return img, 0, 0, 1.0
    try:
        h, w = img.shape[:2]
        pts = np.array(polygon, dtype=np.float64)
        if drawn_at:
            dw, dh = float(drawn_at[0] or w), float(drawn_at[1] or h)
            if dw > 0 and dh > 0:
                pts[:, 0] *= w / dw
                pts[:, 1] *= h / dh
        x0, y0 = float(pts[:, 0].min()), float(pts[:, 1].min())
        x1, y1 = float(pts[:, 0].max()), float(pts[:, 1].max())
        bw, bh = x1 - x0, y1 - y0
        if bw < 16 or bh < 16:
            return img, 0, 0, 1.0
        x0 = int(max(0, x0 - bw * CROP_PAD_FRAC))
        y0 = int(max(0, y0 - bh * CROP_PAD_FRAC))
        x1 = int(min(w, x1 + bw * CROP_PAD_FRAC))
        y1 = int(min(h, y1 + bh * CROP_PAD_FRAC))
        if (x1 - x0) * (y1 - y0) > CROP_MAX_AREA_FRAC * w * h:
            return img, 0, 0, 1.0
        crop = img[y0:y1, x0:x1]
        ch, cw = crop.shape[:2]
        if ch < 8 or cw < 8:
            return img, 0, 0, 1.0
        scale = min(CROP_MAX_UPSCALE,
                    CROP_TARGET_LONG_EDGE / float(max(cw, ch)))
        if scale > 1.02:
            crop = cv2.resize(crop, (int(cw * scale), int(ch * scale)),
                              interpolation=cv2.INTER_CUBIC)
        else:
            scale = 1.0
        return crop, x0, y0, scale
    except Exception as exc:  # noqa: BLE001
        log.warning("ai_tracer: green crop failed, using the whole "
                    "frame: %s", exc)
        return img, 0, 0, 1.0


def _with_grid(img, step: int = GRID_STEP_PX, origin=(0, 0), scale=1.0):
    """A labelled pixel grid over a copy of the frame.

    THE WHOLE ACCURACY PROBLEM IN ONE PICTURE. Asked where the ball is,
    the model said "on the green to the right of the flag" -- correct,
    and plainly so -- and then gave coordinates 400px away from it. It
    knows WHAT it is looking at and estimates WHERE badly, which this
    file's own note at `_snap_to_ball` already records as 50-100px of
    error.

    A grid turns the estimate into a reading. Instead of judging a
    distance in pixels from the frame edge, it names the cell the ball
    sits in and interpolates inside it -- and the lines are right there
    to check against. The snap afterwards still does the last few
    pixels, but it is being handed a point that is close.

    LABELLED IN THE ORIGINAL FRAME'S COORDINATES. `origin` and `scale`
    say where this view sits in the full frame and how much it was
    scaled up, so a grid drawn on a crop still reads 1240, 1440, 1640
    rather than 0, 200, 400. The answer that comes back is then
    already in frame pixels -- no mapping afterwards, and nothing to
    get wrong in the one place where an off-by-a-crop would look like
    a plausible position on the wrong part of the green.
    """
    out = img.copy()
    h, w = out.shape[:2]
    u = max(1, int(round(max(w, h) / 900.0)))
    ox, oy = int(origin[0]), int(origin[1])
    sc = float(scale) or 1.0
    # The first original-coordinate gridline at or after the left edge.
    _fx = int(math.ceil(ox / float(step))) * step
    while True:
        px = int(round((_fx - ox) * sc))
        if px >= w:
            break
        if px > 0:
            cv2.line(out, (px, 0), (px, h), (0, 255, 255), u)
            cv2.putText(out, str(_fx), (px + 3 * u, 18 * u),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45 * u, (0, 255, 255), u)
        _fx += step
    _fy = int(math.ceil(oy / float(step))) * step
    while True:
        py = int(round((_fy - oy) * sc))
        if py >= h:
            break
        if py > 0:
            cv2.line(out, (0, py), (w, py), (0, 255, 255), u)
            cv2.putText(out, str(_fy), (3 * u, py - 4 * u),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45 * u, (0, 255, 255), u)
        _fy += step
    return out


def _grab_colour_frame(path, sec: float):
    """One BGR frame at `sec`, or None."""
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            return None
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 60.0)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        idx = max(0, int(round(float(sec) * fps)))
        if total:
            idx = min(idx, total - 1)
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        return frame if ok else None
    finally:
        cap.release()


def _snap_to_nearest_blob(frame_bgr, x: int, y: int,
                          radius: int = SNAP_RADIUS_PX):
    """The ball-sized bright blob nearest (x, y), or None.

    THE MODEL SAYS WHICH OBJECT, THE PIXELS SAY WHERE. A vision answer
    is reliably the right thing and unreliably the right place, and the
    two are separable: having been told roughly where to look, finding
    a small bright cluster is arithmetic.
    """
    h, w = frame_bgr.shape[:2]
    x0, x1 = max(0, x - radius), min(w, x + radius + 1)
    y0, y1 = max(0, y - radius), min(h, y + radius + 1)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None
    crop = cv2.cvtColor(frame_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    thr = max(float(crop.mean()) + 22.0, float(np.percentile(crop, 96)))
    _, mask = cv2.threshold(crop, thr, 255, cv2.THRESH_BINARY)
    n, _lbl, stats, cent = cv2.connectedComponentsWithStats(
        mask.astype("uint8"))
    best, best_d = None, None
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if not (SNAP_MIN_AREA <= area <= SNAP_MAX_AREA):
            continue
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if max(bw, bh) / max(1, min(bw, bh)) > SNAP_MAX_ASPECT:
            continue
        cx, cy = float(cent[i][0]) + x0, float(cent[i][1]) + y0
        # ISOLATED, not merely bright. A ring of background twice the
        # blob's size around it has to be meaningfully darker than the
        # blob -- true of a ball on grass, false of a bright patch of
        # sand in a bunker.
        _r = max(3, int(round(max(
            stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]))))
        _ix, _iy = int(round(cx)), int(round(cy))
        _ry0, _ry1 = max(0, _iy - 3 * _r), min(h, _iy + 3 * _r + 1)
        _rx0, _rx1 = max(0, _ix - 3 * _r), min(w, _ix + 3 * _r + 1)
        ring = cv2.cvtColor(frame_bgr[_ry0:_ry1, _rx0:_rx1],
                            cv2.COLOR_BGR2GRAY).astype(float)
        if ring.size < 9:
            continue
        core = ring[max(0, _iy - _r - _ry0):_iy - _ry0 + _r + 1,
                    max(0, _ix - _r - _rx0):_ix - _rx0 + _r + 1]
        if core.size < 1:
            continue
        if float(core.mean()) - float(np.median(ring)) < SNAP_MIN_LOCAL_CONTRAST:
            continue
        d = (cx - x) ** 2 + (cy - y) ** 2
        if best_d is None or d < best_d:
            best, best_d = (int(round(cx)), int(round(cy))), d
    return best


def _render_colour_pair(before, after, xy, out_path, caption=""):
    """BEFORE | AFTER side by side, in colour, with the ball ringed.

    THE TWO FRAMES THE MODEL WAS GIVEN, and the only way to check its
    answer without taking its word for it: the question is "what is in
    the second that was not in the first", so both have to be on screen
    to judge it. In colour, because a white ball on green grass is a
    colour fact and the greyscale version throws away the easiest half
    of the comparison.
    """
    h = min(before.shape[0], after.shape[0])
    w = min(before.shape[1], after.shape[1])
    pair = np.zeros((h, w * 2, 3), np.uint8)
    pair[:, :w] = before[:h, :w]
    pair[:, w:] = after[:h, :w]
    u = max(1, int(round(max(w, h) / 500.0)))
    cv2.line(pair, (w, 0), (w, h), (40, 40, 40), max(1, u))
    for label, x in (("BEFORE", 10 * u), ("AFTER", w + 10 * u)):
        cv2.putText(pair, label, (x, 26 * u), cv2.FONT_HERSHEY_SIMPLEX,
                    0.7 * u, (255, 255, 255), u + 1)
    if xy:
        # Ringed on BOTH panels, at the same place. The point is to make
        # the comparison easy: the ring on the left shows what that spot
        # looked like before, which is the evidence for the answer on
        # the right.
        for dx, col in ((0, (170, 170, 170)), (w, (60, 170, 250))):
            cv2.circle(pair, (int(xy[0]) + dx, int(xy[1])), 14 * u, col,
                       u + 1)
        cv2.putText(pair, "at rest",
                    (int(xy[0]) + w + 18 * u, int(xy[1]) - 12 * u),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55 * u, (60, 170, 250), u)
    if caption:
        cv2.putText(pair, caption, (10 * u, h - 12 * u),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5 * u, (255, 255, 255), u)
    if not cv2.imwrite(str(out_path), pair):
        raise OSError(f"could not write {out_path}")
    return out_path


def find_ball_at_rest(green_path, before_sec: float, after_sec: float,
                      model_override: str | None = None,
                      debug_path=None, pair_path=None,
                      polygon=None, drawn_at=None, sent_dir=None,
                      sent_stem=None) -> dict:
    """Where the ball finished on the green, from two colour frames.

    No outline, no plates, no tracking: two pictures and a question.
    Returns {"xy", "on_green", "confidence", "why", "snapped",
    "snap_px", "error", "image"}. Never raises.
    """
    info: dict = {"xy": None, "on_green": None, "confidence": 0.0,
                  "why": "", "snapped": False, "snap_px": None,
                  "error": None, "model": None, "image": None,
                  "pair_image": None,
                  "before_sec": round(float(before_sec), 1),
                  "after_sec": round(float(after_sec), 1)}
    if not have_ai_tracer():
        info["error"] = "no AI configured"
        return info
    client = _anthropic_client()
    if client is None:
        info["error"] = "anthropic SDK not installed"
        return info

    before = _grab_colour_frame(green_path, before_sec)
    after = _grab_colour_frame(green_path, after_sec)
    if before is None or after is None:
        info["error"] = "could not read both frames from the green clip"
        return info
    h, w = after.shape[:2]
    info["frame_size"] = [int(w), int(h)]

    # ── CUT THE PICTURE DOWN TO THE PUTTING SURFACE ─────────────────
    #
    # The model is not given new information by this -- the pixels are
    # the pixels -- but it does not see pixels. It sees a fixed budget
    # of visual tokens spread over whatever it is handed, and on a
    # tee-to-green frame most of that budget is spent on sky, treeline
    # and rough. A ball at the back of the green is a few pixels
    # across, which is a fraction of one token's patch; cut the frame
    # down to the green and the same budget covers the green alone.
    #
    # It also removes a whole class of wrong answer. Every white thing
    # outside the outline -- a bunker rake, a cart, a sprinkler head,
    # somebody's shoe on the fringe -- is simply not in the picture to
    # be mistaken for a ball, which is cheaper than any instruction
    # telling the model to ignore them.
    #
    # The grid is labelled in the ORIGINAL frame's coordinates, so the
    # answer comes back in frame pixels and the snap below runs on the
    # full-resolution original exactly as before.
    _vb, _cx, _cy, _cs = _crop_to_green(before, polygon, drawn_at)
    _va, _, _, _ = _crop_to_green(after, polygon, drawn_at)
    _cropped = (_cx, _cy) != (0, 0) or _vb.shape[:2] != before.shape[:2]
    info["crop"] = {
        "applied": bool(_cropped),
        "origin": [int(_cx), int(_cy)],
        "size": [int(_vb.shape[1]), int(_vb.shape[0])],
        "scale": round(float(_cs), 2),
        "why": ("the green's outline, padded %d%% and scaled %.2fx -- "
                "the model's attention is spent on the putting surface "
                "rather than on sky and treeline"
                % (round(CROP_PAD_FRAC * 100), _cs) if _cropped else
                ("no green outline on this camera, so the whole frame "
                 "was sent" if polygon is None else
                 "the outline covers most of the frame already, so "
                 "cropping would gain nothing")),
    }

    def _jpeg(img):
        ok, buf = cv2.imencode(".jpg", img,
                               [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        return buf.tobytes() if ok else None

    # GRIDDED, BOTH OF THEM. The same lines on both frames so a spot
    # can be compared between them by cell rather than by eye.
    # A GRID STEP THAT SUITS THE PICTURE. 200px is right for a whole
    # 1080-high frame -- five divisions down it. A crop of a green is
    # often 400 original pixels tall, where the same step draws one
    # line and the model is back to estimating a distance from an
    # edge, which is the error the grid exists to remove. The labels
    # stay round numbers in the original frame's coordinates either
    # way; only how many of them there are changes.
    _short = min(_vb.shape[0], _vb.shape[1]) / max(_cs, 0.01)
    _step = GRID_STEP_PX
    for _cand in (200, 100, 50):
        if _short / _cand >= 4:
            _step = _cand
            break
    else:
        _step = 50
    info["grid_step_px"] = int(_step)
    _gb = _with_grid(_vb, _step, origin=(_cx, _cy), scale=_cs)
    _ga = _with_grid(_va, _step, origin=(_cx, _cy), scale=_cs)
    jb, ja = _jpeg(_gb), _jpeg(_ga)
    if not jb or not ja:
        info["error"] = "could not encode the frames"
        return info
    # ── AND THE PICTURES AS SENT, ON DISK ───────────────────────────
    #
    # EXACTLY WHAT THE MODEL WAS SHOWN, not an approximation of it.
    # When a run reports "did not find a ball" the first question is
    # whether the ball was in the picture at all and whether the grid
    # was legible on it, and neither can be answered from a
    # description. Written only when the caller asks (the operator's
    # button does; the produce path does not).
    if sent_dir is not None:
        try:
            _d = Path(str(sent_dir))
            _st = sent_stem or "ballrest"
            info["sent"] = []
            for _nm, _im, _ttl, _sec in (
                    ("sent-before", _gb, "The BEFORE frame as sent",
                     before_sec),
                    ("sent-after", _ga, "The AFTER frame as sent",
                     after_sec)):
                _pp = _d / f"{_st}-{_nm}.jpg"
                cv2.imwrite(str(_pp), _im,
                            [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                info["sent"].append({
                    "name": _nm, "path": str(_pp), "title": _ttl,
                    "why": ("At %.1fs, %dx%d, with the grid labelled in "
                            "the ORIGINAL frame's coordinates. %s"
                            % (_sec, _im.shape[1], _im.shape[0],
                               info["crop"]["why"]))})
        except Exception as exc:  # noqa: BLE001
            log.warning("ai_tracer: could not write the sent frames: %s",
                        exc)

    model = _resolve_model(model_override)
    info["model"] = model
    try:
        resp = client.messages.create(
            model=model,
            max_tokens=300,
            system=[{
                "type": "text",
                "text": BALL_AT_REST_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": [
                {"type": "text", "text": f"BEFORE ({before_sec:.1f}s):"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(jb).decode("ascii")}},
                {"type": "text", "text": f"AFTER ({after_sec:.1f}s):"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(ja).decode("ascii")}},
                {"type": "text", "text": (
                    f"The full frame is {w}x{h} pixels, and the grid "
                    "labels below are in THAT frame's coordinates — "
                    "answer in them. "
                    + ("These two pictures are a crop of the putting "
                       "surface out of that frame, so the lowest grid "
                       "label is not zero. " if _cropped else "")
                    + "A yellow grid is "
                    f"drawn over them every {_step} pixels, with "
                    "the x value labelled along the top of each vertical "
                    "line and the y value beside each horizontal one. "
                    "READ THE BALL'S POSITION OFF THAT GRID: find the "
                    "cell it is in, then estimate how far across and "
                    "down that cell it sits. Do not guess the distance "
                    "from the edge of the frame. Where is the golf ball "
                    "in the AFTER frame? JSON only.")},
            ]}],
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("ai_tracer: ball-at-rest call failed: %s", exc)
        info["error"] = f"api_failed: {exc}"
        return info

    parsed = _extract_json("\n".join(
        b.text for b in resp.content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)))
    if not parsed:
        info["error"] = "no_json_in_response"
        return info
    info["why"] = str(parsed.get("why") or "")[:200]
    info["on_green"] = bool(parsed.get("on_green"))
    try:
        info["confidence"] = max(0.0, min(1.0, float(
            parsed.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        info["confidence"] = 0.0
    if parsed.get("x") is None or parsed.get("y") is None:
        info["error"] = "model did not find a ball"
        return info
    try:
        x, y = int(round(float(parsed["x"]))), int(round(float(parsed["y"])))
    except (TypeError, ValueError):
        info["error"] = f"unusable position {parsed.get('x')!r},{parsed.get('y')!r}"
        return info
    # OFF THE PICTURE IS NOT A POSITION. Clamping it would turn a clear
    # failure into a plausible answer on the frame edge.
    if not (0 <= x < w and 0 <= y < h):
        info["error"] = f"position {x},{y} is outside the {w}x{h} frame"
        return info
    if info["confidence"] < BALL_AT_REST_MIN_CONFIDENCE:
        info["error"] = (f"confidence {info['confidence']:.2f} below "
                         f"{BALL_AT_REST_MIN_CONFIDENCE}")
        return info

    snapped = _snap_to_nearest_blob(after, x, y)
    if snapped:
        info["snap_px"] = int(round(
            ((snapped[0] - x) ** 2 + (snapped[1] - y) ** 2) ** 0.5))
        info["snapped"] = True
        x, y = snapped
    info["xy"] = [x, y]

    if pair_path is not None:
        try:
            _render_colour_pair(
                before, after, [x, y], Path(str(pair_path)),
                f"{before_sec:.1f}s vs {after_sec:.1f}s"
                + (f" · snapped {info['snap_px']}px" if info["snapped"]
                   else ""))
            info["pair_image"] = str(pair_path)
        except Exception as exc:  # noqa: BLE001
            log.warning("ai_tracer: ball-at-rest pair render failed: %s", exc)
    if debug_path is not None:
        # IN COLOUR. It used to render the greyscale plate the old
        # pipeline worked in, which made every report look like a
        # black-and-white picture of a golf course -- and on a green,
        # white-on-green IS the signal. Nothing downstream wanted it
        # grey; it was only ever an artefact of the method that has
        # been replaced.
        try:
            marked = after.copy()
            u = max(1, int(round(max(marked.shape[:2]) / 500.0)))
            cv2.circle(marked, (x, y), 14 * u, (60, 170, 250), u + 1)
            cv2.putText(marked, "at rest", (x + 18 * u, y - 12 * u),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55 * u,
                        (60, 170, 250), u)
            cap = (f"AI, {before_sec:.1f}s vs {after_sec:.1f}s"
                   + (f", snapped {info['snap_px']}px" if info["snapped"]
                      else ""))
            cv2.putText(marked, cap,
                        (10 * u, marked.shape[0] - 12 * u),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5 * u,
                        (255, 255, 255), u)
            if not cv2.imwrite(str(debug_path), marked):
                raise OSError(f"could not write {debug_path}")
            info["image"] = str(debug_path)
        except Exception as exc:  # noqa: BLE001
            log.warning("ai_tracer: ball-at-rest render failed: %s", exc)
    return info


# ── when did it get there? ─────────────────────────────────────────────
#
# THE RESTING PLACE MAKES THIS EASY, which is why it is only ever run
# after one is found. Knowing WHERE the ball finished turns "track a
# ball falling through a windy green" into "watch one small patch of
# grass and see when it changed" -- a few hundred reads of a 40-pixel
# box, no tracking, no linking, nothing to lose.
#
# Walk backwards from the resting frame. The ball is in that patch, and
# in it, and in it, and then at some frame it is not: that is the frame
# it arrived. Before that the patch is bare grass.
#
# IT DOES NOT HAVE TO BE EXACT, and the operator said so: "bigger deal
# is landing frame so the timing of the tracer will be correct". A few
# frames either way moves the tracer's last moments imperceptibly; a
# landing frame that is seconds out makes the whole clip wrong.
LANDING_PATCH_PX = 9
LANDING_MIN_CONTRAST = 14.0
LANDING_GONE_FRAMES = 3
LANDING_MAX_WALK_SEC = 12.0


def find_landing_frame(green_path, rest_xy, rest_sec: float,
                       max_walk_sec: float = LANDING_MAX_WALK_SEC) -> dict:
    """The frame the ball arrived at `rest_xy`, walking back from rest.

    Returns {"frame", "sec", "walked_frames", "error"}. `frame` is None
    when the patch never empties inside the window -- which means the
    ball was already there when the walk began, and the honest answer
    is that this clip cannot say when it landed.
    """
    info: dict = {"frame": None, "sec": None, "walked_frames": 0,
                  "error": None}
    if not rest_xy:
        info["error"] = "no resting place to walk back from"
        return info
    cap = cv2.VideoCapture(str(green_path))
    try:
        if not cap.isOpened():
            info["error"] = "could not open the green clip"
            return info
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 60.0)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        start = max(0, min(int(round(rest_sec * fps)),
                           (total - 1) if total else 0))
        stop = max(0, start - int(round(max_walk_sec * fps)))
        x, y = int(rest_xy[0]), int(rest_xy[1])
        r = LANDING_PATCH_PX

        # READ FORWARDS, JUDGE BACKWARDS. Seeking per frame is what made
        # the first version of the plate search take minutes; one seek
        # and a sequential walk costs a fraction of it.
        cap.set(cv2.CAP_PROP_POS_FRAMES, stop)
        present: list = []
        for idx in range(stop, start + 1):
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            h, w = frame.shape[:2]
            y0, y1 = max(0, y - r), min(h, y + r + 1)
            x0, x1 = max(0, x - r), min(w, x + r + 1)
            if y1 - y0 < 3 or x1 - x0 < 3:
                info["error"] = "the resting place is off the frame"
                return info
            g = cv2.cvtColor(frame[y0:y1, x0:x1],
                             cv2.COLOR_BGR2GRAY).astype(float)
            ry0, ry1 = max(0, y - 3 * r), min(h, y + 3 * r + 1)
            rx0, rx1 = max(0, x - 3 * r), min(w, x + 3 * r + 1)
            ring = cv2.cvtColor(frame[ry0:ry1, rx0:rx1],
                                cv2.COLOR_BGR2GRAY).astype(float)
            # The ball against the grass immediately around it, which
            # is the one measurement that survives the light changing
            # over the seconds this walk covers.
            present.append((idx, float(g.max()) - float(np.median(ring))
                            >= LANDING_MIN_CONTRAST))
        info["walked_frames"] = len(present)
        if not present:
            info["error"] = "could not read the walk-back window"
            return info

        # IS IT EVEN THERE AT THE END? Without this the walk reports a
        # landing for a patch that never held a ball: scanning back
        # from the finish, the first three absent frames it meets are
        # the last three, and it calls that the arrival. Which is a
        # confident landing time for a resting place that is wrong --
        # the one thing worse than no landing time at all.
        _tail = [here for _i, here in present[-LANDING_GONE_FRAMES:]]
        if not any(_tail):
            info["error"] = ("there is no ball at that spot at the end of "
                             "the window — the resting place is wrong")
            return info

        # The last run of absence before it is there for good.
        gone = 0
        for idx, here in reversed(present):
            if here:
                gone = 0
                continue
            gone += 1
            if gone >= LANDING_GONE_FRAMES:
                info["frame"] = int(idx + LANDING_GONE_FRAMES)
                info["sec"] = round(info["frame"] / fps, 2)
                return info
        info["error"] = ("the ball is in that spot for the whole window — "
                         "it was already there when the walk began")
        return info
    finally:
        cap.release()
