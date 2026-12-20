#!/usr/bin/env python3
"""The operator can say where the ball finished, and nothing overwrites it.

WHY THIS EXISTS. The rollout is not mapped. The automatic descent chain
stops at TOUCHDOWN -- the pitch mark -- and a ball bounces and releases
from there, sometimes for several feet. `_green_rest_for_swing` has
always been honest about it, labelling that answer "descent" rather
than calling it a resting place, but honest and wrong is still wrong
when it is the number a closest-to-the-pin prize is settled on.

So the wizard lets the operator scrub to where the ball has stopped and
click it. What is pinned here is that their mark WINS, and that it
survives.

THE TRAP THIS NEARLY SHIPPED INTO. `rest_spot` already existed, written
by the automatic plate/zone detector, and it is rewritten from scratch
on every produce -- `c["rest_spot"] = [...]` with no check for a human
having been there. A hand mark stored under that key would have worked
until the next run and then silently vanished: the operator corrects a
prize-deciding number, the clip re-produces, and their correction is
gone with nothing said. Hence `rest_manual`, a key the detector does
not touch, and the precedence below.

    python3 tools/rest_mark_test.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-64s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


ADMIN = (ROOT / "backend/app/routers/admin.py").read_text()
WIZ = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()

_fn_at = ADMIN.index("def _green_rest_for_swing(")
FN = ADMIN[_fn_at:ADMIN.index("\ndef ", _fn_at + 10)]

print(__doc__.strip().splitlines()[0])
print()

print("the operator's mark outranks every automatic answer")
check("the hand mark is read", '_s.get("rest_manual")' in FN)
check("...and reported as its own source", '"operator_rest"' in FN)
# ORDER IS THE WHOLE RULE. Reading the key is no use below the thing it
# is supposed to beat.
_i_manual = FN.index('_s.get("rest_manual")')
_i_plates = FN.index('_s.get("rest_spot")')
_i_track = FN.index('if _src == "operator":')
check("...before the automatic detector's spot", _i_manual < _i_plates)
check("...and before the plotted track", _i_manual < _i_track)

print("THE KEY IS NOT THE ONE THE DETECTOR REWRITES")
# The detector assigns rest_spot unconditionally on every produce.
check("the detector still owns rest_spot",
      bool(re.search(r'c\["rest_spot"\] = \[int\(', ADMIN)))
check("...and writes it with no regard for a human mark",
      "if c.get(\"rest_manual\")" not in
      ADMIN[ADMIN.index('c["rest_spot"] = [int(') - 400:
            ADMIN.index('c["rest_spot"] = [int(')])
check("...so the hand mark lives somewhere else entirely",
      'c["rest_manual"]' not in ADMIN)

print("the wizard writes that key, and both halves of the answer")
check("the mark is saved as rest_manual", "rest_manual:" in WIZ)
check("...with the frame it was seen on",
      "rest_manual_frame:" in WIZ)
check("...and is read back on re-open",
      "s.rest_manual || null" in WIZ)
check("...and can be cleared back to the automatic point",
      "rest_manual: null, rest_manual_frame: null" in WIZ)

print("marking it is a frame choice as well as a spot")
# Nothing else in the wizard knows which frame the ball stopped on --
# that is precisely what is no longer mapped -- so the mode has to let
# the operator scrub, and one click has to record both.
_fp = re.search(r"FRAME_PICK_MODES = new Set\(\s*(\[[^\]]*\])", WIZ)
check("rest_spot is a frame-picking mode", bool(_fp)
      and "rest_spot" in _fp.group(1))
check("...on the green camera", 'mode === "rest_spot"' in WIZ)
check("...and one click records the frame with the point",
      "restSpot: pt, restFrame: navFrame" in WIZ)

print("the operator is told to click the ground, not the ball's middle")
# A systematic error, not a slip: the homography maps the ground plane,
# so a pixel up the side of the ball reads as a point further away.
check("the instruction is there", "MEETS THE GREEN" in WIZ)

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
