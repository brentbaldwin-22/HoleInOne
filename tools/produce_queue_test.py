"""Save returns at once, survives a restart, and the newest wins.

THREE THINGS, and the second two are what this file is about.

A save has returned immediately for a long time. What it could not
do was survive a restart -- the queue was a list of live threads, so
a deploy or a crash took every queued produce with it and said
nothing; the operator's save simply never happened and the first
anybody knew was a missing clip -- and it could not notice that the
same swing had been saved twice, so an operator who corrected a
tracer and saved again queued BOTH, and which one landed on the
record was decided by a race on the one core.

THE REVISION IS THE WHOLE PROTOCOL. Every submit bumps it and
replaces any pending save of the same swing. A worker claims a
record, drops it unproduced if the revision has moved on, and when
it finishes removes the file ONLY if the revision is still the one
it claimed -- so a save that arrives mid-produce is not swallowed by
the produce it overtook.

AND THE COUNT FOLLOWS THE QUEUE. Two saves of one swing leave ONE
record, so counting both as outstanding work leaks a number that
never comes back down and leaves the page reporting a produce that
nothing will ever finish.
"""
import ast
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
ADMIN = (ROOT / "backend/app/routers/admin.py").read_text()
MAIN = (ROOT / "backend/app/main.py").read_text()

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
from app.services import produce_queue as Q  # noqa: E402

D = Path(tempfile.mkdtemp())

# ── 1. ONE RECORD PER SWING, NEWEST WINS ────────────────────────────
r1 = Q.submit(D, 2076, 1, {"points": [1]})
r2 = Q.submit(D, 2076, 1, {"points": [1, 2]})
ok_("the first save is revision 1", r1["revision"] == 1)
ok_("the second save replaces it rather than queueing behind it",
    r2["revision"] == 2 and len(Q.pending(D)) == 1,
    str(len(Q.pending(D))))
ok_("...and says it replaced one, so the count does not leak",
    r1["replaced"] is False and r2["replaced"] is True)
ok_("the pending record carries the NEWER numbers",
    Q.pending(D)[0]["kwargs"]["points"] == [1, 2])
ok_("the superseded one knows it is superseded", Q.superseded(D, r1))
ok_("...and the current one does not", not Q.superseded(D, r2))

# ── 2. FINISHING STALE WORK DOES NOT SWALLOW A NEWER SAVE ───────────
ok_("completing the stale revision leaves the newer one queued",
    Q.complete(D, r1) is False and len(Q.pending(D)) == 1)
ok_("completing the current one clears the swing",
    Q.complete(D, r2) is True and len(Q.pending(D)) == 0)

# ── 3. A DIFFERENT SWING IS DIFFERENT WORK ──────────────────────────
Q.submit(D, 2076, 1, {})
Q.submit(D, 2076, 2, {})
Q.submit(D, 2081, 1, {})
ok_("three swings are three records", len(Q.pending(D)) == 3)
ok_("one of them can be dropped on its own", Q.forget(D, 2076, 2)
    and len(Q.pending(D)) == 2)
ok_("forgetting something that is not there is not an error",
    Q.forget(D, 2076, 2) is False)

# ── 4. FAIRNESS: A CORRECTION DOES NOT GO TO THE BACK ───────────────
#
# An operator who keeps fixing one swing is not creating newer work;
# it is the same work with better numbers, so a replacement inherits
# the queue position of the save it replaces.
D2 = Path(tempfile.mkdtemp())
_a = Q.submit(D2, 1, 0, {})
time.sleep(0.02)
_b = Q.submit(D2, 2, 0, {})
time.sleep(0.02)
_a2 = Q.submit(D2, 1, 0, {"fixed": True})
_order = [(r["upload_id"], r["slot"]) for r in Q.pending(D2)]
ok_("a replaced save keeps its place in the queue",
    _order[0] == (1, 0), str(_order))
ok_("...and the one behind it is still behind it", _order[1] == (2, 0))
ok_("the claim is the front of that order",
    (Q.claim(D2) or {}).get("upload_id") == 1)

# ── 5. IT IS ON DISK, WHICH IS THE POINT ────────────────────────────
_files = list((D2 / Q.QUEUE_DIRNAME).glob("q-*.json"))
ok_("every pending save is a file", len(_files) == 2, str(len(_files)))
_rec = json.loads(_files[0].read_text())
ok_("...that a fresh process can read back",
    "revision" in _rec and "kwargs" in _rec)
ok_("no temporary file is left behind",
    not list((D2 / Q.QUEUE_DIRNAME).glob("*.tmp")))
# A RECORD WRITTEN HALF-WAY IS NOT A CRASHED QUEUE.
(D2 / Q.QUEUE_DIRNAME / "q-9-9.json").write_text("{not json")
ok_("a corrupt record is skipped, not fatal", len(Q.pending(D2)) == 2)
ok_("...and claim still works past it",
    (Q.claim(D2) or {}).get("upload_id") == 1)

# ── 6. THE WIRING ───────────────────────────────────────────────────
_tree = ast.parse(ADMIN)


def _src(name):
    f = next((n for n in ast.walk(_tree)
              if isinstance(n, ast.FunctionDef) and n.name == name), None)
    return ast.unparse(f) if f else ""


_wp = _src("wizard_produce")
ok_("Save writes a queue record", "_pq.submit" in _wp)
ok_("...and no longer starts a thread of its own",
    "_heavy_thread" not in _wp)
ok_("...and makes sure something is draining the queue",
    "_pq_ensure_worker" in _wp)
