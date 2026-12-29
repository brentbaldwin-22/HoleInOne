from __future__ import annotations

import logging
import mimetypes
import os
import re
import sys
from pathlib import Path

# Silence the libav decoder inside cv2 before any service module
# imports cv2. The Pi's cv2.VideoWriter-with-mp4v output contains
# minor bitstream quirks that libav's H.264 decoder logs as NAL-unit
# warnings on every frame. Production still produces the right
# composite, but the warnings flood uvicorn's stderr at 30 fps × N
# clips. -8 = AV_LOG_QUIET — caught at first FFmpeg backend init,
# so this has to land before any cv2.VideoCapture call.
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")

# ── AND THE OTHER POOLS NOBODY SIZED ───────────────────────────────
#
# OpenCV's thread count is set at startup from the cgroup quota. The
# numerical libraries underneath numpy are not: OpenBLAS, MKL and
# OpenMP each read the HOST's core count at import and size a pool
# from it. On a box showing 32 cores with one core of quota that is
# three more pools of 32 threads, started before anything has had a
# chance to tell them otherwise.
#
# THEY ARE READ AT IMPORT, so this has to happen before anything
# pulls in numpy -- which is every service module. `cpu` imports
# nothing but os, pathlib and logging, so it is safe this early.
#
# `setdefault`, so a deployment that has made its own decision keeps
# it, and 0 or an unreadable quota leaves every one of them alone.
try:
    from .services.cpu import effective_cpus as _eff

    _n = str(max(1, _eff()))
    for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
               "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
               "VECLIB_MAXIMUM_THREADS"):
        os.environ.setdefault(_v, _n)
except Exception:  # noqa: BLE001
    # A box we cannot read is a box we leave alone. Guessing here
    # would be worse than the default.
    pass

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import settings
from .database import Base, engine
from .routers import (
    admin, auth, broadcast, cameras, claims, gallery, operator,
    production_flow, public, reviews, webhooks,
)
from .services import storage, swing_prewarm, thanks

# Our internal loggers (`golfreelz.tracer`, `golfreelz.admin`, etc.) default to
# WARNING and uvicorn doesn't configure them, so INFO diagnostics were never
# making it to the Replit console. Attach a stdout handler at INFO once at
# import time so retry / encode / heatmap stats show up next to uvicorn's own
# request logs.
_glog = logging.getLogger("teevision")
_glog.setLevel(logging.INFO)
if not _glog.handlers:
    _h = logging.StreamHandler(sys.stdout)
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    _glog.addHandler(_h)

app = FastAPI(title="TeeVision API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # tighten for prod
    allow_methods=["*"],
    allow_headers=["*"],
    # A browser cannot read a custom RESPONSE header unless it is named
    # here, whatever allow_headers says — that one is about the request.
    # The camera snapshot carries its capture time this way, and in dev
    # (Vite on another origin) the picture would otherwise arrive with no
    # idea when it was taken.
    expose_headers=["X-Captured-At", "X-Stale-After"],
)


