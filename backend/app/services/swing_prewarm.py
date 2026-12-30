"""Build the swing review before the golfer asks for it.

A vision call over a round's worth of frames takes the better part of a
minute. Made on first open, that is a minute of spinner on the one page
the golfer actually came for, right after an email told them their
videos were ready.

So it is built in the background instead and waiting when they arrive.

THE DUE TIME IS PUSHED BACK BY EVERY NEW CLIP, which is the whole
design. Stamped once on the first clip, the build would run while the
golfer was still on the 2nd tee and cache an analysis of one swing for
the entire round -- and a one-swing analysis cannot say what repeats,
which is the only thing a round-level read is for. The par 3s of one
round can be hours apart, so the clock restarts each time another lands
and the build happens once, after the last of them.

Stored, not slept, for the reason thanks.py gives: a timer in a thread
dies with the container and a round that finished before a deploy would
never get its review.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from ..config import settings
from . import storage, swing_review

log = logging.getLogger("teevision.swing_prewarm")

SWEEP_INTERVAL_SEC = 120.0
_BATCH = 10            # vision calls are not free; a pass stays small
MAX_SWINGS = 6
HISTORY_ROUNDS = 3

CLIPS_DIR = Path(__file__).resolve().parents[2] / settings.upload_dir / "clips"


# OFF. The round-level analysis was replaced by per-swing analysis in the
# player console (routers/auth.py /me/swings), which golfers ask for
# themselves. Nothing builds a round review in the background any more.
ROUND_REVIEW_ENABLED = False


def schedule(participant) -> None:
    """(Re)start the quiet period for this golfer's review.

    Called whenever a clip is assigned to them. An existing review is
    dropped: another clip means the round it described is not the round
    they played, and a stale analysis that silently omits a swing is
    worse than one that takes a moment to rebuild.
    """
    delay = float(settings.swing_review_delay_min or 0)
    if not ROUND_REVIEW_ENABLED or delay <= 0:
        return
    participant.swing_review = None
    participant.swing_review_due_at = datetime.utcnow() + timedelta(minutes=delay)


def _history_for(db, participant) -> list:
    """This golfer's earlier analysed rounds, newest first.

    Matched on user_id, so it only follows a signed-in golfer. A
    walk-up with no account gets a first-time analysis every round,
    which is correct: we have no way to know it is the same person.
    """
    from ..models import Course, Participant, TeeTime

    if not participant.user_id:
        return []
    rows = (
        db.query(Participant, TeeTime, Course)
        .join(TeeTime, Participant.tee_time_id == TeeTime.id)
        .join(Course, TeeTime.course_id == Course.id)
        .filter(
            Participant.user_id == participant.user_id,
            Participant.id != participant.id,
            Participant.swing_review.isnot(None),
        )
        .order_by(TeeTime.starts_at.desc())
        .limit(HISTORY_ROUNDS)
        .all()
    )
    out = []
    for p, tee, course in rows:
        review = p.swing_review or {}
        if not review.get("ok"):
            continue
        out.append({
            "when": tee.starts_at.date().isoformat() if tee.starts_at else None,
            "course": course.name if course else None,
            "tempo": review.get("tempo") or {},
            "improve": review.get("improve") or [],
            "costing": review.get("costing") or [],
        })
    return out


def generate_for(db, participant) -> dict:
    """Build and store one round's review. Returns what the gallery shows.

    Shared by the sweeper and the gallery endpoint so the two cannot
    drift into giving different answers for the same round.
    """
    from ..models import ClipProcessingStatus, Course, VideoClip

    clips = (
        db.query(VideoClip)
        .filter(
            VideoClip.participant_id == participant.id,
            VideoClip.processing_status == ClipProcessingStatus.assigned.value,
        )
        .order_by(VideoClip.hole_number.asc(), VideoClip.captured_at.asc())
        .all()
    )
    if not clips:
        return {"ok": False, "error": "no clips in this round yet"}

    swings = []
    for c in clips[:MAX_SWINGS]:
        # tee_clip_url first: the tee segment alone, with no cut to the
        # green for the analyser to work around.
        url = c.tee_clip_url or c.tracer_url or c.source_url
        if not url:
            continue
        name = url.split("?")[0].rsplit("/", 1)[-1]
        if not storage.ensure_local(CLIPS_DIR, name):
            continue
        swings.append({"clip_id": c.id, "hole": c.hole_number,
                       "path": CLIPS_DIR / name})
    if not swings:
        return {"ok": False,
                "error": "none of this round's clip files could be found"}

    course = None
    if participant.tee_time is not None:
        course = db.get(Course, participant.tee_time.course_id)
    out = swing_review.analyse_round(
        swings, course=(course.name if course else None),
        history=_history_for(db, participant))
    if out.get("ok"):
        participant.swing_review = out
        participant.swing_review_due_at = None
        db.commit()
    return out


def sweep_due(db) -> int:
    """Build every review whose quiet period has elapsed."""
    from ..models import Participant

    now = datetime.utcnow()
    due = (
        db.query(Participant)
        .filter(
            Participant.swing_review_due_at.isnot(None),
            Participant.swing_review_due_at <= now,
            Participant.swing_review.is_(None),
            Participant.paid.is_(True),
        )
        .order_by(Participant.swing_review_due_at.asc())
        .limit(_BATCH)
        .all()
    )

    built = 0
    for p in due:
        try:
            out = generate_for(db, p)
        except Exception as exc:  # noqa: BLE001
            log.warning("swing_prewarm: build failed for participant %s: %s",
                        p.id, exc)
            db.rollback()
            # Pushed out rather than cleared, so a clip file that is
            # briefly missing gets another go instead of this golfer
            # losing their review for good.
            p.swing_review_due_at = now + timedelta(minutes=30)
            db.commit()
            continue
        if out.get("ok"):
            built += 1
            continue
        # A real refusal -- no clips, nothing readable. Retrying on a
        # loop would just burn the same vision call every pass.
        log.info("swing_prewarm: participant %s not reviewable: %s",
                 p.id, out.get("error"))
        p.swing_review_due_at = None
        db.commit()

    if built:
        log.info("swing_prewarm: built %s review(s)", built)
    return built


def start_sweeper(interval_sec: float = SWEEP_INTERVAL_SEC) -> None:
    """Run sweep_due on a loop. Idempotent to start."""
    if not ROUND_REVIEW_ENABLED or not settings.swing_review_delay_min:
        log.info("swing_prewarm: round pre-build is switched off")
        return
    ok, why = swing_review.available()
    if not ok:
        log.info("swing_prewarm: not starting, %s", why)
        return
    if getattr(start_sweeper, "_started", False):
        return
    start_sweeper._started = True  # type: ignore[attr-defined]

    def _loop() -> None:
        from ..database import SessionLocal

        log.info("swing_prewarm: sweeper started (%s min quiet, %ss interval)",
                 settings.swing_review_delay_min, interval_sec)
        while True:
            db = SessionLocal()
            try:
                sweep_due(db)
            except Exception as exc:  # noqa: BLE001
                log.warning("swing_prewarm: sweep failed: %s", exc)
                try:
                    db.rollback()
                except Exception:  # noqa: BLE001
                    pass
            finally:
                db.close()
            time.sleep(interval_sec)

    threading.Thread(target=_loop, daemon=True,
                     name="swing-prewarm-sweeper").start()
