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
# NOT RESTATED. An earlier version of this file wrote the arithmetic
# out again in Python and checked THAT against known distances -- so
# flipping a sign in the component left every arithmetic check
# passing, because they were testing the copy. Only the one check that
# matched the source text noticed. A test that cannot fail when the
# code changes is pinning the test.
_FN = SRC[SRC.index("function toFeet("):]
_FN = _FN[:_FN.index("\n  }")]
_X_EXPR = re.search(r"X: \+\(\((.+?)\)\)\.toFixed", _FN).group(1)
_Y_EXPR = re.search(r"Y: \+\(\((.+?)\)\)\.toFixed", _FN).group(1)


def to_feet(feet_per_px, dims, p):
    """`toFeet` from the component, over these numbers."""
    env = {"feetPerPx": feet_per_px,
           "dims": type("D", (), {"w": dims[0], "h": dims[1]})(),
           "p": type("P", (), {"x": p[0], "y": p[1]})()}
    x = eval(_X_EXPR.replace("dims.w", "dims.w").replace("p.x", "p.x"),
             {}, env)                                        # noqa: S307
    y = eval(_Y_EXPR, {}, env)                                # noqa: S307
    return (round(x, 1), round(y, 1))


print(__doc__.strip().splitlines()[0])
print()

print("grid pixels become feet, with the page's own axes")
# One square is one yard, so a 60 px square is 0.05 ft per pixel.
FPP = 3.0 / 60.0
DIMS = (1000.0, 800.0)          # the page
CENTRE = (500.0, 400.0)
check("the middle of the page is the origin",
      to_feet(FPP, DIMS, CENTRE), (0.0, 0.0))
# +Y IS UP THE PAGE, because the book is drawn with the front of the
# green at the bottom and front-to-back is the depth axis.
check("up the page is toward the BACK of the green",
      to_feet(FPP, DIMS, (500.0, 400.0 - 60.0)), (0.0, 3.0))
check("...and down the page is toward the front",
      to_feet(FPP, DIMS, (500.0, 400.0 + 60.0)), (0.0, -3.0))
# +X IS TO THE RIGHT as the page is drawn. The other sign is a MIRROR,
# and a mirror preserves distances -- it would measure every shot
# correctly while recording every point, the pin included, flipped
# across the green. Wrong in a way no distance could reveal.
check("right across the page is +X",
      to_feet(FPP, DIMS, (500.0 + 60.0, 400.0)), (3.0, 0.0))
check("...and left is -X",
      to_feet(FPP, DIMS, (500.0 - 60.0, 400.0)), (-3.0, 0.0))

print("a square of grid is a yard, wherever it is on the page")
# THE CHECK THAT CATCHES A SCALE ON THE WRONG AXIS: the same number of
# pixels must be the same number of feet in both directions.
p1 = to_feet(FPP, DIMS, (200.0, 200.0))
p2 = to_feet(FPP, DIMS, (200.0 + 300.0, 200.0))
p3 = to_feet(FPP, DIMS, (200.0, 200.0 + 300.0))
near("300 px across is 15 ft", math.dist(p1, p2), 15.0, 0.05)
near("...and 300 px down is the same 15 ft", math.dist(p1, p3), 15.0, 0.05)

print("the component does that arithmetic and not another")
check("+Y is measured up from the middle of the page",
      "dims.h / 2 - p.y" in _FN)
check("+X is measured right from the middle",
      "p.x - dims.w / 2" in _FN)
check("...both scaled by the grid's feet per pixel",
      _FN.count("feetPerPx") == 2)
# AN UNREADABLE PAGE MUST NOT SILENTLY BECOME A FIT. Without the
# guard, NaN feet-per-pixel would put NaN into every world point.
check("no scale means no coordinates",
      "if (!scaleReady || !dims) return null;" in _FN)

print("the grid is measured off the real book, not asked for")
# THE OPERATOR SHOULD NOT RESTATE WHAT IS PRINTED IN FRONT OF THEM.
# Each square on these pages is a square yard, so the page carries its
# own scale; the earlier version asked for it to be typed, which is
# the one step where a slip becomes invisible.
#
# NOT OCR. Reading the printed figures would make a misread digit a
# scale wrong by a clean multiple — a confident fit with no residual
# to doubt it. A pitch measured off a periodic grid is wrong by a
# little when it is wrong at all.
_BOOK = ROOT / "tools/fixtures/green_book_hole8.jpg"
check("there is a real page to measure", _BOOK.exists())

