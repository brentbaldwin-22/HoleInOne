#!/usr/bin/env python3
"""The ring notices when it is arriving and dropping, and says so.

THE BUG. `SegmentRing.healthy()` asked two questions — is ffmpeg alive,
did a segment arrive recently — and a camera delivering four seconds in
five answers yes to both, for as long as you like. On 7 Dec the tee ran
4h35m on one ffmpeg child, its restart counter never leaving 1, while
every clip cut from it came out 15-36% short: 14 holes in 79s, 10 in
28, 8 in 36. The rig reported a healthy ring the whole time and the
card showed a full 275-second window, because `seconds_held` was the
wall-clock distance between the oldest and newest segment — a number no
hole can dent, since a hole leaves both ends where they were.

The operator found it by watching a clip jump.

WHAT THE TESTS PIN. That the ring reads its own sequence and restarts
on sustained loss; that one hiccup does not trigger it; that it does
not blame a new stream for its predecessor's holes; that it gives up
rather than tearing the stream down on a loop, and un-gives-up when the
weather passes; and that `seconds_held` now counts what is on the disk.

The discriminator is `test_the_old_test_still_says_healthy`: the sick
ring passes `healthy()` exactly as it did on 7 Dec. If that ever starts
failing, this suite would be able to pass on the old code, and would be
pinning nothing.

Run from the repo root:

    python3 tools/ring_loses_footage_test.py
"""
from __future__ import annotations

import ast
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))

from agent import copycap as C  # noqa: E402
from agent.copycap import SegmentRing  # noqa: E402

FAIL: list[str] = []
RAN: list[str] = []


def ok_(name: str, cond, detail: str = "") -> None:
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


class _Proc:
    """A process that is alive, which is all `_kill` and `healthy` ask."""

    def __init__(self) -> None:
        self.signalled = False

    def poll(self):
        return None

    def send_signal(self, _sig) -> None:
        self.signalled = True

    def wait(self, timeout=None):
        return 0


def _name(epoch: float) -> str:
    """The filename ffmpeg's -strftime would give a segment at `epoch`.

    LOCAL TIME, matching `_seg_start`, which is what the ring compares
    against its own `time.time()`.
    """
    return datetime.fromtimestamp(epoch).strftime(C._NAME_FMT)


def ring_with(starts, *, unit: float = 1.0, window: float = 600.0,
              child_started_at=None) -> SegmentRing:
    """A ring whose directory already holds segments at these times."""
    d = Path(tempfile.mkdtemp(prefix="ringtest-"))
    r = SegmentRing(source="rtsp://unused/", work_dir=d,
                    segment_seconds=unit, window_seconds=window)
    r.dir.mkdir(parents=True, exist_ok=True)
    for t in starts:
        (r.dir / _name(t)).write_bytes(b"x" * 1024)
    r._proc = _Proc()
    r._started_at = min(starts) if starts else time.time()
    r._child_started_at = (r._started_at if child_started_at is None
                           else child_started_at)
    # What `_sweep` does every pass before anything reads `_seg_len`.
    r._measure(r.segments(include_current=True))
    return r


def now_s() -> float:
    """The current second, as a whole number.

    `-strftime` names a segment to the SECOND, so `_seg_start` reads
    back a truncated time. Building the fixtures off a fractional
    `time.time()` made `child_started_at = now - 29.5` land either
    side of the first segment's truncated stamp depending on where in
    the second the test happened to run, and dropped a segment from
    the sample about half the time. Whole seconds in, whole seconds
    out, no truncation to straddle.
    """
    return float(int(time.time()))


def clean(n: int, unit: float = 1.0, end=None):
    """`n` consecutive segments ending now."""
    end = now_s() if end is None else end
    return [end - (n - 1 - i) * unit for i in range(n)]


def holed(n: int, drop, unit: float = 1.0, end=None):
    """`n` slots ending now, with the slots in `drop` never written."""
    return [t for i, t in enumerate(clean(n, unit, end)) if i not in set(drop)]


print(__doc__.strip().splitlines()[0])
print()

# ── 1. a clean ring is not losing ────────────────────────────────────
r = ring_with(clean(60))
miss, holes, span = r._recent_loss()
ok_("a clean ring reports no loss", (miss, holes) == (0.0, 0),
    "%s missing in %s holes" % (miss, holes))
