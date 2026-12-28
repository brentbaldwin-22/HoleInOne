"""The production flow: one recording, its cuts, and what became of them.

FIVE VIEWS OF ONE PIPELINE, which the operator console has never had
in one place:

    raw        a three-minute recording off a camera pair
    cuts       the swing-sized pieces the cutter heard in it, both
               angles, nothing drawn on them
    draft      produced automatically; nobody has looked
    final      an administrator looked and accepted it
    broadcast  it went out

TWO DIFFERENT UNITS, AND THE TABS SAY SO. `raw` and `cuts` count
recordings and cuts; `draft`, `final` and `broadcast` count CLIPS. One
recording can hold four swings and produce four clips, so the numbers
across the strip are not meant to add up and a reader who tries should
be told why rather than left to work it out.

BROADCAST IS NOT A STAGE. A clip can go out from draft or from final,
so it is an independent timestamp. Were it a stage, "final" would stop
meaning "a person approved this" and start meaning "approved or went
out", and neither question could be answered afterwards.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Body, Depends, Form, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import require_admin
from ..models import (
    AudioCut, CameraEvent, Course, LongVideoUpload, VideoClip,
)

log = logging.getLogger("teevision.flow")

router = APIRouter(prefix="/api/admin/flow", tags=["admin"],
                   dependencies=[Depends(require_admin)])

# How long a cut is kept before retention may sweep it. Two camera
# angles per swing of every round is bulky and most are never used;
# the clips produced FROM them are not touched by this.
CUT_RETENTION_DAYS = 21

STAGES = ("draft", "final")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── WHAT "BROADCAST" MEANS, ASKED IN ONE PLACE ──────────────────────
#
# TWO COLUMNS SAY IT. `is_highlight` is the Broadcast channel itself --
# the Broadcast page, `/broadcast/channels`, the playlists and
# `/broadcast/next` filter on it and nothing else -- and `broadcast_at`
# is a timestamp this page keeps so it can say WHEN. `broadcast_clip`
# below writes both, but the Production page's button writes only
# `is_highlight`, so a clip promoted over there arrives here with the
# flag set and no time. Reading only the time called those clips
# un-broadcast: the card offered "Broadcast" for something already on
# a clubhouse TV, and the delete guards -- the ones whose whole job is
# "nothing broadcast is deleted by a stray click" -- waved them
# through. So every read asks both, and only the display of the time
# itself needs the time.
def _is_broadcast(c: VideoClip) -> bool:
    return c.broadcast_at is not None or bool(c.is_highlight)


def _broadcast_sql():
    """The same question as `_is_broadcast`, for a query."""
    from sqlalchemy import or_
    return or_(VideoClip.broadcast_at.isnot(None),
               VideoClip.is_highlight.is_(True))


def _clip_row(c: VideoClip, course_name=None, cut_idx=None) -> dict:
    return {
        "id": c.id,
        "hole_number": c.hole_number,
        "course_id": c.course_id,
        "course_name": course_name,
        "captured_at": c.captured_at.isoformat() if c.captured_at else None,
        "url": c.source_url,
        "thumbnail_url": c.thumbnail_url,
        "tracer_url": c.tracer_url,
        "vertical_url": c.vertical_url,
        "long_upload_id": c.long_upload_id,
        "audio_cut_id": c.audio_cut_id,
        # WHICH SWING, not which cut row. The id is a database key and
        # means nothing to the operator; "swing 3 of recording 118" is
        # the fact they are after, and it is the whole reason the link
        # exists. None where the produce path never recorded one --
        # every clip produced before this existed, and any whose index
        # join was refused as unsound.
        "cut_idx": cut_idx,
        "stage": c.stage or "draft",
        "accepted_at": c.accepted_at.isoformat() if c.accepted_at else None,
        "accepted_by": c.accepted_by,
        # THE FACT, THEN THE TIME. A clip promoted from the Production
        # page is broadcast with no `broadcast_at` to show, so the card
        # cannot read the timestamp to decide which button to offer.
        "broadcast": _is_broadcast(c),
        "broadcast_at": (c.broadcast_at.isoformat()
                         if c.broadcast_at else None),
        "participant_id": c.participant_id,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        # When this clip was produced (the flow's stamp, else creation).
        "produced_at": _produced_at(c),
    }


def _produced_at(c) -> str | None:
    """When the clip file was last written (a re-produce rewrites the
    same row, so the row's own stamps only say when it first existed)."""
    try:
        from .admin import CLIPS_DIR
        _u = c.source_url or c.tracer_url or ""
        _f = CLIPS_DIR / Path(str(_u)).name if _u else None
        if _f is not None and _f.exists():
            return datetime.utcfromtimestamp(_f.stat().st_mtime).isoformat()
    except Exception:  # noqa: BLE001
        pass
    _t = c.flow_run_at or c.created_at
    return _t.isoformat() if _t else None


def _cut_frames(k: AudioCut) -> dict:
    """The cut's own seconds, said in frames.

    THE QUESTION THIS ANSWERS. "The produce used impact frame 2009 --
    what did the audio cut say?" There was no way to ask it: the cut
    is recorded in seconds (33.48s) and the produce reports frames
    (f2009), and converting between them needs the recording's frame
    rate and the hole's audio lag, neither of which was anywhere near
    the row. So the two numbers could not be compared, and a produce
    working off a frame the audio never pointed at looked exactly like
    one working off the right frame.

    `peak_frame` is the microphone's peak. `impact_frame` is that less
    the hole's audio lag, which is the frame the produce anchors on
    when the ball's own departure cannot be measured -- so when the
    two agree, the produce used the audio's answer, and when they
    disagree something measured a different one and should say so.

    Empty for a cut recorded before the frame rate was kept, rather
    than guessed at 30 or 60: a frame number off by a factor of two is
    worse than no frame number.
    """
    _fps = float(k.fps or 0.0)
    _pk = k.peak_time_sec
    if _fps <= 0 or _pk is None:
        return {"fps": k.fps, "lag_sec": k.lag_sec,
                "peak_frame": None, "impact_frame": None,
                "lag_frames": None,
                # WITHOUT A FRAME RATE THERE IS NO WINDOW EITHER, and
                # no window means the wizard opens on the whole
                # recording -- which is what it used to do for every
                # cut. Honest degradation for a cut recorded before
                # the frame rate was kept; a window guessed at 30 or
                # 60 would open on the wrong seconds.
                "start_frame": None, "end_frame": None}
    _lag = float(k.lag_sec or 0.0)
    out = {
        "fps": round(_fps, 2),
        "lag_sec": round(_lag, 3),
        "peak_frame": int(round(float(_pk) * _fps)),
        "lag_frames": int(round(_lag * _fps)),
        "impact_frame": int(round(max(0.0, float(_pk) - _lag) * _fps)),
        "start_frame": None, "end_frame": None,
    }
    # ── THE CUT'S OWN WINDOW, IN RECORDING FRAMES ───────────────────
    #
    # So that producing a clip BY HAND from this cut opens on the
    # twelve seconds the cut is of, rather than on the whole
    # recording. On #1915 that was "1–9239" in the frame box: the
    # operator was handed a three-minute video and asked to find a
    # strike in it that the microphone had already located.
    #
    # IN THE RECORDING'S OWN FRAME NUMBERS, not the cut file's. The
    # produce reads the full-resolution source and every frame number
    # on the swing record is an index into it; pointing the wizard at
    # the already-cut MP4 instead would re-encode a re-encode and
    # shift every number by the cut's own start.
    if k.start_sec is not None and k.end_sec is not None:
        out["start_frame"] = max(0, int(round(float(k.start_sec) * _fps)))
        out["end_frame"] = int(round(float(k.end_sec) * _fps))
    return out


def _cut_has_file(fn, index=None) -> bool:
    """Is this cut's footage anywhere -- local disk or the bucket?

    THE DISK HERE IS WIPED BY EVERY DEPLOY. Before the cuts were
    mirrored, "not under CLIPS_DIR" meant gone and the page said so.
    Now it usually means "not pulled back down yet", and the serving
    route fetches it the moment the link is opened -- so a cut in the
    bucket is a cut, and offering its link is right.

    `index` is the (local, bucket) pair from `_source_index`: one
    directory scan and one bucket listing for the whole page. Without
    one, fall back to the disk alone rather than a bucket call per
    row -- a page of forty cuts would be eighty.
    """
    from .admin import CLIPS_DIR

    if not fn:
        return False
    if (CLIPS_DIR / fn).exists():
        return True
    if index is None:
        return False
    _local, _bucket = index
    from ..services import storage
    _key = storage.key_for(fn)
    return _key in _local or _key in _bucket


def _cut_why_no_file(k: AudioCut, which: str, has_green=None,
                     index=None) -> str | None:
    """Why this angle has no link, or None when it has one.

    A DISABLED BUTTON IS NOT AN ANSWER. There are four reasons a cut
    has no footage and the operator's next move is different for every
    one of them -- and the button looked identical for all four, so
    "why do some clips not have the tee angle enabled?" could only be
    answered by reading this file.

      SWEPT. The cuts are scratch -- two angles per swing at a few
      megabytes, every swing of every round -- and they expire after
      CUT_RETENTION_DAYS. The sweep deletes the MP4s and CLEARS the
      columns, deliberately, because a row still holding the name of
      a deleted file offers a link that plays nothing. The ROW is
      kept where a produced clip points at it: which swing of a
      three-minute recording a clip came from is worth a row even
      when the footage is gone.

      NO GREEN CAMERA. A tee-only pair has no green half to cut, which
      is an ordinary state and not a failure.

      THE CUT FAILED. ffmpeg returned nothing for this angle. Logged
      at the time and otherwise invisible.

      GONE FROM DISK. The row names a file that is not there -- a
      hand-cleared folder, a lost volume, a half-finished sweep. The
      worst of the four, because the name alone would have offered a
      link.
    """
    from .admin import CLIPS_DIR

    _fn = k.green_filename if which == "green" else k.tee_filename
    if _fn:
        if _cut_has_file(_fn, index):
            return None
        return ("the file is not on disk any more — the row still names "
                "%s, so this was cleared out from under it rather than "
                "swept" % _fn)
    _exp = k.expires_at
    if _exp is not None and _exp <= _utcnow():
        return ("swept — cuts are scratch and are deleted after %d days. "
                "The row is kept because it records which swing this was."
                % CUT_RETENTION_DAYS)
    if which == "green" and has_green is False:
        return "this recording has no green half — a tee-only pair"
    return ("the %s cut failed when this recording was run — re-run the "
            "flow on it to try again" % which)


def _cut_row(k: AudioCut, base: str, zone_label=None,
             has_green=None, index=None, live_cuts=None) -> dict:
    def _u(fn):
        # ONLY WHERE THE FILE IS ACTUALLY THERE -- on disk OR in the
        # bucket. A URL built from a name whose file is nowhere is a
        # link that 404s, which is worse than no link: it looks like
        # footage. One that is only in the bucket plays: the serving
        # route pulls it down on the first request.
        return (f"{base}/uploads/clips/{fn}"
                if _cut_has_file(fn, index) else None)
    return {
        "id": k.id, "long_upload_id": k.long_upload_id,
        "idx": k.idx, "hole_number": k.hole_number,
        "peak_time_sec": k.peak_time_sec,
        "start_sec": k.start_sec, "end_sec": k.end_sec,
        "detector": k.detector, "trigger_zone": k.trigger_zone,
        # THE NAME, carried alongside the index for the same reason
        # the raw row carries it: "Zone 2" is the rig's count and
        # "middle" is what the operator drew. Passed in rather than
        # looked up: a cut has no camera of its own, and asking per
        # row would be a camera-event query per cut on the page.
        "trigger_zone_label": zone_label,
        # WHETHER THE RECORDING HAS A GREEN HALF AT ALL, which is a
        # different question from whether this CUT's green file is
        # still on disk. The ball-on-green finder reads the
        # RECORDING's green clip and uses the cut only for the
        # seconds to look at, so a cut whose own files were swept can
        # still be asked the question.
        "has_green": (bool(has_green) if has_green is not None
                      else bool(k.green_filename)),
        "ratio": k.ratio, "attack_ms": k.attack_ms,
        **_cut_frames(k),
        "tee_url": _u(k.tee_filename), "green_url": _u(k.green_filename),
        # AND WHY, WHERE THERE IS NONE. See `_cut_why_no_file`.
        "tee_why": _cut_why_no_file(k, "tee", has_green, index),
        "green_why": _cut_why_no_file(k, "green", has_green, index),
        "duration_sec": k.duration_sec, "size_mb": k.size_mb,
        "produced": bool(k.produced), "produce_error": k.produce_error,
        # ...AND WHETHER THAT CLIP IS STILL THERE, which is a
        # different question and the one the delete button needs.
        #
        # `produced` is a plain boolean set when a produce ran. It is
        # not a reference to anything, so nothing ever takes it back:
        # delete the draft it made and the cut keeps claiming one
        # forever. The card then shows a "→ draft" pill with no draft
        # under it, and the cut's delete stays disabled behind a
        # tooltip telling the operator to delete a draft that does
        # not exist. There is no way out of that from the page -- and
        # the delete endpoint itself has never minded, since it
        # unpoints clips rather than deleting them.
        #
        # So ask the clips. Absent the batched set, fall back to the
        # flag, which is what every caller got before.
        "has_live_clip": (bool(k.id in live_cuts) if live_cuts is not None
                          else bool(k.produced)),
        "created_at": k.created_at.isoformat() if k.created_at else None,
        "expires_at": k.expires_at.isoformat() if k.expires_at else None,
    }


@router.get("/active")
def flow_active(db: Session = Depends(get_db)):
    """Every recording being worked on right now, by anybody.

    THE PAGE ONLY EVER ASKED ABOUT ITS OWN WORK. `flow_status` takes
    one recording, and the page called it for the ones IT had started
    -- so a produce another operator (or another tab, or a scheduled
    run) started was invisible here: the card sat there offering
    Produce Clip for a swing already being produced, and the draft
    appeared later with nothing having said it was coming.

    ONE CALL FOR ALL OF IT, because the answer is tiny. Produce
    serialises site-wide -- one heavy job at a time -- so this list is
    almost always a single recording and never more than a handful,
    whatever is on the page. Asking per card would be forty requests a
    tick to learn the same thing.

    TWO SOURCES, because neither alone is the answer:

      THIS PROCESS'S MEMORY (`_debugx_state`) has the stage, the
      counter and the queue depth -- everything worth printing -- and
      knows about the flow runs, which do not touch the row.

      THE ROW (`processing_status`) is the only thing that survives a
      restart and the only thing visible ACROSS instances. A produce
      running on another backend has no entry in this process's
      memory at all, and reading that silence as "nothing is
      happening" is exactly the bug this endpoint exists to fix.
    """
    from .admin import (_debugx_lock, _debugx_state, produce_inflight)

    out: dict[int, dict] = {}

    def _slot(uid):
        return out.setdefault(int(uid), {
            "upload_id": int(uid), "flow_running": False,
            "produce_running": False, "stage": None, "done": None,
            "total": None, "produce_queued": 0, "since": None,
            "known_here": False, "produce_swing": None})

    with _debugx_lock:
        _items = [(k, dict(v or {})) for k, v in _debugx_state.items()]
    # `_run`, NOT `st`: in this file `st.get(...)` means a key off one
    # of the produce's STAGE dicts, and a test holds that convention
    # by checking every such read against what the produce actually
    # writes. This is a run's status blob, which is a different shape.
    for (kind, uid), _run in _items:
        if not _run.get("running"):
            continue
        if kind not in ("flow", "produce", "ascentproduce",
                        "ballscanproduce"):
            continue
        _s = _slot(uid)
        _s["known_here"] = True
        if kind == "flow":
            _s["flow_running"] = True
        else:
            _s["produce_running"] = True
            _s["produce_queued"] = produce_inflight(uid)
            if _run.get("swing") is not None:
                _s["produce_swing"] = _run.get("swing")
        # THE FLOW'S STAGE WINS where both are going: it is the one
        # that moves the whole recording, and its lines are tagged
        # with the column they belong to.
        if _s["stage"] is None or kind == "flow":
            _s["stage"] = _run.get("stage")
            _s["done"] = _run.get("done")
            _s["total"] = _run.get("total")

    try:
        _rows = (db.query(LongVideoUpload.id,
                          LongVideoUpload.processing_started_at)
                 .filter(LongVideoUpload.processing_status == "processing")
                 .all())
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: could not read who is processing (%s)", exc)
        _rows = []
    from .admin import PRODUCE_STALE_SEC, CLIPS_DIR
    # Recordings with a save still waiting in this server's queue are
    # alive. One with nothing live and nothing queued is dead after a
    # short grace, not the full stale window (a deploy kills in-flight
    # produces, and 15 minutes of "producing" for nothing looks hung).
    try:
        from ..services import produce_queue as _pq
        _queued = {int(r["upload_id"]) for r in _pq.pending(CLIPS_DIR)}
    except Exception:  # noqa: BLE001
        _queued = None
    for _uid, _at in _rows:
        # A row claiming to be processing with nothing live here and
        # past the stale window is a dead run (restart/deploy mid-run),
        # not a produce on another backend. Release it.
        _age = ((datetime.utcnow() - _at).total_seconds()
                if _at else None)
        if (int(_uid) not in out and (
                _age is None or _age >= PRODUCE_STALE_SEC
                or (_queued is not None and int(_uid) not in _queued
                    and _age >= 120.0))):
            try:
                _r = db.get(LongVideoUpload, _uid)
                if _r is not None and _r.processing_status == "processing":
                    _r.processing_status = "failed"
                    _r.processing_completed_at = datetime.utcnow()
                    _r.last_error = (
                        "the produce that claimed this upload is no longer "
                        "running — the worker was most likely restarted or "
                        "deployed over mid-run. Nothing was produced. Press "
                        "Produce to run it again.")
                    db.commit()
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                log.warning("flow: could not release stalled %s (%s)",
                            _uid, exc)
            continue
        _s = _slot(_uid)
        _s["produce_running"] = True
        _s["since"] = _at.isoformat() if _at else None
        if _s["stage"] is None:
            # NOT "Queued": this process has no idea what stage it is
            # on, and guessing one would be a made-up answer. Say the
            # true thing -- it is being produced somewhere else.
            _s["stage"] = "producing on another backend"
    return {"active": sorted(out.values(),
                             key=lambda d: d["upload_id"])}


@router.get("/counts")
def flow_counts(day: str = "", zone: int = -1, course_id: int = 0,
                db: Session = Depends(get_db)):
    """What is in each tab, and in what unit.

    FILTERED THE SAME WAY THE COLUMNS ARE. A header reading "1560
    RECORDINGS" over a column showing one day's four is two numbers
    about different things, and the big one is the one that gets
    believed.

    `unit` travels with every number because the strip mixes two of
    them: a recording holding four swings is one row in `raw` and four
    in `draft`. Without it the tabs look like a funnel that loses
    things.
    """
    _ids = _flow_filter(db, course_id, day, zone)
    _raw_q = db.query(LongVideoUpload.id, LongVideoUpload.tee_filename)
    _cut_q = db.query(func.count(AudioCut.id))
    if _ids is not None:
        _raw_q = _raw_q.filter(LongVideoUpload.id.in_(_ids))
        _cut_q = _cut_q.filter(AudioCut.long_upload_id.in_(_ids))
    # COUNTED THE WAY THE COLUMN SHOWS IT, footage included. A header
    # reading 1560 over a list that hides every recording whose video
    # is gone is the same contradiction as one reading 1560 over a
    # single day -- and the big number is the one that gets believed.
    _l, _b = _source_index()
    n_raw = sum(1 for _, _fn in _raw_q.all() if _have_source(_fn, _l, _b))
    n_cuts = _cut_q.scalar() or 0
    # COUNTED THE SAME WAY THE COLUMNS SHOW IT. The clip columns show
    # only what this flow produced; a header counting all thousand
    # clips in the database over a column holding two is a number that
    # contradicts the thing underneath it.
    q = db.query(VideoClip).filter(VideoClip.flow_run_at.isnot(None))
    if _ids is not None:
        q = q.filter(VideoClip.long_upload_id.in_(_ids))
    # ── APPROVED CLIPS ARE STILL PRODUCED CLIPS ─────────────────
    #
    # This counted only the UNAPPROVED ones, which matched a column
    # that emptied as each clip was approved -- so a row whose swing
    # had gone all the way through read "1 cut · 0 drafts · 1 final",
    # as if the draft had never existed and the final had come from
    # nowhere. Approving is not un-producing. The column keeps the
    # tile and this counts it, so the row reads left to right as the
    # thing it is: a progression, where later stages are subsets of
    # earlier ones rather than places a clip moves away to.
    #
    # THE NUMBERS ACROSS THE STRIP STILL DO NOT ADD UP, and never
    # did: raw counts recordings, cuts counts cuts, and one recording
    # holding four swings is one row in `raw` and four in `draft`.
    # `final` being a subset of `draft` is the same kind of fact.
    n_draft = q.filter((VideoClip.stage == "draft")
                       | (VideoClip.stage.is_(None))
                       | (VideoClip.stage == "final")).count()
    n_final = q.filter(VideoClip.stage == "final").count()
    n_bcast = q.filter(_broadcast_sql()).count()
    return {
        "tabs": [
            {"key": "raw", "label": "Raw recordings", "unit": "recordings",
             "count": n_raw,
             "detail": "what a camera pair uploaded, before anything was cut"},
            {"key": "cuts", "label": "Audio cuts", "unit": "cuts",
             "count": n_cuts,
             "detail": "swing-sized pieces, both angles, nothing drawn on "
                       "them"},
            {"key": "draft", "label": "Draft produced", "unit": "clips",
             "count": n_draft,
             "detail": "produced automatically — nobody has looked yet"},
            {"key": "final", "label": "Final produced", "unit": "clips",
             "count": n_final,
             "detail": "an administrator looked and accepted it"},
            {"key": "broadcast", "label": "Broadcast", "unit": "clips",
             "count": n_bcast,
             "detail": "went out, from draft or from final"},
        ],
        # SAID ONCE, HERE, rather than left for somebody to notice the
        # numbers do not subtract.
        "note": "Recordings and cuts are not clips: one recording can "
                "hold four swings and become four clips, so these "
                "counts are not a funnel and are not meant to add up.",
    }


@router.get("/clips")
def flow_clips(stage: str = "draft", broadcast: str = "",
               course_id: int = 0, limit: int = 60, offset: int = 0,
               flow_only: int = 1, upload_id: int = 0,
               day: str = "", zone: int = -1,
               db: Session = Depends(get_db)):
    """Clips in one stage. `broadcast` filters on the independent fact.

    `flow_only` (the default) shows ONLY what this flow produced.

    WHY THAT IS THE DEFAULT. There are a thousand clips in this
    database from every pipeline the console has ever had, and a
    column headed "Draft produced" that opens full of them says
    nothing about the flow and buries the two clips somebody is
    actually looking at. A clip produced through here carries the cut
    it came from; nothing else does.
    """
    q = db.query(VideoClip)
    if upload_id:
        q = q.filter(VideoClip.long_upload_id == upload_id)
    # The same filter the raw column gets. See `_flow_filter`.
    _ids = _flow_filter(db, course_id, day, zone)
    if _ids is not None:
        q = q.filter(VideoClip.long_upload_id.in_(_ids))
    if flow_only:
        # THE FLOW STAMP, NOT THE SWING LINK. Filtering on the cut id
        # hid every clip whose swing could not be identified -- which
        # is exactly the clip an operator most wants to look at.
        q = q.filter(VideoClip.flow_run_at.isnot(None))
    if stage == "broadcast":
        q = q.filter(_broadcast_sql())
    elif stage == "draft":
        # NULL IS DRAFT. Every clip produced before this column existed
        # has one, and treating those as "no stage" would empty the tab
        # that is supposed to hold everything nobody has looked at.
        q = q.filter((VideoClip.stage == "draft")
                     | (VideoClip.stage.is_(None)))
    elif stage in STAGES:
        q = q.filter(VideoClip.stage == stage)
    else:
        raise HTTPException(400, "stage must be draft, final or broadcast")
    if broadcast == "1":
        q = q.filter(_broadcast_sql())
    elif broadcast == "0":
        q = q.filter(~_broadcast_sql())
    if course_id:
        q = q.filter(VideoClip.course_id == course_id)
    rows = (q.order_by(VideoClip.captured_at.desc())
            .offset(max(0, offset)).limit(max(1, min(200, limit))).all())
    names = {c.id: c.name for c in db.query(Course).all()}
    # One query for the page, not one per clip.
    cut_ids = [c.audio_cut_id for c in rows if c.audio_cut_id]
    # THE WHOLE ROW, NOT JUST THE INDEX. The draft's card has to be
    # able to say what the AUDIO thought the impact frame was, beside
    # the frame the produce used -- "it identified 2009 instead of
    # 1920, what did the audio cut say?" was unanswerable from this
    # page, and the answer decides whether the produce is wrong or the
    # thing that measured a different frame is.
    _cuts = (db.query(AudioCut).filter(AudioCut.id.in_(cut_ids)).all()
             if cut_ids else [])
    idxs = {k.id: k.idx for k in _cuts}
    _cut_by_id = {k.id: k for k in _cuts}
    # ── WHICH FRAMES EACH DRAFT WAS CUT FROM ───────────────────────
    #
    # The clip's own record of the window it covers and the impact it
    # is a record of. Put on the card because "did the produce cut the
    # right seconds?" was otherwise answerable only by opening the
    # edit wizard and reading a scrubber against a panel -- which is
    # how a clip cut around another swing's ascent went unnoticed
    # through several runs.
    _ups = {r.long_upload_id for r in rows if r.long_upload_id}
    _sw_by_clip: dict = {}
    if _ups:
        for _u in (db.query(LongVideoUpload)
                   .filter(LongVideoUpload.id.in_(_ups)).all()):
            for _sw in ((_u.edit_metrics or {}).get("swings") or []):
                _cid = _sw.get("clip_id")
                if _cid is not None:
                    _sw_by_clip[int(_cid)] = _sw
    out = []
    for c in rows:
        _r = _clip_row(c, names.get(c.course_id), idxs.get(c.audio_cut_id))
        _sw = _sw_by_clip.get(c.id) or {}
        _r["cut_frames"] = ([_sw.get("start_frame"), _sw.get("end_frame")]
                            if _sw.get("start_frame") is not None else None)
        _r["impact_frame"] = _sw.get("impact_frame")
        # WHERE THAT FRAME CAME FROM -- measured off the ball, or the
        # audio peak less the lag. Two different kinds of evidence
        # that looked identical on screen.
        _r["impact_from"] = _sw.get("impact_from")
        # ── AND WHAT THE AUDIO SAID, FOR COMPARISON ─────────────────
        _k = _cut_by_id.get(c.audio_cut_id)
        _kf = _cut_frames(_k) if _k is not None else {}
        _r["audio_impact_frame"] = _kf.get("impact_frame")
        _r["audio_peak_sec"] = getattr(_k, "peak_time_sec", None)
        _r["audio_lag_sec"] = _kf.get("lag_sec")
        _r["fps"] = _kf.get("fps")
        # ONE SENTENCE, ONLY WHEN THEY DIFFER. Agreement needs no
        # words; a gap of 89 frames is a second and a half of golf
        # swing and is the whole story of the clip.
        _r["impact_differs"] = None
        _ai, _pi = _r["audio_impact_frame"], _sw.get("impact_frame")
        if _ai is not None and _pi is not None and int(_ai) != int(_pi):
            _d = int(_pi) - int(_ai)
            _r["impact_differs"] = (
                "the audio put the strike at f%d; this was produced from "
                "f%d, %d frame%s %s (%.2fs) — %s"
                % (_ai, _pi, abs(_d), "" if abs(_d) == 1 else "s",
                   "later" if _d > 0 else "earlier",
                   abs(_d) / float(_kf.get("fps") or 30.0),
                   str(_sw.get("impact_from")
                       or "nothing on the swing says where f%d came from"
                       % _pi)))
        # A DRAFT WITH NO LINE ON IT, and why. The clip is cut from
        # the audio impact whether or not a ball was found in the sky;
        # saying which is which is what stops a tracerless draft
        # reading as a tracer that failed.
        _r["no_tracer"] = _sw.get("no_tracer")
        # THE CONTRADICTION, ON THE CARD. Worked out here rather than
        # read off the record: a flag the produce stamped only appears
        # on clips produced since it existed, and the clip somebody is
        # staring at is usually an older one.
        _i, _lo, _hi = (_sw.get("impact_frame"), _sw.get("start_frame"),
                        _sw.get("end_frame"))
        _r["frames_disagree"] = None
        if _i is not None and _lo is not None and _hi is not None:
            if not (int(_lo) <= int(_i) <= int(_hi)):
                _r["frames_disagree"] = (
                    "cut f%d–f%d, which does not contain its own impact "
                    "at f%d" % (int(_lo), int(_hi), int(_i)))
        out.append(_r)
    # The day and group each clip belongs to, worked out over the page
    # that is being shown. Said once, on the server, because a second
    # implementation of "which group is this" in the browser is a
    # second answer to it.
    assign_groups(out)
    return {"stage": stage, "offset": offset, "limit": limit,
            "flow_only": bool(flow_only), "clips": out}


@router.get("/cuts")
def flow_cuts(upload_id: int = 0, produced: str = "", limit: int = 80,
              offset: int = 0, day: str = "", zone: int = -1,
              course_id: int = 0, db: Session = Depends(get_db)):
    """The swing-sized cuts, newest first.

    `produced=0` is the interesting filter: a cut nothing was made
    from is either a swing the producer failed on or a sound that was
    never a swing, and neither is visible in a list of produced clips.
    """
    from ..config import settings
    q = db.query(AudioCut)
    if upload_id:
        q = q.filter(AudioCut.long_upload_id == upload_id)
    # ── THE PAGE'S FILTER, NOT JUST THE RAW COLUMN'S ────────────────
    #
    # The four columns are four requests, and a day applied to only
    # the first of them is how a page says "No recordings" over three
    # columns full of other days' work.
    _ids = _flow_filter(db, course_id, day, zone)
    if _ids is not None:
        q = q.filter(AudioCut.long_upload_id.in_(_ids))
    if produced == "1":
        q = q.filter(AudioCut.produced.is_(True))
    elif produced == "0":
        q = q.filter(AudioCut.produced.is_(False))
    rows = (q.order_by(AudioCut.created_at.desc(), AudioCut.idx.asc())
            .offset(max(0, offset)).limit(max(1, min(200, limit))).all())
    base = settings.app_base_url
    # ── ONE ZONE LOOKUP PER RECORDING, NOT PER CUT ──────────────────
    #
    # A cut has no camera of its own; its zone name comes from the
    # recording's camera event. Four cuts of one recording asking
    # separately is four identical queries for one answer.
    from .admin import _trigger_zone_label
    _labels: dict = {}
    # WHETHER THE RECORDING HAD A GREEN HALF AT ALL. A tee-only pair
    # has no green to cut, which is an ordinary state -- and without
    # this the cut row cannot tell it from a green cut that failed.
    _greens: dict = {}
    for _uid in {k.long_upload_id for k in rows if k.long_upload_id}:
        _up = db.get(LongVideoUpload, _uid)
        if _up is None:
            continue
        _greens[_uid] = bool(getattr(_up, "green_filename", None))
        try:
            _labels[_uid] = _trigger_zone_label(db, _up)
        except Exception:  # noqa: BLE001
            _labels[_uid] = None
    # ONE SCAN AND ONE BUCKET LISTING FOR THE WHOLE PAGE. See
    # `_cut_has_file`: the alternative is two bucket questions per row.
    _index = _source_index()
    # WHICH CUTS STILL HAVE A CLIP POINTING AT THEM. One query for the
    # page rather than one per row; see `has_live_clip` in `_cut_row`
    # for why the stored `produced` flag cannot answer this.
    _live: set = set()
    _ids = [k.id for k in rows]
    if _ids:
        try:
            _live = {_c for (_c,) in db.query(VideoClip.audio_cut_id)
                     .filter(VideoClip.audio_cut_id.in_(_ids)).all()
                     if _c is not None}
        except Exception as exc:  # noqa: BLE001
            # Fall back to the flag rather than claim every cut is
            # free to delete.
            log.warning("flow: could not read which cuts still have "
                        "clips (%s)", exc)
            _live = None
    return {"offset": offset, "limit": limit,
            "cuts": [_cut_row(k, base, _labels.get(k.long_upload_id),
                              _greens.get(k.long_upload_id), _index, _live)
                     for k in rows]}


@router.post("/clips/{clip_id}/accept")
def accept_clip(clip_id: int, by: str = Form(""),
                db: Session = Depends(get_db)):
    """Move a draft to final: a person looked at it and says it is good."""
    c = db.get(VideoClip, clip_id)
    if not c:
        raise HTTPException(404, "clip not found")
    c.stage = "final"
    c.accepted_at = _utcnow()
    c.accepted_by = (by or "").strip()[:120] or None
    db.commit()
    log.info("flow: clip %s accepted%s", clip_id,
             " by %s" % c.accepted_by if c.accepted_by else "")
    return _clip_row(c)


@router.post("/clips/{clip_id}/unaccept")
def unaccept_clip(clip_id: int, db: Session = Depends(get_db)):
    """Back to draft. Accepting is a judgement and judgements change.

    The broadcast timestamp is NOT cleared: whether it went out is a
    fact about the past and un-accepting cannot unsend it.
    """
    c = db.get(VideoClip, clip_id)
    if not c:
        raise HTTPException(404, "clip not found")
    c.stage = "draft"
    c.accepted_at = None
    c.accepted_by = None
    db.commit()
    return _clip_row(c)


@router.post("/clips/{clip_id}/broadcast")
def broadcast_clip(clip_id: int, on: bool = Form(True),
                   db: Session = Depends(get_db)):
    """Put a clip on the Broadcast channel, from whatever stage it is in.

    DELIBERATELY NOT A STAGE CHANGE. A draft that goes out is still a
    draft nobody has approved, and recording it as "final" would lose
    that distinction for good.

    BOTH COLUMNS, because the word "broadcast" is written down twice in
    this database and only one of the two is read by anything a viewer
    can see. `is_highlight` IS the Broadcast channel: the Broadcast
    page's list, `/broadcast/channels`, every channel playlist and
    `/broadcast/next` all filter on it and on nothing else.
    `broadcast_at` is this page's own record of WHEN it went out, and
    the delete guards below are the only other things that read it.

    FOR A WHILE THIS ENDPOINT SET ONLY `broadcast_at`. Pressing
    Broadcast here therefore did nothing whatsoever outside this page:
    the button changed to "un-broadcast", the strip's broadcast count
    went up, the clip was protected from deletion -- every signal an
    operator gets said it had gone out -- and it never appeared on a
    channel, a playlist or a clubhouse TV, because nothing downstream
    has ever looked at that column. About a hundred clips were
    broadcast into that silence before anybody noticed, which is the
    whole shape of the failure: it read exactly like a result.

    The Production page's own Broadcast button (admin
    `/clips/{id}/broadcast`) sets `is_highlight`, which is why the same
    press worked there and not here.
    """
    c = db.get(VideoClip, clip_id)
    if not c:
        raise HTTPException(404, "clip not found")
    c.broadcast_at = _utcnow() if on else None
    c.is_highlight = bool(on)
    db.commit()
    return _clip_row(c)


def record_cut(db, *, upload, idx, peak_time_sec=None, start_sec=None,
               end_sec=None, detector=None, zone=None, ratio=None,
               attack_ms=None, tee_filename=None, green_filename=None,
               duration_sec=None, size_mb=None, fps=None,
               lag_sec=None) -> AudioCut | None:
    """Keep one swing-sized cut. Never raises.

    IDEMPOTENT ON (upload, idx), because a recording gets re-cut
    whenever somebody changes a gate and a second row per re-run would
    turn the tab into a history of experiments rather than a list of
    swings.

    A failure here must not cost the cut itself: the MP4 is already on
    disk and the produce that follows does not depend on this row.
    """
    try:
        k = (db.query(AudioCut)
             .filter(AudioCut.long_upload_id == upload.id,
                     AudioCut.idx == int(idx))
             .one_or_none())
        if k is None:
            k = AudioCut(long_upload_id=upload.id, idx=int(idx))
            db.add(k)
        # ── SUPPLIED WINS; ABSENT LEAVES WHAT WAS THERE ─────────────
        #
        # PATCH SEMANTICS, because this is an upsert from partial
        # information. Assigning every field unconditionally meant a
        # caller that merely did not know the tee box ERASED the one
        # already recorded — the same shape as the bug in
        # `_d3_save_swing`, where an absent value and a deliberate
        # clearance were the same statement and a run that knew less
        # than the last one silently destroyed what it knew.
        #
        # A value that genuinely changes is still supplied, so it
        # still wins. Only silence is treated as silence.
        k.course_id = getattr(upload, "course_id", None) or k.course_id
        for _f, _v in (("peak_time_sec", peak_time_sec),
                       ("start_sec", start_sec), ("end_sec", end_sec),
                       ("trigger_zone", zone), ("ratio", ratio),
                       ("attack_ms", attack_ms),
                       ("duration_sec", duration_sec),
                       ("size_mb", size_mb),
                       # AS THEY WERE WHEN THE CUT WAS MADE. Kept on the
                       # row rather than resolved on read, so changing
                       # the hole's lag tomorrow does not rewrite what
                       # this cut was made with -- which is the only way
                       # "the lag was 0.15s then and is 0.30s now" can
                       # be told from "the lag has always been 0.30s".
                       ("fps", fps), ("lag_sec", lag_sec),
                       ("tee_filename", tee_filename),
                       ("green_filename", green_filename)):
            if _v is not None:
                setattr(k, _f, _v)
        if detector:
            k.detector = str(detector)[:24]
        k.expires_at = _utcnow() + timedelta(days=CUT_RETENTION_DAYS)
        db.commit()
        return k
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("flow: could not record the cut for upload %s idx %s: %s",
                    getattr(upload, "id", None), idx, exc)
        return None


def link_produced_cut(db, *, upload, idx, clip, start_sec=None, end_sec=None,
                      detector=None, zone=None) -> AudioCut | None:
    """Tie a produced clip back to the swing it was cut from. Never raises.

    Called from the produce path, which is the only place that knows
    both halves of the fact. Two things follow from it: the cuts tab
    can answer "what did nothing get made from?", which is the whole
    reason that tab exists, and a produced clip can say which swing of
    a three-minute recording it is rather than only which recording.

    THE INDEX JOIN IS CHECKED, NOT ASSUMED. `idx` is the swing's slot
    in edit_metrics; the cuts were keyed on the audio window that found
    the swing. Those are the same number because the swings are built
    from the windows -- but if they ever drift apart, linking anyway
    would hand the operator a clip labelled with another swing's tee
    box and time, which reads exactly like a correct answer. So when a
    stored cut's peak sits outside the window this clip was produced
    from, the mismatch is logged and NOTHING is linked. An empty cuts
    column is a visible gap; a wrong one is not.
    """
    try:
        k = (db.query(AudioCut)
             .filter(AudioCut.long_upload_id == upload.id,
                     AudioCut.idx == int(idx))
             .one_or_none())
        if (k is not None and k.peak_time_sec is not None
                and start_sec is not None and end_sec is not None):
            # A one-second margin, because the produce window is
            # derived from the launch frame and the cut window from the
            # audio peak: they are built differently and are not
            # required to agree to the frame.
            lo, hi = float(start_sec) - 1.0, float(end_sec) + 1.0
            if not (lo <= float(k.peak_time_sec) <= hi):
                log.warning(
                    "flow: NOT linking upload %s swing %s to cut %s -- the "
                    "cut's peak is at %.2fs but the clip was produced from "
                    "%.2fs..%.2fs. The swing slots and the audio windows "
                    "have drifted apart; the cuts tab will show this swing "
                    "as unproduced rather than name the wrong one.",
                    upload.id, idx, k.id, float(k.peak_time_sec),
                    float(start_sec), float(end_sec))
                # ── AND THE REASON GOES ON THE SWING'S OWN CARD ───
                #
                # The log line above is unreadable from a golf course.
                # The cut card already prints `produce_error` in red,
                # and this cut -- the slot's own -- is exactly where
                # "a clip was made for this swing and could not be
                # placed on it" belongs. Without it the operator sees
                # a NO CLIP card beside a run that reported success,
                # which is the contradiction that cost this whole
                # chase.
                try:
                    k.produce_error = (
                        "A clip WAS produced for this swing and could not "
                        "be filed under it: this cut's strike is at %.2fs "
                        "but the clip was cut from %.2fs–%.2fs, so the "
                        "produce did not take its footage from this swing. "
                        "The swing slots and the audio windows have drifted "
                        "apart on this recording. Open “show work” on the "
                        "recording to see where that clip ended up."
                        % (float(k.peak_time_sec), float(start_sec),
                           float(end_sec)))
                    db.commit()
                except Exception as _ex:  # noqa: BLE001
                    db.rollback()
                    log.warning("flow: could not record the refusal on "
                                "cut %s: %s", getattr(k, "id", None), _ex)
                return None
        k = record_cut(db, upload=upload, idx=idx, start_sec=start_sec,
                       end_sec=end_sec, detector=detector, zone=zone,
                       duration_sec=(round(float(end_sec) - float(start_sec), 2)
                                     if start_sec is not None
                                     and end_sec is not None else None))
        if k is None:
            return None
        k.produced = True
        k.produce_error = None
        if clip is not None and getattr(clip, "id", None) is not None:
            clip.audio_cut_id = k.id
        db.commit()
        return k
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("flow: could not link upload %s swing %s to its cut: %s",
                    getattr(upload, "id", None), idx, exc)
        return None


# ── COLUMN 1: THE RAW RECORDINGS ───────────────────────────────────

def _green_delta_fields(db, row) -> dict:
    """The tee->green offset and where it came from. Never raises."""
    if not getattr(row, "green_filename", None):
        return {}
    try:
        from .admin import _d3_green_delta_sec
        _d, _src = _d3_green_delta_sec(db, row)
        return {"green_delta_sec": round(float(_d), 2),
                "green_delta_source": str(_src)}
    except Exception as exc:  # noqa: BLE001
        log.debug("flow: no green delta for upload %s: %s", row.id, exc)
        return {}


def _gap_fields(db, row) -> dict:
    """How much footage each file is missing, and in how many stretches.

    The ring records one-second segments and the extract concatenates
    them, so a segment it never wrote leaves no trace: the file closes
    over the hole and runs contiguously. That is the choppiness an
    operator sees, and it is the same thing that walks a green cut off
    the strike -- the cut is placed by converting a tee second into a
    green one, and a hole breaks the conversion.

    Reported next to the offset for exactly that reason: a wrong-
    looking offset and a holed recording are the two ways a green cut
    goes wrong, and telling them apart used to mean reading the Pi's
    logs. Absent keys mean nobody measured; zero means measured and
    clean. Never raises.
    """
    try:
        from .admin import _d3_gap_maps
        from ..services.timeline import total_missing
        _t, _g = _d3_gap_maps(db, row)
    except Exception as exc:  # noqa: BLE001
        log.debug("flow: no gap maps for upload %s: %s", row.id, exc)
        return {}
    out: dict = {}
    if _t is not None:
        out["tee_missing_sec"] = total_missing(_t)
        out["tee_gap_count"] = len(_t)
    if _g is not None:
        out["green_missing_sec"] = total_missing(_g)
        out["green_gap_count"] = len(_g)
    return out


def _raw_row(db, row, info_of) -> dict:
    """One recording, with what the operator needs to judge it.

    Capture time, how long it runs, which tee box fired it, and both
    angles — the two files are the thing being looked at, so they are
    URLs the console's own viewer can open rather than a download.
    """
    from .admin import _clip_url_for, _trigger_zone, _trigger_zone_label

    _tee, _green = None, None
    try:
        _tee = _clip_url_for(row.tee_filename)
        _green = _clip_url_for(row.green_filename)
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: no url for upload %s: %s", row.id, exc)
    _zone = None
    _zone_label = None
    try:
        _zone = _trigger_zone(db, row)
        # THE NAME, NOT JUST THE INDEX. "Zone 2" is the rig's count;
        # the operator drew the box and typed "middle" on it.
        _zone_label = _trigger_zone_label(db, row, _zone)
    except Exception:  # noqa: BLE001
        pass
    return {
        "id": row.id,
        "trigger_zone_label": _zone_label,
        "course_id": row.course_id,
        "hole_number": getattr(row, "hole_number", None),
        "captured_at": (row.base_captured_at.isoformat()
                        if row.base_captured_at else None),
        "duration_sec": info_of(row),
        "trigger_zone": _zone,
        "tee_url": _tee,
        "green_url": _green,
        "has_green": bool(row.green_filename),
        "processing_status": row.processing_status,
        # ── THE OFFSET EVERY GREEN CUT IS RECKONED FROM ────────────
        #
        # `green_time = tee_time - delta`, so this one number decides
        # where every green cut on this recording lands. When it is
        # wrong the cut is wrong by exactly that much, and until now
        # the only place it appeared was inside the edit wizard, one
        # recording at a time -- so "the green cuts are inconsistent"
        # could not be checked against the thing that makes them
        # inconsistent.
        #
        # On the row, next to the recording, where a bad one can be
        # spotted by reading down the column.
        **_green_delta_fields(db, row),
        **_gap_fields(db, row),
        # WHETHER THERE IS WORK TO SHOW, and when it was done. The
        # report itself is not sent with the list -- it is the biggest
        # thing on the row and nobody is reading it until they ask --
        # so the button appears on this and fetches on click.
        "produce_report_at": (row.produce_report_at.isoformat()
                              if row.produce_report_at else None),
    }


def _source_index():
    """Every file name that exists, locally or in the bucket.

    TWO CHEAP CALLS FOR THE WHOLE TABLE, and that is the whole point.
    `_local_tee` rehydrates from object storage before answering, which
    is right for one recording and ruinous for fifteen hundred: asking
    it per row to find out whether a file is there would try to
    DOWNLOAD every clip on the course.

    One directory scan and one bucket listing answer the same question
    for every row at once. A name in either place is a recording that
    can still be worked on -- the disk is ephemeral here and a clip
    that is only in the bucket is pulled back the moment anything
    needs it.

    Returns (local names, bucket names). Either may be empty: no
    bucket configured, or a listing that failed. A failure must not
    make the page claim the footage is gone, so a caller treats an
    empty bucket set as "the bucket could not be asked" and leans on
    the local set -- see `_have_source`.
    """
    import os

    from ..services import storage
    from .admin import CLIPS_DIR

    _local: set = set()
    try:
        with os.scandir(CLIPS_DIR) as _it:
            for _e in _it:
                if _e.is_file():
                    _local.add(_e.name)
    except OSError as exc:
        log.warning("flow: could not list %s (%s)", CLIPS_DIR, exc)
    # AND THE CUTS, which live one level down and are named with their
    # folder on the row (`_flowcuts/flowcut-1406-00-tee.mp4`). Indexed
    # under that same name, so a lookup is the row's own value.
    for _sub_name in storage.MIRRORED_SUBDIRS:
        try:
            with os.scandir(CLIPS_DIR / _sub_name) as _it:
                for _e in _it:
                    if _e.is_file():
                        _local.add("%s/%s" % (_sub_name, _e.name))
        except OSError:
            continue
    _bucket: set = set()
    try:
        _bucket = storage.list_names() or set()
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: could not list the bucket (%s)", exc)
    return _local, _bucket


def _have_source(name, local: set, bucket: set) -> bool:
    """Is this recording's video actually anywhere?

    A row whose source is gone is a row nothing can be done with: no
    cut, no produce, no angle to open. It used to sit in the list
    showing "—" for its duration and two dead buttons, which reads as
    a recording waiting to be worked on.

    LOCAL *OR* BUCKET. The disk is wiped on every deploy here, so "not
    under CLIPS_DIR" is not "gone" -- it is the normal state of
    anything older than the last restart.
    """
    if not name:
        return False
    _base = Path(name).name
    return _base in local or _base in bucket


def _day_bounds_utc(day: str):
    """A local calendar day, as the half-open UTC range it covers.

    THE COLUMN IS NAIVE UTC AND THE DAY WANTED IS LOCAL, and the first
    version of this filtered in Python AFTER the page had been taken,
    which is the bug this exists to fix: with 1560 recordings and a
    page of 40, choosing any day older than the newest forty found
    nothing -- while the dropdown went on offering it, because the
    dropdown is built from the whole table.

    So the day has to narrow the QUERY, and that means arithmetic
    rather than a string comparison. `zoneinfo` resolves the offset
    for that date, so the two days a year that are 23 or 25 hours long
    come out right without this having to know about them.

    Returns (lo, hi) as naive UTC, half-open, or None when the date
    cannot be read.
    """
    # A TIME WINDOW, "<iso>/<iso>" in UTC, for links that know roughly
    # when a swing happened (Player ID -> the flow). Carried in the same
    # `day` parameter so every endpoint that takes the filter takes this.
    if "/" in (day or ""):
        try:
            from datetime import datetime as _dt
            _a, _b2 = (x.strip() for x in day.split("/", 1))
            _lo = _dt.fromisoformat(_a.replace("Z", "+00:00"))
            _hi = _dt.fromisoformat(_b2.replace("Z", "+00:00"))
            _lo = _lo.astimezone(timezone.utc).replace(tzinfo=None) if _lo.tzinfo else _lo
            _hi = _hi.astimezone(timezone.utc).replace(tzinfo=None) if _hi.tzinfo else _hi
            return (_lo, _hi) if _hi > _lo else None
        except Exception as exc:  # noqa: BLE001
            log.warning("flow: could not read the window %r (%s)", day, exc)
            return None
    try:
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo
        _z = ZoneInfo(GROUP_TZ)
        _d = _dt.strptime(day, "%Y-%m-%d").date()
        _lo = _dt.combine(_d, _dt.min.time(), tzinfo=_z)
        _hi = _lo + timedelta(days=1)
        return (_lo.astimezone(timezone.utc).replace(tzinfo=None),
                _hi.astimezone(timezone.utc).replace(tzinfo=None))
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: could not read the day %r (%s)", day, exc)
        return None


def _zone_upload_ids(db, q):
    """Every upload in `q`, keyed by the trigger zone it fired on.

    TWO QUERIES, NOT ONE PER ROW. The zone lives on the camera event
    behind the upload, and asking per upload is a query per recording
    -- fifteen hundred of them on this course.
    """
    _pairs = q.with_entities(LongVideoUpload.id,
                             LongVideoUpload.camera_event_id).all()
    _ev_ids = {e for _, e in _pairs if e}
    _zone_of: dict = {}
    if _ev_ids:
        for _eid, _d in (db.query(CameraEvent.id, CameraEvent.trigger_detail)
                         .filter(CameraEvent.id.in_(_ev_ids)).all()):
            if isinstance(_d, dict) and _d.get("zone") is not None:
                try:
                    _zone_of[_eid] = int(_d["zone"])
                except (TypeError, ValueError):
                    continue
    out: dict = {}
    for _uid, _eid in _pairs:
        _z = _zone_of.get(_eid)
        if _z is None:
            continue
        out.setdefault(_z, []).append(_uid)
    return out


def _flow_filter(db, course_id: int = 0, day: str = "", zone: int = -1):
    """The recordings a day and a tee box select, or None for no filter.

    ONE ANSWER FOR THE WHOLE PAGE. The raw column, the cuts, the
    drafts, the finals and the counts in the header are five separate
    requests, and a filter applied to only the first of them is how a
    page ends up saying "No recordings" above three columns full of
    other days' work -- with a cell reading "#1896 — not on this page
    of recordings" to explain it.

    Returns a list of upload ids, or None when nothing is filtered.
    An EMPTY LIST is a real answer and means "that day has none",
    which is not the same as None and must not be collapsed into it.
    """
    _day = (day or "").strip()
    _zone = int(zone) if zone is not None else -1
    if not _day and _zone < 0:
        return None
    q = db.query(LongVideoUpload)
    if course_id:
        q = q.filter(LongVideoUpload.course_id == course_id)
    if _day:
        _b = _day_bounds_utc(_day)
        if _b is None:
            return []
        q = q.filter(LongVideoUpload.base_captured_at >= _b[0],
                     LongVideoUpload.base_captured_at < _b[1])
    if _zone < 0:
        return [r[0] for r in q.with_entities(LongVideoUpload.id).all()]
    return list(_zone_upload_ids(db, q).get(_zone, []))


@router.get("/raw")
def flow_raw(course_id: int = 0, limit: int = 40, offset: int = 0,
             day: str = "", zone: int = -1,
             db: Session = Depends(get_db)):
    """The recordings this flow can be started on, newest first.

    `day` is a date in the COURSE'S OWN DAY (YYYY-MM-DD), not UTC --
    the same reckoning the groups use. A swing at 19:30 Central is the
    25th in UTC and the 24th to everybody who was standing there, so
    filtering on the UTC date splits one evening across two days.

    `zone` is a stored trigger-zone INDEX, counting from 0, which is
    what the column prints beside its name.

    `days` comes back with every page: the dropdown cannot be built
    from the rows on screen, because the rows on screen are the ones
    the filter already let through.
    """
    from .admin import _local_tee

    q = db.query(LongVideoUpload)
    if course_id:
        q = q.filter(LongVideoUpload.course_id == course_id)
    # ── EVERY DAY THERE IS A RECORDING FOR, BEFORE FILTERING ────────
    #
    # One cheap column read over the whole table rather than a page of
    # it: a dropdown built from the current page offers only the days
    # that page happens to hold, so choosing one can empty the list
    # and then the day that emptied it is gone from the dropdown too.
    #
    # AND ONLY WHAT IS ACTUALLY THERE. The number in brackets is what
    # an operator is about to go and work on, so counting recordings
    # whose video is gone makes it a promise the list cannot keep --
    # "2026-11-14 (27)" over a column of rows showing "—" for their
    # duration and two dead buttons.
    _local, _bucket = _source_index()
    _days: dict = {}
    for (_at, _fn) in db.query(
            LongVideoUpload.base_captured_at,
            LongVideoUpload.tee_filename).filter(
            *([LongVideoUpload.course_id == course_id] if course_id else [])
    ).all():
        _d = _local_dt(_at)
        if _d is None or not _have_source(_fn, _local, _bucket):
            continue
        _k = _d.strftime("%Y-%m-%d")
        _days[_k] = _days.get(_k, 0) + 1
    # ── AND EVERY TEE BOX, THE SAME WAY ─────────────────────────────
    _zone_ids = _zone_upload_ids(db, q)

    # ── THE FILTER NARROWS THE QUERY, NOT THE PAGE ──────────────────
    #
    # THIS IS THE BUG THIS FUNCTION WAS FIXED FOR. Both filters used
    # to run over `rows` -- the page that had already been taken --
    # so on a course with 1560 recordings and a page of 40, choosing
    # any day older than the newest forty returned nothing while the
    # dropdown went on offering it, because the dropdown counts the
    # whole table. "No recordings" was true of the page and false of
    # the day.
    _ids = _flow_filter(db, course_id, day, zone)
    if _ids is not None:
        # AN EMPTY LIST IS AN ANSWER. `in_([])` is false for every
        # row, which is exactly right: that day really has none.
        q = q.filter(LongVideoUpload.id.in_(_ids))

    # ── AND THE ONES WITH NO FOOTAGE COME OUT BEFORE THE PAGE ───────
    #
    # NOT AFTER IT, which is the same mistake the day filter made:
    # dropping rows from a page already taken means a page of forty
    # shows thirty-seven, `total` promises rows that will never
    # appear, and the next offset steps over whatever the gap was.
    #
    # So the surviving ids are resolved first -- two columns over the
    # filtered set, against one directory scan and one bucket listing
    # -- and the page is taken from those.
    _have = []
    _gone = []
    for _uid, _fn in q.with_entities(LongVideoUpload.id,
                                     LongVideoUpload.tee_filename).all():
        if _have_source(_fn, _local, _bucket):
            _have.append(_uid)
        else:
            _gone.append(_uid)
    _total = len(_have)
    rows = (q.filter(LongVideoUpload.id.in_(_have))
            .order_by(LongVideoUpload.base_captured_at.desc())
            .offset(max(0, offset)).limit(max(1, min(200, limit))).all())

    def _dur(r):
        # PROBED, AND NEVER AT THE COST OF THE LIST. The duration is
        # not on the row; it comes from the file. A probe that fails
        # or a file that is no longer on disk must leave a gap in one
        # card, not an error where the column should be.
        try:
            from ..services.video import probe_video_info
            _p = _local_tee(r)
            if not _p or not _p.exists():
                return None
            _d = (probe_video_info(_p) or {}).get("duration")
            return round(float(_d), 1) if _d else None
        except Exception:  # noqa: BLE001
            return None

    names = {c.id: c.name for c in db.query(Course).all()}
    out = []
    for r in rows:
        _row = _raw_row(db, r, _dur)
        _row["course_name"] = names.get(r.course_id)
        _row["cuts"] = (db.query(func.count(AudioCut.id))
                        .filter(AudioCut.long_upload_id == r.id).scalar() or 0)
        out.append(_row)
    # ── EVERY TEE BOX THERE IS A RECORDING FOR ──────────────────────
    #
    # From `_zone_upload_ids` over the whole (unfiltered) table, for
    # the same reason as the days: built from the rows on screen, the
    # list holds only the zone that was chosen and there is no way
    # back to the others.
    #
    # The NAME comes from one recording per zone -- the newest, since
    # the ids come back in no order and the label is read off the
    # event. Two recordings of one zone can disagree about its name,
    # one keeping the name it had at its trigger and the other reading
    # today's box, and a dropdown can only show one.
    _zs: dict = {}
    for _z, _uids in sorted(_zone_ids.items()):
        _lbl = ""
        for _uid in sorted(_uids, reverse=True)[:4]:
            _u = db.get(LongVideoUpload, _uid)
            if _u is None:
                continue
            try:
                from .admin import _trigger_zone_label as _tzl
                _lbl = _tzl(db, _u, _z) or ""
            except Exception:  # noqa: BLE001
                _lbl = ""
            if _lbl:
                break
        _zs[_z] = _lbl
    return {"offset": offset, "limit": limit, "raw": out,
            # HOW MANY THE FILTER ACTUALLY MATCHES, so "no recordings"
            # over an empty column can be told from a page that simply
            # has not reached them.
            "total": int(_total),
            # AND HOW MANY WERE DROPPED FOR HAVING NO FOOTAGE. Said
            # out loud: a row quietly missing from a list is the same
            # shape of silence as a filter that matched nothing.
            "hidden_no_source": len(_gone),
            # WHICH ONES, so a band that still has cuts or drafts can
            # say "its source video is gone" instead of the useless
            # "not on this page of recordings". Capped: this is for
            # naming the handful on screen, not for listing a
            # thousand.
            "hidden_ids": sorted(_gone, reverse=True)[:500],
            # EVERY DAY AND EVERY ZONE THERE IS SOMETHING FOR, so the
            # dropdowns do not shrink to whatever the filter let past.
            "days": [{"day": k, "n": v}
                     for k, v in sorted(_days.items(), reverse=True)],
            "zones": [{"zone": k, "label": v}
                      for k, v in sorted(_zs.items())],
            "day": day or None,
            "zone": int(zone) if zone is not None and int(zone) >= 0
            else None}


# ── THE RUN: ONE RECORDING, ALL THE WAY TO DRAFTS ──────────────────
#
# TWO PHASES, AND THE SECOND IS NOT NEW CODE. Producing from an audio
# impact -- find the strike, take its impact frame, sweep the frames
# just after it for the ball leaving, look for it coming down, render
# the tracer and the graphics -- is what `_produce_run` already does:
# its step 1 asks the cutter where the swings are and takes an impact
# frame from each, and steps 2 to 4 run once per swing. Writing a
# second pipeline shaped like it would mean two answers to "how did
# this clip get made", and the one the operator was reading would
# drift from the one that ran.
#
# What this adds is the part the console never had: the swing-sized
# cuts kept as artifacts in their own right, so the operator can see
# WHAT WAS HEARD before and regardless of what was produced from it --
# and a clock on each phase.

# Four seconds before the strike and eight after: long enough to see
# the swing and the ball away, short enough that two angles per swing
# of a round is not the whole disk.
FLOW_CUT_PRE_SEC = 4.0
FLOW_CUT_POST_SEC = 8.0

# ── SLACK ON THE GREEN HALF, AND ONLY THE GREEN HALF ──────────────
#
# The tee cut is made where the strike was HEARD, in the tee file's
# own seconds, so it needs no slack: the shot is at FLOW_CUT_PRE_SEC
# by construction. The green cut is the one that is DERIVED -- carried
# across by the tee->green offset and, now, the two files' hole maps
# -- so it is the one that can be wrong, and a green cut that is wrong
# has the ball leaving frame or landing after the clip ends.
#
# Widening it is not a fix and is not pretending to be one; the
# conversion is the fix. This is the margin that keeps a mis-carried
# cut USABLE instead of lost, which matters most for the recordings
# already in the app: they were uploaded before the Pis measured any
# hole map, so nothing can place their green cuts exactly, and the
# only thing that helps is giving the operator room to work in.
#
# Separate numbers on purpose. Landing late is the commoner and
# costlier miss -- the strike is at the start of the green cut and the
# ball is in the air for the rest of it -- so the tail is worth more
# than the head.
FLOW_GREEN_PAD_PRE_SEC = 4.0
FLOW_GREEN_PAD_POST_SEC = 6.0

# ITS OWN FOLDER, NOT THE TEST CUTTER'S. `_testcuts` is scratch -- every
# test-cut run wipes the previous one's files -- and a flow cut has to
# outlive the next time somebody presses Test Cut.
FLOW_CUTS_SUBDIR = "_flowcuts"


def _green_window(db, row, a: float, b: float):
    """The tee seconds [a, b] as GREEN-file seconds, and why.

    ── THE CUT THAT WAS TEN SECONDS LATE ──────────────────────────
    #
    Both cutters took the tee's seconds and handed the SAME NUMBERS
    to the green file. The two cameras do not start together: on this
    rig the green begins about ten seconds after the tee, so green
    second 40 is tee second 50 -- and a strike at tee 40 was cut from
    green 36-48, which is wall-clock ten seconds past the shot. The
    ball had already landed and was sitting on the green on the first
    frame of the cut, every time, which is exactly what it looked
    like.

    `green_time = tee_time - delta`, where delta is (green start -
    tee start). The produce has always done this -- it reads the same
    helper -- which is why a PRODUCED clip was right while the cut it
    was produced from was not, and why this went unnoticed: the thing
    that ships was correct and the thing an operator checks was not.

    Returns (start, end, source) with the source named so a cut that
    still looks wrong says whether the offset was measured off two
    wall clocks or assumed to be zero.

    THE WINDOW IS WIDER THAN THE TEE'S, deliberately, by
    FLOW_GREEN_PAD_PRE_SEC / FLOW_GREEN_PAD_POST_SEC -- so a green cut
    logged as 12s against a 12s tee cut is the bug, not the 22s one.
    The tee cut is made where the strike was heard and needs no slack;
    this one is derived, so it is the one that can land wrong, and the
    margin keeps it usable rather than lost. See the constants.
    """
    from .admin import _d3_green_delta_sec, _d3_tee_to_green

    def _pad(_x, _y, _why):
        # APPLIED ON EVERY PATH OUT, including the two that could not
        # read the offset. Those are the cuts MOST likely to be in the
        # wrong place, so they are the last ones that should be cut
        # tight.
        return (max(0.0, _x - FLOW_GREEN_PAD_PRE_SEC),
                _y + FLOW_GREEN_PAD_POST_SEC, _why)

    try:
        delta, src = _d3_green_delta_sec(db, row)
    except Exception as exc:  # noqa: BLE001
        # NOT FATAL, AND NOT SILENT. A green cut at the tee's own
        # seconds is what this function exists to stop, but refusing
        # to cut at all would lose the tee angle too.
        log.warning("flow: could not read the green offset for %s (%s) "
                    "— cutting the green at the tee's own seconds",
                    row.id, exc)
        return _pad(a, b, "unreadable")
    # ── ...AND THROUGH REAL TIME, NOT STRAIGHT ACROSS ──────────────
    #
    # Subtracting the offset is right only while both files' clocks
    # run with wall time. The stream-copy ring breaks exactly that: it
    # concatenates one-second segments, so a segment it never wrote
    # leaves no trace and the file runs contiguously over the hole.
    # Five seconds dropped from the tee file before the strike make
    # every later tee-file second name an instant five seconds later
    # than this subtraction believes -- and the green cut lands five
    # seconds early. On #2057 that put the golfer's strike 9 seconds
    # into a 12-second green clip while the tee cut had it at 4, and
    # it moved shot to shot with whatever the ring had dropped, which
    # is what made it read as "the green cuts are inconsistent".
    #
    # With no holes on either camera this is the same subtraction to
    # the bit, so a healthy rig is untouched.
    try:
        _ga, _clamped = _d3_tee_to_green(db, row, a, delta)
        _gb, _ = _d3_tee_to_green(db, row, b, delta)
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: could not read the hole maps for %s (%s) — "
                    "placing the green cut on the offset alone", row.id, exc)
        _d = float(delta or 0.0)
        return _pad(max(0.0, a - _d), max(0.0, b - _d), src)
    if _clamped:
        # The instant exists; the GREEN footage of it does not. Worth
        # saying out loud -- the cut still lands, on the first frame
        # after the hole, which is the closest thing there is.
        log.warning("flow: upload %s — the green camera was not recording "
                    "at the start of this cut; entering at the first frame "
                    "after the gap (%.2fs)", row.id, _ga)
    return _pad(_ga, _gb, src)


