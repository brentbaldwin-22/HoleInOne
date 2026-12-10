#!/usr/bin/env python3
"""The tip finishes moving on the last tee frame, not before it.

"there is still the slight pause on the ascent tracer before we cut...
are the ascent and descent mappings (the mappings that are drawn)
going just a little too fast? should we slow them down? we know our
cut frames so the mappings need to go to the last tee frame."

WHERE THE PAUSE CAME FROM. `_tip_reveal_schedule` returns
(first_frame, last_frame, counts) and `last_frame` is the arc's OWN
last frame -- `_visible_count` shows the whole curve from it on. Where
the cut comes later than that, the tip arrives at the end of the line
and the line is then static for the rest of the tee half. Measured on
a synthetic front-loaded ascent: 0.35s on a cut 21 frames late, 1.02s
on one 61 frames late -- the two holds reported from the field, in
those words.

AND WHY REDUCING THE PACE DOES NOT FIX IT. `TRACER_PACE_FLOOR` stops
the pace going below 1.0, but even with the floor gone the schedule's
frames still end at the arc's last frame: `_ease_reveal` would uncover
only `pace x total` of the curve by then and the forced final count
would make the tip jump the remainder in one frame. The span itself
has to be stretched.

NOTHING IS EXTENDED AND NOTHING IS REDRAWN. Same samples, same curve,
same first and last count -- only the frame each count lands on moves.

    python3 tools/reveal_reaches_cut_test.py
"""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.services.ai_tracer as T  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


# ── A FRONT-LOADED ASCENT, WHICH IS THE SHAPE THAT SHOWS THIS ─────
#
# Constant px/frame would hide it: the whole point is that the samples
# bunch at the crest, so a tip paced on the ball's own progress gets
# there early and has nothing left to do. sin() from 0 to pi/2 gives
# big steps off the tee and near-zero ones at the top, which is what
# the lens does to a ball flying away from it.
def fixture(n=120):
    pts = []
    for f in range(n):
        t = f / float(n - 1)
        pts.append((f, int(200 + 900 * math.sin(t * math.pi / 2)),
                    int(700 - 600 * math.sin(t * math.pi / 2))))
    return pts


SAMPLES = fixture()
ANCHORS = [SAMPLES[j] for j in (0, 10, 25, 45, 70, 100, 119)]
LINE_END = SAMPLES[-1][0]


def sched(cut):
    return T._tip_reveal_schedule(SAMPLES, ANCHORS, arrive_by=cut)


def done_at(cut):
    """The frame the tip first shows the whole curve."""
    first, last, counts = sched(cut)
    for i, c in enumerate(counts):
        if c >= len(SAMPLES):
            return first + i
    return last


# ── THE CUT LANDS WHERE THE LINE ENDS: NOTHING TO DO ──────────────
ok_("a cut on the line's last frame still finishes there",
    done_at(LINE_END) == LINE_END,
    "got %r, want %r" % (done_at(LINE_END), LINE_END))

# ── THE CUT IS LATER: THE REVEAL IS PLAYED SLOWER TO REACH IT ─────
for _late, _secs in ((21, 0.35), (61, 1.02)):
    _cut = LINE_END + _late
    _d = done_at(_cut)
    ok_("a cut %d frames past the line is still reached (%.2fs of hold "
        "before)" % (_late, _secs),
        abs(_d - _cut) <= 2,
        "the tip finished at %r and the clip runs to %r -- %d frames "
        "of a line that has stopped moving while the shot plays on"
        % (_d, _cut, _cut - _d))
    _first, _last, _counts = sched(_cut)
    ok_("  ...and the schedule says so, out to the cut",
        _last == _cut and len(_counts) == _cut - _first + 1,
        "last=%r counts=%d; `_visible_count` shows everything from "
        "`last` on, so a short span IS the hold" % (_last, len(_counts)))

# ── THE CUT IS EARLIER: UNTOUCHED ─────────────────────────────────
#
# That case was already right -- the pace is raised just enough to
# cover the arc by the cut -- and this must not disturb it.
_early = LINE_END - 30
_f, _l, _c = sched(_early)
ok_("a cut BEFORE the line's end is left to the pace, as it was",
    _l == LINE_END,
    "got %r; stretching a span that is already too long would slow a "
    "tip that is late already" % (_l,))
