#!/usr/bin/env python3
"""When a tee clip ends early, the log says which kind of nobody.

#2237: the clip ends at 53s with a golfer addressing the ball and his
partner standing a few metres away, and a new one triggers ten seconds
later once he swings. "Could it be movement related? Both the golfer
and his playing partner don't move for 10s before the first clip cuts
out."

It is a good question and nothing in the agent could answer it,
because the two candidate reasons look identical from the outside:

  THE DETECTOR SAW NOBODY. On the motion-density fallback that is what
  standing still looks like. It diffs each frame against a background
  it keeps learning at alpha 0.05, so a player who stops moving is
  absorbed into that background and stops existing -- measured here at
  24 detections, which at the default fps of 5 is under five seconds.

  THE DETECTOR SAW THEM AND NO ZONE DID. They are standing somewhere
  the trigger zones and the deck pad do not reach. That is a drawing
  problem and no amount of detector work fixes it.

The policy already counted everything needed to tell them apart and
hung it on `_stop.stats`, which nothing in the repository ever read.
So every early ending logged the same nothing and the reason had to be
guessed from the picture.

    python3 tools/stop_reason_test.py
"""
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))

from agent import tee as T  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    # `% (detail,)`, NOT `% detail`: a tuple splats and raises, and a
    # failing check that crashes reports nothing at all.
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % (detail,)))
    if not cond:
        FAIL.append(name)


ZONE = {"boxes": [{"x": 300, "y": 300, "w": 240, "h": 160}]}
FRAME_W, FRAME_H = 1920, 1080


class _Frame:
    shape = (FRAME_H, FRAME_W, 3)


class Seeing:
    """A detector that returns exactly the people it is given."""

    name = "Seeing"

    def __init__(self, people):
        self.people = list(people)
        self.last_height = people[0][2] if people else 0.0

    def detect_all(self, frame, conf_override=None, area_override=None):
        return list(self.people)


class Blind(Seeing):
    """What the motion fallback becomes once nobody moves."""

    def detect_all(self, frame, conf_override=None, area_override=None):
        return []


class Rig:
    def __init__(self, zones=ZONE):
        self.roi = zones
        self._roi_lock = __import__("threading").Lock()
        self.body_frac = 0.0
        self.keepalive_conf = 0.15
        self.keepalive_area_frac = 0.0
        self.keepalive_pad_bodies = T.KEEPALIVE_PAD_BODIES
        self._last_height = 0.0
        self._person_seen_at = []
        self.buffer = self
        # THE CLOCK THE CAPTURE IS KEEPING UP WITH. The driver moves
        # it with `now`, so the newest frame is always fresh -- which
        # is what a delivering capture looks like and what this
        # fixture has to model, or every poll reads as a dropout.
        self.clock = time.time()
        self._zone_of = T.TeeAgent._zone_of.__get__(self)

    def snapshot(self):
        return [(self.clock, _Frame())]