def _mirror_cut(*names) -> None:
    """Push a freshly written cut into object storage now.

    THE SWEEPER WOULD GET THERE, but not for a while: it runs every 30
    seconds and deliberately skips anything written in the last 20, so
    a cut is unprotected for up to a minute -- and a deploy inside
    that minute takes the file with it. A cut is final the instant
    ffmpeg returns, so there is nothing to wait for.

    Best-effort and silent on failure: the sweeper is still behind
    this, and a bucket that cannot be reached must not fail a cut that
    was made.
    """
    from ..services import storage
    from .admin import CLIPS_DIR

    for name in names:
        if not name:
            continue
        try:
            _p = CLIPS_DIR / name
            if _p.is_file():
                storage.upload(storage.key_for(name), _p)
        except Exception as exc:  # noqa: BLE001
            log.warning("flow: could not mirror %s: %s", name, exc)


def _phased(progress, phase):
    """Tag every progress line with the column it belongs to.

    The runner reports one `stage` string and the page has four
    columns. Without a tag the operator gets "Cutting strike 2 of 5"
    floating over a card in the first column while the work it
    describes belongs in the second, and once the produce starts its
    own lines arrive with no way to tell them from the cutter's.

    A prefix rather than a new field because the background runner
    carries exactly one string; adding a field would mean changing the
    runner every other job in the console shares.
    """
    if progress is None:
        return None

    def _p(stage, done=0, total=0):
        progress("%s|%s" % (phase, stage), done, total)
    return _p