# ── THE COMPONENT'S OWN DETECTOR, RUN ───────────────────────────────
#
# RESTATED IN PYTHON, THIS CHECKED NOTHING. The first version of this
# section reimplemented the autocorrelation here and ran THAT over the
# page -- so breaking the fundamental-picking rule in the component
# (which is the subtle half: a grid correlates just as well at twice
# its pitch, so the loudest lag is a multiple about as often as it is
# the answer) left every check passing. Three restatements in one
# file, each discovered the same way: by backing the real code out and
# watching nothing fail.
#
# `profiles` and `bestPitch` are plain functions with no React in
# them, so they are lifted out of the JSX verbatim and run by node
# over the real page.
def _detect(width):
    import json
    import subprocess
    import tempfile
    _src = SRC[SRC.index("function profiles("):
               SRC.index("// How many feet one book pixel is")]
    with tempfile.TemporaryDirectory() as _td:
        _mod = Path(_td) / "grid.mjs"
        _mod.write_text(_src + "\nexport { profiles, bestPitch };\n")
        _raw = Path(_td) / "p.gray"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(_BOOK),
             "-vf", f"scale={width}:-1", "-pix_fmt", "gray",
             "-f", "rawvideo", str(_raw)], check=True)
        _run = Path(_td) / "run.mjs"
        _run.write_text(f"""
import {{ profiles, bestPitch }} from "{_mod}";
import fs from "node:fs";
const W = {width};
const buf = fs.readFileSync("{_raw}");
const H = buf.length / W;
const {{ col, row }} = profiles(buf, W, H);
const px = bestPitch(col, 6, Math.floor(W / 8));
const py = bestPitch(row, 6, Math.floor(H / 8));
console.log(JSON.stringify({{ px, py, H }}));
""")
        out = subprocess.run(["node", str(_run)], check=True,
                             capture_output=True, text=True)
        return json.loads(out.stdout)


if _BOOK.exists():
    _pitches = []
    for _w in (800, 1200, 1600):
        _r = _detect(_w)
        if _r["px"] and _r["py"]:
            _pitches.append(((_r["px"]["pitch"] + _r["py"]["pitch"]) / 2)
                            * (1986.0 / _w))
    check("a grid was found at every working size", len(_pitches), 3)
    # MEASURED BY HAND off the page's own 5 and 20 depth marks: about
    # 61 px to the yard on the 1986-wide original. A detector that
    # locked onto a harmonic would read half or double this.
    for _v in _pitches:
        near("  one square is about 61 px = 1 yard", _v, 61.5, 2.5)
    # AND THE ANSWER MUST NOT DEPEND ON HOW BIG A CANVAS IT WAS GIVEN.
    near("the answer is the same at every working size",
         max(_pitches) - min(_pitches), 0.0, 1.5)
    # SUB-PIXEL, CHECKED DIRECTLY. The tolerances above are too loose
    # to notice whole-pixel quantisation — backing the refinement out
    # failed nothing — so rather than tighten them until they happen
    # to catch it, ask the observable thing: a refined pitch is not a
    # whole number of pixels. At a 48 px pitch one pixel is 2%, and 2%
    # of a forty-foot putt is most of a foot for nothing.
    _one = _detect(1600)
    check("the pitch is refined below the pixel",
          _one["px"]["pitch"] != int(_one["px"]["pitch"]))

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

print("the overlay is warped by the matrix that gets saved")
# FIVE CLICKED POINTS AGREEING SAYS NOTHING ABOUT THE REST OF THE
# GREEN. The book's own outline lying along the real one says it
# everywhere at once -- so the fit is shown, not just computed.
#
# THE SOLVER IS RUN, NOT RESTATED. Three restatements have already
# been caught in this file by backing the real code out and watching
# nothing fail; `homographyFrom` and `apply` are plain functions, so
# they are lifted from the JSX and run by node.
def _homo(pairs, probes):
    import json
    import subprocess
    import tempfile
    _src = SRC[SRC.index("function homographyFrom("):
               SRC.index("// A 2D homography as a CSS transform")]
    with tempfile.TemporaryDirectory() as _td:
        _m = Path(_td) / "h.mjs"
        _m.write_text(_src + "\nexport { homographyFrom, apply };\n")
        _r = Path(_td) / "r.mjs"
        _r.write_text(f"""
import {{ homographyFrom, apply }} from "{_m}";
const H = homographyFrom({json.dumps(pairs)});
console.log(JSON.stringify({{
  H, out: H ? {json.dumps(probes)}.map((p) => apply(H, p)) : null }}));
""")
        return json.loads(subprocess.run(["node", str(_r)], check=True,
                                         capture_output=True,
                                         text=True).stdout)


