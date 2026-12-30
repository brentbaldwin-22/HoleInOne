"""Routes that the mobile-web registration flow hits (no auth, token-gated)."""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..deps import optional_user
from ..models import ClipProcessingStatus, Course, HIOStatus, HoleInOneEvent, Participant, Showcase, TeeTime, User, VideoClip
from ..schemas import (
    PublicCourseOut,
    RegistrationResult,
    TeeTimeOut,
)
from ..services import appearance, highlights, notifications, tee_times
from ..services import site_theme
from ..services.qr import generate_qr_png
from ..services.stripe_service import (
    create_registration_payment_intent,
    payments_configured,
)
from ..services.tee_sheet import list_available_tee_times

log = logging.getLogger("teevision.public")

router = APIRouter(prefix="/api/public", tags=["public"])

UPLOAD_ROOT = Path(__file__).resolve().parents[2] / settings.upload_dir
SELFIE_DIR = UPLOAD_ROOT / "selfies"
SELFIE_DIR.mkdir(parents=True, exist_ok=True)


def _get_course_by_token(db: Session, token: str) -> Course:
    course = db.query(Course).filter(Course.qr_token == token).first()
    if not course:
        raise HTTPException(404, "course not found")
    return course


@router.get("/theme")
def get_site_theme(db: Session = Depends(get_db)):
    """Which colours the site wears. Read on every page load, so it is
    deliberately two short strings and no auth."""
    return site_theme.get_theme(db)


@router.get("/courses", response_model=list[PublicCourseOut])
def list_public_courses(db: Session = Depends(get_db)):
    return db.query(Course).order_by(Course.name).all()


@router.get("/stats")
def public_stats(db: Session = Depends(get_db)):
    """Live numbers shown on the Home page. Hide-on-zero is left to the
    frontend so an empty install still gets a meaningful payload."""
    from datetime import datetime, timedelta

    now = datetime.utcnow()
    week_ago = now - timedelta(days=7)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    assigned = ClipProcessingStatus.assigned.value

    return {
        "clips_this_week": db.query(VideoClip).filter(
            VideoClip.created_at >= week_ago,
            VideoClip.processing_status == assigned,
        ).count(),
        "golfers_today": db.query(Participant).filter(
            Participant.created_at >= today_start,
        ).count(),
        "aces_pending": db.query(HoleInOneEvent).filter(
            HoleInOneEvent.status == HIOStatus.pending.value,
        ).count(),
        "courses_live": db.query(Course).count(),
        "total_clips_delivered": db.query(VideoClip).filter(
            VideoClip.processing_status == assigned,
        ).count(),
    }


@router.get("/stripe-config")
def stripe_config():
    """Expose the publishable key + flag the frontend uses to decide whether
    to mount the real Stripe Elements (Apple Pay / Google Pay / card / Link)
    or fall through to the mock-paid happy path."""
    return {
        "publishable_key": settings.stripe_publishable_key or None,
        "configured": bool(settings.stripe_publishable_key and settings.stripe_secret_key),
        "price_cents": settings.registration_price_cents,
    }


def _short_name(full_name: str | None) -> str:
    parts = (full_name or "").strip().split()
    if not parts:
        return "—"
    first = parts[0]
    if len(parts) == 1:
        return first
    return f"{first} {parts[-1][0].upper()}."


