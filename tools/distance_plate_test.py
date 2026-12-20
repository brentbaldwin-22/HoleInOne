#!/usr/bin/env python3
"""The distance panel is back, and it does not freeze the rollout.

WHY IT WAS OFF. #2164 swing 1002: the ball landed on the front of the
green at 5-6s and released, and the owner reported "the video freezes
at 7 seconds (when the distance to the pin graphic comes down)". The
panel was blamed, and the panel was not the cause -- `DIST_TAIL_SEC`
was. Two and a half seconds of the last frame were CLONED onto the end
unconditionally, so the number had time to be read; on a ball still
rolling, that clone replaced the back half of the shot with a
photograph of it.

So the panel came off, the measurement stayed on, and the clip grew a
7-second rollout tail of real footage. This is what had to change
before the panel could come back: the held frame is now the SHORTFALL
after the live footage has been counted, not a fixed amount.

WHAT IS PINNED HERE. That a shot with footage after the ball rests
gets NO held frame; that a shot without enough still gets exactly
enough; that a caller naming its own tail is obeyed; and that the
switch is on with the measurement still independent of it.

    python3 tools/distance_plate_test.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import intro_overlay as IO  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


def near(label, got, want, tol=0.01):
    ok = got is not None and abs(got - want) <= tol
    print("  %-62s %s" % (label, "ok" if ok else
                          "FAIL got %r (want %r)" % (got, want)))
    if not ok:
        FAILED.append(label)


def plan(dur, rest_at, tail=None):
    """The tail/start decision, exactly as `stamp_all` makes it.

    Lifted from the source rather than restated, so a change to the
    real block cannot leave this test agreeing with a version of the
    code that no longer exists.
    """
    src = (ROOT / "backend/app/services/intro_overlay.py").read_text()
    start = src.index("            # ── THE TAIL IS WHAT IS MISSING")
    end = src.index("            # The tail has to exist before", start)
    block = "\n".join(l[12:] for l in src[start:end].splitlines())
    env = {
        "plate_tail_sec": tail, "plate_rest_at_sec": rest_at, "_dur": dur,
        "DIST_MIN_ONSCREEN_SEC": IO.DIST_MIN_ONSCREEN_SEC,
        "DIST_REST_LEAD_SEC": IO.DIST_REST_LEAD_SEC,
        "DIST_TAIL_SEC": IO.DIST_TAIL_SEC,
        "DIST_LEAD_SEC": IO.DIST_LEAD_SEC,
        "DIST_DROP_SEC": IO.DIST_DROP_SEC,
    }
    exec(block, {}, env)                              # noqa: S102
    return env["_tail"], env["_start_t"], env["_out_dur"]


print(__doc__.strip().splitlines()[0])
print()

print("#2164: the ball rests with the rollout still running")
# Landing at 5.5s, rest about 9.5s, and the clip now runs to ~16.5s on
# the 7s rollout tail. The panel comes down at 11.5s with 5s of real
# footage behind it.
_tail, _start, _out = plan(dur=16.5, rest_at=9.5)
near("the panel comes down two seconds after rest", _start, 11.5)
check("NOTHING IS FROZEN", _tail, 0.0)
near("...so the clip is the length it was shot", _out, 16.5)
near("...and the panel is readable for the rest of it",
     _out - _start, 5.0)

print("the old fixed tail would have frozen it")
check("the fixed tail is still longer than nothing", IO.DIST_TAIL_SEC > 0)
check("...so the old rule would have cloned a frame here",
      IO.DIST_TAIL_SEC > 0.0 and _tail == 0.0)

print("a shot that ends right after the ball stops still gets read")
# Rest at 9.5s on a clip that ends at 12.0s: the panel appears at 11.5
# with half a second left, so 2.0s has to be made up.
_tail2, _start2, _out2 = plan(dur=12.0, rest_at=9.5)
near("exactly the shortfall is held", _tail2,
     IO.DIST_MIN_ONSCREEN_SEC - 0.5)
near("...and no more", _out2, 12.0 + _tail2)
near("the panel is on screen for the time it needs",
     _out2 - _start2, IO.DIST_MIN_ONSCREEN_SEC)

print("the hold is never longer than it used to be")
# THE INVARIANT THAT CAUGHT A REGRESSION IN THIS VERY CHANGE. A ball
# resting 1.5s before the clip ends puts the panel's moment beyond the
# last live frame; counting the footage after it as NEGATIVE asked for
# 3.0s of hold against the fixed rule's 2.5s. The point of the change
# is to hold less, never more, so the rule is stated here rather than
# left to the four cases below to notice.
check("the time the panel needs cannot exceed the old fixed hold",
      IO.DIST_MIN_ONSCREEN_SEC <= IO.DIST_TAIL_SEC,
      True)
for _d, _r in ((12.0, 9.5), (11.0, 9.5), (16.5, 9.5), (20.0, 2.0)):
    _t, _, _ = plan(dur=_d, rest_at=_r)
    check("dur=%.1f rest=%.1f holds %.2fs, no worse than %.1fs"
          % (_d, _r, _t, IO.DIST_TAIL_SEC), _t <= IO.DIST_TAIL_SEC + 1e-9)

print("a caller that names its own tail is obeyed exactly")
# The vertical does this: it has to match a length its source already
# has or has not got, and guessing would make the two deliverables
# different lengths.
_tail3, _, _out3 = plan(dur=12.0, rest_at=9.5, tail=IO.DIST_TAIL_SEC)
near("the named tail is used", _tail3, IO.DIST_TAIL_SEC)
_tail4, _, _ = plan(dur=12.0, rest_at=9.5, tail=0.0)
near("...including a named zero", _tail4, 0.0)

print("no rest time known falls back to the fixed tail")
# Nothing to count live footage against, so holding is the honest
# answer rather than a guess at where the ball stopped.
_tail5, _start5, _out5 = plan(dur=12.0, rest_at=None)
near("the fixed tail is used", _tail5, IO.DIST_TAIL_SEC)
near("...and the panel drops near the end", _out5 - _start5,
     IO.DIST_LEAD_SEC)

print("the switch is on, and the measurement does not depend on it")
_admin = (ROOT / "backend/app/routers/admin.py").read_text()
check("the panel is drawn again",
      bool(re.search(r"^D3_DISTANCE_PLATE = True$", _admin, re.M)))
# THE POINT OF SWITCHING AT THE DRAWING. Whatever the flag says, the
# yardage is still measured, stored and reported -- gate the call
# instead and the number quietly stops being recorded and nobody finds
# out until the database is asked a question it can no longer answer.
_fn = _admin[_admin.index("def _apply_distance_plate("):]
_fn = _fn[:_fn.index("\ndef ")]
check("the switch is inside the measuring function, not around it",
      "if not D3_DISTANCE_PLATE:" in _fn)
check("...and it only replaces the stamping",
      "def _stamp(_path, _text, rest_at_sec=None):" in _fn)
check("...while the number is still written to the clip",
      "distance_from_pin_feet" in _fn)

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
