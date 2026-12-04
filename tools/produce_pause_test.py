#!/usr/bin/env python3
"""Can an operator take the box back from the queue?

Produce serialises and it is the heaviest thing here, so a backlog of
automatic camera captures means every Produce, Find Ascents or wizard
run somebody starts by hand sits behind minutes of other people's golf.
Pausing is for working ON production rather than waiting for it.

The trap is pausing the WRONG thing. A pause that also swallowed the
button the operator just pressed would be a broken queue, not a paused
one -- and using that button is the entire reason to pause. So:

  1. automatic work is HELD, not run and not dropped,
  2. the operator's own runs still go straight through,
  3. resuming replays what was held, in its original order,
  4. pressing Produce on a held capture promotes it out of the hold,
  5. and the recovery sweeper stands down, because every attempt it
     makes SPENDS A RETRY -- a long pause would otherwise quietly
     exhaust each stalled event's budget and leave them unrecoverable
     the moment work resumed.

    python3 tools/produce_pause_test.py
"""
from __future__ import annotations

import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.routers import admin  # noqa: E402

FAIL: list[str] = []


def check(name, got, want):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'}  {name}: got {got!r}, want {want!r}")
    if not ok:
        FAIL.append(name)


BASE = datetime(2026, 10, 20, 9, 0, 0)


class FakeRow:
    def __init__(self, i):
        self.id = i
        # Minutes apart, so queue order is well defined and the resume
        # assertion is about order rather than about luck.
        self.created_at = datetime(2026, 10, 20, 9, i, 0)


class FakeDB:
    def get(self, _model, pk):
        return FakeRow(pk)

    def close(self):
        pass


# HOW LONG TO WAIT FOR A WORKER THREAD BEFORE CALLING IT STUCK.
#
# A SAFETY NET, NOT A DEADLINE. Both helpers below poll at 10 ms and
# return the moment the condition holds, so a generous value costs
# nothing on a passing run and is only reached when something is
# genuinely wedged.
#
# It was 5 s. This file failed once, inside a full-suite run of 159
# tests, and has not failed since: six isolated runs and two under
# twelve spinning CPU hogs on a four-core box all pass, with the old
# 5 s as well as with this.
#
# SO THE CAUSE IS NOT KNOWN, and raising this does not establish one.
# It is hardening on the one thing in here that can report a false
# "the queue never ran the job" -- a claim about the mechanism this
# file exists to check -- and it is free: on a passing run the whole
# file still takes 1.9 s either way, because these poll and return on
# the condition rather than sleeping the interval out.
#
# If it fails again, the thing to find out is what ELSE the batch was
# doing, not to raise this further.
WAIT_SEC = 30.0


def drain(seen, want, timeout=WAIT_SEC):
    """Wait until `want` jobs have run, or give up."""
    end = time.monotonic() + timeout
    while time.monotonic() < end and len(seen) < want:
        time.sleep(0.01)
    return list(seen)


def held(want, timeout=WAIT_SEC):
    """Wait for the hold to reach `want`.

    The worker does the deferring, not the enqueue, so "held" is true a
    moment after the call rather than during it. Waiting for the number
    rather than sleeping a guessed interval keeps the test about the
    hold instead of about the scheduler.
    """
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        n = admin.produce_queue_status()["held"]
        if n >= want:
            return n
        time.sleep(0.01)
    return admin.produce_queue_status()["held"]


def quiet(seen, for_sec=0.4):
    """Assert nothing runs for a while — the hold is the absence."""
    time.sleep(for_sec)
    return list(seen)


def setup():
    """Fresh queue state and a stubbed produce. Returns (seen, restore)."""
    seen: list = []
    gate = threading.Event()
    gate.set()

    def fake_produce(upload_id, hole_number=None, debug_artifacts=False):
        gate.wait(5)
        seen.append(upload_id)
        return {"ok": True}

    saved = admin.run_produce_job
    admin.run_produce_job = fake_produce
    admin.set_produce_paused(False)
    with admin._produce_lock:
        admin._produce_pending.clear()
        admin._produce_deferred.clear()
        while not admin._produce_q.empty():
            try:
                admin._produce_q.get_nowait()
                admin._produce_q.task_done()
            except Exception:  # noqa: BLE001
                break

    def restore():
        admin.set_produce_paused(False)
        admin.run_produce_job = saved

    return seen, gate, restore


def test_a_pause_holds_automatic_work_only():
    seen, _gate, restore = setup()
    try:
        admin.set_produce_paused(True)
        admin.enqueue_produce_job(upload_id=11, db=FakeDB(), manual=False)
        check("an automatic job does not run while paused",
              quiet(seen), [])
        check("  it is held, not dropped", held(1), 1)
        # THE POINT OF PAUSING. The operator's own run is why the queue
        # was paused in the first place.
        admin.enqueue_produce_job(upload_id=22, db=FakeDB(), manual=True)
        check("the operator's own run goes straight through",
              drain(seen, 1), [22])
        check("  and the automatic one is still held",
              admin.produce_queue_status()["held"], 1)
    finally:
        restore()


def test_resuming_replays_the_hold_in_order():
    seen, _gate, restore = setup()
    try:
        admin.set_produce_paused(True)
        for uid in (31, 32, 33):
            admin.enqueue_produce_job(upload_id=uid, db=FakeDB(),
                                      manual=False)
        check("three held", held(3), 3)
        out = admin.set_produce_paused(False)
        check("resuming releases them", out["released"], 3)
        # Oldest first, which is the queue's own rule: a capture from
        # this morning must not jump the one from an hour ago just
        # because a pause reshuffled them.
        check("  and they run in order", drain(seen, 3), [31, 32, 33])
        check("  with nothing left held",
              admin.produce_queue_status()["held"], 0)
    finally:
        restore()