def _migrate() -> None:
    """Lightweight idempotent column additions for in-place upgrades.

    SQLAlchemy's create_all only creates missing tables, not missing
    columns on existing ones. Replit's hosted DB persists across deploys,
    so we ALTER TABLE here for any new fields V0+ has added.
    """
    inspector = inspect(engine)
    if "participants" not in inspector.get_table_names():
        return
    cols_info = {c["name"]: c for c in inspector.get_columns("participants")}
    cols = set(cols_info)
    statements = []
    if "selfie_path" not in cols:
        statements.append("ALTER TABLE participants ADD COLUMN selfie_path VARCHAR(500)")
    if "appearance_embedding" not in cols:
        # Both SQLite and Postgres accept JSON; SQLite stores as TEXT.
        statements.append("ALTER TABLE participants ADD COLUMN appearance_embedding JSON")
    if "summary_sent_at" not in cols:
        statements.append("ALTER TABLE participants ADD COLUMN summary_sent_at TIMESTAMP")
    if "user_id" not in cols:
        statements.append("ALTER TABLE participants ADD COLUMN user_id INTEGER")
    if "refunded_at" not in cols:
        statements.append("ALTER TABLE participants ADD COLUMN refunded_at TIMESTAMP")
    if "thanks_due_at" not in cols:
        statements.append("ALTER TABLE participants ADD COLUMN thanks_due_at TIMESTAMP")
    if "thanks_sent_at" not in cols:
        statements.append("ALTER TABLE participants ADD COLUMN thanks_sent_at TIMESTAMP")
    if "swing_review" not in cols:
        statements.append("ALTER TABLE participants ADD COLUMN swing_review JSON")
    if "swing_review_due_at" not in cols:
        statements.append(
            "ALTER TABLE participants ADD COLUMN swing_review_due_at TIMESTAMP")
    # Old schema had playing_order NOT NULL. The matcher no longer uses it,
    # so drop the constraint on Postgres (SQLite can't ALTER nullability
    # and enforces it loosely anyway).
    if engine.dialect.name == "postgresql":
        po = cols_info.get("playing_order")
        if po is not None and po.get("nullable") is False:
            statements.append("ALTER TABLE participants ALTER COLUMN playing_order DROP NOT NULL")

    # Course additions
    if "courses" in inspector.get_table_names():
        course_cols = {c["name"] for c in inspector.get_columns("courses")}
        if "livestream_url" not in course_cols:
            statements.append("ALTER TABLE courses ADD COLUMN livestream_url VARCHAR(500)")
        if "hole_yardages" not in course_cols:
            statements.append("ALTER TABLE courses ADD COLUMN hole_yardages JSON")
            # Backfill existing rows so API responses don't surface NULL.
            statements.append("UPDATE courses SET hole_yardages = '{}' WHERE hole_yardages IS NULL")
        else:
            statements.append("UPDATE courses SET hole_yardages = '{}' WHERE hole_yardages IS NULL")
        if "operator_password_hash" not in course_cols:
            statements.append("ALTER TABLE courses ADD COLUMN operator_password_hash VARCHAR(200)")
        if "tee_boxes" not in course_cols:
            # Per-hole, per-day ball search areas. Left NULL: no box for
            # a hole/day simply falls back the way it did before.
            statements.append("ALTER TABLE courses ADD COLUMN tee_boxes JSON")
        if "gate_tuning" not in course_cols:
            # Per-hole detector gate tuning. NULL runs the module
            # defaults, exactly as every hole did before this existed.
            statements.append("ALTER TABLE courses ADD COLUMN gate_tuning JSON")
        if "ball_sizes" not in course_cols:
            # Calibrated ball radius per hole. NULL falls back to the
            # size-agnostic filters, exactly as before.
            statements.append("ALTER TABLE courses ADD COLUMN ball_sizes JSON")
        # tee-sheet integration fields. Added to the model but historically
        # missing from this migrator, which 500'd every GET /courses on
        # prod (SELECT of a column that didn't exist). Backfill the
        # provider so CourseOut's required `tee_sheet_provider: str` never
        # sees NULL on pre-existing rows.
        if "tee_sheet_provider" not in course_cols:
            statements.append(
                "ALTER TABLE courses ADD COLUMN tee_sheet_provider VARCHAR(40) DEFAULT 'mock'"
            )
            statements.append(
                "UPDATE courses SET tee_sheet_provider = 'mock' WHERE tee_sheet_provider IS NULL"
            )
        else:
            statements.append(
                "UPDATE courses SET tee_sheet_provider = 'mock' WHERE tee_sheet_provider IS NULL"
            )
        if "tee_sheet_config" not in course_cols:
            statements.append("ALTER TABLE courses ADD COLUMN tee_sheet_config JSON")
            statements.append(
                "UPDATE courses SET tee_sheet_config = '{}' WHERE tee_sheet_config IS NULL"
            )
        else:
            statements.append(
                "UPDATE courses SET tee_sheet_config = '{}' WHERE tee_sheet_config IS NULL"
            )

    # LongVideoUpload additions — background-job UX fields.
    if "long_video_uploads" in inspector.get_table_names():
        lvu_cols = {c["name"] for c in inspector.get_columns("long_video_uploads")}
        if "processing_status" not in lvu_cols:
            statements.append(
                "ALTER TABLE long_video_uploads ADD COLUMN processing_status VARCHAR(20) DEFAULT 'completed'"
            )
            # Existing rows predate the background-job flow — backfill as
            # completed so the UI doesn't flag them as stuck.
            statements.append(
                "UPDATE long_video_uploads SET processing_status = 'completed' WHERE processing_status IS NULL"
            )
        if "processing_started_at" not in lvu_cols:
            statements.append(
                "ALTER TABLE long_video_uploads ADD COLUMN processing_started_at TIMESTAMP"
            )
        if "processing_completed_at" not in lvu_cols:
            statements.append(
                "ALTER TABLE long_video_uploads ADD COLUMN processing_completed_at TIMESTAMP"
            )
        if "last_error" not in lvu_cols:
            statements.append(
                "ALTER TABLE long_video_uploads ADD COLUMN last_error TEXT"
            )
        if "swing_count" not in lvu_cols:
            statements.append(
                "ALTER TABLE long_video_uploads ADD COLUMN swing_count VARCHAR(20) DEFAULT 'multiple'"
            )
            statements.append(
                "UPDATE long_video_uploads SET swing_count = 'multiple' WHERE swing_count IS NULL"
            )
        if "edit_metrics" not in lvu_cols:
            statements.append("ALTER TABLE long_video_uploads ADD COLUMN edit_metrics JSON")
        if "camera_event_id" not in lvu_cols:
            statements.append(
                "ALTER TABLE long_video_uploads ADD COLUMN camera_event_id INTEGER"
            )

    # VideoClip additions
    if "video_clips" in inspector.get_table_names():
        clip_cols = {c["name"] for c in inspector.get_columns("video_clips")}
        if "delivered_at" not in clip_cols:
            statements.append("ALTER TABLE video_clips ADD COLUMN delivered_at TIMESTAMP")
        if "distance_from_pin_feet" not in clip_cols:
            statements.append("ALTER TABLE video_clips ADD COLUMN distance_from_pin_feet INTEGER")
        if "tracer_url" not in clip_cols:
            statements.append("ALTER TABLE video_clips ADD COLUMN tracer_url TEXT")
        if "tee_clip_url" not in clip_cols:
            statements.append("ALTER TABLE video_clips ADD COLUMN tee_clip_url TEXT")
        if "is_highlight" not in clip_cols:
            # SQLite allows BOOLEAN; Postgres treats it as BOOLEAN natively.
            statements.append("ALTER TABLE video_clips ADD COLUMN is_highlight BOOLEAN DEFAULT FALSE")
            statements.append("UPDATE video_clips SET is_highlight = FALSE WHERE is_highlight IS NULL")
        if "highlight_tag" not in clip_cols:
            statements.append("ALTER TABLE video_clips ADD COLUMN highlight_tag VARCHAR(60)")
        if "long_upload_id" not in clip_cols:
            statements.append("ALTER TABLE video_clips ADD COLUMN long_upload_id INTEGER")
        if "tracer_diagnostics" not in clip_cols:
            statements.append("ALTER TABLE video_clips ADD COLUMN tracer_diagnostics JSON")
        if "swing_review" not in clip_cols:
            statements.append("ALTER TABLE video_clips ADD COLUMN swing_review JSON")

    # CameraEvent additions
    if "camera_events" in inspector.get_table_names():
        ce_cols = {c["name"] for c in inspector.get_columns("camera_events")}
        if "stop_signal_at" not in ce_cols:
            statements.append(
                "ALTER TABLE camera_events ADD COLUMN stop_signal_at TIMESTAMP"
            )
        if "tee_recording_started_at" not in ce_cols:
            statements.append(
                "ALTER TABLE camera_events ADD COLUMN tee_recording_started_at TIMESTAMP"
            )
        if "green_recording_started_at" not in ce_cols:
            statements.append(
                "ALTER TABLE camera_events ADD COLUMN green_recording_started_at TIMESTAMP"
            )
        if "impact_at" not in ce_cols:
            statements.append(
                "ALTER TABLE camera_events ADD COLUMN impact_at TIMESTAMP"
            )
        for _c in ("tee_clock_offset_sec", "tee_clock_error_sec",
                   "green_clock_offset_sec", "green_clock_error_sec"):
            if _c not in ce_cols:
                statements.append(
                    f"ALTER TABLE camera_events ADD COLUMN {_c} DOUBLE PRECISION"
                )
        if "swing_analysis" not in ce_cols:
            statements.append(
                "ALTER TABLE camera_events ADD COLUMN swing_analysis JSON"
            )
        for _c in ("tee_gaps", "green_gaps"):
            if _c not in ce_cols:
                statements.append(
                    f"ALTER TABLE camera_events ADD COLUMN {_c} JSON"
                )
        if "tee_box_roi_at_trigger" not in ce_cols:
            statements.append(
                "ALTER TABLE camera_events "
                "ADD COLUMN tee_box_roi_at_trigger JSON"
            )
        if "trigger_detail" not in ce_cols:
            statements.append(
                "ALTER TABLE camera_events ADD COLUMN trigger_detail JSON"
            )
        if "produce_retries" not in ce_cols:
            statements.append(
                "ALTER TABLE camera_events ADD COLUMN produce_retries "
                "INTEGER DEFAULT 0"
            )
            # Belt and braces for any dialect that back-fills NULL
            # rather than the default: the sweeper reads this as a
            # budget, and NULL is not a number.
            statements.append(
                "UPDATE camera_events SET produce_retries = 0 "
                "WHERE produce_retries IS NULL"
            )

    # Camera additions — per-camera trigger kill-switch.
    if "cameras" in inspector.get_table_names():
        cam_cols = {c["name"] for c in inspector.get_columns("cameras")}
        for _c in ("sky_line_frac", "search_left_frac",
                   "search_right_frac"):
            if _c not in cam_cols:
                statements.append(
                    f"ALTER TABLE cameras ADD COLUMN {_c} FLOAT"
                )
        if "tee_box_roi_days" not in cam_cols:
            statements.append(
                "ALTER TABLE cameras ADD COLUMN tee_box_roi_days JSON"
            )
        if "triggering_enabled" not in cam_cols:
            statements.append(
                "ALTER TABLE cameras ADD COLUMN triggering_enabled BOOLEAN DEFAULT TRUE"
            )
            # Existing cameras default to triggering-on so behavior is
            # unchanged until the operator flips the switch.
            statements.append(
                "UPDATE cameras SET triggering_enabled = TRUE WHERE triggering_enabled IS NULL"
            )
        # WHICH of the two trigger mechanisms may fire, where the switch
        # above is whether any may. Both default TRUE and are backfilled
        # TRUE, so every camera already in the field behaves exactly as
        # it did until an operator turns one off on the Cameras page.
        if "audio_info" not in cam_cols:
            statements.append("ALTER TABLE cameras ADD COLUMN audio_info JSON")
        if "audio_info_at" not in cam_cols:
            statements.append(
                "ALTER TABLE cameras ADD COLUMN audio_info_at TIMESTAMP")
        for _tc in ("audio_trigger_enabled", "dwell_trigger_enabled"):
            if _tc not in cam_cols:
                statements.append(
                    f"ALTER TABLE cameras ADD COLUMN {_tc} BOOLEAN DEFAULT TRUE"
                )
                statements.append(
                    f"UPDATE cameras SET {_tc} = TRUE WHERE {_tc} IS NULL"
                )
        if "green_homography" not in cam_cols:
            statements.append(
                "ALTER TABLE cameras ADD COLUMN green_homography JSON"
            )
        if "green_roi" not in cam_cols:
            statements.append(
                "ALTER TABLE cameras ADD COLUMN green_roi JSON"
            )
        if "ball_side" not in cam_cols:
            statements.append(
                "ALTER TABLE cameras ADD COLUMN ball_side VARCHAR(10)"
            )

    # Generic backstop: add ANY column defined on a model but missing from
    # its existing table. The explicit ALTERs above cover special cases
    # (value backfills, dropping a NOT NULL); this catches plain additions
    # so the hand-maintained list can't silently drift from the models and
    # 500 a SELECT — which is exactly what happened when courses gained
    # tee_sheet_provider / tee_sheet_config without a matching entry here.
    # Added nullable: we can't backfill a value generically, and every
    # column added post-hoc is either nullable or has a Python-side default.
    import re

    already = set()
    for _s in statements:
        _m = re.search(r"ADD COLUMN (\w+)", _s)
        _t = re.search(r"ALTER TABLE (\w+)", _s)
        if _m and _t:
            already.add((_t.group(1), _m.group(1)))
    existing_tables = set(inspector.get_table_names())
    # .tables.values() (not sorted_tables) — ordering is irrelevant for
    # independent ADD COLUMNs, and sorted_tables warns/raises on the
    # camera_events↔video_clips FK cycle.
    for table in Base.metadata.tables.values():
        if table.name not in existing_tables:
            continue  # create_all makes whole missing tables correctly
        have = {c["name"] for c in inspector.get_columns(table.name)}
        for col in table.columns:
            if col.name in have or col.primary_key:
                continue
            if (table.name, col.name) in already:
                continue
            try:
                coltype = col.type.compile(dialect=engine.dialect)
            except Exception:
                continue
            statements.append(
                f"ALTER TABLE {table.name} ADD COLUMN {col.name} {coltype}"
            )

    if not statements:
        return
    # Run each statement in its own transaction, best-effort, so one bad
    # ALTER (e.g. a type the dialect won't add in place) can't roll back
    # every other fix and leave the schema stuck.
    mlog = logging.getLogger("teevision.migrate")
    ran = 0
    for stmt in statements:
        try:
            with engine.begin() as conn:
                conn.execute(text(stmt))
            ran += 1
        except Exception as exc:  # noqa: BLE001
            mlog.warning("migrate: skipped failing statement [%s]: %s", stmt, exc)

    # Drop every pooled connection after DDL. Postgres caches the result-type
    # plan of a prepared statement per connection; a SELECT compiled before
    # these ALTER TABLE ... ADD COLUMN runs will then fail with "cached plan
    # must not change result type" on any connection the migration reused —
    # which 500'd GET /courses right after the very deploy that added the
    # columns, even though the schema and data were correct. Disposing forces
    # fresh connections (and fresh plans) for all real request traffic.
    if ran:
        engine.dispose()
        mlog.info("migrate: applied %d statement(s); connection pool reset", ran)