ok_("...and is not restarted", r._losing() is False)
ok_("...and its process is left alone", r._proc is not None)

# ── 2. the 7 Dec shape: many small holes, scattered ──────────────────
# 8 holes in 36 slots was the real clip (#2093). Judged over the last
# 60s the ring sees the same pattern.
sick = ring_with(holed(60, [5, 9, 14, 21, 27, 33, 40, 44, 50, 55]))
miss, holes, span = sick._recent_loss()
ok_("a losing ring is measured", holes == 10 and miss == 10.0,
    "%s missing in %s holes of %ss" % (miss, holes, span))
ok_("...at the share the rig really ran at",
    0.14 < miss / span < 0.25, "%.3f" % (miss / span))
proc = sick._proc
ok_("...and it is restarted", sick._losing() is True)
ok_("...by killing the child", proc.signalled and sick._proc is None)
ok_("...and the reason is counted", sick._loss_restarts == 1,
    sick._loss_restarts)
# `_restarts` is the run loop's, bumped on ANY return from the watch
# loop, so loss restarts land in it too and `_loss_restarts` is the
# subset. What this pins is that the subset is kept: a total alone
# cannot tell a dead stream from one that is arriving and dropping.
ok_("...without _losing itself touching the total",
    sick._restarts == 0, sick._restarts)

# ── 3. THE DISCRIMINATOR ─────────────────────────────────────────────
# The old rule has to keep calling this ring healthy. If it stops, the
# fault has changed shape and these tests are pinning the wrong thing.
again = ring_with(holed(60, [5, 9, 14, 21, 27, 33, 40, 44, 50, 55]))
again._last_seen_at = time.time()
ok_("test_the_old_test_still_says_healthy", again.healthy() is True,
    "the old rule would have caught this, so the test proves nothing")
ok_("...while the new one does not", again.status()["losing"] is True)

# ── 4. one hiccup is not degradation ─────────────────────────────────
# A single four-second dropout. Tearing down a working stream is not
# the cure for that, and the shape that needs the cure is scattered.
one = ring_with(holed(60, [30, 31, 32, 33]))
miss, holes, span = one._recent_loss()
ok_("a single dropout is one hole, however wide",
    holes == 1 and miss == 4.0, "%s in %s" % (miss, holes))
ok_("...and does not restart the ring", one._losing() is False)
ok_("...even though it is over the share",
    miss / span > C._LOSS_FRAC, "%.3f" % (miss / span))

# ── 4b. THE TEE, 13 DEC: FEW HOLES, EACH WIDE ────────────────────────
#
# THE SHAPE THE HOLE COUNT COULD NOT SEE, and the reason this section
# exists. The tee lost 20s in 5 holes of a 193s recording -- 10% of
# it, four seconds at a time. `_LOSS_MIN_HOLES` wants three holes at
# once, and spread like that a 60-second window held about 1.6, so the
# rule refused it every single pass. Worse: refusing also RESET the
# give-up latch, so the ring could never accumulate a reason to
# complain either. Nothing restarted, nothing logged, one clip in ten
# unusable, and `journalctl | grep LOSING` came back empty -- which
# reads exactly like a healthy rig.
#
# TWO WIDE HOLES, which is what a 120s window of that recording holds
# and is the case the old rule cannot reach BY CONSTRUCTION: two is
# fewer than `_LOSS_MIN_HOLES`, so no threshold on share could have
# saved it. 14s of 120 is 11.7%, against the recording's own 10.4%.
_w = int(C._LOSS_WINDOW)
_drop = list(range(30, 37)) + list(range(80, 87))     # 7s, 7s
tee13 = ring_with(holed(_w, _drop))
miss, holes, span = tee13._recent_loss()
ok_("the fault is fewer holes than the scattered rule wants",
    holes < C._LOSS_MIN_HOLES, "%d holes" % holes)
ok_("...each one wide", holes and miss / holes >= 3.0,
    "%.1fs per hole" % (miss / holes if holes else 0))
ok_("...losing well over the severe share", miss / span > C._LOSS_FRAC_SEVERE,
    "%.1f%%" % (100.0 * miss / span))
