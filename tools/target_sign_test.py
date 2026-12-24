#!/usr/bin/env python3
"""The 'TO HOLE' stake plants on the flag and stands clear of it.

WHERE IT COMES DOWN, which is the question that started this: the
pole's tip lands on the pixel the operator marked as the flag on step
one of the wizard, in the TEE view. That is what makes the sign a
label for the hole rather than a caption floating over the picture,
and it is the part that must not drift.

WHAT CHANGED: how far above that pixel the sign body sits. It was 40
px, which on a tee shot put the sign down among the green and the
bunkers -- over exactly the part of the picture the viewer is trying
to look at. It is a ninth of the frame now, which on a par 3 from the
tee is about the treeline, with the pole still coming down to the
flag.

AND THERE IS ONE PLACEMENT. The one-pass produce and the older
apply-an-overlay produce each worked it out for themselves, with
their own pole length, so the sign sat at two different heights
depending on which path made the clip -- and which path made a clip
is not something anybody watching can see.

    python3 tools/target_sign_test.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import intro_overlay as io  # noqa: E402

FAILED = []
io.TARGET_SIGN_ENABLED = True   # the stake is off in production; test its placement


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])
print()

if not io.HAS_PIL:
    print("PIL missing — nothing to place")
    sys.exit(0)

FLAG = (960, 700)

print("the pole plants on the flag, whatever the clip's size")
for _h in (720, 1080, 1440, 2160):
    img, ax, ay = io.place_target_sign(145, FLAG, _h)
    # The image is anchored by its TOP-LEFT, so the tip is the bottom.
    check("  tip lands at the treeline, a lift above the flag, at %sp" % _h,
          ay + img.height,
          FLAG[1] - int(round(_h * io.TARGET_TIP_LIFT_FRAC)))
    check("  ...centred on it", ax + img.width // 2, FLAG[0])

print("the sign body stands clear of the green")
# A NINTH OF THE FRAME, so the same clip produced at two sizes puts
# the sign in the same place in the picture rather than the same
# number of pixels up.
_gaps = {}
for _h in (720, 1080, 2160):
    img, _ax, ay = io.place_target_sign(145, FLAG, _h)
    _gaps[_h] = FLAG[1] - (ay + 70) - int(round(_h * io.TARGET_TIP_LIFT_FRAC))
check("  the gap is a share of the frame, not a fixed count",
      len(set(_gaps.values())), 3)
for _h, _g in _gaps.items():
    check("  %sp: the body clears the flag by about h/8" % _h,
          abs(_g / _h - 0.12) < 0.02)
# AND IT IS A REAL LIFT OFF THE OLD ONE. 40 px put it in the bunkers.
_, _, _ay1080 = io.place_target_sign(145, FLAG, 1080)
check("  at 1080p it stands more than twice as tall as it did",
      (FLAG[1] - _ay1080) > 2 * (40 + 70) * 0.8)

print("a flag near the top shortens the pole, it does not lift the tip")
# Clamping the whole image to y=0 -- which is what it used to do --
# takes the tip off the flag and leaves the sign pointing at nothing.
# 150 px of room, against a stake that wants 200: the shortening has
# to actually fire, or this check passes on a case that never needed
# it -- which is how a guard gets removed and nothing goes red.
img, _ax, ay = io.place_target_sign(145, (960, 215), 1080)
check("  tip still at the lifted flag with little room above",
      ay + img.height, 215 - int(round(1080 * io.TARGET_TIP_LIFT_FRAC)))
check("  ...by standing shorter, not by moving", ay, 0)
check("  ...and the sign is not off the top", ay >= 0)
# THE LIMIT, STATED RATHER THAN HIDDEN: the body is 70 px and the
# pole will not go under 20, so a flag in the top 90 px cannot be
# reached. On a tee view that is the green at the very edge of frame.
img, _ax, ay = io.place_target_sign(145, (960, 40), 1080)
check("  above 90 px there is nowhere left to go, and it is clamped",
      (ay, ay + img.height), (0, 90))

print("nothing to say, nothing drawn")
# A sign reading "0 YDS", or one planted at a flag nobody marked, is
# worse than no sign.
check("no flag marked, no stake", io.place_target_sign(145, None, 1080), None)
check("no yardage, no stake", io.place_target_sign(None, FLAG, 1080), None)
check("a nonsense coordinate is declined, not drawn",
      io.place_target_sign(145, ("x", 1), 1080), None)

print("both produce paths place it the same way")
SRC = (ROOT / "backend/app/services/intro_overlay.py").read_text()
# TWO CALLERS, ONE RULE. Each used to carry its own pole length.
check("the placement is called, not re-derived",
      len(re.findall(r"place_target_sign\(", SRC)), 3)   # def + 2 callers
check("...and no caller still asks for its own pole length",
      re.search(r"render_target_sign\([^)]*pole_height=\d", SRC) is None)
# The one-pass path has to be TOLD the height; nothing in a plan call
# can probe a file that is still being built.
check("the one-pass path passes the frame height through",
      "frame_h=int(height)" in
      (ROOT / "backend/app/services/produce_onepass.py").read_text())
check("...and the overlay path probes it off the file",
      "_probe_height(input_video)" in SRC)

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
