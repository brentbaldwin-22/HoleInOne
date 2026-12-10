#!/usr/bin/env python3
"""A flight drawn by hand must survive the stray-point budget.

`_saved_green_track` drops points more than D3_MAX_COMET_SEC before the
landing, and the reason is sound: a ball FALLING onto a green crosses
the frame in well under a second, so anything three seconds earlier is
a gull, another shot's descent, a search prepending to the chain, or a
point that outlived a re-produce. One stray point 39 seconds early once
made a 47-second clip out of a six-second shot.

That case is about points NOBODY MEANT. The green view's arc tool
produces the opposite: an operator marks the tee box, presses a button
and drags a handle, and the curve that comes out is seconds long BY
CONSTRUCTION -- it is the flight, not the fall. Measured against a
budget written for accidents, most of it would have been thrown away,
and the loss logged at info level where nobody looking at the clip
would ever find it. That is this project's own worst shape: a failure
that reads like a result.

So drawn points say so, and the budget applies to what it was written
for.

    python3 tools/drawn_comet_kept_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


FPS = 30.0
LAND = 300          # the landing frame


class Row:
    id = 2173

    def __init__(self, track, landing=LAND):
        self.edit_metrics = {"swings": [
            {"idx": 1001, "green_track": track, "landing_frame": landing},
        ]}


def chain(first, last, step=3, drawn=False):
    """Points from `first` to `last` inclusive."""
    out = []
    for f in range(first, last + 1, step):
        p = {"frame": f, "x": 100 + f, "y": 200 + f}
        if drawn:
            p["drawn"] = True
        out.append(p)
    return out


# ── THE FALL ITSELF IS UNCHANGED ──────────────────────────────────
_fall = chain(LAND - 20, LAND)
_got = A._saved_green_track(Row(_fall), 1001, FPS)
ok_("a short plotted descent is kept whole", len(_got) == len(_fall))

# ── AND SO IS THE BUDGET, FOR WHAT IT WAS WRITTEN FOR ─────────────
#
# A stray point well before the landing, undrawn. This is the 47-second
# clip's point, and it still goes.
_stray = [{"frame": LAND - int(39 * FPS), "x": 5, "y": 5}] + _fall
_got = A._saved_green_track(Row(_stray), 1001, FPS)
ok_("a stray point 39s early is still dropped", len(_got) == len(_fall),
    "kept %d of %d" % (len(_got), len(_stray)))
ok_("...and the fall it was prepended to survives",
    min(p["frame"] for p in _got) == LAND - 20)

_edge = [{"frame": LAND - int(A.D3_MAX_COMET_SEC * FPS) - 2, "x": 5, "y": 5}]
ok_("a point just outside the budget is dropped",
    len(A._saved_green_track(Row(_edge + _fall), 1001, FPS)) == len(_fall))
_in = [{"frame": LAND - int(A.D3_MAX_COMET_SEC * FPS) + 2, "x": 5, "y": 5}]
ok_("a point just inside it is kept",
    len(A._saved_green_track(Row(_in + _fall), 1001, FPS)) == len(_fall) + 1)

# ── THE DRAWN FLIGHT SURVIVES ─────────────────────────────────────
#
# 4.7 seconds of arc, which is a normal flight on a mid-iron and well
# past a budget meant for a fall.
_arc = chain(LAND - int(4.7 * FPS), LAND - 21, step=1, drawn=True)
_both = _arc + _fall
_got = A._saved_green_track(Row(_both), 1001, FPS)
ok_("a 4.7s drawn flight is kept", len(_got) == len(_both),
    "kept %d of %d — the drawing was eaten by the fall's budget"
    % (len(_got), len(_both)))
ok_("...including its very first point",
    min(p["frame"] for p in _got) == LAND - int(4.7 * FPS))
ok_("...and the plotted fall is still there too",
    sum(1 for p in _got if not p.get("drawn")) == len(_fall))

# A drawn flight does NOT buy an undrawn stray a free pass.
_mixed = [{"frame": LAND - int(39 * FPS), "x": 5, "y": 5}] + _both
_got = A._saved_green_track(Row(_mixed), 1001, FPS)
ok_("a stray point beside a drawn arc is still dropped",
    len(_got) == len(_both),
    "the flag has to be per point, not per track")

# ── DRAWN IS STILL BOUNDED ────────────────────────────────────────
#
# An unbounded list is how the 47-second clip happened in the first
# place, and nothing stops a bug asking for a minute of arc.
ok_("there IS a bound on drawn points",
    getattr(A, "D3_MAX_DRAWN_COMET_SEC", 0) > 0)
ok_("...set above any real flight",
    A.D3_MAX_DRAWN_COMET_SEC >= 12.0,
    "a long par 5 tee shot is in the air about 7s; 12 leaves room")
ok_("...and above the fall's budget, not below it",
    A.D3_MAX_DRAWN_COMET_SEC > A.D3_MAX_COMET_SEC)
_runaway = ([{"frame": LAND - int(40 * FPS), "x": 1, "y": 1, "drawn": True}]
            + _both)
ok_("a runaway drawn point is dropped like any other",
    len(A._saved_green_track(Row(_runaway), 1001, FPS)) == len(_both))

# ── THE ROLL-OUT RULE IS UNTOUCHED ────────────────────────────────
#
# Everything at or after the landing is the roll and is kept whatever
# its length. Adding a drawn approach must not have disturbed that.
_roll = chain(LAND, LAND + int(5 * FPS), step=3)
_got = A._saved_green_track(Row(_fall + _roll), 1001, FPS)
ok_("a five-second roll-out after the landing is kept",
    max(p["frame"] for p in _got) == LAND + int(5 * FPS))
ok_("...and so is the fall before it",
    min(p["frame"] for p in _got) == LAND - 20)

# ── THE EDITOR MARKS THEM ─────────────────────────────────────────
_page = (ROOT / "frontend" / "src" / "pages" / "AdminProduction.jsx").read_text()
ok_("the editor flags its drawn points when it saves",
    "gArcOwned.has(p.frame)" in _page and "drawn: true" in _page,
    "the backend cannot tell drawn from stray unless the editor says")
ok_("...and only the arc's own points",
    "{ ...p, drawn: true } : p" in _page)

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
