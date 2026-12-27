"""The ball's last few frames on the GREEN camera, and a comet on them.

The tee tracer answers "where did it go". This answers "watch it come
down": on the green camera the ball is close, large and moving fast
against a still background, so the frames just before it touches down
usually contain an obvious chain of blobs -- the one visible in the
landing scan as a run of numbered dots dropping into the green.

TWO THINGS MAKE THIS EASIER THAN THE TEE SIDE.

The end is known. The operator marks the landing frame and the landing
spot, so the search is not "find a flight somewhere in this clip" but
"walk backwards from THIS pixel on THIS frame and see whether a chain
leads into it". A backwards walk from a known point is a far smaller
question than a forward search, and it fails cleanly: no chain, no
tracer, which is exactly the "only when it finds an obvious path"
condition.

And the background is still. The green camera is bolted down looking at
grass; a plain frame difference against the previous frame is enough,
and the same one the landing scan already uses.

What comes back is drawn as a COMET rather than the tee's dashed line:
a bright head at the ball with a short tail fading behind it. The tee
tracer's job is to show a whole flight at once, so it persists; here the
ball is only in view for a moment and the interesting thing is the
motion itself.
"""

from __future__ import annotations

from typing import Optional

import logging
import math
from pathlib import Path

log = logging.getLogger("teevision.green_flight")

# How far back from the landing to look, in seconds. The ball is only
# recognisable on this camera for the last part of its descent -- before
# that it is a speck against trees -- so a long window buys noise, not
# track.
LOOK_BACK_SEC = 1.2

# A blob has to be ball-sized. Generous at the top end because a fast
# ball smears across several pixels in one exposure.
MIN_AREA, MAX_AREA = 2, 900

# Frame-diff threshold. Lower than the tee scan's: the green camera is
# closer and the ball is brighter against grass, but it is also often in
# shadow under trees.
DIFF_THRESH = 10

# The chain has to be at least this long to be worth drawing. Three
# points is a coincidence; six is a path.
MIN_CHAIN = 6


def _blobs(cur_g, prev_g, cv2, np):
    d = cv2.absdiff(cur_g, prev_g)
    _, th = cv2.threshold(d, DIFF_THRESH, 255, cv2.THRESH_BINARY)
    th = cv2.dilate(th, None, iterations=1)
    n, _lbl, stats, cents = cv2.connectedComponentsWithStats(th)
    out = []
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if MIN_AREA <= area <= MAX_AREA:
            out.append((float(cents[i][0]), float(cents[i][1]), area))
    return out


def find_path(video: Path, landing_frame: int, landing_xy, fps: float,
              look_back_sec: float = LOOK_BACK_SEC):
    """Walk back from the marked landing and return the ball's chain.

    Returns (points, reason). `points` is [{frame, x, y}, ...] in green
    pixels, oldest first and ending on the landing; or None with a
    sentence saying why, which the caller shows rather than silently
    drawing nothing.
    """
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    try:
        lf = int(landing_frame)
        lx, ly = float(landing_xy[0]), float(landing_xy[1])
    except (TypeError, ValueError, IndexError):
        return None, "the landing frame or spot is not usable"

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return None, "could not open the green video"
    try:
        _fps = float(fps or cap.get(cv2.CAP_PROP_FPS) or 30.0)
        first = max(0, lf - int(round(look_back_sec * _fps)))
        if lf - first < MIN_CHAIN:
            return None, "the landing is too near the start of the clip"

        # One sequential pass. Seeking per frame on a long clip is
        # slower than decoding straight through a second of video.
        cap.set(cv2.CAP_PROP_POS_FRAMES, float(max(0, first - 1)))
        prev = None
        per_frame: dict[int, list] = {}
        for f in range(max(0, first - 1), lf + 1):
            ok, frame = cap.read()
            if not ok:
                break
            g = cv2.GaussianBlur(
                cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (3, 3), 0)
            if prev is not None and f >= first:
                per_frame[f] = _blobs(g, prev, cv2, np)
            prev = g
    finally:
        cap.release()

    if not per_frame:
        return None, "no frames were readable before the landing"

    # BACKWARDS FROM THE LANDING. The operator's mark is the one point
    # known to be the ball, so it anchors the walk; each earlier frame
    # contributes the blob that best continues the motion already
    # established. Going forwards instead would have to guess a start.
    chain = [{"frame": lf, "x": lx, "y": ly}]
    step = None                      # (dx, dy) of the last accepted hop
    for f in range(lf - 1, first - 1, -1):
        cands = per_frame.get(f) or []
        if not cands:
            # One missing frame is a blink -- a dark background, a blob
            # merged with a shadow. Two in a row is the chain ending.
            if len(chain) >= 2 and chain[-1]["frame"] - f > 2:
                break
            continue
        cx, cy = chain[-1]["x"], chain[-1]["y"]
        # How far the ball could have come in one frame. Before there is
        # a step to go on, allow a generous radius; after, expect
        # something close to the same hop again.
        reach = 90.0 if step is None else max(18.0, 2.2 * math.hypot(*step))
        best, best_score = None, None
        for bx, by, area in cands:
            dx, dy = bx - cx, by - cy
            dist = math.hypot(dx, dy)
            if dist > reach or dist < 1.0:
                continue
            score = dist
            if step is not None:
                # Direction has to agree with the hop before it: the
                # ball keeps coming from the same way. Reversals are
                # grass, shadows and the golfer's shadow moving.
                _sl = math.hypot(*step) or 1.0
                cosang = (dx * step[0] + dy * step[1]) / (dist * _sl)
                if cosang < 0.55:
                    continue
                # Prefer a hop the same LENGTH as the last one as well
                # as the same direction -- a still background throws up
                # near-duplicates otherwise.
                score = abs(dist - _sl) * 2.0 + dist * 0.2
            if best_score is None or score < best_score:
                best_score, best = score, (bx, by, dx, dy)
        if best is None:
            if len(chain) >= 2 and chain[-1]["frame"] - f > 2:
                break
            continue
        chain.append({"frame": f, "x": best[0], "y": best[1]})
        step = (best[2], best[3])

    chain.reverse()
    if len(chain) < MIN_CHAIN:
        return None, (
            f"only {len(chain)} frames chain into the landing — no obvious "
            f"ball path on the green camera for this swing"
        )
    # A chain that never goes anywhere is the background flickering in
    # place, not a ball.
    travel = math.hypot(chain[-1]["x"] - chain[0]["x"],
                        chain[-1]["y"] - chain[0]["y"])
    if travel < 40.0:
        return None, (
            f"the chain only travels {travel:.0f}px — that is background "
            f"flicker, not a ball"
        )
    return [{"frame": int(p["frame"]), "x": round(float(p["x"]), 1),
             "y": round(float(p["y"]), 1)} for p in chain], None


