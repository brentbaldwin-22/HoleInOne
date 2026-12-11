#!/usr/bin/env python3
"""The green's cap guards a lost signal, not a long clip.

#2236: the tee recorded 3m07s and the green 2m35s. The last golfer hit
near the end and there was no green half to produce him from. "why
does this tee clip run for 3:07. and the green clip for 2:35."

2m35s is 155s, which is `max_clip_seconds` 150 plus the 5s pre-roll,
to the frame. The green stopped on its runaway cap.

AND THE CAP DID NOTHING IT IS FOR. Every line written about it says
the same thing — "only kicks in if the signal never arrives", "a
backstop for a lost signal", "in case the stop signal never arrives
(tee crash, network split)" — and it fired on a clip whose stop signal
was on its way, merely later than 150s.

Keeping it correct needed the green's number held above the tee's by
hand, in two config files, enforced by nothing, from one example file
carrying a single `max_clip_seconds` key for both rigs. The trap
springs silently: the green half is just shorter, and the swings at
the end of it cannot be produced at all.

    python3 tools/green_cap_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))

from agent import green as G  # noqa: E402
from agent.copyengine import deadline_extension  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


# ── THE ARITHMETIC THAT PRODUCED #2236 ────────────────────────────
#
# Pinned, because the next person to read "2m35s" needs to land on the
# cap and not go looking at the camera.
_defaults = {}
_cap = float(_defaults.get("max_clip_seconds", 150))
_pre = float(_defaults.get("buffer_seconds", 5))
ok_("the green's own defaults add up to the clip that was reported",
    abs((_cap + _pre) - 155.0) < 0.001,
    "cap %r + pre-roll %r should be the 2m35s that was seen"
    % (_cap, _pre))
ok_("...and the cap is still the documented default",
    "cfg.get(\"max_clip_seconds\", 150)" in
    (ROOT / "pi-agent" / "agent" / "green.py").read_text())


class _Client:
    """The backend, answering or not."""

    def __init__(self, answering=True, stop=False):
        self.answering = answering
        self.stop = stop
        self.calls = 0

    def event_status(self, session_id):
        self.calls += 1
        if not self.answering:
            raise OSError("no route to host")
        return {"stop_signal": self.stop}


class Rig:
    """Enough of the green runner for its stop policy to run."""

    def __init__(self, cap=150.0, hard=600.0, interval=1.0):
        self.max_clip_seconds = cap
        self.hard_cap_seconds = hard
        self.stop_poll_interval = interval
        self.client = _Client()

    def policy(self):
        return G.GreenAgent._copy_stop_policy(self, "sess-1")


def drive(rig, stop, seconds, t0=1000.0):
    """Poll once a second for `seconds`."""
    for i in range(int(seconds) + 1):
        stop(t0 + i)


# ── THE SIGNAL IS COMING: CARRY ON ────────────────────────────────
rig = Rig()
stop = rig.policy()
drive(rig, stop, 150)
ok_("the tee is still answering after 150s", rig.client.calls > 100,
    rig.client.calls)
_more = deadline_extension(1150.0, None, stop.extend)
ok_("...so the cap does not end the clip",
    _more and _more > 0,
    "the green half of every tee clip longer than its cap gets "
    "truncated, and the swings at the end of it are unproduceable")
ok_("...and it extends by a bounded amount, not forever",
    _more is not None and 1.0 <= _more <= 60.0, _more)

# It keeps extending for as long as the tee keeps answering.
_n = 0
_t = 1150.0
for _ in range(40):
    stop(_t)
    _e = deadline_extension(_t, None, stop.extend)
    if not _e:
        break
    _n += 1
    _t += _e
ok_("...and keeps extending while the tee keeps answering",
    _n >= 30, "gave up after %d extensions at t+%.0fs" % (_n, _t - 1000.0))

# ── THE SIGNAL IS GONE: THIS IS WHAT THE CAP IS FOR ───────────────
rig2 = Rig()
stop2 = rig2.policy()
drive(rig2, stop2, 20)                      # healthy at first
rig2.client.answering = False
drive(rig2, stop2, 30, t0=1021.0)           # then the link drops
ok_("a green that cannot hear the tee is capped",
    deadline_extension(1051.0, None, stop2.extend) is None,
    "this is the tee crash and the network split the cap was written "
    "for, and it must still fire")

# NEVER HEARD AT ALL is the same answer.
rig3 = Rig()
rig3.client.answering = False
stop3 = rig3.policy()
drive(rig3, stop3, 150)
ok_("...and so is one that never heard it at all",
    deadline_extension(1150.0, None, stop3.extend) is None)

# ── AND THE HARD CAP ALWAYS ENDS IT ───────────────────────────────
rig4 = Rig(hard=200.0)
stop4 = rig4.policy()
drive(rig4, stop4, 150)
ok_("under the hard cap, a healthy green carries on",
    deadline_extension(1150.0, None, stop4.extend) is not None)
drive(rig4, stop4, 60, t0=1151.0)
ok_("past it, it stops however well the tee can be heard",
    deadline_extension(1210.0, None, stop4.extend) is None,
    "a runaway has to be bounded even when the channel is fine")
ok_("...and the hard cap is the ten minutes the docstring promises",
    "cfg.get(\"green_hard_cap_seconds\", 600)" in
    (ROOT / "pi-agent" / "agent" / "green.py").read_text(),
    "the module docstring has said 'default 10 min' since it was "
    "written while the code said 150")

# ── THE TEE IS NOT TOUCHED ────────────────────────────────────────
#
# Its cap IS its clip length -- an occupied tee box is split on
# purpose, with a cooldown behind it. A policy with nothing to offer
# is capped exactly as before.
ok_("a stop policy with no extend is capped as it always was",
    deadline_extension(1150.0, None, None) is None)
ok_("...and so is a caller that asked for an exact length",
    deadline_extension(1150.0, 30.0, stop.extend) is None,
    "fixed_seconds is not a cap to argue with")


def _boom(now):
    raise RuntimeError("policy exploded")


ok_("an extend that raises caps the clip rather than running away",
    deadline_extension(1150.0, None, _boom) is None)
ok_("rubbish from a policy is not an extension",
    deadline_extension(1150.0, None, lambda n: "soon") is None
    and deadline_extension(1150.0, None, lambda n: -5) is None
    and deadline_extension(1150.0, None, lambda n: 0) is None)

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
