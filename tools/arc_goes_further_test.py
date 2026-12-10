#!/usr/bin/env python3
"""The drawn arc keeps being drawn until the cut.

"Just have the draw arc go further."

Re-pacing the reveal (tracer_arrives_at_cut_test) stopped the line
FREEZING before the cut, but it cannot help where the points run out
before the cut does: there is no more line to uncover. So the arc is
carried on.

NOT THE EXTENDER, AND THE DIFFERENCE IS THE WHOLE ARGUMENT.
`_extend_to_target` carried the curve toward where the OTHER camera
said the ball came down -- a different endpoint -- and on #2074 and
#2071 it bent the line right in its last half second, on swings the
operator had plotted themselves. "We should never use the extender."

This reads the speed and curvature off the frames just drawn and
keeps going. Nothing is re-aimed: the two checks that matter here are
that the continuation follows the arc's own curve to within a
pixel or two, and that moving the marked target does not move it at
all.

BOUNDED THREE WAYS: never past the cut, never more than
TRACER_ARC_EXTEND_SEC, and never past an apex that apex-truncation
chose -- that safeguard is about a plateau of marks faking a descent
and has nothing to do with this.
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
from app.services.ai_tracer import (  # noqa: E402
    ARC_READ_FRAMES, TRACER_ARC_EXTEND_SEC, _arc_continuation,
    _arc_extend_to, render_tracer_video,
)

W, H, FPS = 1920, 1080, 60.0
F0, NF = 100, 120
FEND = F0 + NF - 1            # f219, the last plotted frame
BALL = (300.0, 900.0)


def truth(f):
    """A plotted arc that ends mid-frame, still climbing."""
    t = (f - F0) / float(NF - 1)
    return (300 + 700 * t, 900 - 1000 * t + 400 * t * t)


def plot(manual=True, every=None):
    out = []
    for i in range(NF):
        f = F0 + i
        x, y = truth(f)
        out.append({"frame": f, "found": True, "x": x, "y": y,
                    "manual": manual and not (every and i % every == 0)})
    return out


MAN = plot()                   # all manual -> Catmull-Rom branch
MIX = plot(every=7)            # plotted + MOG2 dots -> fitted branch


def render(pts, write_end, **kw):
    return render_tracer_video(
        None, None, BALL, F0, pts, layers_only=True,
        size_hint=(W, H, FPS), rest_verified=True,
        write_end=write_end, **kw)


# ── IT GOES FURTHER, ON BOTH BRANCHES ─────────────────────────────
#
# A hand-plotted flight draws a Catmull-Rom spline through the
# operator's points; a plot with so much as one MOG2 dot beside it
# goes through the parabola fit instead. #2071 swing 1002 was exactly
# that case, and it is how the first version of the earlier fix came
# to change nothing the operator could see.
for _name, _pts in (("hand-plotted", MAN), ("plotted + MOG2", MIX)):
    _r = render(_pts, FEND + 21)
    _ae = _r.get("arc_extended")
    ok_("%s: the arc is carried to the cut" % _name,
        _ae is not None and _ae["reached_the_cut"] is True
        and _r["frame_range"][1] >= FEND + 20,
        (_ae, _r.get("frame_range")))

# ── AND NOT ONE FRAME PAST IT ─────────────────────────────────────
for _name, _pts in (("hand-plotted", MAN), ("plotted + MOG2", MIX)):
    _r = render(_pts, FEND + 10)
    ok_("%s: it stops at the cut, not past it" % _name,
        _r["frame_range"][1] <= FEND + 10, _r.get("frame_range"))

# ── WHAT BOUNDS IT WHEN THE CUT IS MILES AWAY ─────────────────────
#
# THIS FIXTURE'S ARC CRESTS 0.50s PAST ITS LAST PLOTTED POINT --
# y(t) = 900 - 1000t + 400t^2 turns at t=1.25, which is f248.8, 29.8
# frames after f219 at 60fps. That is worth saying out loud, because
# TRACER_ARC_EXTEND_SEC used to BE 0.5: the cap was this fixture's
# crest, generalised into a global constant and applied to shots whose
# crest is nowhere near. #2170 was one of those -- the line stopped
# almost a full second before the cut with the ball still climbing.
#
# The crest is bounded directly now, so on this fixture the answer is
# unchanged (it still stops at ~f249) and the REASON is no longer a
# coincidence. What this asserts is that the record names the bound
# that actually bound it.
_cap_fr = int(round(TRACER_ARC_EXTEND_SEC * FPS))
_CREST_F = F0 + (1000.0 / 800.0) * (NF - 1)      # f248.8
for _name, _pts in (("hand-plotted", MAN), ("plotted + MOG2", MIX)):
    _r = render(_pts, FEND + 600)
    _ae = _r.get("arc_extended")
    ok_("%s: a far cut does not let the arc run away" % _name,
        _ae is not None and _ae["frames"] <= _cap_fr
        and _ae["reached_the_cut"] is False, _ae)
    ok_("%s: ...and it names the bound that stopped it" % _name,
        _ae is not None and _ae["capped_by"] in (
            "TRACER_ARC_EXTEND_SEC", "its own crest", "its own curve"), _ae)
    # WHICHEVER IT NAMES HAS TO BE TRUE OF THE NUMBERS. A record that
    # blames the clock for a line the curve stopped is worse than no
    # record -- it sends somebody to raise a number that was never
    # reached. The two branches stop themselves differently: the fitted
    # one is bounded at its parabola's vertex before it draws, the
    # hand-plotted one breaks at its own vertex while drawing.
    if _ae and _ae["capped_by"] == "TRACER_ARC_EXTEND_SEC":
        ok_("%s: ...and the clock really is what it ran into" % _name,
            _ae["frames"] == _cap_fr,
            "claims the clock at %d frames, but the cap is %d"
            % (_ae["frames"], _cap_fr))
    else:
        ok_("%s: ...and it stopped short of what it was allowed" % _name,
            _ae is not None and _ae["frames"] < _cap_fr,
            "claims the curve stopped it, but it ran the full %d frames"
            % _cap_fr)
    # AND THE WHOLE POINT: never past the top of the climb. Both
    # branches stop at the vertex of the curve THEY are drawing, which
    # is fitted from sampled points and so is not the analytic vertex
    # of the fixture -- near it, never past the drawn line turning.
    ok_("%s: ...and it is somewhere near the top of the climb" % _name,
        _ae is not None and abs(_ae["drawn_to_frame"] - _CREST_F) <= 8.0,
        "stopped at f%s; this arc crests at f%.1f"
        % ((_ae or {}).get("drawn_to_frame"), _CREST_F))

# ── NO CUT, NO CHANGE ─────────────────────────────────────────────
for _name, _pts in (("hand-plotted", MAN), ("plotted + MOG2", MIX)):
    _r = render(_pts, None)
    ok_("%s: with no cut to reach, nothing is added" % _name,
        _r.get("arc_extended") is None, _r.get("arc_extended"))
ok_("a cut at or before the last point adds nothing",
    _arc_extend_to(FEND, FEND, FPS) is None
    and _arc_extend_to(FEND, FEND - 30, FPS) is None)
ok_("the knob switches it off", TRACER_ARC_EXTEND_SEC > 0)

# ── IT FOLLOWS ITS OWN CURVE ──────────────────────────────────────
_drawn = [(f, int(round(truth(f)[0])), int(round(truth(f)[1])))
          for f in range(F0, FEND + 1)]
_cont = _arc_continuation(_drawn, FEND + _cap_fr, W, H)
_worst = max(((x - truth(f)[0]) ** 2 + (y - truth(f)[1]) ** 2) ** 0.5
             for f, x, y in _cont)
ok_("the continuation stays on the arc's own curve",
    len(_cont) > 0 and _worst < 8.0,
    "%d frames, worst %.2fpx" % (len(_cont), _worst))
# ...AND STOPS WHERE THE BALL WOULD STOP CLIMBING. This asked for
# exactly `_cap_fr` frames, which only held while the clock was the
# bound. Carried that far this arc goes over its vertex and comes back
# down the frame -- drawing a descent this camera never saw, which is
# the one thing a carried arc must never do.
ok_("...and stops at its own crest, not when the clock runs out",
    _cont[-1][0] < FEND + _cap_fr
    and abs(_cont[-1][0] - _CREST_F) <= 2.0,
    "ran to f%d of an allowed f%d; the arc crests at f%.1f"
    % (_cont[-1][0], FEND + _cap_fr, _CREST_F))
ok_("...so it never turns back down the frame",
    all(_cont[i][2] <= _cont[i - 1][2] for i in range(1, len(_cont))),
    "y rising again is the sweep: %r" % ([p[2] for p in _cont[-4:]],))
# A 1px wobble over 4 frames reads as a real acceleration, which is
# why this is a fit over ~20 frames and not a three-point difference.
ok_("...which needs a long enough read to beat pixel rounding",
    ARC_READ_FRAMES >= 15, ARC_READ_FRAMES)
_jump = ((_cont[0][1] - _drawn[-1][1]) ** 2
         + (_cont[0][2] - _drawn[-1][2]) ** 2) ** 0.5
ok_("it leaves the line exactly where the line stops", _jump < 12.0,
    "%.1fpx" % _jump)

# ── AND IT IS NOT AIMED ANYWHERE ──────────────────────────────────
#
# THE #2074 TEST. The extender's failure was not that it drew too
# far, it was that it drew toward something: "it bent the line right
# in its last half second, toward a landing the drawn arc had already
# answered." So move the marked landing to opposite corners and the
# continuation must not notice.
_a = render(MAN, FEND + 21, target_xy=(60.0, 1000.0), target_frame=FEND + 21)
_b = render(MAN, FEND + 21, target_xy=(1860.0, 80.0), target_frame=FEND + 21)
_pa = (_a.get("frame_range"), _a.get("arc_extended", {}).get("frames"))
_pb = (_b.get("frame_range"), _b.get("arc_extended", {}).get("frames"))
ok_("moving the marked landing does not move the continuation",
    _pa == _pb and _pa[1], (_pa, _pb))

_SRC = ROOT / "backend" / "app" / "services" / "ai_tracer.py"
_tree = ast.parse(_SRC.read_text())
_called = [
    n.lineno for n in ast.walk(_tree)
    if isinstance(n, ast.Call)
    and (getattr(n.func, "id", None)
         or getattr(n.func, "attr", None)) == "_extend_to_target"
]
ok_("and the old extender is still called by nobody", not _called,
    "ai_tracer.py line(s) %s" % _called)

# ── THE APEX SAFEGUARD IS NOT TOUCHED ─────────────────────────────
#
# Apex truncation stops an AUTO line at the parabola's vertex when
# marks plateau near the peak and the maths puts a phantom descent
# between them. Carrying the curve past that vertex would draw the
# exact descent it exists to withhold -- so a line that stopped
# there is not carried on, and only a line that stopped because the
# MEASURING stopped is.
_src = _SRC.read_text()
ok_("an apex-stopped line is not carried on",
    "_apex_stopped = render_end != last_kept_frame" in _src
    and "if not _apex_stopped:" in _src)

# ── GUARDS ON READING THE ARC ─────────────────────────────────────
ok_("too little arc to read a curvature off adds nothing",
    _arc_continuation(_drawn[-5:], FEND + 30, W, H) == [])
# A hole means the arc left the top of the frame and came back; the
# jump across it is not a velocity.
_gap = _drawn[:60] + [(f + 20, x, y) for f, x, y in _drawn[60:]]
_g = _arc_continuation(_gap, FEND + 20 + 30, W, H)
ok_("a hole in the arc is not differenced across",
    _g and all(int(q[0]) > _gap[-1][0] for q in _g), len(_g))
# The frame edge ends it: there is no re-entry to predict.
# Climbing 12px a frame and ending at y=4, one frame short of the
# top edge: the continuation has nowhere to go but out.
_up = [(f, 900, int(400 - 12 * (f - F0))) for f in range(F0, F0 + 34)]
_e = _arc_continuation(_up, F0 + 34 + 60, W, H)
ok_("it runs to the frame edge and stops",
    _e and all(0 <= q[1] < W and 0 <= q[2] < H for q in _e)
    and len(_e) < 60,
    "%d frames, last=%s" % (len(_e), _e[-1] if _e else None))
# An anchor already off the edge is not continued from: "clipping"
# from outside to outside returns a point that is still outside.
ok_("an arc whose last point is off-frame is not continued",
    _arc_continuation(
        [(f, 900, int(-200 - 12 * (f - F0))) for f in range(F0, F0 + 34)],
        F0 + 100, W, H) == [])

# ── AND IT HAS TO REACH THE SCREEN ────────────────────────────────
#
# The produce report copies a WHITELIST of keys out of each
# pipeline's report. The pacing fix went in with its number added to
# the pipeline and not to that list: measured, and invisible. Twice
# is a pattern, so it gets a check.
_ADMIN = ROOT / "backend" / "app" / "routers" / "admin.py"
_wl = False
for _node in ast.walk(ast.parse(_ADMIN.read_text())):
    if not isinstance(_node, ast.Dict):
        continue
    _keys = [k.value for k in _node.keys
             if isinstance(k, ast.Constant) and isinstance(k.value, str)]
    if "pipeline" in _keys and "style" in _keys:
        _wl = "arc_extended" in _keys
        break
ok_("the per-swing report carries the extension", _wl)
ok_("...and the screen reads it",
    "sw.arc_extended" in (ROOT / "frontend" / "src" / "pages"
                          / "AdminProduction.jsx").read_text())

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