# How long the resting ball takes to reach full brightness, in frames.
# Short enough to be there when the viewer looks, long enough that it
# settles rather than pops.
_REST_FADE_FRAMES = 3
# ── AND HOW LONG IT STAYS ──────────────────────────────────────────
#
# It used to stay for ever: the glow came up on the last plotted
# point and sat there for the rest of the clip. What that covers is
# the thing worth seeing — the actual white ball on the actual green
# — replaced by a blue dot a few pixels wide, for the whole tail of
# the clip.
#
# So it fades out and leaves the ball. The glow's job is to carry the
# eye from the comet to where the ball finished; once the eye is
# there the graphic has nothing left to say, and the camera's own
# picture is better than any marker drawn over it.
_REST_HOLD_FRAMES = 4
_REST_LIFE_FRAMES = 10


# ── A BALL DOES NOT COME TO REST ON THE EDGE OF THE PICTURE ───────
#
# After the last plotted frame the comet fades a RESTING DOT in where
# that point was and holds it. On a ball that lands on the green that
# is exactly right: it marks where the thing ended up, which is what
# the viewer is looking for.
#
# On #2253 the ball came down at an angle from the top of the frame
# and went out the right-hand side. The last point an operator could
# plot is the last one the ball was visible on -- a few tens of pixels
# short of the edge -- and the dot then sat there claiming the ball had
# stopped in mid-air beside the picture's border. "we need the comet to
# exit the side of the frame as well. as it is now, the comet just is
# there."
#
# So the two cases are told apart by the one thing that distinguishes
# them: a ball at rest is somewhere in the field of play, and a ball
# leaving is at the edge with its heading pointing out. Where it is
# leaving, the dot is suppressed -- it did not rest -- and the head is
# carried along its own measured heading until it is off the picture,
# so it exits rather than stopping short.
#
# THIS IS A DELIBERATE, BOUNDED EXCEPTION to "never extend a tracer
# past its last point", and it is narrow on purpose: the ball has to
# be within `COMET_EXIT_FRAMES_TO_EDGE` frames of being out of the
# picture already, so the carry can never be longer than that -- a
# couple of frames, a few tens of pixels, all of it between the last
# place the ball was seen and the edge it demonstrably left by.
# Setting it to 0 turns the whole thing off and restores the dot.
#
# IN FRAMES, NOT IN PIXELS. "Near the edge" cannot tell a ball going
# out through it from a ball rolling to a stop beside it -- measured
# on a chain decelerating to rest 25px off the bottom, a margin in
# pixels called it an exit and walked it out of shot.
#
# AND THE NUMBER WAS FITTED TO THE WRONG SHOT. It was 3.0, calibrated
# on a fixture whose ball was crossing 59 px/frame. A real measured
# descent runs about 9.4, and at that speed a last point 30px short of
# the edge is 5.7 frames from leaving -- so #2274 rested, and so did
# everything slower than about 21 px/frame. The bound only ever fired
# for the one synthetic shape it was written against.
#
# Ten frames covers a sixth of a second of any plausible descent. What
# stops that letting a LANDING through is no longer this number; see
# COMET_EXIT_KEEP_SPEED.
COMET_EXIT_FRAMES_TO_EDGE = 10.0

# HOW MUCH OF ITS OWN SPEED THE BALL MUST STILL HAVE.
#
# The real difference between the two cases was never distance and was
# only ever partly time: a ball that is landing SHEDS SPEED and a ball
# that is leaving does not. Measured across the fixtures: rolling to a
# stop keeps 0.21 of its earlier speed, settling onto the green 0.40,
# while the shots that genuinely leave keep 0.68, 0.76 and 1.00.
#
# With this doing the separating, the frame bound above is free to be
# generous enough for a slow descent, which is what #2274 needed.
COMET_EXIT_KEEP_SPEED = 0.55

# A stop so a near-stationary last point cannot be walked out one
# pixel at a time if the rule above is ever loosened.
COMET_EXIT_MAX_FRAMES = 12

# Below this many pixels a frame there is no heading worth reading.
COMET_EXIT_MIN_SPEED_PX = 0.5