# THE DISCRIMINATOR, in the manner of `test_the_old_test_still_says_healthy`
# above: if the old rule would have caught this, the case proves nothing.
ok_("THE OLD RULE WOULD HAVE LET THIS PASS",
    not (miss / span > C._LOSS_FRAC and holes >= C._LOSS_MIN_HOLES),
    "%.1f%% in %d holes" % (100.0 * miss / span, holes))
ok_("...but the ring catches it now", tee13._losing() is True)
ok_("...and tore the child down", tee13._proc is None)

# AND THE HICCUP STILL DOES NOT TRIP IT. The severity rule has to be
# the thing that separates these two, not the hole count.
_two = ring_with(holed(_w, [30, 31, 32, 33, 80, 81, 82, 83]))
miss2, holes2, span2 = _two._recent_loss()
ok_("two four-second dropouts are under the severe share",
    miss2 / span2 <= C._LOSS_FRAC_SEVERE, "%.1f%%" % (100.0 * miss2 / span2))
ok_("...so a working stream is left alone", _two._losing() is False)

# ── 4c. THE WINDOW MUST BE WIDE ENOUGH TO HOLD THE PATTERN ───────────
#
# The constant and the rule are one decision. A window that cannot fit
# `_LOSS_MIN_HOLES` of the gaps a real fault makes is a rule that
# cannot fire, whatever its thresholds say.
ok_("the judging window spans more than two minutes of holes",
    C._LOSS_WINDOW >= 100.0, "%.0fs" % C._LOSS_WINDOW)
ok_("...and the severe share sits between a hiccup and the fault",
    C._LOSS_FRAC < C._LOSS_FRAC_SEVERE < 0.104,
    "%.3f < %.3f < 0.104 (13 Dec ran 10.4%%)"
    % (C._LOSS_FRAC, C._LOSS_FRAC_SEVERE))
ok_("...and needs more than one hole, leaving single dropouts to the "
    "stall watchdog",
    C._LOSS_MIN_HOLES_SEVERE >= 2 and
    C._LOSS_MIN_HOLES_SEVERE < C._LOSS_MIN_HOLES,
    "%d" % C._LOSS_MIN_HOLES_SEVERE)

# ── 5. a new child is not blamed for the old one's holes ─────────────
# The restart itself leaves a hole, and every hole from before it is
# still on the disk. Counting those would have the ring restart for the
# damage its own restart did, and go on doing it.
now = now_s()
# THE CLEAN STRETCH MUST BE LONG ENOUGH TO BE JUDGED. Below
# `_LOSS_MIN_SPAN` this passes because nothing was read at all, not
# because the old child's holes were excluded -- which is the opposite
# of what it is here to prove.
_clean_span = C._LOSS_MIN_SPAN + 15.0
mixed = ring_with(
    # Badly holed seconds, then a 4s restart hole, then a clean run.
    holed(30, [2, 6, 10, 14, 18, 22, 26], end=now - (_clean_span + 4.0))
    + clean(int(_clean_span), end=now),
    child_started_at=now - (_clean_span - 0.5),
)
miss, holes, span = mixed._recent_loss()
ok_("holes from before this child are not counted",
    (miss, holes) == (0.0, 0), "%s missing in %s holes" % (miss, holes))
ok_("...and the span judged is only the new child's",
    _clean_span - 5.0 <= span <= _clean_span + 2.0, "%.1f" % span)
ok_("...so the ring is not restarted for them", mixed._losing() is False)

# ── 6. cooldown ──────────────────────────────────────────────────────
cd = ring_with(holed(60, [5, 9, 14, 21, 27, 33, 40, 44, 50, 55]))
ok_("the first judgement restarts", cd._losing() is True)
cd._proc = _Proc()
ok_("...and the next one does not, inside the cooldown",
    cd._losing() is False)
ok_("...so only one restart was spent", cd._loss_restarts == 1)

# ── 7. give up rather than loop ──────────────────────────────────────
gu = ring_with(holed(60, [5, 9, 14, 21, 27, 33, 40, 44, 50, 55]))
for _i in range(C._LOSS_GIVE_UP):
    gu._loss_restart_at = 0.0          # pretend the cooldown has passed
    gu._proc = _Proc()
    gu._losing()