def _flow_phase(rep, name, title, secs, detail="", count=None, units=None):
    rep["phases"].append({"name": name, "title": title,
                          "secs": round(float(secs), 2), "detail": detail,
                          "count": count, "units": units})


def flow_run(row, src_path, db, progress=None, cuts_only=False) -> dict:
    """Cut this recording on audio, then produce a draft from each cut.

    `cuts_only` STOPS AFTER THE CUTS. The produce is the expensive
    half by a wide margin -- minutes of sky searching per swing
    against seconds of ffmpeg -- and it is also the half an operator
    most often wants to do by hand: on a recording where the ascent
    search is going to find nothing anyway, waiting for it to fail
    four times before being allowed to plot the swings is the long way
    round to the same place. The cuts alone give the cuts column, and
    every cut carries a Produce Clip button.

    IT STILL CLEARS THE EARLIER RUN'S CUTS. Re-cutting is re-cutting,
    and leaving the old rows would mean the column showed the cuts of
    two different gate settings at once. What it does NOT clear is
    produced clips: those are somebody's work, and a cut is not an
    instruction to throw them away. They lose their link to a cut
    that no longer exists, which the card already says out loud.

    Never raises: it is handed to the console's background runner, and
    a traceback there is a spinner that never stops.
    """
    import time as _time
    from pathlib import Path

    from ..services.video import cut_segment
    from .admin import (
        CLIPS_DIR, _audio_lag_sec, _clip_url_for, _cutter_hits, _local_green,
        _trigger_zone, probe_fps,
    )

    rep: dict = {"ok": False, "upload_id": row.id, "phases": [],
                 "cuts": [], "n_cuts": 0, "n_clips": 0, "reason": None}
    _t_run = _time.monotonic()

    # ══ PHASE 1. WHAT THE MICROPHONE HEARD ════════════════════════
    _t = _time.monotonic()
    _say = _phased(progress, "audio")
    if _say:
        _say("Listening for strikes", 0, 0)
    dbg: dict = {}
    fps = float(probe_fps(src_path) or 0.0) or 30.0
    try:
        # THE HITS, NOT THE TIMES. `_cutter_times` flattens them to bare
        # floats, and the cuts column has to show WHAT WAS HEARD -- the
        # ratio and the rise time that got each one through this tee
        # box's gates. Calling the flattened version and then reading
        # `.get("ratio")` off a float is exactly what this did.
        hits = _cutter_hits("audio", db, row, src_path, fps, dbg) or []
    except Exception as exc:  # noqa: BLE001
        log.exception("flow: the cutter failed on %s: %s", row.id, exc)
        rep["reason"] = "the audio cutter failed: %s" % exc
        _flow_phase(rep, "audio", "Listening for strikes",
                    _time.monotonic() - _t, detail=str(exc))
        return rep
    _zone = None
    try:
        _zone = _trigger_zone(db, row)
    except Exception:  # noqa: BLE001
        pass
    # THE SAME LAG THE PRODUCE WILL SUBTRACT, read once here and kept
    # on every cut row. Without it the cuts column reports a second
    # and the drafts column reports a frame, and the only way to ask
    # whether they are the same instant was to know this hole's lag
    # and the recording's frame rate by heart.
    _lag = _audio_lag_sec(db, row)
    # ONTO THE DEBUG THE SENTENCE IS BUILT FROM, so the audio phase
    # reports it beside the thresholds.
    dbg["audio_lag_sec"] = round(float(_lag), 3)
    _t_audio = _time.monotonic() - _t

    if not hits:
        _flow_phase(rep, "audio", "Listening for strikes", _t_audio,
                    detail="%s — %s" % (
                        _gates_sentence(dbg),
                        dbg.get("reason")
                        or "nothing cleared this tee box's gates"),
                    count=0, units="strikes")
        rep["reason"] = (dbg.get("reason")
                         or "no strike cleared this tee box's audio gates")
        rep["ok"] = True
        rep["debug"] = _json_small(dbg)
        return rep

    # ══ PHASE 2. CUT BOTH ANGLES AROUND EACH STRIKE ═══════════════
    #
    # A FRESH START, NOT AN ADDITION. Re-running the flow on a
    # recording means "do this again", and the cuts are keyed on
    # (upload, idx): a second run that found three strikes where the
    # first found five left the last two sitting there, pointing at
    # files this run is about to overwrite or has already replaced.
    # The column then showed five cuts for a run that made three, with
    # no way to tell which two were ghosts.
    #
    # The produce clears the upload's clips the same way, for the same
    # reason, which is why the two together are a re-run rather than a
    # second pile on top of the first.
    _t = _time.monotonic()
    rep["cleared"] = _clear_previous(db, row)
    _green_src = None
    try:
        _g = _local_green(row)
        _green_src = _g if (_g and _g.exists()) else None
    except Exception:  # noqa: BLE001
        _green_src = None
    _sub = CLIPS_DIR / FLOW_CUTS_SUBDIR
    _sub.mkdir(parents=True, exist_ok=True)
    _dur = None
    try:
        from ..services.video import probe_video_info
        _dur = (probe_video_info(Path(src_path)) or {}).get("duration")
    except Exception:  # noqa: BLE001
        pass

    _say = _phased(progress, "cut")
    for idx, hit in enumerate(hits):
        if _say:
            _say("Cutting strike %d of %d" % (idx + 1, len(hits)),
                 idx, len(hits))
        _peak = _hit_peak_sec(hit)
        _of = hit.get if isinstance(hit, dict) else (lambda _k: None)
        if _peak is None:
            continue
        _a = max(0.0, _peak - FLOW_CUT_PRE_SEC)
        _b = _peak + FLOW_CUT_POST_SEC
        if _dur:
            _b = min(_b, float(_dur))
        _tok = "%d-%02d" % (row.id, idx)
        _tee_name = "flowcut-%s-tee.mp4" % _tok
        _green_name = "flowcut-%s-green.mp4" % _tok
        _tee_ok = _green_ok = False
        try:
            _tee_ok = bool(cut_segment(src_path, _sub / _tee_name,
                                       _a, _b, fast=True))
        except Exception as exc:  # noqa: BLE001
            log.warning("flow: tee cut %s of %s failed: %s", idx, row.id, exc)
        if _green_src is not None:
            # ON THE GREEN'S OWN CLOCK. See `_green_window`: the two
            # cameras do not start together, and handing the tee's
            # seconds to the green file cut ten seconds past the shot.
            _ga, _gb, _gsrc = _green_window(db, row, _a, _b)
            try:
                _green_ok = bool(cut_segment(_green_src,
                                             _sub / _green_name,
                                             _ga, _gb, fast=True))
            except Exception as exc:  # noqa: BLE001
                log.warning("flow: green cut %s of %s failed: %s",
                            idx, row.id, exc)
            if _green_ok and idx == 0:
                log.info("flow: upload %s green cut %.2f-%.2fs for tee "
                         "%.2f-%.2fs (offset from %s)",
                         row.id, _ga, _gb, _a, _b, _gsrc)
        _size = None
        try:
            _p = _sub / _tee_name
            _size = round(_p.stat().st_size / 1e6, 2) if _p.exists() else None
        except OSError:
            pass
        _mirror_cut("%s/%s" % (FLOW_CUTS_SUBDIR, _tee_name)
                    if _tee_ok else None,
                    "%s/%s" % (FLOW_CUTS_SUBDIR, _green_name)
                    if _green_ok else None)
        k = record_cut(
            db, upload=row, idx=idx, peak_time_sec=round(float(_peak), 2),
            start_sec=round(_a, 2), end_sec=round(_b, 2), detector="audio",
            zone=_zone, ratio=_of("ratio"), attack_ms=_of("attack_ms"),
            tee_filename=("%s/%s" % (FLOW_CUTS_SUBDIR, _tee_name)
                          if _tee_ok else None),
            green_filename=("%s/%s" % (FLOW_CUTS_SUBDIR, _green_name)
                            if _green_ok else None),
            duration_sec=round(_b - _a, 2), size_mb=_size,
            fps=round(float(fps), 3), lag_sec=round(float(_lag), 3))
        rep["cuts"].append({
            "idx": idx, "peak_time_sec": round(float(_peak), 2),
            "start_sec": round(_a, 2), "end_sec": round(_b, 2),
            "fps": round(float(fps), 2), "lag_sec": round(float(_lag), 3),
            "peak_frame": int(round(float(_peak) * float(fps))),
            "impact_frame": int(round(
                max(0.0, float(_peak) - float(_lag)) * float(fps))),
            "ratio": _of("ratio"), "attack_ms": _of("attack_ms"),
            "tee_url": _clip_url_for("%s/%s" % (FLOW_CUTS_SUBDIR, _tee_name))
            if _tee_ok else None,
            "green_url": _clip_url_for("%s/%s" % (FLOW_CUTS_SUBDIR,
                                                  _green_name))
            if _green_ok else None,
            "id": getattr(k, "id", None),
        })
    rep["n_cuts"] = len(rep["cuts"])
    _flow_phase(rep, "cut", "Cutting both angles around each strike",
                _time.monotonic() - _t, count=rep["n_cuts"], units="cuts")
    _flow_phase(rep, "audio", "Listening for strikes", _t_audio,
                detail=_gates_sentence(dbg),
                count=len(hits), units="strikes")
    rep["phases"].sort(key=lambda p: 0 if p["name"] == "audio" else 1)

    # ── STOP HERE IF THAT IS ALL THAT WAS ASKED FOR ───────────────
    if cuts_only:
        rep["cuts_only"] = True
        rep["total_sec"] = round(_time.monotonic() - _t_run, 2)
        rep["ok"] = True
        # WHAT IS LEFT OF AN EARLIER PRODUCE, counted rather than
        # removed. A draft of a cut this run has just replaced is not
        # wrong, it is OLD -- and quietly deleting it would be this
        # function deciding something it was not asked about.
        try:
            rep["n_clips"] = (
                db.query(VideoClip)
                .filter(VideoClip.long_upload_id == row.id).count())
        except Exception:  # noqa: BLE001
            rep["n_clips"] = 0
        rep["reason"] = (
            "%d cut(s) — the produce was not run, so each cut is waiting "
            "for Produce Clip%s"
            % (rep["n_cuts"],
               ". The %d clip(s) already on this recording were left "
               "alone, and no longer name a cut" % rep["n_clips"]
               if rep["n_clips"] else ""))
        _flow_phase(rep, "produce", "Producing a draft from each cut",
                    0.0, count=0, units="clips",
                    detail="not run — audio cuts only")
        return rep

    # ══ PHASE 3. PRODUCE A DRAFT FROM EACH ════════════════════════
    _t = _time.monotonic()
    _say = _phased(progress, "produce")
    if _say:
        _say("Producing", 0, 0)
    try:
        from .admin import _produce_run
        # The produce's own lines come through tagged too, so they land
        # in the draft column rather than under the cutter.
        _pr = _produce_run(row, src_path, db, progress=_say)
    except Exception as exc:  # noqa: BLE001
        log.exception("flow: produce failed on %s: %s", row.id, exc)
        _pr = {"ok": False, "reason": "%s: %s" % (type(exc).__name__, exc)}
    rep["produce"] = _json_small(_pr)
    rep["n_clips"] = int(_pr.get("n_produced") or 0)
    _flow_phase(rep, "produce", "Producing a draft from each cut",
                _time.monotonic() - _t, count=rep["n_clips"], units="clips",
                detail=str(_pr.get("reason") or ""))
    # THE PRODUCE'S OWN STAGES, carried through rather than summarised.
    # "Production took 4m 29s" is not actionable; "the descent crawl
    # took 3m of it" is.
    #
    # `seconds` AND `counts`, which is what the produce writes. This
    # read `secs` and `units` -- the names THIS file uses -- and every
    # stage was dropped by the `is None` guard below, so the operator
    # got one four-minute row labelled "producing" and no way to see
    # which part of it was slow. Nothing failed; the breakdown simply
    # was not there.
    for st in (_pr.get("stages") or []):
        _sec = st.get("seconds")
        if _sec is None:
            continue
        _flow_phase(rep, "produce.%s" % st.get("n"),
                    str(st.get("title") or st.get("name") or "")[:120],
                    _sec, count=st.get("count"), units=st.get("counts"))

    # ══ PHASE 4. CLAIM WHAT THE RUN PRODUCED ═════════════════════
    #
    # DONE HERE, NOT DEEP IN THE PRODUCE. The produce path creates a
    # clip, and then more than one later step can replace or supersede
    # it; a link stamped at the moment of creation did not survive to
    # the page. This runs after the produce has finished and settled,
    # looks at what is actually there, and makes two separate claims
    # about each clip:
    #
    #   flow_run_at   the flow produced this. Certain, and what the
    #                 columns filter on.
    #   audio_cut_id  this is swing N. Best effort, by time, and left
    #                 unset when no cut window contains the clip --
    #                 an empty swing number is a visible gap, a wrong
    #                 one is not.
    rep["n_claimed"], rep["n_matched"] = _claim_clips(db, row, rep["cuts"])
    rep["total_sec"] = round(_time.monotonic() - _t_run, 2)
    rep["ok"] = True
    return rep


