from __future__ import annotations

import secrets
from datetime import datetime
from enum import Enum
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def _token(prefix: str = "", nbytes: int = 16) -> str:
    return f"{prefix}{secrets.token_urlsafe(nbytes)}"


class ClipProcessingStatus(str, Enum):
    received = "received"
    processed = "processed"
    assigned = "assigned"
    unassigned = "unassigned"
    flagged = "flagged"


class CameraType(str, Enum):
    tee = "tee"
    wide_green = "wide_green"
    hole = "hole"


class HIOStatus(str, Enum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    needs_more = "needs_more"


def utcnow() -> datetime:
    return datetime.utcnow()


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Course(Base):
    __tablename__ = "courses"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    location: Mapped[str] = mapped_column(String(200), default="")
    par3_holes: Mapped[list] = mapped_column(JSON, default=list)  # e.g. [3, 7, 12, 16]
    hole_yardages: Mapped[dict] = mapped_column(JSON, default=dict)  # {"3": 173, "7": 165}
    minutes_per_hole: Mapped[int] = mapped_column(Integer, default=14)
    qr_token: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: _token("c_"))
    tee_sheet_provider: Mapped[str] = mapped_column(String(40), default="mock")  # foreup|lightspeed|mock
    tee_sheet_config: Mapped[dict] = mapped_column(JSON, default=dict)
    livestream_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    operator_password_hash: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # Tee-box region of interest for ball detection: {"x","y","w","h"} as
    # fractions (0–1) of the tee frame. When set, the ball-departure
    # detector only looks inside this box, killing false positives (shoes,
    # glints) elsewhere. The camera is fixed per course, so it's drawn once.
    ball_roi: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # The ball search area PER HOLE and PER DAY — what ball_roi above
    # should have been.
    #
    #   {"3": {"2026-08-12": {"x","y","w","h", "set_at": iso}}}
    #
    # Fractions of the frame, same units as ball_roi. Two things are
    # wrong with one box per course: a course has several par-3s and
    # they do not share a picture, and the tee markers MOVE — a box
    # drawn on Tuesday is looking at bare grass on Wednesday. So it is
    # keyed by hole and by the day of the video it was drawn on, set
    # once each morning per hole and then read for free by every clip
    # of that hole that day.
    #
    # The day comes from the upload's own capture time, not from
    # "today", so re-running last week's clip uses the box that was
    # right last week. Days older than ~30 are pruned on write; this is
    # an operating record, not a history.
    tee_boxes: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # How big a golf ball IS, in this hole's camera, as a fraction of
    # frame height:
    #
    #   {"3": {"r_frac": 0.0031, "measured_px": 3.4, "frame_h": 1080,
    #          "set_at": iso}}
    #
    # PER HOLE, NOT PER DAY, and never per clip: the ball moves — every
    # golfer tees it up somewhere else in the hitting area — but its
    # apparent SIZE is fixed by camera geometry, which does not change
    # when the tee markers do. So this is calibrated once per hole and
    # then holds, while tee_boxes above is redrawn each morning.
    #
    # Stored as a fraction of frame height rather than pixels so the
    # number survives a camera that starts shooting at another
    # resolution.
    ball_sizes: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # The green camera's view mapped onto the tee camera's, PER HOLE:
    #
    #   {"1": {"points": [{"green": [x,y], "tee": [x,y]}, ...],   # >=4
    #          "homography": [[..],[..],[..]],   # normalised green -> tee
    #          "green_size": [w,h], "tee_size": [w,h],
    #          "rms_px": float | null, "n_points": int,
    #          "source_upload_id": int | null, "calibrated_at": iso}}
    #
    # A landing marked on the green camera becomes a pixel in the tee
    # camera's frame, which is where the tracer has to finish. Fitted
    # straight between the two views rather than through world feet: the
    # only job is aiming, so the operator clicks the same four ground
    # features in both pictures and never needs a tape measure.
    #
    # KEYED BY HOLE, ON THE COURSE. It describes two viewpoints of one
    # hole, and it has to be reachable from every upload -- including
    # hand-uploaded files, which carry no camera event and so cannot be
    # traced back to a camera row at all.
    #
    # Held in NORMALISED coordinates so a source at a different
    # resolution -- a re-encoded cut, a camera swapped to 1080p -- still
    # maps correctly instead of silently landing a fraction off.
    #
    # Null until calibrated, and a null means the tracer stops where the
    # ball was last seen rather than being aimed at a guess.
    view_maps: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    # PER-HOLE DETECTOR GATE TUNING, keyed exactly like view_maps
    # above (cam:T-G / hole:N / upload:N) because it is tuned for the
    # same thing the map is fitted for: one pair of viewpoints on one
    # hole. NULL, or a key with no entry, means the hole runs on the
    # module defaults -- which is where every hole starts and where
    # most of them will stay. Only values that DIFFER from the
    # defaults are stored, so raising a default later lifts every
    # untuned hole with it instead of leaving them pinned to a copy.
    gate_tuning: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    tee_times: Mapped[list[TeeTime]] = relationship(back_populates="course", cascade="all, delete-orphan")

    @property
    def operator_password_set(self) -> bool:
        return bool(self.operator_password_hash)


class TeeTime(Base):
    __tablename__ = "tee_times"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"))
    starts_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    max_players: Mapped[int] = mapped_column(Integer, default=4)
    external_id: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    course: Mapped[Course] = relationship(back_populates="tee_times")
    participants: Mapped[list[Participant]] = relationship(back_populates="tee_time", cascade="all, delete-orphan")


class Participant(Base):
    __tablename__ = "participants"

    id: Mapped[int] = mapped_column(primary_key=True)
    tee_time_id: Mapped[int] = mapped_column(ForeignKey("tee_times.id"))
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    mobile: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # Legacy field. We now match by appearance, not declared hitting order.
    playing_order: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    group_size: Mapped[int] = mapped_column(Integer, default=4)
    # Path under backend/uploads/ for the registration selfie.
    selfie_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    # Appearance embedding (CLIP/ReID-style). Stub mode stores a hash-derived
    # vector; real mode populated by services/appearance.py.
    appearance_embedding: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    stripe_payment_intent_id: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    refunded_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    gallery_token: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: _token("g_", 20))
    gallery_ready_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    summary_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # The thank-you / review email. `due_at` is stamped when the gallery
    # goes out and the sweeper sends once the clock passes it; `sent_at`
    # is the idempotency guard, so a restart mid-window cannot double-send
    # and a manual send from the admin closes the automatic one out.
    thanks_due_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    thanks_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # ONE analysis for the whole round, not one per clip. What is worth
    # telling a golfer is what repeated across their par 3s, and that
    # cannot be seen from any single swing. Generated on first open of
    # the gallery and kept, so it costs one vision call per round.
    # Shape is services/swing_review.analyse_round's return.
    swing_review: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # When the review should be built, so it is waiting rather than made
    # while the golfer watches a spinner. Pushed back by every new clip,
    # so it lands after the LAST one: stamped once on the first clip it
    # would analyse a single swing and cache that for the round.
    swing_review_due_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    tee_time: Mapped[TeeTime] = relationship(back_populates="participants")
    clips: Mapped[list[VideoClip]] = relationship(back_populates="participant")