def _sweep_d3_previews() -> None:
    """Clear aged-out Debug3 preview clips at boot. Each run also sweeps
    its own, but a run killed by a restart never got the chance."""
    try:
        from .routers.admin import sweep_d3_previews

        n = sweep_d3_previews()
        if n:
            _glog.info("startup: swept %d stale d3clip preview(s)", n)
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: d3clip sweep failed: %s", exc)


def _reap_orphaned_jobs() -> None:
    """A backend restart kills any in-flight produce thread, but the
    LongVideoUpload row stays stuck at 'processing'/'pending' (the dead thread
    never flipped it) — so the UI shows "Production in Progress" forever and
    the Produce endpoint refuses to re-run it. On startup nothing is actually
    running, so mark any such row failed to clear the state."""
    from datetime import datetime

    from .database import SessionLocal
    from .models import CameraEvent, LongVideoUpload

    db = SessionLocal()
    try:
        stuck = (
            db.query(LongVideoUpload)
            .filter(LongVideoUpload.processing_status.in_(["processing", "pending"]))
            .all()
        )
        _requeued = 0
        for row in stuck:
            row.processing_status = "failed"
            row.processing_completed_at = datetime.utcnow()
            row.last_error = "interrupted (backend restarted)"
            # A CAMERA EVENT IS NOT A WIZARD UPLOAD. Nobody is going to
            # come and press Produce on it: the clips arrived on their
            # own and the only reason this row is orphaned is that the
            # restart killed the queue. Failing it and walking away is
            # what left events frozen with both clips sitting on disk.
            #
            # So hand it back to the stalled-event sweeper by putting
            # the event in the status that sweeper looks for. The
            # sweeper's retry budget still bounds it, which matters
            # here: an upload that kills the process on produce would
            # otherwise be re-queued on every boot forever -- a crash
            # loop built out of a recovery mechanism.
            ev_id = getattr(row, "camera_event_id", None)
            if not ev_id:
                continue
            ev = db.get(CameraEvent, ev_id)
            if ev is None or ev.status in ("processed", "failed"):
                continue
            ev.status = (
                "paired_uploaded" if ev.green_clip_filename else "tee_uploaded"
            )
            ev.last_error = None
            _requeued += 1
        if stuck:
            db.commit()
            _glog.info(
                "startup: reaped %d orphaned in-progress upload(s), "
                "%d handed back to the camera-event sweeper",
                len(stuck), _requeued,
            )
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: reap orphaned jobs failed: %s", exc)
        db.rollback()
    finally:
        db.close()


