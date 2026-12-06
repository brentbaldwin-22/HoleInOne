#!/usr/bin/env python3
"""A flight a person drew is not extended past where they stopped.

#2074 swing 1001: the operator plotted 281 frames, f1141 to f1426 --
up, over the apex, and well down the far side. The produced clip then
carried the line further still and bent it right, toward a landing
the drawn arc had already answered. "The whole point of drawing the
flight arc is that we don't need the app to guess."

The continuation itself is not wrong. `_extend_to_target` exists
because MOG2 gives the first part of a flight and then loses the ball
-- against trees, against sky, off the top of the frame -- and the
landing is known from the other camera. Carrying a measured fragment
to a known endpoint is the whole job.

It is wrong on the branch where the points came from a person. There
is nothing to carry: the plotting IS the answer, and extrapolating
from it replaces something known with something guessed.

So `manual_render` ends the line where the plotting ended, and the
fitted branch keeps its tail.

The tee half is cut at the cutover anyway, which is normally earlier
again -- on this swing 4.75s of ascent plus 0.49s of gap less the
1.00s green lead-in is 4.24s, against a plot running to 4.75s -- so
the line is cut before f1426 rather than extended past it. Where that
is not true, a line that simply stops is honest in a way an invented
continuation is not.

    python3 tools/plotted_not_extended_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "backend/app/services/ai_tracer.py").read_text()

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])

# The two branches. The boundary is the fitted branch's own `if`, not
# something further down it: the first version used the reveal
# schedule as the marker, which sits AFTER the fitted branch's tail
# call and so swallowed that call into the manual slice -- reporting
# the fix absent and the regression present, both wrong.
_man = SRC.index("manual_render = True")
_fit = SRC.index("\n    if fit is not None:")
assert _man < _fit, "branch markers out of order"
manual = SRC[_man:_fit]
fitted = SRC[_fit:]

print("\n1. the hand-plotted branch does not extrapolate")
ok_("it no longer calls the extender",
    "_extend_to_target(" not in manual)
ok_("...and says why, where the tail would have been reported",
    "the operator plotted this flight" in manual)
ok_("the line still ends on the last plotted point",
    "smoothed_points.append((f_last, x_last, y_last))" in manual)

print("\n2. and neither does the fitted branch, now")
# THIS SECTION SAID THE OPPOSITE, and was right for a day.
#
# The argument for keeping the extender here was that MOG2 loses the
# ball while the landing is known from the other camera, so carrying
# a measured fragment to a known endpoint is the whole reason the
# function exists. What settled it was #2071 swing 1002: `manual_
# render` needs `n_auto_pts == 0`, so a flight the operator plotted
# WITH MOG2 points beside it came down this branch and was extended
# anyway -- the fix of the day before did nothing for the swing it
# was reported on. "We should never use the extender."
#
# The function is left in place; nothing calls it. `no_extender_test`
# is what enforces that across both files.
ok_("no tail is drawn for a fitted flight either",
    "_extend_to_target(" not in fitted)
ok_("...and the file holds only the definition",
    SRC.count("_extend_to_target(") == 1,
    "%d occurrences" % SRC.count("_extend_to_target("))
ok_("and the function itself is still there",
    "def _extend_to_target(" in SRC)

print("\n3. an empty tail is handled, not stumbled over")
# `_join_tail` must not see an empty list, and the info payload has a
# branch for "none drawn" that now always runs on this path.
ok_("joining is guarded on there being a tail",
    "if _tail:" in manual)
ok_("...and the no-tail branch records the reason",
    'info["tail"] = {' in manual and '"why": _twhy' in manual)

print("\n4. the cut lands before the plotting ends anyway")
# Not a source check -- the arithmetic the panel prints, restated so
# a change to either constant has to come past this.
ASCENT, GAP = 4.75, 0.49          # f1141->f1426, then to f793 on the green
admin = (ROOT / "backend/app/routers/admin.py").read_text()
import re as _re
_m = _re.search(r"^D3_DESCENT_LEAD_SEC = ([0-9.]+)", admin, _re.M)
ok_("the green lead-in is a named constant", _m is not None)
LEAD = float(_m.group(1)) if _m else 1.0
cutover = ASCENT + GAP - LEAD
ok_("the tee half ends before the last plotted frame",
    cutover < ASCENT, "cutover %.2fs vs plot ending %.2fs" % (cutover, ASCENT))
print("     cutover %.2fs, plotting ends %.2fs" % (cutover, ASCENT))

print()
if FAIL:
    print("%d FAILED: %s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("all good")
