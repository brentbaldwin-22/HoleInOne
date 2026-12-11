#!/usr/bin/env python3
"""The disk sweeper's first round has to be reachable.

"let's go back and start up that thing that automatically clears the
disc space. it's full again."

It was started, it was enabled, and it had never once run.

`_loop` slept a FULL INTERVAL before its first sweep, on the reasoning
that startup is the worst moment to compete for disk IO with
migrations and nothing is so urgent it cannot wait six hours. The
first half is true. The second assumed the process gets six hours --
and on a service that redeploys it does not. Every deploy restarts the
backend and puts the timer back to zero.

Measured on the day it was found: five deploys between 14:49 and
18:44, longest gap 1h33m. Not one sweep completed, and the disk filled
with a sweeper running exactly as written.

A brake that engages only after six uninterrupted hours of uptime is
not a brake.

    python3 tools/sweeper_runs_test.py
"""
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.services.retention as R  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


ok_("the first delay is its own number, not the interval",
    R.FIRST_SWEEP_DELAY_SEC < R.SWEEP_INTERVAL_SEC,
    "%r vs %r" % (R.FIRST_SWEEP_DELAY_SEC, R.SWEEP_INTERVAL_SEC))
ok_("...and short enough that a deploy cannot outrun it",
    R.FIRST_SWEEP_DELAY_SEC <= 600,
    "%rs — the shortest gap between deploys on the day this was "
    "found was 32 minutes" % (R.FIRST_SWEEP_DELAY_SEC,))
ok_("...while still leaving migrations room to finish",
    R.FIRST_SWEEP_DELAY_SEC >= 30, R.FIRST_SWEEP_DELAY_SEC)

# ── IT ACTUALLY SWEEPS, AND SOON ──────────────────────────────────
#
# Driven rather than read: the sweeps are stubbed and the loop is run
# with a tiny first delay against a long interval, which is the shape
# of the bug. One round must happen without waiting for the interval.
_calls = []
_orig = {}
for _n in ("sweep_derived_images", "sweep_audio_cuts", "sweep_clips",
           "sweep_to_headroom"):
    _orig[_n] = getattr(R, _n)


def _stub(name):
    def _f(*a, **k):
        _calls.append(name)
        return {}
    return _f


class _DB:
    def close(self):
        pass


_started = R.start_retention_sweeper
try:
    for _n in _orig:
        setattr(R, _n, _stub(_n))
    # A session factory the loop can use.
    import app.database as _dbmod
    _real_session = getattr(_dbmod, "SessionLocal", None)
    _dbmod.SessionLocal = lambda: _DB()
    # Not already latched from an earlier import.
    if getattr(R.start_retention_sweeper, "_started", False):
        R.start_retention_sweeper._started = False
    R.start_retention_sweeper(interval_sec=3600.0, first_delay_sec=0.05)
    _deadline = time.time() + 5.0
    while time.time() < _deadline and "sweep_to_headroom" not in _calls:
        time.sleep(0.02)
finally:
    for _n, _f in _orig.items():
        setattr(R, _n, _f)
    if _real_session is not None:
        _dbmod.SessionLocal = _real_session

ok_("a round runs without waiting for the interval",
    "sweep_to_headroom" in _calls,
    "the loop slept %r first and the round never happened"
    % (3600.0,))
ok_("...and it is the whole round, in order",
    _calls[:4] == ["sweep_derived_images", "sweep_audio_cuts",
                   "sweep_clips", "sweep_to_headroom"],
    "%r — derived images and expired cuts go first because they are "
    "the only things that cost nothing to lose" % (_calls[:4],))

# ── AND IT SAYS SO AFTERWARDS ─────────────────────────────────────
#
# "never ran" and "ran and found nothing" looked identical from
# outside, which is exactly why the above went unnoticed.
_st = R.last_sweep()
ok_("the sweeper records that it ran",
    _st.get("at") is not None and _st.get("rounds", 0) >= 1, _st)
ok_("...and carries no error from a clean round",
    _st.get("error") is None, _st)
ok_("...and it is a copy, so a caller cannot edit the record",
    R.last_sweep() is not R.last_sweep())

# ── THE OFF SWITCH STILL WORKS ────────────────────────────────────
SRC = (ROOT / "backend" / "app" / "services" / "retention.py").read_text()
ok_("zero days still disables it rather than spinning a thread",
    "if not settings.clip_retention_days:" in SRC
    and 'log.info("retention: disabled (clip_retention_days=0)")' in SRC)
ok_("the startup log says when the first sweep is due",
    "first sweep in %.0fs" in SRC,
    "a sweeper that says it started and then does nothing for six "
    "hours is the thing that hid this")

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