@router.get("/profile/{user_id}")
def public_profile(user_id: int, db: Session = Depends(get_db)):
    """Public-facing player profile. Aggregates stats across every round
    the user has registered (linked to their account)."""
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "player not found")

    assigned = ClipProcessingStatus.assigned.value

    # Round count + courses played
    rounds_q = (
        db.query(Participant, TeeTime, Course)
        .join(TeeTime, Participant.tee_time_id == TeeTime.id)
        .join(Course, Course.id == TeeTime.course_id)
        .filter(Participant.user_id == user.id)
        .order_by(TeeTime.starts_at.desc())
        .all()
    )
    total_rounds = len(rounds_q)
    courses_played = sorted({c.name for (_p, _tt, c) in rounds_q})

    # Aggregate per-clip stats
    p_ids = [p.id for (p, _tt, _c) in rounds_q]
    if p_ids:
        clip_q = (
            db.query(VideoClip, Course)
            .join(Participant, Participant.id == VideoClip.participant_id)
            .join(TeeTime, TeeTime.id == Participant.tee_time_id)
            .join(Course, Course.id == TeeTime.course_id)
            .filter(VideoClip.participant_id.in_(p_ids))
            .filter(VideoClip.processing_status == assigned)
            .all()
        )
    else:
        clip_q = []

    total_aces = sum(1 for (c, _) in clip_q if c.ball_in_cup)
    closest_ctp = min((c.distance_from_pin_feet for (c, _) in clip_q if c.distance_from_pin_feet is not None), default=None)

    # THE REEL: the golfer's ten closest, holed shots leading. Ranked in
    # services/highlights.py so the order can be tested without a
    # database, because "closest first" is the sort of thing that looks
    # right in a screenshot whichever way round it actually is.
    dedup = []
    for clip, course, tag in highlights.rank(clip_q):
        dedup.append({
            "clip_id": clip.id,
            "course": course.name,
            "hole": clip.hole_number,
            # What to PLAY, not what was uploaded: the tracer render is
            # the finished article and source_url is raw footage with no
            # line on it. The reel plays these back to back, so it should
            # play the same cut the golfer's gallery does.
            "source_url": clip.tracer_url or clip.source_url,
            "thumbnail_url": clip.thumbnail_url,
            "ball_in_cup": clip.ball_in_cup,
            "distance_from_pin_feet": clip.distance_from_pin_feet,
            "tag": tag,
        })

    # Rounds, newest first. NOT the five most recent: the profile
    # filters this list by course, and with five a golfer who plays one
    # club most weeks would pick their other course and be shown an
    # empty list while its chip sat right above saying they had played
    # there. rounds_q is already loaded for the stats above, so the
    # extra rows cost no query.
    per_round_clips = {}
    for clip, _course in clip_q:
        per_round_clips[clip.participant_id] = \
            per_round_clips.get(clip.participant_id, 0) + 1
    recent = [
        {
            "participant_id": p.id,
            "course": c.name,
            "tee_time": tt.starts_at,
            "gallery_token": p.gallery_token,
            "clips": per_round_clips.get(p.id, 0),
        }
        for (p, tt, c) in rounds_q[:60]
    ]

    return {
        "user_id": user.id,
        "display_name": user.name or user.email.split("@")[0],
        "joined_at": user.created_at,
        "stats": {
            "total_rounds": total_rounds,
            "total_aces": total_aces,
            "courses_played": courses_played,
            "closest_ctp_feet": closest_ctp,
        },
        "highlights": dedup,
        "recent_rounds": recent,
    }


@router.get("/contests")
def contests(db: Session = Depends(get_db)):
    """Two live contests:
        Daily   — Closest to the Pin (one per course)
        Monthly — the draw, which is a COUNT of entries rather than a board

    Most Rounds Played and Most Hole-in-Ones are gone. Both ranked people
    over a whole month or year, which meant a page that mostly showed a
    near-empty table and a prize nobody could see themselves winning.

    The Monthly Draw was removed on 2026-11-10: it awarded a prize by
    random selection among rounds purchased, which made it a chance
    promotion funded by consideration rather than a contest of skill.
    Every contest that remains is decided by the shot or by a vote.
    Time windows are UTC midnight boundaries.
    """
    from datetime import datetime, timedelta

    now = datetime.utcnow()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)

    assigned = ClipProcessingStatus.assigned.value

    # Daily — ONE Closest-to-Pin across every course.
    #
    # It used to be a contest per course, which on five courses was
    # five cards all reading "No entries yet" and a leaderboard nobody
    # could be top of. A single board is a real contest: the closest
    # shot anyone hit anywhere today, and a tenth place worth chasing.
    # The course moves from the card's title onto the row, because it
    # is now a property of the shot rather than of the board.
    ctp_rows = (
        db.query(
            Participant.name,
            Course.name,
            VideoClip.hole_number,
            VideoClip.distance_from_pin_feet,
        )
        .join(VideoClip, VideoClip.participant_id == Participant.id)
        .join(TeeTime, TeeTime.id == Participant.tee_time_id)
        .join(Course, Course.id == TeeTime.course_id)
        .filter(VideoClip.distance_from_pin_feet.isnot(None))
        .filter(VideoClip.processing_status == assigned)
        .filter(VideoClip.captured_at >= day_start)
        .filter(VideoClip.captured_at < day_end)
        .order_by(VideoClip.distance_from_pin_feet.asc())  # closest first
        .limit(10)
        .all()
    )
    daily_contests = [{
        "id": "daily_ctp",
        "title": "Closest to the Pin — every course",
        "icon": "flag",
        "prize": settings.ctp_prize_label or "a prize",
        "rows": [
            {
                "golfer": _short_name(name),
                "course": course_name,
                "hole": hole,
                "value": dist,
                "unit": "ft",
            }
            for (name, course_name, hole, dist) in ctp_rows
        ],
    }]

    # THE WALL. Not a contest: no timer, no prize, and it has never
    # been reset. That is the point of it next to a board that resets
    # at midnight.
    from ..services import aces as _aces
    _wall = _aces.all_time_board(db)

    return {
        "daily": {
            "ends_at": day_end.isoformat() + "Z",
            "contests": daily_contests,
        },
        "alltime": {
            "id": "alltime_aces",
            "title": "Most hole-in-ones",
            "icon": "dollar",
            "rows": [
                {
                    "golfer": _short_name(p["name"]),
                    "value": p["aces"],
                    "unit": "ace" if p["aces"] == 1 else "aces",
                }
                for p in _wall
            ],
        },
    }