class VideoClip(Base):
    __tablename__ = "video_clips"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"))
    participant_id: Mapped[Optional[int]] = mapped_column(ForeignKey("participants.id"), nullable=True)
    # Set when this clip was cut from a LongVideoUpload by the production
    # pipeline. Lets the /admin/production page surface the produced
    # output next to the raw tee/green source thumbnails. NULL for
    # clips uploaded individually via /clips/upload.
    long_upload_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("long_video_uploads.id"), nullable=True, index=True,
    )
    hole_number: Mapped[int] = mapped_column(Integer)
    camera_type: Mapped[str] = mapped_column(String(20), default=CameraType.tee.value)
    captured_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    source_url: Mapped[str] = mapped_column(Text)  # Shot Tracer processed clip URL
    thumbnail_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    carry_yards: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    apex_feet: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    ball_speed_mph: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    distance_from_pin_feet: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    processing_status: Mapped[str] = mapped_column(String(20), default=ClipProcessingStatus.received.value)
    ball_in_cup: Mapped[bool] = mapped_column(Boolean, default=False)
    issue_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Rendered-with-tracer version of source_url. Populated by the tracer job
    # once the spike pipeline ships; until then the broadcast falls back to
    # source_url so the channel works without the tracer.
    tracer_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Raw tee-side cut without overlays or composite concatenation. Set when
    # the dual-cam composite pipeline runs so the AI-analysis page can target
    # a single-camera player-visible clip even though source_url points at the
    # composite. Null for single-cam clips (source_url is already the raw cut).
    tee_clip_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # 9:16 vertical variant of the produced clip (blur-padded, nothing
    # cropped) for social / phone. Generated at produce time; older clips
    # get one on demand via POST /admin/clips/{id}/vertical.
    vertical_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Marks a clip as eligible to play during dead time on the broadcast
    # channel ("highlights"). Auto-set for aces and CTP winners; operators
    # can toggle via the admin UI.
    is_highlight: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    highlight_tag: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    # Per-clip record of what the AI tracer produced and which prior
    # operator-verified examples were used as few-shot reference. Used
    # to measure whether the example bank actually improves picks (and
    # to debug specific runs). Schema:
    #   {
    #     "examples": {"address": [{lvu_id, hole}], "impact": [...], ...},
    #     "ai_picks": {"address_frame": N, "impact_frame": N, "handedness": "right", ...},
    #     "model": str, "ts": iso8601
    #   }
    tracer_diagnostics: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    # The written swing analysis, generated on demand from the tee
    # footage and cached here. Stored rather than produced on page
    # load because every read is a vision call we pay for and the
    # answer never changes once the clip is final. Shape is whatever
    # services/swing_review.analyse returns:
    #   {ok, summary, good[], costing[], improve[], tempo{}, model}
    #
    # NOT the same thing as CameraEvent.swing_analysis, which is the
    # rig's keep-or-discard verdict on the raw event.
    swing_review: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # ── WHERE THIS CLIP IS IN THE PRODUCTION FLOW ───────────────────
    #
    # A COLUMN, NOT AN INFERENCE. "Produced" has been read off
    # `last_n_succeeded`, `processing_status` and whether clip rows
    # exist, and a state you have to deduce is one that will
    # eventually be deduced wrongly — this session has already found
    # three bugs of exactly that shape, flags set by the act of saving
    # rather than by anyone deciding anything.
    #
    #   draft  produced automatically, nobody has looked
    #   final  an administrator looked and accepted it
    #
    # BROADCAST IS NOT A STAGE, deliberately. A clip can be broadcast
    # from draft or from final, so making it a third stage would mean
    # "final" stopped meaning "a person approved this" and started
    # meaning "approved or went out", and neither question could then
    # be answered. It is an independent fact with its own timestamp.
    # NULLABLE, AND NULL MEANS DRAFT. Every clip produced before this
    # column existed gets NULL from the in-place ALTER, which adds no
    # default and no NOT NULL — so declaring it non-null here would
    # make a freshly created database disagree with every migrated
    # one about its own schema. Readers treat NULL as draft, which is
    # what those clips are: produced automatically, nobody has looked.
    stage: Mapped[Optional[str]] = mapped_column(
        String(16), default="draft", nullable=True, index=True)
    # ── PRODUCED BY THE PRODUCTION FLOW, as a fact of its own ───────
    #
    # SEPARATE FROM `audio_cut_id` BECAUSE THEY ARE DIFFERENT CLAIMS.
    # This one says "the flow made this"; the cut id says "this is
    # swing 3 of that recording". The second is best-effort -- it is
    # refused outright when the swing cannot be identified with
    # confidence, which is the right call -- and hanging the COLUMN
    # on it meant a clip the flow had just produced vanished from the
    # page whenever the swing was uncertain. The run said "1 draft"
    # and the column said "0 clips", which is the page contradicting
    # itself about work it had just done.
    flow_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, index=True)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True)
    accepted_by: Mapped[Optional[str]] = mapped_column(
        String(120), nullable=True)
    broadcast_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, index=True)
    # WHICH AUDIO CUT THIS WAS MADE FROM, so one three-minute recording
    # can be followed through its four twelve-second cuts to the clips
    # they became. Null for anything produced before cuts were kept.
    audio_cut_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("audio_cuts.id", ondelete="SET NULL"), nullable=True,
        index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    participant: Mapped[Optional[Participant]] = relationship(back_populates="clips")