def _heal_broadcast_flags() -> None:
    """Put the clips that were broadcast into silence onto the channel.

    WHAT WENT WRONG. The Production Flow page's Broadcast button set
    `broadcast_at` and nothing else. The Broadcast channel is
    `is_highlight`: the Broadcast page's list, `/broadcast/channels`,
    every channel playlist and `/broadcast/next` read that column and
    no other. So a press on that page moved a clip nowhere at all,
    while every signal it gave back -- the button flipping to
    "un-broadcast", the strip's broadcast count, the delete guard
    refusing to throw the clip away -- said it had gone out. Around a
    hundred clips were promoted that way before anybody looked for
    them on a TV and found an empty loop.

    The button now writes both columns. This repairs the ones already
    pressed, so they do not have to be found and pressed again, and it
    is a plain catch-up rather than a migration: a clip that has a
    broadcast time has been broadcast, so it belongs on the channel.

    ONE DIRECTION ONLY. A clip flagged from the Production page has no
    broadcast time, and inventing one would claim to know an hour that
    was never recorded; the flow page reads both columns now, so it
    shows those correctly without a stamp. Idempotent: after the first
    boot that fixes them there is nothing left to match.
    """
    from .database import SessionLocal
    from .models import VideoClip

    db = SessionLocal()
    try:
        rows = (db.query(VideoClip)
                .filter(VideoClip.broadcast_at.isnot(None),
                        VideoClip.is_highlight.is_(False))
                .all())
        if not rows:
            return
        for c in rows:
            c.is_highlight = True
        db.commit()
        _glog.info("startup: put %d clip(s) that had been broadcast from the "
                   "flow page onto the Broadcast channel -- they had a "
                   "broadcast time but not the flag the channel reads",
                   len(rows))
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: broadcast flag heal failed: %s", exc)
        db.rollback()
    finally:
        db.close()


