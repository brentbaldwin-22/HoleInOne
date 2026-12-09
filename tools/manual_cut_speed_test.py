#!/usr/bin/env python3
"""A hand cut copies bytes, like the listener's.

THIRTY SECONDS TO A MINUTE PER MARK, beside a listener that cuts a
whole recording into swings in the time it takes to finish. The hand
cut looks like strictly less work -- no microphone, no gates, just a
cut -- and it was strictly more: the listener COPIES BYTES, `-ss`
before `-i` with `-c copy` and no decode at all, while this decoded
the seek pad and re-encoded twelve seconds of H.264 twice, once per
angle.

IT WAS RIGHT WHEN IT WAS WRITTEN. The button was "Start clip": the
mark WAS the clip's first frame, thirteen seconds ran forward from
it, and a keyframe snap up to two seconds early meant a swing that
started before its clip did. Fast seek was unaffordable there and the
commit says so.

THE GEOMETRY CHANGED UNDER IT. The button is "Mark impact frame" now
and the window is four seconds before the strike and eight after --
the same padding that commit names as the reason the listener can
afford fast seek. The argument was answered by the change that
replaced what it was about, and only the cost survived.

AND NOTHING DOWNSTREAM READS THESE FILES' CLOCK: the mark is kept in
the RECORDING's seconds and the produce cuts from the raw recording.

    python3 tools/manual_cut_speed_test.py
"""
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.production_flow as F  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-60s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])

_manual = inspect.getsource(F.flow_manual_cut)
_listen = inspect.getsource(F.flow_run) if hasattr(F, "flow_run") else ""
_src = (ROOT / "backend/app/routers/production_flow.py").read_text()

print("\n1. both angles of a hand cut are stream copies")
# MATCHED ON WHAT IT MEANS, NOT ON ITS WHITESPACE. This pinned the
# call's exact line wrapping, so adding an argument to it -- `why=`,
# which carries the reason a failed cut gives the operator -- read as
# the cut having stopped being a stream copy. A test that breaks when
# a line is re-wrapped is reporting on the formatter.
_tee_call = _manual[_manual.find("cut_segment(src, _sub / _tee_name"):][:240]
check("the tee cut is fast-seek",
      _tee_call.startswith("cut_segment(src, _sub / _tee_name")
      and "fast=True" in _tee_call)
check("...and so is the green", "_ga, _gb, fast=True" in _manual)
check("nothing re-encodes a preview any more",
      "MANUAL_SEEK_PAD_SEC" not in _manual)

print("\n2. the same mode the listener uses")
# THE POINT OF THE CHANGE, said as a comparison rather than as two
# separate facts: these two cutters make the same kind of file for
# the same column and had no business costing different amounts.
check("the listener's cuts are fast-seek too",
      _src.count("fast=True") >= 4)

print("\n3. the geometry that paid for it")
check("the mark is the strike, padded before",
      "start = max(0.0, impact - FLOW_CUT_PRE_SEC)" in _manual)
check("...by four seconds", F.FLOW_CUT_PRE_SEC, 4.0)
check("...and eight after", F.FLOW_CUT_POST_SEC, 8.0)
check("so a keyframe snap lands inside the padding",
      F.FLOW_CUT_PRE_SEC >= 2.0)

print("\n4. and the mark is kept in the RECORDING's clock")
# Which is why the preview's own start does not matter: the produce
# never reads it.
check("the strike is stored as the operator marked it",
      "_peak = impact" in _manual)
check("...in recording seconds, not clip seconds",
      "peak_time_sec=round(_peak, 2)" in _manual)
_frames = inspect.getsource(F._cut_frames)
check("frames are converted from those seconds",
      'float(_pk) * _fps' in _frames)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
