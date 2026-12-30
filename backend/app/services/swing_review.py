"""Written swing analysis for a produced clip, from Claude vision.

NAMED swing_review, NOT swing_analysis, THOUGH THE BUTTON SAYS "Swing
analysis". CameraEvent.swing_analysis already exists and holds
something unrelated -- the rig's keep-or-discard verdict on whether a
clip was worth uploading at all. Both would otherwise sit in admin.py
next to _kept_swing_analysis(), three near-identical names meaning
three different things.

WHY THIS IS NOT pose_swing.py. That module reads the golfer to decide
WHERE a swing is; this one reads the same golfer to say what the swing
was like. It deliberately shares nothing with it, because pose_swing
needs MediaPipe and MediaPipe is not installed in production (it pulls
OpenCV 5.0 against our pinned 4.10, and the one version that bundled a
pose model was deleted from PyPI). Everything here runs on cv2 plus the
Anthropic client that the AI tracer already uses in prod.

THE TEMPO NUMBERS ARE MEASURED HERE, NOT BY THE MODEL. Takeaway, top
and impact come out of a motion profile at frame resolution, and the
ratio is arithmetic on those. The model is told the answer and asked to
write about it. A vision model asked to time a swing from stills will
produce a confident number that is wrong, and a golfer who owns a
launch monitor will know it is wrong.

THE CROP IS THE WHOLE TRICK. The tee camera frames the hole, so the
golfer is ~15% of frame height and illegible in a 640px frame of the
kind the tracer sends. Cropping to the golfer and upscaling turns an
unreadable subject into one where posture, spine angle and the finish
are plain. Without it the model writes generic golf advice that fits
any swing.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path

log = logging.getLogger("teevision.swing_review")

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
    HAS_CV = True
except Exception:  # noqa: BLE001  pragma: no cover
    HAS_CV = False

try:
    from anthropic import Anthropic  # type: ignore
    HAS_ANTHROPIC = True
except Exception:  # noqa: BLE001  pragma: no cover
    HAS_ANTHROPIC = False

# Matches the tracer's default rather than reaching for a newer model:
# that id is proven against this account's key in production. Override
# with SWING_AI_MODEL to move it.
MODEL = os.environ.get("SWING_AI_MODEL", "claude-opus-4-7")
MAX_RETRIES = 4

# Frames sent to the model. Twelve is what the tracer found gives a
# clear timeline without the per-image cost running away.
N_FRAMES = 12
# Upscaled crop width. Anthropic resizes above ~1568px on the long
# edge, so going past that buys nothing but tokens.
CROP_W = 768

_SCAN_W = 320  # motion scan runs small; we want timing, not detail


def available() -> tuple[bool, str | None]:
    """(usable, reason-if-not) — mirrors the tracer's availability gate."""
    if not HAS_CV:
        return False, "OpenCV not installed"
    if not HAS_ANTHROPIC:
        return False, "anthropic SDK not installed"
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False, "ANTHROPIC_API_KEY not set"
    return True, None


def _scene_cut(cap, n_frames: int, fps: float) -> int:
    """Frame index of the first hard cut, or n_frames if there is none.

    A produced clip is tee footage then green footage. The green half
    pans, and a pan moves more pixels than a swing does, so a motion
    search over the whole clip finds the camera rather than the golfer.
    Everything below looks only before this index.
    """
    prev = None
    step = max(1, int(round(fps / 6)))  # ~6 samples/sec is plenty
    for idx in range(0, n_frames, step):
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, f = cap.read()
        if not ok or f is None:
            break
        small = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (64, 36)).astype(int)
        # FIRST crossing, not the largest. A produced clip cuts to the
        # green and then again into the replay, and the replay cut is
        # usually the bigger of the two -- taking the max put the
        # boundary past the green segment and let its pan dominate
        # every search below.
        #
        # 28 mean grey levels between neighbouring samples is a
        # different scene, not a golfer moving within one.
        if prev is not None and float(np.abs(small - prev).mean()) > 28:
            # Back off one sample: the crossing is detected up to `step`
            # frames late, so the transition itself would otherwise sit
            # inside the segment, and a dissolve moves every pixel --
            # eight times more than impact does.
            return max(0, idx - step)
        prev = small
    return n_frames


# Top of the frame to ignore when hunting for the golfer. The hands
# of a player at address sit near 0.6 of frame height in this camera;
# nothing in the top quarter is ever the golfer.
_SKY_BAND = 0.25


def _ground_peak(acc):
    """(row, col) of the busiest point, ignoring the sky band.

    THE BALL FLIGHT IS NOT THE GOLFER. The old comment here said the
    only thing moving in a tee segment is the player. That was true of
    a raw segment and is false of what this actually gets handed: a
    produced clip with the tracer composited in. An animated line
    sweeping across the sky moves far more pixels than a person
    swinging, and on clip 2160 it won -- the box came out at y=0, the
    top-right corner, and the swing search then ran over open sky and
    found a peak at 0.37s. Two sibling clips from the same camera on
    the same hole put the golfer at y~505 of 1080.
    """
    band = int(acc.shape[0] * _SKY_BAND)
    if band and band < acc.shape[0]:
        acc = acc.copy()
        acc[:band] = 0.0
    return np.unravel_index(int(acc.argmax()), acc.shape)


def _golfer_box(cap, end_frame: int, fps: float, w: int, h: int):
    """The single busiest box. Kept for callers that want one; the swing
    reader uses _golfer_boxes and picks between them."""
    boxes = _golfer_boxes(cap, end_frame, fps, w, h, 1)
    return boxes[0] if boxes else None