def test_produce_on_a_held_card_promotes_it():
    seen, _gate, restore = setup()
    try:
        admin.set_produce_paused(True)
        admin.enqueue_produce_job(upload_id=41, db=FakeDB(), manual=False)
        check("held to begin with", held(1), 1)
        # Somebody is looking at this capture and has pressed Produce.
        # Still paused -- but no longer automatic.
        admin.enqueue_produce_job(upload_id=41, db=FakeDB(), manual=True)
        check("asking by hand runs it anyway", drain(seen, 1), [41])
        check("  and takes it out of the hold",
              admin.produce_queue_status()["held"], 0)
        check("  while the queue is still paused",
              admin.produce_queue_status()["paused"], True)
        # CONTROL: a SECOND automatic job is still held, so the promotion
        # above was about that one job and not a hidden un-pause.
        admin.enqueue_produce_job(upload_id=42, db=FakeDB(), manual=False)
        check("control, automatic work is still held",
              (quiet(seen), held(1)), ([41], 1))
    finally:
        restore()


def test_the_recovery_sweep_stands_down_while_paused():
    """Because every attempt it makes spends a retry."""
    from app.routers import cameras

    seen, _gate, restore = setup()
    kicked: list = []
    saved = (cameras.produce_queue_status if hasattr(
        cameras, "produce_queue_status") else None)
    saved_run = cameras._run_camera_event_job
    try:
        cameras._run_camera_event_job = (
            lambda eid, allow_tee_only=False: kicked.append(eid))
        admin.set_produce_paused(True)
        cameras._camera_event_recovery_sweep()
        check("a paused queue is not swept", kicked, [])
        # CONTROL: the same sweep with the same settings DOES reach the
        # database when the queue is running -- otherwise the empty list
        # above proves only that the sweep is disabled outright.
        admin.set_produce_paused(False)
        touched: list = []
        _saved_sl = cameras.SessionLocal

        class _Spy:
            def query(self, *_a, **_k):
                touched.append(1)
                raise RuntimeError("far enough")

            def close(self):
                pass

        cameras.SessionLocal = lambda: _Spy()
        try:
            cameras._camera_event_recovery_sweep()
        except RuntimeError:
            pass
        finally:
            cameras.SessionLocal = _saved_sl
        check("control, a running queue IS swept", len(touched) > 0, True)
    finally:
        cameras._run_camera_event_job = saved_run
        if saved is not None:
            cameras.produce_queue_status = saved
        restore()


def test_every_automatic_call_site_says_so():
    """WHICH CALLERS ARE AUTOMATIC -- the half the mechanics cannot test.

    `enqueue_produce_job` defaults to manual=True on purpose: a new
    call site should be one a pause does not silently swallow. But the
    two upload routes took that default, so landing a file produced it
    however paused the queue was. An operator watched clips appear
    under a pause banner and could only conclude the pause had come
    undone again -- which is what it looked like, and it was not.

    A produce that starts because an upload FINISHED is automatic. A
    produce that starts because somebody pressed a button is not.
    """
    src = (Path(__file__).resolve().parents[1]
           / "backend/app/routers/admin.py").read_text()
    cam = (Path(__file__).resolve().parents[1]
           / "backend/app/routers/cameras.py").read_text()

    # THE DEFAULT STAYS PROTECTIVE. Flipping it would make every
    # future call site silently pausable, which is the opposite
    # mistake and a worse one.
    check("the default is still manual=True",
          "manual: bool = True" in src, True)

    # Both upload routes, which are what land a file.
    check("quick-upload enqueues as automatic",
          "enqueue_produce_job(upload_id=upload_row.id, hole_number=None,\n"
          "                        manual=False)" in src, True)
    check("long-upload enqueues as automatic",
          "hole_number=int(starting_hole) if starting_hole else None,\n"
          "            manual=False,\n" in src, True)
    # ...and the camera path, which already distinguished the two.
    check("the camera path still passes its own flag",
          "manual=manual," in cam, True)

    # AND NOTHING ENQUEUES ON THE DEFAULT ANY MORE. A bare call is how
    # this got in, so the absence is the thing worth pinning.
    import re
    # The lookbehind skips the DEFINITION. Filtering on `"def " not in
    # match` does not: the match starts after the word, so the
    # signature was being scanned as if it were a call and passed only
    # because it happens to contain "manual" -- a guard that looked
    # like it worked and tested nothing.
    bare = [m.group(0) for m in
            re.finditer(r"(?<!def )enqueue_produce_job"
                        r"\((?:[^()]|\([^()]*\))*\)", src)
            if "manual" not in m.group(0)]
    check("no caller is left on the default", bare, [])


for fn in (test_a_pause_holds_automatic_work_only,
           test_resuming_replays_the_hold_in_order,
           test_produce_on_a_held_card_promotes_it,
           test_the_recovery_sweep_stands_down_while_paused,
           test_every_automatic_call_site_says_so):
    print(f"\n-- {fn.__name__}")
    fn()

print()
if FAIL:
    print(f"{len(FAIL)} FAILED: " + ", ".join(FAIL))
    sys.exit(1)
print("all good")
