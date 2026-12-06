#!/usr/bin/env python3
"""The cutover is placed on an instant, not on a sum.

#2074 swing 1004, from the wizard: ascent 5.22 + between 0.08 +
descent 0.50 = 5.80s, "tee last has it at 15:05:24.8, green first
sees it at 15:05:24.9, including 6.00s of tee and 0.00s of green the
ring never wrote before those frames". A real shot, counted off two
real instants.

The produced clip was seventeen seconds long and held the tee well
after the tracer had stopped moving. Same swing, same numbers, and
the panel and the clip disagreed -- because the two halves convert
in OPPOSITE DIRECTIONS and only one of them went through real time.

`map_across` takes a tee instant to the green file and carries both
gap maps. Going back the other way was `green + delta`, a plain sum,
in three places: the cutover, the tee hold, and the frame the tracer
is timed to. With 6.00s missing from the tee file before the strike,
the tee second that shares an instant with the green cutover is six
seconds EARLIER than that sum -- so the clip ran six seconds past
the moment it should have changed camera.

`map_back` is that direction, and the produce uses it.

    python3 tools/cutover_wall_test.py
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADMIN = ROOT / "backend/app/routers/admin.py"
sys.path.insert(0, str(ROOT / "backend"))

from app.services.timeline import map_across, map_back  # noqa: E402

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])

# ── 1. THE SWING, BOTH WAYS ─────────────────────────────────────────
FPS = 60.0
DELTA = 11.05
TEE_GAPS = [[20.0, 6.0]]        # 6.00s the tee ring never wrote
GREEN_GAPS = []                 # the green was clean on this one
DESCENT_FIRST_F = 8035          # the green first sees the ball
LEAD = 1.0

_cutover_green = DESCENT_FIRST_F / FPS - LEAD
_plain = _cutover_green + DELTA
_real, _ = map_back(_cutover_green, DELTA, TEE_GAPS, GREEN_GAPS)

ok_("the wizard's green cutover is 132.92s",
    abs(_cutover_green - 132.92) < 0.01, "%.2fs" % _cutover_green)
ok_("a plain sum puts the tee six seconds late",
    abs((_plain - _real) - 6.0) < 1e-9,
    "%.2fs vs %.2fs" % (_plain, _real))
# THE CHECK THAT MATTERS, and the arithmetic to get right while
# writing it: the cut is a lead before the green FIRST SEES the
# ball, which is `ascent + between - lead`. Not the flight less the
# lead -- the descent's half second runs on after that first
# sighting, so taking the lead off the 5.80s total puts the cut half
# a second late. The panel's own breakdown is 5.22 + 0.08 + 0.50.
IMPACT_F = 8020
ASCENT, BETWEEN, DESCENT = 5.22, 0.08, 0.50
_impact_wall = IMPACT_F / FPS
ok_("the panel's parts are the 5.80s flight",
    abs((ASCENT + BETWEEN + DESCENT) - 5.80) < 0.01)
ok_("the real one lands where the tracer stops",
    abs((_real - _impact_wall) - (ASCENT + BETWEEN - LEAD)) < 0.02,
    "%.2fs after the strike, line stops at %.2fs"
    % (_real - _impact_wall, ASCENT + BETWEEN))
ok_("...which is 4.30s, inside a flight of 5.80s",
    abs((_real - _impact_wall) - 4.30) < 0.02,
    "%.2fs" % (_real - _impact_wall))
ok_("the plain sum ran 10.30s, well past the whole flight",
    abs((_plain - _impact_wall) - 10.30) < 0.02,
    "%.2fs" % (_plain - _impact_wall))

# ── 2. IT IS THE INVERSE, AND A CLEAN PAIR IS UNTOUCHED ─────────────
_there = map_across(140.0, DELTA, TEE_GAPS, GREEN_GAPS)[0]
_back = map_back(_there, DELTA, TEE_GAPS, GREEN_GAPS)[0]
ok_("there and back is where you started", abs(_back - 140.0) < 1e-9,
    "%.4f" % _back)
ok_("a clean pair is still the plain sum",
    map_back(100.0, DELTA)[0] == 100.0 + DELTA)
ok_("...in both directions",
    abs(map_across(111.05, DELTA)[0] - 100.0) < 1e-9)
# INSIDE the hole, in wall terms: the hole sits at file offset 20
# with nothing missing before it, so it runs from wall 20 to wall
# 26. The first draft of this check asked about wall 16, which is
# before the hole starts and is correctly not clamped.
ok_("and an instant inside a tee hole says so",
    map_back(22.0, 0.0, [[20.0, 6.0]], None) == (20.0, True),
    "%r" % (map_back(22.0, 0.0, [[20.0, 6.0]], None),))

# ── 3. THE PRODUCE USES IT WHEREVER IT CONVERTS BACK ────────────────
_src = ADMIN.read_text()
_tree = ast.parse(_src)
_fns = {n.name: n for n in ast.walk(_tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
ok_("the inverse has a helper of its own", "_d3_green_to_tee" in _fns)

# THE THREE SITES, by what each one places. A whole-file count would
# pass with any one of them still summing.
for _what, _anchor in (
    ("the cutover", "_cut_tee, _ = _d3_green_to_tee("),
    ("the tee hold", "_land_tee, _ = _d3_green_to_tee("),
    ("the tracer's target frame", "_tf = _d3_green_to_tee("),
):
    ok_("%s is converted through real time" % _what, _anchor in _src)

# AND NOWHERE IN THE PRODUCE STILL SUMS. This is the regression: a
# fourth site added later, or one of these reverted, reads as a sum
# of a green second and the delta.
_bad = [ln for ln in _src.splitlines()
        if "+ float(delta)" in ln and not ln.strip().startswith("#")]
ok_("no green instant is turned into a tee one by addition",
    not _bad, "; ".join(x.strip()[:60] for x in _bad))

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
