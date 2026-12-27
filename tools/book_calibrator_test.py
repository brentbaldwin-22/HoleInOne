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
_X_EXPR = re.search(r"X: \+\((.+?)\)\.toFixed", _FN).group(1)
_Y_EXPR = re.search(r"Y: \+\((.+?)\)\.toFixed", _FN).group(1)


def to_feet(feet_per_px, dims, p):
    """`toFeet` from the component, over these numbers."""
    env = {"feetPerPx": feet_per_px,
           "bookDims": type("D", (), {"w": dims[0], "h": dims[1]})(),
           "p": type("P", (), {"x": p[0], "y": p[1]})()}
    x = eval(_X_EXPR, {}, env)                                # noqa: S307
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
      "bookDims.h / 2 - p.y" in _FN)
check("+X is measured right from the middle",
      "p.x - bookDims.w / 2" in _FN)
check("...both scaled by the grid's feet per pixel",
      _FN.count("feetPerPx") == 2)
# AN UNREADABLE PAGE MUST NOT SILENTLY BECOME A FIT. Without the
# guard, NaN feet-per-pixel would put NaN into every world point.
check("no scale means no coordinates",
      "if (!scaleReady || !bookDims) return null;" in _FN)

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
check("...and the flag, when marked, as its own pair",
      "pin: pinOut" in SRC)
# THE PAGE IS NOW KEPT, AND THAT IS A DELIBERATE REVERSAL. It was a
# ruler read in the browser and never sent, which was right until the
# fit had to stand for every swing until changed: standing means
# coming back, seeing the outline where you left it and moving one
# corner, and that needs the page. It goes to its own endpoint, not
# into the calibration body, so the drawing and the mapping stay
# separable -- see tools/green_book_persists_test.py for what the
# server then guarantees about them.
check("the page is uploaded to be kept, once",
      "api.uploadGreenBook(adminPassword, cam.id, bookFile)" in SRC)
# AND IT GOES FIRST. The corners about to be saved are pixel positions
# IN that page; stored against a page the server has not got, they
# reopen as an outline nobody can check.
_save = SRC[SRC.index("  async function save()"):]
_save = _save[:_save.index("\n  }")]
check("...before the corners that are measured against it",
      _save.index("uploadGreenBook") < _save.index("calibrateGreenCamera"))
check("...and the corners travel with the fit they produced",
      "book: {" in _save and "corners: cornersOut," in _save)

print("it opens on what is already stored, not on a file picker")
# THE OPERATOR'S ASK: "if i set that calibration (also upload the green
# graphic), have that persist for every swing until it's changed."
check("the camera's stored page and corners are fetched on open",
      "api.getGreenCalibration(adminPassword, cam.id)" in SRC)
check("...the controls restored exactly where they were left",
      "if (b?.params && Number.isFinite(b.params.s)) {" in SRC
      and "setParams(b.params);" in SRC)
# A CALIBRATION SAVED BEFORE THE CONTROLS EXISTED has only corners.
# They come back as a hand-placed outline rather than being thrown
# away or re-read as controls that might not describe them.
check("...and an older save comes back as its corners",
      "setFreeQuad(b.corners.map(([x, y]) => ({ x, y })));" in SRC)
check("...and the turn with them", "setTurned(b.turned)" in SRC)
# FETCHED AS A BLOB, NOT POINTED AT. The grid is measured by reading
# pixels back off a canvas, and a cross-origin image taints the canvas
# -- which in dev is the difference between the detector working and
# failing with no reason given.
# THE PAGE IS THE BUNDLED MAP NOW, so there is no stored copy to read back
# (and no grid to measure: the scale is a constant).
check("the page shown is always the bundled map",
      "await loadTvMap();" in SRC and "TV_MAP_URL" in SRC)
