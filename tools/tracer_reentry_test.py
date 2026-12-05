#!/usr/bin/env python3
"""The tracer must re-enter at the top edge, not part-way down it.

A shot that climbs out of the top of the frame leaves no samples
until it comes back, and the renderer deliberately breaks the line
there -- bridging it draws a flat bar across the top of the screen,
which `_groups` exists to prevent. The ball really did leave; that
part is right and stays.

WHAT WAS WRONG WAS THE TIMING. `_ease_reveal` budgets the tip by
LENGTH along the samples, and the two either side of the hole are far
apart across the top -- 154px on the case measured here. Nothing
draws that, but it was billed all the same, so the tip crossed the
hole 36 frames before the ball did and then spent the change on the
descent: 170px in one frame, and after a first attempt that only
held the count across the gap, 499px in one frame.

Reported as: "it re-enters jumping down too far immediately instead
of gradually from the top of the frame."

So: a gap costs no length, the tip holds at the exit edge until the
frame the ball returns on, and past the gap it is re-derived from the
samples' own frames. The run-ahead (TRACER_PACE) is given up for the
rest of the flight, which is the honest trade -- a tip cannot run
ahead of a ball it has only just re-acquired without putting the jump
straight back. Every shot that stays in frame keeps it.

    python3 tools/tracer_reentry_test.py
"""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.ai_tracer import (  # noqa: E402
    _clip_point_to_frame, _tip_reveal_schedule,
)

W, H = 1920, 1080
FAIL = []


def check(name, got, want):
    ok = got == want
    print("%-4s %s: got %r, want %r" % ("ok" if ok else "FAIL", name, got, want))
    if not ok:
        FAIL.append(name)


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