class _Catch(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def run(detector, seconds=30.0, timeout=12.0, schedule=()):
    """Poll for `seconds`. `schedule` is (at_seconds, detector) pairs,
    so a clip can lose them, find them again and lose them for good."""
    rig = Rig()
    cap = _Catch()
    T.log.addHandler(cap)
    _was = T.log.level
    T.log.setLevel(logging.INFO)
    _plan = sorted(schedule)
    try:
        stop = T.TeeAgent._copy_stop_policy(rig, detector, timeout, 0.5)
        t0 = time.time()
        reason = None
        for i in range(int(seconds / 0.5) + 1):
            while _plan and i * 0.5 >= _plan[0][0]:
                detector.detect_all = _plan.pop(0)[1].detect_all
            rig.clock = t0 + i * 0.5
            reason = stop(t0 + i * 0.5)
            if reason:
                break
    finally:
        T.log.removeHandler(cap)
        T.log.setLevel(_was)
    return reason, stop.stats, [m for m in cap.lines if "clip ending" in m]


ON_TEE = (420, 440, 70.0)
FAR_OFF = (1700, 1050, 40.0)      # across the fairway, no zone, no deck

# ── THE DETECTOR SAW NOBODY ───────────────────────────────────────
_r, _st, _log = run(Blind([ON_TEE]))
ok_("a blind detector still ends the clip", _r == "no_person", _r)
ok_("...and the log DIAGNOSES it: the detector saw nobody",
    len(_log) == 1 and "SAW NOBODY AT ALL" in _log[0]
    and "NO ZONE DID" not in _log[0],
    _log or "nothing was logged — which is the whole fault")
ok_("...with every poll since the last sighting counted as empty",
    _st["empty"] == _st["since_seen"] and _st["outside"] == 0,
    "empty=%r outside=%r since=%r"
    % (_st["empty"], _st["outside"], _st["since_seen"]))
ok_("...and names the detector, so a rig on the fallback is visible",
    "detector=Blind" in (_log[0] if _log else ""),
    "a rig that quietly fell back to motion-density looks exactly "
    "like one that did not")

# ── THE DETECTOR SAW THEM AND NO ZONE DID ─────────────────────────
_r2, _st2, _log2 = run(Seeing([FAR_OFF]))
ok_("people outside every zone still end the clip", _r2 == "no_person", _r2)
ok_("...and the log DIAGNOSES that instead: found, but in no zone",
    len(_log2) == 1 and "NO ZONE DID" in _log2[0]
    and "SAW NOBODY AT ALL" not in _log2[0], _log2)
ok_("...with the polls counted as outside, not as empty",
    _st2["outside"] == _st2["since_seen"] and _st2["empty"] == 0,
    "empty=%r outside=%r" % (_st2["empty"], _st2["outside"]))
ok_("...and how many it found on the last look",
    _st2["last_people"] == 1, _st2["last_people"])

# THE TWO READ DIFFERENTLY. That is the entire point: one log line
# distinguishes a detector problem from a zone problem.
# A LINE THAT CARRIES BOTH COUNTS READS THE SAME EITHER WAY, and a
# reader asking "why did this clip stop" would have to do the
# arithmetic. The first version of this did exactly that and these two
# checks passed on it, which is a test passing on the bug.
ok_("the two endings read differently, not merely count differently",
    _log and _log2
    and ("SAW NOBODY AT ALL" in _log[0])
    and ("SAW NOBODY AT ALL" not in _log2[0])
    and ("NO ZONE DID" in _log2[0])
    and ("NO ZONE DID" not in _log[0]),
    (_log, _log2))

# ── COUNTED SINCE THE SIGHTING, NOT OVER THE CLIP ─────────────────
#
# A clip that ran healthy for a minute and then lost them reads as
# healthy right up to the moment it stops, if the counters never
# reset. The run that explains the ending is the one after the last
# sighting.
_seen = Seeing([ON_TEE])
_r3, _st3, _log3 = run(_seen, seconds=60.0,
                       schedule=[(20.0, Blind([ON_TEE]))])
ok_("a clip that starts healthy and then loses them still ends",
    _r3 == "no_person", _r3)
ok_("...and counts the run since the sighting, not the whole clip",
    0 < _st3["since_seen"] < _st3["polls"],
    "since=%r of %r polls" % (_st3["since_seen"], _st3["polls"]))
ok_("...while the clip's own total still shows it was healthy",
    _st3["in_roi"] > 0, _st3["in_roi"])

# ── AND EACH GAP IS COUNTED ON ITS OWN ────────────────────────────
#
# Lost, found again, then lost for good. The counters only ever rise
# on a poll that saw nobody, so they look right across ONE gap however
# they are written -- it takes a second gap to show whether the first
# one is still being carried. Without the reset the log blames the
# ending on a stretch that ended a minute ago.
_sq = Seeing([ON_TEE])
_r5, _st5, _log5 = run(_sq, seconds=90.0, schedule=[
    (5.0, Blind([ON_TEE])),       # a first gap, shorter than the timeout
    (13.0, Seeing([ON_TEE])),     # found again
    (20.0, Blind([ON_TEE])),      # and lost for good
])
ok_("a clip that loses them, finds them and loses them again ends",
    _r5 == "no_person", _r5)
# The final gap is 12s of timeout at two polls a second: ~24. The
# first gap added another ~16 that must NOT be in the count.
ok_("...and the count is the LAST gap, not every gap added together",
    _st5["since_seen"] <= 28,
    "since_seen=%r — the first gap is still being carried, so the log "
    "blames the ending on a stretch that had already recovered"
    % (_st5["since_seen"],))
ok_("...and so is the empty count the diagnosis is chosen on",
    _st5["empty"] <= 28 and _st5["empty"] == _st5["since_seen"],
    "empty=%r since=%r" % (_st5["empty"], _st5["since_seen"]))

# THE DECK SIGHTING RESETS THEM TOO. A pace outside every zone keeps
# the clip alive, so it is a sighting, so it ends the run that
# explains an ending -- and it is a separate line of code from the
# on-a-tee reset, which means a separate way to forget.
A_PACE_OFF = (560, 450, 90.0)       # beside the zone, inside the deck
_dk = Seeing([A_PACE_OFF])
_r6, _st6, _log6 = run(_dk, seconds=90.0, schedule=[
    (5.0, Blind([A_PACE_OFF])),
    (13.0, Seeing([A_PACE_OFF])),
    (20.0, Blind([A_PACE_OFF])),
])
ok_("a man on the deck keeps the clip alive at all",
    _st6["on_deck"] > 0 and _st6["in_roi"] == 0,
    "on_deck=%r in_roi=%r — the fixture has to sit OUTSIDE the zone "
    "and inside the pad or this proves nothing"
    % (_st6["on_deck"], _st6["in_roi"]))
ok_("...and his sighting resets the run as a tee sighting does",
    _r6 == "no_person" and _st6["since_seen"] <= 28,
    "since_seen=%r" % (_st6["since_seen"],))

# ── AND A HEALTHY CLIP SAYS NOTHING ───────────────────────────────
_r4, _st4, _log4 = run(Seeing([ON_TEE]), seconds=60.0)
ok_("somebody on the tee is never a reason to stop", _r4 is None, _r4)
ok_("...and nothing is logged about an ending that did not happen",
    _log4 == [], _log4)
ok_("...and the counters stay at zero while they are in shot",
    _st4["since_seen"] == 0 and _st4["empty"] == 0
    and _st4["outside"] == 0,
    _st4)

# ── THE FALLBACK REALLY DOES GO BLIND ─────────────────────────────
#
# Not an argument, a measurement: a figure walks in, stops, and the
# motion-density detector loses him while he is still standing there.
import numpy as np  # noqa: E402

_rng = np.random.default_rng(7)


def _frame(x=None):
    f = np.full((360, 640, 3), 150, np.uint8)
    if x is not None:
        f[170:260, x:x + 34] = 40
    return np.clip(f.astype(np.float32) + _rng.normal(0, 2.0, f.shape),
                   0, 255).astype(np.uint8)


_d = T.MotionFallbackDetector(detect_width=320)
for _ in range(30):
    _d.detect(_frame(None))
_x = 200
for _ in range(12):
    _d.detect(_frame(_x))
    _x += 8
_held = 0
for _ in range(240):
    if _d.detect(_frame(_x)) is None:
        break
    _held += 1
ok_("the motion fallback loses a man who stops moving",
    0 < _held < 120,
    "held him for %r polls; at the default fps of 5 that is %.1fs"
    % (_held, _held / 5.0))
ok_("...which is why the log has to name the detector",
    _d.alpha > 0, "the background it diffs against keeps learning, so "
    "a motionless player is absorbed into it")

# ── A STALE FRAME IS NOT AN EMPTY TEE ─────────────────────────────
#
# #2283: a single golfer on the tee, 43 consecutive polls of "THE
# DETECTOR SAW NOBODY AT ALL", `no_frames` 0 throughout, YOLO running
# -- and the clip's own last frame showing him mid-swing. Those are
# only all true together if the detector and the recording were
# looking at different frames.
#
# The buffer hands out (timestamp, frame) and offers `latest_ts()`.
# The policy read the frame and never the timestamp, so a capture
# that stopped delivering left the last picture sitting there and
# this read it as the current state of the tee -- for as long as the
# feed was down, which on a rig that drops video is long enough to
# run `no_person_timeout` out.
class _StaleRig(Rig):
    """A buffer whose newest frame stopped arriving."""

    def __init__(self, age, people):
        super().__init__()
        self._age = age
        self._people = people

    def snapshot(self):
        return [(self.clock - self._age, _Frame())]


def run_stale(age, seconds=30.0, timeout=12.0):
    rig = _StaleRig(age, [ON_TEE])
    cap = _Catch()
    T.log.addHandler(cap)
    _was = T.log.level
    T.log.setLevel(logging.INFO)
    try:
        stop = T.TeeAgent._copy_stop_policy(rig, Blind([ON_TEE]),
                                            timeout, 0.5)
        t0 = time.time()
        reason = None
        for i in range(int(seconds / 0.5) + 1):
            rig.clock = t0 + i * 0.5
            reason = stop(t0 + i * 0.5)
            if reason:
                break
    finally:
        T.log.removeHandler(cap)
        T.log.setLevel(_was)
    return reason, stop.stats, cap.lines


_r, _st, _log = run_stale(40.0)
ok_("a clip is NOT ended off a stale frame",
    _r is None,
    "40s-old frame and the detector seeing nobody in it — that is a "
    "camera that stopped delivering, not a tee that emptied")
ok_("...and the stale polls are counted, not silently swallowed",
    _st["stale"] > 0 and _st["oldest_frame_age"] >= 39.0, _st)
ok_("...and none of them are filed as the detector seeing nobody",
    _st["empty"] == 0 and _st["since_seen"] == 0,
    "empty=%r since=%r — a frame nobody could have been in is not "
    "evidence that nobody was there"
    % (_st["empty"], _st["since_seen"]))
_warns = sum(1 for m in _log if "not delivering" in m)
ok_("...and it says so out loud when it starts",
    _warns >= 1, "a camera that stopped delivering must not be silent")
ok_("...without one line per poll",
    _warns <= max(2, _st["stale"] // 20),
    "%d warnings from %d stale polls — a down camera is worth "
    "repeating occasionally, not every %.1fs"
    % (_warns, _st["stale"], 0.5))

# A FRESH frame with nobody in it still ends the clip. The guard must
# not become a way for a dead tee to hold a recording open for ever.
_r2, _st2, _ = run_stale(0.0)
ok_("a FRESH frame with nobody in it still ends the clip",
    _r2 == "no_person" and _st2["stale"] == 0,
    "the guard is for a camera that stopped, not a licence to record "
    "an empty tee indefinitely")

# And the threshold is loose enough that normal jitter never trips it.
ok_("a frame one detection period old is not stale",
    run_stale(0.5)[0] == "no_person",
    "a delivering capture is always within a poll or two and must "
    "not be read as a dropout")

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
