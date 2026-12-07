"""Telling a mis-set clock from a mis-reported stamp.

THE QUESTION THIS ANSWERS. Both rigs already report their NTP offset
and the produce already subtracts the difference -- that is the
common clock, and it is why a corrected delta's source ends in
"+clock". On #2076 the delta was clock-corrected and still sat 2.91s
from the offset two hand-marked strikes implied.

So the correction fixed what it could and something else is wrong.
There are two candidates and they look identical on one recording:

  * NTP noise. Random, averages to nothing over many recordings.
  * A stamp that does not mean what the pipeline reads it as -- a rig
    whose first frame lands seconds after it reports recording began.
    Constant, and does not average away.

Across many recordings they could not look more different, which is
the whole design: gather every recording from one pair that has BOTH
a clocked offset and one measured by hand, and look at the spread.

AND IT CORRECTS NOTHING. Applying a learned offset to recordings
nobody checked is the kind of plausible automatic adjustment that
hides the fault it compensates for.
"""
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.models import (Base, CameraEvent, Course,  # noqa: E402
                        LongVideoUpload)
from app.services import clock_skew as C  # noqa: E402

_eng = create_engine("sqlite://")
Base.metadata.create_all(_eng)
db = sessionmaker(bind=_eng)()
_c = Course(name="Rivertowne Country Club", par3_holes=[8],
            minutes_per_hole=14)
db.add(_c)
db.flush()

T0 = datetime(2026, 12, 6, 21, 0, 0)
_n = [0]


def pair(tee_cam, green_cam, *, raw_gap, tee_off, green_off,
         measured, err=0.05):
    """One recording: what the stamps said, and what a human marked."""
    _n[0] += 1
    ev = CameraEvent(
        session_id="s-%d" % _n[0], tee_camera_id=tee_cam,
        green_camera_id=green_cam, course_id=_c.id, hole_number=8,
        tee_recording_started_at=T0,
        green_recording_started_at=T0 + timedelta(seconds=raw_gap),
        tee_clock_offset_sec=tee_off, green_clock_offset_sec=green_off,
        tee_clock_error_sec=err, green_clock_error_sec=err)
    db.add(ev)
    db.flush()
    row = LongVideoUpload(
        course_id=_c.id, camera_type="tee", camera_event_id=ev.id,
        base_captured_at=T0,
        tee_filename="t-%d.mp4" % _n[0],
        green_filename="g-%d.mp4" % _n[0],
        edit_metrics=({} if measured is None else
                      {"green_impact_frame": 3971,
                       "tee_green_delta_sec": measured}))
    db.add(row)
    db.flush()
    return ev, row


# ── 1. THE CORRECTION IS THE ONE THE PRODUCE APPLIES ────────────────
_ev, _ = pair(1, 2, raw_gap=11.0, tee_off=-0.018, green_off=0.668,
              measured=None)
_d, _budget = C.clocked_delta(_ev)
ok_("the clocked delta subtracts the two reported offsets",
    abs(_d - (11.0 - (0.668 - -0.018))) < 1e-9, "%.4f" % _d)
ok_("...and carries what NTP said that was worth",
    abs(_budget - 0.10) < 1e-9, "%.4f" % _budget)
_ev.tee_clock_offset_sec = None
ok_("one clock alone is not used, because half a correction is worse",
    abs(C.clocked_delta(_ev)[0] - 11.0) < 1e-9)

# AND IT IS NOT THE PRODUCE'S OWN DELTA FUNCTION. That one prefers a
# hand-measured offset when there is one -- which is the number being
# compared against, so asking it would compare the measurement with
# itself and report perfect agreement on every checked recording.
_SRC = (ROOT / "backend/app/services/clock_skew.py").read_text()
# BY CODE, NOT BY TEXT. The name appears in a docstring explaining
# why it is not called, and a substring search cannot tell an
# explanation from a call -- the same confusion that made an earlier
# pin in this project "catch" three functions that only said the
# word. Every identifier the module actually references, from the
# AST, with docstrings and comments excluded by construction.
import ast as _ast  # noqa: E402

# NOT `_n`: that is the recording counter three functions up, and
# reusing it here rebound it to an AST node mid-file.
_names = set()
for _node in _ast.walk(_ast.parse(_SRC)):
    if isinstance(_node, _ast.Name):
        _names.add(_node.id)
    elif isinstance(_node, _ast.Attribute):
        _names.add(_node.attr)
    elif isinstance(_node, (_ast.Import, _ast.ImportFrom)):
        _names.update(a.asname or a.name for a in _node.names)