def _clear_previous(db, row) -> dict:
    """Throw away what an earlier run of this flow left on this upload.

    Rows AND files: a cut row removed while its mp4 stays behind is a
    file nothing points at, in a folder no retention sweep walks.

    ANY CLIP STILL POINTING AT ONE IS UNPOINTED FIRST. The produce
    that follows clears the upload's clips anyway, but it runs after
    this and can fail; a dangling `audio_cut_id` left in between would
    make a clip claim to be a swing that no longer exists, which reads
    as provenance and is not.
    """
    from .admin import CLIPS_DIR

    out = {"cuts": 0, "files": 0, "kept_manual": 0}
    try:
        # ── THE MACHINE'S OWN, NOT THE OPERATOR'S ───────────────────
        #
        # This clears so that a re-cut is a re-cut and not a history of
        # experiments. A cut somebody MADE BY HAND is not an earlier
        # run's leftovers -- it is work, and the operator pressing
        # "Audio cuts only" afterwards is asking the machine to have
        # another go at the strikes, not to throw away the swings they
        # marked themselves. Those live at or above MANUAL_IDX_BASE and
        # are left exactly where they are.
        out["kept_manual"] = (
            db.query(func.count(AudioCut.id))
            .filter(AudioCut.long_upload_id == row.id,
                    AudioCut.idx >= MANUAL_IDX_BASE).scalar() or 0)
        old = (db.query(AudioCut)
               .filter(AudioCut.long_upload_id == row.id,
                       AudioCut.idx < MANUAL_IDX_BASE).all())
        if not old:
            return out
        ids = {k.id for k in old}
        for c in (db.query(VideoClip)
                  .filter(VideoClip.audio_cut_id.in_(ids)).all()):
            c.audio_cut_id = None
        for k in old:
            for field in ("tee_filename", "green_filename"):
                name = getattr(k, field, None)
                if not name:
                    continue
                try:
                    path = (CLIPS_DIR / name).resolve()
                    if CLIPS_DIR.resolve() in path.parents and path.is_file():
                        path.unlink()
                        out["files"] += 1
                except OSError as exc:
                    log.warning("flow: could not delete %s: %s", name, exc)
                # AND THE MIRROR. A re-cut writes the same name again,
                # so a stale copy left in the bucket is the PREVIOUS
                # run's footage sitting under the new run's row,
                # waiting to be pulled down the first time this disk
                # loses the new one.
                try:
                    from ..services import storage as _storage
                    _storage.remove(name)
                except Exception as exc:  # noqa: BLE001
                    log.warning("flow: could not un-mirror %s: %s",
                                name, exc)
            db.delete(k)
            out["cuts"] += 1
        db.commit()
        log.info("flow: upload %s -- cleared %d cut(s) and %d file(s) "
                 "from an earlier run", row.id, out["cuts"], out["files"])
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("flow: could not clear upload %s: %s", row.id, exc)
    return out