def _golfer_boxes(cap, end_frame: int, fps: float, w: int, h: int, n: int = 3):
    """Up to `n` (x, y, bw, bh) candidates, busiest first, full-res coords.

    Accumulated frame difference across the tee segment, with the sky
    excluded -- see _ground_peak for why that is not optional.

    MORE THAN ONE, BECAUSE THE BUSIEST SPOT IS NOT ALWAYS THE GOLFER.
    A playing partner fiddling with a cart moves a little for the whole
    segment; the golfer moves a lot for two seconds. Summed over time the
    partner can win, and the analysis then reads the wrong person -- on
    a Rivertowne hole 8 clip it told a golfer their frames "don't show a
    swing" because it had cropped the man beside the push cart. The
    caller tells them apart by how BURSTY each candidate's motion is.
    """
    acc = None
    step = max(1, int(round(fps / 8)))
    prev = None
    for idx in range(0, end_frame, step):
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, f = cap.read()
        if not ok or f is None:
            break
        g = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (_SCAN_W, int(_SCAN_W * h / w)))
        if prev is not None:
            d = cv2.absdiff(g, prev).astype(float)
            acc = d if acc is None else acc + d
        prev = g
    if acc is None:
        return None
    acc = cv2.GaussianBlur(acc, (21, 21), 0)
    sx = w / float(_SCAN_W)
    # Tall enough to hold the shaft above the head at the top of the
    # backswing as well as the feet -- a box sized to the body alone
    # clips the club exactly where its plane is worth reading. The
    # motion peak lands near the hands, so the box sits slightly low
    # of it.
    bh = int(h * 0.36)
    bw = int(bh * 0.7)
    out = []
    first = None
    for _ in range(n):
        cy, cx = _ground_peak(acc)
        val = float(acc[cy, cx])
        if first is None:
            first = val
        # Later candidates must be a real second source of motion, not
        # the shoulder of the first one.
        if val <= 0 or val < 0.15 * first:
            break
        X, Y = int(cx * sx), int(cy * sx)
        x = max(0, min(w - bw, X - bw // 2))
        y = max(0, min(h - bh, Y - bh // 2 + int(bh * 0.14)))
        out.append((x, y, bw, bh))
        # Blank everything a body-width around it so the next peak is a
        # different person, not the same one again.
        r = int(bw / sx * 0.9)
        acc[max(0, cy - int(bh / sx)):cy + int(bh / sx),
            max(0, cx - r):cx + r] = 0.0
    return out


# Where the ball sits in the golfer box, as a fraction of its height.
# The band below this is what the club sweeps through at contact.
_BALL_BAND = 0.72


def _motion_profiles(cap, box, end_frame: int):
    """(whole-box, ball-band) per-frame motion energy.

    Two signals because they peak at different moments and we need
    both — see _key_frames.
    """
    x, y, bw, bh = box
    whole, low = [], []
    prev = None
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    for _ in range(end_frame):
        ok, f = cap.read()
        if not ok or f is None:
            break
        roi = cv2.cvtColor(f[y:y + bh, x:x + bw], cv2.COLOR_BGR2GRAY)
        roi = cv2.resize(roi, (96, 120))
        if prev is not None:
            d = cv2.absdiff(roi, prev).astype(float)
            whole.append(float(d.mean()))
            low.append(float(d[int(120 * _BALL_BAND):].mean()))
        prev = roi
    return np.array(whole, dtype=float), np.array(low, dtype=float)


def _key_frames(whole, low, fps: float) -> dict | None:
    """Takeaway / top / impact as frame indices.

    IMPACT IS THE BALL-BAND PEAK, NOT THE WHOLE-BOX PEAK. The whole box
    peaks mid-downswing, when the club is sweeping across the widest
    part of the crop; by contact it has reached the bottom of its arc
    and covers less ground. On the clip this was built against that is
    a 0.12s difference — 1.90s against a true impact of 2.02s — which
    is a third of the downswing and would have turned a 2:1 tempo into
    a 3:1 one. The ball-band peak lands within a frame of contact.

    THE TOP IS A DIP. The club stops dead to change direction and
    nothing else in a swing is that still, so it is the most reliable
    landmark there is. Found before the takeaway because that same
    stillness would otherwise end a backwards search early.
    """
    if whole.size < int(fps) or low.size < int(fps):
        return None
    sm = np.convolve(whole, np.ones(3) / 3.0, mode="same")
    lo_sm = np.convolve(low, np.ones(3) / 3.0, mode="same")

    # Anchor on the whole-box peak: the downswing is the largest motion
    # event in a tee segment, so this lands mid-downswing every time.
    swing = int(sm.argmax())
    peak = float(sm[swing])
    if peak <= 0 or swing < int(fps * 0.5):
        return None

    # Then impact, as the ball-band peak in the short window after it.
    # The band cannot be searched over the whole segment: the tracer
    # overlay is animated and sweeps the same pixels seconds later,
    # which on the reference clip out-peaked contact 2.20 to 2.17.
    i_lo, i_hi = swing, min(lo_sm.size, swing + int(fps * 0.30))
    if i_hi - i_lo < 2:
        return None
    impact = i_lo + int(lo_sm[i_lo:i_hi].argmax())

    # The top sits 0.25-0.35s before contact in any swing, fast or
    # slow, because downswing duration barely varies. 0.75s back is
    # generous without reaching into address.
    lo_i = max(0, impact - int(fps * 0.75))
    hi_i = max(lo_i + 1, impact - int(fps * 0.10))
    if hi_i - lo_i < 3:
        return None
    top = lo_i + int(sm[lo_i:hi_i].argmin())

    lead = sm[:max(1, top - int(fps * 0.5))]
    floor = float(np.percentile(lead, 25)) if lead.size else 0.0
    thresh = floor + 0.12 * (peak - floor)
    # STEP OUT OF THE STILLNESS AT THE TOP BEFORE LOOKING. The club is
    # nearly stopped either side of the top -- that stillness is what
    # identified it -- so when the top's own motion sits below this
    # threshold, a search starting at top-1 stops instantly and calls
    # the backswing one frame long. That is exactly what happened on
    # clip 2163: top 0.76 against a threshold of 0.94, takeaway found
    # at top-1, bailed. The clip that worked only worked because its
    # top happened to sit above its threshold. The backswing is a hump
    # between two quiet points; walk off the near side first, then the
    # next quiet frame is the far side.
    i = top - 1
    while i > 0 and sm[i] <= thresh:
        i -= 1
    takeaway = None
    while i > 0:
        if sm[i] <= thresh:
            takeaway = i
            break
        i -= 1
    if takeaway is None or top - takeaway < int(fps * 0.15):
        return None
    return {"takeaway": takeaway, "top": top, "impact": impact}


def _tempo(keys: dict, fps: float) -> dict:
    back = (keys["top"] - keys["takeaway"]) / fps
    down = (keys["impact"] - keys["top"]) / fps
    return {
        "backswing_sec": round(back, 2),
        "downswing_sec": round(down, 2),
        "ratio": round(back / down, 2) if down > 0 else None,
    }


def _finish_hold(whole, keys: dict, fps: float):
    """How long the golfer stays still once the ball has gone.

    A held, balanced finish reads as motion dropping to the address
    floor and STAYING there; coming out of the shot reads as never
    settling. Taken from the signal already computed, so it costs
    nothing and cannot disagree with the tempo taken from the same
    signal. Returns {} when there is too little footage after impact
    to say anything, rather than a number built on half a second.
    """
    sm = np.convolve(whole, np.ones(3) / 3.0, mode="same")
    after = sm[keys["impact"]:]
    if after.size < int(fps * 1.2):
        return {}
    lead = sm[:max(1, keys["takeaway"])]
    floor = float(np.median(lead)) if lead.size > 2 else 0.0
    quiet = floor + 0.10 * (float(sm.max()) - floor)
    idx = np.nonzero(after <= quiet)[0]
    if idx.size == 0:
        # Never settles inside the footage we have.
        return {"settle_sec": None, "held_sec": 0.0,
                "cut_short": False}
    settle = int(idx[0])
    run = 0
    for v in after[settle:]:
        if v > quiet:
            break
        run += 1
    return {
        "settle_sec": round(settle / fps, 2),
        "held_sec": round(run / fps, 2),
        # The clip ending is not the golfer moving. Without this the
        # model would read a short tee segment as a short finish.
        "cut_short": settle + run >= after.size,
    }


def _swing_shape(whole, keys: dict, fps: float, n: int = 64):
    """The swing's motion curve, resampled and normalised.

    Two swings with the same shape here are the same swing made twice,
    whatever their absolute speed. Compared across a round by
    _repeatability. Not reported to the golfer directly.
    """
    a = keys["takeaway"]
    b = min(whole.size, keys["impact"] + int(fps * 0.5))
    seg = whole[a:b]
    if seg.size < 8:
        return None
    x = np.interp(np.linspace(0, seg.size - 1, n), np.arange(seg.size), seg)
    x = x - x.mean()
    norm = float(np.linalg.norm(x))
    return x / norm if norm > 0 else None


def _repeatability(shapes: list) -> dict:
    """How alike this round's swings are, 1.0 being identical.

    Tempo answers "how fast"; this answers "the same way twice", and
    they are not the same question -- two swings can share a ratio and
    look nothing alike. Having it measured means tempo is no longer
    the only number in the room.
    """
    good = [x for x in shapes if x is not None]
    if len(good) < 2:
        return {}
    cors = [float(np.dot(good[i], good[j]))
            for i in range(len(good)) for j in range(i + 1, len(good))]
    return {"mean": round(sum(cors) / len(cors), 2),
            "low": round(min(cors), 2), "n": len(good)}


def _frame_plan(keys: dict, fps: float, n: int) -> list:
    """Which frames to send.

    Few frames go to the POSITIONS, not to an even sweep. Five evenly
    spaced frames across this window land at 0.70/1.23/1.77/2.32/2.85
    on the reference swing -- which misses impact at 2.00 entirely, the
    single most informative frame there is. With enough frames an even
    sweep reads as a timeline and is the better picture.
    """
    start = max(0, keys["takeaway"] - int(fps * 0.35))
    end = keys["impact"] + int(fps * 0.85)
    if n >= 8:
        return [int(round(v)) for v in np.linspace(start, end, n)]
    # Most informative first, so a smaller n simply takes fewer.
    ranked = [
        keys["impact"],                                     # impact
        keys["top"],                                        # top
        start,                                              # address
        end,                                                # finish
        (keys["takeaway"] + keys["top"]) // 2,              # mid-backswing
    ]
    return sorted(ranked[:n])


def _crops(cap, box, keys: dict, fps: float, n: int) -> list[tuple[float, bytes]]:
    """(timestamp, jpeg) across the swing, cropped to the golfer."""
    x, y, bw, bh = box
    idxs = _frame_plan(keys, fps, n)
    out = []
    for idx in idxs:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, f = cap.read()
        if not ok or f is None:
            continue
        crop = f[y:y + bh, x:x + bw]
        if crop.size == 0:
            continue
        scale = CROP_W / float(crop.shape[1])
        crop = cv2.resize(
            crop, (CROP_W, int(round(crop.shape[0] * scale))),
            interpolation=cv2.INTER_CUBIC,
        )
        ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if ok:
            out.append((idx / fps, bytes(buf)))
    return out


_SYSTEM = (
    "You are a PGA teaching professional writing a short analysis for an "
    "amateur golfer who has just played a par 3 and paid for the video.\n\n"
    "WHAT YOU ARE LOOKING AT: consecutive frames of one swing from a fixed "
    "camera behind the tee — a down-the-line view — cropped to the golfer "
    "and enlarged. Frames run in order and each is labelled with its time.\n\n"
    "WHAT YOU MAY COMMENT ON, because it is visible from this angle: setup "
    "posture and spine angle, stance width, knee flex and whether it "
    "survives the backswing, how the arms hang, the takeaway's first move, "
    "trail elbow and lead arm structure, the shoulder turn, how far the head "
    "moves and whether its height holds, the shaft's steepness, whether the "
    "hips slide or turn, early extension or standing up through the ball, "
    "extension and release past it, trail foot work, and the balance and "
    "completeness of the finish. Tempo is one thing among these, not the "
    "point of the exercise.\n\n"
    "WHAT YOU MUST NEVER STATE, because one camera behind the tee cannot "
    "measure it: club path, face angle, attack angle, clubhead or ball speed, "
    "smash factor, spin, weight distribution percentages, or any rotation in "
    "degrees. Do not estimate them. Do not hedge them into existence.\n\n"
    "The tempo figures in the user message were measured from the video at "
    "frame resolution. Use them as given. Never invent others. For reference "
    "tour players average near 3:1 backswing-to-downswing; most amateurs run "
    "quicker, nearer 2:1.\n\n"
    "TONE: this golfer is a paying customer, not a student who asked to be "
    "corrected. Be specific and honest — say the real thing — but frame a "
    "fault as what it costs them and what to do instead, never as a verdict "
    "on them. If the swing is good, say so plainly rather than manufacturing "
    "problems. If the frames are too unclear to read something, leave it out.\n\n"
    "Return your answer with the swing_review tool. 3-5 items in good, "
    "1-3 in costing, 2-3 in improve. Each item one sentence. Address "
    "the golfer as 'you'."
)


def _extract_json(text: str) -> dict | None:
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("```")[1] if "```" in t[3:] else t[3:]
        t = t[4:] if t.lower().startswith("json") else t
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(t[start:end + 1])
    except Exception:  # noqa: BLE001
        return None


def read_swing(video_path: Path, n_frames: int = N_FRAMES) -> dict:
    """Measure the swing in one tee clip and cut the frames for it.

    Shared by the single-clip and whole-round paths so the measuring
    is done one way only. Returns {"error": ...} instead of raising --
    one unreadable clip must not sink a round of four.
    """
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"error": "could not open the video"}
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if n < int(fps) or not w or not h:
            return {"error": "clip too short to analyse"}

        tee_end = _scene_cut(cap, n, fps)
        boxes = _golfer_boxes(cap, tee_end, fps, w, h)
        if not boxes:
            return {"error": "could not find the golfer"}

        # The golfer is the candidate whose motion comes in one big
        # burst: a swing is a few seconds of violence between long
        # stillness. Someone shuffling beside a cart moves steadily and
        # scores low on peak-to-typical, however much they move in total.
        best = None
        for bx in boxes:
            wh, lw = _motion_profiles(cap, bx, tee_end)
            k = _key_frames(wh, lw, fps)
            if not k:
                continue
            sm = np.convolve(wh, np.ones(3) / 3.0, mode="same")
            burst = float(sm.max()) / (float(np.median(sm)) + 1e-6)
            # Does the timing look like a golf swing at all? A real
            # downswing is a quarter to a third of a second; a person
            # lifting a bag or walking off takes twice that, or far less.
            t = _tempo(k, fps)
            plausible = (
                0.4 <= t["backswing_sec"] <= 2.0
                and 0.15 <= t["downswing_sec"] <= 0.45
                and t["ratio"] is not None and 1.3 <= t["ratio"] <= 5.5
            )
            rank = (plausible, burst)
            if best is None or rank > best[0]:
                best = (rank, bx, wh, lw, k)
        if best is None:
            return {"error": "could not find a swing in the tee view"}
        _, box, whole, low, keys = best

        frames = _crops(cap, box, keys, fps, n_frames)
        if len(frames) < max(4, n_frames // 2):
            return {"error": "could not read enough frames"}
    finally:
        cap.release()

    return {
        "fps": fps,
        "keys_sec": {k: round(v / fps, 2) for k, v in keys.items()},
        "tempo": _tempo(keys, fps),
        "finish": _finish_hold(whole, keys, fps),
        "shape": _swing_shape(whole, keys, fps),
        "frames": frames,
    }


def _image_block(jpeg: bytes) -> dict:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/jpeg",
            "data": base64.standard_b64encode(jpeg).decode("ascii"),
        },
    }


# ASKING FOR JSON IN A PROMPT IS A REQUEST; A TOOL SCHEMA IS A
# CONTRACT. Asking produced "model did not return usable JSON" in
# production -- one message covering a fenced block, a sentence of
# preamble, a truncated object and a reply that parsed but was keyed
# differently, with no way to tell which. Forced tool use removes the
# whole class: the model cannot answer in prose, and the SDK hands
# back a parsed dict.
_TOOL = {
    "name": "swing_review",
    "description": "Return the written analysis of the golfer's swing.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {
                "type": "string",
                "description": (
                    "Two short paragraphs of plain text, separated by a "
                    "blank line. No markdown, no headings."
                ),
            },
            "good": {
                "type": "array", "items": {"type": "string"},
                "description": "3-5 one-sentence items: what is working.",
            },
            "costing": {
                "type": "array", "items": {"type": "string"},
                "description": "1-3 one-sentence items: what is costing shots.",
            },
            "improve": {
                "type": "array", "items": {"type": "string"},
                "description": "2-3 one-sentence items: what to work on.",
            },
        },
        "required": ["summary", "good", "costing", "improve"],
    },
}