class HoleInOneEvent(Base):
    __tablename__ = "hole_in_one_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    participant_id: Mapped[int] = mapped_column(ForeignKey("participants.id"))
    hole_number: Mapped[int] = mapped_column(Integer)
    tee_clip_id: Mapped[Optional[int]] = mapped_column(ForeignKey("video_clips.id"), nullable=True)
    wide_clip_id: Mapped[Optional[int]] = mapped_column(ForeignKey("video_clips.id"), nullable=True)
    hole_clip_id: Mapped[Optional[int]] = mapped_column(ForeignKey("video_clips.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=HIOStatus.pending.value)
    reviewer: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    decision_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MirroredProdEvent(Base):
    """Append-only ledger of source (prod) camera-event ids already pulled
    into this backend by the 'Pull from prod' action. Re-pulling skips
    anything listed here — and, crucially, keeps skipping ones the operator
    later DELETED locally, because a row is never removed when its imported
    clip is deleted. So a delete stays a delete, like the mirror script's
    local ledger file, but persistent + server-side."""

    __tablename__ = "mirrored_prod_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_event_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(200))
    target: Mapped[str] = mapped_column(String(200))
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LongVideoUpload(Base):
    """A persisted long video (or pair of synced long videos) so the
    operator can re-edit / re-process the same source on /admin/long-
    upload without re-uploading. Filenames are stored relative to the
    uploads/clips directory; the actual source files are kept on disk
    indefinitely until the operator deletes them.

    processing_status drives the background-job UX: the upload endpoint
    creates the row + saves the source file(s), then immediately
    returns with status='processing'. A worker thread runs the cut /
    splice / AI tracer pipeline and flips this to 'completed' (or
    'failed' with last_error) when done."""

    __tablename__ = "long_video_uploads"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"))
    camera_type: Mapped[str] = mapped_column(String(40), default=CameraType.tee.value)
    base_captured_at: Mapped[datetime] = mapped_column(DateTime)
    tee_filename: Mapped[str] = mapped_column(String(200))
    green_filename: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    tee_original_filename: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    green_original_filename: Mapped[Optional[str]] = mapped_column(String(400), nullable=True)
    last_n_segments: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_n_succeeded: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    processing_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|processing|completed|failed
    processing_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    processing_completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # 'single' = one swing, queue for manual editing before producing.
    # 'multiple' = a full round / many swings; auto-process on upload.
    # Drives the Production-page UI state and the quick-upload's
    # decision to spawn the background job immediately.
    swing_count: Mapped[str] = mapped_column(String(20), default="multiple")
    # Persisted state of the single-swing Edit wizard. Holds whatever
    # the operator has Saved so far — handedness, address/impact frame
    # indices, ball-at-rest pixel coords, detection-area ROI box,
    # target (flag) point, the rendered tracer URL, and the per-frame
    # ball-track positions. None until the wizard's first save; once
    # set, the wizard re-opens with these values instead of re-running
    # auto-detect.
    edit_metrics: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # ── WHAT THE LAST PRODUCE WAS TRYING TO DO ──────────────────────
    #
    # The produce's own report: the four steps, what each one looked
    # at, the pictures it drew, the chains it weighed and the verdict
    # on each. It has always existed and has always been thrown away
    # -- it lived in one backend process's memory under a key the live
    # progress modal polls, so it was readable for the minute the run
    # took and then gone, and gone for good on any restart.
    #
    # Which meant "why did it produce that" could only be answered by
    # producing AGAIN and watching, and producing again replaces the
    # clips you were asking about.
    #
    # REDUCED BEFORE IT IS STORED. The live report carries every
    # detection, chain and plotted point -- megabytes on a busy clip,
    # and all of it for a map that is not on screen any more. What is
    # kept is the story: the steps, their timings, the images (which
    # are URLs to files already on disk), the tables and the verdicts.
    # `produce_report["reduced"]` names what was dropped, so a panel
    # can say so rather than render an empty section.
    produce_report: Mapped[Optional[dict]] = mapped_column(
        JSON, nullable=True)
    produce_report_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True)
    # When this row was created by the Pi camera-event pipeline (instead
    # of an admin upload), points at the source CameraEvent. Drives the
    # "From Camera #N · hole X" badge on the production card and lets us
    # avoid double-listing the same physical capture.
    camera_event_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("camera_events.id"), nullable=True, index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Camera(Base):
    """An on-course capture device — typically a Raspberry Pi paired
    with a USB / CSI camera, mounted on or near one hole. Tee cameras
    watch the tee box for a person and trigger; green cameras
    continuously buffer and persist their buffer when the paired tee
    camera fires.

    Authentication is via a per-camera token (sent in the URL of every
    event endpoint), not the admin password — that way devices in the
    field don't need the operator password baked into their SD cards.
    """

    __tablename__ = "cameras"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"), index=True)
    assigned_hole: Mapped[int] = mapped_column(Integer)
    assigned_role: Mapped[str] = mapped_column(String(20))  # 'tee' | 'green'
    # Paired camera (tee's pair = green, and vice versa). Nullable so
    # a half-deployed hole still works; backend skips the dual-cam
    # pair-up step when this is null.
    paired_with_camera_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("cameras.id"), nullable=True,
    )
    # Per-camera secret used to auth /api/cameras/{token}/... requests.
    # Long random URL-safe string; rotate by editing the row.
    auth_token: Mapped[str] = mapped_column(
        String(80), unique=True,
        default=lambda: _token("cam_", 24),
    )
    # Display name the operator sets ("Hole 3 tee", "Hole 7 green").
    name: Mapped[str] = mapped_column(String(120), default="")

    # ── IP cameras (Hanwha / ONVIF), as opposed to a Pi agent ────────
    # A Pi CALLS IN: it holds the auth_token, opens its own camera, and
    # pushes clips and frames up. An IP camera does the opposite -- it
    # answers RTSP and otherwise waits to be asked -- so nothing about
    # it can be discovered from an inbound request. Its address has to
    # be written down here, by the operator, for whatever ends up
    # pulling from it.
    #
    # NULL means 'pi', because every row that existed before this did.
    kind: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    stream_host: Mapped[Optional[str]] = mapped_column(
        String(120), nullable=True,
    )
    stream_port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Wisenet serves /profileN/media.smp; profile 1 is the main stream
    # and 2 the substream. Kept as free text rather than a profile
    # number so a camera from another maker still fits.
    stream_path: Mapped[Optional[str]] = mapped_column(
        String(200), nullable=True,
    )
    # The small stream. Detection runs on this and recording copies the
    # main one, which is the whole reason an IP camera is cheaper to run
    # than a Pi holding a ribbon cable.
    stream_substream_path: Mapped[Optional[str]] = mapped_column(
        String(200), nullable=True,
    )
    # USERNAME ONLY. The password stays in the agent's local config: a
    # camera credential in a cloud database that the camera's own
    # network cannot reach is risk bought with no benefit.
    stream_username: Mapped[Optional[str]] = mapped_column(
        String(80), nullable=True,
    )
    stream_model: Mapped[Optional[str]] = mapped_column(
        String(80), nullable=True,
    )
    # JSON-encoded {x, y, w, h} in the camera's native pixel coords —
    # the bounding box the tee-side person detector treats as "on the
    # tee". Green cameras leave this null.
    tee_box_roi: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # THE SAME BOXES, DATED — {"2026-11-16": <tee_box_roi>, ...}.
    #
    # The markers move every morning, so the zones are redrawn every
    # morning, and `tee_box_roi` above holds only the LATEST drawing.
    # Producing yesterday's swings after drawing today's zones
    # therefore judged them against grass nobody had teed off from:
    # reported as "we can't have updated trigger zones for today
    # affect production of swings from yesterday".
    #
    # Read as-of the clip's own capture day, never "today" — the same
    # rule `Course.tee_boxes` already follows, through the same
    # `_upload_day`. An operating record, not a history: a month is
    # kept and the rest pruned on write.
    #
    # Second choice, not first: an event carries the exact geometry it
    # fired on (`CameraEvent.tee_box_roi_at_trigger`), which a day key
    # cannot match if somebody redraws at noon. This covers manual
    # uploads, which have no event, and events recorded before that
    # column existed.
    tee_box_roi_days: Mapped[Optional[dict]] = mapped_column(
        JSON, nullable=True)
    # WHERE THE NOISE STOPS, as a fraction of frame height (0..1): the
    # floor of the strip of sky the ascent sweep searches. Above it is
    # the ball and the odd bird; below it is the treeline, the houses
    # and the flag.
    #
    # It replaces a computed guess -- "a golfer's height above the
    # hitting area" -- which is a proxy for the same thing and was
    # measured off one reference frame. On Rivertowne 8 the proxy lands
    # 150px inside the trees, and the sweep's per-frame budget of ten
    # blobs then goes to tree edges rather than to the ball: a flight
    # a scan of the same footage found on nearly every frame came
    # through as four points.
    #
    # A FRACTION, NOT PIXELS, unlike tee_box_roi beside it -- that one
    # records the frame size it was drawn at and has to be rescaled;
    # this needs no such care. Per camera because the camera is bolted
    # down: the tee markers move every morning, the horizon does not.
    sky_line_frac: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True)
    # AND THE TWO VERTICAL EDGES, same units, same reason — a treeline
    # is not horizontal. On Rivertowne 8 the stand at the left reaches
    # ~190px higher than the trees on the right, so one horizontal cut
    # either keeps that stand or throws away a third of the useful sky.
    # A ball from this tee never crosses the far left of the picture,
    # so the cheapest answer is to refuse to look there.
    search_left_frac: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True)
    search_right_frac: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True)
    # GREEN cameras only. Maps this camera's image pixels onto the plane
    # of the green, in feet, so a ball's resting pixel becomes a real
    # position — which is what closest-to-the-pin measures and what lets
    # the tee-side tracer finish where the ball actually landed.
    #
    #   {"image_points": [[x,y] x4],     # clicked in a still
    #    "world_points": [[X,Y] x4],     # feet; X across, Y toward back
    #    "homography":   [[..],[..],[..]],   # 3x3, image -> world
    #    "pin":  {"image": [x,y], "world": [X,Y]} | null,
    #    "rms_error_ft": float,          # fit residual, shown to the operator
    #    "calibrated_at": iso}
    #
    # Null until an operator runs the calibration screen. Pixels are not
    # yards and the scale changes across the frame, so nothing downstream
    # may guess a conversion without this.
    green_homography: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # GREEN cameras only. THE YARDAGE BOOK PAGE THIS CAMERA WAS SET UP
    # FROM, and where its corners were dropped on the frame:
    # {"url", "dims": [w, h], "corners": [[x, y] x4], "turned": bool,
    #  "feet_per_px", "pitch_px", "fit_at", "saved_at"}.
    #
    # WHY IT IS KEPT AT ALL, when the page is only a ruler. Because the
    # job is never finished the first time. The outline goes on, the
    # distances come out a few feet long, and the fix is to nudge one
    # corner -- which means having the page and the corners back, not
    # finding the screenshot again and starting from an untouched
    # rectangle. Without this the operator re-did the whole setup on
    # every swing they wanted to check.
    #
    # IT IS NOT THE CALIBRATION. green_homography is, and it is what
    # every swing measures through. This is the working that produced
    # it, so `fit_at` records which fit these corners made: a camera
    # re-done by the typed flow keeps its page but the corners then
    # describe an older mapping, and the screen says so rather than
    # drawing a stale outline as if it were live.
    green_book: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # GREEN cameras only. The putting surface, as a polygon clicked on a
    # still: {"points": [[x,y], ...], "frame": {"w":..., "h":...}}.
    #
    # What it bounds is the rest-spot search, and the thing it rejects is
    # not clutter -- a median plate handles the brush on its own -- but a
    # ball that is genuinely there and genuinely not on the green. A
    # white dot short of the surface is identical to one on it in every
    # respect except position, so position is the only thing that can
    # tell them apart, and an outline is the only way to say where the
    # surface is.
    #
    # Drawn at whatever size the still was, and the size is stored with
    # it, because the capture resolution changes and a polygon in bare
    # pixels silently means somewhere else afterwards.
    green_roi: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # TEE cameras only. Which side of the golfer's feet the ball sits on,
    # in the camera's own view: 'left' | 'right' | None.
    #
    # A property of the INSTALLATION, not the swing — the camera is bolted
    # to a tree and golfers address the ball in the same place every time,
    # so this is set once rather than inferred per shot. It narrows the
    # club-arc search to the side the ball is actually on, which is what
    # stops a white shoe winning the vote.
    ball_side: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    # Last time the camera POSTed anything (heartbeat, event, upload).
    # Backend's offline alert watches this.
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    firmware_version: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # Battery telemetry (INA226 on the Pi's 12V feed), reported with
    # each heartbeat on battery-powered rigs. Null = no sensor.
    battery_voltage: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    battery_current_a: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    battery_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Low-battery alert dedup — one notification per discharge, reset
    # when the battery comes back above the threshold.
    battery_low_notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Focus, measured by the agent off the frames it is already reading
    # and reported with each heartbeat. Variance of the Laplacian: high
    # is sharper. The ABSOLUTE value means nothing across cameras — it
    # depends entirely on what the camera is pointed at, and turf alone
    # scores low however sharp it is. It is worth watching two ways: as
    # a trend on one camera, where a drop means something moved; and
    # live at the mount, where the peak is what you turn the ring to.
    focus_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    focus_brightness: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    focus_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # The best score seen since the last focus-mode session began. Turning
    # a lens ring, the number climbs to a peak and falls off again, and
    # the peak is the answer -- but you cannot see it in a live readout,
    # because by the time you know you have passed it you have passed it.
    # Reset when focus mode is armed, so each session starts honest.
    focus_best: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    focus_best_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # EXPOSURE, AS THE CAMERA REPORTS IT. An IP camera owns its own
    # sensor -- the agent cannot set a shutter through V4L2 the way it
    # can on a USB module -- so this is a read-back, written whenever
    # the agent asks the camera what it has. Stored whole, raw dump
    # included: which keys a Hanwha exposes varies by firmware, and a
    # setting we have no name for yet is still worth seeing.
    #
    # Null on a Pi camera, and on an IP camera nobody has asked yet.
    camera_settings: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    camera_settings_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True)
    # WHAT THE CAMERA IS REALLY SENDING, reported on every heartbeat:
    # the size and rate OpenCV opened the stream at, the rate frames are
    # actually arriving at, and the rate our config believes. Those
    # three disagreeing is not a detail — a camera delivering 30 while
    # the config says 50 is what stamps a clip fast. The camera's own
    # profile (a SUNAPI read) is merged in when an operator asks.
    stream_info: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    stream_info_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True)
    # THE STILL. A camera that is not being watched still has a view,
    # and an operator opening the Cameras page wants to see it — "is it
    # pointed at the tee, is the lens wet, is it night" — without making
    # a Pi push 10 fps to answer. So the agent sends ONE frame every so
    # often whether anyone is looking or not, the newest is kept on disk
    # (one file per camera, overwritten), and this is when it was taken.
    #
    # The bytes live on the instance's own disk and do not survive a
    # redeploy; the next snapshot replaces them within the interval, so
    # a missing file means "nothing yet", never "lost".
    still_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True)
    # WHERE THE ZOOM IS, counted rather than read. This lens takes
    # relative nudges and has no endpoint that reports its position
    # (attributes.cgi: ZoomAdjust True, Absolute/Query False), so the
    # backend keeps a running total of what it has sent and ties it to
    # the lens's own hard stops, which an operator marks once. See
    # services/lens_zoom.py for the shape and for what it is not.
    lens_zoom: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # WHAT vcgencmd SAYS ABOUT THIS PI'S POWER. Needs no sensor, unlike
    # the battery columns above — which is why it exists: a rig without
    # an INA226 fitted reports no voltage at all, and "no telemetry" and
    # "telemetry says fine" look identical from here. Bit 16 is the
    # valuable one: a brownout that already happened and left no other
    # trace. See read_throttled() in the agent.
    throttled: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    throttled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True)
    # WHAT THE UPLINK LOOKS LIKE FROM THE PI: the modem's own signal and
    # data-usage figures, plus the USB reset count and uptime. All of it
    # is read over USB and /proc, never over the cellular link, which is
    # the point -- it arrives when that link is too starved to hold the
    # SSH session every branch of the triage runbook used to start with.
    # See read_modem() / read_usb_resets() in the agent.
    link_info: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    link_info_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True)
    # WHAT THE AUDIO TRIGGER IS DOING, as the tee agent last reported it.
    # Whether it is configured, switched on, running, in SHADOW, and
    # whether it can actually hear anything -- plus the running counts.
    # Four different silences look identical from the Cameras page and
    # this is what tells them apart; see `_audio_info_field` in the
    # agent. Diagnostics, so nothing branches on it.
    audio_info: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    audio_info_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Soft toggle distinct from `enabled`: when False the camera stays
    # online (heartbeats + live-watch still work) but the backend
    # refuses to create CameraEvents from its /event-trigger calls.
    # Lets the operator silence a camera that's powered on indoors
    # (testing, storage) without it spamming the production queue.
    triggering_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # WHICH MECHANISM MAY FIRE, where `triggering_enabled` is whether
    # ANY may. A tee camera has two independent ways to decide a swing
    # is happening -- a person dwelling in a trigger zone, and the
    # microphone hearing the strike -- and they are not equally good on
    # every rig. The ears are exact about the instant and need the
    # course to be audible; the dwell always works and costs a clip per
    # golfer who stands there. Running both on a rig where the audio
    # is doing its job means two events for one swing, and running
    # audio alone on a rig the mic cannot hear means recording nothing.
    #
    # `replaces_dwell` in the agent's own config already automates the
    # first case PER ZONE, and it only stands the dwell down while the
    # trigger is live and demonstrably hearing something. These are the
    # operator's blunt override for when they want one mechanism and
    # not the other, now, without an SSH session -- so a manual OFF
    # here wins over anything the agent would have worked out.
    #
    # Both default TRUE, so nothing changes until somebody flips one.
    audio_trigger_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True)
    dwell_trigger_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CameraEvent(Base):
    """One detected event from a tee camera, with optional uploaded
    clips from itself and its paired green camera. The row tracks
    which Pis have called in and gives the backend something to
    attach the produced VideoClip to.

    Lifecycle:
      1. Tee Pi POSTs /event-trigger → backend creates row,
         status='triggered'. Both Pis start recording.
      2. Tee Pi keeps recording until the tee box has been empty for
         no_person_timeout_seconds, then POSTs /event-stop → backend
         sets stop_signal_at=now. Green Pi (which has been polling
         /event-status) sees the flag and stops recording too.
      3. Tee Pi POSTs /upload-event → tee_clip_filename set,
         status='tee_uploaded'.
      4. Green Pi POSTs /upload-event → green_clip_filename set,
         status='paired_uploaded'.
      5. Worker picks up paired rows, detects swings inside the raw
         clip, runs the per-segment pipeline, flips to 'processed'
         with produced_clip_id set to the first emitted clip.

    An event now represents a group session (potentially many swings),
    not a single swing. produced_clip_id points at the first clip
    produced by the multi-swing detector; sibling clips are linked by
    long_upload_id on the VideoClip rows.
    """

    __tablename__ = "camera_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Operator-supplied session_id from the tee Pi (UUID4). Matches
    # the tee's clip with the green's clip when they upload.
    session_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    tee_camera_id: Mapped[int] = mapped_column(ForeignKey("cameras.id"), index=True)
    green_camera_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("cameras.id"), nullable=True,
    )
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"), index=True)
    hole_number: Mapped[int] = mapped_column(Integer)
    triggered_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    tee_clip_filename: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    green_clip_filename: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    # Wall-clock time of each clip's FIRST frame, reported by the Pi on
    # upload (epoch → naive UTC). The two cameras start a fraction of a
    # second apart (trigger network latency), so a frame index doesn't
    # map to the same real instant across them. The dual-camera cut
    # uses the delta between these to enter the green clip at the frame
    # matching the tee cut's real-world moment. Requires NTP-synced Pi
    # clocks; null on older clips → cut falls back to frame-aligned.
    tee_recording_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    green_recording_started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # ...AND WHAT EACH OF THOSE STAMPS IS WORTH. "Requires NTP-synced Pi
    # clocks" above was an assumption nothing checked, and on this
    # deployment it is false: measured 26 Oct, the tee was 18ms off
    # real time and the green 668ms, which is 0.69s of skew landing
    # straight in the delta -- very nearly the whole 0.75s the cut
    # leads the landing by. On upload 826 the same thing was worth
    # 2.07s.
    #
    # The offset lets the backend SUBTRACT the skew rather than merely
    # report it. The error is half the NTP round trip, i.e. how wrong
    # the offset could be if the path was entirely one-sided -- on
    # green's congested link that was +/-0.76s, larger than the offset
    # itself, which is exactly the false confidence a bare offset would
    # have invited. Null on every clip written before this, which reads
    # as "no better information" and keeps the old behaviour.
    # WHEN THE CLUB MET THE BALL, as the tee heard it. Set only by an
    # audio-triggered event: the tee finds the impact in its own audio
    # ring and registers the event around it, instead of the event
    # meaning "somebody is standing on the tee". Green cuts its own
    # ring backwards from this rather than starting a recorder, which
    # is the whole reason a sound that has already happened can still
    # produce a paired clip.
    #
    # Stored as the tee's wall clock, with `tee_clock_offset_sec`
    # alongside saying how far that clock was from real time -- the
    # two Pis were 0.69s apart when this was built, which is most of a
    # ball flight's worth of error if nobody corrects for it.
    impact_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # WHAT THE VERIFY CALL ALREADY WORKED OUT, kept rather than
    # thrown away. The rig posts six frames and a heat map the moment
    # it hears a strike, and the server finds the golfer, crops to
    # them and measures the ball at rest in order to decide whether
    # the clip is worth uploading at all. All of that was returned to
    # the rig and discarded -- so the produce, minutes later, ran a
    # fresh MOG2 pass and a fresh person detector over the same
    # seconds of the same clip to learn the same three things.
    #
    # Keyed by the event rather than the upload because it is written
    # before the clip exists.
    swing_analysis: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    tee_clock_offset_sec: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tee_clock_error_sec: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    green_clock_offset_sec: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    green_clock_error_sec: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # WHERE EACH CLIP'S HOLES ARE: [[file_offset_sec, missing_sec], ...]
    # as the Pi's stream-copy ring measured them at extraction.
    #
    # The ring records one-second segments and the extract concatenates
    # them, so a segment the ring never wrote leaves NO trace in the
    # file -- the timeline closes over it and runs contiguously. From
    # the first hole onward, "t seconds into this file" is no longer
    # "t seconds after it started"; it is t PLUS everything missing
    # before t.
    #
    # Every dual-camera cut is placed by exactly that conversion
    # (`green = tee - delta`), so a hole in one camera's file and not
    # the other's walks the green cut off the strike by the
    # difference. That is how a golfer came to be hitting the ball 9
    # seconds into a 12-second green clip while the tee clip had the
    # strike 4 seconds in, and nothing in the system could see it,
    # because the count the Pi already computed was logged and thrown
    # away rather than uploaded.
    #
    # NULL and [] ARE DIFFERENT ANSWERS. Null is "nobody measured" --
    # an older clip, or the decode path, which fills its own gaps as
    # it encodes and has none to report. [] is "measured, clean".
    # Collapsing them would let an unmeasured clip read as a perfect
    # one, which is the failure this column exists to end.
    tee_gaps: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    green_gaps: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    # WHY THIS EVENT EXISTS, as the tee Pi saw it at the moment it
    # fired. The row has always recorded that an event happened and
    # never which mechanism produced it, so a dwell on somebody walking
    # to their cart and a struck ball off the back tee are
    # indistinguishable once the clips are in -- which is the question
    # an operator actually has when a clip is wrong.
    #
    # JSON rather than columns because the shape genuinely differs by
    # mechanism: a dwell has a zone and a stood-for time, an audio cut
    # has a ratio, an attack and the window it took. Flattening both
    # into one set of columns would leave most of them null on every
    # row and still need a new migration for the third mechanism.
    #
    # Null on every event recorded before the agent shipped this, and
    # on any event whose Pi could not describe itself -- the detail is
    # an annotation on a trigger and must never cost one.
    # THE TRIGGER ZONES AS THEY WERE WHEN THIS FIRED.
    #
    # The exact geometry, snapshotted server-side when the event is
    # created, so producing this swing months later judges it against
    # the grass it was actually hit from rather than wherever the
    # markers ended up since. A dated history on the camera answers
    # the same question to within a day; this answers it exactly, and
    # survives a redraw halfway through a round.
    #
    # Null on events recorded before this existed — the reader falls
    # back to the camera's dated history and says which it used.
    tee_box_roi_at_trigger: Mapped[Optional[dict]] = mapped_column(
        JSON, nullable=True)
    trigger_detail: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # Set by the tee Pi's /event-stop call once the tee box has been
    # empty long enough. The green Pi polls /event-status looking for
    # this so both clips end at roughly the same wall-clock moment.
    stop_signal_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # triggered | tee_uploaded | paired_uploaded | processed | failed
    status: Mapped[str] = mapped_column(String(30), default="triggered")
    # VideoClip row produced from the pair, once the pipeline runs.
    produced_clip_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("video_clips.id"), nullable=True,
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # How many times the recovery sweeper has restarted this event's
    # produce. NOT a count of produce runs: the first one, and anything
    # an operator asks for with Re-process, are not retries.
    #
    # IN THE DATABASE ON PURPOSE. What the sweeper recovers from is a
    # process death, so a counter held in memory would be wiped by the
    # exact event it exists to count -- and a clip that kills the
    # process on produce would be fed back to produce every minute
    # forever.
    produce_retries: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False)


