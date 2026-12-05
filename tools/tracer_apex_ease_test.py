#!/usr/bin/env python3
"""The tip eases off on the way up to the apex, then carries on.

A presentation choice, asked for directly: "make the tracer slow down
slightly just before the apex before continuing at the normal speed."

IT PULLS AGAINST TIP_MIN_ADVANCE_PX ON PURPOSE. That floor exists
because the apex ALREADY crawls -- a ball flying away from the lens
genuinely slows to about a pixel a frame, which read as the tracer
stopping. So the beat goes on the APPROACH, where the tip is still
moving 30-40px a frame and has speed to give up, and the crest itself
is left to the floor. The ease is applied before the floor, so an
eased frame can never drop below the visible minimum.

MEASURED BY LAG, NOT BY px/frame. Near the crest the samples bunch up
and the reveal advances in whole sample indices, so per-frame speed
alternates (31.9, 16.4, 28.8, 15.3 ...) and averaging it says almost
nothing -- the first attempt at this test "showed" a stronger ease
running FASTER. What the eye sees is the tip falling behind where it
would otherwise have been, so that is what is checked.

    python3 tools/tracer_apex_ease_test.py
"""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.services.ai_tracer as T  # noqa: E402

W, H = 1920, 1080
FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


def _catmull(p0, p1, p2, p3, t):
    t2, t3 = t * t, t * t * t
    return 0.5 * ((2.0 * p1) + (-p0 + p2) * t
                  + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                  + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3)


def samples_for(pts):
    out, prev = [], None
    n = len(pts)
    for i in range(n - 1):
        f1, x1, y1 = pts[i]
        f2, _x2, _y2 = pts[i + 1]
        _, x0, y0 = pts[i - 1] if i >= 1 else pts[i]
        _, x3, y3 = pts[i + 2] if i + 2 < n else pts[i + 1]
        for ff in range(f1, f2):
            t = (ff - f1) / float(f2 - f1)
            xi = _catmull(x0, x1, pts[i + 1][1], x3, t)
            yi = _catmull(y0, y1, pts[i + 1][2], y3, t)
            inside = 0 <= xi < W and 0 <= yi < H
            if inside:
                if prev is not None and not prev[2]:
                    c = T._clip_point_to_frame(xi, yi, prev[0], prev[1], W, H)
                    out.append((ff, int(round(c[0])), int(round(c[1]))))
                out.append((ff, int(round(xi)), int(round(yi))))
            elif prev is not None and prev[2]:
                c = T._clip_point_to_frame(prev[0], prev[1], xi, yi, W, H)
                out.append((ff, int(round(c[0])), int(round(c[1]))))
            prev = (xi, yi, inside)
    return out


PTS = [(0, 600, 1000), (25, 900, 420), (50, 1200, 260),
       (75, 1450, 480), (100, 1650, 900)]
sm = samples_for(PTS)
apex_j = min(range(len(sm)), key=lambda k: sm[k][2])
cum = [0.0]
for j in range(1, len(sm)):
    cum.append(cum[-1] + math.hypot(sm[j][1] - sm[j - 1][1],
                                    sm[j][2] - sm[j - 1][2]))


def _len_at(c):
    return cum[min(max(int(c) - 1, 0), len(cum) - 1)]


def schedule(ease):
    _was = T.TIP_APEX_EASE
    try:
        T.TIP_APEX_EASE = ease
        return T._tip_reveal_schedule(sm, PTS)
    finally:
        T.TIP_APEX_EASE = _was


print(__doc__.strip().splitlines()[0])

f0_on, _, c_on = schedule(T.TIP_APEX_EASE)
f0_off, _, c_off = schedule(1.0)
on = [_len_at(c) for c in c_on]
off = [_len_at(c) for c in c_off]
apex_px = cum[apex_j]

print("\n1. the tip really does fall behind on the climb")
lags = [(b - a, i) for i, (a, b) in enumerate(zip(on, off))]
mx, at = max(lags)
ok_("it lags the un-eased tip by a visible amount", mx >= 20,
    "only %.0fpx" % mx)
