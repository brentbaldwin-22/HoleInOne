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
    # ...PLUS THE MARGIN. The green half is the DERIVED one -- carried
    # across by the offset and the two files' hole maps -- so it is
    # the half that can land in the wrong place, and when it does the
    # ball leaves frame or lands after the clip ends. It is cut wider
    # than the tee deliberately. Expressed against the constants
    # rather than against numbers, so tuning the margin does not make
    # this file wrong about the thing it is actually testing: where
    # the window is CENTRED.
    PRE, POST = F.FLOW_GREEN_PAD_PRE_SEC, F.FLOW_GREEN_PAD_POST_SEC
    a, b, src = F._green_window(None, Row(), 36.0, 48.0)
    check("tee 36-48 becomes green 26-38", (a + PRE, b - POST), (26.0, 38.0))
    check("...and says where the offset came from", src, "camera_event")
    # AND THE WINDOW KEEPS ITS LENGTH. It is the same twelve seconds
    # of wall clock, read off a file that starts later.
    check("...the same twelve seconds", round(b - a - PRE - POST, 2), 12.0)
    check("...cut wider than the tee's, which needs no slack", b - a > 12.0)

    # THE OTHER DIRECTION, because a rig can be wired either way: a
    # green that started FIRST has a negative delta and the window
    # moves forward.
    A._d3_green_delta_sec = FakeDelta(-4.0)
    a2, b2, _ = F._green_window(None, Row(), 36.0, 48.0)
    check("a green that started first moves the other way",
          (a2 + PRE, b2 - POST), (40.0, 52.0))

    # A SWING EARLY IN THE RECORDING would land before the green file
    # begins. Clamped to its first frame rather than handed a
    # negative seek, which ffmpeg reads as zero anyway and nothing
    # would have said so. The margin must not reintroduce one.
    A._d3_green_delta_sec = FakeDelta(10.0)
    a3, b3, _ = F._green_window(None, Row(), 2.0, 14.0)
    check("a strike before the green started clamps to its first frame",
          (a3, b3 - POST), (0.0, 4.0))
    check("...and the margin does not push it negative", a3 >= 0.0)

    # NO OFFSET IS AN OFFSET OF ZERO, which is the old behaviour and
    # is right when the two files really did start together.
    A._d3_green_delta_sec = FakeDelta(0.0, "assumed_zero")
    a4, b4, src4 = F._green_window(None, Row(), 36.0, 48.0)
    check("no information leaves the window alone",
          (a4 + PRE, b4 - POST), (36.0, 48.0))
    check("...and says it was assumed", src4, "assumed_zero")

    # AND A HELPER THAT THROWS MUST NOT LOSE THE TEE ANGLE TOO.
    def _boom(db, row):
        raise RuntimeError("no")

    A._d3_green_delta_sec = _boom
    a5, b5, src5 = F._green_window(None, Row(), 36.0, 48.0)
    check("an unreadable offset still cuts",
          (a5 + PRE, b5 - POST), (36.0, 48.0))
    check("...and says so rather than claiming sync", src5, "unreadable")
    # THE CUTS MOST LIKELY TO BE WRONG get the margin too -- they are
    # the last ones that should be cut tight.
    check("...and is cut wide, being the likeliest to be misplaced",
          b5 - a5 > 12.0)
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

print("\n2b. an offset that cannot have happened is not used")
# ── UPLOAD 1910, SWING 3 ────────────────────────────────────────
#
# The tee cut ended before the golfer swung. The operator's green
# impact mark was on the ball ARRIVING -- the obvious thing to click
# on the green view, and a whole flight late -- which made the
# measured delta +5.83s against the cameras' own +11.0s. The cut to
# the green is reckoned off the delta, so it landed five seconds
# early.
#
# THE WIZARD HAD ALREADY WORKED THIS OUT. It printed "IMPOSSIBLE: the
# unseen gap works out to -5.77s" in red while the produce used the
# number anyway. A check on screen that nothing acts on only tells
# you afterwards what went wrong.


class Row1910:
    id = 1910
    tee_fps = 60.0
    green_fps = 60.0
    edit_metrics = {"swings": [{
        "idx": 2,
        # the tee keeps the ball to f6956 and the green has it from
        # f6542, which at +5.83s means the green saw it first
        "ball_track_frames": [{"frame": 6911, "found": True},
                              {"frame": 6956, "found": True}],
        "green_track": [{"frame": 6542}, {"frame": 6566}],
    }]}


