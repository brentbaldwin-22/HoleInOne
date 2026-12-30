"""User accounts: signup, login, /me dashboard with round history."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..deps import current_user, require_admin
from ..models import (
    ClipProcessingStatus,
    Course,
    Participant,
    TeeTime,
    User,
    VideoClip,
)
from ..services.auth import (
    decode_reset_token,
    hash_password,
    issue_reset_token,
    _pw_stamp,
    issue_token,
    last_registration,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SignupBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    name: str | None = None


class LoginBody(BaseModel):
    email: EmailStr
    password: str


class LastRegistration(BaseModel):
    """What this golfer typed the last time they signed up."""
    name: str | None = None
    mobile: str | None = None
    email: str | None = None


class UserOut(BaseModel):
    id: int
    email: EmailStr
    name: str | None = None
    # Only /me fills this in; signup and login have no round to look back
    # on, and a golfer who has never registered has none either.
    last_registration: LastRegistration | None = None

    class Config:
        from_attributes = True


class TokenResponse(BaseModel):
    token: str
    user: UserOut


def _claim_existing_participants(db: Session, user: User) -> int:
    """Link any historic Participants (registered with this email) to user."""
    rows = (
        db.query(Participant)
        .filter(Participant.email == user.email, Participant.user_id.is_(None))
        .all()
    )
    for p in rows:
        p.user_id = user.id
    if rows:
        db.commit()
    return len(rows)


@router.post("/signup", response_model=TokenResponse)
def signup(payload: SignupBody, db: Session = Depends(get_db)):
    email = payload.email.lower().strip()
    existing = db.query(User).filter(User.email == email).first()
    if existing:
        raise HTTPException(409, "email already registered — try logging in")
    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        name=(payload.name or "").strip() or None,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    _claim_existing_participants(db, user)
    return TokenResponse(token=issue_token(user.id), user=UserOut.model_validate(user))


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginBody, db: Session = Depends(get_db)):
    email = payload.email.lower().strip()
    user = db.query(User).filter(User.email == email).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(401, "wrong email or password")
    _claim_existing_participants(db, user)
    return TokenResponse(token=issue_token(user.id), user=UserOut.model_validate(user))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """The account, plus what they last typed on a registration form.

    The details ride on /me rather than sitting behind their own endpoint
    because every page that cares already has the user: one request, and
    a form that is filled in by the time it is looked at.
    """
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "last_registration": last_registration(db, user.id),
    }


class ForgotBody(BaseModel):
    email: EmailStr


@router.post("/forgot")
def forgot_password(payload: ForgotBody, db: Session = Depends(get_db)):
    """Email a one-hour reset link. The answer is the same whether or not
    the address has an account, so this can't be used to find out who does."""
    from ..services.notifications import send_email

    user = db.query(User).filter(func.lower(User.email) == payload.email.lower()).first()
    if user:
        link = f"{settings.app_base_url}/reset-password?token={issue_reset_token(user)}"
        try:
            send_email(
                user.email,
                "Reset your TeeVision password",
                f"Hi {user.name or 'there'},\n\n"
                "Someone asked to reset the password on your TeeVision account. "
                "Use this link within the hour to choose a new one:\n\n"
                f"{link}\n\n"
                "If that wasn't you, ignore this email and your password stays as it is.",
            )
        except Exception:  # noqa: BLE001 - never reveal delivery trouble to the caller
            import logging
            logging.getLogger(__name__).exception("password reset email failed")
    return {"ok": True}


class ResetBody(BaseModel):
    token: str
    password: str = Field(min_length=8, max_length=200)


@router.post("/reset")
def reset_password(payload: ResetBody, db: Session = Depends(get_db)):
    bad = HTTPException(400, "This reset link has expired or was already used. Ask for a new one.")
    decoded = decode_reset_token(payload.token)
    if not decoded:
        raise bad
    user_id, stamp = decoded
    user = db.get(User, user_id)
    if not user or _pw_stamp(user.password_hash) != stamp:
        raise bad
    user.password_hash = hash_password(payload.password)
    db.commit()
    return {"token": issue_token(user.id),
            "user": {"id": user.id, "email": user.email, "name": user.name}}


class ProfileBody(BaseModel):
    name: str | None = Field(default=None, max_length=200)


