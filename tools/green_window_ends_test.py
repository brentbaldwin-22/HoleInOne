#!/usr/bin/env python3
"""A green recording that ends before the swing must say so.

#2074, green view in the wizard: `400: {"detail":"empty frame
window"}` and nothing else. True of every way that window can come
back empty, and useful for none of them.

What had happened: the two recordings are not the same length. The
green camera stops on its own and the tee keeps going -- measured on
#2058, a 233s tee against a 154s green -- so a swing late in the tee
file has NO green footage at all. `_green_scan_window` clamped its
END to the file and left its START alone, so it returned green frame
11347 of a file ending at 9359, and the endpoint refused the
backwards window without ever saying why.

The window is still refused, because there is genuinely nothing to
scan. What changes is that the operator is told which wall they hit.

    python3 tools/green_window_ends_test.py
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


class Row:
    id = 2074
    camera_event_id = None
    edit_metrics: dict = {}
    green_filename = "g.mp4"
    tee_filename = "t.mp4"


def window(impact_frame, green_total, tee_to_green_sec):
    """Run the real helper with the video probing stubbed out."""
    _p, _t, _e, _g = (A.probe_fps, A._local_tee,
                      A._default_end_frame, A._d3_tee_to_green)
    try:
        A.probe_fps = lambda *_a, **_k: 60.0
        A._local_tee = lambda *_a, **_k: Path("t.mp4")
        # produce stops a little before the end of whatever exists
        A._default_end_frame = lambda *_a, **_k: green_total - 120
        A._d3_tee_to_green = lambda *_a, **_k: (tee_to_green_sec, False)
        return A._green_scan_window(None, Row(), Path("g.mp4"),
                                    impact_frame, green_total, 2.0)
    finally:
        (A.probe_fps, A._local_tee,
         A._default_end_frame, A._d3_tee_to_green) = _p, _t, _e, _g


print(__doc__.strip().splitlines()[0])

print("\n1. an ordinary swing, well inside both recordings")
_a, _b = window(impact_frame=3000, green_total=9360, tee_to_green_sec=38.9)
ok_("the window starts where the strike is on the green",
    _a == int(round(38.9 * 60)), "start=%d" % _a)
ok_("...and ends inside the file", _b <= 9359, "end=%d" % _b)
ok_("so it is a window worth scanning", _b > _a)

print("\n2. #2074: the green stopped 33s before the swing")
# tee f12010 at 60fps is 200.2s; the green clock puts it at 189.1s,
# and the green file holds 156s.
_a2, _b2 = window(impact_frame=12010, green_total=9360,
                  tee_to_green_sec=189.12)
ok_("the start lands past the end of the green file",
    _a2 > 9359, "start=%d, file ends at 9359" % _a2)
ok_("the end is still clamped to the file", _b2 <= 9359, "end=%d" % _b2)
# THE SHAPE THE ENDPOINT REFUSES. Kept backwards on purpose: clamping
# the start would hide which of the two walls was hit, and the
# message below is picked by exactly that comparison.
ok_("so the window comes back backwards, as the endpoint expects",
    _b2 <= _a2)

print("\n3. the endpoint explains that case rather than stating it")
src = (ROOT / "backend/app/routers/admin.py").read_text()
_blk = src[src.index("if end <= start:"):
           src.index("if end <= start:") + 1400]
ok_("it tells the two apart", "start > nb - 1" in _blk)
ok_("...and names the recording's length and the strike",
    "the green recording ends before this swing" in _blk)
ok_("...in seconds, not frame indices", "%.1fs" in _blk)
ok_("the bare message is still there for every other way",
    'HTTPException(400, "empty frame window")' in _blk)

print("\n4. the window reads the sync through the one helper")
# It did `(impact / tee_fps) - delta` inline -- right only while both
# files' clocks run with wall time, which a stream-copied clip with a
# dropped segment does not.
_w = src[src.index("def _green_scan_window"):
         src.index("def _green_scan_window") + 1800]
ok_("it calls _d3_tee_to_green", "_d3_tee_to_green(" in _w)
ok_("...and no longer subtracts the delta itself",
    "- float(delta)" not in _w)

print()
if FAIL:
    print("%d FAILED: %s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("all good")
