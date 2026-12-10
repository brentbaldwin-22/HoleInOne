#!/usr/bin/env python3
"""The tee tracer is still moving when we cut to the green.

THE COMPLAINT. "The tee tracer stops moving just a split second
before we cut to the green."

THE CAUSE. `TRACER_PACE` ran the drawn tip 20% ahead of the ball, so
it reached the end of the curve at 1/1.2 of the way through the
flight and then held there. `_ease_reveal` had said so all along, in
as many words: "a pace that would run past the end finishes early and
holds, which is the honest consequence of asking for it." On a
three-second tee half that hold is about half a second of frozen
line while the clip plays on.

Running ahead was never the goal. It was a way of covering the arc
before a cut that arrives too soon, and the right amount depends
entirely on when the cut is -- which the caller knew and the
schedule never asked. So it asks: `arrive_by`.

NOT THE EXTENDER. The operator's standing rule is that a plotted
line ends where the plotting ended, and this keeps it. The curve is
untouched; only how much of it is uncovered per frame changes. Where
the cut lands after the last plotted point the schedule still stops
at that point -- slowing the tip to fill the time would put it
behind a ball still visible beside it, trading a line that stops
early for one that is wrong the whole way down.
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    # `%s` ON A TUPLE IS A FORMAT STRING, not a value: every check
    # here that passes one as its detail raised TypeError the moment
    # it failed, so the first real failure in this file killed the run
    # instead of naming itself. A test helper that dies reporting is
    # worse than one that reports nothing.
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % (detail,)))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
from app.services.ai_tracer import (  # noqa: E402
    TRACER_PACE, TRACER_PACE_FLOOR, _tip_reveal_schedule,
    render_tracer_video,
)

N = 180


def flight(n=N, f0=100):
    """A rising-then-falling flight, one sample a frame."""
    out = []
    for i in range(n):
        t = i / float(n - 1)
        out.append((f0 + i, int(60 + 900 * t),
                    int(600 - 1400 * t + 1300 * t * t)))
    return out


SM = flight()
ANCH = SM[::20] + [SM[-1]]
F0, FEND = int(SM[0][0]), int(SM[-1][0])


def full_at(counts):
    """How many frames in the tip first covers the whole curve."""
    for i, c in enumerate(counts):
        if c >= len(SM):
            return i
    return None


# ── THE DISCRIMINATOR ─────────────────────────────────────────────
#
# A test for the fix is worth nothing if it also passes on the bug,
# so this one pins the bug. If it starts failing, the unfitted
# default stopped overshooting and every assertion below has quietly
# stopped proving anything.
_f, _l, _c = _tip_reveal_schedule(SM, ANCH)
_span = _l - _f
_at = full_at(_c)
ok_("left to the fixed pace the tip arrives early and holds",
    _at is not None and _at < _span * 0.95,
    "full at %s of %s" % (_at, _span))
ok_("...which is what a pace above 1.0 asks for", TRACER_PACE > 1.0,
    TRACER_PACE)

# ── THE FIX ───────────────────────────────────────────────────────
_f, _l, _c = _tip_reveal_schedule(SM, ANCH, arrive_by=FEND)
_at = full_at(_c)
ok_("told where the cut is, the tip gets there",
    _at is not None and (_l - _f) - _at <= 2,
    "full at %s of %s" % (_at, _l - _f))

# ── NOTHING IS DRAWN PAST THE LAST PLOTTED POINT ──────────────────
_late_ok, _why = True, ""
for _late in (FEND + 1, FEND + 60, FEND + 600):
    _f, _l, _c = _tip_reveal_schedule(SM, ANCH, arrive_by=_late)
    if _l != FEND or len(_c) != FEND - _f + 1 or max(_c) > len(SM):
        _late_ok, _why = False, "arrive_by=%d gave last=%d" % (_late, _l)
        break
ok_("a cut after the flight does not stretch the line past it",
    _late_ok, _why)
ok_("...because the tip is never paced slower than the ball",
    TRACER_PACE_FLOOR >= 1.0, TRACER_PACE_FLOOR)

# ── A CUT BEFORE THE FLIGHT ENDS ──────────────────────────────────
#
# The pace may rise to the TRACER_PACE ceiling and no further, so an
# early cut is reached with the tip still travelling rather than the
# line yanked to full length to meet it.
_f, _l, _c = _tip_reveal_schedule(SM, ANCH, arrive_by=F0 + 140)
_at = full_at(_c)
ok_("an early cut finds the tip still moving",
    _at is None or _f + _at >= F0 + 140,
    "full at frame %s, cut at %d" % (None if _at is None else _f + _at,
                                     F0 + 140))

# ── INVARIANTS ────────────────────────────────────────────────────
_mono = True
for _a in (None, 260, FEND, FEND + 200):
    _, _, _c = _tip_reveal_schedule(SM, ANCH, arrive_by=_a)
    if _c != sorted(_c) or _c[-1] != len(SM) or max(_c) > len(SM):
        _mono = False
        break
ok_("the reveal only ever moves forward, and stops at the last point",
    _mono)

_a = _tip_reveal_schedule(SM, ANCH, pace=1.0)[2]
_b = _tip_reveal_schedule(SM, ANCH, pace=1.0, arrive_by=10_000)[2]
ok_("a caller that names its own pace is not overridden", _a == _b)

# ── THE BUG THE FIX NEARLY SHIPPED WITH ───────────────────────────
#
# Pacing the reveal to the cut is dead code unless the renderer is
# told where the cut is -- and production does not render a video at
# all. It asks `render_tracer_video` for the tracer's LAYERS and
# composites them itself, in one pass. Those call sites passed no
# `write_end`, so the first cut of this fix changed the comparison
# tools and left the produced clip exactly as it was. A fix that
# reads like a result.
#
# `write_end` writes no frames on a layers-only call -- the frame
# loop it bounds is past the layers-only return. It is read for one
# thing there, the arrival, which is why every such call carries it.
_ADMIN = ROOT / "backend" / "app" / "routers" / "admin.py"
_tree = ast.parse(_ADMIN.read_text())
_bad = []
for _node in ast.walk(_tree):
    if not isinstance(_node, ast.Call):
        continue
    _name = (getattr(_node.func, "id", None)
             or getattr(_node.func, "attr", None))
    if _name != "render_tracer_video":
        continue
    _kw = {k.arg for k in _node.keywords if k.arg}
    if "layers_only" in _kw and "write_end" not in _kw:
        _bad.append(_node.lineno)
ok_("every layers-only render is told where the cut is",
    not _bad, "admin.py line(s) %s" % _bad)

# ── ONE ROUNDING, SO THE TWO CANNOT DISAGREE ──────────────────────
from app.routers.admin import _cut_frame  # noqa: E402

ok_("the cutover frame is one function",
    _cut_frame(1.0, 2.0, 60.0) == 180 and _cut_frame(0.5, 0.25, 30.0) == 22,
    (_cut_frame(1.0, 2.0, 60.0), _cut_frame(0.5, 0.25, 30.0)))

_hand = []
for _node in ast.walk(_tree):
    if not isinstance(_node, ast.keyword) or _node.arg != "write_end":
        continue
    _src = ast.dump(_node.value)
    if ("tee_dur" in _src or "tee_video_dur" in _src) \
            and "_cut_frame" not in _src:
        _hand.append(ast.unparse(_node.value))
ok_("...and nobody rounds the cutover by hand", not _hand, _hand)

# ── THE WHOLE CHAIN, THROUGH THE REAL ENTRY POINT ─────────────────
#
# Everything above tests the schedule, or reads the source. This
# calls what production calls, the way production calls it -- layers
# only, no recording opened -- and asks the closure the compositor
# asks: how much of the line is up on this frame.
#
# `visible_count` is clamped by the drawing, so the number can read
# past the point count; what matters is whether it is still RISING
# in the last third of a second before the cut.
_PTS = [{"frame": f, "found": True, "x": float(x), "y": float(y)}
        for f, x, y in SM]
_LATE, _LAST = FEND - 19, FEND - 4   # 0.32s and 0.07s before the cut


def _vc(write_end, whole=False):
    # WITH THE REVEAL ASKED FOR. The shipped default draws the whole
    # arc from the start (TRACER_FULL_ARC, "can we just draw the full
    # arc on both tee and green view"), under which nothing grows into
    # anything and every question below would answer the same way.
    # The pacing still exists and still has to be right -- the switch
    # is there to be flipped back -- so this names the mode it is
    # about instead of inheriting one.
    import app.services.ai_tracer as _AI
    _was = _AI.TRACER_FULL_ARC
    try:
        _AI.TRACER_FULL_ARC = whole
        _r = render_tracer_video(
            None, None, (60.0, 600.0), F0, _PTS, layers_only=True,
            size_hint=(1280, 720, 60.0), rest_verified=True,
            write_end=write_end)
        if not _r.get("ok"):
            return None
        _f = _r["visible_count"]
        return _f(_LATE), _f(_LAST), int(_r.get("points") or 0)
    finally:
        _AI.TRACER_FULL_ARC = _was


_before = _vc(None)
_after = _vc(FEND)
ok_("through the renderer: unfitted, the line is frozen before the cut",
    _before is not None and _before[0] == _before[1], _before)
ok_("through the renderer: fitted, it is still growing into the cut",
    _after is not None and _after[0] < _after[1], _after)
ok_("...and the fit is what changed it", _before != _after,
    (_before, _after))
# AND UNDER WHAT SHIPS, neither of them grows, because both are
# already complete. The pacing above is machinery held in reserve;
# this is what an operator actually sees.
# Measured against ITS OWN render's point count, not against the
# paced one's: two renders are two line-fits, and comparing a count
# from one against a count from the other compares two things that
# were never promised to be the same length.
_whole = _vc(FEND, whole=True)
ok_("with the whole arc drawn, both frames show all of it",
    _whole is not None and _whole[2] > 0
    and _whole[0] == _whole[1] == _whole[2], _whole)

# ── WHICH OF THE TWO REASONS A LINE STILL FREEZES ─────────────────
#
# Re-pacing closes the hold the pace opened. It cannot close the one
# left when the plotted points run out before the cutover, because
# the line ends where the plotting ended -- that is a cut to move,
# not a pace to fit. The report has to separate them or the operator
# sees one symptom and cannot tell which they are looking at.
def _reveal(write_end):
    _r = render_tracer_video(
        None, None, (60.0, 600.0), F0, _PTS, layers_only=True,
        size_hint=(1280, 720, 60.0), rest_verified=True,
        write_end=write_end)
    return (_r or {}).get("reveal")


_rv_fit = _reveal(FEND)
_rv_unfit = _reveal(None)
_rv_late = _reveal(FEND + 61)
ok_("the report says when the line stops growing",
    _rv_fit and _rv_fit["last_point_frame"] == FEND
    and _rv_fit["cut_at_frame"] == FEND, _rv_fit)
ok_("...and fitting the pace shrinks the hold it measures",
    _rv_fit and _rv_unfit
    and _rv_fit["full_at_frame"] > _rv_unfit["full_at_frame"],
    (_rv_unfit["full_at_frame"], _rv_fit["full_at_frame"]))
ok_("a cut past the last plotted point still reports its own hold",
    _rv_late and _rv_late["holds_frames"] >= 60, _rv_late)

ok_("the hold is reported in the units the complaint used",
    _rv_fit and _rv_fit["holds_sec"] is not None
    and abs(_rv_fit["holds_sec"]
            - _rv_fit["holds_frames"] / 60.0) < 0.002, _rv_fit)
ok_("...and it names the cause it cannot fix",
    _rv_fit and _rv_fit["points_end_early"] is False
    and _rv_late and _rv_late["points_end_early"] is True,
    (_rv_fit and _rv_fit["points_end_early"],
     _rv_late and _rv_late["points_end_early"]))


# ── AND IT HAS TO REACH THE SCREEN ────────────────────────────────
#
# The produce report copies a WHITELIST of keys out of each
# pipeline's own report, so a number added to the pipeline and not to
# that list exists and is invisible -- which is how this whole item
# started. Measuring something and not showing it is the same bug
# twice.
_SW_ROW = ROOT / "backend" / "app" / "routers" / "admin.py"
_whitelisted = False
for _node in ast.walk(ast.parse(_SW_ROW.read_text())):
    if not isinstance(_node, ast.Dict):
        continue
    _keys = [k.value for k in _node.keys
             if isinstance(k, ast.Constant) and isinstance(k.value, str)]
    if "pipeline" in _keys and "style" in _keys:
        _whitelisted = "reveal" in _keys
        break
ok_("the per-swing report carries the reveal", _whitelisted)

_JSX = ROOT / "frontend" / "src" / "pages" / "AdminProduction.jsx"
_jsx = _JSX.read_text()
ok_("...and the screen reads it", "sw.reveal" in _jsx)

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