def _ask(system: str, content: list, max_tokens: int = 1600,
         tool: dict | None = None, model: str | None = None) -> dict:
    """One vision call. Returns the filled tool input or {"error": ...}."""
    _TOOL_ = tool or _TOOL
    forced = {"type": "tool", "name": _TOOL_["name"]}
    resp = None
    for choice, sys_ in ((forced, system), ({"type": "auto"}, system + (
            "\n\nYou MUST answer by calling the " + _TOOL_["name"] + " tool, with every required field."))):
        try:
            client = Anthropic(max_retries=MAX_RETRIES)
            resp = client.messages.create(
                model=model or MODEL, max_tokens=max_tokens, system=sys_,
                tools=[_TOOL_], tool_choice=choice,
                messages=[{"role": "user", "content": content}],
            )
            break
        except Exception as exc:  # noqa: BLE001
            # Some newer models refuse a forced tool_choice. Ask again
            # letting the model choose; the prompt tells it to use the tool.
            if choice is forced and "tool_choice" in str(exc):
                continue
            log.warning("swing_review: model call failed: %s", exc)
            return {"error": f"model call failed: {exc}"}
    if resp is None:
        return {"error": "model call failed"}

    for b in resp.content:
        if getattr(b, "type", "") == "tool_use" and b.name == _TOOL_["name"]:
            data = dict(b.input) if isinstance(b.input, dict) else {}
            if data.get("summary"):
                u = getattr(resp, "usage", None)
                data["_usage"] = {"in": getattr(u, "input_tokens", None),
                                  "out": getattr(u, "output_tokens", None)}
                return data
            break

    # Fallbacks below are for a reply that came back some other way.
    # Each error says which thing went wrong, because the single
    # message that covered all of them was the reason this took a
    # deploy to diagnose instead of a glance at the log.
    raw = "".join(
        b.text for b in resp.content if getattr(b, "type", "") == "text"
    )
    data = _extract_json(raw)
    if data and data.get("summary"):
        return data
    if getattr(resp, "stop_reason", None) == "max_tokens":
        log.warning("swing_review: truncated at max_tokens=%s", max_tokens)
        return {"error": "the analysis ran past its length limit"}
    log.warning(
        "swing_review: unusable reply, stop_reason=%s, text=%r",
        getattr(resp, "stop_reason", None), raw[:600],
    )
    return {"error": "the model did not answer in the expected shape"}