ok_("it restarts up to the limit", gu._loss_restarts == C._LOSS_GIVE_UP,
    gu._loss_restarts)
gu._loss_restart_at = 0.0
gu._proc = _Proc()
ok_("...then stops trying", gu._losing() is False)
ok_("...and latches, so it says so once", gu._loss_gave_up is True)
ok_("...leaving the ring up — partial footage beats none",
    gu._proc is not None)

# ── 8. a clean window clears the latch ───────────────────────────────
# Weather passes. A give-up that only ever closed would leave the ring
# blind for the rest of the day.
for p in list(gu.dir.glob(C._NAME_GLOB)):
    p.unlink()
for t in clean(60):
    (gu.dir / _name(t)).write_bytes(b"x" * 1024)
gu._measure(gu.segments(include_current=True))
ok_("a clean window is not losing", gu._losing() is False)
ok_("...and clears the give-up", gu._loss_gave_up is False)
ok_("...and the restart count with it", gu._loss_restarts == 0)

# ── 8b. the constants are where the measurements put them ───────────
# Not the literals — the properties they were chosen for. Looping over
# `_LOSS_GIVE_UP` to prove `_LOSS_GIVE_UP` restarts happen says
# nothing about whether the limit is a sane one, and a limit of 99
# passes every other check here while leaving a dud camera being torn
# down every two minutes until dark.
ok_("a ring restarting cannot be fixed stops trying within ten minutes",
    C._LOSS_GIVE_UP * C._LOSS_COOLDOWN <= 600.0,
    "%d restarts %.0fs apart" % (C._LOSS_GIVE_UP, C._LOSS_COOLDOWN))
ok_("the threshold sits between the two rates measured on 7 Dec",
    0.008 < C._LOSS_FRAC < 0.15,
    "%.3f is not between the 0.8%% healthy and the 15%% sick"
    % C._LOSS_FRAC)
ok_("and a judged sample is at least a third of the window",
    C._LOSS_MIN_SPAN >= C._LOSS_WINDOW / 3.0,
    "%.0fs of %.0fs" % (C._LOSS_MIN_SPAN, C._LOSS_WINDOW))

# ── 9. too short a sample is not judged ──────────────────────────────
tiny = ring_with(holed(10, [2, 4, 6]))
miss, holes, span = tiny._recent_loss()
ok_("a sample under the floor is not judged", (miss, holes) == (0.0, 0),
    "%s in %s over %ss" % (miss, holes, span))
ok_("...and reports the span it had", 0 < span < C._LOSS_MIN_SPAN,
    "%.1f" % span)

# ── 10. a 2s-GOV camera is measured, not assumed ─────────────────────
# #2074's green: GOV 2s against a 1s setting, every boundary read as a
# one-second hole and the card said "77s in 77" for a clean recording.
# The unit is measured here too, so a clean 2s ring reads clean.
gov2 = ring_with(clean(30, unit=2.0), unit=1.0)
miss, holes, span = gov2._recent_loss()
ok_("a 2s-GOV ring under a 1s setting reads clean",
    (miss, holes) == (0.0, 0), "%s missing in %s holes" % (miss, holes))
ok_("...because the unit was measured", abs(gov2._seg_len - 2.0) < 1e-6,
    gov2._seg_len)
gov2bad = ring_with(holed(30, [4, 9, 15, 20, 25], unit=2.0), unit=1.0)
ok_("...and a real drop on that camera is still found",
    gov2bad._recent_loss()[1] == 5, gov2bad._recent_loss())