ok_("...and only counts work when the queue actually grows",
    'if not _qrec.get(\'replaced\')' in _wp
    or 'if not _qrec.get("replaced")' in _wp)
ok_("the reply tells the page which save this is",
    "'revision'" in _wp or '"revision"' in _wp)

_loop = _src("_pq_loop")
ok_("the worker drops superseded work without producing it",
    "superseded" in _loop and "not producing it" in _loop)
ok_("...and takes the site-wide heavy gate to produce",
    "workload.heavy" in _loop)
ok_("...and ends a count only when a record leaves the queue",
    "_pq.complete" in _loop and "_produce_ended" in _loop)
ok_("a failing produce does not kill the drain thread",
    "except Exception" in _src("_pq_run_one"))
ok_("a dead worker is restarted rather than silently missing",
    "is_alive" in _src("_pq_ensure_worker"))
ok_("the queue is resumed at startup, not on the next save",
    "_pq_ensure_worker" in MAIN and "survived the restart" in MAIN)

# ── 7. AND THE DRAIN THREAD ACTUALLY DRAINS ─────────────────────────
#
# Everything above checks the protocol and the wiring separately.
# This runs the real loop: a stub stands in for the produce, the
# worker is started the way Save starts it, and the queue has to
# empty on its own.
import app.routers.admin as A  # noqa: E402

_D3 = Path(tempfile.mkdtemp())
_ran, _orig = [], (A.CLIPS_DIR, A.run_wizard_produce_job)
try:
    A.CLIPS_DIR = _D3
    A.run_wizard_produce_job = lambda **kw: _ran.append(kw)
    Q.submit(_D3, 7, 0, {"upload_id": 7, "marker": "first"})
    Q.submit(_D3, 7, 0, {"upload_id": 7, "marker": "second"})
    Q.submit(_D3, 8, 0, {"upload_id": 8, "marker": "other"})
    A._pq_ensure_worker()
    _t = time.time()
    while Q.pending(_D3) and time.time() - _t < 20:
        time.sleep(0.1)
    ok_("the worker empties the queue on its own",
        not Q.pending(_D3), str(len(Q.pending(_D3))))
    ok_("...producing each swing once", len(_ran) == 2, str(len(_ran)))
    _markers = sorted(k.get("marker") for k in _ran)
    ok_("...the SECOND save of the replaced swing, not the first",
        _markers == ["other", "second"], str(_markers))
    ok_("...and the swing that was never replaced is untouched",
        "other" in _markers)
    ok_("nothing is left outstanding for a drained swing",
        A.produce_inflight(7) == 0 and A.produce_inflight(8) == 0,
        "%s %s" % (A.produce_inflight(7), A.produce_inflight(8)))
finally:
    A.CLIPS_DIR, A.run_wizard_produce_job = _orig

# ── 8. THE SWEEPERS DO NOT EAT THE QUEUE ────────────────────────────
#
# The records live under CLIPS_DIR, which several sweepers walk
# looking for old footage to delete. They are all `iterdir()` with an
# `is_file()` guard today, so a `_queue` DIRECTORY is skipped -- but
# that is an accident of how they are written, and one `rglob` in a
# future sweep would start deleting queued saves while reporting a
# tidy disk. A durability guarantee nothing checks is a durability
# guarantee until somebody refactors.
#
# Run against a directory holding a record and an old video.
import os  # noqa: E402

from app.services import retention  # noqa: E402

_D4 = Path(tempfile.mkdtemp())
Q.submit(_D4, 99, 0, {"keep": "me"})
_old_vid = _D4 / "d3prod-99-x-0.mp4"
_old_vid.write_bytes(b"\x00" * 2048)
_ago = time.time() - 90 * 86400
os.utime(_old_vid, (_ago, _ago))
_old_img = _D4 / "heat-99.jpg"
_old_img.write_bytes(b"\x00" * 64)
os.utime(_old_img, (_ago, _ago))

try:
    retention.sweep_derived_images(hours=1, dry_run=False, clips_dir=_D4)
except Exception as exc:  # noqa: BLE001
    ok_("the image sweep runs", False, str(exc)[:120])
ok_("a queued save survives the derived-image sweep",
    len(Q.pending(_D4)) == 1, str(Q.pending(_D4)))
try:
    retention.sweep_to_headroom(None, min_free_gb=10 ** 9,
                                min_age_hours=0, dry_run=False,
                                clips_dir=_D4)
except Exception as exc:  # noqa: BLE001
    # No database here; what matters is that it did not take the queue
    # with it on the way past.
    pass
ok_("...and the headroom sweep", len(Q.pending(_D4)) == 1,
    str(Q.pending(_D4)))
ok_("...which is a directory, so a file-only walk never sees it",
    (_D4 / Q.QUEUE_DIRNAME).is_dir())

# ── 9. DELETING THE WORK DELETES THE SAVE ───────────────────────────
#
# A durable queue outlives the thing it was going to produce, which
# is the point of it and also a trap: left alone, the worker picks a
# record up minutes after the operator threw the cut away, opens a
# recording whose files have just been unlinked, and fails -- so
# they get an error for something they deliberately deleted.
_FLOW = (ROOT / "backend/app/routers/production_flow.py").read_text()
ok_("deleting a cut drops its queued save",
    "_pq.forget" in _FLOW and "dropped_queued_save" in _FLOW)
ok_("deleting a recording drops every save queued for it",
    "_pq.forget" in _src("delete_long_upload")
    and "_pq.pending" in _src("delete_long_upload"))
ok_("...and neither lets a queue error block the delete",
    "could not drop the queued save" in _FLOW
    and "could not drop queued saves" in ADMIN)

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