def _shaped(data: dict, **extra) -> dict:
    out = {
        "ok": True,
        "summary": str(data.get("summary") or ""),
        "good": [str(s) for s in (data.get("good") or [])][:6],
        "costing": [str(s) for s in (data.get("costing") or [])][:4],
        "improve": [str(s) for s in (data.get("improve") or [])][:4],
        "model": MODEL,
    }
    out.update(extra)
    return out


def analyse(video_path: Path, hole: int | None = None,
            course: str | None = None) -> dict:
    """Written analysis of the one swing in `video_path`.

    Returns {"ok": False, "error": ...} rather than raising: this hangs
    off a button and a failure should say why on the card, not 500.
    """
    ok, why = available()
    if not ok:
        return {"ok": False, "error": why}

    read = read_swing(video_path, N_FRAMES)
    if "error" in read:
        return {"ok": False, "error": read["error"]}
    tempo, keys, frames = read["tempo"], read["keys_sec"], read["frames"]

    where = [x for x in (course, f"hole {hole}" if hole is not None else None) if x]
    content: list = [{
        "type": "text",
        "text": (
            f"{len(frames)} frames of one swing"
            + (f" at {' · '.join(where)}" if where else "")
            + f", {read['fps']:.0f}fps, down-the-line.\n\n"
            f"MEASURED FROM THE VIDEO:\n"
            f"- backswing {tempo['backswing_sec']}s\n"
            f"- downswing {tempo['downswing_sec']}s\n"
            f"- ratio {tempo['ratio']}:1\n\n"
            f"Takeaway {keys['takeaway']}s, top {keys['top']}s, "
            f"impact {keys['impact']}s."
        ),
    }]
    for t, jpeg in frames:
        content.append({"type": "text", "text": f"{t:.2f}s:"})
        content.append(_image_block(jpeg))

    data = _ask(_SYSTEM, content, max_tokens=1600)
    if "error" in data:
        return {"ok": False, "error": data["error"]}
    return _shaped(data, tempo=tempo, frames_used=len(frames))


