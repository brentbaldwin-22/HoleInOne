"""Registrations that reached the card screen and were never paid for.

A golfer fills the form, lands on the Payment Element, and closes the
tab. The row stays. Before this sweeper it stayed FOR EVER, and it was
not an untidy roster -- it was three live problems:

  * it showed on the operator's Players list as a golfer;
  * it held a place against the tee time's max_players, so the sheet
    filled up with people who never paid;
  * its gallery token worked, and the clip picker never checked `paid`,
    so abandoning the payment was a way to get a free round.

The second and third are fixed where they live (`_seats_taken` in
routers/public.py, `_get_participant` in routers/gallery.py). This file
handles the row itself.

CANCEL BEFORE DELETE. The intent is still confirmable while it exists,
so a tab left open on the card screen could pay us after we had deleted
the golfer -- and the webhook would find nobody and answer {"ok": true}
exactly as if all were well. Cancelling first makes that impossible.
And when the cancel fails because the intent already SUCCEEDED, that is
not an error to log and skip past: it means they paid while we were
deciding to forget them, so the row is kept and marked paid instead.

Nothing here deletes a participant who has clips, a claim, or anything
else pointing at them. An unpaid row should have none of those, so if
one does, something happened that nobody predicted and a human should
look at it rather than have it swept.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import settings
from ..models import Participant
from . import stripe_service

log = logging.getLogger("golfreelz.abandoned")

SWEEP_INTERVAL_SEC = 600.0   # 10 min; the window is 45, so this is ample
_BATCH = 100                 # cap per pass, so a backlog cannot stall boot

_UPLOAD_ROOT = Path(__file__).resolve().parents[2] / settings.upload_dir


def _delete_selfie(p: Participant) -> bool:
    """Remove the registration photo. A missing file is a success."""
    if not p.selfie_path:
        return True
    try:
        f = (_UPLOAD_ROOT / p.selfie_path).resolve()
        # Never follow a stored path out of the uploads tree.
        if _UPLOAD_ROOT.resolve() not in f.parents:
            log.warning("abandoned: refusing to delete %s (outside uploads)", f)
            return False
        f.unlink(missing_ok=True)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("abandoned: could not delete selfie for %s: %s", p.id, exc)
        return False


def sweep_abandoned(db: Session, dry_run: bool | None = None) -> dict:
    """One pass. Returns a tally of what happened."""
    if dry_run is None:
        dry_run = settings.abandoned_sweep_dry_run

    minutes = settings.abandoned_registration_minutes
    if minutes <= 0:
        return {"disabled": True}

    cutoff = datetime.utcnow() - timedelta(minutes=minutes)
    rows = (
        db.query(Participant)
        .filter(
            Participant.paid.is_(False),
            # A REFUND ALSO SETS paid=False (routers/admin.py), so without
            # this the sweeper would eat every refunded golfer forty-five
            # minutes after they registered and take the record of the
            # refund with them. Refunded is not unpaid: it is paid, and
            # then given back, and both halves are worth keeping.
            Participant.refunded_at.is_(None),
            Participant.created_at < cutoff,
        )
        .order_by(Participant.created_at.asc())
        .limit(_BATCH)
        .all()
    )

    tally = {"looked_at": len(rows), "deleted": 0, "kept_paid": 0,
             "skipped": 0, "dry_run": bool(dry_run)}

    for p in rows:
        age = int((datetime.utcnow() - p.created_at).total_seconds() // 60)
        who = f"#{p.id} {p.name!r} <{p.email or p.mobile or 'no contact'}> {age}m old"

        if p.clips:
            log.warning("abandoned: %s has %d clip(s); leaving it", who, len(p.clips))
            tally["skipped"] += 1
            continue

        if dry_run:
            log.info("abandoned: WOULD remove %s", who)
            tally["deleted"] += 1
            continue

        res = stripe_service.cancel_payment_intent(p.stripe_payment_intent_id)

        if res.get("status") == "succeeded":
            # They paid. Keep them, and fix the record rather than lose it.
            p.paid = True
            db.commit()
            log.warning("abandoned: %s HAD PAID -- kept and marked paid", who)
            tally["kept_paid"] += 1
            continue

        if not res.get("ok"):
            log.warning("abandoned: could not cancel intent for %s: %s",
                        who, res.get("error"))
            tally["skipped"] += 1
            continue

        _delete_selfie(p)
        try:
            db.delete(p)
            db.commit()
        except Exception as exc:  # noqa: BLE001
            # Something still points at this row. Leave it for a person.
            db.rollback()
            log.warning("abandoned: could not delete %s: %s", who, exc)
            tally["skipped"] += 1
            continue

        log.info("abandoned: removed %s", who)
        tally["deleted"] += 1

    return tally


def start_abandoned_sweeper(interval_sec: float = SWEEP_INTERVAL_SEC) -> None:
    """Run sweep_abandoned on a loop. Idempotent to start.

    No-op when the window is 0, which is the off switch.
    """
    if settings.abandoned_registration_minutes <= 0:
        log.info("abandoned: sweeper disabled (abandoned_registration_minutes=0)")
        return
    if getattr(start_abandoned_sweeper, "_started", False):
        return
    start_abandoned_sweeper._started = True  # type: ignore[attr-defined]

    def _loop() -> None:
        from ..database import SessionLocal

        log.info(
            "abandoned: sweeper started (%s min window, %ss interval, dry_run=%s)",
            settings.abandoned_registration_minutes, interval_sec,
            settings.abandoned_sweep_dry_run,
        )
        while True:
            db = SessionLocal()
            try:
                tally = sweep_abandoned(db)
                if tally.get("deleted") or tally.get("kept_paid") or tally.get("skipped"):
                    log.info("abandoned: pass done %s", tally)
            except Exception as exc:  # noqa: BLE001
                log.warning("abandoned: sweep failed: %s", exc)
                try:
                    db.rollback()
                except Exception:  # noqa: BLE001
                    pass
            finally:
                db.close()
            time.sleep(interval_sec)

    threading.Thread(target=_loop, name="abandoned-sweeper", daemon=True).start()
