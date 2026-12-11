#!/usr/bin/env python3
"""A ball does not come to rest on the edge of the picture.

#2253: "the ball came down at an angle from the top of the frame and
exited the side of the frame. we need the comet to exit the side of
the frame as well. as it is now, the comet just is there."

After the last plotted frame the comet fades a RESTING DOT in where
that point was and holds it. On a ball that lands on the green that is
exactly right — it marks where the thing ended up. On a ball that left
the picture it is a claim that the ball stopped in mid-air beside the
frame's border, and the last point an operator can plot is the last
one the ball was visible on, a few tens of pixels short of the edge.

TOLD APART IN FRAMES, NOT IN PIXELS. "Near the edge" cannot separate a
ball going out through it from one rolling to a stop beside it. How
long until it is gone answers both at once.

AND THIS IS A BOUNDED EXCEPTION to "never extend a tracer past its
last point". The carry only runs for a ball already within
COMET_EXIT_FRAMES_TO_EDGE frames of being out, so it can never be
longer than that — every drawn pixel sits between the last place the
ball was seen and the edge it demonstrably left by.

    python3 tools/comet_exits_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.services.green_flight as GF  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


W, H = 1920, 1080
R = max(3, round(W / 220))


def chain(pts, f0=100):
    return {f0 + i: (float(x), float(y)) for i, (x, y) in enumerate(pts)}


def run(pts):
    bf = chain(pts)
    out, last_f, rest = GF._rest_or_exit(dict(bf), W, H, R)
    return out, last_f, rest, len(out) - len(bf)


# ── THE SHOT THAT WAS REPORTED ────────────────────────────────────
OUT_THE_SIDE = [(1700, 300), (1760, 350), (1820, 400),
                (1865, 450), (1890, 495)]
_o, _lf, _rest, _added = run(OUT_THE_SIDE)
ok_("a ball that leaves the side gets no resting dot",
    _rest is None,
    "the dot says the ball stopped in mid-air beside the border, and "
    "it is what 'the comet just is there' looks like")
ok_("...and the head is carried off the picture",
    _o[_lf][0] > W,
    "head ends at x=%.0f of a %d-wide frame" % (_o[_lf][0], W))
ok_("...by a couple of frames, not a flight",
    1 <= _added <= 3, "%r frames carried" % (_added,))
ok_("...every carried pixel between the last point and the edge",
    all(_o[f][0] >= OUT_THE_SIDE[-1][0] for f in _o if f > 100 + 4),
    "the carry may never go backwards or sideways off its heading")

# ── AND THE SHOT THAT LANDS, WHICH MUST NOT CHANGE ────────────────
ON_THE_GREEN = [(1100, 600), (1140, 680), (1170, 740),
                (1185, 780), (1190, 800)]
_o2, _lf2, _rest2, _added2 = run(ON_THE_GREEN)
ok_("a ball that lands on the green still rests there",
    _rest2 == (1190.0, 800.0) and _added2 == 0,
    "rest=%r added=%r — the dot marks where it ended up and is the "
    "thing the viewer is looking for" % (_rest2, _added2))

# ── THE CASE A MARGIN IN PIXELS GOT WRONG ─────────────────────────
#
# Decelerating to a stop 25px off the bottom. It is NEAR an edge and
# going nowhere through it. Measured: a margin in pixels called this
# an exit and walked it out of shot.
ROLLS_TO_A_STOP = [(1100, 1020), (1120, 1040), (1132, 1050),
                   (1138, 1054), (1140, 1055)]
_o3, _lf3, _rest3, _added3 = run(ROLLS_TO_A_STOP)
ok_("a ball rolling to a stop BESIDE an edge rests, it does not exit",
    _rest3 == (1140.0, 1055.0) and _added3 == 0,
    "rest=%r added=%r — 25px at 4.7px/frame is five frames away and "
    "slowing; reading that as leaving walks a resting ball out of the "
    "picture" % (_rest3, _added3))

# ...while one still travelling at the same edge does leave.
STILL_FALLING = [(1000, 900), (1030, 960), (1060, 1010),
                 (1090, 1050), (1120, 1070)]
_o4, _lf4, _rest4, _added4 = run(STILL_FALLING)
ok_("...and one still travelling through that same edge leaves",
    _rest4 is None and _o4[_lf4][1] > H,
    "the two differ by speed alone, which is why the rule is in "
    "frames")

# ── THE DECELERATION IS THE SIGNAL, SO IT MUST NOT BE AVERAGED OUT ─
ok_("the heading is read over three points, not five",
    GF._end_heading.__defaults__ == (3,),
    "five averages the deceleration away and the rolling ball above "
    "comes out as an exit")
_fast = GF._end_heading(chain(ROLLS_TO_A_STOP), n=5)
_slow = GF._end_heading(chain(ROLLS_TO_A_STOP), n=3)
import math  # noqa: E402
ok_("...and over five it really would look faster",
    math.hypot(*_fast) > math.hypot(*_slow) * 1.2,
    "%.1f vs %.1f px/frame" % (math.hypot(*_fast), math.hypot(*_slow)))

# ── BOUNDS ────────────────────────────────────────────────────────
ok_("frames-to-edge is the rule, and it is small",
    0 < GF.COMET_EXIT_FRAMES_TO_EDGE <= 5,
    GF.COMET_EXIT_FRAMES_TO_EDGE)
ok_("the carry is stopped whatever the heading does",
    GF.COMET_EXIT_MAX_FRAMES <= 20, GF.COMET_EXIT_MAX_FRAMES)

_was = GF.COMET_EXIT_FRAMES_TO_EDGE
try:
    GF.COMET_EXIT_FRAMES_TO_EDGE = 0
    _o5, _lf5, _rest5, _added5 = run(OUT_THE_SIDE)
    ok_("zero turns it off and restores the dot",
        _rest5 == (1890.0, 495.0) and _added5 == 0,
        "a bounded exception to a standing rule has to be switchable "
        "off to the behaviour it replaced")
finally:
    GF.COMET_EXIT_FRAMES_TO_EDGE = _was

# ── AND IT CANNOT RAISE ON THE SHAPES IT WILL ACTUALLY SEE ────────
for _name, _pts in (("one point", [(10, 10)]),
                    ("two on one frame", [(10, 10), (10, 10)]),
                    ("no movement at all", [(5, 5), (5, 5), (5, 5)])):
    try:
        _bf = chain(_pts)
        if _name == "two on one frame":
            _bf = {100: (10.0, 10.0)}
        GF._rest_or_exit(_bf, W, H, R)
        ok_("%s does not raise" % _name, True)
    except Exception as exc:  # noqa: BLE001
        ok_("%s does not raise" % _name, False, exc)

# ── ONE PLACE, READ BY ALL THREE RENDERERS ────────────────────────
SRC = (ROOT / "backend" / "app" / "services"
       / "green_flight.py").read_text()
ok_("all three comet paths ask the same question",
    SRC.count("_rest_or_exit(by_frame, W, H, _r)") == 3
    and "_last_f = max(by_frame)\n        _rest_xy" not in SRC,
    "the layer path and the draw-on-video path must not disagree "
    "about whether the ball landed")

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