# `db` FIRST, AND REQUIRED. The gap between the two frames is taken
# across real time now rather than by adding the delta, so the check
# needs the session the gap maps live on. These rows carry no
# `camera_event_id`, so nothing is ever asked of it and None stands
# in -- which is also what says the conversion falls back to the
# plain arithmetic on a clip with no maps, exactly as before.
_why = A._impossible_delta(None, Row1910(), 5.83)
check("the operator's +5.83s is rejected", _why is not None)
check("...for the reason the wizard gave",
      "the green picks the ball up before the tee loses it" in (_why or ""))
check("...naming the swing and the two frames",
      "f6956" in (_why or "") and "f6542" in (_why or ""))
check("the cameras' +11.0s is not",
      A._impossible_delta(None, Row1910(), 11.0), None)


class Bare:
    id = 1
    tee_fps = 60.0
    green_fps = 60.0
    edit_metrics = {"swings": [{"idx": 0}]}


# UNKNOWN IS NOT IMPOSSIBLE. A swing with no plotted ascent or no
# descent cannot be judged, and throwing away the operator's
# measurement on no evidence would be the same mistake in reverse.
check("a swing with nothing plotted is not judged",
      A._impossible_delta(None, Bare(), 5.83), None)


class NoFps:
    id = 1
    tee_fps = 0
    green_fps = 0
    edit_metrics = Row1910.edit_metrics


check("...and neither is one with no frame rates",
      A._impossible_delta(None, NoFps(), 5.83), None)

_hs = inspect.getsource(A._d3_green_delta_sec)
check("the helper runs the test before trusting the operator",
      "_why = _impossible_delta(db, row, _op)" in _hs)
check("...falls back to the stamps when it fails",
      "Falling back to the cameras' own stamps" in _hs)
check("...and still prefers the operator when it holds",
      'return _op, "operator"' in _hs)
# AND THE PAGE STOPS WRITING ONE. The mark is kept -- it is the
# operator's work and they may be mid-correction -- and the derived
# offset is written as an explicit null so a stored one goes too.
_page = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
check("the wizard does not save an impossible offset",
      "measuredFlight != null && measuredFlight <= 0" in _page
      and "tee_green_delta_sec: null," in _page)
check("...but keeps the mark that made it",
      _page.count("green_impact_frame: Number(greenImpactFrame)"), 2)

print("\n2c. and the control says which instant it wants")
# THE TRAP THAT CAUSED ALL OF THIS. "green impact" reads as "the ball
# impacts the green" -- which is the obvious thing to click on the
# green view, is a whole flight late, and is what broke 1910. The
# field is a SYNC mark: the same instant as the tee impact, seen from
# the other camera. The landing has its own control.
check("the button names the strike, not an impact",
      "the strike, on the green" in _page)
check("...and not the word that invited the mistake",
      "green impact = current" in _page, False)
check("...with the warning on the face of it, not only in a tooltip",
      "NOT where the ball lands" in _page)
check("...saying what a mark on the arrival costs",
      "a whole flight late" in _page)

print("\n2d. and a run that wrote nothing says so where it is looked at")
# A WIZARD PRODUCE RECORDS ITS OUTCOME AND ITS REASON, and the "show
# work" panel printed neither: a run that wrote no clip and said why
# on the row looked, from there, exactly like a run nobody had opened
# yet. "It showed like it was working, then nothing shows up" is
# answered by one line that was being stored and never printed.
check("the panel prints the failure", "This run produced no clip."
      in _page)
check("...with the reason the run gave", "{rep.error ||" in _page)
# AND THE OTHER CASE, which is a different problem wearing the same
# face: a clip that exists and is not in the column was made and not
# claimed, and from the Production Flow page the two are identical.
check("...and says when a clip WAS written",
      "written\n            {\" \"}by this run" in _page
      or "by this run" in _page)
# AND THE TWO ARE TOLD APART BY THE ROWS THEMSELVES NOW, read back
# from the database after the claim: see produce_outcome, which owns
# that block. This only holds that the distinction is still drawn
# somewhere an operator reads.
check("...so the two can be told apart",
      "was made and not claimed" in _page
      and "removed after it was written" in _page)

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