# A known projective transform, recovered from four of its own points.
_TRUE = [1.7, 0.35, -40, -0.22, 1.1, 85, 0.0007, -0.0012, 1]


def _at(H, p):
    w = H[6] * p[0] + H[7] * p[1] + H[8]
    return ((H[0] * p[0] + H[1] * p[1] + H[2]) / w,
            (H[3] * p[0] + H[4] * p[1] + H[5]) / w)


_src4 = [(10, 20), (900, 40), (880, 700), (30, 650)]
_probe = [(400, 300), (120, 600), (850, 90)]
_res = _homo([{"from": {"x": a, "y": b},
               "to": {"x": _at(_TRUE, (a, b))[0], "y": _at(_TRUE, (a, b))[1]}}
              for a, b in _src4],
             [{"x": a, "y": b} for a, b in _probe])
check("four pairs give a transform", _res["H"] is not None)
for _i, _p in enumerate(_probe):
    _w = _at(_TRUE, _p)
    near("  a point away from all four lands where it should (x)",
         _res["out"][_i]["x"], _w[0], 1e-5)
    near("  ...and (y)", _res["out"][_i]["y"], _w[1], 1e-5)

# COLLINEAR POINTS DESCRIBE NO PLANE. Solving them anyway would hand
# the overlay a matrix of infinities and save a fit of nonsense.
_bad = _homo([{"from": {"x": i, "y": i}, "to": {"x": 2 * i, "y": 2 * i}}
              for i in (0, 1, 2, 3)], [])
check("four points on a line are refused, not solved", _bad["H"], None)

# NOT PINNED, AND SAID SO RATHER THAN FAKED: the partial pivoting in
# the solve is defensive. Backing it out fails nothing here, because
# the normal equations of four well-spread points are well-conditioned
# and never need it. A check that passed only because the case was
# easy would be worse than this sentence.
check("the overlay is drawn with that matrix", "cssMatrix(H)" in SRC)
check("...and H comes from the pairs themselves",
      "homographyFrom(pairs.map(" in SRC)
# THE PICTURE MUST NOT BE OF A MATRIX NOBODY KEEPS: the same pairs go
# to the backend, which fits them again.
check("...which are the pairs that get saved",
      "imagePoints: image, worldPoints: world" in SRC)
check("either end of a pair can be dragged",
      'side: "frame"' in SRC and 'side: "book"' in SRC)

print("the two pictures are turned to agree with each other")
# ALWAYS, AND BY CONSTRUCTION. The book is overhead with the front of
# the green at the bottom; the camera sits behind the green, so its
# front is at the top and left/right are swapped with it. A 180° turn,
# every hole.
#
# IT DOES NOT AFFECT THE FIT — a homography does not care how either
# picture was oriented, only that the pairs are the same points. It
# affects the OPERATOR, who will one day match the book's front edge
# to the frame's back edge and save a fit that measures beautifully
# and is wrong end to end.
check("the book is turned by default", "useState(true)" in
      SRC[SRC.index("const [turned"):SRC.index("const [turned") + 120])
check("...with the turn shown on the picture",
      'transform: turned ? "rotate(180deg)"' in SRC)
# A CLICK ON A TURNED PICTURE IS A CLICK ON THE OTHER CORNER, so the
# click has to make the journey back or every point is recorded in the
# wrong place -- a 180° error that the fit would absorb into a
# plausible-looking matrix.
check("...and clicks mapped back to true book pixels",
      "img.naturalWidth - p.x" in SRC and "img.naturalHeight - p.y" in SRC)
# AND THE MARKS DRAWN BACK ONTO IT, or every dot lands in the opposite
# corner from the feature it marks -- which reads as the clicks being
# recorded wrongly when they are perfectly correct.
check("...and the marks drawn where the feature is",
      "const onPage = (pt) =>" in SRC
      and "const at = onPage(p.book);" in SRC)
check("the relationship is stated, not left to be noticed",
      "the camera is behind the green" in SRC)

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
