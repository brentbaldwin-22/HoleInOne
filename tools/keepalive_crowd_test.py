#!/usr/bin/env python3
"""The clip must not end because somebody else was more photogenic.

#2171: 26 seconds of tee angle, one player, and the clip stops as he
settles over the ball. The owner's read -- "it seems to happen more
when there is only one person" -- is the clue that finds it.

`detect` returns THE MOST CONFIDENT PERSON and discards everyone else.
That is the right answer to "is somebody there, start recording" and
quietly the wrong one to "is anybody still on the tee". A playing
partner standing upright by the cart outranks a golfer bent over the
ball -- the shape YOLO scores lowest on, which this file already says
out loud where it lowered the keep-alive confidence -- so the golfer is
thrown away before anything looks at a zone, `no_person_timeout` runs
down, and the clip ends at address with him plainly in frame.

With a GROUP, somebody upright is usually also standing on the tee, so
the one survivor happens to be in a zone and the fault hides. With one
player at address there is nobody to hide behind. That is the whole of
"more when there is only one person".

Lowering the confidence could never have fixed it: the golfer can
clear the bar and still lose to a more confident body outside the
zones. Only looking at all of them fixes it.

    python3 tools/keepalive_crowd_test.py
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))

from agent import tee as T  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


# The tee zone, and a frame big enough for a deck pad to matter.
ZONE = {"boxes": [{"x": 300, "y": 300, "w": 240, "h": 160}]}
FRAME_W, FRAME_H = 1920, 1080


class _Frame:
    shape = (FRAME_H, FRAME_W, 3)


class Crowd:
    """A detector that reports exactly the people it is given.

    `people` is (x, y, height) at the feet, most confident first --
    the real detector's contract.
    """

    def __init__(self, people):
        self.people = list(people)
        self.last_height = people[0][2] if people else 0.0

    def detect_all(self, frame, conf_override=None, area_override=None):
        return list(self.people)

    def detect(self, frame, conf_override=None, area_override=None):
        if not self.people:
            return None
        p = self.people[0]
        self.last_height = p[2]
        return p[0], p[1]


class OnePersonOnly:
    """The fallback detectors: no detect_all, one person or nothing."""

    def __init__(self, people):
        self.people = list(people)
        self.last_height = people[0][2] if people else 0.0

    def detect(self, frame, conf_override=None, area_override=None):
        if not self.people:
            return None
        p = self.people[0]
        self.last_height = p[2]
        return p[0], p[1]


class Rig:
    """Enough of the tee runner for the policy to run."""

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
        self.clock = time.time()
        self._zone_of = T.TeeAgent._zone_of.__get__(self)

    def snapshot(self):
        return [(self.clock, _Frame())]


def run(people, seconds=30.0, timeout=12.0, detector=Crowd, zones=ZONE):
    """Poll the policy for `seconds` of still life. Returns the reason
    it gave, or None if it never asked to stop."""
    rig = Rig(zones)
    stop = T.TeeAgent._copy_stop_policy(rig, detector(people), timeout, 0.5)
    t0 = time.time()
    for i in range(int(seconds / 0.5) + 1):
        rig.clock = t0 + i * 0.5
        r = stop(t0 + i * 0.5)
        if r:
            return r, stop.stats, rig
    return None, stop.stats, rig


# Where the people are. Feet coordinates.
ON_TEE = (420, 440, 70.0)       # the golfer, bent over, SHORT box
BY_CART = (120, 700, 180.0)     # a partner upright by the cart, far off
A_PACE_OFF = (560, 450, 90.0)   # stepped aside, outside the zone

# ── #2171 ─────────────────────────────────────────────────────────
#
# The partner is more confident, so he is first in the list and used
# to be the only one anybody looked at.
_why, _stats, _rig = run([BY_CART, ON_TEE])
ok_("a golfer on the tee keeps the clip alive even when somebody "
    "more confident is not",
    _why is None,
    "the clip ended with %r after %d polls (in_roi=%d, on_deck=%d)"
    % (_why, _stats["polls"], _stats["in_roi"], _stats["on_deck"]))
ok_("...and he is counted as being in a zone, not merely on the deck",
    _stats["in_roi"] > 0 and _stats["on_deck"] == 0,
    "in_roi=%d on_deck=%d" % (_stats["in_roi"], _stats["on_deck"]))
ok_("...and recorded as a sighting, so the audio trigger can use him",
    len(_rig._person_seen_at) > 0)
ok_("...filed under the zone he is actually standing in",
    all(e[1] == 0 for e in _rig._person_seen_at),
    "got %r" % (_rig._person_seen_at[:3],))
ok_("...at HIS position, not the other body's",
    all(e[2] == ON_TEE[0] for e in _rig._person_seen_at),
    "a sighting at the cart would put the swing on the wrong tee")

# ── ONE PLAYER, NOBODY TO HIDE BEHIND ─────────────────────────────
ok_("a lone golfer on the tee is enough on his own",
    run([ON_TEE])[0] is None)
ok_("...and a lone golfer a pace off it is still on the deck",
    run([A_PACE_OFF])[0] is None)

# ── THE CLIP STILL ENDS WHEN THE TEE EMPTIES ──────────────────────
#
# Paired with every assertion above: a keep-alive that never lets go
# would pass all of them and record until the runaway cap.
_why, _stats, _ = run([])
ok_("an empty frame still ends the clip", _why == "no_person",
    "got %r" % (_why,))
_far = (60, 1000, 40.0)         # off the deck entirely, bottom-left
_why, _stats, _ = run([_far])
ok_("somebody well off the deck does not hold it open", _why == "no_person",
    "got %r after %d polls" % (_why, _stats["polls"]))
ok_("...and is not recorded as a sighting either",
    _stats["in_roi"] == 0)
_why, _, _ = run([BY_CART])
ok_("the partner by the cart ALONE does not hold it open",
    _why == "no_person",
    "if this passes trivially the #2171 case above proves nothing")

# ── THE FALLBACK DETECTORS ARE UNCHANGED ──────────────────────────
#
# MediaPipe and the motion detector are single-person by nature and
# have no detect_all. They must keep working exactly as before.
ok_("a detector with no detect_all still keeps a clip alive",
    run([ON_TEE], detector=OnePersonOnly)[0] is None)
ok_("...and still ends one when the tee empties",
    run([], detector=OnePersonOnly)[0] == "no_person")
ok_("...and the #2171 shape is simply beyond it, as it always was",
    run([BY_CART, ON_TEE], detector=OnePersonOnly)[0] == "no_person",
    "a one-person detector cannot see past the first person; this "
    "records that, it does not excuse it")

# ── NO ZONES AT ALL ───────────────────────────────────────────────
ok_("with no zones drawn the strict test is not second-guessed",
    run([ON_TEE], zones={"boxes": []})[0] == "no_person",
    "deck_roi returns None, which the caller reads as 'do not'")

# ── AND THE DETECTOR'S OWN CONTRACT ───────────────────────────────
ok_("the real detector offers detect_all",
    hasattr(T.YoloPersonDetector, "detect_all"))
# THE OLD CONTRACT, EXERCISED RATHER THAN ASSERTED ABOUT. `detect`
# has a dozen callers that want one person and read `last_height`
# afterwards; expressing it on top of `detect_all` must not have
# changed a thing for any of them.
class _FakeYolo(T.YoloPersonDetector):
    def __init__(self, people):
        self._people = people

    def detect_all(self, frame, conf_override=None, area_override=None):
        return list(self._people)


_fy = _FakeYolo([BY_CART, ON_TEE])
ok_("detect still returns the most confident person's feet",
    _fy.detect(None) == (BY_CART[0], BY_CART[1]))
ok_("...and still leaves their height on the detector",
    _fy.last_height == BY_CART[2])
ok_("...and still returns None when nobody is found",
    _FakeYolo([]).detect(None) is None)
_src = (ROOT / "pi-agent" / "agent" / "tee.py").read_text()
ok_("detect is expressed in terms of detect_all, so they cannot drift",
    "people = self.detect_all(frame, conf_override=conf_override," in _src,
    "two copies of the pipeline is how the two views come to disagree")
ok_("the keep-alive asks for all of them",
    "people = detector.detect_all(" in _src)
ok_("...and tests each one against the deck with its OWN height",
    "_deck = deck_roi(_roi, _p[2], _fw," in _src,
    "the pad is measured in bodies, so a distant player needs a small "
    "one and a near player a large one")

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