def _claim_clips(db, row, cuts) -> tuple[int, int]:
    """Stamp this run's clips, and match each to its cut where it can."""
    from datetime import datetime as _dt
    try:
        clips = (db.query(VideoClip)
                 .filter(VideoClip.long_upload_id == row.id).all())
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: could not claim clips on %s: %s", row.id, exc)
        return (0, 0)
    base = row.base_captured_at
    claimed = matched = 0
    for c in clips:
        # ── AN EXISTING STAMP IS LEFT ALONE ────────────────────────
        #
        # The stamp says "the flow produced this" and its value is
        # when it was first claimed. Re-stamping every clip on every
        # claim made this unusable as an answer to "when", and it is
        # what lets this run a second time -- which it now does, after
        # an operator edits or adds a swing from the flow page -- as a
        # no-op over clips that were already claimed.
        #
        # A re-run of the whole flow is unaffected: it deletes the
        # cuts and the produce clears the upload's clips, so its
        # clips are new rows with nothing stamped on them.
        if c.flow_run_at is None:
            c.flow_run_at = _dt.utcnow()
            claimed += 1
        if c.audio_cut_id or base is None or c.captured_at is None:
            continue
        # The clip's capture time is the recording's start plus where
        # in it the clip begins, so the difference is its offset on the
        # same clock the cuts were measured on.
        try:
            off = (c.captured_at - base).total_seconds()
        except TypeError:
            continue
        # `cut`, not `hit`: a hit is what the DETECTOR reported and a
        # cut is what was written from it. They are one line apart in
        # this file and carry different keys.
        cut = next((q for q in cuts
                    if q.get("start_sec") is not None
                    and float(q["start_sec"]) - 1.0 <= off
                    <= float(q["end_sec"]) + 1.0), None)
        if cut is None or cut.get("id") is None:
            continue
        c.audio_cut_id = cut["id"]
        k = db.get(AudioCut, cut["id"])
        if k is not None:
            k.produced = True
        matched += 1
    try:
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("flow: could not save the claim on %s: %s", row.id, exc)
        return (0, 0)
    log.info("flow: upload %s -- claimed %d clip(s), matched %d to a cut",
             row.id, claimed, matched)
    return (claimed, matched)