def _frames_to_edge(x, y, vx, vy, W, H):
    """How many frames until this heading leaves the picture, or None."""
    ts = []
    if vx > 0:
        ts.append((float(W) - x) / vx)
    elif vx < 0:
        ts.append((0.0 - x) / vx)
    if vy > 0:
        ts.append((float(H) - y) / vy)
    elif vy < 0:
        ts.append((0.0 - y) / vy)
    ts = [t for t in ts if t >= 0.0]
    return min(ts) if ts else None


def _still_flying(by_frame) -> bool:
    """Is the ball holding its speed, or shedding it to a stop?

    A chain that is landing decelerates hard over its last few points;
    one that is on its way out of the picture does not. Compared
    against the SAME chain rather than a px/frame threshold, because
    how fast a ball crosses this camera depends entirely on where it
    is and the lens, and the two cases are told apart by the shape of
    the number rather than its size.

    True where there is nothing to compare against: two or three
    points is a position and a direction, and no evidence of
    stopping is not evidence of stopping.
    """
    fs = sorted(by_frame)
    if len(fs) < 5:
        return True
    _end = _end_heading({f: by_frame[f] for f in fs[-3:]})
    _earlier = _end_heading({f: by_frame[f] for f in fs[:3]})
    if _end is None or _earlier is None:
        return True
    _was = math.hypot(*_earlier)
    if _was <= 0:
        return True
    return (math.hypot(*_end) / _was) >= COMET_EXIT_KEEP_SPEED


def _end_heading(by_frame, n: int = 3):
    """(vx, vy) per frame at the end of the chain, or None.

    THE LAST THREE POINTS, which is a compromise both ways. The final
    pair alone is as much the operator's aim as the ball's; five
    averages the DECELERATION away, and a ball slowing to a stop is
    exactly the case that must not be read as one leaving.
    """
    fs = sorted(by_frame)
    if len(fs) < 2:
        return None
    fs = fs[-int(max(2, n)):]
    f0, f1 = fs[0], fs[-1]
    if f1 <= f0:
        return None
    (x0, y0), (x1, y1) = by_frame[f0], by_frame[f1]
    span = float(f1 - f0)
    return ((x1 - x0) / span, (y1 - y0) / span)


def _rest_or_exit(by_frame, W, H, r, allow_exit=True):
    """Did the ball land, or did it leave the picture?

    Returns `(by_frame, last_f, rest_xy)`. `rest_xy` is None when the
    ball left, which is what suppresses the resting dot; `by_frame`
    then carries the few frames that take the head off the edge.

    One place, read by all three callers, for the same reason
    `_comet_patch` is one place: the picture must not differ between
    the layer path and the draw-on-video path.
    """
    last_f = max(by_frame)
    rest_xy = by_frame[last_f]
    # A swing with a marked landing or resting ball does not leave the
    # frame: its last point IS where the ball came down.
    if not allow_exit or COMET_EXIT_FRAMES_TO_EDGE <= 0:
        return by_frame, last_f, rest_xy
    v = _end_heading(by_frame)
    if v is None:
        return by_frame, last_f, rest_xy
    vx, vy = v
    if math.hypot(vx, vy) < COMET_EXIT_MIN_SPEED_PX:
        return by_frame, last_f, rest_xy
    x, y = rest_xy
    _t = _frames_to_edge(x, y, vx, vy, W, H)
    if _t is None or _t > COMET_EXIT_FRAMES_TO_EDGE:
        log.info(
            "comet: the ball rests at (%.0f,%.0f) — %s from leaving the "
            "%dx%d frame at %.1f px/frame",
            x, y,
            "it is not heading out" if _t is None
            else "%.1f frames" % _t, W, H, math.hypot(vx, vy),
        )
        return by_frame, last_f, rest_xy
    if not _still_flying(by_frame):
        log.info(
            "comet: the ball rests at (%.0f,%.0f) — %.1f frames from the "
            "edge but it is SHEDDING SPEED, which is a ball settling "
            "beside the edge rather than one going out through it",
            x, y, _t,
        )
        return by_frame, last_f, rest_xy
    log.info(
        "comet: the ball LEAVES the frame — (%.0f,%.0f) is %.1f frames "
        "from the edge at %.1f px/frame and it is still carrying its "
        "speed, so it is carried out rather than parked there",
        x, y, _t, math.hypot(vx, vy),
    )
    carried = dict(by_frame)
    f = last_f
    for _ in range(int(COMET_EXIT_MAX_FRAMES)):
        f += 1
        x += vx
        y += vy
        carried[f] = (x, y)
        if x < -r or x > W + r or y < -r or y > H + r:
            break
    return carried, f, None


