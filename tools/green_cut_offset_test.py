#!/usr/bin/env python3
"""The green cut is on the GREEN's clock, not the tee's.

THE CUT THAT WAS TEN SECONDS LATE. Both cutters took the tee's
seconds and handed the same numbers to the green file. The two
cameras do not start together -- on this rig the green begins about
ten seconds after the tee -- so green second 40 is tee second 50, and
a strike at tee 40 was cut from green 36-48: wall-clock ten seconds
past the shot. The ball had already landed and was sitting there on
the first frame of the cut, every time, which is exactly what it
looked like.

    green_time = tee_time − delta,  delta = green start − tee start

AND THE PRODUCE HAD ALWAYS DONE THIS. It reads the same helper, which
is why a produced clip was right while the cut it was produced from
was not -- the thing that ships was correct and the thing an operator
checks was not, so nothing ever contradicted the bug.

    python3 tools/green_cut_offset_test.py
"""
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402
import app.routers.production_flow as F  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


class FakeDelta:
    """Stands in for `_d3_green_delta_sec`, which needs a database."""

    def __init__(self, delta, src="camera_event"):
        self.delta, self.src = delta, src

    def __call__(self, db, row):
        return self.delta, self.src


class Row:
    id = 1916


print(__doc__.strip().splitlines()[0])

print("\n1. the green window is the tee window, moved by the offset")
_real = A._d3_green_delta_sec
try:
    # THE RIG IN THE REPORT: the green starts ten seconds after the
    # tee, so a strike at tee 40 is at green 30.
    A._d3_green_delta_sec = FakeDelta(10.0)
    a, b, src = F._green_window(None, Row(), 36.0, 48.0)
    check("tee 36-48 becomes green 26-38", (a, b), (26.0, 38.0))
    check("...and says where the offset came from", src, "camera_event")
    # AND THE WINDOW KEEPS ITS LENGTH. It is the same twelve seconds
    # of wall clock, read off a file that starts later.
    check("...the same twelve seconds", round(b - a, 2), 12.0)

    # THE OTHER DIRECTION, because a rig can be wired either way: a
    # green that started FIRST has a negative delta and the window
    # moves forward.
    A._d3_green_delta_sec = FakeDelta(-4.0)
    a2, b2, _ = F._green_window(None, Row(), 36.0, 48.0)
    check("a green that started first moves the other way",
          (a2, b2), (40.0, 52.0))

    # A SWING EARLY IN THE RECORDING would land before the green file
    # begins. Clamped to its first frame rather than handed a
    # negative seek, which ffmpeg reads as zero anyway and nothing
    # would have said so.
    A._d3_green_delta_sec = FakeDelta(10.0)
    a3, b3, _ = F._green_window(None, Row(), 2.0, 14.0)
    check("a strike before the green started clamps to its first frame",
          (a3, b3), (0.0, 4.0))

    # NO OFFSET IS AN OFFSET OF ZERO, which is the old behaviour and
    # is right when the two files really did start together.
    A._d3_green_delta_sec = FakeDelta(0.0, "assumed_zero")
    a4, b4, src4 = F._green_window(None, Row(), 36.0, 48.0)
    check("no information leaves the window alone", (a4, b4), (36.0, 48.0))
    check("...and says it was assumed", src4, "assumed_zero")

    # AND A HELPER THAT THROWS MUST NOT LOSE THE TEE ANGLE TOO.
    def _boom(db, row):
        raise RuntimeError("no")

    A._d3_green_delta_sec = _boom
    a5, b5, src5 = F._green_window(None, Row(), 36.0, 48.0)
    check("an unreadable offset still cuts", (a5, b5), (36.0, 48.0))
    check("...and says so rather than claiming sync", src5, "unreadable")
finally:
    A._d3_green_delta_sec = _real

print("\n2. and both cutters use it")
_run = inspect.getsource(F.flow_run)
check("the listener's cuts go through it",
      "_ga, _gb, _gsrc = _green_window(db, row, _a, _b)" in _run)
check("...and cut at those seconds",
      "_sub / _green_name,\n                                             _ga, _gb"
      in _run)
check("...not at the tee's any more",
      "_sub / _green_name,\n                                             _a, _b"
      in _run, False)
_man = inspect.getsource(F.flow_manual_cut)
check("a mark made by hand goes through it too",
      "_ga, _gb, _gsrc = _green_window(db, row, start, end)" in _man)
check("...and cuts at those seconds",
      "_green_src, _sub / _green_name, _ga, _gb," in _man)
check("...not at the tee's", "_sub / _green_name, start, end," in _man,
      False)
# THE TEE IS UNTOUCHED: the window is measured on its clock in the
# first place, and the row records those seconds.
check("the tee is still cut at its own seconds",
      "cut_segment(src_path, _sub / _tee_name,\n                                       _a, _b" in _run)

print("\n3. one answer to 'how far apart are these two cameras'")
# A SECOND COPY OF THE SYNC IS HOW THIS HAPPENED. The produce read
# the helper and the cutter did its own thing; whichever is wrong,
# nothing contradicts it.
check("the produce reads the helper",
      "_d3_green_delta_sec(db, row)" in inspect.getsource(A._d3_fast_produce))
check("the cutter reads the same one",
      "_d3_green_delta_sec" in inspect.getsource(F._green_window))
check("the ball-on-green finder too",
      "_d3, _d3_src = _d3_green_delta_sec(db, row)"
      in inspect.getsource(A.long_upload_green_rest))
# AND THE HELPER ITSELF STILL MEANS WHAT THE CALLERS ASSUME.
check("it is (green start − tee start)",
      "green_start − tee_start" in (A._d3_green_delta_sec.__doc__ or ""))
check("...with the subtraction spelled out for the callers",
      "green_time = tee_time − delta"
      in (A._d3_green_delta_sec.__doc__ or ""))

print("\n" + ("all ok" if not FAILED
               else "%d FAILED:\n  %s" % (len(FAILED), "\n  ".join(FAILED))))
sys.exit(1 if FAILED else 0)