ok_("  ...and it still covers the arc by then",
    _c[_early - _f] >= len(SAMPLES) - 2,
    "got %r of %r" % (_c[_early - _f], len(SAMPLES)))

# ── AND THE STRETCH IS BOUNDED ────────────────────────────────────
#
# A tip stretched without limit falls behind a ball that is still big
# and obvious just off the tee. Past the bound it arrives early and
# holds the rest, which is the honest consequence of a cut that far
# from the line.
_absurd = LINE_END + 600
_fa, _la, _ca = sched(_absurd)
ok_("an absurdly distant cut does not make the tip crawl",
    _la < _absurd,
    "stretched to %r: the ball off the tee would be most of the way "
    "up while the line is barely moving" % (_la,))
ok_("  ...and it is stretched as far as the bound allows",
    _la > LINE_END,
    "got %r, no stretch at all" % (_la,))
_ratio = (_la - _fa) / float(LINE_END - _fa)
ok_("  ...which is the documented bound",
    abs(_ratio - T.TRACER_REVEAL_STRETCH_MAX) < 0.02,
    "stretched %.3fx, bound is %.3f" % (_ratio, T.TRACER_REVEAL_STRETCH_MAX))
ok_("the bound leaves the worst reported hold fully covered",
    T.TRACER_REVEAL_STRETCH_MAX >= 1.52,
    "the 1.02s case needs 1.51x; at %r it would still hold"
    % (T.TRACER_REVEAL_STRETCH_MAX,))

# ── NOTHING IS EXTENDED, NOTHING IS REDRAWN ───────────────────────
_cut = LINE_END + 61
_f, _l, _c = sched(_cut)
ok_("the counts never exceed the samples there are",
    max(_c) == len(SAMPLES) and min(_c) >= 0,
    "a count past the end would be a tracer drawn past its last point")
ok_("the counts only ever ascend",
    all(_c[i] >= _c[i - 1] for i in range(1, len(_c))),
    "a tip that goes backwards is a tracer rewinding")
ok_("the tip still starts where the line starts",
    _f == SAMPLES[0][0], "got %r" % (_f,))
ok_("and the curve itself is not touched",
    len(SAMPLES) == 120 and SAMPLES[-1][0] == LINE_END,
    "the schedule is told which samples to uncover and when; it does "
    "not get to add any")

# ── THE SHAPE SURVIVES THE STRETCH ────────────────────────────────
#
# Played slower, not re-timed: the ascent still comes off the tee
# faster than it crosses the crest. Flattening it to a constant rate
# would fix the hold and lose the strike.
# IN PIXELS, NOT IN INDICES, which is the same lesson `_ease_reveal`
# records: "Index and distance are not proportional -- the samples
# bunch up at the crest." One sample per frame means the index advance
# is about one per frame everywhere, so counting indices says nothing
# about whether the tip is moving.
_cum = [0.0]
for j in range(1, len(SAMPLES)):
    _cum.append(_cum[-1] + math.hypot(
        float(SAMPLES[j][1]) - float(SAMPLES[j - 1][1]),
        float(SAMPLES[j][2]) - float(SAMPLES[j - 1][2])))
_half = len(_c) // 2
_early_px = _cum[_c[_half] - 1] - _cum[_c[0] - 1]
_late_px = _cum[_c[-1] - 1] - _cum[_c[_half] - 1]
ok_("the first half of the reveal still covers more of the ARC than "
    "the second",
    _early_px > _late_px * 1.5,
    "%.0fpx vs %.0fpx -- a golf shot is front-loaded on screen and a "
    "reveal that is not reads as the ball speeding up at the top"
    % (_early_px, _late_px))

# ── AND THE CALLER STILL HANDS IT THE CUT ─────────────────────────
SRC = (ROOT / "backend" / "app" / "services" / "ai_tracer.py").read_text()
ok_("the renderer passes the last frame it writes as the cut",
    "arrive_by=write_end" in SRC,
    "without it there is no cut to reach and the hold comes back")