# ── THE WHOLE ROUND ────────────────────────────────────────────────
#
# Four par 3s, four swings, ONE analysis. Not four analyses stapled
# together: the thing worth telling a golfer after a round is what
# REPEATED, and that is invisible from any single swing. A fault that
# shows up once is a bad swing; the same fault in all four is their
# swing.
#
# Tempo is where this pays off most. A single ratio is a number with
# no context. Four of them have a spread, and a golfer whose tempo
# swings from 1.8 to 3.1 across a round has a different problem from
# one who repeats 2.1 every time, even though their averages match.

# Frames per swing in a round read. Five covers address, backswing,
# top, impact and finish; four swings of twelve would be 48 images
# for one answer, which costs real money and buys repetition.
ROUND_FRAMES = 5


def _spread(ratios: list) -> dict:
    vals = [r for r in ratios if r]
    if not vals:
        return {}
    lo, hi = min(vals), max(vals)
    return {
        "mean": round(sum(vals) / len(vals), 2),
        "low": lo, "high": hi,
        "spread": round(hi - lo, 2),
        "n": len(vals),
    }


_ROUND_SYSTEM = (
    "You are a PGA teaching professional writing one analysis of a "
    "golfer's whole round for them to read after they played. They paid "
    "for the videos; this comes with them.\n\n"
    "WHAT YOU ARE LOOKING AT: several swings from one round, each from a "
    "fixed camera behind the tee — a down-the-line view — cropped to the "
    "golfer and enlarged. Frames are labelled with the hole they came "
    "from and run in order within each swing.\n\n"
    "WRITE ABOUT THE ROUND, NOT THE SWINGS ONE BY ONE. What you are "
    "looking for is what REPEATS. A fault in one swing is a bad swing; "
    "the same fault in every swing is their golf swing, and that is the "
    "only thing worth them working on. Say plainly when something shows "
    "up every time, and say when something varied from hole to hole — "
    "inconsistency is itself the finding. You may name a hole as an "
    "example, but do not walk through them in turn.\n\n"
    "WHAT YOU MAY COMMENT ON, because it is visible from this angle: "
    "setup posture and spine angle, stance width, knee flex and whether "
    "it survives the backswing, how the arms hang, the takeaway's first "
    "move, trail elbow and lead arm structure, the shoulder turn, how "
    "far the head moves and whether its height holds, the shaft's "
    "steepness, whether the hips slide or turn, early extension or "
    "standing up through the ball, extension and release past it, trail "
    "foot work, and the balance and completeness of the finish. That is "
    "a long list on purpose: there is far more in a swing than its "
    "tempo, and a golfer who gets the same note every round stops "
    "reading them.\n\n"
    "WHAT YOU MUST NEVER STATE, because one camera behind the tee cannot "
    "measure it: club path, face angle, attack angle, clubhead or ball "
    "speed, smash factor, spin, weight distribution percentages, or any "
    "rotation in degrees. Do not estimate them. Do not hedge them into "
    "existence.\n\n"
    "THE MEASURED FIGURES ARE FACTS; USE THEM AS GIVEN AND NEVER INVENT "
    "OTHERS. Tour players average near 3:1 backswing-to-downswing; most "
    "amateurs run quicker, nearer 2:1, and a tempo spread above about "
    "0.6 across a round is worth naming. A swing-to-swing likeness "
    "below about 0.6 says the swing itself is not repeating, which is a "
    "different and usually bigger problem than tempo. A finish that "
    "never settles says they are falling out of the shot.\n\n"
    "DO NOT DEFAULT TO TEMPO. It is one measurement of several and it "
    "is not automatically the headline. Open with whatever is genuinely "
    "most out of the ordinary for THIS round — and if the measurements "
    "are all unremarkable, say so briefly and spend the space on what "
    "you can see in the frames instead, which is most of what a coach "
    "standing behind them would actually talk about.\n\n"
    "TONE: a paying customer, not a student who asked to be corrected. "
    "Be specific and honest — say the real thing — but frame a fault as "
    "what it costs them and what to do instead. If the golf is good, say "
    "so plainly rather than manufacturing problems. If the frames cannot "
    "support a point, leave it out.\n\n"
    "Return your answer with the swing_review tool. 3-5 items in good, "
    "1-3 in costing, 2-3 in improve. Each item one sentence. Address "
    "the golfer as 'you'."
)


# VARIETY THAT COMES FROM INVENTION IS WORTHLESS. A golfer's swing
# does not change much between rounds, so an honest second analysis
# WILL land on the same fault -- and dressing that up as something new
# is how a coaching product starts lying. The way to tell a returning
# golfer something they have not heard is to tell them what CHANGED,
# which needs last time's numbers, not a louder instruction to vary.
_RETURNING = (
    "THIS GOLFER HAS PLAYED BEFORE, AND YOU ARE GIVEN WHAT THEY WERE "
    "TOLD LAST TIME. They have paid again. An analysis that reads like "
    "the last one is worth nothing to them.\n\n"
    "LEAD WITH WHAT CHANGED. The tempo figures on both rounds were "
    "measured from video, so compare them directly and say whether the "
    "spread tightened or widened. If something they were told to work "
    "on has actually improved, SAY THAT FIRST — it is the most useful "
    "sentence you can write and it is why they came back.\n\n"
    "NEVER INVENT A CHANGE. If the numbers barely moved, say plainly "
    "that it looks much the same, and be useful about why it might not "
    "have shifted yet. A golfer told they improved when they did not "
    "will stop believing any of this, and they will be right to.\n\n"
    "DO NOT HAND BACK THE SAME DRILLS. If a fault is still there, the "
    "advice you already gave has failed to move it, so give a "
    "different way into it rather than the same sentence again.\n\n"
    "Where several observations are equally true, prefer the ones you "
    "did not already make. A swing holds more than three points.\n\n"
    "DO NOT OPEN ON THE SAME MEASUREMENT TWO ROUNDS RUNNING unless it "
    "is still plainly the standout. Tempo, how repeatable the swing "
    "is, and the finish are three different readings and there is "
    "more besides in the frames; a golfer who gets the same opening "
    "paragraph every round has stopped being told anything."
)