def _gates_sentence(dbg) -> str:
    """The gates this cut actually ran at, in words.

    SO THE QUESTION DOES NOT HAVE TO BE ASKED. "Are we cutting with
    the back-tee preset?" could only be answered by noticing a 22 ms
    attack surviving a gate that is supposed to refuse anything over
    14. The run now says what it used, and says plainly when those are
    the module defaults -- which is every hole nobody has applied a
    preset to.
    """
    g = (dbg or {}).get("gates_used") or {}
    if not g:
        return str((dbg or {}).get("gates_from") or "")
    bits = ["×%g ratio" % g.get("audio_min_ratio", 0),
            "≤%gms attack" % g.get("audio_max_attack_ms", 0),
            "%gs apart" % g.get("audio_min_separation_sec", 0)]
    # ── AND THE LAG, WHICH IS NOT A THRESHOLD BUT DECIDES A FRAME ───
    #
    # Said out loud, including when it is zero. A lag of zero means
    # "the microphone's peak IS the strike", which is an assertion
    # about this hole's rig and not a neutral absence -- and it is the
    # whole reason a produce can land on the peak frame and look like
    # it ignored the audio.
    _lag = (dbg or {}).get("audio_lag_sec")
    if _lag is not None:
        bits.append("%.2fs audio lag%s"
                    % (float(_lag),
                       " (the peak is taken as the strike)"
                       if float(_lag) == 0.0 else ""))
    on = (dbg or {}).get("audio1_on") or []
    if not on:
        bits.append("no audio1 gate is set — these are the defaults, "
                    "not a tee-box preset")
    elif not (dbg or {}).get("audio1_armed"):
        bits.append("%d audio1 gate%s set but NOT armed, so they "
                    "reported and refused nothing"
                    % (len(on), "" if len(on) == 1 else "s"))
    else:
        bits.append("%d audio1 gate%s armed: %s"
                    % (len(on), "" if len(on) == 1 else "s",
                       ", ".join(k.replace("audio_", "") for k in on)))
    return " · ".join(bits)


def _hit_peak_sec(hit):
    """The strike's time, whatever shape the cutter reported it in."""
    if hit is None:
        return None
    if isinstance(hit, (int, float)):
        return float(hit)
    for k in ("peak_time_sec", "peak_sec", "time_sec", "t"):
        v = hit.get(k) if isinstance(hit, dict) else None
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return None


def _json_small(d, cap=20000):
    """Enough of a debug blob to read, never enough to wedge a page."""
    try:
        import json as _json
        s = _json.dumps(d, default=str)
        return d if len(s) <= cap else {"truncated": True, "head": s[:cap]}
    except Exception:  # noqa: BLE001
        return {"unserialisable": True}


@router.post("/raw/{upload_id}/start")
def flow_start(upload_id: int, db: Session = Depends(get_db)):
    """Start the flow on one recording: cut on audio, then produce.

    Runs on a thread through the console's own background runner, so
    the answer here is "started", not the result. A produce is minutes
    of work and an HTTP request that waits for one is a request that
    times out somewhere the operator cannot see.
    """
    from .admin import _debugx_start

    row = db.get(LongVideoUpload, upload_id)
    if not row:
        raise HTTPException(404, "long upload not found")
    return _debugx_start("flow", upload_id, _flow_runner)


@router.post("/raw/{upload_id}/cut")
def flow_start_cuts(upload_id: int, db: Session = Depends(get_db)):
    """Cut this recording on audio and stop there.

    THE SAME RUN, STOPPED AFTER PHASE 2 — not a second cutter. Which
    gates ran, which tee box they came from and which strikes cleared
    them are decided in one place, so the cuts this makes are the cuts
    the full flow would have made.

    FILED UNDER THE SAME KEY ("flow"), because it is the same
    recording and the page polls one status for it. Two kinds would
    mean a recording could appear to be running twice, and the second
    one to finish would be the one the columns believed.
    """
    from .admin import _debugx_start

    row = db.get(LongVideoUpload, upload_id)
    if not row:
        raise HTTPException(404, "long upload not found")
    # ── NOT HEAVY, SO NOT IN THE PRODUCE QUEUE ────────────────────
    #
    # The cutting room starts this the moment it opens and the
    # operator watches it. It reads the audio track only --
    # `detect_swings_from_audio` runs `ffmpeg -vn`, so no video is
    # decoded -- and the cuts that follow are stream copies: about
    # 1.3s all in on a three-minute recording.
    #
    # It still cannot overlap a produce on THIS recording, because it
    # renumbers this recording's cuts and the produce links to them by
    # index. `_debugx_start` takes that narrower lock instead. See
    # `_upload_gate`.
    return _debugx_start("flow", upload_id, _flow_runner_cuts, heavy=False)


def _flow_runner(row, src_path, db, progress=None):
    return flow_run(row, src_path, db, progress=progress)


def _flow_runner_cuts(row, src_path, db, progress=None):
    return flow_run(row, src_path, db, progress=progress, cuts_only=True)


# ══ CUTTING BY HAND ═══════════════════════════════════════════════
#
# THE SAME WINDOW THE CUTTER TAKES, around a strike somebody marked
# instead of one the microphone heard: FLOW_CUT_PRE_SEC before and
# FLOW_CUT_POST_SEC after.
#
# IT WAS A SPAN FORWARD -- thirteen seconds from the press -- because
# the button said "Start clip" and the operator was marking where the
# clip should BEGIN. Two things were wrong with that. The strike
# inside it then had to be assumed (four seconds in, where the cutter
# would have put one), and the produce anchors on that assumption; and
# a hand-made cut was a different shape from every other cut in the
# column, so "this one starts late" was a thing an operator had to
# know rather than something the geometry ruled out.
#
# Kept only as the fallback length for a caller that still sends
# `start_sec` rather than `impact_sec`.
MANUAL_CUT_SEC = 13.0

# ── A NUMBERING RANGE OF ITS OWN ──────────────────────────────────
#
# `record_cut` is idempotent on (upload, idx) and the audio cutter
# numbers its strikes 0..n-1 from scratch on every re-run. Share the
# range and a hand-made cut at idx 0 is silently REPLACED by whatever
# the cutter hears first next time -- the row survives, the file is
# overwritten, and the clip the operator chose quietly becomes a
# different swing. A thousand is past any recording's strike count, so
# the two schemes can never meet and "is this one mine?" is answerable
# from the number alone.
MANUAL_IDX_BASE = 1000

# ── HOW MUCH VIDEO THE ACCURATE CUT IS ALLOWED TO DECODE ──────────
#
# `-ss` after `-i` is frame-accurate because ffmpeg decodes the file
# from the beginning and discards frames until it reaches the start.
# A cut at 1:47 into a recording therefore decodes 107 seconds to
# write 13, per angle, while the operator watches a spinner. Passing
# a pad switches `cut_segment` to a two-stage seek: a cheap keyframe
# jump to (start - pad), then an accurate walk of `pad` seconds. Same
# frames out, and the cost stops depending on how far into the
# recording the swing was.
#
# IT MUST EXCEED THE SOURCE'S GOP, or the pre-seek lands after the
# frame wanted and the cut is early. The number lives with
# `cut_segment` now, because the produce needs the same one and two
# copies of it would drift apart in opposite directions.
from ..services.video import SEEK_PAD_SEC  # noqa: E402

# WAS THE PAD FOR THE HAND CUTTER'S RE-ENCODE, which it no longer
# does -- see `flow_manual_cut`. Kept as a name because the produce's
# own accurate cuts still use SEEK_PAD_SEC and the two were easy to
# confuse; nothing reads this one.
MANUAL_SEEK_PAD_SEC = SEEK_PAD_SEC


@router.delete("/cuts/{cut_id}")
def delete_flow_cut(cut_id: int, db: Session = Depends(get_db)):
    """Throw one cut away — the row and both angle files.

    THE UNDO FOR THE HAND CUTTER. Marking a clip is one button press
    at the speed of a video playing, so a press half a second early,
    or twice, or on the practice swing, is the single most likely
    thing to happen on that page. Without this the only remedies were
    to re-cut the whole recording — which does not even remove a
    hand-made cut any more — or to leave a wrong clip in the stage
    and remember it was wrong.

    THE DRAFT IS NOT TAKEN WITH IT. A cut that has already been
    produced from has a clip somewhere downstream, possibly accepted
    or already out, and quietly deleting that as a consequence of
    tidying up a cut list is a much larger action than the operator
    asked for. The clip is unpointed instead — the same thing
    `_clear_previous` does, and for the same reason — so it survives
    as a clip that no longer claims provenance it does not have.
    """
    from .admin import CLIPS_DIR

    k = db.get(AudioCut, cut_id)
    if not k:
        raise HTTPException(404, "cut not found")

    out = {"ok": True, "id": cut_id, "idx": k.idx, "files": 0,
           "unpointed": 0}
    # ── AND ANY SAVE STILL WAITING FOR THIS SWING ─────────────────
    #
    # The queue is on disk and survives everything, which is the
    # point of it -- including the deletion of the thing it was going
    # to produce. Left alone, the worker would pick the record up
    # minutes later, open a recording whose files have just been
    # unlinked, and fail; the operator would see an error for a cut
    # they had deliberately thrown away.
    try:
        from ..services import produce_queue as _pq

        if k.long_upload_id is not None and _pq.forget(
                CLIPS_DIR, int(k.long_upload_id), int(k.idx)):
            out["dropped_queued_save"] = True
            log.info("flow: dropped the queued save for upload=%s swing=%s "
                     "along with the cut", k.long_upload_id, k.idx)
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: could not drop the queued save for cut %s: %s",
                    cut_id, exc)
    for c in (db.query(VideoClip)
              .filter(VideoClip.audio_cut_id == cut_id).all()):
        c.audio_cut_id = None
        out["unpointed"] += 1
    for field in ("tee_filename", "green_filename"):
        name = getattr(k, field, None)
        if not name:
            continue
        try:
            path = (CLIPS_DIR / name).resolve()
            # INSIDE CLIPS_DIR OR NOT AT ALL. The name comes off a
            # database row; resolving first and checking the parent
            # after is what stops a "../.." in one from reaching a
            # file this has no business touching.
            if CLIPS_DIR.resolve() in path.parents and path.is_file():
                path.unlink()
                out["files"] += 1
        except OSError as exc:
            log.warning("flow: could not delete %s: %s", name, exc)
        # AND THE MIRROR, for the same reason `_clear_previous`
        # un-mirrors: cut file names are DETERMINISTIC in the upload
        # and the cut index, so the next cut to take this index
        # writes the same name again. A copy left in the bucket is
        # then the deleted swing's footage sitting under the new
        # swing's row, waiting to be pulled down the first time this
        # disk loses the new one -- the old clip, with the new clip's
        # provenance on it.
        #
        # THE REMOVE-THEN-REUSE PATH IS THE NORMAL ONE HERE. "Back to
        # Raw clips" exists so a mis-marked swing can be thrown away
        # and marked again, and `flow_manual_cut` numbers from the
        # highest index in use -- so deleting the last hand-made cut
        # frees its number for the very next one.
        try:
            from ..services import storage as _storage
            _storage.remove(name)
        except Exception as exc:  # noqa: BLE001
            log.warning("flow: could not un-mirror %s: %s", name, exc)
    db.delete(k)
    db.commit()
    log.info("flow: deleted cut %s (idx %s) — %d file(s), %d clip(s) "
             "unpointed", cut_id, out["idx"], out["files"], out["unpointed"])
    return out


def reset_flow(db, upload_ids=None) -> dict:
    """Put the flow back to raw clips: delete its cuts and its drafts.

    THE ONE ANSWER, shared by the button on the page and the script in
    backend/tools, because "start over" has to mean the same thing
    whichever one is used. Two copies would drift, and the one that
    drifts is the one run at two in the morning.

    THE FENCE IS `flow_run_at`. About a thousand clips in this
    database come from earlier pipelines and some are in player
    galleries or have been shared. A clip produced through the flow
    carries `flow_run_at`; nothing else does. That is the same
    predicate `flow_clips` filters on, so what this deletes is exactly
    what the page counts, and a legacy clip cannot be caught by it.
    The count of those is taken before and after and returned, so a
    caller can assert on it rather than trust this docstring.

    THE CONSOLE'S OWN DELETES, not a third answer to "what does
    deleting this mean". Four real foreign keys point at video_clips
    -- camera_events.produced_clip_id is stamped on every clip the
    moment it is produced -- and the hand-rolled version is always the
    one missing a table.

    NO RECORDING IS TOUCHED. Going back to raw clips means going back
    to the recordings, not losing them.

    `upload_ids` None means everything; a set narrows it to those
    recordings, which is how the page's day and tee-box filters reach
    this.
    """
    from .admin import delete_clip

    out = {"cuts": 0, "clips": 0, "failed": 0,
           "legacy_before": 0, "legacy_after": 0}

    _legacy = db.query(func.count(VideoClip.id)).filter(
        VideoClip.flow_run_at.is_(None))
    out["legacy_before"] = _legacy.scalar() or 0

    # ── IDS, NOT ROWS ──────────────────────────────────────────────
    #
    # Both deletes commit, and a commit expires every object in the
    # session. Holding rows across the loop means each `.id` on the
    # next pass is a fresh SELECT for a row that may by then be gone
    # -- an ObjectDeletedError halfway through, with no way to tell
    # how far it had got. A list of integers cannot go stale.
    cq = db.query(VideoClip.id).filter(VideoClip.flow_run_at.isnot(None))
    kq = db.query(AudioCut.id)
    if upload_ids is not None:
        cq = cq.filter(VideoClip.long_upload_id.in_(upload_ids))
        kq = kq.filter(AudioCut.long_upload_id.in_(upload_ids))
    clip_ids = [r[0] for r in cq.all()]
    cut_ids = [r[0] for r in kq.all()]

    for cid in clip_ids:
        try:
            # keep_swing: the swing still happened. Its cut row is
            # about to go anyway, but failing halfway through must not
            # leave a recording's edit list mangled.
            delete_clip(cid, keep_swing=True, db=db)
            out["clips"] += 1
        except Exception as exc:  # noqa: BLE001
            # ROLLED BACK, OR THE REST FAIL TOO. One bad delete leaves
            # the session in a failed transaction and every delete
            # after it raises, so a single stuck row reported as a
            # total failure.
            db.rollback()
            out["failed"] += 1
            log.warning("flow reset: clip %s: %s", cid, exc)
    for kid in cut_ids:
        try:
            delete_flow_cut(kid, db=db)
            out["cuts"] += 1
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            out["failed"] += 1
            log.warning("flow reset: cut %s: %s", kid, exc)

    out["legacy_after"] = _legacy.scalar() or 0
    log.info("flow reset: deleted %d clip(s) and %d cut(s), %d failed; "
             "legacy clips %d -> %d", out["clips"], out["cuts"],
             out["failed"], out["legacy_before"], out["legacy_after"])
    return out


