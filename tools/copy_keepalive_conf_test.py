#!/usr/bin/env python3
"""A golfer over the ball must not read as an empty tee box.

#2086 stopped 29 seconds in, on the downswing, with the golfer
plainly in frame. Not the length cap -- that is 120s and logs a
warning -- but `no_person_timeout`, which means the keep-alive had
stopped seeing him about twelve seconds earlier, while he stood over
the ball.

THE TWO LOOPS ASKED DIFFERENT QUESTIONS. Starting a clip is gated by
the STRICT trigger confidence, which is right: a half-sure person
should not start a recording. Keeping one running must not be, and
the decode loop has known that since `keepalive_conf` was added --

    detector.detect(frame, conf_override=self.keepalive_conf)
    # "so a bent-over golfer (low YOLO confidence) isn't dropped
    #  mid-shot -- the strict trigger confidence already gated
    #  starting the clip."

The copy engine's stop policy never passed it. `keepalive_conf` was
referenced in exactly one place in the agent, and it was not this
one -- so on a copy rig, which is every rig here, the guard was not
running at all. The shape a golfer makes over the ball is the one
YOLO scores lowest on, so the clip ended at precisely the moment it
was recording for.

    python3 tools/copy_keepalive_conf_test.py
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))

from agent.tee import TeeAgent  # noqa: E402

FAIL: list[str] = []


def check(name, got, want):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'}  {name}: got {got!r}, want {want!r}")
    if not ok:
        FAIL.append(name)


class Buffer:
    def snapshot(self):
        return [(time.time(), object())]


class Fake:
    """Only what `_copy_stop_policy` reaches for."""
    keepalive_conf = 0.2
    # NOT REACHED BY THIS FILE'S SCENARIOS -- the deck branch only runs
    # when a person was detected and is NOT in a zone, and here they
    # are either in one or not detected at all. Carried anyway: the
    # docstring above is a promise, and a fake that keeps it only by
    # luck is the one that fails as an AttributeError inside the policy
    # the day somebody adds a case.
    keepalive_pad_bodies = 0.0
    # AND THE SIZE FLOOR THE KEEP-ALIVE USES. The confidence
    # override was being undone by `min_box_area_frac`, which
    # never got one; now both gates take one.
    keepalive_area_frac = 0.0
    body_frac = 1.0
    roi = None
    _last_height = 0.0
    _person_seen_at = None

    def __init__(self):
        self.buffer = Buffer()
        self._roi_lock = threading.Lock()

    def _zone_of(self, _stance, _roi):
        return 0


class Recorder:
    """A detector that remembers how it was asked."""
    last_height = 0.0

    def __init__(self):
        self.calls: list[dict] = []

    def detect(self, _frame, conf_override=None, area_override=None):
        self.calls.append({"conf_override": conf_override})
        return None            # nobody found; the policy then times out


class Strict:
    """A detector from before the override existed."""
    last_height = 0.0

    def __init__(self):
        self.calls = 0

    def detect(self, _frame):
        self.calls += 1
        return None


print(__doc__.strip().splitlines()[0])

print("\n1. the copy engine's keep-alive asks leniently")
det = Recorder()
stop = TeeAgent._copy_stop_policy(Fake(), det, no_person_timeout=12.0,
                                  det_period=0.0)
stop(time.time())
check("the detector was asked once", len(det.calls), 1)
# THE WHOLE FIX. Trigger confidence here is what dropped the golfer.
check("...with the lenient keep-alive confidence",
      det.calls[0]["conf_override"], 0.2)

print("\n2. and it follows the runner's own setting, not a constant")
f = Fake()
f.keepalive_conf = 0.05
det2 = Recorder()
stop2 = TeeAgent._copy_stop_policy(f, det2, no_person_timeout=12.0,
                                   det_period=0.0)
stop2(time.time())
check("a configured threshold is the one used",
      det2.calls[0]["conf_override"], 0.05)

print("\n3. a detector that cannot take the override still works")
# The decode loop has always had this fallback; the copy engine needs
# the same one or an older detector raises TypeError into the policy,
# which the engine logs as policy_error and ENDS THE CLIP -- turning a
# leniency fix into a worse version of the bug.
old = Strict()
stop3 = TeeAgent._copy_stop_policy(Fake(), old, no_person_timeout=12.0,
                                   det_period=0.0)
_why = stop3(time.time())
check("it was called positionally instead", old.calls, 1)
check("...and the policy did not raise or end the clip", _why, None)

print("\n4. the bare call is a fallback, not the main path")
src = (ROOT / "pi-agent/agent/tee.py").read_text()
_pol = src[src.index("def _copy_stop_policy"):src.index("def _record_and_upload")]
check("the policy passes the keep-alive threshold",
      "conf_override=self.keepalive_conf" in _pol, True)
# Exactly two: the lenient ask, and the positional retry under it.
# A third would be a path asking at trigger confidence again.
check("...and asks the detector in exactly two places",
      _pol.count("detector.detect("), 2)
check("...the second guarded as a fallback",
      "except TypeError:" in _pol, True)

print()
if FAIL:
    print(f"{len(FAIL)} FAILED: " + ", ".join(FAIL))
    sys.exit(1)
print("all good")