# AND THE SCALE SURVIVES TOO, so an operator who had to type a pitch
# once is not asked to type it again -- the second typing being a
# second chance to type it wrong.
# THE SCALE IS NOT ASKED FOR AT ALL NOW: the TeeVision map is the only page
# and its scale is a constant (a square is a yard), so nothing is typed.
check("the scale is the TeeVision map's own, never typed",
      "const feetPerPx = TV_MAP_FPP;" in SRC and "manualPitch" not in SRC)

print("four corners cannot be checked by arithmetic, and it says so")
# EIGHT EQUATIONS, EIGHT UNKNOWNS: a four-point fit passes through its
# points exactly however wrong they are, so the backend's residual is
# None and there is nothing numerical left to doubt it with. Saying
# "no residual" where the old flow said "rms 0.4 ft" is the honest
# report, and the outline lying along the real green -- which is every
# point on the surface, not four of them -- is the check that replaces
# it.
check("saving is refused until there is a matrix",
      "!scaleReady || !H || busy" in SRC)
check("...and the exact fit is called out as unverifiable",
      "exact fit, so there is no residual" in SRC)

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
check("...and H comes from the corners themselves",
      "homographyFrom(bookCorners().map((c, i) => ({ from: c, to: quad[i] })))"
      in SRC)
# THE PICTURE MUST NOT BE OF A MATRIX NOBODY KEEPS: the same pairs go
# to the backend, which fits them again.
check("...which are the corners that get saved",
      "quad.map((p) => [Math.round(p.x), Math.round(p.y)])" in SRC
      and "const cornersOut = outline.map(" in SRC)

print("move, size, rotate and tilt — and nothing that distorts the page")
# WHAT THE OPERATOR ASKED FOR: "can i have a rotate button on the image
# and also a tilt and also an enlarge/shrink and also a move button.
# those functions will all keep the same proportions."
#
# WHY IT IS A REAL CONSTRAINT AND NOT A CONVENIENCE. Four free corners
# can be dragged into any quadrilateral at all, including ones no
# camera could produce -- a page wider at one end than perspective
# allows, a page squashed out of its printed shape. Every one of those
# is a mapping that measures confidently and wrongly, and none of them
# looks wrong on screen, because the outline can be made to follow the
# green's edge while the grid inside it is nonsense. Parameterising
# the placement by the five freedoms a real camera has is what removes
# that whole class of error.
#
# LIFTED AND RUN, NOT RESTATED. Three restatements have already been
# caught in this file by backing the real code out and watching
# nothing fail.
def _place(calls):
    import json
    import subprocess
    import tempfile
    _src = SRC[SRC.index("const TILT_D ="):
               SRC.index("// One control: a name")]
    with tempfile.TemporaryDirectory() as _td:
        _m = Path(_td) / "p.mjs"
        _m.write_text(_src
                      + "\nexport { quadFrom, paramsFromQuad, foreshorten };\n")
        _r = Path(_td) / "r.mjs"
        _r.write_text(f"""
import {{ quadFrom, paramsFromQuad }} from "{_m}";
import {{ foreshorten }} from "{_m}";
const out = {json.dumps(calls)}.map(([fn, p, a]) =>
  fn === "quad" ? quadFrom(p, a)
  : fn === "short" ? foreshorten(p, a) : paramsFromQuad(p, a));
console.log(JSON.stringify(out));
""")
        return json.loads(subprocess.run(["node", str(_r)], check=True,
                                         capture_output=True,
                                         text=True).stdout)


ASPECT = 1889 / 1986          # the real page's printed shape
def _edge(q, i, j):
    return math.dist((q[i]["x"], q[i]["y"]), (q[j]["x"], q[j]["y"]))


_flat = {"cx": 500, "cy": 400, "s": 300, "rot": 0.4, "tilt": 0}
_big = {**_flat, "s": 600}
_spun = {**_flat, "rot": -1.1}
_q, _qb, _qs = _place([["quad", _flat, ASPECT], ["quad", _big, ASPECT],
                       ["quad", _spun, ASPECT]])
