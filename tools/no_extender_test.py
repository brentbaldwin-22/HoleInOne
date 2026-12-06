#!/usr/bin/env python3
"""The tracer is never extended, and the cut comes off the two chains.

#2071 swing 1002, from the operator's own panel: impact f1140 at
60fps, an ascent plotted to f1425, a descent chain f793->f828 on the
green, and +11.04s between the cameras' clocks. Flight 5.84s --
4.75s of ascent, 0.50s across the gap, 0.58s of descent.

    "the cut should happen 1s before the descent chain that takes
     0.58s. So our entire flight time is 5.84s. So the tee/green cut
     should happen at 5.84-1.58 = 4.26s. It happens later than that
     and we have to use the extender which doesn't work."

TWO FAULTS, AND THE SECOND IS WHY THE FIRST SHOWED.

`manual_render` -- the branch that ends a line where the plotting
ends -- needs `n_auto_pts == 0`. A plot with so much as one MOG2 dot
beside it goes down the FITTED branch instead, where the manual marks
are pinned inside the fit and `_extend_to_target` still ran. So the
earlier fix did nothing for this swing: 282 plotted frames, MOG2
points as well, and the extender drew the last half second.

And the tee ran long enough to need it. The cutover was worked out
from `flight_sec` less a 1.5s lead, then held past that to the
landing, and the rule that pulls the tee back to meet the green was
inside `if green_path is not None` along with the rule that put the
green at the descent chain. The tee half ended 6.24s after the
strike against an ascent plotted to 4.75s -- a second and a half
with nothing left to draw.

So: nothing calls the extender, and the cutover is one number worked
out from the chains before anything can hold anything open.

    python3 tools/no_extender_test.py
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADMIN = ROOT / "backend/app/routers/admin.py"
TRACER = ROOT / "backend/app/services/ai_tracer.py"

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])

# ── 1. THE ARITHMETIC, FROM THE PANEL'S OWN NUMBERS ─────────────────
#
# Restated rather than imported, because it is inline in a produce
# that needs a database and two video files to call. What this pins
# is the ANSWER: 4.26s after the strike. A change to the lead, or to
# which chain the cut is measured from, has to come past it.
sys.path.insert(0, str(ROOT / "backend"))
from app.routers.admin import (  # noqa: E402
    D3_DESCENT_LEAD_SEC, D3_MIN_FOLLOW_THROUGH_SEC,
)

TEE_FPS = GREEN_FPS = 60.0
IMPACT_F = 1140
ASCENT_LAST_F = 1425
DESCENT_FIRST_F, DESCENT_LAST_F = 793, 828
DELTA = 11.04                      # tee = green + delta

t_impact = IMPACT_F / TEE_FPS                       # 19.00s tee
_descent_first = DESCENT_FIRST_F / GREEN_FPS        # 13.22s green
_cutover_green = max(0.0, _descent_first - D3_DESCENT_LEAD_SEC)
_cut_tee = _cutover_green + DELTA
_after_strike = _cut_tee - t_impact

_ascent_sec = (ASCENT_LAST_F - IMPACT_F) / TEE_FPS
_descent_sec = (DESCENT_LAST_F - DESCENT_FIRST_F) / GREEN_FPS
_gap_sec = (_descent_first + DELTA) - (ASCENT_LAST_F / TEE_FPS)
_flight = _ascent_sec + _gap_sec + _descent_sec

ok_("the flight is 5.84s off the two chains", abs(_flight - 5.84) < 0.02,
    "%.2fs" % _flight)
ok_("the green opens at 12.22s on its own clock",
    abs(_cutover_green - 12.22) < 0.01, "%.2fs" % _cutover_green)
ok_("which is a second before the green first sees the ball",
    abs((_descent_first - _cutover_green) - 1.0) < 1e-9)
ok_("the cut lands 4.26s after the strike",
    abs(_after_strike - 4.26) < 0.02, "%.2fs" % _after_strike)
# ...AND THAT IS WHY NO TAIL IS NEEDED. The cut is before the plotted
# ascent runs out, so the line is still being drawn when the view
# changes. This is the arithmetic the whole fix rests on.
ok_("the ascent is still being drawn when the view changes",
    _after_strike < _ascent_sec,
    "cut at %.2fs, ascent runs to %.2fs" % (_after_strike, _ascent_sec))
ok_("...by about half a second", abs((_ascent_sec - _after_strike)
                                     - 0.49) < 0.02,
    "%.2fs" % (_ascent_sec - _after_strike))
ok_("the user's own form of it agrees", abs((_flight - _descent_sec
                                             - D3_DESCENT_LEAD_SEC)
                                            - _after_strike) < 0.02,
    "5.84 - 0.58 - 1.00 = %.2f vs %.2f"
    % (_flight - _descent_sec - D3_DESCENT_LEAD_SEC, _after_strike))

# ── 2. NOTHING CALLS THE EXTENDER ───────────────────────────────────
#
# Over both files, by the AST: a call, not a mention. The function
# itself is left in place -- it is two hundred documented lines and
# deleting it is a different change -- so "is it referenced" would
# pass on its own definition and on the comments that explain why it
# is not used.
def _calls(path, name):
    out = []
    tree = ast.parse(path.read_text())
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            _id = (f.id if isinstance(f, ast.Name)
                   else f.attr if isinstance(f, ast.Attribute) else None)
            if _id == name:
                out.append(n.lineno)
    return out


ok_("the renderer never extends a line to a target",
    not _calls(TRACER, "_extend_to_target"),
    "called at %s" % _calls(TRACER, "_extend_to_target"))
ok_("...and neither does the shape editor behind it",
    not _calls(ADMIN, "_extend_to_target"),
    "called at %s" % _calls(ADMIN, "_extend_to_target"))
# BOTH BRANCHES, SAID SEPARATELY. The manual branch was fixed first
# and the fitted one was the branch this swing actually took, so a
# check that only counts calls across the file would have passed the
# day the bug was reported.
_src = TRACER.read_text()
_man = _src.index("manual_render = True")
_fit = _src.index("\n    if fit is not None:")
ok_("the hand-plotted branch draws no tail",
    "_extend_to_target(" not in _src[_man:_fit])
ok_("the fitted branch draws no tail either",
    "_extend_to_target(" not in _src[_fit:])

# ── 3. THE CUTOVER IS ONE NUMBER, BEFORE THE HOLD ───────────────────
_asrc = ADMIN.read_text()
_i_cut = _asrc.find("_cutover_green = None")
_i_hold = _asrc.find("# HOW LONG TO HOLD THE TEE SHOT ON SCREEN.")
# THE CUTOVER'S OWN LINE, which has since stopped being a sum: the
# green instant is carried to the tee clock through real time now,
# so the anchor is the call rather than the addition it replaced.
#
# ...AND INSIDE THE PRODUCE, not wherever in the module the string
# happens to appear first. A whole-file `find` started matching the
# comparison diagnostic's own copy of the same conversion, four
# hundred lines of a different function away, and reported the
# cutover as unguarded in a produce where it is guarded.
_fn_src = _asrc[_asrc.index("def _d3_fast_produce("):]
_fn_src = _fn_src[:_fn_src.index("\ndef ", 10)]
_i_clamp = _asrc.index("def _d3_fast_produce(") + _fn_src.index(
    "_cut_tee, _ = _d3_green_to_tee(")
ok_("the cutover is worked out from the descent chain", _i_cut > 0)
ok_("...before anything holds the tee open", 0 < _i_cut < _i_hold,
    "cutover at %d, hold at %d" % (_i_cut, _i_hold))
ok_("...and the tee half is cut to it", _i_clamp > _i_cut)
# THE GATE THAT HID IT. `if green_path is not None` around the rule
# that pulls the tee back is what let a swing with no green half run
# the tee past the end of the flight.
_gate = _asrc[max(0, _i_clamp - 400):_i_clamp]
ok_("the tee is cut to it even with no green half rendered",
    "_cutover_green is not None or green_path is not None" in _gate,
    "still gated on green_path alone")
ok_("and a tee half is never shorter than the follow-through",
    "D3_MIN_FOLLOW_THROUGH_SEC) - t0" in _asrc
    and float(D3_MIN_FOLLOW_THROUGH_SEC) > 0)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