def _heal_media_urls() -> None:
    """Rewrite stored /uploads/clips media URLs whose origin doesn't match
    this instance's app_base_url. Production historically stamped clips with
    the DEV workspace domain (APP_BASE_URL leak — see the settings
    validator), so thumbnails/videos only loaded while the dev workspace
    was awake. The files themselves are fine (same names, shared bucket);
    only the stored origins are wrong, and this makes them self-heal on
    every boot."""
    import json as _json
    import re as _re

    from .config import settings
    from .database import SessionLocal
    from .models import LongVideoUpload, VideoClip

    base = (settings.app_base_url or "").rstrip("/")
    if not base.startswith("https://"):
        return  # local/dev-sandbox runs: don't rewrite anything
    pat = _re.compile(r"https?://[^/\s\"']+/uploads/clips/")
    want = base + "/uploads/clips/"

    def _fix(text: str | None) -> str | None:
        if not text or "/uploads/clips/" not in text:
            return None
        healed = pat.sub(want, text)
        return healed if healed != text else None

    db = SessionLocal()
    try:
        n = 0
        for c in db.query(VideoClip).all():
            for col in ("source_url", "thumbnail_url", "tracer_url", "tee_clip_url"):
                healed = _fix(getattr(c, col))
                if healed is not None:
                    setattr(c, col, healed)
                    n += 1
        for u in db.query(LongVideoUpload).filter(
            LongVideoUpload.edit_metrics.isnot(None)
        ):
            healed = _fix(_json.dumps(u.edit_metrics))
            if healed is not None:
                u.edit_metrics = _json.loads(healed)
                n += 1
        if n:
            db.commit()
            _glog.info("startup: healed %d media URL(s) to %s", n, base)
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: media URL heal failed: %s", exc)
        db.rollback()
    finally:
        db.close()