# UNTILTED IT IS A RECTANGLE OF THE PAGE'S OWN SHAPE. If this is wrong
# the page is being stretched before anybody has touched a control.
near("square-on, both widths are the same",
     _edge(_q, 0, 1) - _edge(_q, 3, 2), 0.0, 1e-9)
near("...and the shape on screen is the page's printed shape",
     _edge(_q, 0, 3) / _edge(_q, 0, 1), ASPECT, 1e-9)
near("sizing scales every edge by the same amount",
     _edge(_qb, 0, 1) / _edge(_q, 0, 1), 2.0, 1e-9)
near("...and leaves the shape alone",
     _edge(_qb, 0, 3) / _edge(_qb, 0, 1), ASPECT, 1e-9)
near("rotating leaves the shape alone too",
     _edge(_qs, 0, 3) / _edge(_qs, 0, 1), ASPECT, 1e-9)
near("...and its size", _edge(_qs, 0, 1) - _edge(_q, 0, 1), 0.0, 1e-9)

# TILT IS THE ONE CONTROL THAT CHANGES THE OUTLINE, and it changes it
# the way distance does: the far edge shortens. A linear "squash the
# top" would put the corners right and the gridlines between them
# wrong, which is the error you cannot see.
_t = _place([["quad", {"cx": 500, "cy": 400, "s": 300, "rot": 0,
                       "tilt": 0.5}, ASPECT]])[0]
check("tilting shortens the far edge", _edge(_t, 0, 1) < _edge(_t, 3, 2))
# AND THE PAGE DOES NOT RUN AWAY WHILE YOU TILT IT. Perspective
# makes the near edge grow as the page swings toward the eye;
# unnormalised, winding the tilt up threw the page across the screen
# and the operator chased it with the size control. The outline is
# scaled back onto its near edge, so tilt changes the shape and
# nothing else.
_t0 = _place([["quad", {"cx": 500, "cy": 400, "s": 300, "rot": 0,
                        "tilt": 0}, ASPECT]])[0]
near("tilting does not also resize the page",
     _edge(_t, 3, 2) - _edge(_t0, 3, 2), 0.0, 1e-9)

print("the tilt reaches far enough to be useful")
# "i need to be able to tilt even more than this." It could not: the
# eye was fixed three page-widths away, which is nearly orthographic,
# so at the end of the slider the far edge was still over half the
# near one -- nothing like a camera on a post looking across a green.
# Pinned to the page's own half-height instead, the far edge reaches
# about a ninth.
_r_end = _place([["short", 1.48, ASPECT]])[0]
check("at the end of the travel the far edge is under a fifth",
      _r_end < 0.2)
check("...and square-on is still square-on",
      _place([["short", 0.0, ASPECT]])[0], 1.0)
# THE SLIDER IS NOT THE ANGLE. Most of the foreshortening arrives in
# the first thirty degrees, so an angle slider wastes two thirds of
# its travel and still does not reach. Sliding in the sine spreads it.
_mid = _place([["short", math.asin(0.5), ASPECT]])[0]
check("half-way along the bar is half-way through the effect",
      0.3 < _mid < 0.55)
check("...and the control really does run in the sine",
      "value={Math.sin(params.tilt)}" in SRC
      and "tilt: Math.asin(v)" in SRC)
check("...reported as what it does, not as an angle",
      "far edge {Math.round(foreshorten(params.tilt, aspect) * 100)}%" in SRC)

print("going back to the controls does not move the calibration")
# AN OUTLINE DRAGGED CORNER BY CORNER may be one the controls can
# describe exactly, or one they cannot. Adopting the nearest thing
# they can would move the mapping without saying so, so the estimate
# is checked against the outline it claims to reproduce.
for _p in ({"cx": 500, "cy": 400, "s": 300, "rot": 0, "tilt": 0},
           {"cx": 640, "cy": 360, "s": 420, "rot": 0.33, "tilt": 0.6},
           {"cx": 200, "cy": 700, "s": 150, "rot": -1.1, "tilt": -0.4}):
    _target = _place([["quad", _p, ASPECT]])[0]
    _est = _place([["params", _target, ASPECT]])[0]
    _got = _place([["quad", _est, ASPECT]])[0]
    near("  a placed page is recovered from its own outline",
         max(math.dist((a["x"], a["y"]), (b["x"], b["y"]))
             for a, b in zip(_target, _got)), 0.0, 1e-6)
