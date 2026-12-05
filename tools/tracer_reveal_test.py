#!/usr/bin/env python3
"""The tracer moves at one speed, and does not stutter.

Asked for directly: "make the ascent tracer speed consistent
throughout. i don't want to see any jerkiness. just a consistent
smooth speed for the tracer."

WHAT USED TO BE THERE, and why none of it survived. The tip followed
the BALL's observed timing -- knots projected from the tracked
anchors, interpolated between, a pixel floor underneath so the crest
did not stall, a pace multiplier on top, and latterly an ease into
the apex. Every piece was added to fix something real, and together
they made the tip hurry off the tee, crawl at the apex, get lifted
off the crawl by the floor, and jump wherever the samples bunched. A
tracer is a graphic drawn over the shot, not a measurement of it.

THE OTHER HALF OF THE FIX IS WHERE THE POINTS ARE. An even walk over
uneven points still stutters, because the reveal can only put the tip
ON a point -- there is nowhere between them to stand. The old version
of this file said exactly that and treated it as a constraint to work
around; it is the thing to fix. The spline is now sampled densely,
measured, and stepped along at equal arc length, one point per frame.

Measured on the two shapes below: 11-31px spacing and 14 stalled
frames in 98 before, 17.5-19.2px and none after.

    python3 tools/tracer_reveal_test.py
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


def _cm(p0, p1, p2, p3, t):
    t2, t3 = t * t, t * t * t
    return 0.5 * ((2.0 * p1) + (-p0 + p2) * t
                  + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
                  + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3)


def samples_for(pts, sub=8):
    """Mirrors manual_render: dense walk, then equal arc-length steps."""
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
        for s in range(span * sub):
            t = s / float(span * sub)
            dense.append((float(_cm(x0, x1, pts[i + 1][1], x3, t)),
                          float(_cm(y0, y1, pts[i + 1][2], y3, t))))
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
                c = T._clip_point_to_frame(xi, yi, prev[0], prev[1], W, H)
                out.append((ff, int(round(c[0])), int(round(c[1]))))
            out.append((ff, int(round(xi)), int(round(yi))))
        elif prev is not None and prev[2]:
            c = T._clip_point_to_frame(prev[0], prev[1], xi, yi, W, H)
            out.append((ff, int(round(c[0])), int(round(c[1]))))
        prev = (xi, yi, inside)
    return out


SHAPES = {
    "a shot that stays in frame":
        [(0, 600, 1000), (25, 900, 420), (50, 1200, 260),
         (75, 1450, 480), (100, 1650, 900)],
    "a shot that climbs out of the top":
        [(0, 1200, 900), (20, 1320, 420), (40, 1420, -300),
         (60, 1500, -300), (80, 1560, 420), (100, 1600, 800)],
}

print(__doc__.strip().splitlines()[0])

for label, pts in SHAPES.items():
    print("\n-- %s" % label)
    sm = samples_for(pts)
    gap_idx = {j for j in range(1, len(sm)) if sm[j][0] - sm[j - 1][0] > 2}
    gap_frames = set()
    for j in gap_idx:
        gap_frames.update(range(int(sm[j - 1][0]) + 1, int(sm[j][0])))

    # 1. THE POINTS. Evenly spaced is the precondition for even motion.
    # NOT THE EDGE INSERTIONS. Where the line crosses the frame
    # boundary an extra point is planted exactly ON it, so the step
    # into it is a part-step by construction -- 8.1px onto the exit
    # edge, 19px from the re-entry edge to the first real point at the
    # same frame. Those two are the clipping doing its job, not the
    # walk being uneven, and the tip measurement below skips them for
    # the same reason.
    _skip = set()
    for _g in gap_idx:
        _skip.update((_g - 1, _g, _g + 1))
    sp = [math.hypot(sm[j][1] - sm[j - 1][1], sm[j][2] - sm[j - 1][2])
          for j in range(1, len(sm))
          if j not in _skip and sm[j][0] != sm[j - 1][0]]
    _lo, _hi = min(sp), max(sp)
    ok_("the points are evenly spaced along the curve",
        _hi <= _lo * 1.6, "%.1f..%.1fpx" % (_lo, _hi))

    # 2a. THE PATH A PLOTTED DRAFT ACTUALLY TAKES. `reveal_sched` is
    # only built on the fitted/parabola branch; `manual_render` leaves
    # it None and the renderer frame-gates (`f <= frame_idx`), so the
    # tip advances exactly one point per frame. The spacing above IS
    # its speed -- which is why placing the points by distance is the
    # whole fix for a plotted draft, and the schedule below is the
    # auto tracer's half of it. Testing only the schedule would have
    # measured the branch these clips do not use.
    _gated, _prev = [], None
    for _f in range(int(sm[0][0]), int(sm[-1][0]) + 1):
        _vis = [k for k, q in enumerate(sm) if q[0] <= _f]
        if not _vis:
            continue
        _k = _vis[-1]
        _t = sm[_k]
        # Same exclusions as the spacing check: the hop across the
        # hole is not drawn at all, and the part-steps onto the frame
        # edge are the clipping, not the walk.
        if (_prev is not None and _f not in gap_frames
                and _k not in _skip and _prev[0] not in _skip):
            _gated.append(math.hypot(_t[1] - _prev[1], _t[2] - _prev[2]))
        _prev = (_k, _t[1], _t[2])
    _g = [d for d in _gated[1:-1] if d > 0]
    ok_("frame-gated (plotted drafts) moves at one speed",
        max(_g) <= min(_g) * 1.6, "%.1f..%.1f px/frame" % (min(_g), max(_g)))

    # 2b. THE WALK, for the fitted branch.
    sched = T._tip_reveal_schedule(sm, pts)
    ok_("a schedule is produced", sched is not None)
    f0, _, counts = sched
    steps, prev = [], None
    for i, c in enumerate(counts):
        tip = sm[min(c, len(sm)) - 1]
        if prev is not None and (f0 + i) not in gap_frames \
                and prev[3] not in gap_idx and c not in gap_idx:
            steps.append(math.hypot(tip[1] - prev[1], tip[2] - prev[2]))
        prev = (tip[0], tip[1], tip[2], c)
    body = steps[1:-1]
    stalls = sum(1 for d in body if d == 0)
    # THE WHOLE REQUEST. A stalled frame followed by a double step is
    # exactly what reads as jerkiness.
    ok_("the tip never stalls while the ball is in shot",
        stalls == 0, "%d stalled frames of %d" % (stalls, len(body)))
    _mn, _mx = min(body), max(body)
    ok_("and its speed barely varies",
        _mx <= _mn * 1.25, "%.1f..%.1f px/frame" % (_mn, _mx))
    print("     %.1f..%.1f px/frame over %d frames (mean %.1f)"
          % (_mn, _mx, len(body), sum(body) / len(body)))

    ok_("the reveal never rewinds",
        all(b >= a for a, b in zip(counts, counts[1:])))
    ok_("and the whole line is drawn by the end", counts[-1] == len(sm))

    if gap_idx:
        j = sorted(gap_idx)[0]
        f_back = int(sm[j][0])
        during = [c for i, c in enumerate(counts)
                  if int(sm[j - 1][0]) <= f0 + i < f_back]
        ok_("it waits at the edge while the ball is out of shot",
            all(c <= j for c in during), "reached %d, edge is %d"
            % (max(during or [0]), j))
        first_back = next(sm[min(c, len(sm)) - 1]
                          for i, c in enumerate(counts) if f0 + i >= f_back)
        ok_("and comes back in at the top edge", first_back[2] <= 60,
            "y=%d" % first_back[2])

print("\n-- the old pacing machinery is gone")
src = (ROOT / "backend/app/services/ai_tracer.py").read_text()
for name in ("TIP_MIN_ADVANCE_PX", "TIP_APEX_EASE", "_ease_reveal"):
    ok_("no %s" % name, name not in src)
ok_("the pace knob is a plain multiplier at 1.0",
    "TRACER_PACE = 1.0" in src)

print()
if FAIL:
    print("%d FAILED: %s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("all good")