@router.post("/reset")
def flow_reset(course_id: int = 0, day: str = "", zone: int = -1,
               db: Session = Depends(get_db)):
    """Start over: throw away this flow's cuts and drafts.

    Takes the same filter the rest of the page does, so "start over"
    while looking at one day means that day. Resetting everything
    while the operator is looking at a filtered page would be a much
    larger action than the button they pressed appears to be.
    """
    _ids = _flow_filter(db, course_id, day, zone)
    out = reset_flow(db, upload_ids=_ids)
    if out["legacy_after"] != out["legacy_before"]:
        # Loud, because it would mean `flow_run_at` is not the fence
        # this is built on.
        log.error("flow reset: the legacy clip count CHANGED (%d -> %d)",
                  out["legacy_before"], out["legacy_after"])
    return {"ok": True, **out}


@router.get("/raw/{upload_id}")
def flow_raw_one(upload_id: int, db: Session = Depends(get_db)):
    """One recording, shaped exactly like a row of the raw list.

    The manual cutter needs the tee URL, the duration and the cuts it
    has already made. The list endpoint could answer that, but only by
    being asked for a page of forty and filtered down on the client --
    which breaks the moment the recording is not on the first page,
    and breaks silently, as an empty player.
    """
    from .admin import _local_tee

    row = db.get(LongVideoUpload, upload_id)
    if not row:
        raise HTTPException(404, "long upload not found")

    def _dur(r):
        # Same probe, same refusal to fail the row over it, as the list.
        try:
            from ..services.video import probe_video_info
            _p = _local_tee(r)
            if not _p or not _p.exists():
                return None
            _d = (probe_video_info(_p) or {}).get("duration")
            return round(float(_d), 1) if _d else None
        except Exception:  # noqa: BLE001
            return None

    out = _raw_row(db, row, _dur)
    _c = db.get(Course, row.course_id) if row.course_id else None
    out["course_name"] = _c.name if _c else None
    out["cuts"] = (db.query(func.count(AudioCut.id))
                   .filter(AudioCut.long_upload_id == row.id).scalar() or 0)
    return out


@router.post("/raw/{upload_id}/manual-cut")
def flow_manual_cut(upload_id: int, payload: dict = Body(default={}),
                    db: Session = Depends(get_db)):
    """Cut both angles around a strike the operator marked.

    No microphone, no gates, no judgement: somebody watched the
    recording and said "the ball is hit HERE". That is the entire
    input, and the window around it is the cutter's own --
    FLOW_CUT_PRE_SEC before, FLOW_CUT_POST_SEC after -- so a cut made
    by hand and a cut made by the listener are the same shape of
    thing and everything downstream treats them alike.

    IT MAKES A CUT, NOT A CLIP. A produce is minutes of sky-searching
    per swing, and queueing one behind every button press would turn
    a pass through a three-minute recording into an afternoon of
    waiting. These land in the Audio cuts stage and are produced from
    there, exactly like the cutter's own -- the stage means "a
    swing-sized piece of the recording", and how the piece was chosen
    is what `detector` is for.

    FAST-SEEK, LIKE THE LISTENER'S. This re-encoded, and took thirty
    seconds to a minute per mark while the listener's cuts appear the
    instant it finishes -- for a worse reason than it looks. The
    listener COPIES BYTES: `-ss` before `-i`, `-c copy`, no decode at
    all. This decoded the pad and re-encoded twelve seconds of H.264
    twice, once per angle. The hand cut was never doing less work
    than the audio cut; it was doing all the work the audio cut
    skips.

    IT WAS RIGHT WHEN IT WAS WRITTEN. The button used to be "Start
    clip": the mark WAS the clip's first frame, thirteen seconds ran
    forward from it, and a keyframe snap up to two seconds early
    meant a swing starting before the clip did -- the whole clip
    wasted. Fast seek was genuinely unaffordable there.

    THE GEOMETRY CHANGED UNDER IT. The button is "Mark impact frame"
    now and the window is FLOW_CUT_PRE_SEC before the strike and
    FLOW_CUT_POST_SEC after -- the same four seconds of padding the
    commit cites as the reason the listener "can afford" fast seek.
    The argument for re-encoding was answered by the change that
    replaced the geometry it was about, and the cost outlived it.

    AND NOTHING DOWNSTREAM READS THIS FILE'S CLOCK. The mark is kept
    as `peak_time_sec` in the RECORDING's seconds, `_cut_frames`
    converts from those, and the produce cuts its deliverable from
    the raw recording with its own accurate seek. These two files are
    what the operator watches in the cuts column to check they marked
    the right swing -- "preview cuts where the operator is just
    eyeballing segmentation", which is `fast=True`'s own description
    of itself.

    What the operator sees: the preview can begin up to a GOP early,
    so the strike sits four to six seconds in rather than exactly
    four. The listener's cuts have always behaved that way.
    """
    from pathlib import Path

    from ..services.video import cut_segment, probe_video_info
    from .admin import (
        CLIPS_DIR, _clip_url_for, _local_green, _local_tee, _trigger_zone,
        probe_fps,
    )

    row = db.get(LongVideoUpload, upload_id)
    if not row:
        raise HTTPException(404, "long upload not found")

    # ── THE STRIKE, NOT THE START OF THE CLIP ──────────────────────
    #
    # The operator marks WHERE THE BALL IS HIT, and the clip is cut
    # around it with the cutter's own geometry -- four seconds before
    # and eight after. That is the same window `flow_run` takes
    # around a peak the microphone heard, so a cut made by hand and a
    # cut made by the listener are the same shape of thing and
    # everything downstream treats them alike.
    #
    # IT USED TO BE "THE CLIP STARTS HERE", thirteen seconds forward
    # from the press, with the strike ASSUMED to be four seconds in
    # because that is where the cutter puts one. A mark on the strike
    # is a measurement; a mark on a clip boundary was a guess about
    # where the operator meant the strike to fall inside it, and the
    # produce anchors on that number.
    _imp_in = payload.get("impact_sec")
    if _imp_in is None:
        _imp_in = payload.get("start_sec")
    try:
        impact = float(_imp_in)
    except (TypeError, ValueError):
        raise HTTPException(400, "impact_sec must be a number of seconds")
    if impact < 0 or impact != impact:       # NaN fails both comparisons
        raise HTTPException(400, "impact_sec must not be negative")
    start = max(0.0, impact - FLOW_CUT_PRE_SEC)

    src = _local_tee(row)
    if not src or not Path(src).exists():
        # THE SAME REASON THE RAW LIST HIDES IT. A recording whose
        # source video has been swept cannot be cut from, and saying
        # so is better than an ffmpeg error four layers down.
        raise HTTPException(
            409, "this recording's tee video is gone — it cannot be cut")

    _dur = None
    try:
        _dur = (probe_video_info(Path(src)) or {}).get("duration")
        _dur = float(_dur) if _dur else None
    except Exception:  # noqa: BLE001
        _dur = None
    if _dur and impact >= _dur:
        raise HTTPException(
            400, "impact_sec %.2f is past the end of this %.2fs recording"
                 % (impact, _dur))

    end = impact + FLOW_CUT_POST_SEC
    if _dur:
        # SHORT IS FINE, EMPTY IS NOT. Marking a strike six seconds
        # from the end should give six seconds after it, not refuse.
        end = min(end, _dur)

    _green_src = None
    try:
        _g = _local_green(row)
        _green_src = _g if (_g and Path(_g).exists()) else None
    except Exception:  # noqa: BLE001
        _green_src = None

    # The next free slot in the hand-cut range. See MANUAL_IDX_BASE.
    _max = (db.query(func.max(AudioCut.idx))
            .filter(AudioCut.long_upload_id == row.id,
                    AudioCut.idx >= MANUAL_IDX_BASE).scalar())
    idx = int(_max) + 1 if _max is not None else MANUAL_IDX_BASE

    _sub = CLIPS_DIR / FLOW_CUTS_SUBDIR
    _sub.mkdir(parents=True, exist_ok=True)
    _tok = "%d-%02d" % (row.id, idx)
    _tee_name = "flowcut-%s-tee.mp4" % _tok
    _green_name = "flowcut-%s-green.mp4" % _tok

    _tee_ok = _green_ok = False
    # WHAT FFMPEG ACTUALLY SAID. See cut_segment: this used to be
    # thrown away, and the operator was left with a bare "could not
    # cut" for a half-uploaded source, a full disk and a window past
    # the end of the file alike.
    _tee_why: list = []
    try:
        _tee_ok = bool(cut_segment(src, _sub / _tee_name, start, end,
                                   fast=True, why=_tee_why))
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: manual tee cut %s of %s failed: %s",
                    idx, row.id, exc)
        _tee_why.append(str(exc))
    if not _tee_ok:
        # NOTHING RECORDED WITHOUT A FILE. A cut row whose tee angle
        # does not exist shows up in the stage as a cut that cannot be
        # opened or produced, and the operator has no way to tell it
        # from one that merely has not finished.
        raise HTTPException(
            500, "ffmpeg could not cut the tee angle at %.1f-%.1fs: %s"
                 % (start, end,
                    _tee_why[0] if _tee_why else "no reason reported"))
    if _green_src is not None:
        # THE SAME OFFSET THE LISTENER'S CUTS GET. A mark made by hand
        # is a tee-clock instant like any other.
        _ga, _gb, _gsrc = _green_window(db, row, start, end)
        log.info("flow: manual green cut %.2f-%.2fs for tee %.2f-%.2fs "
                 "(offset from %s)", _ga, _gb, start, end, _gsrc)
        try:
            _green_ok = bool(cut_segment(
                _green_src, _sub / _green_name, _ga, _gb, fast=True))
        except Exception as exc:  # noqa: BLE001
            log.warning("flow: manual green cut %s of %s failed: %s",
                        idx, row.id, exc)

    _size = None
    try:
        _p = _sub / _tee_name
        _size = round(_p.stat().st_size / 1e6, 2) if _p.exists() else None
    except OSError:
        pass

    _zone = None
    try:
        _zone = _trigger_zone(db, row)
    except Exception:  # noqa: BLE001
        _zone = None
    try:
        fps = float(probe_fps(src) or 0.0) or 30.0
    except Exception:  # noqa: BLE001
        fps = 30.0
    # ── NO LAG ON A FRAME SOMEBODY CHOSE ───────────────────────────
    #
    # `audio_lag_sec` is how far a MICROPHONE's peak trails the
    # strike: the sound has to cross the air to the mic, and the mic,
    # the encoder and the ring buffer each add their own delay, so a
    # peak heard at 72.40s is a ball hit at 71.40s. Subtracting it
    # from a heard peak is a correction for a measurement error that
    # really happened.
    #
    # There is no such error here. The operator stopped the video on
    # the frame the ball is struck and pressed a button about THAT
    # frame; nothing travelled, nothing buffered. This recorded the
    # hole's lag all the same, `_cut_frames` dutifully subtracted it,
    # and "Produce Clip" handed the wizard `impact_frame` -- so a
    # mark on f4405 opened the wizard on f4345, a full second and
    # sixty frames before the swing, and the card said so in the same
    # breath: "less 1.00s lag (60f) → strike f4345".
    #
    # The number was right about the microphone and applied to
    # something that is not one. Nothing to correct, so nothing is
    # subtracted -- and because the column is kept as it was AT CUT
    # TIME, the cut now records that it had none.
    _lag = 0.0

    # ── WHERE THE STRIKE IS, BECAUSE SOMEBODY SAID SO ──────────────
    #
    # The produce anchors on `impact_frame`, which comes from this.
    # It used to be an ASSUMPTION -- four seconds into a clip the
    # operator had marked the START of, because that is where the
    # cutter puts a peak -- and the comment here said so and told the
    # operator to expect to move it.
    #
    # It is a measurement now. The mark IS the strike: somebody
    # watched the recording and said "there", which is better
    # evidence than the microphone on a swing the microphone missed.
    # `detector="manual"` still says who measured it.
    _peak = impact
    if _dur:
        _peak = min(_peak, max(start, _dur - 0.01))

    _mirror_cut("%s/%s" % (FLOW_CUTS_SUBDIR, _tee_name),
                "%s/%s" % (FLOW_CUTS_SUBDIR, _green_name)
                if _green_ok else None)
    k = record_cut(
        db, upload=row, idx=idx,
        peak_time_sec=round(_peak, 2),
        start_sec=round(start, 2), end_sec=round(end, 2),
        detector="manual", zone=_zone,
        tee_filename="%s/%s" % (FLOW_CUTS_SUBDIR, _tee_name),
        green_filename=("%s/%s" % (FLOW_CUTS_SUBDIR, _green_name)
                        if _green_ok else None),
        duration_sec=round(end - start, 2), size_mb=_size,
        fps=round(fps, 3), lag_sec=round(_lag, 3))
    if k is None:
        raise HTTPException(500, "the cut was made but could not be recorded")

    log.info("flow: manual cut upload=%s idx=%s %.2f-%.2fs green=%s",
             row.id, idx, start, end, _green_ok)
    return {
        "ok": True, "id": k.id, "idx": idx,
        "start_sec": round(start, 2), "end_sec": round(end, 2),
        "duration_sec": round(end - start, 2),
        "source_duration_sec": round(_dur, 2) if _dur else None,
        "tee_url": _clip_url_for("%s/%s" % (FLOW_CUTS_SUBDIR, _tee_name)),
        "green_url": (_clip_url_for("%s/%s" % (FLOW_CUTS_SUBDIR, _green_name))
                      if _green_ok else None),
    }


@router.delete("/raw/{upload_id}")
def delete_flow_raw(upload_id: int, db: Session = Depends(get_db)):
    """Throw a whole recording away: the cuts, the drafts and the files.

    THE CONSOLE'S OWN UPLOAD DELETE IS THE ONE THAT KNOWS THE FILES
    and the camera event behind them, so that part delegates. What it
    does NOT know is the flow: it says in its own docstring that
    "per-swing VideoClips produced from this upload are kept", which
    is right on a page where a produced clip is an independent thing
    and wrong here, where the row being deleted is the recording those
    clips are OF. Left behind they are drafts of a recording nobody
    can open, pointing at a `long_upload_id` that resolves to nothing.
    The cuts are worse: the rows cascade on the foreign key but the
    MP4s under `_flowcuts/` do not, so they become files in a folder
    no retention sweep walks.

    So the order is: refuse if anything has gone out, remove the
    drafts through the delete that knows their four foreign keys,
    clear the cuts and their files, and only then delete the
    recording.

    NOTHING BROADCAST IS DELETED BY A STRAY CLICK. A clip that has
    gone out is public; retracting one is a decision, and it is made
    on that clip rather than by deleting the thing it came from.
    """
    from .admin import delete_clip, delete_long_upload

    row = db.get(LongVideoUpload, upload_id)
    if not row:
        raise HTTPException(404, "recording not found")
    _clips = (db.query(VideoClip)
              .filter(VideoClip.long_upload_id == upload_id).all())
    _out = [c for c in _clips if _is_broadcast(c)]
    if _out:
        raise HTTPException(
            409,
            "%d clip%s from this recording %s been broadcast — "
            "un-broadcast %s first if you really mean to delete the "
            "recording they came from"
            % (len(_out), "" if len(_out) == 1 else "s",
               "has" if len(_out) == 1 else "have",
               "it" if len(_out) == 1 else "them"))

    _n_clips = 0
    for c in _clips:
        try:
            # `keep_swing` is irrelevant here -- the edit list goes
            # with the recording -- but the FOUR FOREIGN KEYS are
            # not, and this is the only delete that clears them.
            delete_clip(c.id, db=db)
            _n_clips += 1
        except Exception as exc:  # noqa: BLE001
            log.warning("flow: could not delete clip %s of %s: %s",
                        c.id, upload_id, exc)
    _cuts = _clear_previous(db, row)
    _gone = delete_long_upload(upload_id, db=db)
    log.info("flow: recording %s deleted — %d clip(s), %d cut(s), "
             "%d cut file(s), %s bytes of source",
             upload_id, _n_clips, _cuts.get("cuts"), _cuts.get("files"),
             (_gone or {}).get("freed_bytes"))
    return dict(_gone or {}, ok=True, deleted=upload_id,
                clips=_n_clips, cuts=_cuts.get("cuts"),
                cut_files=_cuts.get("files"))