@app.on_event("startup")
def _startup() -> None:
    # BEFORE ANYTHING DECODES A FRAME. `os.cpu_count()` reports the
    # host's cores rather than this container's share, and OpenCV
    # believes it -- so on a throttled deployment every cv2 call runs
    # across a thread pool several times larger than the quota allows,
    # and spends its time being descheduled instead of decoding. Which
    # is one honest explanation for the same video taking minutes in one
    # place and far longer in another.
    try:
        from .services.cpu import tune_opencv
        tune_opencv()
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: could not tune opencv threads: %s", exc)
    # ── AND THE PAUSE, IF THE QUEUE WAS PAUSED ─────────────────────
    #
    # A deploy is not somebody forgetting. This used to live only in
    # memory, so every restart resumed automatic produce under an
    # operator who had deliberately stopped it.
    try:
        from .routers.admin import _load_produce_paused
        _load_produce_paused()
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: could not restore the produce pause: %s", exc)
    # ── AND THE SAVES THAT WERE STILL QUEUED ───────────────────────
    #
    # THE WHOLE POINT OF PUTTING THE QUEUE ON DISK. Records written
    # before a deploy, a crash or an out-of-memory kill are still
    # there; without this they would sit looking queued until somebody
    # happened to save something else, and an operator who saved and
    # went home would find the clip missing with nothing saying why.
    #
    # Started even when the queue is empty: the thread is what makes
    # the NEXT save run, and a save must never be the thing that
    # discovers the worker is not there.
    try:
        from .routers.admin import CLIPS_DIR as _cd
        from .routers.admin import _pq_ensure_worker
        from .services import produce_queue as _pq

        _n = len(_pq.pending(_cd))
        _pq_ensure_worker()
        if _n:
            _glog.info("startup: %d queued save(s) survived the restart "
                       "and are being produced", _n)
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: could not resume the save queue: %s", exc)
    # FIRST, so it is watching while the rest of startup runs. A
    # migration that takes eight seconds is a health check Render will
    # have already failed, and this is the only thing that would say so.
    try:
        from .services import stallwatch
        stallwatch.start()
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: stall watchdog did not start: %s", exc)
    Base.metadata.create_all(bind=engine)
    _migrate()
    _heal_media_urls()
    _heal_broadcast_flags()
    _reap_orphaned_jobs()
    _remove_retired_courses()
    _sweep_d3_previews()
    _seed_default_courses()
    _seed_showcase_slots()
    # Restart camera events nothing else will finish: a paired event whose
    # green half never arrived (produce tee-only, so a green dropout costs
    # the angle and not the shot), and one whose produce died with the
    # process and left it at "paired_uploaded" for ever.
    cameras.start_camera_event_recovery_sweeper()
    # Send the thank-you / review email once its delay has elapsed.
    thanks.start_thanks_sweeper()
    try:
        swing_prewarm.start_sweeper()
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: swing-review pre-build did not start: %s", exc)
    # Remove registrations that reached the card screen and were never
    # paid for. Left alone they showed on the roster as golfers, held a
    # place against the tee time for ever, and their gallery token could
    # claim clips -- a free round for anyone who abandoned the payment.
    try:
        from .services import abandoned
        abandoned.start_abandoned_sweeper()
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: abandoned sweeper did not start: %s", exc)
    # Age out raw camera footage. Without this the clips directory grows
    # ~0.5 GB/day and the disk fills, which presents as produce 500s
    # rather than as a storage problem.
    try:
        from .services import retention
        retention.start_retention_sweeper()
    except Exception as exc:  # noqa: BLE001
        _glog.warning("startup: retention sweeper did not start: %s", exc)


# Demo courses previously seeded into the DB that we no longer want shown
# anywhere. Safe to leave indefinitely — the deletion silently skips any
# course that still has dependent rows (bookings, cameras, etc).
_RETIRED_COURSE_NAMES = ("Kiawah Island",)


def _remove_retired_courses() -> None:
    from .database import SessionLocal
    from .models import Course

    # Leaves first, course last. Each statement is a no-op if there's
    # nothing to delete, so the whole block is idempotent.
    cascade_sql = [
        "DELETE FROM broadcast_views WHERE course_id = :c "
        "OR clip_id IN (SELECT id FROM video_clips WHERE course_id = :c)",
        "DELETE FROM camera_events WHERE course_id = :c",
        "DELETE FROM hole_in_one_events WHERE "
        "participant_id IN (SELECT p.id FROM participants p "
        "JOIN tee_times t ON p.tee_time_id = t.id WHERE t.course_id = :c) "
        "OR tee_clip_id  IN (SELECT id FROM video_clips WHERE course_id = :c) "
        "OR wide_clip_id IN (SELECT id FROM video_clips WHERE course_id = :c) "
        "OR hole_clip_id IN (SELECT id FROM video_clips WHERE course_id = :c)",
        "DELETE FROM video_clips WHERE course_id = :c",
        "DELETE FROM cameras WHERE course_id = :c",
        "DELETE FROM long_video_uploads WHERE course_id = :c",
        "DELETE FROM participants WHERE tee_time_id IN "
        "(SELECT id FROM tee_times WHERE course_id = :c)",
        "DELETE FROM tee_times WHERE course_id = :c",
        "DELETE FROM courses WHERE id = :c",
    ]

    db = SessionLocal()
    try:
        for name in _RETIRED_COURSE_NAMES:
            row = db.query(Course).filter(Course.name == name).first()
            if not row:
                continue
            cid = row.id
            try:
                for stmt in cascade_sql:
                    db.execute(text(stmt), {"c": cid})
                db.commit()
                _glog.info("removed retired course %r (id=%s) and dependents", name, cid)
            except Exception as exc:
                db.rollback()
                _glog.warning("failed to remove retired course %r: %s", name, exc)
    finally:
        db.close()