print("     %.0fpx behind at frame %d (apex %.0fpx of %.0fpx along)"
      % (mx, at, apex_px, cum[-1]))
# ON THE APPROACH, not after. Easing the descent would be a different
# request, and a slower descent reads as the ball floating.
#
# WHERE THE LAG GROWS, NOT WHERE IT IS BIGGEST. The lag is a position
# difference, so it keeps standing after the apex while the tip
# gradually closes it -- it peaks well past the crest even though the
# slowing stopped there. The SLOWING is the derivative, and that is
# what has to sit on the climb.
_dlag = [(lags[i][0] - lags[i - 1][0], i) for i in range(1, len(lags))]
_mg, _gi = max(_dlag)
ok_("the slowing happens on the climb", off[_gi] <= apex_px,
    "lost most ground at %.0fpx, apex is %.0fpx" % (off[_gi], apex_px))
# NO SECOND BEAT LATER. The reveal advances in whole samples, so the
# lag wanders by up to a sample's length either way past the crest --
# that is quantisation, not easing. What must not appear is a frame
# that gives up more ground than that, which would be a slowdown
# somewhere the operator did not ask for one.
_sample_px = max(cum[j] - cum[j - 1] for j in range(1, len(cum)))
_post = [d for d, i in _dlag if off[i] > apex_px * 1.02]
ok_("no second slowdown after the apex",
    all(d <= _sample_px + 1 for d in _post),
    "worst post-apex loss %.0fpx vs a %.0fpx sample"
    % (max(_post or [0]), _sample_px))
# AND THE COST, STATED. A zero-sum ease hands the climb's time back
# across every later frame in proportion, and the descent's frames
# are the slow ones, so the tip runs a little behind for the rest of
# the flight and only converges at the end. Pinned so it stays small.
_net = lags[-1][0] - next(l for l, i in lags if off[i] > apex_px)
print("     carries %+.0fpx of lag through the descent" % _net)
ok_("the lag it carries into the descent stays modest",
    abs(_net) <= 1.5 * mx, "%.0fpx against a %.0fpx beat" % (_net, mx))

print("\n2. zero-sum: the flight still takes exactly as long")
ok_("same number of frames", len(c_on) == len(c_off))
ok_("same first frame", f0_on == f0_off)
ok_("the whole line is still revealed by the end", c_on[-1] == c_off[-1])
ok_("and it catches back up", (off[-1] - on[-1]) < 1.0,
    "%.0fpx short at the end" % (off[-1] - on[-1]))

print("\n3. the reveal never goes backwards")
ok_("counts are monotonic", all(b >= a for a, b in zip(c_on, c_on[1:])))

print("\n4. turning it off restores the old schedule exactly")
# A knob that cannot be returned to where it was is not a knob.
ok_("ease=1.0 is a no-op", schedule(1.0)[2] == c_off)

print("\n5. a shot that climbs out of the frame still re-enters at the top")
# The apex of a clipped shot IS the top edge, so the beat lands on the
# approach to the edge -- it must not disturb the gap handling.
OUT = [(0, 1200, 900), (20, 1320, 420), (40, 1420, -300),
       (60, 1500, -300), (80, 1560, 420), (100, 1600, 800)]
sm2 = samples_for(OUT)
gaps = [j for j in range(1, len(sm2)) if sm2[j][0] - sm2[j - 1][0] > 2]
ok_("it does leave the frame", len(gaps) == 1)
f0b, _, c2 = T._tip_reveal_schedule(sm2, OUT)
j = gaps[0]
f_back = int(sm2[j][0])
first_back = next(sm2[min(c, len(sm2)) - 1]
                  for i, c in enumerate(c2) if f0b + i >= f_back)
ok_("and still comes back in at the top edge", first_back[2] <= 60,
    "y=%d" % first_back[2])

print()
if FAIL:
    print("%d FAILED: %s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("all good")