def _comet_patch(f, by_frame, last_f, rest_xy, tail_frames, W, H, _r,
                 style=None):
    """The comet's OWN pixels for frame `f`, and nothing of the frame.

    Returns `(x0, y0, x1, y1, a, col)` -- the rectangle it touches, its
    alpha and its colour -- or None when this frame has no comet on it.

    WHY IT IS SEPARATE. The blend was always `roi*(1-a) + col*a`: the
    camera's pixels appear only in the `(1-a)` term, so nothing here
    depends on what is underneath. That is exactly `overlay` in ffmpeg,
    which means these pixels can be written once as a transparent layer
    and composited by the pass that was going to re-encode the green
    half anyway -- instead of decoding and re-encoding 360 frames to
    draw on about 40 of them.

    Both callers read it, so the picture cannot drift between the two
    paths: there is one place the comet is defined.
    """
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    from . import tracer_style as _ts
    from .ai_tracer import TRACER_CORE_BGR, TRACER_INNER_BGR

    # The stroke is walked at this many steps per frame-gap: the ball
    # covers tens of pixels between frames, and stepping along that gap
    # is what makes the width and brightness change SMOOTHLY down the
    # tail instead of in visible bands.
    _SUB = 8
    # ── THE COMET WEARS THE SAME CLOTHES AS THE TRACER ────────────
    #
    # It is the same shot. A blue halo falling onto the green after an
    # orange ribbon left the tee is two different graphics for one
    # ball, and the moment the clip cuts between cameras is exactly
    # where that gets noticed.
    #
    # BROADCAST DROPS TWO THINGS AND KEEPS THE REST. No Gaussian --
    # the trail is already drawn with LINE_AA, so what goes is the
    # halo and not the smooth edge -- and no hot core, so the ramp to
    # a pale inner highlight goes with it and the colour is flat. The
    # tapered tail, the per-frame fade and the resting dot are what
    # make it a comet and none of them are touched.
    _st = style if isinstance(style, dict) else (
        _ts.get(style) if style else _ts.current())
    _flat = _st.get("kind") == "broadcast"
    _opacity = float(_st.get("opacity", 1.0)) if _flat else 1.0
    _CORE = np.array(_st.get("bgr", TRACER_CORE_BGR) if _flat
                     else TRACER_CORE_BGR, dtype=np.float32)
    _HOT = _CORE if _flat else np.array(TRACER_INNER_BGR, dtype=np.float32)

    trail = [by_frame[g] for g in range(f - tail_frames, f + 1)
             if g in by_frame]
    if trail:
        mask = np.zeros((H, W), np.uint8)
        n = len(trail)
        px, py = trail[0]
        for k in range(1, n):
            x1, y1 = trail[k - 1]
            x2, y2 = trail[k]
            for s in range(1, _SUB + 1):
                u = s / float(_SUB)
                cx = x1 + (x2 - x1) * u
                cy = y1 + (y2 - y1) * u
                t = ((k - 1) + u) / float(max(1, n - 1))
                w = max(1, int(round(_r * (0.12 + 0.88 * t * t))))
                cv2.line(mask, (int(round(px)), int(round(py))),
                         (int(round(cx)), int(round(cy))),
                         int(round(40 + 215 * (0.25 + 0.75 * t))),
                         w * 2, cv2.LINE_AA)
                px, py = cx, cy
        _k = max(3, (_r | 1))
        if not _flat:
            mask = cv2.GaussianBlur(mask, (_k, _k), 0)
        _pad = 3 * _r + _k
        x0 = max(0, int(min(p[0] for p in trail)) - _pad)
        x1b = min(W, int(max(p[0] for p in trail)) + _pad)
        y0 = max(0, int(min(p[1] for p in trail)) - _pad)
        y1b = min(H, int(max(p[1] for p in trail)) + _pad)
        if x1b <= x0 or y1b <= y0:
            return None
        a = (mask[y0:y1b, x0:x1b].astype(np.float32) / 255.0)[:, :, None]
        if _flat:
            a = a * _opacity
        # `_HOT` IS `_CORE` WHEN FLAT, so this is the same expression
        # for both looks and resolves to the plain colour rather than
        # to a second branch that could drift from the first.
        col = _CORE + (_HOT - _CORE) * (a ** 2)
        return (x0, y0, x1b, y1b, a, col)
    if rest_xy is not None and f > last_f:
        _age = f - last_f
        _in = min(1.0, _age / max(1.0, _REST_FADE_FRAMES))
        _out = 1.0 if _age <= _REST_HOLD_FRAMES else max(
            0.0, 1.0 - (_age - _REST_HOLD_FRAMES)
            / max(1.0, _REST_LIFE_FRAMES - _REST_HOLD_FRAMES))
        _in *= _out
        if _in <= 0.0:
            return None
        _rx, _ry = rest_xy
        _pad2 = 4 * _r
        x0 = max(0, int(_rx) - _pad2)
        x1b = min(W, int(_rx) + _pad2)
        y0 = max(0, int(_ry) - _pad2)
        y1b = min(H, int(_ry) + _pad2)
        if x1b <= x0 or y1b <= y0:
            return None
        m2 = np.zeros((H, W), np.uint8)
        cv2.circle(m2, (int(round(_rx)), int(round(_ry))),
                   max(2, int(round(_r * 0.55))), 255, -1, cv2.LINE_AA)
        _k2 = max(3, ((_r * 2) | 1))
        if not _flat:
            m2 = cv2.GaussianBlur(m2, (_k2, _k2), 0)
        a2 = ((m2[y0:y1b, x0:x1b].astype(np.float32) / 255.0) * _in)[:, :, None]
        if _flat:
            a2 = a2 * _opacity
        col2 = _CORE + (_HOT - _CORE) * (a2 ** 2)
        return (x0, y0, x1b, y1b, a2, col2)
    return None


