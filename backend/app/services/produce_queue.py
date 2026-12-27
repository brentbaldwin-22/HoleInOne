"""The produce queue: durable, one per swing, newest wins.

WHAT WAS ALREADY TRUE. Save has returned immediately for a long
time -- the endpoint starts a thread and the operator moves on --
and the heavy gate makes sure only one produce runs at a time. The
two things it could not do are the two this file exists for.

NEWEST WINS. Edit a tracer, Save, notice something, fix it, Save
again: that queued two produces of the same swing. The first spent
twenty seconds rendering a line the operator had already corrected,
on the one core, while the one they actually wanted waited behind
it. Worse, both finished, in whichever order the gate let them, so
the clip on the record was decided by a race. Here a save REPLACES
any pending save of the same swing, and a job whose revision has
moved on while it waited is dropped without being produced.

AND IT SURVIVES A RESTART. The queue was a list of live threads, so
a deploy, a crash or an out-of-memory kill at the wrong moment lost
every queued produce with nothing anywhere saying so -- the
operator's save simply never happened, and the first they knew was
a missing clip. The queue is files on disk: a save is not accepted
until its record is written, and whatever is on disk at startup is
what is still to do.

WHY FILES AND NOT A TABLE. A table would need a migration and a
model for something whose whole lifetime is minutes, and this
deployment is one instance on one core. One small JSON per pending
swing, written and renamed atomically, is durable against every
failure a single box actually has.

THE REVISION IS THE WHOLE PROTOCOL. Every submit bumps it. A worker
claims a record, and when it finishes it deletes the file ONLY if
the revision is still the one it claimed -- so a save that arrived
mid-produce is not swallowed by the produce it overtook, and gets
run after it.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger("teevision.produce_queue")

QUEUE_DIRNAME = "_queue"

#: One writer at a time per process. The rename is atomic, so this is
#: about the read-modify-write that bumps the revision, not the write.
_lock = threading.Lock()


def queue_dir(clips_dir) -> Path:
    d = Path(clips_dir) / QUEUE_DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(clips_dir, upload_id: int, slot: int) -> Path:
    return queue_dir(clips_dir) / ("q-%d-%d.json" % (int(upload_id),
                                                     int(slot)))


def _read(path: Path):
    """One record, or None. A half-written or junk file is not fatal."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            rec = json.load(fh)
        if isinstance(rec, dict) and rec.get("upload_id") is not None:
            return rec
        log.warning("produce queue: ignoring a record with no upload: %s",
                    path.name)
    except FileNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001
        # A RECORD WE CANNOT READ IS NOT A REASON TO STOP. It is one
        # lost save, said out loud, against a queue that stops dead.
        log.warning("produce queue: unreadable record %s: %s",
                    path.name, exc)
    return None


def submit(clips_dir, upload_id: int, slot: int, kwargs: dict,
           label: str | None = None) -> dict:
    """Queue a produce for one swing, replacing any pending one.

    Returns the record as written. Raises only if the record cannot
    be made durable -- the caller must then NOT tell the operator
    their save is safe, because it is not.
    """
    p = _path(clips_dir, upload_id, slot)
    with _lock:
        _prev = _read(p)
        rec = {
            "upload_id": int(upload_id),
            "slot": int(slot),
            # MONOTONIC PER SWING, and it starts from whatever was
            # already pending so a replacement always sorts after the
            # thing it replaces -- including across a restart, because
            # the number came off the disk.
            "revision": int((_prev or {}).get("revision") or 0) + 1,
            "enqueued_at": time.time(),
            # The queue position a replacement INHERITS. Without this
            # an operator who keeps correcting one swing would keep
            # sending it to the back while other recordings went
            # first; their swing is not newer work, it is the same
            # work with better numbers.
            "first_queued_at": ((_prev or {}).get("first_queued_at")
                                or time.time()),
            "label": label,
            # WHETHER THIS DISPLACED A PENDING SAVE, which the caller
            # needs in order to keep any count of outstanding work
            # straight: two saves of one swing leave ONE record, so
            # counting both as queued work leaks a count that never
            # comes back down.
            "replaced": bool(_prev),
            "kwargs": kwargs,
        }
        _write_atomic(p, rec)
    log.info("produce queue: upload=%s swing=%s queued at revision %d%s",
             upload_id, slot, rec["revision"],
             " (replacing a pending save)" if _prev else "")
    return rec


def _write_atomic(p: Path, rec: dict) -> None:
    """Write, flush, fsync, rename. Anything less is not durable.

    A plain write leaves a window where the file exists and is
    empty, and that window is exactly when the box dies in the story
    this file is here to prevent.
    """
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".q-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(rec, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def pending(clips_dir) -> list[dict]:
    """Everything still to do, oldest first by when it FIRST arrived."""
    out = []
    for f in sorted(queue_dir(clips_dir).glob("q-*.json")):
        rec = _read(f)
        if rec:
            out.append(rec)
    out.sort(key=lambda r: (r.get("first_queued_at")
                            or r.get("enqueued_at") or 0.0))
    return out