def _seed_showcase_slots() -> None:
    """Ensure positions 1/2/3 exist in the showcase table (empty by default)."""
    from .database import SessionLocal
    from .models import Showcase

    db = SessionLocal()
    try:
        existing = {s.position for s in db.query(Showcase).all()}
        for pos in (1, 2, 3):
            if pos not in existing:
                db.add(Showcase(position=pos))
        db.commit()
    finally:
        db.close()


def _seed_default_courses() -> None:
    """Ensure the demo course set exists. Adds courses by name if missing;
    never overwrites an existing course's data."""
    from .database import SessionLocal
    from .models import Course

    defaults = [
        {
            "name": "Maridoe Golf Club",
            "location": "Carrollton, TX",
            "par3_holes": [3, 8, 11, 14],
            "hole_yardages": {"3": 173, "8": 165, "11": 205, "14": 192},
            "minutes_per_hole": 14,
        },
        {
            "name": "Pebble Beach",
            "location": "Pebble Beach, CA",
            "par3_holes": [5, 7, 12, 17],
            "hole_yardages": {"5": 195, "7": 106, "12": 202, "17": 178},
            "minutes_per_hole": 14,
        },
    ]
    db = SessionLocal()
    try:
        for d in defaults:
            existing = db.query(Course).filter(Course.name == d["name"]).first()
            if existing:
                continue
            db.add(Course(**d))
        db.commit()
    finally:
        db.close()


# WHAT THIS BUILD UNDERSTANDS, so "is the backend deployed?" has an
# answer. Render auto-deploys from main, which means it is usually
# already done and nobody can tell -- /health said only that something
# was alive, and the rigs send fields an older build silently ignores.
# An agent that sends `impact_at` to a server that drops it produces a
# paired event whose green half starts recording seconds too late,
# which looks like a detector bug and is not one.
#
# A STATIC LIST, NOT A DB QUERY. This is Render's liveness probe; a
# healthcheck that touches the database turns a slow query into a
# restart loop. These names are facts about the CODE, so a constant is
# both accurate and free.
BUILD_FEATURES = (
    # /event-trigger accepts impact_at + clock_offset_sec, stores them,
    # and forwards them to the paired green's poll.
    "impact_at",
    # camera_events carries each Pi's measured NTP offset, and the
    # tee/green delta is corrected with it.
    "clock_offsets",
    # /event-trigger accepts the Pi's account of WHY it fired, stores
    # it on the event, and the admin events list serves it back. An
    # older build drops the field silently, and the page then shows
    # "not recorded" for every event on a rig that is reporting
    # perfectly well -- which reads as an agent problem and is not one.
    "trigger_detail",
)


@app.get("/health")
def health() -> dict:
    return {"ok": True, "app": "teevision", "features": list(BUILD_FEATURES)}


app.include_router(public.router)
app.include_router(gallery.router)
app.include_router(webhooks.router)
app.include_router(admin.router)
app.include_router(production_flow.router)
app.include_router(auth.router)
app.include_router(operator.router)
app.include_router(broadcast.router)
app.include_router(cameras.router)
app.include_router(reviews.router)
app.include_router(claims.router)


# --- Uploads (selfies) -------------------------------------------------------
BACKEND_ROOT = Path(__file__).resolve().parents[1]
UPLOAD_ROOT = BACKEND_ROOT / settings.upload_dir
UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
CLIPS_DIR = UPLOAD_ROOT / "clips"
CLIPS_DIR.mkdir(parents=True, exist_ok=True)


# Serve clips through a route (registered BEFORE the /uploads mount so it
# wins for this path) that rehydrates from object storage when the local
# file is gone — e.g. after a redeploy wiped the ephemeral disk. FileResponse
# honours HTTP Range requests, which Safari needs for <video> playback.

# ---------------------------------------------------------------------
# Byte-range media serving
# ---------------------------------------------------------------------
# A <video> can only SEEK if the server answers Range requests. Starlette
# did not add Range support to FileResponse until 0.45, and production
# pins fastapi==0.115, which resolves to Starlette 0.38 -- so every clip
# was served as one 200 with the whole body and the scrubber did nothing.
# Clicking ahead or back in the raw-video preview silently failed.
#
# Serving ranges here rather than bumping the framework: it is a dozen
# lines, it behaves identically on every Starlette version, and it does
# not put a dependency upgrade in the path of a course day.
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_RANGE_CHUNK = 64 * 1024