# AND A QUAD NO CAMERA COULD MAKE is not quietly claimed. The number
# here is the gap the component measures before deciding; it refuses
# anything over a few pixels.
_bogus = [{"x": 100, "y": 100}, {"x": 900, "y": 140},
          {"x": 700, "y": 700}, {"x": 150, "y": 500}]
_be = _place([["params", _bogus, ASPECT]])[0]
_bg = _place([["quad", _be, ASPECT]])[0]
check("a hand-mangled outline is visibly not reproduced",
      max(math.dist((a["x"], a["y"]), (b["x"], b["y"]))
          for a, b in zip(_bogus, _bg)) > 20)
check("...and the component refuses it rather than adopting it",
      "if (off > Math.max(4, (frameDims?.w || 1000) * 0.006)) return false;"
      in SRC)
# THE DEPARTURE IS NAMED. A hand-moved corner is a real option -- a
# camera off to one side sees the page turned about its upright, which
# five freedoms cannot reach -- but it gives up the guarantee, and
# giving one up quietly is the thing to avoid.
check("a hand-moved corner is announced, not silent",
      "a corner has been moved by hand" in SRC)
check("...and is not saved as though the controls described it",
      "params: (freeQuad || usePairs) ? null : params," in SRC)

print("dragging the page moves it")
# WHY IT DID NOT. An <img> starts a native HTML5 drag on pointerdown
# -- the ghost-image kind, for dropping pictures into other windows --
# and the browser cancels the pointer stream when it does. pointerdown
# arrived; not one pointermove ever followed. Nothing in the handlers
# was wrong, which is exactly why it read as the controls being dead,
# and why the attribute that prevents it is worth a check of its own:
# it looks like decoration and it is the whole mechanism.
_IMG = SRC[SRC.index('<img ref={frameRef}'):]
_IMG = _IMG[:_IMG.index("/>")]
check("the frame image cannot start a native drag",
      "draggable={false}" in _IMG)
check("...and the page image cannot either",
      'src={bookUrl} alt="" draggable={false}' in SRC)
_START = SRC[SRC.index("  function startMove(e)"):]
_START = _START[:_START.index("\n  }")]
check("a drag that outruns the pointer keeps hold of it",
      "setPointerCapture(e.pointerId)" in _START)
check("...and the browser's own gesture is called off",
      "e.preventDefault();" in _START)
# AND THE SLIDERS REACH OFF THE PICTURE. The page's centre is not
# always on screen -- a strongly tilted page hangs off the edge -- so
# a range that stopped at the frame's own width could not place it.
check("the move sliders reach well beyond the frame",
      "min={-(frameDims?.w || 1920) * 1.5}" in SRC
      and "max={(frameDims?.w || 1920) * 2.5}" in SRC)

print("the page can be made as big as the job needs")
# "i need to be able make it bigger." The bar stopped at one and a
# half frame-widths, and that is not enough: a page tilted until its
# far edge is a tenth of its near one shows only a sliver of itself
# across the picture, so matching a green can want the page several
# times wider than the picture is.
check("the size bar reaches many times the frame",
      "max={Math.log((frameDims?.w || 1920) * 25)}" in SRC)
# AND IT RUNS IN RATIOS. A fixed step in pixels is a huge jump when
# the page is small and nothing at all when it is large; a fixed step
# in ratio is the same visible change wherever you are on the bar.
check("...logarithmically, so the step is a ratio not a pixel count",
      "value={Math.log(Math.max(SIZE_MIN, params.s))}" in SRC
      and "s: Math.exp(v)" in SRC)
