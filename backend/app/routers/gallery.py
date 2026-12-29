from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import (ClipProcessingStatus, Course, Participant, TeeTime,
                      VideoClip)
from ..schemas import ClipOut, GalleryOut, IssueFlag, ParticipantOut
from ..services import clip_picker, storage, swing_review

CLIPS_DIR = Path(__file__).resolve().parents[2] / settings.upload_dir / "clips"

router = APIRouter(prefix="/api/gallery", tags=["gallery"])


def _get_participant(db: Session, token: str) -> Participant:
    p = db.query(Participant).filter(Participant.gallery_token == token).first()
    if not p:
        raise HTTPException(404, "gallery not found")
    # PAYING IS WHAT MAKES YOU A GOLFER. The gallery token is handed out
    # at registration, BEFORE the card is charged, so without this a
    # golfer could register, abandon the payment and still open the
    # gallery and claim their shots -- a free round for anyone who
    # noticed. 402 rather than 404: the gallery is real, and it opens the
    # moment the payment lands.
    if not p.paid:
        raise HTTPException(402, "this registration has not been paid for yet")
    return p


@router.get("/{gallery_token}", response_model=GalleryOut)
def get_gallery(gallery_token: str, db: Session = Depends(get_db)):
    participant = _get_participant(db, gallery_token)
    course = db.get(Course, participant.tee_time.course_id)
    clips = (
        db.query(VideoClip)
        .filter(
            VideoClip.participant_id == participant.id,
            VideoClip.processing_status == ClipProcessingStatus.assigned.value,
        )
        .order_by(VideoClip.hole_number.asc(), VideoClip.captured_at.asc())
        .all()
    )
    return GalleryOut(
        participant=ParticipantOut.model_validate(participant),
        course_name=course.name if course else "",
        livestream_url=course.livestream_url if course else None,
        hole_yardages=(course.hole_yardages or {}) if course else {},
        clips=[ClipOut.model_validate(c) for c in clips],
    )


@router.post("/{gallery_token}/clips/{clip_id}/flag", response_model=ClipOut)
def flag_clip(gallery_token: str, clip_id: int, payload: IssueFlag, db: Session = Depends(get_db)):
    participant = _get_participant(db, gallery_token)
    clip = db.get(VideoClip, clip_id)
    if not clip or clip.participant_id != participant.id:
        raise HTTPException(404, "clip not found for this gallery")
    clip.processing_status = ClipProcessingStatus.flagged.value
    clip.issue_note = f"[golfer flag] {payload.note.strip()}"
    db.commit()
    db.refresh(clip)
    return ClipOut.model_validate(clip)


# ---------------------------------------------------------------------------
# Picking your own shots
# ---------------------------------------------------------------------------
# Nothing assigns a swing to a person automatically, so the golfer does
# it. See services/clip_picker.py for why the candidate list is cut on
# the gaps between groups rather than by a window around the tee time.


def _candidate_json(clip: VideoClip) -> dict:
    return {
        "id": clip.id,
        "hole_number": clip.hole_number,
        "captured_at": clip.captured_at.isoformat() if clip.captured_at else None,
        "preview_url": clip_picker.preview_url(clip),
        "thumbnail_url": clip.thumbnail_url,
        "vertical": bool(clip.vertical_url),
        "distance_from_pin_feet": clip.distance_from_pin_feet,
    }


@router.get("/{gallery_token}/candidates")
def list_candidates(gallery_token: str, offset: int = 0,
                    db: Session = Depends(get_db)):
    """The group of shots this golfer most likely played in.

    `offset` steps through the ranking when the first group is not
    theirs -- the pace-of-play problem solved by a tap instead of by a
    better guess at when they reached the hole.
    """
    participant = _get_participant(db, gallery_token)
    found = clip_picker.candidates(db, participant, offset=offset)
    return {
        "clips": [_candidate_json(c) for c in found["clips"]],
        "group_index": found["group_index"],
        "group_count": found["group_count"],
        "has_more": found["has_more"],
        "total_unclaimed": found["total_unclaimed"],
    }