@router.get("/raw/{upload_id}/produce-report")
def flow_produce_report(upload_id: int, db: Session = Depends(get_db)):
    """What the last produce on this recording was trying to do.

    THE SAME RUN THE PRODUCTION PAGE NARRATES. The flow's phase 3 and
    the Production page's "Produce from ascents" are one function --
    `_produce_run` -- and the only difference between them is which
    key the live progress is filed under, which is what decides
    whether the card narrates it or the modal does. So the flow could
    run the identical detector and show none of its reasoning, and
    "why did it produce that" had no answer on this page.

    Served from the row rather than from a running process's memory,
    so it survives the run that made it and a backend restart. See
    `_reduce_produce_report` for what is kept and what is dropped.
    """
    row = db.get(LongVideoUpload, upload_id)
    if not row:
        raise HTTPException(404, "recording not found")
    rep = row.produce_report
    return {
        "ok": bool(rep),
        "upload_id": upload_id,
        "at": (row.produce_report_at.isoformat()
               if row.produce_report_at else None),
        # NOT AN ERROR. A recording that has never been produced, or
        # one produced before this was kept, simply has nothing to
        # show -- and saying so is different from failing.
        "reason": None if rep else (
            "no produce report is kept for this recording — it has not "
            "been produced since the report started being saved. Start "
            "the flow, or produce it, and the work will be here."),
        "report": rep,
    }


@router.post("/raw/{upload_id}/claim")
def claim_clips(upload_id: int, db: Session = Depends(get_db)):
    """Adopt clips produced for this recording FROM this page.

    WHY THIS EXISTS. The columns show what the flow produced --
    `flow_run_at` is the stamp, and filtering on it is what stops a
    thousand unrelated clips burying the two an operator is looking
    at. The stamp is put on during a flow run.

    But editing a draft here, or adding a swing here, goes through the
    wizard's produce, and that writes a BRAND NEW clip row: the old
    one is replaced, the new one has no stamp, and the corrected draft
    therefore vanished from the column it was corrected in. Which
    reads as the edit having deleted the clip.

    So the flow adopts what it asked for. Called by the page once the
    produce it started has finished, and deliberately NOT on every
    poll: a clip produced from the Production page is not this flow's
    output, and quietly claiming it would make the stamp mean "some
    clip of a recording the flow has touched" instead.

    Idempotent. Clips already stamped keep their stamp and their cut.
    """
    row = db.get(LongVideoUpload, upload_id)
    if not row:
        raise HTTPException(404, "recording not found")
    # THE CUT WINDOWS FROM THE ROWS, in the shape `_claim_clips` reads
    # them -- it was written against a run's report, and the report is
    # long gone by the time an operator edits a draft.
    cuts = [{"id": k.id, "start_sec": k.start_sec, "end_sec": k.end_sec}
            for k in (db.query(AudioCut)
                      .filter(AudioCut.long_upload_id == upload_id)
                      .order_by(AudioCut.idx.asc()).all())]
    claimed, matched = _claim_clips(db, row, cuts)
    _superseded = _one_clip_per_cut(db, upload_id)
    return {"ok": True, "upload_id": upload_id,
            "claimed": claimed, "matched": matched,
            "cuts": len(cuts), "superseded": _superseded,
            "unplaced": _unplaced_clips(db, upload_id)}


def claim_produced_clips(upload_id: int) -> dict:
    """The claim above, from the server, with its own session.

    CALLED WHEN A PRODUCE STARTED FROM THIS PAGE FINISHES, by the job
    itself rather than by the browser. The page claims too, on its own
    poll, and this is idempotent -- but the page can only claim while
    it is open, and an operator who plots a swing and then closes the
    tab had produced a clip that no column would ever show. The work
    was done and invisible, which is the one failure shape worth
    spending code on.
    """
    from ..database import SessionLocal

    db = SessionLocal()
    try:
        row = db.get(LongVideoUpload, upload_id)
        if row is None:
            return {"ok": False, "why": "recording not found"}
        cuts = [{"id": k.id, "start_sec": k.start_sec, "end_sec": k.end_sec}
                for k in (db.query(AudioCut)
                          .filter(AudioCut.long_upload_id == upload_id)
                          .order_by(AudioCut.idx.asc()).all())]
        claimed, matched = _claim_clips(db, row, cuts)
        _sup = _one_clip_per_cut(db, upload_id)
        log.info("flow: upload %s -- claimed %d clip(s) after the produce "
                 "finished, %d matched, %d superseded",
                 upload_id, claimed, matched, len(_sup))
        return {"ok": True, "claimed": claimed, "matched": matched,
                "superseded": _sup,
                "unplaced": _unplaced_clips(db, upload_id)}
    finally:
        db.close()


def _unplaced_clips(db, upload_id: int) -> int:
    """Clips of this recording the flow made but could not place.

    STATE, NOT THE RESULT OF THIS PASS. The page used to read "no cut
    was matched on this pass" as "the clip has no cut", which was the
    same sentence only while every produce was placed by the time
    matcher. It is not: `link_produced_cut` refuses to place a clip
    whose swing has drifted out of its cut's window, and that refusal
    stamps the clip itself -- so the pass after it matches nothing and
    claims nothing, and the page fell silent about the one clip it was
    supposed to explain.

    Never raises: it only decides the wording of a notice.
    """
    try:
        return int(db.query(VideoClip)
                   .filter(VideoClip.long_upload_id == upload_id,
                           VideoClip.flow_run_at.isnot(None),
                           VideoClip.audio_cut_id.is_(None)).count())
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: could not count the unplaced clips on %s: %s",
                    upload_id, exc)
        return 0


def _one_clip_per_cut(db, upload_id: int) -> list:
    """Leave one draft per swing, the newest, and say which went.

    TWO TILES READING "SWING 5" IS NOT A DISPLAY PROBLEM. Producing a
    swing by hand from its cut adds a NEW swing to the recording's
    edit list -- a slot nothing has produced yet -- and the renderer's
    single-swing replace only drops the clip belonging to the slot it
    is producing. So the clip the earlier run made for that same cut
    is not its business and survives, and the column shows the shot
    twice: the one that was just corrected, and the one it was
    supposed to replace, indistinguishable from each other.

    A re-produce of a swing supersedes it. The newest clip of a cut
    wins -- it is the one the operator just made -- and the older ones
    go through the console's own delete, which is the only thing that
    knows the four foreign keys pointing at a clip.

    ONLY WHERE THE CUT IS THE SAME. A clip matched to no cut is not
    evidence of anything and is left alone; so is a clip that has been
    broadcast, because that is a retraction and not a tidy-up.

    Returns the clips it removed, each with the reason, so the page
    can say what happened rather than having a tile vanish.
    """
    from .admin import delete_clip

    gone: list = []
    try:
        _by_cut: dict = {}
        for c in (db.query(VideoClip)
                  .filter(VideoClip.long_upload_id == upload_id,
                          VideoClip.audio_cut_id.isnot(None))
                  .order_by(VideoClip.id.desc()).all()):
            _by_cut.setdefault(int(c.audio_cut_id), []).append(c)
        for _cut_id, _clips in _by_cut.items():
            # Newest first, so everything after the head is superseded.
            for c in _clips[1:]:
                if _is_broadcast(c):
                    log.info("flow: clip %s of cut %s is superseded but has "
                             "been broadcast — left alone", c.id, _cut_id)
                    continue
                _k = db.get(AudioCut, _cut_id)
                _idx = getattr(_k, "idx", None)
                try:
                    delete_clip(c.id, keep_swing=True, db=db)
                except Exception as exc:  # noqa: BLE001
                    log.warning("flow: could not supersede clip %s: %s",
                                c.id, exc)
                    continue
                gone.append({
                    "clip_id": c.id, "cut_id": _cut_id,
                    "swing": None if _idx is None else int(_idx) + 1,
                    "why": ("replaced by a newer draft of the same swing"),
                })
        if gone:
            log.info("flow: upload %s -- %d superseded draft(s) removed: %s",
                     upload_id, len(gone), [g["clip_id"] for g in gone])
    except Exception as exc:  # noqa: BLE001
        log.warning("flow: could not tidy the drafts on %s: %s",
                    upload_id, exc)
    return gone


@router.get("/raw/{upload_id}/status")
def flow_status(upload_id: int):
    """How the run is going, or how it went.

    AND A WIZARD PRODUCE ON THE SAME RECORDING, which is a different
    run under a different key and was invisible here.

    THE FAILURE THIS FIXES. Editing a draft from this page calls the
    wizard's produce, which RETURNS AS SOON AS THE JOB IS QUEUED --
    the render takes a minute on a thread. The page reloaded its
    columns the instant the modal closed, read the clip that was still
    being replaced, and then never asked again. So the draft an
    operator had just corrected sat there as the old one until they
    reloaded the whole page by hand, which looks exactly like the edit
    having done nothing.

    One `running` for the page to poll, whichever kind started the
    work, so the existing tick covers both: it reloads the columns
    when the work stops, and that is when there is something new to
    see. `produce_running` stays separate because the two are not the
    same event and a caller may want to say which.
    """
    from .admin import (_debugx_get, _debugx_status, _json_safe,
                        produce_inflight)

    out = dict(_debugx_status("flow", upload_id) or {})
    _p = _debugx_get("produce", upload_id) or {}
    _busy = bool(_p.get("running"))
    out["produce_running"] = _busy
    out["produce_stage"] = _p.get("stage") if _busy else None
    out["produce_done"] = _p.get("done") if _busy else None
    out["produce_total"] = _p.get("total") if _busy else None
    # ── AND WHAT HAPPENED WHEN IT STOPPED ───────────────────────────
    #
    # A PRODUCE THAT FAILS LOOKED EXACTLY LIKE ONE THAT WORKED. The
    # job sets `running=False`, `stage="failed"` and the reason, and
    # none of that was passed on: the page saw the work stop, claimed
    # nothing (there was nothing to claim), reloaded a column that had
    # not changed, and said "produced." The operator watched the
    # notice disappear and was left looking for a clip that was never
    # written, with the reason sitting in a dict two functions away.
    out["produce_error"] = _p.get("error")
    out["produce_last_stage"] = _p.get("stage")
    out["produce_failed"] = bool(
        not _busy and (_p.get("error") or _p.get("stage") == "failed"))
    # HOW MANY ARE OUT ON THIS RECORDING, this one included. One
    # produce runs at a time site-wide, so a second swing plotted
    # while the first is rendering is queued, not refused -- and an
    # operator who cannot see that has no way to tell a queued job
    # from a click that did not register.
    out["produce_queued"] = produce_inflight(upload_id)
    # Which swing the produce is on, when it says (1-based).
    out["produce_swing"] = _p.get("swing") if _busy else None
    # ── THREE FLAGS, BECAUSE THEY ANSWER THREE QUESTIONS ────────────
    #
    # `running` IS THE FLOW'S OWN, and it is what the raw card reads.
    # It used to be the two folded together, which put "RUNNING…" on
    # the recording while an operator was producing one swing by hand
    # from its cut -- the page going backwards to stage 1 for work
    # that belongs to stage 3. Producing a draft is not the recording
    # being re-cut.
    #
    # `produce_running` is the wizard's, and belongs in the drafts
    # column where that work shows up.
    #
    # `busy` is "anything at all", which is what the POLLER wants: it
    # has to keep asking until both have stopped, and a poller that
    # reads `running` alone would stop while a produce was still going
    # and never claim the clip it wrote.
    out["flow_running"] = bool(out.get("running"))
    out["busy"] = bool(out.get("running")) or _busy
    out["running"] = bool(out.get("running"))
    return _json_safe(out)


# ── GROUPS: A ROUND'S SWINGS, AS THE DAY WENT ──────────────────────
#
# "Tuesday, November 24th — Group 1". A group is the swings inside
# seven minutes of the FIRST swing in it, numbered from 1 as the day
# goes on.
#
# SEVEN MINUTES FROM THE GROUP'S START, not from the previous swing.
# A rolling gap would let a group run for hours whenever swings
# happened to arrive every six minutes -- the window would never
# close, and "Group 1" would mean the morning. From the start, a group
# is at most seven minutes long, which is what makes the number worth
# printing beside a clip.
#
# IN THE COURSE'S OWN DAY, not UTC. The columns are naive UTC; a swing
# at 19:30 Central is the 25th in UTC and the 24th to everybody who
# was standing there. Grouping on the UTC date would split one evening
# across two days and number both from 1.
GROUP_WINDOW_SEC = 7 * 60
GROUP_TZ = "America/Chicago"


def _ordinal(n: int) -> str:
    if 11 <= (n % 100) <= 13:
        return "%dth" % n
    return "%d%s" % (n, {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def _local_dt(dt):
    """A naive-UTC column as the time it was where the camera stands."""
    if dt is None:
        return None
    try:
        from zoneinfo import ZoneInfo
        _d = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        return _d.astimezone(ZoneInfo(GROUP_TZ))
    except Exception:  # noqa: BLE001
        return dt


def assign_groups(rows):
    """Number each row's group, in place, oldest first.

    `rows` are dicts carrying `captured_at`; each gets `group_number`
    and `group_label`. A row with no capture time gets neither — it
    cannot be placed in a day, and putting it in Group 1 would make it
    look like the first swing of the morning.
    """
    from datetime import datetime as _dt

    def _parse(s):
        if not s:
            return None
        try:
            return _dt.fromisoformat(str(s).replace("Z", "+00:00"))
        except ValueError:
            return None

    dated = sorted(
        ((r, _local_dt(_parse(r.get("captured_at")))) for r in rows),
        key=lambda p: (p[1] is None, p[1] or 0))
    by_day: dict = {}
    for r, when in dated:
        if when is None:
            continue
        day = when.date()
        st = by_day.get(day)
        if st is None or (when - st["start"]).total_seconds() > GROUP_WINDOW_SEC:
            st = {"n": (st["n"] + 1) if st else 1, "start": when}
            by_day[day] = st
        r["group_number"] = st["n"]
        r["group_label"] = "%s, %s %s — Group %d" % (
            when.strftime("%A"), when.strftime("%B"),
            _ordinal(when.day), st["n"])
    return rows


@router.delete("/clips/{clip_id}")
def delete_flow_clip(clip_id: int, db: Session = Depends(get_db)):
    """Throw a draft away.

    DELEGATES TO THE CONSOLE'S OWN CLIP DELETE, which is the only one
    that knows what deleting a clip entails. This had its own copy
    that removed the row and its obvious files, and four real foreign
    keys still pointed at it -- camera_events.produced_clip_id is
    stamped on every clip the moment it is produced -- so every delete
    raised an IntegrityError and 500'd with the clip still there.

    Rewriting that list here would have been a second answer to "what
    does deleting a clip mean", and the second answer is always the
    one that is missing a table. The flow adds only what is its own:
    a clip that has gone out is not thrown away by a stray click, and
    the cut it came from goes back to unproduced -- the swing still
    happened, and it is now a swing nothing was made from, which is
    what the cuts column is for.

    AND THE SWING STAYS (`keep_swing`). On the Broadcast page the tile
    an operator deletes IS the swing; here it is a DRAFT of one, and
    the swing is the audio cut beside it. Removing the swing from the
    recording's edit list would mean a deleted draft could only be
    replaced by re-running the whole flow, audio detection included --
    so the entry stays, minus its `clip_id`, and the draft can be made
    again from what is already measured.
    """
    from .admin import delete_clip

    c = db.get(VideoClip, clip_id)
    if not c:
        raise HTTPException(404, "clip not found")
    if _is_broadcast(c):
        raise HTTPException(
            409, "this clip has been broadcast — un-broadcast it first if "
                 "you really mean to delete it")
    # BEFORE THE DELETE, because afterwards there is no row to read the
    # cut id off.
    _cut_id = c.audio_cut_id
    out = delete_clip(clip_id, keep_swing=True, db=db)
    if _cut_id:
        k = db.get(AudioCut, _cut_id)
        if k is not None:
            k.produced = False
            db.commit()
    return dict(out or {}, ok=True, deleted=clip_id, freed_cut=_cut_id)