check("...and the nudges multiply rather than add",
      "onLess={() => scaleBy(1 / 1.03)}" in SRC
      and "s: Math.max(SIZE_MIN, Math.min(SIZE_MAX, v.s * f))" in SRC)
# A RATIO SLIDER STILL HAS TO KEEP THE SHAPE. Scaling in log space is
# the same uniform scale as before, so this is the proportion check
# run at a size the old bar could not reach.
_huge = _place([["quad", {"cx": 500, "cy": 400, "s": 9000, "rot": 0.4,
                          "tilt": 0}, ASPECT]])[0]
near("a page 30x the frame is still the page's own shape",
     _edge(_huge, 0, 3) / _edge(_huge, 0, 1), ASPECT, 1e-9)
# THE FAR CORNERS GO A LONG WAY OUT under a strong tilt, and drawn
# where they really are they landed on top of the sliders halfway
# down the dialog.
check("off-picture corner chips are held at the edge",
      "Math.max(-20, Math.min(frameDims.w + 20, pt.x))" in SRC)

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
check("the relationship is stated, not left to be noticed",
      "FRONT of the green at the bottom. The green camera sits BEHIND"
      in SRC)

print("the corners ARE the interaction, with nothing to click first")
# WHAT WENT WRONG THE FIRST TIME, in the operator's words: "it doesn't
# look like anything changed? how do i use the overlay?" The overlay
# was computed from four CLICKED pairs, so with none clicked there was
# nothing to see -- the thing meant to make the job easy was something
# you had to finish the job to see. Nothing about the arithmetic was
# wrong; the order of the work was.
_BODY = SRC[SRC.index("export default function GreenBookCalibrator("):]
# COMMENTS ARE NOT CODE, and this check is about the code: the comment
# that explains why there are no pairs says the word "pairs". Five
# checks in this session matched prose instead of code, two of them
# prose that had just been written to describe the thing being
# searched for.
_CODE = "\n".join(ln for ln in _BODY.splitlines()
                  if not ln.strip().startswith("//"))
# POINT PAIRS ARE BACK, AS AN OPTION, ON THE OPERATOR'S REQUEST ("calibrate
# by clicking spots on the green and mapping them to the rendering"). What
# went wrong the first time was the ORDER -- no overlay until four pairs --
# so the outline stays the default and pairs are a mode the operator picks.
check("the outline is still the default; pairs are an opt-in mode",
      'useState("fit")' in _CODE and 'mode === "pairs"' in _CODE)
check("the page is laid out the moment the frame loads",
      "if (!params && !freeQuad) resetParams();" in _BODY)
check("...so the book is over the green before anything is touched",
      "const HFit = (quad && bookDims)" in _BODY)
# A GREEN SEEN FROM BEHIND puts its far corners near the horizon and
# sometimes past the edge of the picture, so a handle must be
# draggable off the frame. That means measuring the pointer against
# the FRAME's own box rather than whatever element it is over.
check("a handle can be taken past the edge of the frame",
      "const img = frameRef.current;" in
      _BODY[_BODY.index("function frameXY("):])
check("...and the overlay does not swallow the pointer",
      'overflow: "hidden", pointerEvents: "none"' in _BODY)

# ── THE CORNER ORDER, RUN ────────────────────────────────────────────
#
# THE ONE PLACE A 180° ERROR CAN STILL HIDE. The handles are labelled
# by where they sit ON SCREEN, and the book on screen is turned, so
# handle one must be the book pixel that the turn puts at the top
# left. Get that mapping wrong and the fit is end-for-end: it measures
# beautifully and reports every distance from the wrong end of the
# green. Lifted and run, not restated.
def _corners(turned, w, h):
    import json
    import subprocess
    import tempfile
    _b = SRC[SRC.index("  function bookCorners() {"):]
    _b = _b[_b.index("{") + 1:_b.index("\n  }")]
    with tempfile.TemporaryDirectory() as _td:
        _m = Path(_td) / "c.mjs"
        _m.write_text("export function bookCorners(turned, bookDims) {"
                      + _b + "\n}\n")
        _r = Path(_td) / "r.mjs"
        _r.write_text(f"""
import {{ bookCorners }} from "{_m}";
console.log(JSON.stringify(bookCorners({json.dumps(bool(turned))},
  {{ w: {w}, h: {h} }})));
""")
        return json.loads(subprocess.run(["node", str(_r)], check=True,
                                         capture_output=True,
                                         text=True).stdout)