def _week_start(now: datetime) -> datetime:
    """Monday 00:00 UTC of the week `now` falls in."""
    d = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return d - timedelta(days=d.weekday())


def _voter_key(user, viewer_id: str | None) -> str | None:
    """Who is voting. A signed-in user id when we have one, otherwise the
    browser's own id. Returns None when we have neither, which is the
    only case a vote is refused."""
    if user is not None:
        return f"u:{user.id}"
    vid = (viewer_id or "").strip()
    return f"v:{vid[:70]}" if vid else None


@router.get("/shot-of-week")
def shot_of_week(
    viewer_id: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(optional_user),
):
    """This week's shortlist, its vote counts, and what this voter picked.

    Returns an empty `nominees` list when we have not put anything up
    yet, which the page renders as "voting opens soon" rather than as an
    empty contest -- there is a difference between nobody voting and
    there being nothing to vote on, and only one of them is a problem.
    """
    from ..models import ShotOfWeekNominee, ShotOfWeekVote

    now = datetime.utcnow()
    ws = _week_start(now)
    week_end = ws + timedelta(days=7)

    nominees = (
        db.query(ShotOfWeekNominee)
        .filter(ShotOfWeekNominee.week_start == ws)
        .order_by(ShotOfWeekNominee.created_at.asc())
        .all()
    )

    counts = dict(
        db.query(ShotOfWeekVote.nominee_id, func.count(ShotOfWeekVote.id))
        .filter(ShotOfWeekVote.week_start == ws)
        .group_by(ShotOfWeekVote.nominee_id)
        .all()
    )

    key = _voter_key(user, viewer_id)
    mine = None
    if key:
        row = (
            db.query(ShotOfWeekVote)
            .filter(ShotOfWeekVote.week_start == ws, ShotOfWeekVote.voter_key == key)
            .first()
        )
        mine = row.nominee_id if row else None

    out = []
    for n in nominees:
        clip = db.get(VideoClip, n.clip_id)
        if not clip:
            continue
        participant = (
            db.get(Participant, clip.participant_id) if clip.participant_id else None
        )
        course = db.get(Course, clip.course_id) if clip.course_id else None
        out.append({
            "id": n.id,
            "clip_id": clip.id,
            "golfer": _short_name(participant.name) if participant else "A golfer",
            "course": course.name if course else None,
            "hole": clip.hole_number,
            "caption": n.caption,
            "source_url": clip.source_url,
            "thumbnail_url": clip.thumbnail_url,
            "ball_in_cup": clip.ball_in_cup,
            "votes": int(counts.get(n.id, 0)),
        })

    return {
        "week_start": ws.isoformat() + "Z",
        "ends_at": week_end.isoformat() + "Z",
        "prize": settings.shot_of_week_prize_label or "a prize",
        "open": bool(out),
        "nominees": out,
        "my_vote": mine,
        "total_votes": sum(counts.values()) if counts else 0,
    }