ok_("the comparison does not route through _d3_green_delta_sec",
    "_d3_green_delta_sec" not in _names,
    "it is referenced, not merely mentioned")
ok_("...and the test can tell a reference from a mention",
    "_d3_green_delta_sec" in _SRC)

# ── 2. A SOUND PAIR ─────────────────────────────────────────────────
for _i in range(6):
    _j = (_i - 3) * 0.02          # a few hundredths either way
    pair(10, 11, raw_gap=8.0 + _j, tee_off=0.0, green_off=0.0,
         measured=8.0)
_r = C.pair_skew(db, 10, 11)
ok_("a sound pair is checked on every recording that has both",
    _r["n_checked"] == 6, str(_r["n_checked"]))
ok_("...and reads as sound", "look sound" in _r["verdict"], _r["verdict"])

# ── 3. A SYSTEMATIC BIAS: THE #2076 SHAPE ───────────────────────────
#
# Clocked says +10.98, marked strikes say +8.07, every time.
for _i in range(5):
    pair(20, 21, raw_gap=10.98 + (_i - 2) * 0.01, tee_off=0.0,
         green_off=0.0, measured=8.07)
_r = C.pair_skew(db, 20, 21)
ok_("a constant disagreement is reported as systematic",
    "SYSTEMATIC" in _r["verdict"], _r["verdict"])
ok_("...with the size of it, which is the correction",
    abs(_r["median_sec"] - 2.91) < 0.02, str(_r["median_sec"]))
ok_("...and the direction said in words",
    "later" in _r["verdict"])
ok_("...and the spread, which is what makes it systematic",
    _r["spread_sec"] < 0.1, str(_r["spread_sec"]))

# ── 4. DRIFT IS NOT A CORRECTION ────────────────────────────────────
for _i, _m in enumerate((8.0, 9.5, 6.2, 11.0, 7.1)):
    pair(30, 31, raw_gap=10.0, tee_off=0.0, green_off=0.0, measured=_m)
_r = C.pair_skew(db, 30, 31)
ok_("a disagreement that swings about is NOT offered as a correction",
    "UNSTABLE" in _r["verdict"], _r["verdict"])
ok_("...and says there is no single number to use",
    "no single number" in _r["verdict"])

# ── 5. NOTHING TO COMPARE IS SAID, NOT GUESSED ──────────────────────
for _i in range(3):
    pair(40, 41, raw_gap=9.0, tee_off=0.0, green_off=0.0, measured=None)
_r = C.pair_skew(db, 40, 41)
ok_("a pair nobody has ever marked reports nothing to compare",
    _r["n_checked"] == 0 and "nothing to compare" in _r["verdict"],
    _r["verdict"])
ok_("...and offers no median to be mistaken for a correction",
    "median_sec" not in _r)

# ── 6. A BIG ERROR BAR IS NOT A BIAS ────────────────────────────────
#
# On a congested link the round trip was 1518ms, making a +0.668s
# offset good to no better than +/-0.76s. A disagreement inside the
# rigs' own error bars is the correction being worth little, not a
# stamp meaning the wrong thing.
for _i in range(5):
    pair(50, 51, raw_gap=9.5, tee_off=0.0, green_off=0.0,
         measured=9.0, err=0.76)
_r = C.pair_skew(db, 50, 51)
ok_("a disagreement inside the rigs' own error bars is not a bias",
    "look sound" in _r["verdict"], _r["verdict"])
ok_("...and the budget it was judged against is reported",
    _r["median_clock_error_budget_sec"] > 1.0,
    str(_r.get("median_clock_error_budget_sec")))

# ── 7. IT REPORTS, IT DOES NOT CORRECT ──────────────────────────────
ok_("nothing in here writes a delta anywhere",
    "edit_metrics[" not in _SRC and "db.add" not in _SRC
    and "commit" not in _SRC)

# ── 8. AND IT IS REACHABLE ──────────────────────────────────────────
_ADMIN = (ROOT / "backend/app/routers/admin.py").read_text()
ok_("there is an endpoint to run it from",
    "/long-uploads/{upload_id}/clock-skew" in _ADMIN)
ok_("...which says plainly when there are no rig clocks to compare",
    "no camera event" in _ADMIN)
ok_("...and reports this upload's own two numbers beside the pair's",
    '"this_upload"' in _ADMIN)

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