class DeletedCameraSession(Base):
    """Sessions an operator deleted, so they cannot come back.

    A Pi holds its clips locally until they upload, which on a bad link
    can be hours. Deleting the event removes the row but not the clip
    still sitting on the Pi -- and since a missing row is also what a
    LOST TRIGGER looks like, the uploader's recovery path would happily
    re-register the session and resurrect the event. Observed on the
    tee: sixteen deleted events reappeared as 502-518 when the spool
    finally drained.

    This is how the backend tells the two cases apart. "Never existed"
    is recoverable; "existed and was deleted" is final.

    Rows are tiny and there is no need to prune them aggressively -- a
    session_id is a UUID4 and a course does not generate many deletions.
    """

    __tablename__ = "deleted_camera_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    event_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, index=True)


class BroadcastView(Base):
    """Per-viewer dedup for the /broadcast/next playlist.

    The viewer mints a UUID client-side and sends it as `viewer_id`. We log
    one row per (viewer, clip) so the same person doesn't see the same swing
    twice in quick succession. Old rows can be pruned after ~24h."""

    __tablename__ = "broadcast_views"

    id: Mapped[int] = mapped_column(primary_key=True)
    viewer_id: Mapped[str] = mapped_column(String(64), index=True)
    clip_id: Mapped[int] = mapped_column(ForeignKey("video_clips.id"))
    course_id: Mapped[Optional[int]] = mapped_column(ForeignKey("courses.id"), nullable=True)
    shown_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Showcase(Base):
    """Featured clips on the public Home page. Three slots (positions 1-3).
    Admin uploads or pastes a URL into each slot; appears in 'Our videos in
    action' on the marketing page."""
    __tablename__ = "showcase"

    id: Mapped[int] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(Integer, unique=True)  # 1, 2, 3
    source_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    thumbnail_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    title: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    caption: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Review(Base):
    """A golfer's review of their TeeVision round.

    Collected on our own site rather than a third party, so the thank-you
    email can link straight to a form that already knows who the golfer
    is -- no login, no "which course was it again", and the rating lands
    attached to a real round rather than an anonymous form fill.

    Name and course are snapshotted at submit time. A review is a record
    of what someone said on a given day; it should not silently change
    because a course was later renamed or a participant row was tidied
    up, and it must survive the participant being deleted.
    """

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    participant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("participants.id"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    course_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    rating: Mapped[int] = mapped_column(Integer)          # 1-5
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Off by default: nothing a golfer writes appears on the site until
    # someone has read it.
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class PrizeClaim(Base):
    """A golfer's claim on the prize for a confirmed hole-in-one.

    Raised by the golfer from the link in the confirmation email, and
    worked by hand afterwards -- this records who won, how to reach them
    and where to send it, so the follow-up is not a scramble through
    three screens.

    Deliberately holds NO payment details. Bank and card numbers are not
    something a web form should be collecting for a handful of prizes a
    season, and not something this table should be holding if it did.
    Payout is arranged directly once the claim is in.
    """

    __tablename__ = "prize_claims"

    id: Mapped[int] = mapped_column(primary_key=True)
    participant_id: Mapped[int] = mapped_column(
        ForeignKey("participants.id"), index=True
    )
    hio_event_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("hole_in_one_events.id"), nullable=True
    )
    # Snapshotted, for the same reason reviews are: this is a record of a
    # claim as it was made, and must outlive edits to the round.
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    mobile: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    course_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    hole_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Where a physical prize goes. Optional -- a cash prize needs no address.
    mailing_address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # new -> contacted -> fulfilled. Free text rather than an enum so the
    # operator can be honest about states we did not anticipate.
    status: Mapped[str] = mapped_column(String(20), default="new")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ContestWin(Base):
    """A declared winner of one of the non-ace contests.

    Closest to the Pin and Shot of the Week are both decided by a
    person, not by the matcher -- so a win exists because an operator
    said so, and this row is that statement. It is what the
    congratulations email is sent from and what opens the claim page for
    a golfer who has not hit an ace.

    `period_label` is free text ("Week of 12 Aug", "August 2026") because
    the two contests do not share a cadence and the email only ever
    reads it back.
    """

    __tablename__ = "contest_wins"

    id: Mapped[int] = mapped_column(primary_key=True)
    participant_id: Mapped[int] = mapped_column(
        ForeignKey("participants.id"), index=True
    )
    # ctp | shot_of_week. "monthly_draw" also appears on rows written
    # before 2026-11-10; it is no longer accepted by the API but the
    # claim page still renders those rows.
    kind: Mapped[str] = mapped_column(String(30), index=True)
    prize_label: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    period_label: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    # CTP only: which hole, and how close. Null for the other two.
    hole_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    distance_feet: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ShotOfWeekNominee(Base):
    """A clip put up for the week's Shot of the Week vote.

    Nominated by us, voted on by everyone. `week_start` is the Monday
    00:00 UTC of the week it belongs to, so a nominee is tied to its
    week rather than to whenever someone happened to add it -- last
    week's shortlist stays last week's when Monday comes round.
    """

    __tablename__ = "sotw_nominees"

    id: Mapped[int] = mapped_column(primary_key=True)
    clip_id: Mapped[int] = mapped_column(ForeignKey("video_clips.id"), index=True)
    week_start: Mapped[datetime] = mapped_column(DateTime, index=True)
    # Optional editorial line: why this one is worth a look.
    caption: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ShotOfWeekVote(Base):
    """One vote. `voter_key` is a signed-in user id when we have one and
    a browser-generated id when we do not.

    That is deliberately weak: a determined person can clear storage and
    vote again. The alternative is making people sign up to vote, which
    would cost far more votes than it would save. The count is a popular
    verdict, not an election, and the final pick is ours anyway.
    """

    __tablename__ = "sotw_votes"

    id: Mapped[int] = mapped_column(primary_key=True)
    nominee_id: Mapped[int] = mapped_column(ForeignKey("sotw_nominees.id"), index=True)
    week_start: Mapped[datetime] = mapped_column(DateTime, index=True)
    # One vote per voter per WEEK, not per nominee — enforced in the
    # router so a re-vote moves the vote rather than being rejected.
    voter_key: Mapped[str] = mapped_column(String(80), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AppSetting(Base):
    """A tiny key/value table for settings that belong to the SITE rather
    than to a course, a camera or a person.

    There is exactly one of these per key, edited from the admin screens
    and read by everybody — the site's appearance being the first. It is
    a table and not a config constant because the whole point is that it
    changes without a deploy.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow)


class AudioPeakLabel(Base):
    """What a person says a detected audio peak actually was.

    THE WHOLE POINT OF audio1 IS THIS TABLE. Every measurement that
    pass takes is a guess about which numbers separate a club-on-ball
    strike from a plosive, a mat, a gust or a cart door — and nothing
    settles that but a human saying which was which, next to the
    numbers taken at the time.

    TWO SHAPES, AND THEY ARE DIFFERENT EVIDENCE:

      kind='detected'  a peak the detector found, labelled by a
                       person. `measurements` is what audio1 measured
                       at that peak.
      kind='missed'    a strike a person can hear that produced NO
                       peak. The time is where they say it happened,
                       and `measurements` holds what `measure_at`
                       found around it — centred on the loudest sample
                       within 150 ms and marked `source: "manual"`, so
                       it is never mistaken for a detection. Null when
                       the measurement could not be taken, which was
                       the only possibility before measure_at existed.

    A false negative can only ever be recorded the second way, and a
    table that could not hold one would quietly only ever learn about
    sounds we already catch.

    MEASUREMENTS ARE COPIED IN, NOT REFERENCED. The run that produced
    them is a test cut: it is not stored, it is re-run with different
    knobs ten minutes later, and the numbers would move underneath the
    label. A label whose evidence can change is not evidence.
    """

    __tablename__ = "audio_peak_labels"
    __table_args__ = (
        # ONE LABEL PER PEAK. Relabelling updates in place; without
        # this a change of mind leaves two rows that disagree and the
        # export silently counts the sound twice.
        UniqueConstraint("long_upload_id", "peak_time_sec",
                         name="uq_audio_peak_label_upload_time"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    long_upload_id: Mapped[int] = mapped_column(
        ForeignKey("long_video_uploads.id", ondelete="CASCADE"), index=True)
    # Rounded to a hundredth by the caller so the same sound labelled
    # from two runs is the same row.
    peak_time_sec: Mapped[float] = mapped_column(Float)
    # detected | missed
    kind: Mapped[str] = mapped_column(String(16), default="detected")
    # strike | ground | wind | voice | other | uncertain
    label: Mapped[str] = mapped_column(String(24))
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The full audio1 measurement dict, frozen at labelling time.
    measurements: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    # Denormalised out of `measurements` so the export and any future
    # "show me every low-confidence strike" can be answered in SQL.
    confidence_score: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True)
    confidence_band: Mapped[Optional[str]] = mapped_column(
        String(10), nullable=True)
    # Whether the detector cut a clip for this peak, so true positives,
    # false positives and false negatives can be counted without
    # re-deriving it from the measurements.
    passed_gate: Mapped[Optional[bool]] = mapped_column(
        Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow)


class AudioCut(Base):
    """One swing-sized cut of a long recording, before anything is drawn.

    THE SECOND TAB OF THE PRODUCTION FLOW, and the only one that
    needed a table. Raw recordings, draft clips, final clips and
    broadcast ones are all rows that already exist somewhere; the
    twelve-second cuts were scratch MP4s under `_testcuts/` that every
    run deleted before making its own. A tab over those would have
    emptied itself whenever anybody pressed Test Cut.

    ONE ROW PER SWING THE CUTTER HEARD, holding both camera angles and
    nothing else: no tracer, no overlay, no production. A three-minute
    recording with four strikes in it becomes four of these, and each
    can become a produced clip or not.

    THE CUT IS NOT THE CLIP. `produced` says whether one was made from
    this cut, and a cut with none is the interesting case — it is
    either a swing the producer failed on or a sound that was never a
    swing, and both are invisible if only produced clips are listed.

    `expires_at` because these are bulky and most are never used: two
    camera angles per swing, every swing of every round. Retention
    sweeps them; the produced clips they became are not touched.
    """

    __tablename__ = "audio_cuts"

    id: Mapped[int] = mapped_column(primary_key=True)
    long_upload_id: Mapped[int] = mapped_column(
        ForeignKey("long_video_uploads.id", ondelete="CASCADE"), index=True)
    course_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("courses.id"), nullable=True)
    hole_number: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True)
    # Position within the recording, from 0, in time order.
    idx: Mapped[int] = mapped_column(Integer, default=0)
    # WHAT THE CUTTER HEARD, and where it put the boundaries.
    peak_time_sec: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True)
    start_sec: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    end_sec: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Which cutter, and which tee box fired it: a cut is only
    # comparable with another from the same detector on the same deck.
    detector: Mapped[Optional[str]] = mapped_column(
        String(24), nullable=True)
    trigger_zone: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True, index=True)
    ratio: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    attack_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # ── THE PEAK AS A FRAME NUMBER, AND WHAT IT WAS SHIFTED BY ──────
    #
    # The cut is recorded in SECONDS, because that is what the
    # microphone deals in. Everything downstream -- the produce, the
    # tracer, the window on the card, every question an operator asks
    # about a clip -- is in FRAMES. So "the cut is at 33.48s" and "the
    # produce used f2009" were two numbers nobody could put side by
    # side without knowing the recording's frame rate and the hole's
    # audio lag, neither of which was on the row.
    #
    # Both are kept as they were AT CUT TIME, not resolved on read: a
    # lag changed afterwards must not silently rewrite what an earlier
    # cut was made with. That is the whole reason this is a column and
    # not a computed field.
    fps: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Seconds subtracted from the peak to get the strike. The hole's
    # `audio_lag_sec` gate, resolved for this cut's tee box.
    lag_sec: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # BOTH ANGLES. Green is null when the pair had no green half, which
    # is a real and ordinary state — a tee-only cut is still a cut.
    tee_filename: Mapped[Optional[str]] = mapped_column(
        String(300), nullable=True)
    green_filename: Mapped[Optional[str]] = mapped_column(
        String(300), nullable=True)
    duration_sec: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True)
    size_mb: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Whether anything was produced from it, so a cut nobody turned
    # into a clip can be found. Set when a produce succeeds.
    produced: Mapped[bool] = mapped_column(Boolean, default=False,
                                           index=True)
    produce_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow,
                                                 index=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, index=True)