@router.patch("/me")
def update_me(payload: ProfileBody, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    """Change the name shown on the account. Email is the sign-in and is
    not editable here."""
    user.name = (payload.name or "").strip() or None
    db.commit()
    return {"id": user.id, "email": user.email, "name": user.name}


class PasswordBody(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=200)


@router.post("/me/password")
def change_password(payload: PasswordBody, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(400, "Your current password isn't right.")
    user.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"ok": True}


@router.get("/me/buddies")
def my_buddies(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """People who were booked into the same tee time as this golfer.

    First name and last initial only, and nothing to contact them with: it
    is a memory of who you played with, not a directory.
    """
    mine = (
        db.query(Participant, TeeTime, Course)
        .join(TeeTime, Participant.tee_time_id == TeeTime.id)
        .join(Course, TeeTime.course_id == Course.id)
        .filter(Participant.user_id == user.id)
        .all()
    )
    by_tt = {tt.id: (tt, c) for (_p, tt, c) in mine}
    if not by_tt:
        return []
    others = (
        db.query(Participant)
        .filter(Participant.tee_time_id.in_(list(by_tt)))
        .filter((Participant.user_id.is_(None)) | (Participant.user_id != user.id))
        .all()
    )
    buddies: dict[str, dict] = {}
    for o in others:
        tt, c = by_tt[o.tee_time_id]
        key = f"u{o.user_id}" if o.user_id else f"n{(o.name or '').strip().lower()}"
        parts = (o.name or "Golfer").split()
        shown = parts[0] + (f" {parts[-1][0]}." if len(parts) > 1 else "")
        b = buddies.setdefault(key, {
            "name": shown, "user_id": o.user_id, "times": 0,
            "courses": set(), "last_played": tt.starts_at,
        })
        b["times"] += 1
        b["courses"].add(c.name)
        if tt.starts_at > b["last_played"]:
            b["last_played"] = tt.starts_at
    out = [{**b, "courses": sorted(b["courses"])} for b in buddies.values()]
    out.sort(key=lambda b: (-b["times"], b["name"]))
    return out


def _my_clip_rows(db: Session, user: User):
    return (
        db.query(VideoClip, Participant, TeeTime, Course)
        .join(Participant, VideoClip.participant_id == Participant.id)
        .join(TeeTime, Participant.tee_time_id == TeeTime.id)
        .join(Course, TeeTime.course_id == Course.id)
        .filter(Participant.user_id == user.id)
        .filter(VideoClip.processing_status == ClipProcessingStatus.assigned.value)
        .order_by(VideoClip.captured_at.desc())
        .all()
    )


@router.get("/me/swings")
def my_swings(user: User = Depends(current_user), db: Session = Depends(get_db)):
    from ..services import swing_review as swing_review_mod
    """Every swing of this golfer's, newest first, with its saved analysis
    (null until they ask for one)."""
    out = []
    for c, _p, tt, course in _my_clip_rows(db, user):
        review = c.swing_review if (c.swing_review or {}).get("ok") else None
        out.append({
            "id": c.id,
            "hole": c.hole_number,
            "captured_at": c.captured_at,
            "tee_time": tt.starts_at,
            "course": course.name,
            "video_url": c.tracer_url or c.source_url,
            "thumbnail_url": c.thumbnail_url,
            "can_analyse": bool(c.tee_clip_url or c.tracer_url or c.source_url),
            "analysis": review,
            "redo": swing_review_mod.can_redo(review),
        })
    return out


def _swing_inputs(db: Session, user: User, clip_id: int):
    """(clip, course name, local video path, history) for one of this
    golfer's swings, or an HTTPException saying why not."""
    from ..services import storage, swing_review
    from .admin import CLIPS_DIR

    rows = _my_clip_rows(db, user)
    mine = next(((c, course) for c, _p, _tt, course in rows if c.id == clip_id), None)
    if not mine:
        raise HTTPException(404, "swing not found")
    clip, course = mine
    ok, _why = swing_review.available()
    if not ok:
        raise HTTPException(503, "Swing analysis isn't available right now. Try again later.")
    src_url = clip.tee_clip_url or clip.tracer_url or clip.source_url
    if not src_url:
        raise HTTPException(400, "This swing has no video to analyse.")
    name = src_url.split("?")[0].rsplit("/", 1)[-1]
    if not storage.ensure_local(CLIPS_DIR, name):
        raise HTTPException(404, "The video file for this swing could not be found.")

    history = []
    for c, _p, _t2, course2 in sorted(rows, key=lambda r: r[0].captured_at):
        rv = c.swing_review
        if (c.id == clip.id or not (rv or {}).get("ok")
                or (rv.get("reader") or 1) < swing_review.READER_VERSION
                or c.captured_at >= clip.captured_at):
            continue
        history.append({
            "when": c.captured_at.strftime("%b %d"), "course": course2.name,
            "hole": c.hole_number, "tempo": rv.get("tempo"), "finish": rv.get("finish"),
            "shape": rv.get("shape"), "costing": rv.get("costing"), "improve": rv.get("improve"),
        })
    return clip, course.name, CLIPS_DIR / name, history


def _save_stills(clip_id: int, stills: list) -> list:
    """Write the key frames beside the clips (and to the bucket) and
    return [{label, t, url}] for the analysis to carry."""
    import time as _time
    from ..services import storage
    from .admin import CLIPS_DIR

    stamp = int(_time.time())
    out = []
    for label, t, jpeg in stills:
        name = f"swingstill-{clip_id}-{stamp}-{label}.jpg"
        path = CLIPS_DIR / name
        path.write_bytes(jpeg)
        storage.upload(name, path)
        out.append({"label": label, "t": round(float(t), 2), "url": f"/uploads/clips/{name}"})
    return out


@router.post("/me/swings/{clip_id}/analysis")
def analyse_my_swing(clip_id: int, force: int = 0, user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    """Analyse one of the golfer's swings, and keep it.

    Saved on the clip, so it is read back, never regenerated: one vision
    call per swing, and the words a golfer was told stay the words they
    were told. Written with their EARLIER analysed swings in view so it
    can say what improved and what got worse.
    """
    from ..services import swing_review

    mine = next((c for c, *_ in _my_clip_rows(db, user) if c.id == clip_id), None)
    if not mine:
        raise HTTPException(404, "swing not found")
    saved = mine.swing_review or {}
    # Saved analyses are kept. The one exception: ones made before the
    # reader could tell the golfer from a bystander, which may be of the
    # wrong person and can be redone on request.
    stale = swing_review.can_redo(saved)
    if saved.get("ok") and not (force and stale):
        return mine.swing_review

    clip, course_name, path, history = _swing_inputs(db, user, clip_id)
    out = swing_review.analyse_swing(path, hole=clip.hole_number, course=course_name, history=history)
    if not out.get("ok"):
        raise HTTPException(422, out.get("error") or "Couldn't read this swing.")
    out["stills"] = _save_stills(clip.id, out.pop("_stills", []))
    clip.swing_review = out
    db.commit()
    return out


@router.post("/me/swings/{clip_id}/compare-models")
def compare_swing_models(clip_id: int, models: str = "", user: User = Depends(current_user),
                         _admin: None = Depends(require_admin), db: Session = Depends(get_db)):
    """TEMPORARY: run one swing through several models for comparison.
    Admin-only (costs money), and nothing is saved."""
    from ..services import swing_review

    clip, course_name, path, history = _swing_inputs(db, user, clip_id)
    ms = [m.strip() for m in models.split(",") if m.strip()] or [swing_review.MODEL, "claude-sonnet-5-6"]
    out = swing_review.compare_models(path, clip.hole_number, course_name, history, ms[:3])
    if out.get("ok"):
        out["stills"] = _save_stills(clip.id, out.pop("_stills", []))
    return out


@router.get("/me/rounds")
def my_rounds(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Each Participant row is one round. Returns oldest-first by tee time
    grouped under each course."""
    rows = (
        db.query(Participant, TeeTime, Course)
        .join(TeeTime, Participant.tee_time_id == TeeTime.id)
        .join(Course, TeeTime.course_id == Course.id)
        .filter(Participant.user_id == user.id)
        .order_by(TeeTime.starts_at.desc())
        .all()
    )

    # Pre-fetch clip counts per participant in one query
    p_ids = [p.id for (p, _tt, _c) in rows]
    counts: dict[int, dict] = {pid: {"total": 0, "assigned": 0} for pid in p_ids}
    if p_ids:
        for pid, status_, n in (
            db.query(VideoClip.participant_id, VideoClip.processing_status, func.count(VideoClip.id))
            .filter(VideoClip.participant_id.in_(p_ids))
            .group_by(VideoClip.participant_id, VideoClip.processing_status)
            .all()
        ):
            counts[pid]["total"] += n
            if status_ == ClipProcessingStatus.assigned.value:
                counts[pid]["assigned"] += n

    # Group by course
    by_course: dict[int, dict] = {}
    for p, tt, course in rows:
        bucket = by_course.setdefault(
            course.id,
            {
                "course": {"id": course.id, "name": course.name, "location": course.location},
                "rounds": [],
            },
        )
        bucket["rounds"].append({
            "participant_id": p.id,
            "gallery_token": p.gallery_token,
            "gallery_url": f"{settings.app_base_url}/g/{p.gallery_token}",
            "tee_time": tt.starts_at,
            "paid": p.paid,
            "summary_sent_at": p.summary_sent_at,
            "clips": counts.get(p.id, {"total": 0, "assigned": 0}),
            "selfie_url": f"/uploads/{p.selfie_path}" if p.selfie_path else None,
        })
    return list(by_course.values())


@router.get("/me/rounds/{participant_id}/clips")
def my_round_clips(
    participant_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    p = db.get(Participant, participant_id)
    if not p or p.user_id != user.id:
        raise HTTPException(404, "round not found")
    course = db.get(Course, p.tee_time.course_id) if p.tee_time else None
    clips = (
        db.query(VideoClip)
        .filter(
            VideoClip.participant_id == p.id,
            VideoClip.processing_status == ClipProcessingStatus.assigned.value,
        )
        .order_by(VideoClip.hole_number.asc(), VideoClip.captured_at.asc())
        .all()
    )
    return {
        "course": {
            "name": course.name if course else "",
            "hole_yardages": (course.hole_yardages or {}) if course else {},
        },
        "participant": {"id": p.id, "name": p.name},
        "clips": [
            {
                "id": c.id,
                "hole_number": c.hole_number,
                "camera_type": c.camera_type,
                "captured_at": c.captured_at,
                "source_url": c.source_url,
                "tracer_url": c.tracer_url,
                "thumbnail_url": c.thumbnail_url,
                "ball_in_cup": c.ball_in_cup,
            }
            for c in clips
        ],
    }
