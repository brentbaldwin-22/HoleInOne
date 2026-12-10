#!/usr/bin/env python3
"""The whole arc is drawn, on both cameras.

"can we just draw the full arc on both tee and green view (it helps
for visualization)."

Both halves used to show a PART of the shape for most of their length.
The tee uncovered its line at the ball's own pace; the green drew a
comet, `tail_frames` of path with the rest let go. Both are the right
look for watching a shot land and the wrong one for reading where it
went, which is what these clips are produced for.

Two things this must not break, and both are checked below:

  THE TAPER. The comet's width and brightness ran 0 at the oldest
  point to full at the head, spread over whatever the trail happened
  to be. Stretched over a whole descent that is a line beginning at
  12% width and a quarter brightness -- the early path all but gone,
  which is the opposite of drawing the full arc. It is measured from
  the START now and held at full once it reaches it, so a comet comes
  out bit-for-bit identical and a long arc eases in and then stays.

  THE START. Nothing is drawn before the tracer begins, so the line
  does not sit over the address and the backswing.

    python3 tools/whole_arc_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.services.ai_tracer as A  # noqa: E402
import app.services.green_flight as G  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


# ── THE TEE ───────────────────────────────────────────────────────
PTS = [(100 + i, 400 + 5 * i, 600 - 9 * i) for i in range(40)]
SCHED = (100, 139, list(range(1, 40)))      # the ball's own pace


def visible(f, sched=SCHED, whole=True):
    _old = A.TRACER_FULL_ARC
    try:
        A.TRACER_FULL_ARC = whole
        return A._visible_count(f, PTS, sched)
    finally:
        A.TRACER_FULL_ARC = _old


ok_("the whole line is there on the frame it starts",
    visible(100) == len(PTS), "got %d of %d" % (visible(100), len(PTS)))
ok_("...and a third of the way through", visible(113) == len(PTS))
ok_("...and at the end", visible(139) == len(PTS))
ok_("NOTHING before it starts",
    visible(99) == 0 and visible(1) == 0,
    "a line over the address and the backswing is not a tracer")
ok_("with no schedule it is still the whole line",
    visible(150, sched=None) == len(PTS))
ok_("...and still nothing before the first point",
    visible(99, sched=None) == 0)

# PAIRED WITH ITS OPPOSITE. Flipping the switch has to give the paced
# reveal back exactly, or this is a rewrite rather than a mode.
ok_("off, the tip still follows the ball",
    visible(100, whole=False) == 1
    and visible(110, whole=False) == 11
    and visible(139, whole=False) == len(PTS),
    "got %d/%d/%d" % (visible(100, whole=False), visible(110, whole=False),
                      visible(139, whole=False)))
ok_("off, nothing before the start either", visible(99, whole=False) == 0)
ok_("the switch is on", A.TRACER_FULL_ARC is True)

# ── THE GREEN ─────────────────────────────────────────────────────
#
# A descent running right and down across the frame. The comet showed
# the last 15 frames of it; the whole arc shows all 90.
W, H, R = 1920, 1080, 6
BY = {300 + i: (400.0 + 9 * i, 200.0 + 7 * i) for i in range(90)}
LAST = max(BY)


def patch(f, whole=True, tail=15):
    _old = A.TRACER_FULL_ARC
    try:
        A.TRACER_FULL_ARC = whole
        return G._comet_patch(f, BY, LAST, None, tail, W, H, R)
    finally:
        A.TRACER_FULL_ARC = _old


def span(p):
    """How far across the frame the drawn pixels reach."""
    return None if p is None else (p[2] - p[0], p[3] - p[1])


_full = patch(LAST)
_comet = patch(LAST, whole=False)
ok_("the green draws something on the last frame of the descent",
    _full is not None and _comet is not None)
ok_("the whole arc is far wider than a comet's worth of it",
    span(_full)[0] > 3 * span(_comet)[0],
    "whole %r vs comet %r" % (span(_full), span(_comet)))
ok_("...and it reaches back to where the descent was first plotted",
    _full[0] <= BY[min(BY)][0] + 1,
    "drawing starts at x=%d; the first plotted point is x=%.0f"
    % (_full[0], BY[min(BY)][0]))
ok_("the comet, with the switch off, does NOT",
    _comet[0] > BY[min(BY)][0] + 100,
    "if this reaches back too, the test above proves nothing")

# Early in the descent there is not yet a comet's worth of path, so
# the two must agree exactly -- same points, same taper, same pixels.
_e_full, _e_comet = patch(305), patch(305, whole=False)
ok_("before a comet's worth has accumulated the two are the same",
    span(_e_full) == span(_e_comet)
    and _e_full[0] == _e_comet[0] and _e_full[1] == _e_comet[1],
    "whole %r vs comet %r" % (span(_e_full), span(_e_comet)))

# ── THE TAPER, READ OFF THE PIXELS THE RENDERER WROTE ─────────────
#
# Checked through `_comet_patch` and not against a restatement of its
# arithmetic beside it. A test that re-implements the formula passes
# whatever the renderer does, which is the one failure this file
# exists to catch: the early path quietly fading to nothing while the
# arc is nominally "drawn".
def alpha_at(p, xy, r=5):
    """The strongest alpha the patch wrote near a path point."""
    if p is None:
        return 0.0
    x0, y0, x1, y1, a, _col = p
    cx, cy = int(round(xy[0])) - x0, int(round(xy[1])) - y0
    lo_y, hi_y = max(0, cy - r), min(a.shape[0], cy + r + 1)
    lo_x, hi_x = max(0, cx - r), min(a.shape[1], cx + r + 1)
    if hi_y <= lo_y or hi_x <= lo_x:
        return 0.0
    return float(a[lo_y:hi_y, lo_x:hi_x].max())


_head = alpha_at(_full, BY[LAST])
_early = alpha_at(_full, BY[min(BY) + 25])
_mid = alpha_at(_full, BY[min(BY) + 55])
# 0.8, not 0.9: the head measures 0.900 once the Gaussian has gone
# over it, and a bar sitting exactly on the measurement is a flake
# waiting for a rounding change.
ok_("the head of the whole arc is drawn solidly", _head > 0.8,
    "alpha %.2f" % _head)
# THE THRESHOLD HAS TO SEPARATE THE TWO TAPERS, not merely be met.
# Spread over all 90 points, point 25 lands at t=0.28, which is 55% of
# full brightness -- a bar of "more than half the head" is one the
# fault clears. Held at full from the start it is the head's equal.
ok_("...and so is the path a long way behind it",
    _early > 0.9 * _head and _mid > 0.9 * _head,
    "alpha %.2f at point 25 and %.2f at point 55 against %.2f at the "
    "head -- the arc is fading out over its own length, which is the "
    "opposite of drawing it" % (_early, _mid, _head))
ok_("...but it still eases in at the very start",
    alpha_at(_full, BY[min(BY)]) < _head,
    "a full-width edge in mid-air reads as a fault")

# AND A COMET IS BIT-FOR-BIT WHAT IT WAS. Same frame, same points,
# with the switch off: the pixels have to be identical, not similar.
import numpy as _np  # noqa: E402

_c1 = patch(305, whole=True)
_c2 = patch(305, whole=False)
ok_("a comet's pixels are unchanged, exactly",
    _c1 is not None and _c2 is not None
    and _c1[:4] == _c2[:4]
    and _np.array_equal(_c1[4], _c2[4]) and _np.array_equal(_c1[5], _c2[5]),
    "before a comet's worth of path has accumulated the two modes "
    "must produce the same bytes")

_src = (ROOT / "backend" / "app" / "services" / "green_flight.py").read_text()
ok_("the green follows the tee's switch rather than keeping its own",
    "from .ai_tracer import TRACER_FULL_ARC" in _src,
    "two switches is how the two cameras come to disagree about "
    "whether a clip shows the whole flight")

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