def _history_lines(history: list | None) -> list:
    """Earlier rounds, compact, for the prompt.

    Only the measured tempo and what the golfer was told to work on.
    Not the prose: handing a model its own last answer invites it to
    paraphrase instead of look.
    """
    out = []
    for h in history or []:
        head = " · ".join(
            str(x) for x in (h.get("when"), h.get("course")) if x
        ) or "an earlier round"
        t = h.get("tempo") or {}
        if t.get("mean") is not None:
            line = f"- {head}: tempo {t['mean']}:1"
            if t.get("spread"):
                line += f", spread {t['spread']} ({t.get('low')} to {t.get('high')})"
            if t.get("n"):
                line += f" over {t['n']} swings"
        else:
            line = f"- {head}: tempo not measured"
        out.append(line)
        # Both lists, because repetition is as much about naming the
        # same fault again as about prescribing the same drill.
        for item in (h.get("costing") or [])[:2]:
            out.append(f"    you called out: {item}")
        for item in (h.get("improve") or [])[:3]:
            out.append(f"    you told them: {item}")
    return out


def analyse_round(swings: list, course: str | None = None,
                  history: list | None = None) -> dict:
    """One analysis across a round's tee clips.

    `swings` is [{"clip_id": int, "hole": int|None, "path": Path}, ...].
    Clips that cannot be read are reported in `skipped` and the rest
    still produce an answer -- a golfer with one unreadable clip should
    not get an error instead of a round.
    """
    ok, why = available()
    if not ok:
        return {"ok": False, "error": why}
    if not swings:
        return {"ok": False, "error": "no tee clips in this round"}

    reads, skipped = [], []
    for sw in swings:
        r = read_swing(sw["path"], ROUND_FRAMES)
        if "error" in r:
            skipped.append({"clip_id": sw.get("clip_id"), "why": r["error"]})
            continue
        reads.append((sw, r))

    if not reads:
        return {"ok": False,
                "error": "no swing could be read from this round",
                "skipped": skipped}

    per_hole = [{
        "clip_id": sw.get("clip_id"),
        "hole": sw.get("hole"),
        "tempo": r["tempo"],
        "finish": r.get("finish") or {},
    } for sw, r in reads]
    tempo = _spread([p["tempo"].get("ratio") for p in per_hole])
    repeat = _repeatability([r.get("shape") for _, r in reads])

    lines = [
        f"{len(reads)} swing(s) from one round"
        + (f" at {course}" if course else "") + ", down-the-line.",
        "",
        "MEASURED FROM THE VIDEO AT FRAME RESOLUTION. These are facts.",
        "Everything else is yours to read from the frames.",
        "",
        "Tempo, backswing:downswing —",
    ]
    for p in per_hole:
        t = p["tempo"]
        lines.append(
            f"- hole {p['hole'] if p['hole'] is not None else '?'}: "
            f"{t['backswing_sec']}s / {t['downswing_sec']}s = {t['ratio']}:1"
        )
    if tempo:
        lines.append(
            f"- across the round: mean {tempo['mean']}:1, "
            f"range {tempo['low']}-{tempo['high']}, spread {tempo['spread']}"
        )

    held = [p for p in per_hole if p["finish"]]
    if held:
        lines += ["", "Finish, from contact until they stop moving —"]
        for p in held:
            f = p["finish"]
            hole = p["hole"] if p["hole"] is not None else "?"
            if f.get("settle_sec") is None:
                lines.append(f"- hole {hole}: still moving when the clip ends")
            else:
                tail = " (clip ends here, so it may be longer)" if f.get("cut_short") else ""
                lines.append(
                    f"- hole {hole}: settled {f['settle_sec']}s after contact, "
                    f"then still for {f['held_sec']}s{tail}"
                )

    if repeat:
        lines += [
            "",
            f"Swing-to-swing likeness: {repeat['mean']} average, "
            f"{repeat['low']} at worst, over {repeat['n']} swings. "
            "1.00 would be the same swing made twice. This is the SHAPE "
            "of the motion, not its speed — two swings can share a tempo "
            "and look nothing alike.",
        ]

    hist = _history_lines(history)
    if hist:
        lines += ["", "EARLIER ROUNDS BY THIS GOLFER (most recent first):"] + hist
    content: list = [{"type": "text", "text": "\n".join(lines)}]
    for sw, r in reads:
        hole = sw.get("hole")
        content.append({"type": "text", "text":
                        f"\n=== hole {hole if hole is not None else '?'} ==="})
        for t, jpeg in r["frames"]:
            content.append({"type": "text", "text": f"{t:.2f}s:"})
            content.append(_image_block(jpeg))

    system = _ROUND_SYSTEM + ("\n\n" + _RETURNING if hist else "")
    data = _ask(system, content, max_tokens=2000)
    if "error" in data:
        return {"ok": False, "error": data["error"], "skipped": skipped}

    return _shaped(data, tempo=tempo, per_hole=per_hole,
                   swings_used=len(reads), skipped=skipped,
                   compared_with=len(history or []))



# ── ONE SWING, REMEMBERING THE LAST ONES ───────────────────────────
#
# The player console's Swing Analysis page. Each swing gets its own
# stored analysis, and every analysis after the first is written with
# the golfer's earlier swings in view, so it can say what got better,
# what got worse and what did not move.
#
# THE COMPARISONS THAT CAN BE NUMBERS ARE NUMBERS. Tempo, finish and
# swing-to-swing likeness are measured, so their change is computed here
# and handed to the model as fact and returned to the page as fact. The
# model is only allowed to call a visual thing (posture, head movement,
# the finish picture) better or worse when it can see it in the frames,
# and is told that "no clear change" is a complete, welcome answer.

