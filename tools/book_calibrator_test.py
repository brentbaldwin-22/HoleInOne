#!/usr/bin/env python3
"""Calibrating a green camera against a yardage book.

WHY IT IS EXACT AND NOT A TRICK. A putting surface is a plane. The
book is an orthographic view of that plane with a printed scale; the
camera is an oblique view of the same plane. Two views of one plane
are related by a homography, so clicking the same feature in both
pictures is a correspondence in the strict sense.

WHAT IT REPLACES AND WHY. The old flow was "click a point, then type
where it is in feet", and typing is where the error got in: a mis-read
yardage is invisible afterwards, and on a FOUR-point fit it is
invisible for ever, because eight equations and eight unknowns pass
through the points exactly however wrong they are. That is the whole
story of a ball a few paces from the flag reading 343 ft.

WHAT IS PINNED HERE is the arithmetic -- clicks on a drawing becoming
feet -- because that is the part no one can see is wrong by looking at
the screen, and the shape of the thing it saves, because it must be
the same calibration the typed flow makes and not a second kind.

    python3 tools/book_calibrator_test.py
"""
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "frontend/src/components/GreenBookCalibrator.jsx").read_text()
WIZ = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


def near(label, got, want, tol=0.05):
    ok = got is not None and abs(got - want) <= tol
    print("  %-62s %s" % (label, "ok" if ok else
                          "FAIL got %r (want %r)" % (got, want)))
    if not ok:
        FAILED.append(label)


# ── THE COMPONENT'S OWN TWO EXPRESSIONS, LIFTED AND RUN ─────────────
#
# NOT RESTATED. The first version of this file wrote the arithmetic out
# again in Python and checked THAT against known distances -- so
# flipping the sign in the component left every arithmetic check
# passing, because they were testing the copy. Only the one check that
# matched the source text noticed. A test that cannot fail when the
# code changes is pinning the test.
#
# These are the same four operations in both languages, so reading the
# expressions out and evaluating them here runs the real thing.
_FN = SRC[SRC.index("function toFeet("):]
_FN = _FN[:_FN.index("\n  }")]
_X_EXPR = re.search(r"X: \+\(\((.+?)\) \* k\)\.toFixed", _FN).group(1)
_Y_EXPR = re.search(r"Y: \+\(\((.+?)\) \* k\)\.toFixed", _FN).group(1)


def to_feet(axis_a, axis_b, feet, p):
    """`toFeet` from the component, over these numbers."""
    ux, uy = axis_b[0] - axis_a[0], axis_b[1] - axis_a[1]
    length = math.hypot(ux, uy)
    if not length:
        return None
    env = {"k": feet / length, "nx": ux / length, "ny": uy / length,
           "dx": p[0] - axis_a[0], "dy": p[1] - axis_a[1]}
    return (round(eval(_X_EXPR, {}, env) * env["k"], 1),   # noqa: S307
            round(eval(_Y_EXPR, {}, env) * env["k"], 1))


print(__doc__.strip().splitlines()[0])
print()

print("the book's scale turns clicks into feet")
# A book photographed square: front of the green at the bottom, back
# at the top, 45 ft apart (the 5 and 20 depth marks of a real page).
A, B = (100.0, 900.0), (100.0, 400.0)      # 500 px = 45 ft
check("the origin is the front click", to_feet(A, B, 45.0, A), (0.0, 0.0))
check("the back click is the whole depth away",
      to_feet(A, B, 45.0, B), (0.0, 45.0))
# HALFWAY IS HALFWAY, which is the check that catches a scale applied
# to the wrong axis or inverted.
check("halfway up is half the depth",
      to_feet(A, B, 45.0, (100.0, 650.0)), (0.0, 22.5))

print("...and across the green, at right angles to it")
# 500 px to the RIGHT of the origin is 45 ft of X and no Y.
check("a point beside the origin is pure X",
      to_feet(A, B, 45.0, (600.0, 900.0)), (45.0, 0.0))
