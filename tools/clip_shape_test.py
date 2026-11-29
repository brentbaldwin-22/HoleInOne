#!/usr/bin/env python3
"""How long the produced clip is, and where it cuts to the green.

THE SHAPE, AS ASKED FOR: cut to the green a second and a half earlier
than before, and twelve seconds long instead of fourteen.

  tee: launch − 2.0s ───── tracer ─────▶ cutover        green: + 5.5s
                                   (landing − 2.25s)

THREE WAYS THE GREEN HALF CAN END, and all three are trimmed by the
same half second. Which one applies depends on what has been marked
on the swing -- nothing (the default run), a landing the operator
placed, or the span of a plotted comet -- and trimming one of them
would make the same shot twelve seconds or fourteen depending on how
much of it somebody had marked by hand. That is the kind of
difference nobody can see the cause of.

AND THE WIZARD'S COPY MOVES WITH IT. The editor prints "the clip ends
Xs after this" beside the landing an operator is placing; a number
there that the cut does not honour is worse than no number.

    python3 tools/clip_shape_test.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])

print("\n0. the cutover on a clip produced BY HAND")
# ── WHICH LEVER ACTUALLY MOVES IT ──────────────────────────────────
#
# `D3_LANDING_LEAD_SEC` only enters when a landing has been marked on
# the GREEN camera. A clip produced from a plotted arc has no such
# landing -- the arc's end is a point on the TEE view -- so it goes
# down the other branch entirely:
#
#     cutover = max(tracer end + D3_POST_TRACER_SEC,
#                   impact + D3_MIN_AFTER_IMPACT_SEC)
#
# Moving the lead did nothing to those clips, which is what "I
# produced a clip via the edit wizard and it didn't cut earlier" was.
check("the tee tail after the line stops is gone",
      A.D3_POST_TRACER_SEC, 0.0)
# AND THE FLOOR WAS THE REAL GOVERNOR. At 6.0 it decided the cutover
# on every clip whose tracer ran less than 6s after the strike --
# which is most of them: a plotted arc is paced by the carry-time
# table and 145 yards is five seconds. `max(tracer + 0.0, impact +
# 6.0)` is impact + 6.0 whatever the tracer does.
check("...and the floor no longer overrules the line",
      A.D3_MIN_AFTER_IMPACT_SEC, 4.5)
check("...while still holding a follow-through",
      A.D3_MIN_AFTER_IMPACT_SEC >= 3.0)

# THE SHOT IN THE SCREENSHOTS: hole 8, 145 yards, which the
# carry-time table puts at five seconds in the air.
FLIGHT = 5.0


def total(pre, post, floor, green):
    return pre + max(FLIGHT + post, floor) + green


_was = total(2.0, 1.5, 6.0, 6.0)
_now = total(A.D3_PRE_ROLL_SEC, A.D3_POST_TRACER_SEC,
             A.D3_MIN_AFTER_IMPACT_SEC, A.D3_GREEN_SEC)
check("a 145-yard shot used to run 14.5s", round(_was, 2), 14.5)
check("...and now runs 12s", round(_now, 2), 12.0)
check("...with the cut to the green 1.5s earlier",
      round(max(FLIGHT + 1.5, 6.0) - max(
          FLIGHT + A.D3_POST_TRACER_SEC, A.D3_MIN_AFTER_IMPACT_SEC), 2), 1.5)

print("\n1. and on a clip whose landing was marked on the green")
# It was 0.75. The green now picks up this far before the ball
# arrives, and the tee is cut at that same instant.
check("the green leads the touchdown by 2.25s",
      A.D3_LANDING_LEAD_SEC, 2.25)
# ── AND IT COSTS THE END OF THE TRACER, WHICH IS RECORDED ──────────
# This setting went 1.5 -> 0.75 because at 1.5 the tee was cut before
# its own landing and the descent the tracer exists to draw was never
# on screen. 2.25 spends more of that than the setting that caused
# the problem, so the file has to say so rather than let the next
# person find it twice.
_src = (ROOT / "backend/app/routers/admin.py").read_text()
_note = _src[_src.index("D3_LANDING_LEAD_SEC") - 1200:
             _src.index("D3_LANDING_LEAD_SEC = 2.25")]
check("...and the file says what that costs",
      "the descent the tracer" in _note and "2.25" in _note)

print("\n2. the green half is trimmed whichever way it ends")
check("the default run", A.D3_GREEN_SEC, 5.0)
check("a landing the operator marked", A.LANDING_TAIL_SEC, 1.0)
check("the span of a plotted comet", A.D3_GREEN_TAIL_SEC, 1.0)
# A FLOOR AND A CEILING STAY WHERE THEY WERE. They are not part of
# the shape: one stops a cut reading as a glitch, the other catches a
# wrong number in a saved track.
check("the floor is untouched", A.D3_MIN_GREEN_SEC, 1.0)
check("the ceiling is untouched", A.D3_MAX_GREEN_SEC, 12.0)

print("\n3. which adds up to the twelve seconds asked for")
# The tee half runs from the pre-roll to the cutover, and the cutover
# moved 1.5s earlier; the green half runs from there and lost 0.5.
_before = {"lead": 0.75, "green": 6.0}
_after = {"lead": A.D3_LANDING_LEAD_SEC, "green": A.D3_GREEN_SEC}
check("the green takes its lead 1.5s earlier",
      round(_after["lead"] - _before["lead"], 2), 1.5)
check("...and a second comes off the end",
      round(_before["green"] - _after["green"], 2), 1.0)
# THE LEAD-IN IS NOT WHERE THE TIME CAME FROM. Two seconds before the
# strike is the swing, and cutting into it would take the address.
check("the lead-in before the strike is untouched",
      A.D3_PRE_ROLL_SEC, 2.0)

print("\n4. and the editor's copy agrees with the cut")
_page = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
_m = re.search(r"^const LANDING_TAIL_SEC = ([0-9.]+);", _page, re.M)
check("the wizard has the number", _m is not None)
check("...and it is the one the cut uses",
      float(_m.group(1)) if _m else None, A.LANDING_TAIL_SEC)
check("...and prints it where the landing is placed",
      "{LANDING_TAIL_SEC}s after this" in _page)

print("\n" + ("all ok" if not FAILED
               else "%d FAILED:\n  %s" % (len(FAILED), "\n  ".join(FAILED))))
sys.exit(1 if FAILED else 0)