_W, _H = 1000.0, 800.0
_turned = _corners(True, _W, _H)
check("turned, the first handle is the page's far corner",
      [(c["x"], c["y"]) for c in _turned],
      [(_W, _H), (0.0, _H), (0.0, 0.0), (_W, 0.0)])
# WHICH IS WHAT A 180° TURN DOES: the pixel drawn at the display's top
# left is the one at the page's bottom right.
_plain = _corners(False, _W, _H)
check("unturned, it is the page's own top left",
      [(c["x"], c["y"]) for c in _plain],
      [(0.0, 0.0), (_W, 0.0), (_W, _H), (0.0, _H)])
# AND IN FEET, which is what actually gets saved: the handle the
# operator puts at the FRONT of the green must carry a front-of-green
# coordinate. Front is -Y, because the page is drawn front-at-bottom.
_f0 = to_feet(FPP, (_W, _H), (_turned[0]["x"], _turned[0]["y"]))
check("...and that handle is at the front of the green in feet",
      _f0[1] < 0)
check("...on the right-hand side of it as the book is drawn",
      _f0[0] > 0)
_f3 = to_feet(FPP, (_W, _H), (_turned[3]["x"], _turned[3]["y"]))
check("the handle opposite it is at the back",
      _f3[1] > 0)

print("the flag comes back through the same matrix")
# NOT A SECOND MEASUREMENT. The operator clicks the flag on the frame
# and the fit itself says where that is on the green, so the pin
# cannot disagree with the calibration it is stored beside -- and if
# the fit is wrong, the pin is wrong in exactly the same way, which is
# visible, rather than wrong differently, which is not.
check("the inverse is fitted from the same four correspondences",
      "homographyFrom(corners.map((c, i) =>" in _BODY
      and "({ from: quad[i], to: c })" in _BODY)
_fwd = _homo([{"from": {"x": a, "y": b},
               "to": {"x": _at(_TRUE, (a, b))[0], "y": _at(_TRUE, (a, b))[1]}}
              for a, b in _src4], [{"x": 400, "y": 300}])
_back = _homo([{"from": {"x": _at(_TRUE, (a, b))[0],
                         "y": _at(_TRUE, (a, b))[1]},
                "to": {"x": a, "y": b}} for a, b in _src4],
              [_fwd["out"][0]])
near("a frame point inverts to the book pixel it came from (x)",
     _back["out"][0]["x"], 400.0, 1e-4)
near("...and (y)", _back["out"][0]["y"], 300.0, 1e-4)

print("it is reachable from where the distance is read")
check("the rail opens it", "<GreenBookCalibrator" in WIZ)
check("...on the frame being measured, not a live grab",
      "frameSrc={calFrame || green?.image_url || null}" in WIZ)
check("...and re-reads the calibration state after saving",
      "onSaved={() => loadCalInfo()}" in WIZ)
# "READY" DOES NOT SAY HOW OLD. A fit stands until changed, so its age
# is the whole of its provenance -- and the age is the first thing
# anybody wants when a distance looks wrong.
check("the rail says when the fit was set, and that it stands",
      "stands for every swing until changed" in WIZ)
check("...from a field the server actually sends",
      '"calibrated_at": (cam.green_homography or {}).get("calibrated_at")'
      in (ROOT / "backend/app/routers/admin.py").read_text())

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