@router.post("/shot-of-week/{nominee_id}/vote")
def vote_shot_of_week(
    nominee_id: int,
    viewer_id: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(optional_user),
):
    """Cast (or move) this voter's vote for the week.

    One vote per voter per WEEK. Voting again moves the existing vote
    rather than being rejected -- changing your mind after watching the
    others is the whole point of showing five clips.
    """
    from ..models import ShotOfWeekNominee, ShotOfWeekVote

    now = datetime.utcnow()
    ws = _week_start(now)

    nominee = db.get(ShotOfWeekNominee, nominee_id)
    if not nominee or nominee.week_start != ws:
        raise HTTPException(404, "not up for a vote this week")

    key = _voter_key(user, viewer_id)
    if not key:
        raise HTTPException(400, "viewer_id required")

    existing = (
        db.query(ShotOfWeekVote)
        .filter(ShotOfWeekVote.week_start == ws, ShotOfWeekVote.voter_key == key)
        .first()
    )
    if existing:
        existing.nominee_id = nominee.id
    else:
        db.add(ShotOfWeekVote(
            nominee_id=nominee.id, week_start=ws, voter_key=key,
        ))
    db.commit()

    counts = dict(
        db.query(ShotOfWeekVote.nominee_id, func.count(ShotOfWeekVote.id))
        .filter(ShotOfWeekVote.week_start == ws)
        .group_by(ShotOfWeekVote.nominee_id)
        .all()
    )
    return {
        "ok": True,
        "my_vote": nominee.id,
        "votes": {str(k): int(v) for k, v in counts.items()},
    }


@router.get("/showcase")
def list_showcase(db: Session = Depends(get_db)):
    rows = db.query(Showcase).order_by(Showcase.position.asc()).all()
    return [
        {
            "position": s.position,
            "source_url": s.source_url,
            "thumbnail_url": s.thumbnail_url,
            "title": s.title,
            "caption": s.caption,
        }
        for s in rows
    ]


@router.get("/courses/{course_token}", response_model=PublicCourseOut)
def course_by_token(course_token: str, db: Session = Depends(get_db)):
    return _get_course_by_token(db, course_token)


@router.get("/courses/{course_token}/spotlight")
def course_spotlight(course_token: str, db: Session = Depends(get_db)):
    """What is worth seeing at this course: curated highlights, holed shots
    and today's closest-to-the-pin. Names are first name + last initial."""
    course = _get_course_by_token(db, course_token)
    assigned = ClipProcessingStatus.assigned.value

    def rows(*filters, order, limit):
        return (
            db.query(VideoClip, Participant.name)
            .outerjoin(Participant, Participant.id == VideoClip.participant_id)
            .filter(VideoClip.course_id == course.id, VideoClip.processing_status == assigned)
            .filter(*filters)
            .order_by(*order)
            .limit(limit)
            .all()
        )

    def shape(clip, name):
        return {
            "clip_id": clip.id,
            "golfer": _short_name(name) if name else "A golfer",
            "hole": clip.hole_number,
            "when": clip.captured_at,
            "video_url": clip.tracer_url or clip.source_url,
            "thumbnail_url": clip.thumbnail_url,
            "ball_in_cup": bool(clip.ball_in_cup),
            "distance_ft": clip.distance_from_pin_feet,
        }

    now = datetime.utcnow()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "highlights": [shape(c, n) for c, n in rows(
            VideoClip.is_highlight.is_(True), order=[VideoClip.captured_at.desc()], limit=8)],
        "aces": [shape(c, n) for c, n in rows(
            VideoClip.ball_in_cup.is_(True), order=[VideoClip.captured_at.desc()], limit=12)],
        "ctp_today": [shape(c, n) for c, n in rows(
            VideoClip.distance_from_pin_feet.isnot(None), VideoClip.captured_at >= day_start,
            order=[VideoClip.distance_from_pin_feet.asc()], limit=5)],
    }