# ── 10b. a sample that is MOSTLY holes still reads as holes ──────────
# `segment_unit` takes the smallest spacing it can see, which is the
# right answer over the ring's whole listing and the wrong one over a
# short sick sample: a child dropping every other second has no
# one-second spacing left in it, so measuring the sample would read
# the hole as the segment length and report a clean 2s camera. The
# ring's own `_seg_len`, measured over everything it holds, is what
# `_recent_loss` passes in — and this is the case that needs it.
now = now_s()
# LONG ENOUGH TO BE JUDGED AT ALL. The new child's own output has to
# clear `_LOSS_MIN_SPAN` or `_recent_loss` declines to read a share off
# it -- and when that floor was raised with the window, this fixture's
# 30 seconds quietly fell under it and the three checks below passed on
# a sample nobody had looked at. Sized off the constant so it cannot
# drift under it again in silence.
_newspan = C._LOSS_MIN_SPAN + 15.0
worst = ring_with(
    # A long clean history from the previous child, then a stretch of a
    # new one that is dropping every other second.
    clean(120, end=now - (_newspan + 1.0))
    + [now - (_newspan - 1.0) + 2.0 * i
       for i in range(int(_newspan / 2.0))],
    child_started_at=now - (_newspan - 0.5),
)
ok_("the ring's unit comes from everything it holds",
    abs(worst._seg_len - 1.0) < 1e-6, worst._seg_len)
miss, holes, span = worst._recent_loss()
_want_holes = int(_newspan / 2.0) - 1
ok_("...so a child dropping every other second is caught",
    holes == _want_holes and miss == float(_want_holes),
    "%s missing in %s holes, wanted %d" % (miss, holes, _want_holes))
ok_("...and not mistaken for a clean 2s camera",
    miss / span > C._LOSS_FRAC, "%.3f" % (miss / span))
ok_("...and it restarts", worst._losing() is True)

# ── 10c. THE GREEN, 9 DEC: A 2s GOV READ AS 1s ──────────────────────
#
# Every judgement that morning read the same: 28-29s missing in 28-29
# holes of 57-59s, 49%, from 07:00 until it was found. That is not
# loss. It is one second present, one second missing, alternating --
# which is exactly a 2-second GOV whose unit has been measured as one
# second, on a camera the Cameras card showed delivering a clean 60
# fps.
#
# `segment_unit` took the MINIMUM spacing. The reasoning holds for
# holes, which only make gaps larger, and fails for everything else
# that makes one gap short: a restart join, an agent restart whose
# ring still holds the last run's segments, one irregular GOV. Any
# single one of those decided the answer for a 185-second listing.
#
# AND THE LOSS WATCH MADE IT SELF-SUSTAINING. A false reading
# restarted the ring, the restart left another short join, and the
# join was the evidence for the next false reading. The first one
# fired twenty seconds after a clean start, poisoned by the previous
# run's leftovers.
_gov2 = [float(i) * 2.0 for i in range(30)]
ok_("a clean 2s-GOV ring measures 2s", C.segment_unit(_gov2, 1.0) == 2.0)
ok_("...and reports no holes", C.gap_map(_gov2, 1.0) == [])
# The shape that broke it: one short join among thirty good spacings.
_joined = [0.0, 1.0] + [1.0 + i * 2.0 for i in range(1, 30)]
ok_("test_one_short_join_does_not_decide_the_segment_length",
    C.segment_unit(_joined, 1.0) == 2.0,
    "measured %s -- a single restart join poisoning a 185s listing is "
    "what cost the green a morning" % C.segment_unit(_joined, 1.0))
ok_("...so a 2s camera with a restart join still reports no loss",
    C.gap_map(_joined, 1.0) == [], C.gap_map(_joined, 1.0))
# And the ring, end to end, on that shape.
_r = ring_with(_joined, unit=1.0, window=600.0,
               child_started_at=_joined[0] - 1.0)
_miss, _holes, _span = _r._recent_loss()
ok_("...and the live watch sees nothing to restart for",
    (_miss, _holes) == (0.0, 0), "%s missing in %s holes" % (_miss, _holes))
ok_("...so the ring is left alone", _r._losing() is False)
# REAL LOSS ON THAT SAME CAMERA IS STILL FOUND. The median only moves
# if most segments go missing, and a third going missing is the case
# this has to catch.
_gov2_lossy = [t for i, t in enumerate(_gov2) if i % 3]
ok_("a 2s camera genuinely dropping a third is still caught",
    len(C.gap_map(_gov2_lossy, 1.0)) >= 8,
    C.gap_map(_gov2_lossy, 1.0))
ok_("...measured at its real 2s unit",
    C.segment_unit(_gov2_lossy, 1.0) == 2.0)