def claim(clips_dir, skip: set | None = None):
    """The next record to produce, or None. Does not remove it.

    LEFT ON DISK WHILE IT RUNS, on purpose. A record removed at claim
    time is a record lost if the box dies mid-produce, which is the
    failure this queue exists to survive. `complete` removes it, and
    only if nothing newer arrived.
    """
    for rec in pending(clips_dir):
        if skip and (rec["upload_id"], rec["slot"]) in skip:
            continue
        return rec
    return None


def superseded(clips_dir, rec: dict) -> bool:
    """Has a newer save for this swing arrived since `rec` was made.

    Checked before producing, so twenty seconds are not spent on a
    tracer the operator has already corrected, and again is harmless.
    """
    cur = _read(_path(clips_dir, rec["upload_id"], rec["slot"]))
    return bool(cur and int(cur.get("revision") or 0)
                > int(rec.get("revision") or 0))


def complete(clips_dir, rec: dict) -> bool:
    """Done with `rec`. Removes it unless something newer is waiting.

    Returns True if the record was removed, False if a newer save
    arrived while this one ran and is being left for the next pass.
    """
    p = _path(clips_dir, rec["upload_id"], rec["slot"])
    with _lock:
        cur = _read(p)
        if cur and int(cur.get("revision") or 0) != int(
                rec.get("revision") or 0):
            log.info("produce queue: upload=%s swing=%s finished revision "
                     "%s but revision %s is waiting — keeping it",
                     rec["upload_id"], rec["slot"], rec.get("revision"),
                     cur.get("revision"))
            return False
        p.unlink(missing_ok=True)
    return True


def forget(clips_dir, upload_id: int, slot: int) -> bool:
    """Drop a pending save outright. For a deleted cut or recording."""
    p = _path(clips_dir, upload_id, slot)
    with _lock:
        _ok = p.exists()
        p.unlink(missing_ok=True)
    return _ok


# ── WHETHER THIS SAVE CHANGES THE CLIP ─────────────────────────────
#
# Pressing Save after looking at a swing and changing nothing used to
# queue a full produce: twenty to forty seconds of the one core to
# render a clip identical to the one already on the record, while a
# save that DID change something waited behind it.
#
# The fingerprint is deliberately narrow. It covers what the renderer
# reads and nothing else, so a field that cannot move a pixel -- a
# note, a name, a timestamp -- does not force a render, and anything
# the clip is actually drawn from does.
#
# WHEN IN DOUBT IT PRODUCES. An unknown shape, a missing previous
# fingerprint, a clip whose file is gone: every one of those falls
# through to producing. The cost of a needless render is half a
# minute; the cost of skipping a needed one is an operator whose
# correction silently did nothing, which is the failure this whole
# project has spent its time on.


# Bump when the renderer's output changes for the same inputs (new
# overlays, replay effects), so unchanged swings are produced again.
RENDER_REV = "2026-12-27-logo-transparent"

# The swing-record keys that change what is drawn but are not in the
# job kwargs: the hand-plotted descent, the replay and the drawn arcs.
_DRAWN_KEYS = ("green_track", "green_replay", "green_replay_arc",
               "green_arc", "tracer_arc", "tracer_end", "tracer_flight_sec",
               "rest_manual", "rest_manual_frame", "landing_frame",
               "landing")


def fingerprint(kwargs: dict, style: str | None = None,
                record: dict | None = None) -> str:
    """A digest of everything the produced clip is drawn from."""
    import hashlib

    def _pt(p):
        # Rounded, because a float that survived a JSON round trip is
        # not always the float that went in, and a clip is not drawn
        # to a thousandth of a pixel.
        try:
            return (int(p["frame"]), round(float(p["x"]), 2),
                    round(float(p["y"]), 2))
        except (KeyError, TypeError, ValueError):
            return None

    _k = kwargs or {}
    _ball = _k.get("ball_xy") or []
    _parts = {
        "ball": [round(float(v), 2) for v in _ball] if _ball else None,
        "impact": _k.get("impact_frame"),
        "launch": _k.get("launch_frame"),
        "landing_frame": _k.get("landing_frame"),
        "landing_spot": _k.get("landing_spot"),
        "descent_first": _k.get("descent_first_frame"),
        "flight_sec": (round(float(_k["flight_sec"]), 3)
                       if _k.get("flight_sec") is not None else None),
        "hole": _k.get("hole_number"),
        "solo": bool(_k.get("solo")),
        "no_tracer": _k.get("no_tracer"),
        "points": [_pt(p) for p in (_k.get("points") or [])],
        # THE STYLE IS PART OF THE PICTURE. Change it and every clip
        # needs redrawing, so a fingerprint that ignored it would make
        # the change invisible to exactly the swings it applies to.
        "style": style,
        "rev": RENDER_REV,
        "record": {k: (record or {}).get(k) for k in _DRAWN_KEYS},
    }
    return hashlib.sha256(
        json.dumps(_parts, sort_keys=True, default=str).encode()
    ).hexdigest()[:32]
