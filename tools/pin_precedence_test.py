#!/usr/bin/env python3
"""THE MARKED FLAG OUTRANKS THE DETECTOR, ON BOTH VERTICAL PATHS.

`_green_pin_x` documents the order: the operator's clicks for this
swing, then the hole's marked flag, then the camera calibration --
with live `pin_detect` as the LAST resort, because it is the only one
that has to find the flagstick in the picture.

The on-demand path followed that. The produce path did the opposite,
on the stated bet that a wrong detection would come back empty. It
does not: on clip 2352 pin_detect returned the real flag at 0.522 on
5 of 30 frames and 0.059 -- the left frame edge -- on the other 25, so
the closing pan ran off the wrong side of the green and stayed there
for the last five seconds of the clip.

Source-level, because both call sites sit inside request handlers
that cannot be imported here (fastapi, and py3.9 on deps.py).

    python3 tools/pin_precedence_test.py
"""
import pathlib
import re
import sys

SRC = (pathlib.Path(__file__).resolve().parents[1]
       / "backend/app/routers/admin.py").read_text()
FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


def pos(sig):
    """Character offset of a call, asserting it appears exactly once."""
    assert SRC.count(sig) == 1, f"{sig!r} appears {SRC.count(sig)}x"
    return SRC.index(sig)


print("\n1. both vertical paths ask for the mark first")
PAIRS = [
    ("produce path",
     "_grx, _pin_src = _green_pin_x(\n                            db, _up,",
     "_grx = _green_focus_x(render_src, _cut)"),
    ("on-demand path",
     "_grx, _ = _green_pin_x(\n                                db, _prow,",
     "_grx = _green_focus_x(_vert_src, _cut)"),
]
for name, marked, detected in PAIRS:
    m, d = pos(marked), pos(detected)
    check(f"{name}: marked before detected", m < d, f"{m} < {d}")

print("\n2. the detector is still there as the last resort")
check("produce path still falls back to pin_detect",
      "_grx = _green_focus_x(render_src, _cut)" in SRC)
check("on-demand path still falls back to pin_detect",
      "_grx = _green_focus_x(_vert_src, _cut)" in SRC)
check("both fall back only when the mark is missing",
      SRC.count("if _grx is None:") >= 2)

print("\n3. the diagnostic still says which one was used")
check("the source comes from the function, not a literal",
      '_pin_src = "marked"' not in SRC)
check("'detected' is reported", '"detected"' in SRC)
check("pin_src still reaches the readout", "pin_src=_pin_src" in SRC)

print("\n4. _green_pin_x's own precedence, exercised not grepped")
# The three sources it chooses between are module-level helpers; stub
# them so each can be made present or absent independently.
_i = SRC.index("def _green_pin_x(")
_ns = {}
_state = {"pick": None, "hole": None, "cal": None}
_ns["_distance_picks"] = lambda row: (
    {"3": {"pin_green": _state["pick"]}} if _state["pick"] else {})
_ns["_pin_for_row"] = lambda db, row: (
    ({"green": _state["hole"]} if _state["hole"] else {}), None)


class _Cam:
    @property
    def green_homography(self):
        return ({"pin": {"image": _state["cal"]}} if _state["cal"] else {})


_ns["_green_camera_for"] = lambda db, row: _Cam()
exec(SRC[_i:SRC.index("\ndef ", _i + 1)], _ns)
pin_x = _ns["_green_pin_x"]
W = 1920


def ask(pick=None, hole=None, cal=None):
    _state.update(pick=pick, hole=hole, cal=cal)
    return pin_x(object(), object(), 3, W)


check("this swing's own clicks win over everything",
      ask(pick={"x": 960}, hole={"x": 192}, cal={"x": 1728}) == (0.5, "swing"),
      f"{ask(pick={'x': 960}, hole={'x': 192}, cal={'x': 1728})}")
check("the hole's marked flag is used when there are no clicks",
      ask(hole={"x": 192}, cal={"x": 1728}) == (0.1, "hole"))
check("calibration is used only when nothing is marked",
      ask(cal={"x": 1728}) == (0.9, "calib"))
check("None when nothing is marked, so the detector can run",
      ask() == (None, None), f"{ask()}")
check("a mark outside the frame is clamped, not passed through",
      ask(pick={"x": 4000}) == (1.0, "swing")
      and ask(pick={"x": -50}) == (0.0, "swing"))
check("a junk mark does not raise", ask(pick={"nope": 1}) == (None, None))

print("\n5. the source names WHICH rung, which is the 2270 question")
# A stale carried-forward flag and a day-one calibration pin used to
# report as "marked", exactly like a fresh click -- so a pan that
# landed on the green but not at the hole was unattributable.
check("three marked rungs are three distinct labels",
      len({ask(pick={"x": 1})[1], ask(hole={"x": 1})[1],
           ask(cal={"x": 1})[1]}) == 3)
check("none of them still says 'marked'",
      "marked" not in {ask(pick={"x": 1})[1], ask(hole={"x": 1})[1],
                       ask(cal={"x": 1})[1]})
check("a junk click falls THROUGH to the hole, not to nothing",
      ask(pick={"nope": 1}, hole={"x": 192}) == (0.1, "hole"))
check("a junk hole mark falls through to calibration",
      ask(hole={"nope": 1}, cal={"x": 1728}) == (0.9, "calib"))
check("a junk calibration pin reports no source, not a bare label",
      ask(cal={"nope": 1}) == (None, None), f"{ask(cal={'nope': 1})}")
check("slot None skips the swing's clicks but not the hole's flag",
      pin_x(object(), object(), None, W) == (None, None)
      and (_state.update(pick=None, hole={"x": 192}, cal=None)
           or pin_x(object(), object(), None, W) == (0.1, "hole")))
check("no frame width is no answer at all",
      ask(pick={"x": 960}) and pin_x(object(), object(), 3, 0) == (None, None))

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