def render_comet_layer(out_dir: Path, points, first_frame: int,
                       size, n_frames: int, tail_frames: int = 15,
                       style=None) -> dict:
    """The comet as a transparent layer, without opening the video.

    WHY THIS IS NOT A VIDEO. Drawing the comet onto the green half
    meant decoding 360 frames of 1080p60 and re-encoding all of them
    to put pixels on about forty -- and then the composite decoded and
    re-encoded the result a second time. Two full passes over the same
    six seconds, for a graphic that covers a few thousand pixels.

    The blend never read the frame (`roi*(1-a) + col*a`), so the comet
    can be written on its own and handed to the pass that was going to
    re-encode the green anyway. ffmpeg's `overlay` computes exactly
    that expression, so the arithmetic is unchanged; what goes away is
    a decode and an encode.

    Writes `comet_%05d.png` with straight alpha, numbered from 1 and
    CONTIGUOUS -- ffmpeg's image sequence demuxer stops at the first
    gap, so a frame with nothing on it still gets a transparent png
    rather than being skipped.

    Returns {"ok", "dir", "pattern", "first_offset", "count"} where
    `first_offset` is the frame, counted from the start of the green
    segment, that the sequence begins on.
    """
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    out = {"ok": False, "dir": str(out_dir), "count": 0}
    try:
        by_frame = {int(p["frame"]): (float(p["x"]), float(p["y"]))
                    for p in (points or [])
                    if p.get("x") is not None and p.get("y") is not None}
        if not by_frame:
            out["why"] = "no plotted points"
            return out
        W, H = int(size[0]), int(size[1])
        if W <= 0 or H <= 0:
            out["why"] = "no frame size"
            return out
        _r = max(3, int(round(W / 220)))
        by_frame, _last_f, _rest_xy = _rest_or_exit(by_frame, W, H, _r)

        # Which frames have anything on them. Walked first so the
        # sequence can start at the first one and run without a gap.
        hits = []
        for i in range(int(n_frames)):
            f = first_frame + i
            if _comet_patch(f, by_frame, _last_f, _rest_xy, tail_frames,
                            W, H, _r, style) is not None:
                hits.append(i)
        if not hits:
            out["why"] = "nothing drawn on any frame of this window"
            return out
        lo, hi = hits[0], hits[-1]
        out_dir.mkdir(parents=True, exist_ok=True)
        n = 0
        for i in range(lo, hi + 1):
            rgba = np.zeros((H, W, 4), np.uint8)
            _p = _comet_patch(first_frame + i, by_frame, _last_f, _rest_xy,
                              tail_frames, W, H, _r, style)
            if _p is not None:
                x0, y0, x1b, y1b, a, col = _p
                rgba[y0:y1b, x0:x1b, :3] = np.clip(col, 0, 255).astype(np.uint8)
                rgba[y0:y1b, x0:x1b, 3] = np.clip(
                    a[:, :, 0] * 255.0, 0, 255).astype(np.uint8)
            n += 1
            cv2.imwrite(str(out_dir / ("comet_%05d.png" % n)), rgba)
        out.update({"ok": True, "count": n, "first_offset": int(lo),
                    "pattern": str(out_dir / "comet_%05d.png")})
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("green_flight: comet layer failed: %s", exc)
        out["why"] = str(exc)
        return out


def render_comet(src: Path, out: Path, points, first_frame: int,
                 tail_frames: int = 15, n_frames: int | None = None,
                 seek_to: int | None = None, style=None) -> bool:
    """Draw a comet along `points` onto `src`, writing `out`.

    `points` are in the SOURCE's frame numbering; `first_frame` is the
    source frame the cut segment starts on, so the two can be lined up
    without the caller renumbering anything.

    `seek_to` AND `n_frames` LET THIS READ THE WHOLE RECORDING and
    write only the window, instead of being handed a cut of it. The
    green half was encoded THREE times for one clip: an ffmpeg cut out
    of the recording, this comet pass over that cut, and the composite
    over the result. The first was pure format-shifting -- it changed
    no pixel this pass does not read anyway -- and cost 18.2s of the
    184s on swing 1001 of #2031.

    THE SEEK IS CONFIRMED, NOT TRUSTED. A capture that lands a few
    frames from where it was asked draws the descent at the wrong
    moments, which is worse than being slow -- so when it will not
    confirm, this walks from zero with `grab()`, which demuxes and
    decodes without building a frame nothing looks at. Same pattern,
    and the same reason, as the tracer renderer's own skip.

    A comet, not a persistent line: the ball is in view for well under a
    second here and what the eye wants is the motion. The head sits on
    the ball and a short tail fades behind it, so the shot reads as
    "coming down THERE" rather than as a diagram.

    ONE CONTINUOUS STREAK, NOT A ROW OF DOTS. The obvious way to draw a
    tail is a blob per recent position, and it looks it: the ball moves
    tens of pixels per frame here, so those blobs land far apart and
    read as beads on a string rather than as something moving. It is
    drawn instead as a single tapered stroke through the same positions
    -- full width at the head, down to nothing at the far end -- built
    up in a soft mask so the edges fall off rather than ending in a hard
    line. The head is the wide end of that stroke, so there is no
    separate circle to see.

    HOW LONG THE TAIL RUNS is a look rather than a measurement: it is
    however many of the ball's recent positions the stroke is drawn
    through. Fifteen frames is about a third of a second on this
    camera — long enough to read as speed, short enough that it stays a
    comet instead of a line drawn down the frame.
    """
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    by_frame = {int(p["frame"]): (float(p["x"]), float(p["y"]))
                for p in (points or [])}
    if not by_frame:
        return False

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        return False
    W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    if W <= 0 or H <= 0:
        cap.release()
        return False
    tmp = out.with_suffix(".comet.mp4")
    # H.264 rather than mp4v: this is the green half's generation 1,
    # and the composite re-encodes it. See `FrameWriter`.
    from .video import FrameWriter as _FrameWriter
    vw = _FrameWriter(tmp, fps, (W, H))
    if not vw.isOpened():
        cap.release()
        return False

    # Width of the head, in pixels. Everything else is a fraction of it.
    _r = max(3, int(round(W / 220)))
    # The stroke is walked at this many steps per frame-gap. The ball
    # covers tens of pixels between frames, and stepping along that gap
    # is what makes the width and the brightness change SMOOTHLY down
    # the tail instead of in visible bands.
    _SUB = 8
    # THE SAME BLUE AS THE TEE TRACER, taken from the tracer itself
    # rather than copied: one clip, one shot, one colour. The two
    # halves used to disagree -- a broadcast-blue line on the tee and a
    # warm-white streak on the green -- which reads as two graphics
    # rather than one flight followed to the ground.
    #
    # Two of the tracer's three tones are used the way it uses them: the
    # core blue through the tail, brightening to the pale-azure inner
    # highlight where the stroke is densest, which is the head. So the
    # comet has the tracer's own core-and-glow build rather than a flat
    # fill of its colour.
    from .ai_tracer import TRACER_CORE_BGR, TRACER_INNER_BGR

    _CORE = np.array(TRACER_CORE_BGR, dtype=np.float32)
    _HOT = np.array(TRACER_INNER_BGR, dtype=np.float32)
    # Where the ball came to rest, and when it got there: the last
    # plotted point. Everything after that frame gets the resting glow
    # -- unless it never rested, in which case see `_rest_or_exit`.
    by_frame, _last_f, _rest_xy = _rest_or_exit(by_frame, W, H, _r)
    # ── START WHERE THE CLIP DOES ──────────────────────────────────
    _skip = int(seek_to) if seek_to else 0
    if _skip > 0:
        cap.set(cv2.CAP_PROP_POS_FRAMES, float(_skip))
        if int(cap.get(cv2.CAP_PROP_POS_FRAMES) or -1) != _skip:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0.0)
            _walked = 0
            while _walked < _skip and cap.grab():
                _walked += 1
    idx = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            f = first_frame + idx
            idx += 1
            # Only the window: the rest of the recording is not this
            # clip and writing it would be the cut all over again.
            if n_frames is not None and idx > int(n_frames):
                break
            _p = _comet_patch(f, by_frame, _last_f, _rest_xy,
                              tail_frames, W, H, _r, style)
            if _p is not None:
                x0, y0, x1b, y1b, a, col = _p
                roi = frame[y0:y1b, x0:x1b]
                roi[:] = np.clip(
                    roi.astype(np.float32) * (1.0 - a) + col * a,
                    0, 255,
                ).astype(np.uint8)
            vw.write(frame)
    finally:
        cap.release()
        vw.release()

    if not tmp.exists() or tmp.stat().st_size < 1000:
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(out)
    return True


