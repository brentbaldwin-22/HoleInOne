#!/usr/bin/env python3
"""The landing scan looks at the flight, and says where it looked.

#2071: the operator is parked on green f7716 and the scan reports
"2000 dots over f3876–f4099 ... stopped at the 2000-dot cap,
f4099–f4776 not scanned". Two faults, and they are independent.

THE WINDOW WAS THE CLIP, NOT THE FLIGHT. It ran from the strike to
the end of the green half plus a pad -- 900 frames after the hard
cap -- and the dot budget is spent in frame order. The first three
seconds of a ball climbing off the tee used all two thousand dots,
the scan stopped at f4099, and the frames the ball lands in were
never looked at. A band that reaches the landing beats a window that
would have, had it got there.

THE TWO MAPPINGS DISAGREED. `_default_end_frame`, which puts the
operator on a frame, did `(impact / tee_fps) - delta`. The scan
window went through `_d3_tee_to_green`, which also carries the gap
maps. On a clip with holes those are different numbers for the same
instant -- f7716 against f3876 here, fifty-eight seconds apart --
and nothing on screen said which was which. They go through the one
helper now, right or wrong together: if the gap map is lying, the
green view is of a moment the ball is not in, and that is a thing an
operator can see.

And the scan says where the window came from, because "why is it
scanning the 3000s" was not answerable from the app.

    python3 tools/green_land_band_test.py
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADMIN = ROOT / "backend/app/routers/admin.py"
PAGE = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
sys.path.insert(0, str(ROOT / "backend"))
from app.routers.admin import (  # noqa: E402
    GREEN_LAND_SCAN_FROM_SEC, GREEN_LAND_SCAN_TO_SEC, _green_map_detail,
)

# ── 1. THE BAND IS THE FLIGHT, AND IT FITS THE BUDGET ───────────────
_span = GREEN_LAND_SCAN_TO_SEC - GREEN_LAND_SCAN_FROM_SEC
ok_("the band starts after the ball has left", GREEN_LAND_SCAN_FROM_SEC > 0,
    "%.1fs" % GREEN_LAND_SCAN_FROM_SEC)
ok_("and ends inside a normal flight", 5.0 <= GREEN_LAND_SCAN_TO_SEC <= 12.0,
    "%.1fs" % GREEN_LAND_SCAN_TO_SEC)
ok_("about 300 frames at 60fps", abs(_span * 60 - 300) < 1,
    "%d frames" % round(_span * 60))
# THE POINT OF THE CHANGE. The cap is 2000 dots spent in frame order,
# so a window that cannot be scanned whole is a window whose tail is
# never looked at -- which is what happened.
_CAP = 2000
ok_("...so the dot cap allows six on every frame of it",
    _CAP / (_span * 60.0) >= 6.0,
    "%.1f dots a frame" % (_CAP / (_span * 60.0)))

# ── 2. ONE MAPPING, BOTH HELPERS ────────────────────────────────────
_tree = ast.parse(ADMIN.read_text())
_fns = {n.name: n for n in ast.walk(_tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _calls_in(fn, name):
    return [n.lineno for n in ast.walk(_fns[fn])
            if isinstance(n, ast.Call)
            and ((isinstance(n.func, ast.Name) and n.func.id == name)
                 or (isinstance(n.func, ast.Attribute)
                     and n.func.attr == name))]


for _f in ("_default_end_frame", "_green_land_band", "_green_scan_window"):
    ok_("%s is still here" % _f, _f in _fns)

ok_("the frame the operator is parked on goes through the one helper",
    bool(_calls_in("_default_end_frame", "_d3_tee_to_green")))
# THE REGRESSION, NAMED. The plain subtraction is what made the two
# disagree; a file that reintroduces it anywhere near this function
# puts the operator back on a different clock from the scan.
_src = ADMIN.read_text()
_body = _src[_src.index("def _default_end_frame"):]
_body = _body[:_body.index("\n@router")]
ok_("...and not the plain subtraction beside it",
    "/ tee_fps) - float(delta)" not in _body)
ok_("the landing band goes through it too",
    bool(_calls_in("_green_land_band", "_d3_tee_to_green")))

# ── 3. THE WINDOW SAYS WHERE IT CAME FROM ───────────────────────────
#
# Run, not read: the detail is what the caption prints, so a shape
# change here is a caption that silently loses a field.
# The real function, with the one thing it reaches out for stubbed:
# the offset between the cameras and where it came from. Everything
# else it reports is arithmetic over its arguments.
import app.routers.admin as _admin  # noqa: E402

_admin._d3_green_delta_sec = lambda db, row: (11.04, "camera_event")
_green_map_detail = _admin._green_map_detail
_d = _green_map_detail(None, None, 128.60, 64.60, 60.0, False)
ok_("the mapping detail is computed without a database",
    _d is not None and _d.get("green_frame") == 3876,
    "%r" % _d)
if _d:
    ok_("...and separates the gap maps from the offset",
        "gap_shift_sec" in _d and "delta_sec" in _d and "delta_source" in _d,
        "%r" % sorted(_d))
    # THE NUMBERS FROM THE CLIP THIS CAME FROM. The plain subtraction
    # puts the strike at 128.60 - 11.04 = 117.56s; the mapping says
    # 64.60s. The 53s between them is the gap maps' doing and nothing
    # to do with the offset, which is the distinction the caption has
    # to draw -- a mapping that is wrong is usually wrong in exactly
    # one of them.
    ok_("...and attributes the shift to the right one",
        abs(_d["gap_shift_sec"] - (64.60 - (128.60 - 11.04))) < 0.01
        and abs(_d["delta_sec"] - 11.04) < 0.01,
        "shift %.2f, delta %.2f" % (_d["gap_shift_sec"], _d["delta_sec"]))
    ok_("...with the green frame it actually scanned from",
        _d["green_frame"] == int(round(_d["green_sec"] * 60)))
    ok_("and says when the instant falls inside a hole",
        _green_map_detail(None, None, 1.0, 1.0, 60.0, True)["in_a_hole"])

ok_("the scan reports both", '"band_from": _band_from' in _src
    and '"mapping": _map' in _src)
# AGAINST THE CALL, not the definition: the helper is defined above
# the endpoint, so comparing with the first occurrence of its name
# passed whatever the endpoint did.
ok_("...declared before anything can fail",
    _src.index("_band_from = None")
    < _src.index("_a, _b, _map = _green_land_band("))
# BOTH ENDS OF THE MAPPING, which is the point of the caption. It
# used to print only where the strike LANDED, so the one arithmetic
# anybody would check -- tee frame over tee fps, less the delta --
# needed a second dialog to do. The wording moved when the strike's
# own frame was added; what is pinned is that both frames and both
# clock readings are on it.
ok_("the caption names the frame the strike is on",
    "the strike is tee f" in PAGE and "_m.tee_frame" in PAGE)
ok_("...and the green frame it maps to",
    "it maps to green f" in PAGE and "_m.green_frame" in PAGE)
ok_("...with both clock readings, so the offset can be checked",
    "_m.tee_sec" in PAGE and "_m.green_sec" in PAGE)
ok_("...on the band the scan actually ran", "out.band_from" in PAGE)

# ── 3b. IT IS THE CLOCK, AND THE CAPTION HAS TO SHOW THAT ───────────
#
# "+10.98s between the cameras" reads like an offset somebody chose.
# It is not: `delta` IS the two cameras' first-frame wall clocks
# subtracted, so `green = tee - delta` through the gap maps is the
# clock mapping written once rather than per frame.
#
# PROVEN RATHER THAN ASSERTED. The long way round -- tee frame to an
# absolute instant, that instant to a green frame -- has to give the
# same answer, holes on both cameras included.
from datetime import datetime, timedelta  # noqa: E402

from app.services.timeline import file_at, map_across, wall_at  # noqa: E402

_T0 = datetime(2026, 12, 6, 10, 45, 23, 353000)
_G0 = _T0 + timedelta(seconds=10.98)
_D = (_G0 - _T0).total_seconds()
_TG, _GG = [(40.0, 5.0)], [(20.0, 3.0)]
_TS = 73.31
_a, _ca = map_across(_TS, _D, _TG, _GG)
_inst = _T0 + timedelta(seconds=wall_at(_TS, _TG))
_b, _cb = file_at((_inst - _G0).total_seconds(), _GG)
ok_("the offset form and the wall-clock form give the same frame",
    abs(_a - _b) < 1e-9 and _ca == _cb, "%.6f vs %.6f" % (_a, _b))
ok_("...and the green frame it picks is the same real instant",
    _G0 + timedelta(seconds=wall_at(_a, _GG)) == _inst)

# AND THE SCREEN SAYS SO. The arithmetic being right is not the same
# as anybody being able to tell, which is the whole reason this
# caption exists.
_SRC_A = (ROOT / "backend/app/routers/admin.py").read_text()
ok_("the caption prints the strike's real-world instant",
    "_m.tee_at" in PAGE)

# ── THE CHECK HAS TO BE ABLE TO FAIL ────────────────────────────────
#
# I shipped one here that could not. It resolved the strike down the
# tee timeline and the mapped green frame down the green timeline and
# compared them -- but `green_sec` is DEFINED as `tee_sec - delta`,
# so adding delta back always returns the instant it started from.
# Against a delta wrong by 2.91s it reported 0.000000s. It subtracted
# a number, added it back, and called the result agreement.
#
# This drives the real arithmetic with a deliberately wrong delta and
# asserts the old comparison would have seen nothing -- so the shape
# of the mistake is pinned, not just its absence.
_T0 = datetime(2026, 12, 6, 21, 0, 47)
_WRONG = 10.98          # what the clocks say
_TRUE = 8.07            # what two marked strikes say
_tee_sec = 74.24
_g_wrong, _ = map_across(_tee_sec, _WRONG, None, None)
_t_inst = _T0 + timedelta(seconds=wall_at(_tee_sec, None))
_g_inst = (_T0 + timedelta(seconds=_WRONG)
           + timedelta(seconds=wall_at(_g_wrong, None)))
ok_("the old instant-vs-instant check cannot see a wrong offset",
    abs((_g_inst - _t_inst).total_seconds()) < 1e-9,
    "it would have reported %.6fs" % (_g_inst - _t_inst).total_seconds())
ok_("...while the offset really is out by nearly three seconds",
    abs(_WRONG - _TRUE) > 2.9)
ok_("so the caption no longer claims the instants agree",
    "the same instant, to the frame" not in PAGE
    and "_m.green_at" not in PAGE)

# WHAT REPLACES IT: a second, independent measure of the same offset.
ok_("the mapping carries the offset the marked strikes imply",
    '"delta_measured_sec"' in _SRC_A
    and "green_impact_frame" in _SRC_A)
ok_("...and how far it disagrees with the clocks",
    '"delta_disagreement_sec"' in _SRC_A)
ok_("the caption says when the two disagree, and by how much",
    "the rigs' clocks" in PAGE and "delta_disagreement_sec" in PAGE)
ok_("...and says plainly when NOTHING has checked the clocks",
    "NOTHING HAS" in PAGE and "CHECKED IT" in PAGE)
ok_("...and only claims a check when there was one",
    "checked against the strike you marked in both views" in PAGE)
ok_("the tolerance is one green frame, not a fixed millisecond count",
    "clock_tolerance_sec" in PAGE and "1.0 / float(gfps)" in _SRC_A)
ok_("the instants come from each camera's own first-frame stamp",
    "_d3_first_frame_instants(db, row)" in _SRC_A
    and '"tee_at"' in _SRC_A)
# IT IS A LABEL, NOT A CALCULATION. A caller with no row must get a
# detail with nothing in it, never an exception and never None --
# the caption is the one thing still working when the rest is not.
ok_("...and a detail is still produced with no row at all",
    _d is not None, "%r" % _d)
ok_("...naming the gap maps separately from the offset",
    "between the cameras" in PAGE
    and "footage the " in PAGE and "ring never wrote" in PAGE)

# ── 4. THE AUTOMATIC SEARCH KEEPS ITS WIDE WINDOW ───────────────────
#
# #1780, at that call site: a fixed five-to-eight band placed
# f1326-f1626 and missed a landing at f1572-f1763 -- a hundred and
# thirty-seven frames of it never looked at. That search has a whole
# clip's budget and no cap to spend, so it keeps the wide window; the
# narrowing here is only for the capped, operator-facing scan.
_step3 = _src[_src.index("FIVE-TO-EIGHT IS A GUESS ABOUT THE SHOT"):]
_step3 = _step3[:3000]
ok_("the automatic descent search still scans the whole green window",
    "_green_scan_window(" in _step3 and "_green_land_band(" not in _step3)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
