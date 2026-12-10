#!/usr/bin/env python3
"""The tracer keeps being drawn while the clip is still on the tee.

#2170 swing 1002: "the ascent tracer stops before the cut over to the
green view. almost a full second in this case."

The arc is already carried on past the last measured point -- that is
`TRACER_ARC_EXTEND_SEC`, and it is NOT the extender: nothing is
re-aimed, no second model is consulted, the curve is simply sampled at
later frames along itself. What stopped it short was the bound. 0.5s
was picked to keep a carried parabola from reaching its vertex, which
it does by stopping the line early on EVERY shot, including the ones
whose vertex is nowhere near.

The danger was never length. It is "a parabola carried far enough
comes back down and sweeps the frame" -- a statement about the VERTEX,
bounded with a clock. So the vertex is bounded directly now, in both
branches, by the curve being drawn; the seconds cap is a backstop and
the CUT is what normally binds. The line runs until the camera
changes, and still never draws a descent this camera did not see.

Every assertion here is paired with its opposite, because a carried
arc with no bound at all would satisfy the first half of this file.

    python3 tools/arc_reaches_cut_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.services.ai_tracer as A  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


FPS = 60.0

# ── THE CREST ─────────────────────────────────────────────────────
#
# Image y grows downward: a climbing ball has y falling, and a
# positive quadratic term means it turns round and comes back.
ok_("a climbing-then-falling curve has a crest",
    A._quad_crest_frame(1.0, -20.0) == 10.0,
    "y = f^2 - 20f turns at f=10")
ok_("a ball still climbing has none",
    A._quad_crest_frame(-1.0, -20.0) is None,
    "it never turns, so there is nothing to protect against")
ok_("a straight line has none", A._quad_crest_frame(0.0, -5.0) is None)
ok_("the origin shifts it onto absolute frames",
    A._quad_crest_frame(1.0, -20.0, origin=100.0) == 110.0)
ok_("rubbish coefficients do not raise",
    A._quad_crest_frame(None, 1.0) is None
    and A._quad_crest_frame("x", "y") is None)

# ── HOW FAR THE ARC MAY BE CARRIED ────────────────────────────────
#
# #2170's shape: the measuring stops at f300 and the cut is at f360,
# one second later at 60fps.
MEASURED_TO, CUT = 300, 360

ok_("the arc is carried all the way to the cut",
    A._arc_extend_to(MEASURED_TO, CUT, FPS) == CUT,
    "got %r -- this is the #2170 complaint"
    % (A._arc_extend_to(MEASURED_TO, CUT, FPS),))
ok_("...and never past it, because nobody sees those frames",
    A._arc_extend_to(MEASURED_TO, CUT, FPS) <= CUT)
ok_("a cut further out than the backstop is still bounded",
    A._arc_extend_to(MEASURED_TO, 100000, FPS)
    == MEASURED_TO + int(round(A.TRACER_ARC_EXTEND_SEC * FPS)),
    "a wildly wrong write_end must not ask for a ten-second carry")
ok_("nothing to carry returns None, not a no-op range",
    A._arc_extend_to(MEASURED_TO, MEASURED_TO, FPS) is None)
ok_("no cut, no carry", A._arc_extend_to(MEASURED_TO, None, FPS) is None)
ok_("no frame rate, no carry", A._arc_extend_to(MEASURED_TO, CUT, 0) is None)

# ── AND NEVER PAST ITS OWN CREST ──────────────────────────────────
#
# The pairing. Without this the clock was the only thing standing
# between a carried parabola and a line sweeping back down the frame,
# which is why it had to be short.
ok_("a crest inside the carry stops it there, short of the cut",
    A._arc_extend_to(MEASURED_TO, CUT, FPS, crest_frame=330.5) == 330,
    "got %r" % (A._arc_extend_to(MEASURED_TO, CUT, FPS, crest_frame=330.5),))
ok_("...and the cut still wins when it comes first",
    A._arc_extend_to(MEASURED_TO, CUT, FPS, crest_frame=900.0) == CUT)
ok_("a crest at or before the last measured point draws nothing",
    A._arc_extend_to(MEASURED_TO, CUT, FPS, crest_frame=299.0) is None,
    "the ball had already turned; there is nothing honest to add")
ok_("a crest that is not a number is ignored, not fatal",
    A._arc_extend_to(MEASURED_TO, CUT, FPS, crest_frame="soon") == CUT)

# ── THE RECORD SAYS WHICH BOUND WON ───────────────────────────────
#
# "A number to raise, not a mystery to re-produce against."
_r = A._arc_extend_record(MEASURED_TO, CUT, CUT, FPS)
ok_("reaching the cut is recorded as reaching the cut",
    _r["reached_the_cut"] is True and _r["capped_by"] == "the cut")
ok_("...with how much was carried", _r["frames"] == 60
    and abs(_r["sec"] - 1.0) < 1e-9)
_r = A._arc_extend_record(MEASURED_TO, 330, CUT, FPS, crest_frame=330.5)
ok_("a crest-bounded carry says so",
    _r["reached_the_cut"] is False and _r["capped_by"] == "its own crest",
    "got %r" % (_r["capped_by"],))
_r = A._arc_extend_record(MEASURED_TO, 320, CUT, FPS)
ok_("a clock-bounded carry still blames the clock",
    _r["capped_by"] == "TRACER_ARC_EXTEND_SEC")

# ── THE CONTINUATION STOPS CLIMBING WHEN THE BALL WOULD ───────────
#
# The hand-plotted branch carries the operator's own arc on by the
# speed and curvature of the frames just drawn. Same danger, same
# bound, read off the same curve.
def _climb(n, a=0.0):
    """A drawn arc going up and right; `a` bends it back down."""
    return [(100 + i, 400 + 6 * i, 600 - 12 * i + a * i * i)
            for i in range(n)]


_cont = A._arc_continuation(_climb(12), 200, 1920, 1080)
ok_("a still-climbing arc is carried on", len(_cont) > 0)
ok_("...and keeps climbing", _cont[-1][2] < _cont[0][2],
    "y must keep decreasing on a ball going up")

# The same arc, already bending over: 12px/frame of rise losing 1px of
# it per frame turns at u=6.
_turn = A._arc_continuation(_climb(12, a=1.0), 200, 1920, 1080)
ok_("an arc that would turn over is stopped at the turn",
    len(_turn) < len(_cont),
    "carried %d frames, against %d for the climbing one"
    % (len(_turn), len(_cont)))
ok_("...and never draws the descent",
    all(_turn[i][2] <= _turn[i - 1][2] + 1 for i in range(1, len(_turn))),
    "y rising again is the sweep this exists to prevent: %r"
    % ([p[2] for p in _turn[-4:]],))

# ── THE CAP IS NO LONGER THE THING DOING THE WORK ─────────────────
ok_("the carry reaches a second past the measurement",
    A.TRACER_ARC_EXTEND_SEC >= 1.0,
    "#2170's gap was almost a full second; a cap below it cannot close it")
ok_("...and is still a backstop, not an invitation",
    A.TRACER_ARC_EXTEND_SEC <= 4.0)

_src = (ROOT / "backend" / "app" / "services" / "ai_tracer.py").read_text()
ok_("the fitted branch bounds itself by the parabola it samples",
    "_crest = _quad_crest_frame(y_coef[0], y_coef[1])" in _src)
ok_("...and passes it to the bound",
    "crest_frame=_crest" in _src)
ok_("the continuation bounds itself by the curve it samples",
    "_crest_u = _quad_crest_frame(cy[2], cy[1])" in _src)
ok_("apex-truncated lines are still never carried on",
    "if not _apex_stopped:" in _src,
    "that safeguard is about a plateau faking a descent and must stand")
ok_("this is still not the extender",
    "THIS IS NOT THE EXTENDER" in _src and "_extend_to_target" in _src,
    "nothing here re-aims the curve or consults a second model")

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