# ---------------------------------------------------------------------
# Lead-in: where the ball was before the first point anybody plotted
# ---------------------------------------------------------------------
# WHY THE COMET USED TO POP INTO AN ALREADY-RUNNING CLIP. The chain
# starts at the first frame the operator could SEE the ball, which is
# not the frame the green view cuts in on -- the cut is earlier, so the
# clip opens on an empty green and the ball appears out of nothing a
# moment later. The tee tracer, meanwhile, has been drawing a line the
# whole way. The two should meet.
#
# A descent is a projectile seen by a fixed camera, so over a short
# window its image path is very nearly a parabola: y quadratic in time
# under gravity, x close to linear. That is enough to run the plotted
# points backwards to the cut and have the ball already moving when the
# clip opens.
#
# EXTRAPOLATION IS NOT MEASUREMENT, and this one is bounded hard. A
# quadratic fitted to a half-second of points says nothing honest about
# two seconds earlier; it curves away and puts the ball somewhere it
# never was. So the lead-in is capped in time, it stops the moment it
# leaves the frame (which is the common case -- the ball really was
# off-screen), and it is refused outright when there are too few points
# to fit.
LEADIN_MAX_SEC = 1.5
# Three points determine a parabola exactly, which means a three-point
# fit has zero residual and no way to tell a good fit from a bad one.
# Four is the first count that can disagree with itself.
LEADIN_MIN_POINTS = 4
# A fit this bad in pixels is not describing a flight.
LEADIN_MAX_RMS_PX = 12.0


