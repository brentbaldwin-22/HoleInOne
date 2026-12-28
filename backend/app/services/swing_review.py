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


def _golfer_box(cap, end_frame: int, fps: float, w: int, h: int):
    """(x, y, bw, bh) around the moving golfer, in full-res coords.

    The camera is fixed, so across the tee segment the only thing that
    moves is the player. Accumulated frame difference puts its peak on
    them.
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
    cy, cx = np.unravel_index(int(acc.argmax()), acc.shape)
    sx = w / float(_SCAN_W)
    X, Y = int(cx * sx), int(cy * sx)
    # Tall enough to hold the shaft above the head at the top of the
    # backswing as well as the feet -- a box sized to the body alone
    # clips the club exactly where its plane is worth reading. The
    # motion peak lands near the hands, so the box sits slightly low
    # of it.
    bh = int(h * 0.36)
    bw = int(bh * 0.7)
    x = max(0, min(w - bw, X - bw // 2))
    y = max(0, min(h - bh, Y - bh // 2 + int(bh * 0.14)))
    return x, y, bw, bh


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
    takeaway = None
    for i in range(top - 1, 0, -1):
        if sm[i] <= thresh:
            takeaway = i
            break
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


def _crops(cap, box, keys: dict, fps: float, n: int) -> list[tuple[float, bytes]]:
    """(timestamp, jpeg) across the swing, cropped to the golfer."""
    x, y, bw, bh = box
    # Weighted toward the swing itself but opening before address and
    # closing on the finish, because the held finish is a third of what
    # there is to say about a swing.
    start = max(0, keys["takeaway"] - int(fps * 0.35))
    end = keys["impact"] + int(fps * 0.85)
    idxs = [int(round(v)) for v in np.linspace(start, end, n)]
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
    "posture and spine angle, knee flex, how the arms hang, the shoulder "
    "turn, whether the head and spine angle hold through impact, the shaft's "
    "steepness, extension through the ball, and the balance and completeness "
    "of the finish.\n\n"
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
    'Reply with JSON only, no prose around it:\n'
    '{"summary": "two short paragraphs, plain text, \\n\\n between them", '
    '"good": ["..."], "costing": ["..."], "improve": ["..."]}\n'
    "3-5 items in good, 1-3 in costing, 2-3 in improve. Each item one "
    "sentence. Address the golfer as 'you'."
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


def analyse(video_path: Path, hole: int | None = None,
            course: str | None = None) -> dict:
    """Written analysis of the swing in `video_path`.

    Returns {"ok": False, "error": ...} rather than raising: this hangs
    off a button and a failure should say why on the card, not 500.
    """
    ok, why = available()
    if not ok:
        return {"ok": False, "error": why}

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"ok": False, "error": "could not open the video"}
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if n < int(fps) or not w or not h:
            return {"ok": False, "error": "clip too short to analyse"}

        tee_end = _scene_cut(cap, n, fps)
        box = _golfer_box(cap, tee_end, fps, w, h)
        if not box:
            return {"ok": False, "error": "could not find the golfer"}

        whole, low = _motion_profiles(cap, box, tee_end)
        keys = _key_frames(whole, low, fps)
        if not keys:
            return {"ok": False, "error": "could not find a swing in the tee view"}

        tempo = _tempo(keys, fps)
        frames = _crops(cap, box, keys, fps, N_FRAMES)
        if len(frames) < 6:
            return {"ok": False, "error": "could not read enough frames"}
    finally:
        cap.release()

    where = []
    if course:
        where.append(course)
    if hole is not None:
        where.append(f"hole {hole}")

    content: list[dict] = [{
        "type": "text",
        "text": (
            f"{len(frames)} frames of one swing"
            + (f" at {' · '.join(where)}" if where else "")
            + f", {fps:.0f}fps, down-the-line.\n\n"
            f"MEASURED FROM THE VIDEO:\n"
            f"- backswing {tempo['backswing_sec']}s\n"
            f"- downswing {tempo['downswing_sec']}s\n"
            f"- ratio {tempo['ratio']}:1\n\n"
            f"Address is around {keys['takeaway'] / fps:.2f}s, the top around "
            f"{keys['top'] / fps:.2f}s, impact around {keys['impact'] / fps:.2f}s."
        ),
    }]
    for t, jpeg in frames:
        content.append({"type": "text", "text": f"{t:.2f}s:"})
        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": base64.standard_b64encode(jpeg).decode("ascii"),
            },
        })

    try:
        client = Anthropic(max_retries=MAX_RETRIES)
        resp = client.messages.create(
            model=MODEL,
            max_tokens=1400,
            system=_SYSTEM,
            messages=[{"role": "user", "content": content}],
        )
        raw = "".join(
            b.text for b in resp.content if getattr(b, "type", "") == "text"
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("swing_review: model call failed: %s", exc)
        return {"ok": False, "error": f"model call failed: {exc}"}

    data = _extract_json(raw)
    if not data or "summary" not in data:
        return {"ok": False, "error": "model did not return usable JSON"}

    return {
        "ok": True,
        "summary": str(data.get("summary") or ""),
        "good": [str(s) for s in (data.get("good") or [])][:6],
        "costing": [str(s) for s in (data.get("costing") or [])][:4],
        "improve": [str(s) for s in (data.get("improve") or [])][:4],
        "tempo": tempo,
        "model": MODEL,
        "frames_used": len(frames),
    }