# ── AND THE SLACK IS SPENT WHERE NOBODY CAN SEE IT ────────────────
#
# A stretch spread evenly runs the tip at the same fraction of the
# ball's speed the whole way, the half-second off the tee included --
# where the ball is big, fast and right there to be compared against.
# "the tee tracer is moving just a little too slow."
#
# The time map is tilted instead: u -> u + B*u*(1-u), slope 1+B at the
# start and 1-B at the end, same endpoints. The tip leaves the tee at
# the pace it had before the stretch existed and gives the frames back
# at the crest, where the ball is a few pixels doing about one of them
# a frame and nobody can tell a lingering reveal from a lingering ball.
def px_profile(cut):
    """Curve length covered per output frame."""
    _f, _l, _c = sched(cut)
    return [_cum[max(_c[i] - 1, 0)] - _cum[max(_c[i - 1] - 1, 0)]
            for i in range(1, len(_c))]


_BALL = sum(_cum[i] - _cum[i - 1] for i in range(1, 11)) / 10.0
_CUT125 = LINE_END + 30      # a 1.25x stretch on this fixture

_bias_was = T.TRACER_REVEAL_FRONT_BIAS
try:
    T.TRACER_REVEAL_FRONT_BIAS = 0.0
    _even = sum(px_profile(_CUT125)[:10]) / 10.0
    T.TRACER_REVEAL_FRONT_BIAS = _bias_was
    _tilt = sum(px_profile(_CUT125)[:10]) / 10.0
finally:
    T.TRACER_REVEAL_FRONT_BIAS = _bias_was

ok_("spread evenly, the tip leaves the tee behind the ball",
    _even < _BALL * 0.9,
    "%.1f px/frame against the ball's %.1f -- if this stops being "
    "true the tilt below is not being measured against anything"
    % (_even, _BALL))
ok_("tilted, it leaves at about the ball's own pace",
    0.95 <= _tilt / _BALL <= 1.10,
    "%.1f px/frame against the ball's %.1f (%.2fx)"
    % (_tilt, _BALL, _tilt / _BALL))
ok_("...which is faster than the even spread, not slower",
    _tilt > _even * 1.15, "%.1f vs %.1f" % (_tilt, _even))
ok_("...and it still arrives exactly on the cut",
    abs(done_at(_CUT125) - _CUT125) <= 2,
    "a tilt that moved the arrival would have traded the hold back")

_p = px_profile(_CUT125)
ok_("the slack comes back at the crest, where the ball is crawling",
    sum(_p[-10:]) / 10.0 < sum(_p[:10]) / 10.0,
    "the tilt has to cost somewhere; the crest is the one place a "
    "slower reveal is indistinguishable from a slower ball")
ok_("the bound is a constant, not a power",
    0.0 <= T.TRACER_REVEAL_FRONT_BIAS <= 1.0,
    "a power law's slope at zero is unbounded and the first frames "
    "off the tee can least afford a surprise")
ok_("...and zero restores the even spread",
    "_bias * _u * (1.0 - _u)" in SRC,
    "the tilt must be switchable off to the behaviour it replaced")

# ── AND THE TWO LOGS THAT MISREPORTED IT ──────────────────────────
#
# Both were read off this clip and both said something the clip did
# not do, which is a day spent in the half of the code that worked.
#
#   "tip timing remapped over N frames at pace 1.20" -- the ceiling
#   the fitting STARTS from, printed as though it were the pace. The
#   schedule lowers it to reach a late cut and stretches its span to
#   reach a later one; no clip has ever simply run at 1.20.
#
#   "the clip cuts to the green before the line runs out" -- a fixed
#   string on a branch that cannot produce any other, printed on the
#   clip where the line ended 61 frames BEFORE the cut.
ok_("the reveal log reports where the tip got, not the ceiling",
    'f"frames, tip reaches "' in SRC
    and "at pace {TRACER_PACE:.2f}" not in SRC,
    "printing the constant made every clip look like it ran 20% ahead")
ok_("the tail reason measures its second clause",
    '"a tracer is not extended past the last frame the "' in SRC
    and "the line's last point is frame %d and " in SRC
    and '"before the line runs out")' not in SRC,
    "a fixed string cannot be wrong about a clip it never looked at, "
    "and cannot be right either")
ok_("...and names the stretch where that is what happened",
    "so the reveal is " in SRC and "stretched over the %d frames " in SRC)

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