def _ranged_file(path: Path, range_header: str | None) -> Response:
    """FileResponse, or a 206 slice of it when the client asked for one."""
    size = path.stat().st_size
    m = _RANGE_RE.fullmatch((range_header or "").strip()) if range_header else None
    # No range, or one we do not understand (multi-range, garbage): hand
    # back the whole file, but SAY that ranges are available so the
    # browser knows it may ask.
    if m is None or (not m.group(1) and not m.group(2)):
        resp = FileResponse(path)
        resp.headers["Accept-Ranges"] = "bytes"
        return resp

    first, last = m.group(1), m.group(2)
    if first == "":
        # A suffix range -- "the last N bytes". This is how a browser
        # fetches the moov atom of an mp4 that is not faststart, so it
        # matters even for a clip nobody scrubs.
        n = min(int(last), size)
        start, end = size - n, size - 1
    else:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1

    if start > end or start >= size:
        return Response(
            status_code=416, headers={"Content-Range": f"bytes */{size}"},
        )

    def _iter():
        with path.open("rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = fh.read(min(_RANGE_CHUNK, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    return StreamingResponse(
        _iter(),
        status_code=206,
        headers={
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
        },
        media_type=(mimetypes.guess_type(path.name)[0]
                    or "application/octet-stream"),
    )


@app.get("/uploads/clips/{name}", include_in_schema=False)
def serve_clip(name: str, request: Request):
    safe = Path(name).name  # filenames only — no path traversal
    local = CLIPS_DIR / safe
    if not local.exists():
        storage.ensure_local(CLIPS_DIR, safe)
    if not local.exists():
        raise StarletteHTTPException(status_code=404)
    return _ranged_file(local, request.headers.get("range"))


@app.get("/uploads/clips/{sub}/{name}", include_in_schema=False)
def serve_clip_in_subdir(sub: str, name: str, request: Request):
    """A clip in a mirrored subfolder, with the same bucket fallback.

    `/uploads/clips/{name}` MATCHES ONE SEGMENT. A flow cut's URL has
    two -- `/uploads/clips/_flowcuts/flowcut-1406-00-tee.mp4` -- so it
    never reached the handler above; it fell through to the static
    mount, which reads local disk and nothing else. On a host whose
    disk is wiped by every deploy that is a 404 for every cut older
    than the last deploy, with no way to tell it from a cut that was
    never made.

    ONLY THE MIRRORED FOLDERS, and only a bare filename under one, so
    this cannot be walked outwards into the rest of the disk.
    """
    # ── AND THE LOCAL-ONLY ONES ───────────────────────────────────
    #
    # `_compare` holds the pipeline diagnostic's two throwaway clips
    # and the frames either side of their camera change. They are
    # deliberately NOT mirrored: they exist to be looked at once and
    # are swept after a day, so uploading them to the bucket would be
    # paying storage for something with a day to live.
    #
    # But they still have to be SERVED, and this route refused
    # anything outside `MIRRORED_SUBDIRS` -- so every comparison came
    # back as an empty player and three broken images, with the
    # server perfectly happy because it had written and probed the
    # files it was never asked for again.
    # `_reels` IS THE SAME KIND OF THING: a channel joined into one
    # file so a phone's player does not reload between swings. It is
    # rebuilt from clips that are already mirrored, so paying bucket
    # storage for it would be paying twice for the same seconds -- and
    # the headroom sweep deletes reels first for exactly that reason.
    # It still has to be SERVED, and a subdirectory missing from here
    # is a 404 on a URL the page was just handed.
    _local_only = ("_compare", "_reels")
    if sub not in storage.MIRRORED_SUBDIRS and sub not in _local_only:
        raise StarletteHTTPException(status_code=404)
    safe = Path(name).name
    local = CLIPS_DIR / sub / safe
    if not local.exists() and sub not in _local_only:
        storage.ensure_local(CLIPS_DIR, "%s/%s" % (sub, safe))
    if not local.exists():
        raise StarletteHTTPException(status_code=404)
    return _ranged_file(local, request.headers.get("range"))


# Serve showcase files (home page videos) with the same bucket-fallback
# behaviour — they live in uploads/showcase/ which the sweeper doesn't cover,
# so we upload them to the bucket on write and restore them here on demand.
SHOWCASE_DIR = UPLOAD_ROOT / "showcase"
SHOWCASE_DIR.mkdir(parents=True, exist_ok=True)


@app.get("/uploads/showcase/{name}", include_in_schema=False)
def serve_showcase(name: str, request: Request):
    safe = Path(name).name
    local = SHOWCASE_DIR / safe
    if not local.exists():
        storage.download(f"showcase/{safe}", local)
    if not local.exists():
        raise StarletteHTTPException(status_code=404)
    return _ranged_file(local, request.headers.get("range"))


app.mount("/uploads", StaticFiles(directory=UPLOAD_ROOT), name="uploads")

# Background mirror: push new clips into object storage so a redeploy can't
# erase footage. No-op when object storage isn't configured (local dev).
storage.start_sweeper(CLIPS_DIR)


# --- Static SPA hosting (Replit / single-port deploy) ------------------------
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

if os.environ.get("SERVE_FRONTEND") == "1" and FRONTEND_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):
        if full_path.startswith(("api/", "uploads/", "docs", "openapi.json", "redoc", "health")):
            raise StarletteHTTPException(status_code=404)
        candidate = FRONTEND_DIST / full_path
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