check("...and the sign is consistent across the axis",
      to_feet(A, B, 45.0, (-400.0, 900.0)), (-45.0, 0.0))

print("a book photographed crooked still reads true")
# THE REASON THE AXIS IS TWO CLICKS AND NOT AN ASSUMPTION. Nobody
# screenshots a page square, and an assumed "up is back" would put
# every point wrong by the rotation.
import math as _m
ang = _m.radians(30)
A2 = (0.0, 0.0)
B2 = (500.0 * _m.sin(ang), -500.0 * _m.cos(ang))   # 500 px, tilted 30°
x2, y2 = to_feet(A2, B2, 45.0, B2)
near("the back click is still the full depth", y2, 45.0, 0.1)
near("...with no sideways component", x2, 0.0, 0.1)
# A point 500px along the PERPENDICULAR must read 45 ft of pure X.
perp = (500.0 * _m.cos(ang), 500.0 * _m.sin(ang))
x3, y3 = to_feet(A2, B2, 45.0, perp)
near("a point square to the axis is pure X", x3, 45.0, 0.1)
near("...with no depth component", y3, 0.0, 0.1)

print("distances survive the conversion, which is the whole job")
# TWO POINTS, ANY TWO: the feet between them must match the pixels
# between them times the scale, or the fit is being taught a green of
# the wrong size.
p1, p2 = (220.0, 700.0), (640.0, 310.0)
f1 = to_feet(A, B, 45.0, p1)
f2 = to_feet(A, B, 45.0, p2)
near("the gap in feet matches the gap in pixels",
     math.dist(f1, f2),
     math.dist(p1, p2) * (45.0 / 500.0), 0.1)

print("the component does that arithmetic and not another")
_fn = SRC[SRC.index("function toFeet("):]
_fn = _fn[:_fn.index("\n  }")]
check("+X is to the right as the book is read",
      "(dy * nx) - (dx * ny)" in _fn)
check("+Y is along the two axis clicks", "(dx * nx) + (dy * ny)" in _fn)
check("...scaled by feet per book pixel", "feet / len" in _fn)
# A ZERO-LENGTH AXIS is two clicks in the same place; dividing by it
# would put NaN into every world point and save a fit of nonsense.
check("a zero-length axis is refused, not divided by",
      "if (!len) return null;" in _fn)

print("clicks are taken in the image's own pixels")
# The homography is fitted in the camera's coordinate space, so a
# browser-scaled click would bake the display scale into the matrix.
check("native pixels, not displayed ones",
      "img.naturalWidth" in SRC and "img.naturalHeight" in SRC)

print("it saves the same kind of calibration as the typed flow")
check("through the one endpoint", "api.calibrateGreenCamera(" in SRC)
check("...with image points from the frame and world points from the "
      "book", "imagePoints: image, worldPoints: world" in SRC)
check("...and the pin as one of the pairs, if named",
      "{ image: image[pinPair], world: world[pinPair] }" in SRC)
# THE BOOK IS A RULER, NOT A RECORD: read in the browser, never sent.
check("the book image is never uploaded",
      "URL.createObjectURL" in SRC and "book" not in SRC.split(
          "api.calibrateGreenCamera(")[1][:200])

print("four points cannot be checked, and it says so")
check("saving is refused below four", "pairs.length < 4 || busy" in SRC)
check("...and four is called out as unverifiable",
      "cannot be checked" in SRC)
check("...with the residual reported when there is one",
      "rms_error_ft" in SRC)

print("it is reachable from where the distance is read")
check("the rail opens it", "<GreenBookCalibrator" in WIZ)
check("...on the frame being measured, not a live grab",
      "frameSrc={calFrame || green?.image_url || null}" in WIZ)
check("...and re-reads the calibration state after saving",
      "onSaved={() => loadCalInfo()}" in WIZ)

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