def samples_for(pts, sub=8):
    """Mirrors manual_render: dense walk, then equal arc-length steps.

    It used to step the spline at uniform t, which is what production
    did at the time. Production now places the points by DISTANCE --
    an even walk over uneven points still stutters, because the reveal
    can only put the tip ON a point. Mirroring the old walk here would
    test a shape the renderer no longer makes.
    """
    n = len(pts)
    dense = []
    for i in range(n - 1):
        f1, x1, y1 = pts[i]
        f2 = pts[i + 1][0]
        _, x0, y0 = pts[i - 1] if i >= 1 else pts[i]
        _, x3, y3 = pts[i + 2] if i + 2 < n else pts[i + 1]
        span = f2 - f1
        if span <= 0:
            continue
        for sidx in range(span * sub):
            t = sidx / float(span * sub)
            dense.append((float(_catmull(x0, x1, pts[i + 1][1], x3, t)),
                          float(_catmull(y0, y1, pts[i + 1][2], y3, t))))
    dense.append((float(pts[-1][1]), float(pts[-1][2])))
    cl = [0.0]
    for a, b in zip(dense, dense[1:]):
        cl.append(cl[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    f0, f1 = int(pts[0][0]), int(pts[-1][0])
    nout = max(2, f1 - f0)
    step = cl[-1] / float(nout)
    out, prev, di = [], None, 0
    for k in range(nout):
        want = step * k
        while di + 1 < len(cl) - 1 and cl[di + 1] <= want:
            di += 1
        seg = cl[di + 1] - cl[di]
        u = 0.0 if seg <= 0 else (want - cl[di]) / seg
        xi = dense[di][0] + (dense[di + 1][0] - dense[di][0]) * u
        yi = dense[di][1] + (dense[di + 1][1] - dense[di][1]) * u
        ff = f0 + k
        inside = 0 <= xi < W and 0 <= yi < H
        if inside:
            if prev is not None and not prev[2]:
                c = _clip_point_to_frame(xi, yi, prev[0], prev[1], W, H)
                out.append((ff, int(round(c[0])), int(round(c[1]))))
            out.append((ff, int(round(xi)), int(round(yi))))
        elif prev is not None and prev[2]:
            c = _clip_point_to_frame(prev[0], prev[1], xi, yi, W, H)
            out.append((ff, int(round(c[0])), int(round(c[1]))))
        prev = (xi, yi, inside)
    return out


def tips(sm, sched):
    f0, _, counts = sched
    return [(f0 + i, sm[min(c, len(sm)) - 1]) for i, c in enumerate(counts)]


print(__doc__.strip().splitlines()[0])

# A shot that climbs out of the top and comes back down.
OUT = [(0, 1200, 900), (20, 1320, 420), (40, 1420, -300),
       (60, 1500, -300), (80, 1560, 420), (100, 1600, 800)]
sm = samples_for(OUT)
gaps = [j for j in range(1, len(sm)) if sm[j][0] - sm[j - 1][0] > 2]
ok_("the flight really does leave the frame", len(gaps) == 1,
    "found %d gaps" % len(gaps))
j = gaps[0]
exit_s, reentry_s = sm[j - 1], sm[j]
ok_("it exits on the top edge", exit_s[2] == 0, str(exit_s))
ok_("and re-enters on the top edge", reentry_s[2] == 0, str(reentry_s))
ok_("a long way across it", abs(reentry_s[1] - exit_s[1]) > 100,
    "%dpx" % abs(reentry_s[1] - exit_s[1]))

sched = _tip_reveal_schedule(sm, OUT)
ok_("a schedule is produced", sched is not None)
tp = tips(sm, sched)
f_back = int(reentry_s[0])

print("\n1. the tip waits at the edge while the ball is out of shot")
# ON THE COUNT, NOT THE POSITION. The first version asserted the tip
# was already AT the exit edge for every gap frame, and it is not: it
# is still catching up to it for a frame or two, which is correct and
# is the ascent finishing. What must not happen is going PAST it.
_f0 = sched[0]
during = [(_f0 + i, c) for i, c in enumerate(sched[2])
          if int(exit_s[0]) <= _f0 + i < f_back]
ok_("nothing past the exit sample is revealed during the gap",
    all(c <= j for _, c in during),
    "count reached %d, the exit sample is %d"
    % (max([c for _, c in during] or [0]), j))
# ...and it does get there, rather than stalling short of the edge.
ok_("the ascent does reach the edge before the ball returns",
    max([c for _, c in during] or [0]) == j)

print("\n2. it comes back in AT the top, not part-way down")
first_back = next(p for f, p in tp if f >= f_back)
# THE REPORTED BUG. This was 499px down the descent on its first
# visible frame; before that fix, 170px.
ok_("the first frame back is within a few px of the top edge",
    first_back[2] <= 60, "y=%d" % first_back[2])

print("\n3. and falls gradually from there")
ys = [p[2] for f, p in tp if f >= f_back]
steps = [b - a for a, b in zip(ys, ys[1:]) if b >= a]
asc = [a - b for a, b in zip([p[2] for f, p in tp if f <= exit_s[0]],
                             [p[2] for f, p in tp if f <= exit_s[0]][1:])
       if a > b]
_max_desc = max(steps) if steps else 0
_max_asc = max(asc) if asc else 0
ok_("no descent step is wilder than the ascent's",
    _max_desc <= _max_asc + 5,
    "descent %dpx vs ascent %dpx" % (_max_desc, _max_asc))
print("     largest step: ascent %dpx, descent %dpx" % (_max_asc, _max_desc))

print("\n4. a shot that stays in frame is untouched")
# THE NON-REGRESSION, and it matters more than the fix: almost every
# shot stays in frame, and the gap handling must not disturb them.
IN = [(0, 600, 1000), (25, 900, 420), (50, 1200, 260),
      (75, 1450, 480), (100, 1650, 900)]
sm2 = samples_for(IN)
ok_("this one never leaves the frame",
    not [j for j in range(1, len(sm2)) if sm2[j][0] - sm2[j - 1][0] > 2])
f0b, _, counts2 = _tip_reveal_schedule(sm2, IN)
_sp, _prev = [], None
for i, c in enumerate(counts2):
    t = sm2[min(c, len(sm2)) - 1]
    if _prev is not None:
        _sp.append(math.hypot(t[1] - _prev[1], t[2] - _prev[2]))
    _prev = t
_body = _sp[1:-1]
# ONE SPEED, which is the whole point of the rewrite this test now
# sits beside: no stalled frame, no surge.
ok_("it moves at one speed throughout",
    max(_body) <= min(_body) * 1.25,
    "%.1f..%.1f px/frame" % (min(_body), max(_body)))
ok_("and never stalls", all(d > 0 for d in _body))
ok_("the reveal only ever moves forward",
    all(b >= a for a, b in zip(counts2, counts2[1:])))

print()
if FAIL:
    print("%d FAILED: %s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("all good")