# Bumped when the golfer-finding changes in a way that makes older saved
# analyses untrustworthy. Version 1 (no field) could crop a bystander.
READER_VERSION = 2


def can_redo(review: dict | None) -> bool:
    """A saved analysis that may be regenerated on request: made by the
    old reader, or before stills were kept."""
    r = review or {}
    return bool(r.get("ok")) and ((r.get("reader") or 1) < READER_VERSION or not r.get("stills"))

_SWING_SYSTEM = (
    _SYSTEM.replace(
        "Return your answer with the swing_review tool. 3-5 items in good, "
        "1-3 in costing, 2-3 in improve. Each item one sentence. Address "
        "the golfer as 'you'.",
        "Return your answer with the swing_review tool. 3-5 items in good, "
        "1-3 in costing, 2-3 in improve. Each item one sentence. Address "
        "the golfer as 'you'.\n\n"
        "HONESTY IS THE PRODUCT. This golfer wants a real read, not "
        "reassurance. Do not praise things that are ordinary. Do not "
        "soften a real fault into a vague suggestion. Do not pad to hit "
        "the item counts: fewer true items beat more padded ones. One "
        "swing is one swing, so say what this swing showed, and do not "
        "diagnose their whole game from it.",
    )
)

_SWING_HISTORY = (
    "\n\nTHIS GOLFER HAS EARLIER ANALYSED SWINGS, listed in the message "
    "with what they were told. Fill vs_before.\n"
    "- Compare against those swings only. NEVER invent a trend. If you "
    "cannot see a clear difference, direction is 'same' or you leave the "
    "topic out.\n"
    "- The MEASURED changes in the message are facts: a tempo ratio that "
    "moved by less than 0.15, or a settle time by less than 0.15s, has "
    "NOT meaningfully changed, so call it 'same'.\n"
    "- A fault you named before that is still visible: say it is still "
    "there ('same') or worse, and give a different way into fixing it, "
    "not the same sentence again.\n"
    "- A fault that is gone or clearly reduced: say so plainly, first.\n"
    "- Calling something 'worse' is as welcome as 'better' when it is "
    "true. Do not flatter."
)

_TOOL_SWING = {
    "name": "swing_review",
    "description": "Return the written analysis of one swing.",
    "input_schema": {
        "type": "object",
        "properties": {
            "swing_visible": {
                "type": "boolean",
                "description": (
                    "True only if the frames show the golfer actually making "
                    "a swing (address through finish). False if they show "
                    "someone standing, walking, waiting, a different person, "
                    "or the frames are too unclear. Be strict: if false, the "
                    "other fields are ignored."
                ),
            },
            **_TOOL["input_schema"]["properties"],
            "still_notes": {
                "type": "object",
                "description": (
                    "One sentence each on what is visible in the four still "
                    "frames named in the message. Say what you SEE in that "
                    "frame (posture, arm position, head, balance), good or bad. "
                    "Leave a key out if the frame is unclear."
                ),
                "properties": {k: {"type": "string"} for k in ("address", "top", "impact", "finish")},
            },
            "vs_before": {
                "type": "array",
                "description": (
                    "Only when earlier swings were supplied. 1-5 items, "
                    "each one thing that is better, worse, the same or new "
                    "compared with earlier swings. Empty if there is "
                    "nothing honest to say."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string",
                                  "description": "Two to four words, e.g. 'Tempo' or 'Head movement'."},
                        "direction": {"type": "string",
                                      "enum": ["better", "worse", "same", "new"]},
                        "note": {"type": "string",
                                 "description": "One sentence saying what changed, or what did not."},
                    },
                    "required": ["topic", "direction", "note"],
                },
            },
        },
        "required": ["swing_visible", "summary", "good", "costing", "improve"],
    },
}


def _measured_vs_before(tempo: dict, finish: dict, shape, history: list) -> list:
    """Changes that are arithmetic, not opinion. [{topic, now, before, direction, note}]."""
    out = []
    prior = [h for h in history if (h.get("tempo") or {}).get("ratio")]
    if tempo.get("ratio") and prior:
        before = sum(h["tempo"]["ratio"] for h in prior) / len(prior)
        d = tempo["ratio"] - before
        # 3:1 is the tour reference and amateurs run quicker, so moving
        # toward 3 is the improvement; within 0.15 is noise at 30fps.
        if abs(d) < 0.15:
            direction = "same"
        else:
            direction = "better" if abs(tempo["ratio"] - 3.0) < abs(before - 3.0) else "worse"
        out.append({"topic": "Tempo", "now": f"{tempo['ratio']}:1",
                    "before": f"{round(before, 2)}:1", "direction": direction,
                    "note": f"Backswing to downswing was {tempo['ratio']}:1, against an average of "
                            f"{round(before, 2)}:1 on your earlier analysed swings (tour average is about 3:1)."})
    sn = finish.get("settle_sec")
    sb = [h["finish"]["settle_sec"] for h in history
          if (h.get("finish") or {}).get("settle_sec") is not None]
    if sn is not None and sb and not finish.get("cut_short"):
        before = sum(sb) / len(sb)
        d = sn - before
        direction = "same" if abs(d) < 0.15 else ("better" if d < 0 else "worse")
        out.append({"topic": "Time to settle after contact", "now": f"{sn}s",
                    "before": f"{round(before, 2)}s", "direction": direction,
                    "note": f"You were still after {sn}s, against about {round(before, 2)}s before."})
    if shape is not None:
        cors = []
        for h in history:
            hs = h.get("shape")
            if hs and len(hs) == len(shape):
                cors.append(float(np.dot(np.asarray(hs), shape)))
        if cors:
            m = round(sum(cors) / len(cors), 2)
            out.append({"topic": "Likeness to your earlier swings", "now": f"{m}",
                        "before": None, "direction": "new",
                        "note": f"The motion of this swing matched your earlier ones at {m} "
                                "(1.00 would be the identical swing; this is the shape of the motion, not the ball flight)."})
    return out


def _still_picks(frames: list, keys: dict) -> list:
    """The four frames worth showing: address, top, impact, finish, as
    (label, index into frames). Nearest sent frame to each landmark."""
    times = [t for t, _ in frames]
    want = [("address", max(0.0, keys["takeaway"] - 0.1)), ("top", keys["top"]),
            ("impact", keys["impact"]), ("finish", times[-1])]
    out, used = [], set()
    for label, t in want:
        i = min(range(len(times)), key=lambda j: abs(times[j] - t))
        if i in used:
            continue
        used.add(i)
        out.append((label, i))
    return out