def _polyfit(ts, vs, deg):
    """Least-squares polynomial, highest power first. No numpy needed."""
    n = len(ts)
    m = deg + 1
    # Normal equations: (A^T A) c = A^T v, built directly from sums.
    a = [[sum(t ** (i + j) for t in ts) for j in range(m)] for i in range(m)]
    b = [sum((t ** i) * v for t, v in zip(ts, vs)) for i in range(m)]
    # Gaussian elimination with partial pivoting.
    for col in range(m):
        piv = max(range(col, m), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-12:
            return None
        a[col], a[piv] = a[piv], a[col]
        b[col], b[piv] = b[piv], b[col]
        for r in range(col + 1, m):
            f = a[r][col] / a[col][col]
            for c in range(col, m):
                a[r][c] -= f * a[col][c]
            b[r] -= f * b[col]
    c = [0.0] * m
    for r in range(m - 1, -1, -1):
        s = b[r] - sum(a[r][c2] * c[c2] for c2 in range(r + 1, m))
        c[r] = s / a[r][r]
    return c[::-1]                      # highest power first


def _evaluate(coeffs, t):
    out = 0.0
    for c in coeffs:
        out = out * t + c
    return out


def lead_in(points, cut_frame: int, fps: float, frame_w: int, frame_h: int,
            max_sec: float = LEADIN_MAX_SEC, landing_frame: int = None,
            debug: Optional[dict] = None):
    """Frames of descent BEFORE `points` begins, back to `cut_frame`.

    Returns a list in the same shape as `points`, oldest first, which
    the caller prepends. Empty when it cannot be done honestly -- too
    few points, a fit that does not describe a flight, or nothing to
    fill because the chain already reaches the cut.
    """
    pts = sorted(
        ({"frame": int(p["frame"]), "x": float(p["x"]), "y": float(p["y"])}
         for p in (points or [])
         if p.get("frame") is not None
         and p.get("x") is not None and p.get("y") is not None),
        key=lambda q: q["frame"],
    )
    # ONLY THE FALL IS A PARABOLA. An operator who plots the roll-out
    # too hands over a fall followed by a ground roll, and one quadratic
    # through both describes neither: measured on upload 826, fourteen
    # points spanning five seconds fitted at 89px RMS and the lead-in
    # was refused outright. The roll is real data and belongs in the
    # comet; it just cannot be used to say where the ball was BEFORE
    # the fall.
    if landing_frame is not None:
        _fall = [p for p in pts if p["frame"] <= int(landing_frame)]
        if debug is not None:
            debug["fit_points"] = {"of": len(pts), "before_landing": len(_fall)}
        pts = _fall or pts

    why = None
    if len(pts) < LEADIN_MIN_POINTS:
        why = (f"only {len(pts)} plotted point(s); "
               f"{LEADIN_MIN_POINTS} are needed to fit a flight")
    elif fps <= 0:
        why = "no frame rate"
    elif pts[0]["frame"] <= cut_frame:
        why = "the plotted chain already reaches the cut"
    if why:
        if debug is not None:
            debug["lead_in"] = {"n": 0, "why": why}
        return []

    f0 = pts[0]["frame"]
    # Time relative to the first plotted frame, so the fit is centred on
    # the data rather than on an arbitrary zero far away -- the same
    # parabola expressed about a distant origin loses precision in the
    # squared term.
    ts = [(p["frame"] - f0) / fps for p in pts]
    xs = [p["x"] for p in pts]
    ys = [p["y"] for p in pts]
    cx = _polyfit(ts, xs, 2)
    cy = _polyfit(ts, ys, 2)
    if cx is None or cy is None:
        if debug is not None:
            debug["lead_in"] = {"n": 0, "why": "the fit was singular"}
        return []
    def _rms(_cx, _cy, idx):
        return (sum((_evaluate(_cx, ts[i]) - xs[i]) ** 2
                    + (_evaluate(_cy, ts[i]) - ys[i]) ** 2
                    for i in idx) / len(idx)) ** 0.5

    keep = list(range(len(ts)))
    rms = _rms(cx, cy, keep)
    dropped = None
    # ONE BAD POINT MUST NOT COST THE WHOLE LEAD-IN. The RMS gate is
    # all-or-nothing -- 11.9px extrapolates, 12.1px refuses outright --
    # and these points come from MOG2 on a near-vertical fall, where a
    # single frame landing on the flagstick or a sprinkler head is
    # ordinary. In sixteen points one 40px outlier adds about 10px to
    # the RMS by itself, which is enough to tip a perfectly good flight
    # over the line.
    #
    # Measured on upload 909: the operator's descent was refused and
    # the green view opened with 0.5s of nothing before the tracer
    # appeared, which is exactly the hole this function exists to fill.
    #
    # So: when the fit fails, drop the single worst point and look
    # again. ONE, and only while enough remain to still be a fit --
    # a set that needs two thrown away is not one flight, and the
    # refusal is the right answer for it.
    if rms > LEADIN_MAX_RMS_PX and len(keep) > LEADIN_MIN_POINTS:
        res = [(_evaluate(cx, ts[i]) - xs[i]) ** 2
               + (_evaluate(cy, ts[i]) - ys[i]) ** 2 for i in keep]
        worst = max(keep, key=lambda i: res[i])
        trial = [i for i in keep if i != worst]
        tcx = _polyfit([ts[i] for i in trial], [xs[i] for i in trial], 2)
        tcy = _polyfit([ts[i] for i in trial], [ys[i] for i in trial], 2)
        if tcx is not None and tcy is not None:
            trms = _rms(tcx, tcy, trial)
            if trms <= LEADIN_MAX_RMS_PX:
                cx, cy, keep, dropped = tcx, tcy, trial, pts[worst]["frame"]
                rms = trms
    if rms > LEADIN_MAX_RMS_PX:
        if debug is not None:
            debug["lead_in"] = {
                "n": 0, "rms_px": round(rms, 1),
                "why": (f"the plotted points do not sit on one flight "
                        f"({rms:.1f}px RMS) — not extrapolating from them")}
        return []

    budget = int(round(max_sec * fps))
    start = max(int(cut_frame), f0 - budget)
    out = []
    # Backwards from just before the first plotted point, so the moment
    # it leaves the frame we can stop: everything earlier is further
    # out still.
    # ...AND NOT PAST THE TOP OF THE FIT. Walking back, the ball must
    # get HIGHER every frame; the moment the extrapolated y stops
    # falling, the quadratic has turned over and everything beyond is
    # an ascent it invented.
    #
    # The plotted points are a DESCENT. They say nothing about where
    # the ball was before its apex, and the vertex of a quadratic
    # fitted to twenty frames of a steep fall is an artefact of the
    # fit, nowhere near the real apex. Run past it and the comet
    # enters low, climbs to that false apex, turns over and falls
    # again -- on #2076 it came in near the bottom of the frame at
    # y=1047, rose to y=241, and only then started down. Reported as
    # "what is happening with the descent tracer?", and the little
    # hook at the top of the climb is the vertex itself.
    #
    # Stopping here also makes the frame-edge break mean what it says:
    # it was reporting "capped by the frame edge" for a lead-in that
    # had left through the BOTTOM of the picture, flying upwards.
    _capped_at_apex = False
    _prev_y = _evaluate(cy, 0.0)
    for f in range(f0 - 1, start - 1, -1):
        t = (f - f0) / fps
        x, y = _evaluate(cx, t), _evaluate(cy, t)
        if y >= _prev_y:
            _capped_at_apex = True
            break
        if not (0 <= x < frame_w and 0 <= y < frame_h):
            break
        _prev_y = y
        out.append({"frame": f, "x": x, "y": y, "lead_in": True})
    out.reverse()
    if debug is not None:
        debug["lead_in"] = {
            "n": len(out), "rms_px": round(rms, 1),
            "dropped_frame": dropped,
            "from_frame": out[0]["frame"] if out else None,
            "to_frame": f0,
            "capped_by": ("the top of the fitted flight"
                          if _capped_at_apex
                          else "the frame edge"
                          if out and out[0]["frame"] > start
                          else ("the cut" if start == int(cut_frame)
                                else f"{max_sec}s")),
        }
    return out


def comet_layer_frames(points, first_frame: int, size, n_frames: int,
                       tail_frames: int = 15, style=None,
                       allow_exit: bool = True) -> dict:
    """The comet as frames on demand, cropped, with nothing on disk.

    THE SAME PICTURE `render_comet_layer` WRITES, from the same
    `_comet_patch`, without the PNGs. That function exists because
    drawing the comet onto the green half meant decoding and
    re-encoding 360 frames to put pixels on about forty; this one
    exists because even writing those forty as PNGs costs more than
    the drawing. Measured over 360 frames of 1080p60: a PNG sequence
    is 7.5s cropped and 18.7s full-frame, against 0.7s to generate
    both tracer layers and pipe them.

    AND CROPPED, WHICH IS THE OTHER HALF. The overlay's cost is the
    pixels it blends -- a full-frame layer is +5.4s over a bare
    encode and a bounding box +1.6s -- so this reports the box the
    comet actually occupies and draws into that.

    Returns {"ok", "x", "y", "w", "h", "make", "first", "last",
    "why"} where `make(i)` gives frame `i` of the window as straight
    RGBA bytes, zeros where nothing is drawn. The caller pipes them.
    """
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    out = {"ok": False, "why": None}
    try:
        by_frame = {int(p["frame"]): (float(p["x"]), float(p["y"]))
                    for p in (points or [])
                    if p.get("x") is not None and p.get("y") is not None}
        if not by_frame:
            out["why"] = "no plotted points"
            return out
        W, H = int(size[0]), int(size[1])
        if W <= 0 or H <= 0:
            out["why"] = "no frame size"
            return out
        _r = max(3, int(round(W / 220)))
        by_frame, _last_f, _rest_xy = _rest_or_exit(
            by_frame, W, H, _r, allow_exit=allow_exit)
        # WALKED FIRST, for the box and for the window. The same loop
        # `render_comet_layer` runs to find its first frame, asked for
        # the bounding box as well so the layer can be cropped to it.
        x0 = y0 = 1 << 30
        x1 = y1 = -1
        first = last = None
        for i in range(int(n_frames)):
            _p = _comet_patch(first_frame + i, by_frame, _last_f, _rest_xy,
                              tail_frames, W, H, _r, style)
            if _p is None:
                continue
            first = i if first is None else first
            last = i
            x0, y0 = min(x0, _p[0]), min(y0, _p[1])
            x1, y1 = max(x1, _p[2]), max(y1, _p[3])
        if first is None:
            out["why"] = "nothing drawn on any frame of this window"
            return out
        # A pixel of slack, and even dimensions: an odd-sized overlay
        # is legal but a needless thing to hand a yuv420 filter chain.
        x0, y0 = max(0, x0 - 2), max(0, y0 - 2)
        x1, y1 = min(W, x1 + 2), min(H, y1 + 2)
        bw, bh = (x1 - x0) & ~1, (y1 - y0) & ~1
        if bw <= 0 or bh <= 0:
            out["why"] = "the comet's box came out empty"
            return out
        buf = np.zeros((bh, bw, 4), np.uint8)

        def make(i):
            # ONE BUFFER, CLEARED. The comet is a comet: what was on
            # the last frame is not on this one, so the buffer is
            # zeroed rather than drawn over -- which is the opposite
            # of the tee tracer, whose line only grows.
            buf[:] = 0
            _p = _comet_patch(first_frame + i, by_frame, _last_f, _rest_xy,
                              tail_frames, W, H, _r, style)
            if _p is not None:
                px0, py0, px1, py1, a, col = _p
                # Into the box's own coordinates, clipped to it.
                cx0, cy0 = max(px0, x0) - x0, max(py0, y0) - y0
                cx1, cy1 = min(px1, x0 + bw) - x0, min(py1, y0 + bh) - y0
                if cx1 > cx0 and cy1 > cy0:
                    ax0, ay0 = (max(px0, x0) - px0), (max(py0, y0) - py0)
                    _a = a[ay0:ay0 + (cy1 - cy0), ax0:ax0 + (cx1 - cx0)]
                    buf[cy0:cy1, cx0:cx1, :3] = np.clip(
                        col, 0, 255).astype(np.uint8)
                    buf[cy0:cy1, cx0:cx1, 3] = np.clip(
                        _a[:, :, 0] * 255.0, 0, 255).astype(np.uint8)
            return buf.tobytes()

        out.update({"ok": True, "x": int(x0), "y": int(y0),
                    "w": int(bw), "h": int(bh), "make": make,
                    "first": int(first), "last": int(last)})
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("green_flight: comet frames failed: %s", exc)
        out["why"] = str(exc)
        return out
