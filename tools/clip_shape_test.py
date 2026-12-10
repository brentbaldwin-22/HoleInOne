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

print("\n0. the flight time decides the cutover")
# ── THE RULE, AS ASKED FOR ─────────────────────────────────────────
#
#   "Cut over to the green view at whatever the flight duration is
#    minus 1.5 seconds. So if it's 5.5 seconds, cut over at 4."
#
# It is a better rule than either of the two below it. The tee tail
# reckons from where the LINE stops, which is wherever the tracer
# happened to end; the floor reckons from the strike and knows
# nothing about the shot. The flight time is the operator's statement
# about THIS ball, and the ball arriving is what the cut is about.
check("the lead on the landing is a second and a half",
      A.D3_CUTOVER_LEAD_SEC, 1.5)


def cutover(flight):
    """`_d3_fast_produce`, in one line, seconds after the strike."""
    if flight:
        return max(flight - A.D3_CUTOVER_LEAD_SEC,
                   A.D3_MIN_FOLLOW_THROUGH_SEC)
    return max(FLIGHT_FOR_NO_STATED + A.D3_POST_TRACER_SEC,
               A.D3_MIN_AFTER_IMPACT_SEC)


FLIGHT_FOR_NO_STATED = 5.0
check("5.5s in the air cuts over at 4.0s", cutover(5.5), 4.0)
check("...and 7.0s at 5.5s", cutover(7.0), 5.5)
# AND A FLOOR, so a mistyped flight cannot cut on the strike itself.
# Much lower than the one below it: that number stands in for not
# knowing how long the shot was in the air, and this one only stops
# an absurd answer. A chipped two-second shot really does want a
# short clip.
check("a two-second chip is not padded out", cutover(2.0), 2.0)
check("...and nothing cuts before the follow-through",
      cutover(0.5), A.D3_MIN_FOLLOW_THROUGH_SEC)
check("the floor is well clear of the strike",
      A.D3_MIN_FOLLOW_THROUGH_SEC >= 1.5)