@router.get("/courses/{course_token}/qr.png")
def course_qr_png(course_token: str, db: Session = Depends(get_db)):
    course = _get_course_by_token(db, course_token)
    url = f"{settings.app_base_url}/r/{course.qr_token}"
    png = generate_qr_png(url)
    filename = f"teevision-{course.name.replace(' ', '_')}.png"
    return Response(
        content=png,
        media_type="image/png",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


def _seats_taken(db: Session, tee_time_id: int) -> int:
    """How many of this tee time's places are really spoken for.

    Paid golfers, plus registrations still inside their payment window.

    COUNTING EVERY ROW WAS WRONG: a golfer who reached the card screen
    and walked off held a place against max_players for ever, and the
    tee time filled up with people who never paid. Counting only paid
    rows is wrong the other way -- it would let two people fill the last
    place while the first was still typing their card number.

    So the window is the same one the abandoned-registration sweeper
    uses: you hold your seat for exactly as long as your registration
    is allowed to live unpaid.
    """
    cutoff = datetime.utcnow() - timedelta(
        minutes=settings.abandoned_registration_minutes
    )
    return (
        db.query(Participant)
        .filter(
            Participant.tee_time_id == tee_time_id,
            or_(Participant.paid.is_(True), Participant.created_at >= cutoff),
        )
        .count()
    )


@router.get("/courses/{course_token}/tee-times", response_model=list[TeeTimeOut])
def available_tee_times(
    course_token: str,
    date: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    db: Session = Depends(get_db),
):
    course = _get_course_by_token(db, course_token)
    on_date = datetime.fromisoformat(date) if date else datetime.utcnow()
    tts = list_available_tee_times(db, course, on_date)
    db.commit()
    out: list[TeeTimeOut] = []
    for tt in tts:
        spots = _seats_taken(db, tt.id)
        out.append(
            TeeTimeOut(
                id=tt.id,
                starts_at=tt.starts_at,
                max_players=tt.max_players,
                spots_taken=spots,
            )
        )
    return out


@router.post("/register", response_model=RegistrationResult)
async def register(
    course_token: str = Form(...),
    # The golfer's own tee time, ISO 8601, sent by the form as UTC with a
    # trailing Z. `tee_time_id` is the older path -- a pick from a list of
    # tee times the course published -- kept because the mock tee sheet and
    # the admin still produce those rows.
    tee_time_at: str | None = Form(None),
    tee_time_id: int | None = Form(None),
    name: str = Form(...),
    mobile: str = Form(""),
    email: str = Form(""),
    selfie: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User | None = Depends(optional_user),
):
    # If logged in, default contact info to the user's account.
    if user:
        if not email.strip():
            email = user.email
        if not name.strip():
            name = user.name or user.email

    # EMAIL IS THE DELIVERY CHANNEL, so it is the one that is required.
    # This used to accept either, and a golfer who gave only a mobile
    # number received nothing at all -- not the confirmation, and not the
    # gallery link they had paid $20 for -- because SMS is unconfigured
    # and send_email(None, ...) returns silently. Nothing flagged it.
    # Mobile stays optional so the numbers are already on file the day
    # Twilio is switched on.
    if not email.strip():
        raise HTTPException(400, "email required")

    # Checked before anything is written. A deployment that has lost its
    # Stripe key used to register the golfer free and confirm them; it
    # now turns them away, and it does so here rather than after the
    # participant row is flushed and the selfie is on disk.
    if not payments_configured():
        raise HTTPException(503, "payments are not configured, so registration is closed")

    course = _get_course_by_token(db, course_token)
    if tee_time_at:
        try:
            tt = tee_times.tee_time_for(db, course, tee_time_at)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    elif tee_time_id is not None:
        tt = db.get(TeeTime, tee_time_id)
        if not tt or tt.course_id != course.id:
            raise HTTPException(400, "tee time does not belong to course")
    else:
        raise HTTPException(400, "a tee time is required")

    if not (selfie.content_type or "").startswith("image/"):
        raise HTTPException(400, "selfie must be an image")

    selfie_bytes = await selfie.read()
    if len(selfie_bytes) > 8 * 1024 * 1024:
        raise HTTPException(413, "selfie too large (max 8MB)")
    if not selfie_bytes:
        raise HTTPException(400, "empty selfie upload")

    spots_taken = _seats_taken(db, tt.id)
    if spots_taken >= tt.max_players:
        raise HTTPException(409, "this tee time is full")

    embedding = appearance.embed_image_bytes(selfie_bytes)

    # Auto-claim by email even without a token (case-insensitive)
    auto_user_id = user.id if user else None
    if not auto_user_id and email.strip():
        match = db.query(User).filter(User.email == email.strip().lower()).first()
        if match:
            auto_user_id = match.id

    participant = Participant(
        tee_time_id=tt.id,
        user_id=auto_user_id,
        name=name.strip(),
        mobile=mobile.strip() or None,
        email=email.strip() or None,
        group_size=1,
        appearance_embedding=embedding,
    )
    db.add(participant)
    db.flush()

    # Save selfie to disk now that we have the participant id
    ext = (selfie.filename or "").rsplit(".", 1)[-1].lower() if "." in (selfie.filename or "") else "jpg"
    if ext not in ("jpg", "jpeg", "png", "webp", "heic"):
        ext = "jpg"
    fname = f"{participant.id}-{secrets.token_hex(4)}.{ext}"
    fpath = SELFIE_DIR / fname
    fpath.write_bytes(selfie_bytes)
    participant.selfie_path = f"selfies/{fname}"

    # ONE GOLFER, ONE ENTRY. Registration used to let a lead sign up to
    # three playing partners and pay for all of them, which meant the
    # lead photographing strangers at the first tee and the price on the
    # button changing under them. Everyone signs themselves up now, so
    # the charge is always for one.
    intent = create_registration_payment_intent(
        participant.id,
        amount_cents=settings.registration_price_cents,
    )
    participant.stripe_payment_intent_id = intent.id
    participant.paid = intent.status == "succeeded"

    gallery_url = f"{settings.app_base_url}/g/{participant.gallery_token}"

    db.commit()

    if participant.paid:
        # Committed first, for the same reason as the Stripe webhook: a
        # mail or SMS failure must not roll back a registration that has
        # already been paid for.
        #
        # No invite_url: the lead's selfie is required by this endpoint
        # (`selfie: UploadFile = File(...)`), so by the time we are here
        # there is always a photo on file for them.
        try:
            notifications.notify_registration_confirmed(
                participant.name, participant.mobile, participant.email,
                gallery_url, course_name=course.name,
            )
        except Exception:  # noqa: BLE001
            log.exception(
                "registration %s is paid, but confirming it failed",
                participant.id,
            )

    return RegistrationResult(
        participant_id=participant.id,
        gallery_url=gallery_url,
        client_secret=intent.client_secret,
        paid=participant.paid,
    )


@router.get("/invite/{gallery_token}")
def invite_info(gallery_token: str, db: Session = Depends(get_db)):
    """Public details for an invited group member: course + tee time, plus
    whether they've already submitted their selfie."""
    p = db.query(Participant).filter(Participant.gallery_token == gallery_token).first()
    if not p:
        raise HTTPException(404, "invite not found")
    course = db.get(Course, p.tee_time.course_id) if p.tee_time else None
    return {
        "name": p.name,
        "mobile": p.mobile,
        "email": p.email,
        "tee_time": p.tee_time.starts_at if p.tee_time else None,
        "selfie_uploaded": bool(p.selfie_path),
        "course": {
            "name": course.name if course else "",
            "location": course.location if course else "",
            "qr_token": course.qr_token if course else None,
        },
    }


@router.post("/invite/{gallery_token}/selfie")
async def invite_selfie(
    gallery_token: str,
    selfie: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    p = db.query(Participant).filter(Participant.gallery_token == gallery_token).first()
    if not p:
        raise HTTPException(404, "invite not found")
    if not (selfie.content_type or "").startswith("image/"):
        raise HTTPException(400, "selfie must be an image")
    data = await selfie.read()
    if not data:
        raise HTTPException(400, "empty selfie")
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "selfie too large (max 8MB)")

    p.appearance_embedding = appearance.embed_image_bytes(data)

    ext = (selfie.filename or "").rsplit(".", 1)[-1].lower() if "." in (selfie.filename or "") else "jpg"
    if ext not in ("jpg", "jpeg", "png", "webp", "heic"):
        ext = "jpg"
    fname = f"{p.id}-{secrets.token_hex(4)}.{ext}"
    fpath = SELFIE_DIR / fname
    fpath.write_bytes(data)
    p.selfie_path = f"selfies/{fname}"
    db.commit()

    return {"ok": True, "gallery_url": f"{settings.app_base_url}/g/{p.gallery_token}"}