# ── 10d. AND THE RIG SAYS SO, instead of knowing it quietly ─────────
#
# `status()` has carried both the configured and the measured segment
# length since it was written, with a comment reading "a gap between
# them is the rig telling you its copy_segment_seconds no longer
# matches its camera". Nothing logged it and no card showed it, so the
# rig told nobody -- and on 9 Dec a 2s-GOV green counted its own
# boundaries as holes for a morning while the number that would have
# ended it in one line sat in a dict.
import logging  # noqa: E402

_seen = []


class _Catch(logging.Handler):
    def emit(self, rec):
        _seen.append(rec.getMessage())


_h = _Catch()
C.log.addHandler(_h)
try:
    _r = ring_with([float(i) * 2.0 for i in range(20)], unit=1.0,
                   window=600.0)
finally:
    C.log.removeHandler(_h)
_said = [m for m in _seen if "copy_segment_seconds" in m]
ok_("a 2s camera under a 1s setting is called out", len(_said) == 1,
    "%d lines mentioned it" % len(_said))
if _said:
    ok_("...with both numbers in the line",
        "2.00" in _said[0] and "1.00" in _said[0], _said[0][:90])
    ok_("...and says which one wins",
        "LOWER" in _said[0] or "lower" in _said[0], _said[0][:90])

_seen.clear()
C.log.addHandler(_h)
try:
    _r2 = ring_with(clean(20), unit=1.0, window=600.0)
finally:
    C.log.removeHandler(_h)
ok_("a camera that DOES match says nothing",
    not [m for m in _seen if "copy_segment_seconds" in m], _seen[:2])

_seen.clear()
C.log.addHandler(_h)
try:
    for _ in range(4):
        _r._measure(_r.segments(include_current=True))
finally:
    C.log.removeHandler(_h)
ok_("...and the mismatch is said ONCE, not every sweep",
    not [m for m in _seen if "copy_segment_seconds" in m],
    "a warning every half second is a warning nobody reads")

_lab = (ROOT / "frontend" / "src" / "pages"
        / "AdminCaptureLab.jsx").read_text()
ok_("the card shows the measured length, not the setting",
    "ring.segment_seconds_measured" in _lab)
ok_("...and flags the two disagreeing", "segMismatch(ring)" in _lab)

# ── 11. the status tells the truth about what is held ────────────────
st = ring_with(holed(60, [5, 9, 14, 21, 27, 33, 40, 44, 50, 55])).status()
ok_("seconds_held counts the segments, not the span",
    st["seconds_held"] == float(st["segments"]),
    "%s held, %s segments" % (st["seconds_held"], st["segments"]))
ok_("...and the span it covers is reported too",
    st["seconds_span"] > st["seconds_held"],
    "span %s, held %s" % (st["seconds_span"], st["seconds_held"]))
ok_("...with the difference named",
    abs(st["seconds_missing"]
        - (st["seconds_span"] - st["seconds_held"])) < 0.2,
    st["seconds_missing"])
ok_("...and the recent judgement carried for the card",
    st["losing"] is True and st["recent_holes"] == 10,
    "%s / %s" % (st["losing"], st["recent_holes"]))
clean_st = ring_with(clean(60)).status()
ok_("a clean ring reports nothing missing",
    clean_st["seconds_missing"] == 0.0 and clean_st["losing"] is False,
    clean_st["seconds_missing"])

# ── 12. the check is wired into the watch loop ───────────────────────
src = (ROOT / "pi-agent" / "agent" / "copycap.py").read_text()
tree = ast.parse(src)
watch = next((n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef)
              and n.name == "_watch_until_dead"), None)
ok_("_watch_until_dead exists", watch is not None)
calls = [n.func.attr for n in ast.walk(watch)
         if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
ok_("...and calls _losing, so the check actually runs",
    "_losing" in calls, calls)
ok_("...before the sweep's own stall test can be reached",
    calls.index("_losing") > calls.index("_sweep"),
    "the loss check must see a freshly swept listing")

# ── 13. the card is given the fields it needs ────────────────────────
lab = (ROOT / "frontend" / "src" / "pages"
       / "AdminCaptureLab.jsx").read_text()
for _k in ("ring.losing", "ring.seconds_missing", "ring.loss_restarts"):
    ok_("the capture lab reads %s" % _k, _k in lab)

print()
print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