def _prepare_swing(video_path: Path, hole, course, history) -> dict:
    """Read the video and build the request, once, so the same frames and
    prompt can go to more than one model."""
    ok, why = available()
    if not ok:
        return {"error": why}
    read = read_swing(video_path, N_FRAMES)
    if "error" in read:
        return {"error": read["error"]}
    tempo, keys, frames = read["tempo"], read["keys_sec"], read["frames"]
    finish, shape = read.get("finish") or {}, read.get("shape")
    history = history or []
    picks = _still_picks(frames, keys)

    where = [x for x in (course, f"hole {hole}" if hole is not None else None) if x]
    lines = [
        f"{len(frames)} frames of one swing"
        + (f" at {' · '.join(where)}" if where else "")
        + f", {read['fps']:.0f}fps, down-the-line.",
        "",
        "MEASURED FROM THE VIDEO:",
        f"- backswing {tempo['backswing_sec']}s, downswing {tempo['downswing_sec']}s, "
        f"ratio {tempo['ratio']}:1",
        f"- takeaway {keys['takeaway']}s, top {keys['top']}s, impact {keys['impact']}s",
    ]
    if finish.get("settle_sec") is not None:
        lines.append(f"- settled {finish['settle_sec']}s after contact"
                     + (" (clip ends here, so it may be longer)" if finish.get("cut_short") else ""))
    lines += ["", "STILL FRAMES TO COMMENT ON in still_notes: "
              + ", ".join(f"{lab} = the frame at {frames[i][0]:.2f}s" for lab, i in picks) + "."]
    measured = _measured_vs_before(tempo, finish, shape, history)
    if history:
        lines += ["", "EARLIER ANALYSED SWINGS BY THIS GOLFER (oldest first):"]
        for h in history[-6:]:
            t = h.get("tempo") or {}
            head = " · ".join(str(x) for x in (h.get("when"), h.get("course"),
                                              f"hole {h['hole']}" if h.get("hole") else None) if x)
            lines.append(f"- {head or 'earlier swing'}: tempo {t.get('ratio', 'not measured')}:1")
            for item in (h.get("costing") or [])[:2]:
                lines.append(f"    named as costing them: {item}")
            for item in (h.get("improve") or [])[:2]:
                lines.append(f"    told to work on: {item}")
        if measured:
            lines += ["", "MEASURED CHANGES (facts, computed from the video):"]
            lines += [f"- {m['topic']}: {m['note']} [{m['direction']}]" for m in measured]
    content: list = [{"type": "text", "text": "\n".join(lines)}]
    for t, jpeg in frames:
        content.append({"type": "text", "text": f"{t:.2f}s:"})
        content.append(_image_block(jpeg))
    return {
        "system": _SWING_SYSTEM + (_SWING_HISTORY if history else ""),
        "content": content, "tempo": tempo, "finish": finish, "shape": shape,
        "measured": measured, "history": history, "frames": frames, "picks": picks,
    }


def _finish_swing(data: dict, prep: dict) -> dict:
    """Model reply -> the stored/returned analysis dict."""
    if "error" in data:
        return {"ok": False, "error": data["error"]}
    if data.get("swing_visible") is False:
        # Not saved, not shown as an analysis: a read of the wrong
        # person is worse than none.
        return {"ok": False, "error": "We couldn't find your swing in this clip, so there's nothing honest to say about it."}
    history, shape = prep["history"], prep["shape"]
    vs = []
    for v in (data.get("vs_before") or [])[:5] if history else []:
        if isinstance(v, dict) and v.get("note"):
            d = v.get("direction") if v.get("direction") in ("better", "worse", "same", "new") else "same"
            vs.append({"topic": str(v.get("topic") or "")[:60], "direction": d, "note": str(v["note"])})
    notes = data.get("still_notes") if isinstance(data.get("still_notes"), dict) else {}
    return _shaped(
        data, tempo=prep["tempo"], finish=prep["finish"],
        shape=[round(float(x), 4) for x in shape] if shape is not None else None,
        measured=prep["measured"], vs_before=vs, compared_with=len(history),
        frames_used=len(prep["frames"]), reader=READER_VERSION,
        still_notes={k: str(v) for k, v in notes.items() if k in ("address", "top", "impact", "finish") and v},
    )


def analyse_swing(video_path: Path, hole: int | None = None,
                  course: str | None = None, history: list | None = None) -> dict:
    """Analysis of one swing, aware of the golfer's earlier analysed swings.

    Returns the _shaped() dict plus `measured`, `vs_before`, `still_notes`,
    and `_stills` ([(label, t, jpeg)] for the caller to save and then
    drop). `shape`/`finish` are kept so this swing can be someone's history.
    """
    prep = _prepare_swing(video_path, hole, course, history)
    if "error" in prep:
        return {"ok": False, "error": prep["error"]}
    out = _finish_swing(_ask(prep["system"], prep["content"], max_tokens=2200,
                             tool=_TOOL_SWING), prep)
    if out.get("ok"):
        out["_stills"] = [(lab, prep["frames"][i][0], prep["frames"][i][1]) for lab, i in prep["picks"]]
    return out


# TEMPORARY, for choosing a model. Assumed list prices per million tokens
# (input, output); the real bill is in the Anthropic console.
_PRICES = {"opus": (5.0, 25.0), "sonnet": (3.0, 15.0), "haiku": (1.0, 5.0)}


def compare_models(video_path: Path, hole, course, history, models: list) -> dict:
    """Same frames, same prompt, each model in turn. Nothing is saved."""
    import time
    prep = _prepare_swing(video_path, hole, course, history)
    if "error" in prep:
        return {"ok": False, "error": prep["error"]}
    runs = []
    for m in models:
        t0 = time.time()
        data = _ask(prep["system"], prep["content"], max_tokens=2200, tool=_TOOL_SWING, model=m)
        secs = round(time.time() - t0, 1)
        usage = data.pop("_usage", None) if isinstance(data, dict) else None
        out = _finish_swing(data, prep)
        cost = None
        if usage and usage.get("in") is not None:
            fam = next((k for k in _PRICES if k in m), None)
            if fam:
                pi, po = _PRICES[fam]
                cost = round((usage["in"] * pi + (usage.get("out") or 0) * po) / 1e6, 4)
        runs.append({"model": m, "seconds": secs, "usage": usage, "cost_usd": cost,
                     "cost_note": "assumed list prices", "analysis": out})
    return {"ok": True, "runs": runs,
            "_stills": [(lab, prep["frames"][i][0], prep["frames"][i][1]) for lab, i in prep["picks"]]}