@router.post("/{gallery_token}/claim")
def claim_clips(gallery_token: str, payload: dict = Body(...),
                db: Session = Depends(get_db)):
    """Take these shots as mine.

    ONLY UNCLAIMED CLIPS, re-checked here rather than trusted from the
    list the browser was holding. Two golfers in the same group can have
    the same clip on screen at once, and the second tap must lose
    cleanly instead of moving the clip out of the first one's gallery.
    """
    participant = _get_participant(db, gallery_token)
    ids = payload.get("clip_ids") or []
    try:
        ids = [int(i) for i in ids][:20]
    except (TypeError, ValueError):
        raise HTTPException(400, "clip_ids must be numbers")
    if not ids:
        raise HTTPException(400, "no clips given")

    return clip_picker.claim(db, participant, ids)


@router.post("/{gallery_token}/unclaim")
def unclaim_clip(gallery_token: str, payload: dict = Body(...),
                 db: Session = Depends(get_db)):
    """Not me after all -- put it back for whoever did hit it.

    Worth having: a wrong tap that cannot be undone is a clip nobody can
    ever claim, and the golfer who did hit it has no way to ask for it.
    """
    participant = _get_participant(db, gallery_token)
    try:
        clip_id = int(payload.get("clip_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "clip_id must be a number")
    if not clip_picker.unclaim(db, participant, clip_id):
        raise HTTPException(404, "clip not found in this gallery")
    return {"unclaimed": clip_id}


# ── SWING ANALYSIS FOR THE ROUND ───────────────────────────────────

# How many swings one analysis will read. A round is four par 3s, but
# a golfer can claim several clips on one hole, and every extra swing
# is images on a paid call for a flatter and flatter return.
MAX_SWINGS = 6


# How many earlier rounds to put in front of the model. Three is
# enough to see a trend and cheap in tokens; more and the prompt starts
# competing with the frames for attention.
HISTORY_ROUNDS = 3


def _history_for(db: Session, participant: Participant) -> list:
    """This golfer's earlier analysed rounds, newest first.

    Matched on user_id, so it only follows a signed-in golfer. A
    walk-up with no account gets a first-time analysis every time,
    which is correct -- we have no way to know it is the same person.
    """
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
        })
    return out


@router.post("/{gallery_token}/swing-review")
def gallery_swing_review(
    gallery_token: str, force: int = 0, db: Session = Depends(get_db),
):
    """One written analysis of the golfer's swing across the round.

    Generated on the first request and kept on the participant, so a
    round costs one vision call however many times the gallery is
    opened. `force=1` regenerates.
    """
    participant = _get_participant(db, gallery_token)
    if participant.swing_review and not force:
        return participant.swing_review

    ok, why = swing_review.available()
    if not ok:
        raise HTTPException(503, f"swing analysis unavailable: {why}")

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
        raise HTTPException(400, "no clips in this round yet")

    swings = []
    for c in clips[:MAX_SWINGS]:
        # tee_clip_url first: it is the tee segment alone, with no cut
        # to the green for the analyser to work around.
        url = c.tee_clip_url or c.tracer_url or c.source_url
        if not url:
            continue
        name = url.split("?")[0].rsplit("/", 1)[-1]
        if not storage.ensure_local(CLIPS_DIR, name):
            continue
        swings.append({"clip_id": c.id, "hole": c.hole_number,
                       "path": CLIPS_DIR / name})
    if not swings:
        raise HTTPException(404, "none of this round's clip files could be found")

    course = db.get(Course, participant.tee_time.course_id)
    out = swing_review.analyse_round(
        swings, course=(course.name if course else None),
        history=_history_for(db, participant))
    if out.get("ok"):
        participant.swing_review = out
        db.commit()
    return out