print("\n0b. and the whole clip is twelve seconds on the default")
check("the default flight is 5.5s",
      "const FLIGHT_DEFAULT_SEC = 5.5;"
      in (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text())
check("2.0 lead-in + 4.0 to the cutover + 6.0 of green",
      round(A.D3_PRE_ROLL_SEC + cutover(5.5) + A.D3_GREEN_SEC, 2), 12.0)

print("\n0c. the cutover when nobody stated a flight")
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
check("...and an automatic produce now runs 13s", round(_now, 2), 13.0)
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
check("the default run", A.D3_GREEN_SEC, 6.0)
# ── AND THE LANDING TAIL LEFT IT FOR THE SAME REASON (#2177) ─────
#
# This was pinned at 1.0 beside the default run, and it is the same
# mistake as the comet tail below: a landing frame marks where the
# ball TOUCHES DOWN. Ending a second after it ends a second into the
# rollout.
#
# It survived the #2164 fix because of how it reaches the cut. The
# wizard is the only caller that passes an end frame, and what it
# passes is landing + LANDING_TAIL_SEC -- so the rollout rule, which
# steps aside for an end frame, deferred to a derived default. #2177
# swing 1001: the ball lands and the clip stops less than a second
# later, on the path the fix was supposed to cover.
check("a landing the operator marked carries the rollout buffer",
      A.LANDING_TAIL_SEC > 1.0, True)
check("...and is the same number as the comet tail, by definition",
      A.LANDING_TAIL_SEC, A.D3_GREEN_TAIL_SEC)
# ── THE COMET TAIL LEFT THIS SHAPE, ON PURPOSE (#2164) ────────────
#
# This line used to read 1.0 beside the other two, because all three
# were "how long after the end of the thing we are watching". That
# grouping was wrong, and the stills on #2164 are why: the other two
# end at a moment the clip has SHOWN, and a plotted comet ends at
# TOUCHDOWN, which on a ball that releases is the middle of the shot.
# Trimming it with its neighbours cut four seconds of rollout off.
#
# So it is no longer part of this shape and is not checked here --
# `rollout_tail_test.py` owns it. What IS checked is that it left:
# pinning it at 1.0 here is what would silently put the bug back.
check("the span of a plotted comet is no longer trimmed like the rest",
      A.D3_GREEN_TAIL_SEC > 1.0, True)
# A FLOOR STAYS WHERE IT WAS -- it is not part of the shape; it stops
# a cut reading as a glitch.
check("the floor is untouched", A.D3_MIN_GREEN_SEC, 1.0)
# THE CEILING MOVED WITH THE TAIL AND HAD TO. Every rule but this one
# lengthens, so a tail that can ask for seven seconds past touchdown
# walks straight into the cap -- and a cap that bites a real rollout
# is the same bug again with a different owner. It still catches what
# it was put there to catch: a wrong number in a saved track, which
# once produced a 47-second clip of a six-second shot.
check("the ceiling clears a plotted descent plus its tail",
      A.D3_MAX_GREEN_SEC >= A.D3_GREEN_TAIL_SEC + A.D3_LANDING_HOLD_SEC + 4.0,
      True)
check("...and still catches a nonsense track", A.D3_MAX_GREEN_SEC <= 20.0,
      True)

print("\n3. which adds up to the twelve seconds asked for")
# The tee half runs from the pre-roll to the cutover, and the cutover
# moved 1.5s earlier; the green half runs from there and lost 0.5.
_before = {"lead": 0.75, "green": 6.0}
_after = {"lead": A.D3_LANDING_LEAD_SEC, "green": A.D3_GREEN_SEC}
check("the green takes its lead 1.5s earlier",
      round(_after["lead"] - _before["lead"], 2), 1.5)
check("...and the green half is back where it was",
      round(_before["green"] - _after["green"], 2), 0.0)
# THE LEAD-IN IS NOT WHERE THE TIME CAME FROM. Two seconds before the
# strike is the swing, and cutting into it would take the address.
check("the lead-in before the strike is untouched",
      A.D3_PRE_ROLL_SEC, 2.0)

print("\n4. the wizard can set it, and always could not")
# IT WAS ONLY ON SCREEN WHILE AN ARC EXISTED. The arc's POINTS are
# saved with the swing and its HANDLES are not, so reopening a clip
# that had been plotted brought back three hundred frames of tracer
# and no way to change how long they take -- "I thought there was
# somewhere here where we could adjust the duration".
_page = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
check("it has a field of its own", 'label="Flight time"' in _page)
check("...outside the arc block, so it is always there",
      _page.index('label="Flight time"') < _page.index("{arcEnd && ("),
      False)
check("...and the panel says where the cut lands",
      "cut to green at" in _page)
# OFF THE DESCENT CHAIN WHERE THERE IS ONE. The cut used to be
# reckoned back from the flight time, so a nudge to a guessed duration
# moved the camera change; it is now anchored on the first frame an
# operator marked the ball on the green, which is the moment that
# camera can actually see it.
# ABOUT THE ANCHOR, NOT THE ARITY. This used to spell the call out to
# its closing bracket and so failed the day it gained a third
# argument, which was about the lead and not about the anchor at all.
check("...anchored on the plotted descent, not on a duration",
      "greenCutFromDescent(firstDescentFrame, row.green_fps" in _page)
check("...a second before it", "const GREEN_CUT_LEAD_SEC = 1.0;" in _page)
# AND IT REACHES THE PRODUCE. Setting a number that only paced an arc
# would be the same silence in a nicer box.
#
# COUNTED WHERE IT CAN BE. With an ascent chain and a descent chain
# the flight is measured rather than guessed, and the measurement is
# what the produce is told; only a swing missing a chain falls back to
# the arc's pacing value. The arc itself never decides it -- letting
# the drawing set the duration it is drawn to fill would make the
# measurement follow the picture.
check("the produce is told",
      "flight_sec: flightParts ? flightParts.total : flightUsed," in _page)
_admin = (ROOT / "backend/app/routers/admin.py").read_text()
check("...the endpoint reads it", 'payload.get("flight_sec")' in _admin)
check("...and refuses a nonsense one",
      "0.2 <= _flight_sec <= 20.0" in _admin)
check("...the job carries it", "flight_sec: float | None = None," in _admin)
check("...onto the swing the renderer reads",
      '"flight_sec": flight_sec,' in _admin)

print("\n5. and the editor's copy agrees with the cut")
_page = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
_m = re.search(r"^const LANDING_TAIL_SEC = ([0-9.]+);", _page, re.M)
check("the wizard has the number", _m is not None)
check("...and it is the one the cut uses",
      float(_m.group(1)) if _m else None, A.LANDING_TAIL_SEC)
check("...and prints it where the landing is placed",
      "{LANDING_TAIL_SEC}s past this" in _page)
# THE SENTENCE HAS TO SAY WHICH FRAME. "Step to where the ball touches
# down" and "the clip ends Ns after this" read as one instruction when
# N was 1; at 7 the operator will wonder why. Saying it lands rather
# than stops is what makes the number make sense.
check("...and says that is where it LANDS, not where it stops",
      "not where it stops" in _page)

print("\n" + ("all ok" if not FAILED
               else "%d FAILED:\n  %s" % (len(FAILED), "\n  ".join(FAILED))))
sys.exit(1 if FAILED else 0)
