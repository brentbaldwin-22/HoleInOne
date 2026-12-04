"""Device-facing endpoints for on-course capture (always-on Pi
cameras). All routes auth via the per-Camera auth_token in the URL —
the admin password and user JWTs are not in scope here. Endpoints
are designed to be called by an unattended Python agent running on a
Raspberry Pi in the field; see docs/field-deployment.md for the
deployment plan and routers/admin.py for the operator-facing CRUD
that mints the tokens these routes accept.

Flow per session (a session covers a whole group's time on the tee
box — potentially many swings — not a single swing):

  1. Tee Pi detects a person in its tee-box ROI for >=2 s.
  2. Tee Pi POSTs /event-trigger with a session_id (UUID4) it
     generated. Backend creates a CameraEvent row and pushes the
     trigger into an asyncio.Queue keyed by the paired green camera's
     id. Tee Pi starts recording from its pre-roll buffer.
  3. Green Pi is sitting in /poll-trigger long-polling. It wakes up
     with the session_id, commits its pre-roll, keeps recording.
  4. Tee Pi keeps recording until its tee box has been empty for
     no_person_timeout_seconds (default 5 s). Then it POSTs
     /event-stop, releases the writer, and uploads. /event-stop sets
     stop_signal_at on the event row.
  5. Green Pi polls /event-status every ~1 s while recording. When
     stop_signal_at is non-null it releases its writer and uploads.
     There is a hard runaway-safety cap (default 10 min) on both Pis
     in case /event-stop never arrives (tee crash, network split).
  6. Both Pis upload their MP4s via /upload-event with the shared
     session_id. As soon as the second clip lands (or the only clip,
     for unpaired-tee single-camera setups), a background thread
     runs the existing _process_long_upload_segments pipeline. Since
     the raw clips can contain multiple swings, the worker first
     auto-detects them via the same audio+motion detector the long-
     upload flow uses and produces one VideoClip per detected swing.

State that lives in-memory only:
  _pending_triggers: dict[camera_id -> asyncio.Queue] — the wake-up
  queue for the long-poll. Lost on backend restart, which is fine:
  the tee Pi will retry; the green Pi reconnects to /poll-trigger on
  its next iteration. Single-instance deployment assumed (Replit).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy.orm import Session

from ..config import settings
from ..services.timeline import parse_gaps
from ..database import SessionLocal, get_db
from ..models import (
    Camera,
    CameraEvent,
    Course,
    DeletedCameraSession,
    VideoClip,
)
from ..services import storage, tee_roi, workload
from ..services.video import probe_video_info

log = logging.getLogger("golfreelz.cameras")

router = APIRouter(prefix="/api/cameras", tags=["cameras"])

# In-memory live-stream state. Single uvicorn worker assumed.
# Swap for Redis if you scale to multiple workers.
_LIVE_FRAMES: dict[int, tuple[bytes, datetime]] = {}
_WATCHERS: dict[int, datetime] = {}
_LIVE_LOCK = threading.Lock()
WATCH_TTL = timedelta(seconds=10)
FRAME_TTL = timedelta(seconds=5)

# Where uploaded MP4s land. Same directory the rest of the pipeline
# reads from / writes to. Resolved relative to the backend package
# root, matching the pattern in routers/admin.py.
CLIPS_DIR = Path(__file__).resolve().parents[2] / settings.upload_dir / "clips"
CLIPS_DIR.mkdir(parents=True, exist_ok=True)

# THE STILL: one JPEG per camera, overwritten, taken whether or not
# anybody is watching. The Cameras page shows the camera's view the
# moment it loads instead of an empty box with a Watch button, and the
# cost is one frame every ten minutes rather than ten a second.
#
# On the instance's own disk, not object storage: it is a 60-100 KB file
# with a lifetime of minutes, and losing it on a redeploy costs nothing
# because the agent is asked for a new one as soon as it polls.
STILLS_DIR = CLIPS_DIR.parent / "stills"
STILLS_DIR.mkdir(parents=True, exist_ok=True)

# How old a still may be before the agent is asked for a fresh one.
#
# BACK TO TEN MINUTES, the snapshot having been acquitted. It went to
# thirty on 2 Oct because the instance was failing /health at almost
# exactly this interval and a coincidence that exact was worth testing
# rather than arguing about. The stall watchdog then named the real
# culprit — the camera-events list spawning a hundred ffprobes per poll
# and holding a database connection through all of them — and the
# spacing turned out to mean nothing.
#
# Ten minutes is ~90 frames a day per camera over a dawn-to-dusk
# season, a rounding error against a single uploaded clip of several
# megabytes. The view of a tee box does not change faster than that
# except while somebody is standing at it, which is what the live view
# is for — and the agent still sends one unasked after a zoom nudge or
# when the live view closes, which covers the times it would matter.
STILL_MAX_AGE = timedelta(minutes=10)

# A still is one full-resolution frame, encoded at a higher quality than
# the live stream, so it gets more room than the 500 KB live cap.
MAX_STILL_BYTES = 2_000_000


def still_path(camera_id: int) -> Path:
    return STILLS_DIR / f"camera-{int(camera_id)}.jpg"


def still_wanted(cam: Camera) -> bool:
    """Should the agent send a snapshot on this poll?

    THE SERVER DECIDES, not the Pi's own timer, because the file and the
    timer live on different machines with different lifetimes: the
    instance restarts and the disk comes back empty while a Pi that has
    been up for a week still believes it pushed one ten minutes ago. So
    the question asked on every poll is about the file that actually
    exists — which also means the interval is tunable here, with nothing
    to re-provision in the field.
    """
    try:
        st = still_path(cam.id).stat()
    except OSError:
        return True
    age = time.time() - st.st_mtime
    return age >= STILL_MAX_AGE.total_seconds()


def _write_still(camera_id: int, body: bytes) -> None:
    """Write-then-rename, so a reader mid-refresh never gets half a JPEG."""
    final = still_path(camera_id)
    tmp = final.with_name(final.name + ".part")
    tmp.write_bytes(body)
    tmp.replace(final)


# Per-camera wake-up queues. The tee Pi's /event-trigger writes into
# the paired green's queue; the green Pi's /poll-trigger awaits it.
_pending_triggers: dict[int, asyncio.Queue] = {}

# Max bytes per uploaded event clip (~100 MB). 1080p30 for 12 s is
# typically 30-50 MB; this catches malformed uploads / wrong files
# without rejecting legitimate captures.
MAX_EVENT_CLIP_BYTES = 500 * 1024 * 1024

# Matches _TRIGGER_DETAIL_MAX on the agent. Both ends cap it: the Pi so
# a diagnostic cannot slow a registration on a bad modem, the server so
# a Pi with a bug cannot write unbounded rows.
_TRIGGER_DETAIL_MAX = 2000

# RESUMABLE UPLOAD. The tee's uplink is a USB cellular modem that
# reboots itself every ~30 seconds under load: alive for ~23s at
# ~125 KB/s, then gone for ~8s while it re-enumerates. A 6.5 MB clip
# needs ~52s of live wire, so it can NEVER complete inside one of the
# modem's lifetimes — every whole-file POST died mid-flight and threw
# away everything it had sent. Partial uploads live here between
# chunks so a clip can cross as many modem lifetimes as it needs.
PARTS_DIR = CLIPS_DIR.parent / "partial"
PARTS_DIR.mkdir(parents=True, exist_ok=True)

# A part with no activity for this long is abandoned (the Pi gave up,
# or the clip was re-encoded and restarted under a fresh size).
PART_MAX_AGE_SECONDS = 24 * 3600

# Upper bound on a single chunk. Generous — the Pi picks the real size
# (512 KB by default, ~4s of wire at the modem's rate).
PART_MAX_CHUNK_BYTES = 8 * 1024 * 1024

# Appends are short and serialized; the read of the incoming body
# happens OUTSIDE this lock so the event loop is never blocked on the
# network while holding it.
_PARTS_LOCK = threading.Lock()
_next_part_prune = 0.0


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------


def _utcnow_naive() -> datetime:
    """Match the timezone-naive convention the rest of the schema uses."""
    return datetime.utcnow()


def _get_camera_by_token(token: str, db: Session) -> Camera:
    """Resolve the auth_token in the URL to a Camera, or raise 404 /
    403. Bumps last_seen_at so any successful call counts as a
    heartbeat for free."""
    cam = db.query(Camera).filter(Camera.auth_token == token).first()
    if cam is None:
        raise HTTPException(404, "unknown camera token")
    if not cam.enabled:
        raise HTTPException(403, "camera is disabled")
    cam.last_seen_at = _utcnow_naive()
    return cam


def _queue_for(camera_id: int) -> asyncio.Queue:
    """Lazy-create the wake-up queue for a camera. maxsize=10 keeps a
    dead camera's queue from growing unbounded; old entries are
    dropped at trigger time (we only ever care about the latest
    pending trigger anyway)."""
    q = _pending_triggers.get(camera_id)
    if q is None:
        q = asyncio.Queue(maxsize=10)
        _pending_triggers[camera_id] = q
    return q


def _drain_queue(q: asyncio.Queue) -> None:
    """Clear any stale triggers before pushing a new one — we only
    want the green Pi to react to the most recent event."""
    while not q.empty():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            return


def _post_process_raw_clip(filename: str) -> None:
    """Re-encode a Pi-uploaded raw clip to browser-friendly H.264 +
    faststart and generate a poster JPG sibling for the production
    preview tile. Both ops are best-effort: failures log a warning
    and leave the original file intact (production reads via cv2,
    which handles mp4v fine, so capture itself is unaffected).

    Designed to be called from a daemon thread so the Pi's
    upload-event HTTP response isn't blocked on a multi-second
    re-encode.

    TAKES THE HEAVY GATE. It used to run alongside the production job
    for the same event — two ffmpeg/OpenCV workloads splitting one core
    while uvicorn waited for a slice, which is how a health check misses
    its five seconds and Render restarts the instance mid-produce. It
    also meant the SAME file could be transcoded twice at once, from
    here and from _process_camera_event_job; now the second call finds
    the marker and costs nothing.
    """
    from ..services.video import extract_thumbnail, transcode_for_web

    src = CLIPS_DIR / filename
    if not src.exists():
        log.warning("post-process: %s vanished before processing", filename)
        return
    workload.deprioritize()
    with workload.heavy(f"post-process {filename}"):
        # Re-checked under the gate: waiting out a produce is exactly
        # the window in which the file can be deleted or replaced.
        if not src.exists():
            log.warning("post-process: %s vanished while queued", filename)
            return
        transcode_for_web(src)
        extract_thumbnail(src)


def _save_event_clip(
    data: bytes,
    event_id: int,
    role: str,
    original_filename: str | None,
) -> str:
    """Write the uploaded MP4 to disk under a recognizable name.
    Returns the bare filename (so it can be stored in
    CameraEvent.{tee,green}_clip_filename without absolute paths)."""
    ext = "mp4"
    if original_filename and "." in original_filename:
        candidate = original_filename.rsplit(".", 1)[-1].lower()
        if candidate in ("mp4", "mov", "m4v", "webm"):
            ext = candidate
    fname = f"event-{event_id}-{role}-{secrets.token_hex(4)}.{ext}"
    out_path = CLIPS_DIR / fname
    out_path.write_bytes(data)
    return fname


def _adopt_event_clip(
    src: Path,
    event_id: int,
    role: str,
    original_filename: str | None,
) -> str:
    """Move an already-complete file into CLIPS_DIR under the standard
    name. Same result as _save_event_clip, minus reading the whole clip
    into memory — the resumable path already has it on disk, and
    PARTS_DIR is a sibling of CLIPS_DIR so the rename is atomic."""
    ext = "mp4"
    if original_filename and "." in original_filename:
        candidate = original_filename.rsplit(".", 1)[-1].lower()
        if candidate in ("mp4", "mov", "m4v", "webm"):
            ext = candidate
    fname = f"event-{event_id}-{role}-{secrets.token_hex(4)}.{ext}"
    src.replace(CLIPS_DIR / fname)
    return fname


# ---------------------------------------------------------------------
# Resumable upload state
# ---------------------------------------------------------------------


def _part_paths(camera_id: int, upload_id: str) -> tuple[Path, Path]:
    """Where this camera's in-progress upload lives. Namespaced by
    camera id so the tee and green can share a session_id as the
    upload_id without colliding."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "", upload_id or "")[:80]
    if not safe:
        raise HTTPException(400, "upload_id is required")
    base = PARTS_DIR / f"cam{int(camera_id)}-{safe}"
    return base.with_suffix(".part"), base.with_suffix(".meta")


def _part_received(part: Path, meta: Path, total_size: int) -> int:
    """Bytes already banked for this upload, or 0 if what's on disk
    belongs to a different file.

    The size check matters: when the link keeps failing, the uploader
    re-encodes the clip at a lower bitrate and retries. Those are
    different bytes under the same session_id, so resuming on top of
    them would splice two encodes into one corrupt MP4.
    """
    if not part.exists():
        return 0
    prev = None
    try:
        prev = json.loads(meta.read_text()).get("total_size")
    except (OSError, ValueError, AttributeError):
        prev = None
    if total_size > 0 and prev is not None and int(prev) != int(total_size):
        log.info(
            "cameras: %s restarted — clip is now %d bytes, not %d (re-encoded)",
            part.name, int(total_size), int(prev),
        )
        part.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)
        return 0
    try:
        return part.stat().st_size
    except OSError:
        return 0


def _prune_parts() -> None:
    """Drop abandoned partials so a fortnight of dead uploads can't
    fill the disk. Cheap, and rate-limited to once a minute."""
    global _next_part_prune
    now = time.time()
    if now < _next_part_prune:
        return
    _next_part_prune = now + 60.0
    try:
        for p in PARTS_DIR.iterdir():
            try:
                if now - p.stat().st_mtime > PART_MAX_AGE_SECONDS:
                    p.unlink(missing_ok=True)
            except OSError:
                continue
    except OSError:
        pass


def _resolve_event_role(
    cam: Camera, session_id: str, db: Session,
) -> tuple[CameraEvent, str]:
    """Find the event this upload belongs to and which side it is."""
    event = db.query(CameraEvent).filter(
        CameraEvent.session_id == session_id,
    ).first()
    if event is None:
        raise HTTPException(404, "no event for that session_id; trigger first")
    if cam.id == event.tee_camera_id:
        return event, "tee"
    if event.green_camera_id is not None and cam.id == event.green_camera_id:
        return event, "green"
    raise HTTPException(403, "this camera is not part of that event")


def _record_event_clip(
    event: CameraEvent,
    role: str,
    fname: str,
    recording_started_at: float | None,
    db: Session,
    clock_offset_sec: float | None = None,
    clock_error_sec: float | None = None,
    gaps: str | None = None,
) -> dict:
    """Attach a stored clip to its event, advance the status, and kick
    off post-processing. Shared by the whole-file and resumable upload
    paths so they cannot drift apart."""
    # First-frame wall-clock time (epoch seconds from the Pi). Stored
    # per role so the dual-camera cut can align the green clip to the
    # tee cut's real-world moment instead of trusting frame indices.
    started_dt = None
    if recording_started_at is not None:
        try:
            started_dt = datetime.utcfromtimestamp(float(recording_started_at))
        except (ValueError, OverflowError, OSError):
            started_dt = None
    # ...and what that Pi's clock was worth when it stamped it. A rig
    # that could not reach an NTP server sends neither, which reads as
    # "no better information" and leaves the old behaviour intact.
    # WHERE THIS CLIP'S HOLES ARE, as the Pi's ring measured them at
    # extraction. The stream-copy engine concatenates one-second
    # segments, so a segment it never wrote leaves no trace and the
    # file runs contiguously over the gap -- which means a position in
    # this file stops naming the instant the arithmetic thinks it
    # does. The dual-camera cut is placed by exactly that conversion,
    # so without this a hole on one camera walks the green cut off the
    # strike. Refused whole if it is malformed: no map falls back to
    # the old arithmetic, while a bad one would silently move cuts.
    _gaps = parse_gaps(gaps)
    _off = _err = None
    if clock_offset_sec is not None:
        try:
            _off = float(clock_offset_sec)
            _err = float(clock_error_sec) if clock_error_sec is not None else 0.0
        except (TypeError, ValueError):
            _off = _err = None
    if role == "tee":
        event.tee_clip_filename = fname
        if started_dt is not None:
            event.tee_recording_started_at = started_dt
        if _off is not None:
            event.tee_clock_offset_sec = _off
            event.tee_clock_error_sec = _err
        if _gaps is not None:
            event.tee_gaps = _gaps
    else:
        event.green_clip_filename = fname
        if started_dt is not None:
            event.green_recording_started_at = started_dt
        if _off is not None:
            event.green_clock_offset_sec = _off
            event.green_clock_error_sec = _err
        if _gaps is not None:
            event.green_gaps = _gaps

    # Decide the new status + whether we're ready to process. A paired
    # event needs both clips; an unpaired tee event needs only its own.
    has_tee = event.tee_clip_filename is not None
    has_green = event.green_clip_filename is not None
    is_paired = event.green_camera_id is not None
    ready_to_process = (has_tee and has_green) if is_paired else has_tee
    if ready_to_process:
        event.status = "paired_uploaded"
    elif has_tee:
        event.status = "tee_uploaded"
    elif has_green:
        # Unusual: green came in before tee. Hold; the tee upload
        # (which is mandatory) will flip the status.
        event.status = "tee_uploaded"
    db.commit()

    log.info(
        "cameras: upload-event event=%s role=%s file=%s status=%s",
        event.id, role, fname, event.status,
    )

    # Re-encode + thumbnail in the background so the admin preview
    # works. Doesn't block the Pi's HTTP response. Runs in parallel
    # with the production job for paired events; both touch the file
    # via os-atomic rename, so cv2 reading from one inode while
    # ffmpeg writes a new one is fine.
    threading.Thread(
        target=_post_process_raw_clip,
        args=(fname,),
        daemon=True,
        name=f"post-process-{event.id}-{role}",
    ).start()

    if ready_to_process:
        threading.Thread(
            target=_process_camera_event_job,
            args=(event.id,),
            daemon=True,
            name=f"camera-event-{event.id}",
        ).start()

    return {
        "ok": True,
        "event_id": event.id,
        "role": role,
        "filename": fname,
        "status": event.status,
        "ready_to_process": ready_to_process,
    }


# ---------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------


def battery_status(
    voltage: float | None,
    current_a: float | None,
    updated_at=None,
) -> dict | None:
    """Coarse battery readout for the dashboard from one voltage/current
    sample. LiFePO4's discharge curve is famously flat mid-charge, so
    the percent is honest-but-approximate — the buckets are what matter
    (do I need to bring the charger?). None when no telemetry exists."""
    if voltage is None:
        return None
    v = float(voltage)
    # Resting-ish voltage -> approx % for a 4S LiFePO4 under light load.
    curve = [
        (13.35, 100), (13.25, 90), (13.18, 80), (13.10, 65),
        (13.05, 55), (13.00, 40), (12.90, 30), (12.80, 20),
        (12.60, 10), (12.10, 5),
    ]
    pct = 2
    for thresh, p in curve:
        if v >= thresh:
            pct = p
            break
    level = (
        "full" if pct >= 80
        else "good" if pct >= 40
        else "low" if pct >= 20
        else "critical"
    )
    watts = (
        round(v * float(current_a), 1)
        if current_a is not None and float(current_a) > 0.05
        else None
    )
    est_days = None
    cap = float(settings.battery_capacity_wh or 0)
    if cap > 0:
        draw_w = watts if (watts and watts > 1.0) else 7.0
        est_days = round(
            (cap * pct / 100.0)
            / (draw_w * max(1.0, float(settings.battery_active_hours))),
            1,
        )
    return {
        "voltage": round(v, 2),
        "current_a": round(float(current_a), 2) if current_a is not None else None,
        "watts": watts,
        "percent": pct,
        "level": level,
        "est_days": est_days,
        "low": bool(v < float(settings.battery_low_volts)),
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def throttled_status(blob, updated_at=None) -> dict | None:
    """The Pi's power verdict, for the card. None when it has not said.

    THE DISTINCTION THAT MATTERS is between "clean" and "nothing
    reported": the first is an answer and the second is a question, and
    a card that shows neither cannot tell you which you have. So this
    returns a shape whenever there is a reading, including a clean one,
    and the card renders all of them.
    """
    if not isinstance(blob, dict):
        return None
    try:
        value = int(blob.get("value") or 0)
    except (TypeError, ValueError):
        return None
    now = bool(value & 1)
    ever = bool(value & (1 << 16))
    temp = _num(blob.get("temp_c"))
    # THE PI 5's OWN LIMITS, not numbers we picked: it begins capping
    # at 80C and throttles hard at 85C. A rig sitting at 78C is not
    # faulty but it is one warm afternoon from being slow, which is
    # exactly the trend worth seeing before it becomes an outage.
    hot_now = temp is not None and temp >= 85.0
    warm = temp is not None and temp >= 80.0
    level = ("bad" if now or hot_now
             else "warn" if ever or warm
             else "ok")
    summary = (
        "under-voltage right now" if now
        else f"throttling hot ({temp:.0f}°C)" if hot_now
        else "browned out since boot" if ever
        else f"warm ({temp:.0f}°C)" if warm
        else "power clean"
    )
    return {
        "raw": blob.get("raw") or hex(value),
        "under_voltage_now": now,
        "under_voltage_ever": ever,
        "flags": blob.get("flags") or [],
        # HOW CLOSE TO THE LIMIT, not just whether it was hit. `flags`
        # says a cap happened; this says whether one is coming.
        "temp_c": temp,
        # What an operator should conclude, in one word.
        "level": level,
        "summary": summary,
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def _num(v):
    """A float from whatever the modem put in that field, or None."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        # Firmware reports "-95", "-95 dBm" and "-95.0" interchangeably.
        m = re.search(r"-?\d+(?:\.\d+)?", str(v))
        return float(m.group()) if m else None
    except (TypeError, ValueError):
        return None


# WHERE THE CELLULAR THRESHOLDS COME FROM. These are the ordinary LTE
# ones, not something tuned to this course: RSRP is the wanted signal
# and SINR is how much of it survives the noise, and the pair is what
# separates "this mount is in a bad spot" from "the tower is busy".
_RSRP_BANDS = ((-90.0, "ok"), (-105.0, "warn"))     # above -90 is good
_SINR_BANDS = ((13.0, "ok"), (0.0, "warn"))         # above 13 is good


def _signal_level(rsrp, sinr) -> str:
    """ok / warn / bad from the two numbers that matter, worst wins."""
    worst = "ok"
    order = {"ok": 0, "warn": 1, "bad": 2}
    for value, bands in ((rsrp, _RSRP_BANDS), (sinr, _SINR_BANDS)):
        if value is None:
            continue
        lvl = "bad"
        for edge, name in bands:
            if value >= edge:
                lvl = name
                break
        if order[lvl] > order[worst]:
            worst = lvl
    return worst


def link_status(blob, updated_at=None) -> dict | None:
    """What the uplink says about itself. None when nothing reported.

    THIS REPLACES AN SSH SESSION, which is the only reason it exists.
    Every branch of the triage runbook used to start "SSH into the
    affected Pi", and on the tee that is the first thing a starved link
    kills. The agent reads the modem over USB and the counters out of
    /proc, so all of this arrives on a heartbeat that was being sent
    anyway, at a moment when nothing else can get through.

    THREE DIFFERENT PROBLEMS WEAR THE SAME SYMPTOM, and the whole job
    here is to tell them apart:

      weak signal        -> an antenna or a mount position
      good signal, no
        throughput       -> a data cap or a carrier throttle
      modem re-enumerating -> the power chain, per the runbook's
                              "stop here and do not swap anything" test

    So a clean reading is reported as loudly as a bad one: "the signal
    is fine" is what rules the first one out, and a card that shows
    nothing when all is well cannot do that.
    """
    if not isinstance(blob, dict):
        return None
    rsrp, rsrq = _num(blob.get("rsrp")), _num(blob.get("rsrq"))
    sinr, rssi = _num(blob.get("sinr")), _num(blob.get("rssi"))
    resets = blob.get("usb_resets")
    resets = int(resets) if isinstance(resets, (int, float)) else None
    uptime = _num(blob.get("uptime_seconds"))
    have_signal = any(v is not None for v in (rsrp, sinr, rsrq, rssi))

    if have_signal:
        level = _signal_level(rsrp, sinr)
        summary = {
            "ok": "signal good",
            "warn": "signal marginal",
            "bad": "signal poor",
        }[level]
        # THE SENTENCE THAT SAYS WHAT TO DO, because the numbers alone
        # send people to swap the modem either way.
        verdict = (
            "Weak signal. An antenna or a different mount position, not "
            "another modem." if level == "bad"
            else "Marginal signal — enough for heartbeats, not for "
                 "sustained upload." if level == "warn"
            else "Signal is fine, so slow uploads here are a cap, a "
                 "carrier throttle, or congestion — not the mount."
        )
    elif blob.get("gateway") and not blob.get("ok", True):
        level, summary = "unknown", "modem found but unreadable"
        verdict = (
            f"The modem answered at {blob['gateway']} but not with figures "
            "we recognise"
            + (f" ({blob['error']})" if blob.get("error") else "")
            + ". Read it on site, or over SSH when the link allows."
        )
    elif resets is None and uptime is None:
        return None
    else:
        level, summary = "unknown", "no modem reading"
        verdict = "This rig reported no modem signal."

    # THE RUNBOOK'S BANDWIDTH-OR-HARDWARE TEST, carried home by itself.
    # Zero is the finding, not the absence of one: it means the modem
    # never re-enumerated, so a link that is merely full is the whole
    # story and nothing should be swapped.
    if resets is not None:
        if resets == 0:
            verdict += (" The USB bus has not reset since boot, so the "
                        "modem is not re-enumerating.")
        else:
            verdict += (f" The USB bus has reset {resets} time(s) since "
                        "boot — if that climbs during an upload, the modem "
                        "really is dropping off and the power chain is next.")
            if level == "ok":
                level = "warn"

    return {
        "level": level,
        "summary": summary,
        "verdict": verdict,
        "rsrp": rsrp, "rsrq": rsrq, "sinr": sinr, "rssi": rssi,
        "bars": blob.get("bars"),
        "band": blob.get("band"),
        "carrier": blob.get("carrier"),
        # AS THE MODEM GAVE IT. The firmware may mean bytes, MB, or a
        # billing-cycle total, and we have not confirmed which on this
        # unit — so it is shown, not converted.
        "usage": blob.get("usage"),
        "usb_resets": resets,
        "uptime_seconds": uptime,
        "gateway": blob.get("gateway"),
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def stream_status(info, updated_at=None) -> dict | None:
    """What the camera is sending, and whether the numbers agree.

    THE DISAGREEMENT IS THE POINT, but it is no longer the one it used
    to be. Clips were stamped at `config_fps` and filled from
    `delivered_fps`, so the two differing made the footage itself wrong
    — jumpy, and running fast. The agent now measures the camera's
    cadence per recording and stamps that, which is `stamped_fps`.

    So a config that disagrees with delivery is no longer a playback
    fault. It is a SIZING fault: the ring buffer, the "the camera
    stalled" threshold and this readout are all built from a number
    describing a camera that is not there. Worth fixing, worth saying
    plainly, and no longer worth alarm.
    """
    if not isinstance(info, dict):
        return None
    cfg = info.get("config_fps")
    got = info.get("delivered_fps")
    stamped = info.get("stamped_fps")
    mismatch = None
    if cfg and got and cfg > 0:
        off = abs(got - cfg) / cfg
        if off >= 0.1:
            mismatch = (
                f"delivering {got:.1f} fps but configured for {cfg:.0f} — "
                f"{'slower' if got < cfg else 'faster'} by "
                f"{off * 100:.0f}%"
            )
    return {
        "open_w": info.get("open_w"),
        "open_h": info.get("open_h"),
        "open_fps": info.get("open_fps"),
        "config_fps": cfg,
        "delivered_fps": got,
        "stamped_fps": stamped,
        "mismatch": mismatch,
        # The other half of the pipeline. open_* is what the camera
        # sends; these are what the clip is cut down to before it
        # crosses the link, and the two disagreeing is a real finding
        # rather than a detail — see downscaled below.
        "upload_scale_height": info.get("upload_scale_height"),
        "upload_bitrate_kbps": info.get("upload_bitrate_kbps"),
        "downscaled": bool(
            info.get("upload_scale_height")
            and info.get("open_h")
            and int(info["upload_scale_height"]) < int(info["open_h"])
        ),
        # The camera's own answer, when somebody has asked it.
        "profile": info.get("profile"),
        # WHICH CAPTURE ENGINE THE PI IS RUNNING, in the Pi's own words.
        # Absent on an agent old enough to predate the second engine,
        # which reads as "decode" — correct, since that is all it has.
        "engine": info.get("engine") or "decode",
        # Ring health, only ever present on the copy engine.
        "ring": info.get("ring"),
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def exposure_status(settings_blob, updated_at=None) -> dict | None:
    """The camera's own exposure reading, for the dashboard. None until
    something has asked it.

    THE SHAPE IS THE AGENT'S, not ours: which keys a Hanwha exposes
    varies by firmware, so the agent reports what it found and this does
    no more than flatten the useful bits out front and keep the raw dump
    behind them. `ok: false` with an error is a perfectly good answer —
    it means the camera refused or we named a key it does not have, and
    an operator needs to see that rather than a blank.
    """
    if not isinstance(settings_blob, dict):
        return None
    values = settings_blob.get("values") or {}
    keys = settings_blob.get("keys") or {}
    return {
        "ok": bool(settings_blob.get("ok")),
        "error": settings_blob.get("error"),
        # Flattened for the card: the mode, the fixed value if there is
        # one, the slow-end cap if there is one, and WDR.
        "mode": values.get("mode_key"),
        "speed": values.get("value_key"),
        "slow_limit": values.get("slow_limit_key"),
        "wdr": values.get("wdr_key"),
        # Which key each of those came from, because on an unfamiliar
        # firmware that is the thing worth knowing.
        "keys": keys,
        # What was last sent, when this reading followed a change.
        "sent": settings_blob.get("sent"),
        "raw": settings_blob.get("raw") or {},
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def focus_status(
    score: float | None,
    brightness: float | None,
    updated_at=None,
    best: float | None = None,
    focus_seconds: int = 0,
) -> dict | None:
    """Focus readout for the dashboard. None when nothing reported yet.

    NO PASS/FAIL, deliberately. The score is a variance of the
    Laplacian, and its absolute value depends entirely on what the
    camera is pointed at -- a tree line scores an order of magnitude
    above bare turf at identical sharpness. A threshold would be wrong
    on half the cameras the day it shipped.

    What IS reportable is when the number cannot be trusted: the
    measurement needs light, and below ~40 or above ~220 mean luma the
    region is crushed or blown and the score says more about exposure
    than about the lens. That gets flagged; sharpness itself is left for
    a human to read against the same camera yesterday.
    """
    if score is None:
        return None
    b = float(brightness) if brightness is not None else None
    exposure = None
    if b is not None:
        if b < 40:
            exposure = "dark"
        elif b > 220:
            exposure = "bright"
    return {
        "score": round(float(score), 1),
        "brightness": round(b, 1) if b is not None else None,
        # True when exposure makes the score unreliable — fix the light
        # before reading anything into the sharpness.
        "unreliable": exposure is not None,
        "exposure": exposure,
        "updated_at": updated_at.isoformat() if updated_at else None,
        # Peak of the current focus session, and how long that session
        # has left. Both empty outside a session.
        "best": round(float(best), 1) if best is not None else None,
        "focus_seconds": int(focus_seconds or 0),
    }


@router.post("/{token}/heartbeat")
def heartbeat(
    token: str,
    firmware_version: str | None = Form(None),
    battery_voltage: float | None = Form(None),
    battery_current_a: float | None = Form(None),
    focus_score: float | None = Form(None),
    focus_brightness: float | None = Form(None),
    camera_settings: str | None = Form(None),
    stream_info: str | None = Form(None),
    lens_info: str | None = Form(None),
    throttled: str | None = Form(None),
    link_info: str | None = Form(None),
    # WHAT THE AUDIO TRIGGER IS DOING -- configured, switched on,
    # running, in SHADOW, and whether it can hear anything. See
    # `_audio_info_field` in the tee agent for why the Cameras page
    # needs it: four different silences look identical without it.
    audio_info: str | None = Form(None),
    db: Session = Depends(get_db),
):
    """Cheap keepalive the Pi calls every ~60 s. Touches last_seen_at
    so the admin UI can flag offline cameras. Optionally captures the
    Pi's firmware/git-commit version for diagnostics, plus battery
    telemetry (INA226) on battery-powered rigs."""
    cam = _get_camera_by_token(token, db)
    if firmware_version:
        cam.firmware_version = firmware_version.strip()[:40]
    # Sharpness, measured by the agent on a frame it already had. Stored
    # unconditionally rather than alerted on: unlike battery voltage
    # there is no threshold that means the same thing on two cameras
    # pointed at different scenes, so this is for a human to read.
    if focus_score is not None:
        cam.focus_score = float(focus_score)
        cam.focus_brightness = (
            float(focus_brightness) if focus_brightness is not None else None
        )
        cam.focus_updated_at = _utcnow_naive()
        # The peak of the session, kept because a live number cannot show
        # it: turning the ring, by the time you know you are past the
        # best you are past it. Only tracked while focus mode is armed --
        # otherwise the "best" would be whatever the light did at noon
        # three weeks ago and would never fall.
        if _focus_remaining(cam.id) and (
            cam.focus_best is None or cam.focus_score > cam.focus_best
        ):
            cam.focus_best = cam.focus_score
            cam.focus_best_at = cam.focus_updated_at
    if battery_voltage is not None:
        cam.battery_voltage = float(battery_voltage)
        cam.battery_current_a = (
            float(battery_current_a) if battery_current_a is not None else None
        )
        cam.battery_updated_at = _utcnow_naive()
        _thr = float(settings.battery_low_volts)
        if cam.battery_voltage >= _thr + 0.15:
            # Recharged / swapped — re-arm the one-shot alert.
            cam.battery_low_notified_at = None
        elif (
            cam.battery_voltage < _thr
            and cam.battery_low_notified_at is None
        ):
            cam.battery_low_notified_at = _utcnow_naive()
            try:
                from ..services import notifications

                _name = cam.name or f"camera #{cam.id}"
                notifications.send_email(
                    settings.admin_alert_email or None,
                    f"GolfReelz: low battery on {_name}",
                    (
                        f"{_name} (hole {cam.assigned_hole}, "
                        f"{cam.assigned_role}) reported "
                        f"{cam.battery_voltage:.2f}V — below the "
                        f"{_thr:.2f}V alert threshold. Plan a battery "
                        "swap in the next day or two."
                    ),
                )
                log.info(
                    "battery: LOW alert for camera %s (%.2fV)",
                    cam.id, cam.battery_voltage,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("battery: low alert send failed: %s", exc)
    # THE CAMERA'S OWN WORDS, not the command we sent. The agent asks
    # the camera what its exposure is after every change (and on a bare
    # read), and this is that answer — stored whole, including the raw
    # key/value dump, because a setting we have no name for yet is still
    # worth an operator being able to see.
    if camera_settings:
        try:
            parsed = json.loads(camera_settings)
            if isinstance(parsed, dict):
                cam.camera_settings = parsed
                cam.camera_settings_at = _utcnow_naive()
        except (ValueError, TypeError) as exc:
            log.warning(
                "cameras: camera %s sent unparseable settings: %s",
                cam.id, exc,
            )
    # THE PI'S OWN VERDICT ON ITS POWER, which needs no extra hardware
    # and so arrives from every rig rather than only the ones with an
    # INA226 fitted.
    if throttled:
        try:
            parsed = json.loads(throttled)
            if isinstance(parsed, dict):
                cam.throttled = parsed
                cam.throttled_at = _utcnow_naive()
        except (ValueError, TypeError) as exc:
            log.warning(
                "cameras: camera %s sent unparseable throttled: %s",
                cam.id, exc,
            )
    # THE UPLINK'S OWN ACCOUNT OF ITSELF. Read over USB, so it crosses
    # no cellular bytes and arrives from a rig too starved to answer
    # anything else.
    if link_info:
        try:
            parsed = json.loads(link_info)
            if isinstance(parsed, dict):
                cam.link_info = parsed
                cam.link_info_at = _utcnow_naive()
        except (ValueError, TypeError) as exc:
            log.warning(
                "cameras: camera %s sent unparseable link_info: %s",
                cam.id, exc,
            )
    if audio_info:
        try:
            parsed = json.loads(audio_info)
            if isinstance(parsed, dict):
                cam.audio_info = parsed
                cam.audio_info_at = _utcnow_naive()
        except (ValueError, TypeError) as exc:
            log.warning(
                "cameras: camera %s sent unparseable audio_info: %s",
                cam.id, exc,
            )
    # WHAT THE LENS SAID WHEN ASKED WHERE IT IS — which on this model is
    # expected to be nothing, since it declares no absolute position.
    # Merged BESIDE the counted position rather than over it: the count
    # is the backend's and the reading is the camera's, and the card
    # prefers the reading only when there actually is one.
    if lens_info:
        try:
            parsed = json.loads(lens_info)
            if isinstance(parsed, dict):
                merged = dict(cam.lens_zoom or {})
                parsed["at"] = _utcnow_naive().isoformat()
                merged["reported"] = parsed
                cam.lens_zoom = merged
        except (ValueError, TypeError) as exc:
            log.warning(
                "cameras: camera %s sent unparseable lens info: %s",
                cam.id, exc,
            )
    if stream_info:
        try:
            parsed = json.loads(stream_info)
            if isinstance(parsed, dict):
                # MERGED, not replaced. The cheap fields ride every
                # heartbeat; the camera's own profile arrives once when
                # an operator asks for it and should survive the next
                # heartbeat that does not carry one.
                merged = dict(cam.stream_info or {})
                merged.update({k: v for k, v in parsed.items()
                               if v is not None or k != "profile"})
                if parsed.get("profile"):
                    merged["profile"] = parsed["profile"]
                cam.stream_info = merged
                cam.stream_info_at = _utcnow_naive()
        except (ValueError, TypeError) as exc:
            log.warning(
                "cameras: camera %s sent unparseable stream info: %s",
                cam.id, exc,
            )
    db.commit()
    return {
        "ok": True,
        "camera_id": cam.id,
        "enabled": cam.enabled,
        # Read at startup, before the status poll has run once: a tee
        # agent whose card carries no zones can still come up on the
        # ones drawn in the app.
        "tee_box_roi": (
            {"boxes": tee_roi.boxes(cam.tee_box_roi),
             "frame": (lambda f: {"w": f[0], "h": f[1]} if f else None)(
                 tee_roi.frame_size(cam.tee_box_roi))}
            if tee_roi.boxes(cam.tee_box_roi) else None
        ),
        # Pi can read this to skip its person-detection loop entirely
        # while paused. Older agents that ignore it are still covered:
        # /event-trigger refuses to create events when this is False.
        "triggering_enabled": cam.triggering_enabled,
        # WHICH mechanism may fire, where the line above is whether any
        # may. Sent here as well as on watch-status so an agent coming
        # up has the answer before its first status poll. None means the
        # column has not been backfilled yet and is NOT "off" -- see
        # /event-trigger, which is where the refusal actually happens.
        "audio_trigger_enabled": (
            True if cam.audio_trigger_enabled is None
            else bool(cam.audio_trigger_enabled)),
        "dwell_trigger_enabled": (
            True if cam.dwell_trigger_enabled is None
            else bool(cam.dwell_trigger_enabled)),
        "assigned_role": cam.assigned_role,
        "course_id": cam.course_id,
        "assigned_hole": cam.assigned_hole,
        "paired_with_camera_id": cam.paired_with_camera_id,
        "server_time": _utcnow_naive().isoformat(),
    }


# Operator-requested captures, camera_id -> seconds. Set by the admin
# Capture button, consumed by the tee Pi's next watch-status poll.
# In-memory on purpose: a request that doesn't reach a camera within a
# poll interval is stale and should evaporate, not queue up.
_CAPTURE_LOCK = threading.Lock()
_CAPTURE_REQUESTS: dict[int, int] = {}

# ── lens commands for IP cameras ──────────────────────────────────────
# A QUEUE, not a single slot like the capture request above. Aiming a
# lens is a series of nudges -- three taps of zoom-in then a focus --
# and a single slot would silently drop two of them. Ordering matters
# too: Simple Focus after a zoom means something different from before
# it.
#
# Capped, because the queue grows from the operator's clicks and drains
# only when an agent polls. A camera whose Pi is offline would otherwise
# collect every press until the process restarts, then fire all of them
# at a lens nobody is watching.
_LENS_LOCK = threading.Lock()
_LENS_QUEUES: dict[int, list[dict]] = {}
LENS_QUEUE_MAX = 24


def request_lens(camera_id: int, op: str, amount: int = 0,
                 params: dict | None = None, repeat: int = 1) -> int:
    """Queue one camera command. Returns the queue depth after adding.

    `amount` is the step size for a zoom or focus nudge. `params`
    carries the commands that are not a nudge — an exposure change has
    named values ("manual", "1/500") rather than a step — and rides the
    same queue so ordering still holds across both kinds.

    `repeat` is how many times to apply that same step. The lens accepts
    three magnitudes and nothing between them, so a move of any size is
    a run of identical nudges; sending the run as one queued command
    rather than thirty keeps the queue (and the poll that drains it)
    about the operator's gestures instead of about the lens's gearing.
    """
    with _LENS_LOCK:
        q = _LENS_QUEUES.setdefault(int(camera_id), [])
        if len(q) >= LENS_QUEUE_MAX:
            # Drop the OLDEST. A stale zoom from two minutes ago is worth
            # less than the one just clicked.
            del q[0]
        cmd = {"op": op, "amount": int(amount)}
        if repeat and int(repeat) > 1:
            cmd["repeat"] = int(repeat)
        if params:
            cmd["params"] = {str(k): str(v) for k, v in params.items()}
        q.append(cmd)
        return len(q)


_FOCUS_LOCK = threading.Lock()
_FOCUS_UNTIL: dict[int, float] = {}


def request_focus_mode(camera_id: int, seconds: int) -> None:
    """Arm focus mode: the agent measures and reports far more often, so
    a ring can be turned against a live number.

    In-memory and time-boxed, like the capture request beside it. A Pi
    that never picks it up should not stay in a high-rate mode forever,
    and an operator who drives away mid-adjustment should not leave one
    hammering the backend -- so it expires on its own rather than
    needing to be switched off.
    """
    with _FOCUS_LOCK:
        _FOCUS_UNTIL[int(camera_id)] = time.time() + max(1, int(seconds))


def extend_focus_mode(camera_id: int, seconds: int) -> bool:
    """Keep focus mode armed for at least `seconds` more, and say whether
    it had been off.

    For the lens controls, which arm it as a side effect: pressing a
    focus nudge is the whole reason anyone wants the fast readout, so
    asking for it separately was a step that only ever got skipped.

    NEVER SHORTENS. A short top-up after a nudge must not cut a window
    somebody armed deliberately, so the later of the two deadlines wins.

    The return value exists for the session peak. The peak is reset when
    a focus session STARTS and not on every nudge inside one -- resetting
    it per press would wipe the number that tells you that you have
    already gone past the best.
    """
    now = time.time()
    until = now + max(1, int(seconds))
    with _FOCUS_LOCK:
        current = _FOCUS_UNTIL.get(int(camera_id), 0.0)
        was_off = current <= now
        if until > current:
            _FOCUS_UNTIL[int(camera_id)] = until
    return was_off


def _focus_remaining(camera_id: int) -> int:
    """Seconds of focus mode left for this camera, 0 when off."""
    with _FOCUS_LOCK:
        until = _FOCUS_UNTIL.get(int(camera_id))
        if not until:
            return 0
        left = until - time.time()
        if left <= 0:
            _FOCUS_UNTIL.pop(int(camera_id), None)
            return 0
        return int(left)


def clear_focus_mode(camera_id: int) -> None:
    with _FOCUS_LOCK:
        _FOCUS_UNTIL.pop(int(camera_id), None)


def request_capture(camera_id: int, seconds: int) -> None:
    """Queue a one-shot capture for a camera. Called from the admin
    router; delivered on the camera's next watch-status poll."""
    with _CAPTURE_LOCK:
        _CAPTURE_REQUESTS[camera_id] = int(seconds)


@router.get("/{token}/watch-status")
def watch_status(token: str, db: Session = Depends(get_db)):
    """Pi polls this. If watching=true, Pi should push live frames.

    Also the delivery channel for an operator-requested capture. The tee
    Pi already polls this every few seconds for the live view, so riding
    along here means no new endpoint on the device and no extra traffic.
    `capture_seconds` is CONSUMED on read — one poll, one capture.
    """
    cam = _get_camera_by_token(token, db)
    with _LIVE_LOCK:
        last = _WATCHERS.get(cam.id)
        watching = bool(last and _utcnow_naive() - last < WATCH_TTL)
    with _CAPTURE_LOCK:
        capture_seconds = _CAPTURE_REQUESTS.pop(cam.id, None)
    # Drained whole, like capture: one poll delivers every pending nudge
    # in the order they were clicked.
    with _LENS_LOCK:
        lens_commands = _LENS_QUEUES.pop(cam.id, [])
    if capture_seconds:
        log.info(
            "cameras: delivering capture request to camera %s (%ss)",
            cam.id, capture_seconds,
        )
    return {
        "watching": watching,
        "capture_seconds": capture_seconds,
        # THE TRIGGER ZONES, on every poll rather than on a change. The
        # agent cannot ask "what changed since?" — it can restart, or
        # come back from a curfew, or have been provisioned with a stale
        # card — so the current answer every second is simpler than any
        # protocol for telling it only once, and it is a few hundred
        # bytes. Null means the camera has none set and the agent keeps
        # whatever its own config gave it.
        "tee_box_roi": (
            {"boxes": tee_roi.boxes(cam.tee_box_roi),
             "frame": (lambda f: {"w": f[0], "h": f[1]} if f else None)(
                 tee_roi.frame_size(cam.tee_box_roi))}
            if tee_roi.boxes(cam.tee_box_roi) else None
        ),
        # Empty list on almost every poll; only non-empty right after an
        # operator touches the zoom or focus controls.
        "lens_commands": lens_commands,
        # Not consumed on read, unlike the capture above: this is a mode
        # the agent stays in, not a one-shot, and it has to survive every
        # poll until it expires.
        "focus_seconds": _focus_remaining(cam.id),
        # THE OPERATOR'S PAUSE, STATED ON EVERY POLL. /event-trigger
        # already answers a paused camera with `triggering_disabled`,
        # and that is the authoritative answer whenever the Pi can
        # reach us. This is for when it cannot: a trigger POST that
        # times out tells the agent nothing, and it has to decide
        # whether to record the swing anyway. Being told the current
        # answer once a second means that decision is made against
        # something at most a second stale instead of against nothing.
        # See TriggerGate in the agent.
        "triggering_enabled": bool(cam.triggering_enabled),
        # See the heartbeat: which of the two mechanisms is switched on.
        # An agent that reads these can stop listening or stop watching
        # entirely; one that ignores them still gets the refusal at
        # /event-trigger, which is what makes this work on rigs that
        # have not been updated.
        "audio_trigger_enabled": (
            True if cam.audio_trigger_enabled is None
            else bool(cam.audio_trigger_enabled)),
        "dwell_trigger_enabled": (
            True if cam.dwell_trigger_enabled is None
            else bool(cam.dwell_trigger_enabled)),
        # THE SNAPSHOT ASK. True when the picture the Cameras page would
        # show is missing or stale; the agent answers with one frame to
        # /still and goes back to sleep. Not consumed on read — it stays
        # true until a frame actually lands, so a failed push retries.
        "still_wanted": still_wanted(cam),
    }


# THE TWO FRAME ENDPOINTS DO THEIR DATABASE WORK IN A THREAD.
#
# An `async def` runs ON the event loop, and every line of it that is
# not awaited runs there too -- including a SQLAlchemy query, which is a
# network round trip to Postgres with a pre-ping in front of it. While
# that is in flight nothing else in the process gets served, /health
# included, and Render kills an instance that cannot answer /health in
# five seconds.
#
# One round trip is a millisecond and harmless. These two are the ones
# that repeat: the live view pushes TEN FRAMES A SECOND while an
# operator watches, each one previously taking a trip to the database on
# the loop before it would accept the bytes. A connection pool that goes
# briefly dry (produce holds sessions for minutes) turns each of those
# into a ten-second `pool_timeout` wait -- on the event loop, with the
# health check behind it.
#
# So the session is opened inside the thread rather than injected by
# Depends: the dependency would hold a pooled connection for the whole
# request, body upload included, which on a cellular modem that dies
# every thirty seconds is a connection held for as long as the modem
# takes to come back.


def _camera_id_for_body(token: str) -> int:
    """Resolve the token and note the camera was heard from. Thread-only."""
    db = SessionLocal()
    try:
        cam = _get_camera_by_token(token, db)
        cam_id = cam.id
        db.commit()
        return cam_id
    finally:
        db.close()


# HOW LONG THE SERVER WILL WAIT FOR A FRAME THAT HAS STOPPED ARRIVING.
#
# The tee's uplink is a USB cellular modem that reboots itself under
# load: alive for ~23s at ~125 KB/s, then gone for ~8s while it
# re-enumerates. That is already designed for on the clip path, which is
# why uploads are resumable. A frame push is not resumable and does not
# need to be — it is one small body and the next one is along shortly —
# but it does need to be ABANDONED when the modem goes, because a
# half-sent body with no client behind it any more is a request this
# process holds open with nothing to finish it.
#
# Without this, `await request.body()` waits for a peer that is not
# coming back until TCP works out the connection is dead, which is
# minutes. Each of those was, until this week, also holding a pooled
# database connection for the duration.
FRAME_BODY_TIMEOUT = 20.0
STILL_BODY_TIMEOUT = 60.0


async def _read_body(request: Request, seconds: float) -> bytes:
    try:
        return await asyncio.wait_for(request.body(), timeout=seconds)
    except asyncio.TimeoutError:
        raise HTTPException(
            408, f"the frame stopped arriving (gave it {seconds:.0f}s)",
        ) from None


@router.post("/{token}/live-frame")
async def post_live_frame(token: str, request: Request):
    """Pi POSTs JPEG bytes as the request body."""
    body = await _read_body(request, FRAME_BODY_TIMEOUT)
    if not body:
        raise HTTPException(400, "empty frame")
    if len(body) > 500_000:
        raise HTTPException(413, "frame too large (max 500KB)")
    cam_id = await asyncio.to_thread(_camera_id_for_body, token)
    with _LIVE_LOCK:
        _LIVE_FRAMES[cam_id] = (body, _utcnow_naive())
    return {"ok": True}


@router.post("/{token}/still")
async def post_still(token: str, request: Request):
    """The periodic snapshot: JPEG bytes in the body, kept on disk.

    Separate from /live-frame because they have opposite lifetimes. A
    live frame is worth five seconds and is never written down; this one
    is the camera's view until the next one replaces it, and has to
    survive the operator closing the page.

    The size is checked against the declared length before a byte is
    read, so a camera that has gone wrong cannot make the process hold
    two megabytes before being told no.
    """
    try:
        declared = int(request.headers.get("content-length") or 0)
    except (TypeError, ValueError):
        declared = 0
    if declared > MAX_STILL_BYTES:
        raise HTTPException(413, "still too large (max 2MB)")
    # Longer than a live frame's: this one is worth waiting out a modem
    # reboot for, since the next attempt is ten minutes away.
    body = await _read_body(request, STILL_BODY_TIMEOUT)
    if not body:
        raise HTTPException(400, "empty frame")
    if len(body) > MAX_STILL_BYTES:
        raise HTTPException(413, "still too large (max 2MB)")

    def _store() -> int:
        db = SessionLocal()
        try:
            cam = _get_camera_by_token(token, db)
            _write_still(cam.id, body)
            cam.still_at = _utcnow_naive()
            db.commit()
            return cam.id
        finally:
            db.close()

    cam_id = await asyncio.to_thread(_store)
    log.info("cameras: still stored for camera %s (%d bytes)", cam_id, len(body))
    return {"ok": True, "bytes": len(body)}


MAX_VERIFY_IMAGE_BYTES = 4 * 1024 * 1024

# HOW LONG A RIG'S COMPOSITE IS KEPT. Long enough to answer "why did
# this upload?" about a round that finished yesterday, and no longer:
# these are ~100 KB each and arrive once per audio trigger, which on a
# busy tee is a few hundred a day.
RIG_HEAT_MAX_AGE_SEC = 7 * 24 * 3600
RIG_HEAT_MAX_FILES = 4000
_rig_heat_swept_at = 0.0


def _sweep_rig_heat() -> None:
    """Age the kept composites out. Never raises.

    NOTHING ELSE SWEEPS THEM, and this exact omission has now cost
    twice on this project: the audio ring grew until the card filled,
    and the refused-clip directory shipped with no sweeper at all. A
    directory that only ever gains files is a disk-full outage with a
    delay on it.
    """
    global _rig_heat_swept_at
    now = time.time()
    if now - _rig_heat_swept_at < 3600.0:
        return
    _rig_heat_swept_at = now
    try:
        files = sorted(CLIPS_DIR.glob("righeat-*.jpg"),
                       key=lambda q: q.stat().st_mtime)
        for q in files[:max(0, len(files) - RIG_HEAT_MAX_FILES)]:
            q.unlink(missing_ok=True)
        cutoff = now - RIG_HEAT_MAX_AGE_SEC
        for q in files[max(0, len(files) - RIG_HEAT_MAX_FILES):]:
            if q.stat().st_mtime < cutoff:
                q.unlink(missing_ok=True)
    except OSError as exc:
        log.debug("verify-swing: sweep failed (%s)", exc)


def _analyse_posted_frames(shots, heat_path, crop, zones, geo, offsets,
                           ratio, attack_ms, cam_id) -> dict:
    """Decode what the rig posted and run the whole pipeline on it.

    Synchronous and blocking on purpose -- the caller hands it to a
    thread. It decodes six JPEGs, runs a person detector over them
    and makes up to two vision calls, which is seconds of work that
    must not sit on the event loop. See the note on the judge call
    below for what happened the last time something here did.
    """
    import cv2
    import numpy as np

    from ..services.swinganalysis import analyse

    _c = [int(v) for v in str(crop).split(",")]
    _z = [tuple(int(v) for v in b) for b in json.loads(zones or "[]")]
    _g = json.loads(geo or "{}")
    _o = json.loads(offsets or "[]") or None
    imgs = []
    for f in shots:
        try:
            f.file.seek(0)
            buf = np.frombuffer(f.file.read(), np.uint8)
            imgs.append(cv2.imdecode(buf, cv2.IMREAD_COLOR))
        except Exception:  # noqa: BLE001
            imgs.append(None)
    heat = cv2.imread(str(heat_path)) if heat_path else None
    tok = secrets.token_hex(4)
    r = analyse(imgs, heat, _g, crop=_c, zones=_z, offsets=_o,
                ratio=ratio or None, attack_ms=attack_ms or None,
                out_dir=CLIPS_DIR, prefix=f"rigverify-{cam_id}-{tok}")
    # ONLY WHAT THE RIG CAN USE, plus the names of the pictures so a
    # verdict can be found and argued with later.
    keep = ("is_swing", "confidence", "reason", "heat_is_swing",
            "heat_confidence", "heat_reason", "frames_is_swing",
            "frames_confidence", "frames_reason", "ball_left",
            "ball_why", "picked_front", "golfer_crop", "decided_by",
            "zoom_from", "frames_used", "plume_why")
    out = {k: r.get(k) for k in keep}
    out["saw"] = "analysed on the server: heat + %d frames" % len(
        [i for i in imgs if i is not None])
    out["image"] = r.get("image_zones") or r.get("image")
    out["frames_image"] = (r.get("frames_image_zones")
                           or r.get("frames_image"))
    # ── AND WHAT THE PRODUCE WOULD OTHERWISE RE-DERIVE ──────────────
    #
    # Under its own key, not mixed into the rig's answer: the rig has
    # no use for any of it and should not start depending on it. The
    # caller stores this against the camera event, where a produce
    # minutes later can find it instead of running a fresh motion
    # pass and a fresh person detector over the same seconds of the
    # same clip to learn the same three things.
    out["_reusable"] = {
        "golfer_box": r.get("golfer_box"),
        "golfer_feet": r.get("golfer_feet"),
        "zone_floor_y": r.get("zone_floor_y"),
        "n_people": r.get("n_people"),
        "ball_spot": r.get("ball_spot"),
        "ball_left": r.get("ball_left"),
        "ball_why": r.get("ball_why"),
        "picked_front": r.get("picked_front"),
        "crop": list(_c),
        "offsets": _o,
        # ── WHAT THE RIG'S JUDGE ACTUALLY SAW ───────────────────────
        #
        # The pictures are written to disk here, with a name nothing
        # recorded, so they existed and could not be found. The event
        # card then showed a verdict with no evidence behind it, and
        # the only way to ask "how did the rig call this a swing" was
        # to press Test cut -- which rebuilds its OWN pictures from
        # the uploaded clip, with its own crop and its own golfer, and
        # answers a different question. Reported as "how did the rig
        # trigger this as a swing? test cut didn't identify anything."
        #
        # The two disagreeing is not news: the judge samples, and the
        # pictures differ. What was missing is the ability to SEE the
        # pair and know which it is.
        "image": r.get("image_zones") or r.get("image"),
        "frames_image": (r.get("frames_image_zones")
                         or r.get("frames_image")),
        "heat_is_swing": r.get("heat_is_swing"),
        "heat_reason": r.get("heat_reason"),
        "frames_is_swing": r.get("frames_is_swing"),
        "frames_reason": r.get("frames_reason"),
        "reason": r.get("reason"),
        "plume": r.get("plume"),
        "plume_why": r.get("plume_why"),
        "is_swing_before_plume": r.get("is_swing_before_plume"),
        "zoom_from": r.get("zoom_from"),
        "heat_map_from": r.get("heat_map_from"),
        "frames_used": r.get("frames_used"),
    }
    return out


def _keep_swing_analysis(db, session_id, cam_id, reusable, verdict) -> None:
    """Store what verify worked out, against the event it belongs to.

    WHY THIS IS WORTH A COLUMN. Deciding whether a clip is a swing
    means finding the golfer, cropping to them and measuring the ball
    at rest -- and every one of those is a thing the produce needs
    too. It was computed, returned to the rig, and dropped; the
    produce then ran a fresh MOG2 pass and a fresh person detector
    over the same seconds of the same clip, minutes later, to reach
    the same three answers. Stage 1 of a produce measured 15.4s on
    the clip that prompted this.

    Keyed by the event, because the clip does not exist yet when this
    runs -- the whole point of the verify call is to decide whether
    it is worth uploading.

    ONE ANALYSIS PER EVENT, which is right for the case it serves: an
    audio-triggered clip carries one `impact_at`, and stage 1 declines
    on anything else. A second strike on the same event overwrites,
    and says so in `kept_at`.

    Never raises. A produce that cannot find this does what it always
    did, which is the only reason it is safe to store at all.
    """
    _sid = (session_id or "").strip()[:80]
    if not _sid:
        return
    try:
        ev = db.query(CameraEvent).filter(
            CameraEvent.session_id == _sid).first()
        if ev is None:
            log.info("verify-swing: no event for session %s, nothing kept",
                     _sid[:16])
            return
        ev.swing_analysis = {
            "kept_at": _utcnow_naive().isoformat(),
            "camera_id": int(cam_id),
            "is_swing": verdict.get("is_swing"),
            "decided_by": verdict.get("decided_by"),
            **{k: v for k, v in (reusable or {}).items()},
        }
        db.add(ev)
        db.commit()
        # ── SAY SO WHEN IT WORKS, NOT ONLY WHEN IT DOES NOT ─────────
        #
        # Every other branch here logs and the success path was
        # silent, which makes the one question anybody actually has
        # unanswerable: did the rig send a session_id, and did the
        # analysis land? Until a produce runs minutes later and says
        # "REUSED from", there was nothing to look at -- and a rig on
        # old code, which simply omits the field, looks exactly like a
        # rig on new code whose event lookup missed.
        log.info("verify-swing: kept the analysis for session %s "
                 "(camera %s, swing=%s, golfer=%s, ball=%s)",
                 _sid[:16], cam_id, verdict.get("is_swing"),
                 (reusable or {}).get("golfer_box") is not None,
                 (reusable or {}).get("ball_spot") is not None)
    except Exception as exc:  # noqa: BLE001
        log.warning("verify-swing: could not keep the analysis for %s: %s",
                    _sid[:16], exc)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


@router.post("/{token}/verify-swing")
async def verify_swing(
    token: str,
    image: UploadFile = File(...),
    # FOUR REAL FRAMES AROUND THE IMPACT, when the rig built them.
    # Optional on purpose: a rig and a backend are updated separately
    # and in either order, and an older rig that sends only the
    # composite must keep getting judged exactly as it did.
    frames: UploadFile | None = File(default=None),
    # SIX RAW FRAMES AND THE GEOMETRY THEY SIT IN -- the new shape.
    # When these arrive the rig has stopped deciding anything: it
    # cut, it accumulated the heat, it cropped both to the trigger
    # zone, and everything after that happens here. See
    # services/swinganalysis.
    #
    # Optional, like `frames` before it, because a rig and a backend
    # are updated separately and in either order. An older rig
    # sending only its finished pictures must keep getting judged
    # exactly as it did.
    shots: list[UploadFile] = File(default=[]),
    crop: str = Form(""),        # "x,y,w,h" of the zone crop
    zones: str = Form(""),       # JSON [[x,y,w,h], ...], frame pixels
    geo: str = Form(""),         # measure_heat's reading, crop pixels
    offsets: str = Form(""),     # JSON [-1.2, ...], seconds
    ratio: float = Form(0.0),
    attack_ms: float = Form(0.0),
    # WHICH EVENT THIS STRIKE BELONGS TO, so what is worked out here
    # can be kept for the produce instead of being worked out again.
    # Optional like everything else on this endpoint: a rig and a
    # backend are updated separately and in either order, and an
    # older rig that sends no session_id must be judged exactly as it
    # was -- it simply costs the produce the fresh passes it has
    # always paid for.
    session_id: str = Form(""),
    db: Session = Depends(get_db),
):
    """Judge a motion-heat composite the rig built: swing, or not?

    The rig cuts a clip the moment it hears an impact and then has to
    decide whether to spend ~7 MB of a cellular link on it. The audio
    gate cannot tell a club from a dropped bag; the judge can, and
    this is how the rig reaches it without holding the API key.

    ALWAYS ANSWERS. `is_swing: null` means "could not tell" -- no key,
    no model, a malformed reply -- and the agent is required to upload
    on null exactly as it uploads on true. A verification that cannot
    be had must never cost a swing.
    """
    cam = _get_camera_by_token(token, db)
    db.commit()                      # keep the last_seen_at bump
    out = {"ok": True, "is_swing": None, "confidence": None, "reason": None}

    data = await image.read()
    if not data:
        out["reason"] = "empty image"
        return out
    if len(data) > MAX_VERIFY_IMAGE_BYTES:
        out["reason"] = f"image too large ({len(data)} bytes)"
        return out

    # KEPT, NOT DISCARDED. This was written to a temp file, judged and
    # deleted -- so the one picture that explains a verdict existed for
    # a few milliseconds on a server nobody was watching.
    #
    # WHY THAT MATTERED. Test Cut re-runs the SAME judge, with the same
    # prompt and the same model, on its own composite of the same clip,
    # and the two disagree: the rig passed uploads 1118 and 1131 that
    # Test Cut then refused. The judge is not the variable -- the
    # picture is, and the two are built by different code, from
    # different instants, under different crops. None of that is
    # arguable from the verdicts alone, and the composite is ~100 KB
    # already sitting in this request.
    _name = f"righeat-{cam.id}-{secrets.token_hex(6)}.jpg"
    _dest = CLIPS_DIR / _name
    try:
        _dest.write_bytes(data)
        out["image"] = _name
    except OSError as exc:
        log.warning("verify-swing: could not keep the composite (%s)", exc)
        _dest = None
    # KEEPING THE PICTURE IS DIAGNOSTICS. JUDGING IS THE JOB.
    #
    # This passed None to the judge when the keep failed, and the judge
    # takes a path: Path(None) raises, the answer comes back null, and
    # the rig is required to upload on null. So a clips directory with
    # no room left silently stopped every swing being judged -- which
    # is exactly what it did, reported as "could not read image:
    # argument should be a str ... not 'NoneType'".
    #
    # The bytes are in hand either way. A temp file costs nothing, is
    # cleaned up below, and lives somewhere a full CLIPS_DIR does not
    # reach -- so the verdict survives the thing that was never more
    # than a convenience.
    _tmp = None
    if _dest is None:
        try:
            _fd, _tp = tempfile.mkstemp(suffix=".jpg")
            with open(_fd, "wb") as _fh:
                _fh.write(data)
            _tmp = _dest = Path(_tp)
            log.info("verify-swing: composite not kept, judging from %s",
                     _tp)
        except OSError as exc:
            log.warning("verify-swing: no temp file either (%s)", exc)
    # THE STRIP IS KEPT TOO, beside the composite and for the same
    # reason: the one picture that explains a verdict should outlive
    # the request that produced it.
    _fdest = None
    try:
        _fdata = await frames.read() if frames is not None else b""
        if _fdata and len(_fdata) <= MAX_VERIFY_IMAGE_BYTES:
            _fname = f"rigframes-{cam.id}-{secrets.token_hex(6)}.jpg"
            _fp = CLIPS_DIR / _fname
            _fp.write_bytes(_fdata)
            _fdest = _fp
            out["frames_image"] = _fname
    except Exception as exc:  # noqa: BLE001
        log.warning("verify-swing: could not keep the frame strip (%s)", exc)
        _fdest = None

    # ---- the new shape: six raw frames, all thinking done here ----
    if shots and crop:
        try:
            _r = await asyncio.to_thread(
                _analyse_posted_frames, shots, _dest, crop, zones, geo,
                offsets, ratio, attack_ms, cam.id)
            # ── KEEP THE GEOMETRY, HAND THE RIG THE VERDICT ────────
            #
            # Popped before `out.update`, so none of it reaches the
            # rig: the rig has no use for it and must not start
            # depending on it. See `_keep_swing_analysis`.
            _reuse = _r.pop("_reusable", None)
            out.update(_r)
            if _reuse:
                _keep_swing_analysis(db, session_id, cam.id, _reuse, out)
            log.info("verify-swing: camera=%s -> %s (%s) [analysed here]",
                     cam.id, out["is_swing"], out.get("reason"))
            await asyncio.to_thread(_sweep_rig_heat)
            return out
        except Exception as exc:  # noqa: BLE001
            log.warning("verify-swing: analysis failed for camera %s: %s",
                        cam.id, exc)
            out["reason"] = f"analysis failed: {exc}"
            # ...and fall through to the old path, which at least has
            # the composite the rig sent.

    try:
        from ..services.ai_tracer import (
            judge_swing_heat_image, judge_swing_with_frames,
        )

        if _dest is None:
            out["reason"] = "could not write the composite anywhere"
            return out
        # OFF THE EVENT LOOP. `judge_swing_heat_image` makes a
        # SYNCHRONOUS vision call -- seconds of blocking network I/O --
        # and this is an `async def`, so it ran ON the loop and every
        # other request to the backend queued behind it. A rig heard an
        # impact, the loop stopped, and the heartbeats, polls and
        # uploads from both rigs waited out a model call.
        #
        # FastAPI runs a plain `def` endpoint in a threadpool for
        # exactly this reason; an `async def` one it does not, so the
        # work has to be handed over by hand. Two endpoints in this
        # file already do (`post_live_frame`, `post_still`) -- this one
        # was missed, and it is the one that blocks for seconds rather
        # than milliseconds.
        if _fdest is not None:
            # BOTH QUESTIONS, NOT ONE -- the same pair Test Cut asks.
            # The heat map says where motion was; the frames say what
            # the thing was and whether it moved like a swing. A single
            # call that sees both pictures returns one answer and
            # buries the disagreement, and the disagreement is the
            # informative part: the rig breaks the tie on the x-ratio,
            # which is the one piece of evidence neither judge has.
            # See swingjudge.tiebreak.
            #
            # CONCURRENTLY, which is what makes this affordable. The
            # rig allows 25s for the whole round trip and one judge
            # call costs ~13s over a modem, so running these in
            # sequence would time the rig out and cost the verdict
            # entirely -- it uploads unjudged on a null. Two threads
            # means wall time is the slower call, not the sum.
            _r = await asyncio.gather(
                asyncio.to_thread(judge_swing_heat_image, _dest),
                asyncio.to_thread(judge_swing_with_frames, _fdest, _dest),
                return_exceptions=True,
            )
            _jh = _r[0] if isinstance(_r[0], dict) else None
            _jf = _r[1] if isinstance(_r[1], dict) else None
            if _jh is None and _jf is None:
                # Both failed; report it as the single-call path would.
                raise _r[1] if isinstance(_r[1], BaseException) else _r[0]
            for _k, _src in (("heat", _jh), ("frames", _jf)):
                out["%s_is_swing" % _k] = (
                    _src.get("is_swing") if _src else None)
                out["%s_confidence" % _k] = (
                    _src.get("confidence") if _src else None)
                out["%s_reason" % _k] = _src.get("reason") if _src else None
            # THE FRAMES REMAIN THE HEADLINE ANSWER. An older rig does
            # not know about the pair and reads `is_swing` alone, and
            # it must keep getting exactly what it got before. A rig
            # that does know overrides this with the tie-break; the
            # backend cannot, because the x-ratio lives on the rig.
            j = _jf or _jh
        else:
            j = await asyncio.to_thread(judge_swing_heat_image, _dest)
        out["is_swing"] = j.get("is_swing")
        out["confidence"] = j.get("confidence")
        out["reason"] = j.get("reason")
        out["saw"] = j.get("saw") or "heat only"
    except Exception as exc:  # noqa: BLE001
        log.warning("verify-swing: judge failed for camera %s: %s",
                    cam.id, exc)
        out["reason"] = f"judge failed: {exc}"
    finally:
        # The fallback copy only ever existed to be judged.
        if _tmp is not None:
            _tmp.unlink(missing_ok=True)
    # Also off the loop: it globs and stats a directory that only ever
    # grows, which is a filesystem walk on a machine that is busy.
    await asyncio.to_thread(_sweep_rig_heat)
    log.info("verify-swing: camera=%s -> %s (%s)",
             cam.id, out["is_swing"], out["reason"])
    return out


def trigger_mechanism(kind, impact_at, audio_on, dwell_on, recover=False):
    """(mechanism, is it allowed) for one /event-trigger.

    Pure, and public, so the test exercises THIS rather than a second
    copy of the rule written beside it. The copy is how a Capture came
    to be refused for a month of switch settings nobody had tested:
    the model in the test agreed with itself.

    `kind` is `trigger_detail.kind` as the rig sent it, or None from an
    agent too old to send one.
    """
    # AN OPERATOR IS NOT A MECHANISM. "capture" is the button on the
    # camera card; "manual" is the force sentinel on the rig. Both mean
    # a person asked for this recording, and the switches govern what
    # the rig may do BY ITSELF.
    if kind in ("capture", "manual"):
        return kind, True
    # THE RIG'S OWN WORD FIRST. `impact_at` only ever answers "audio or
    # not audio", so everything that is neither reads as a dwell --
    # which is what went wrong. The inference stays for agents that
    # send no detail.
    if kind in ("audio", "dwell"):
        mech = kind
    else:
        mech = "audio" if impact_at is not None else "dwell"
    on = audio_on if mech == "audio" else dwell_on
    # A RECOVERY IS NOT A TRIGGER EITHER. It re-registers a session
    # whose trigger was lost, for a clip already on the card. The
    # switch governs whether a mechanism may FIRE, not whether work
    # already done may be saved.
    if recover:
        return mech, True
    # ABSENT IS NOT OFF. A row written before these columns existed
    # reads None until the backfill runs, and None must mean "nobody
    # has turned this off" -- the alternative is a deploy that silently
    # stops every trigger on every rig.
    return mech, (True if on is None else bool(on))


def _parse_trigger_detail(raw):
    """The Pi's account of why it fired, or None.

    EVERY FAILURE IS None. This is an annotation arriving on the one
    request a swing cannot afford to lose: a Pi mid-upgrade sending a
    shape this does not expect, a truncated body, a field that is not
    JSON at all must all cost the event nothing. Nothing downstream
    branches on the result, so there is no case where refusing the
    registration would be better than storing less.

    Size is capped here as well as on the Pi, because the cap on the
    Pi protects the modem and this one protects the database.
    """
    if not raw:
        return None
    if len(raw) > _TRIGGER_DETAIL_MAX:
        log.info("cameras: trigger detail of %d bytes dropped", len(raw))
        return None
    try:
        out = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return out if isinstance(out, dict) else None


@router.post("/{token}/event-trigger")
async def event_trigger(
    token: str,
    session_id: str = Form(...),
    recover: bool = Form(False),
    # AN AUDIO-TRIGGERED EVENT CARRIES ITS OWN MOMENT. Absent, this
    # means what it always has: somebody is on the tee, start
    # recording. Present, it means the club has ALREADY met the ball
    # at that instant, and the green should cut backwards from its
    # ring rather than start a recorder it is far too late to start.
    impact_at: float | None = Form(None),
    clock_offset_sec: float | None = Form(None),
    # WHY IT FIRED, as JSON the Pi assembled at the moment it did.
    # Diagnostics only -- nothing downstream branches on it -- so it is
    # parsed defensively and dropped rather than allowed to fail a
    # registration a swing depends on.
    trigger_detail: str | None = Form(None),
    db: Session = Depends(get_db),
):
    """Tee-Pi-only: signals that a person was detected on the tee box
    and the Pi is about to start uploading. Creates the CameraEvent
    row and wakes up the paired green Pi (if any) so it can commit
    its pre-roll buffer too.

    Returns immediately so the tee Pi can keep its capture loop
    responsive. session_id is the Pi's UUID4 for this event; the
    matching /upload-event call reuses it.
    """
    cam = _get_camera_by_token(token, db)
    if cam.assigned_role != "tee":
        raise HTTPException(400, "event-trigger is only valid for tee cameras")

    # Operator kill-switch: camera is online but triggering is paused
    # (e.g. powered on indoors for testing). Touch last_seen_at (done
    # in _get_camera_by_token) but don't create an event — return a
    # benign signal so the Pi doesn't bother recording / uploading.
    if not cam.triggering_enabled:
        db.commit()  # persist the last_seen_at bump
        return {"ok": True, "triggering_disabled": True, "event_id": None}

    # WHICH MECHANISM FIRED THIS, and is it switched on for this camera?
    #
    # `impact_at` IS the discriminator, and it is not a new one: an
    # audio trigger carries the instant the club met the ball, and a
    # dwell has no instant to carry because nothing has happened yet
    # beyond somebody standing there. The production page's own trigger
    # filter reads it the same way.
    #
    # ANSWERED WITH `triggering_disabled`, deliberately, rather than a
    # new key of its own. Every agent in the field already reads that
    # one and does the right thing with it -- "nothing is recorded and
    # nothing is uploaded" -- so an operator turning the dwell off gets
    # a rig that stops recording dwells today, with no update.sh and no
    # firmware skew to reason about. `trigger_mechanism_disabled` rides
    # along beside it for the log and for an agent that wants to stop
    # doing the work rather than stop at the answer.
    # A RECOVERY IS NOT A TRIGGER, AND MUST NOT BE JUDGED AS ONE.
    #
    # `recover_event` re-registers a session whose trigger was lost --
    # the backend mid-deploy, the modem between lives -- for a clip that
    # is ALREADY on the card. It sends no `impact_at`, because it has no
    # decision to describe, so the discriminator below would read every
    # recovery as a dwell and a camera running audio-only would refuse
    # to rescue its own footage. The switch governs whether a mechanism
    # may FIRE, not whether work already done may be saved.
    #
    # `triggering_enabled` above deliberately still applies: a camera
    # the operator paused outright is paused, recovery included. That is
    # existing behaviour and not this switch's business.
    # AN OPERATOR PRESSING CAPTURE IS NOT A MECHANISM.
    #
    # `impact_at` is a good discriminator for the two AUTOMATIC
    # triggers and a bad one for everything else, because it only ever
    # answers "audio or not audio". A Capture carries no impact -- the
    # club has not met anything, somebody clicked a button -- so it
    # read as a dwell, and a camera running audio-only refused the
    # operator's own request. Reported as "manual capture only works
    # when the dwell trigger is on", which is exactly what it did.
    #
    # The rig has been sending `trigger_detail.kind` since the
    # mechanism went on the events page. See `trigger_mechanism`.
    _mech, _mech_ok = trigger_mechanism(
        (_parse_trigger_detail(trigger_detail) or {}).get("kind"),
        impact_at, cam.audio_trigger_enabled, cam.dwell_trigger_enabled,
        recover=recover)
    if not _mech_ok:
        log.info(
            "cameras: camera %s refused a %s trigger — the %s trigger is "
            "switched off for this camera (session=%s)",
            cam.id, _mech, _mech, (session_id or "")[:80],
        )
        db.commit()  # persist the last_seen_at bump
        return {"ok": True, "triggering_disabled": True,
                "trigger_mechanism_disabled": _mech, "event_id": None}

    sid = (session_id or "").strip()[:80]
    if not sid:
        raise HTTPException(400, "session_id is required")

    # A DELETION IS FINAL. Recovery exists for triggers that were lost
    # (backend mid-deploy, modem between lives) and it cannot tell that
    # case from an event the operator deliberately removed — both are
    # simply a missing row. Without this check the delete is undone as
    # soon as the Pi's backlog drains, which is how sixteen deleted
    # events came back as 502-518. Only recovery is blocked: a genuine
    # live trigger reusing the id would still be honoured.
    if recover and db.query(DeletedCameraSession).filter(
        DeletedCameraSession.session_id == sid,
    ).first() is not None:
        db.commit()  # keep the last_seen_at bump
        log.info("cameras: refused to recover deleted session %s", sid)
        raise HTTPException(
            403, "this session was deleted; not part of that event",
        )

    # Idempotency: if this session_id has already been registered (e.g.
    # the Pi retried because the first response was lost), return the
    # existing event row instead of failing on the unique constraint.
    existing = db.query(CameraEvent).filter(CameraEvent.session_id == sid).first()
    if existing is not None:
        return {
            "ok": True,
            "event_id": existing.id,
            "session_id": existing.session_id,
            "duplicate": True,
        }

    event = CameraEvent(
        session_id=sid,
        tee_camera_id=cam.id,
        green_camera_id=cam.paired_with_camera_id,
        course_id=cam.course_id,
        hole_number=cam.assigned_hole,
        status="triggered",
        # ── THE ZONES THIS FIRED ON, AS THEY WERE ───────────────────
        #
        # The markers move every morning and the zones are redrawn to
        # match, so by the time this swing is produced the camera's
        # own `tee_box_roi` may describe a different piece of grass
        # entirely. Snapshotting here makes the record exact rather
        # than merely same-day, and it survives a redraw halfway
        # through a round, which a date key cannot.
        #
        # SERVER-SIDE, so no rig change is needed and a Pi on old code
        # records this as correctly as one on new code — the camera is
        # already in hand here.
        tee_box_roi_at_trigger=cam.tee_box_roi,
    )
    db.add(event)
    db.commit()
    db.refresh(event)

    # Wake the paired green Pi if there is one. asyncio.Queue.put_nowait
    # is fire-and-forget — if no green is currently long-polling, the
    # message sits in the queue for the next iteration.
    #
    # ...unless this is a RECOVERY. A trigger can be lost — the backend
    # was mid-deploy, the modem was between lives — and the tee then
    # records and uploads a clip for a session the server never heard
    # of. Re-registering the session lets that footage land instead of
    # being discarded, but the swing is minutes in the past: waking the
    # green now would only have it record an empty tee box and file it
    # under a session whose green half is long gone.
    # Recorded on the event as well as handed to the green: the
    # producer needs the impact instant to pace a tracer, and an event
    # that was heard rather than dwelt upon is worth being able to
    # tell apart afterwards.
    _impact_epoch = None
    _tee_off = None
    if impact_at is not None:
        try:
            _impact_epoch = float(impact_at)
            event.impact_at = datetime.utcfromtimestamp(_impact_epoch)
        except (ValueError, OverflowError, OSError):
            _impact_epoch = None
    if clock_offset_sec is not None:
        try:
            _tee_off = float(clock_offset_sec)
            event.tee_clock_offset_sec = _tee_off
        except (TypeError, ValueError):
            _tee_off = None
    _detail = _parse_trigger_detail(trigger_detail)
    if _detail is not None:
        event.trigger_detail = _detail
    if _impact_epoch is not None or _tee_off is not None or _detail is not None:
        db.commit()

    partner_id = None if recover else cam.paired_with_camera_id
    if recover:
        # No green half is coming, so don't leave the event waiting for
        # one — the tee-only path can carry it.
        event.green_camera_id = None
        db.commit()
        log.warning(
            "cameras: recovered lost trigger session=%s as event=%s "
            "(tee-only; the green half cannot be recovered)", sid, event.id,
        )
    if partner_id is not None:
        q = _queue_for(partner_id)
        _drain_queue(q)
        try:
            q.put_nowait(
                {
                    "session_id": sid,
                    "event_id": event.id,
                    "triggered_at": event.triggered_at.isoformat()
                    if event.triggered_at
                    else None,
                    "tee_camera_id": cam.id,
                    "hole_number": cam.assigned_hole,
                    # EPOCH, NOT ISO. The green has to do arithmetic
                    # with this against its own clock and its own ring
                    # filenames, and handing it a string to parse is
                    # one more place for a timezone to go missing.
                    # None keeps every older green on the path it has
                    # always taken.
                    "impact_at": _impact_epoch,
                    "tee_clock_offset_sec": _tee_off,
                }
            )
        except asyncio.QueueFull:
            log.warning(
                "cameras: trigger queue full for camera %s, dropping; green "
                "Pi probably offline",
                partner_id,
            )

    log.info(
        "cameras: event-trigger upload=%s session=%s hole=%d tee=%s green=%s",
        event.id,
        sid,
        cam.assigned_hole,
        cam.id,
        partner_id,
    )
    return {
        "ok": True,
        "event_id": event.id,
        "session_id": sid,
        "duplicate": False,
        "paired_with_camera_id": partner_id,
    }


@router.post("/{token}/event-stop")
def event_stop(
    token: str,
    session_id: str = Form(...),
    db: Session = Depends(get_db),
):
    """Tee-Pi-only: signals that recording has ended for this session.
    Called right after the tee Pi releases its VideoWriter, before the
    (potentially slow) upload, so the paired green Pi — which polls
    /event-status — can stop recording at roughly the same moment.

    Idempotent: repeat calls with the same session_id keep the first
    stop_signal_at and return ok=True. Cheap and fire-and-forget.
    """
    cam = _get_camera_by_token(token, db)
    if cam.assigned_role != "tee":
        raise HTTPException(400, "event-stop is only valid for tee cameras")

    sid = (session_id or "").strip()[:80]
    if not sid:
        raise HTTPException(400, "session_id is required")

    event = db.query(CameraEvent).filter(CameraEvent.session_id == sid).first()
    if event is None:
        raise HTTPException(404, "no event for that session_id; trigger first")
    if event.tee_camera_id != cam.id:
        raise HTTPException(403, "this camera is not the tee for that event")

    if event.stop_signal_at is None:
        event.stop_signal_at = _utcnow_naive()
        db.commit()
    return {
        "ok": True,
        "event_id": event.id,
        "stop_signal_at": event.stop_signal_at.isoformat(),
    }


@router.get("/{token}/event-status")
def event_status(
    token: str,
    session_id: str,
    db: Session = Depends(get_db),
):
    """Either Pi can poll this. Reports whether the tee has signalled
    end-of-session (via /event-stop) for `session_id`. The green Pi
    uses this to mirror the tee's stop decision instead of recording
    a hard-coded duration."""
    cam = _get_camera_by_token(token, db)
    db.commit()  # touch last_seen_at

    sid = (session_id or "").strip()[:80]
    if not sid:
        raise HTTPException(400, "session_id is required")

    event = db.query(CameraEvent).filter(CameraEvent.session_id == sid).first()
    if event is None:
        raise HTTPException(404, "no event for that session_id")
    # Auth: only the tee or paired green for this event may peek at it.
    if cam.id not in (event.tee_camera_id, event.green_camera_id):
        raise HTTPException(403, "this camera is not part of that event")

    return {
        "session_id": sid,
        "stop_signal": event.stop_signal_at is not None,
        "stop_signal_at": (
            event.stop_signal_at.isoformat() if event.stop_signal_at else None
        ),
        "server_time": _utcnow_naive().isoformat(),
    }


@router.get("/{token}/poll-trigger")
async def poll_trigger(
    token: str,
    timeout: int = 25,
    db: Session = Depends(get_db),
):
    """Green Pi long-poll. Returns immediately if there's a pending
    trigger for this camera; otherwise holds open for `timeout`
    seconds waiting for one. On timeout returns {trigger: null} and
    the Pi reconnects.

    `timeout` capped to 60 s server-side so a stuck client can't pin
    a worker forever. 25 s default is below most LTE / Replit proxy
    idle timeouts.
    """
    cam = _get_camera_by_token(token, db)
    db.commit()

    wait_seconds = max(1, min(60, int(timeout or 25)))
    q = _queue_for(cam.id)
    try:
        msg = await asyncio.wait_for(q.get(), timeout=float(wait_seconds))
        return {"trigger": msg, "server_time": _utcnow_naive().isoformat()}
    except asyncio.TimeoutError:
        return {"trigger": None, "server_time": _utcnow_naive().isoformat()}


@router.post("/{token}/upload-event")
def upload_event(
    token: str,
    session_id: str = Form(...),
    recording_started_at: float | None = Form(None),
    clock_offset_sec: float | None = Form(None),
    clock_error_sec: float | None = Form(None),
    # [[file_offset_sec, missing_sec], ...] as JSON; see timeline.py.
    gaps: str | None = Form(None),
    video: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Both Pis call this with their recorded MP4 after the event.
    The role (tee | green) is inferred from the camera's
    assigned_role and verified against the event's tee/green camera
    ids.

    When the second clip lands (or the only clip, on an unpaired tee),
    kicks off the per-segment processing pipeline in a background
    thread. The HTTP request returns immediately so the Pi isn't
    blocked on the multi-minute tracer / composite work.
    """
    cam = _get_camera_by_token(token, db)
    sid = (session_id or "").strip()[:80]
    if not sid:
        raise HTTPException(400, "session_id is required")

    event, role = _resolve_event_role(cam, sid, db)

    # SYNC ON PURPOSE. As an `async def` this ran on the event loop, and
    # _save_event_clip's write_bytes of a multi-MB clip blocked it — the
    # whole server, health check included, stopped for the length of that
    # disk write. A plain `def` is handed to the threadpool instead, where
    # blocking is what the thread is for. Starlette has already buffered
    # the body by the time we are called, so this reads from its spooled
    # temp file rather than the network.
    data = video.file.read()
    if not data:
        raise HTTPException(400, "empty upload")
    if len(data) > MAX_EVENT_CLIP_BYTES:
        raise HTTPException(
            413, f"clip exceeds {MAX_EVENT_CLIP_BYTES // (1024 * 1024)} MB cap"
        )

    fname = _save_event_clip(data, event.id, role, video.filename)
    return _record_event_clip(event, role, fname, recording_started_at, db,
                              clock_offset_sec, clock_error_sec, gaps)


@router.get("/{token}/upload-status")
def upload_status(
    token: str,
    upload_id: str,
    total_size: int = 0,
    db: Session = Depends(get_db),
):
    """How many bytes of this clip the server already holds.

    The Pi calls this before every attempt so it resumes where the last
    one died rather than starting over. Also the recovery path when a
    chunk's response is lost in flight — the bytes may well have landed,
    and this is how the Pi finds out.
    """
    cam = _get_camera_by_token(token, db)
    db.commit()
    _prune_parts()
    part, meta = _part_paths(cam.id, upload_id)
    with _PARTS_LOCK:
        received = _part_received(part, meta, int(total_size or 0))
    return {
        "received": received,
        "total_size": int(total_size or 0),
        "max_chunk_bytes": PART_MAX_CHUNK_BYTES,
    }


@router.post("/{token}/upload-chunk")
def upload_chunk(
    token: str,
    upload_id: str = Form(...),
    offset: int = Form(...),
    total_size: int = Form(...),
    chunk: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Append one slice of a clip.

    `offset` must match what the server already holds. When it doesn't
    the answer is `resync` plus the true offset rather than an error —
    a mismatch means the Pi's idea of progress is stale (a chunk landed
    but its response never made it back through a dying modem), which is
    routine here, not a fault.
    """
    cam = _get_camera_by_token(token, db)
    db.commit()
    if total_size <= 0:
        raise HTTPException(400, "total_size is required")
    if total_size > MAX_EVENT_CLIP_BYTES:
        raise HTTPException(
            413, f"clip exceeds {MAX_EVENT_CLIP_BYTES // (1024 * 1024)} MB cap"
        )
    part, meta = _part_paths(cam.id, upload_id)

    # SYNC ON PURPOSE — see upload_event. This one mattered more: as an
    # `async def` it took _PARTS_LOCK and appended to disk ON THE EVENT
    # LOOP, so two cameras uploading at once meant one of them blocked
    # the entire server while it waited for the lock. Starlette has
    # already buffered the body, so this read is from a temp file.
    #
    # Still read it before taking the lock: no reason to hold the lock
    # across a copy other cameras are waiting on.
    body = chunk.file.read()
    if not body:
        raise HTTPException(400, "empty chunk")
    if len(body) > PART_MAX_CHUNK_BYTES:
        raise HTTPException(413, "chunk too large")

    with _PARTS_LOCK:
        received = _part_received(part, meta, total_size)
        if int(offset) != received:
            return {
                "ok": False,
                "resync": True,
                "received": received,
                "total_size": total_size,
            }
        if received + len(body) > total_size:
            raise HTTPException(400, "chunk runs past the declared total_size")
        with open(part, "ab") as fh:
            fh.write(body)
        received += len(body)
        meta.write_text(json.dumps({
            "total_size": int(total_size),
            "received": int(received),
            "updated_at": time.time(),
        }))

    return {
        "ok": True,
        "received": received,
        "total_size": total_size,
        "complete": received >= total_size,
    }


@router.post("/{token}/upload-complete")
def upload_complete(
    token: str,
    session_id: str = Form(...),
    upload_id: str = Form(...),
    total_size: int = Form(...),
    filename: str | None = Form(None),
    recording_started_at: float | None = Form(None),
    clock_offset_sec: float | None = Form(None),
    clock_error_sec: float | None = Form(None),
    # [[file_offset_sec, missing_sec], ...] as JSON; see timeline.py.
    gaps: str | None = Form(None),
    db: Session = Depends(get_db),
):
    """Seal a fully-transferred clip and hand it to the normal pipeline.

    Short of the declared size, this reports `resync` with what's
    actually banked instead of failing, so the Pi simply carries on
    sending from there.
    """
    cam = _get_camera_by_token(token, db)
    sid = (session_id or "").strip()[:80]
    if not sid:
        raise HTTPException(400, "session_id is required")
    event, role = _resolve_event_role(cam, sid, db)
    part, meta = _part_paths(cam.id, upload_id)

    with _PARTS_LOCK:
        received = _part_received(part, meta, int(total_size))
        if received < int(total_size):
            return {
                "ok": False,
                "resync": True,
                "received": received,
                "total_size": int(total_size),
            }
        fname = _adopt_event_clip(part, event.id, role, filename)
        meta.unlink(missing_ok=True)

    log.info(
        "cameras: resumable upload complete — event=%s role=%s %.1f MB",
        event.id, role, int(total_size) / (1024 * 1024),
    )
    return _record_event_clip(event, role, fname, recording_started_at, db,
                              clock_offset_sec, clock_error_sec, gaps)


# ---------------------------------------------------------------------
# Background processing
# ---------------------------------------------------------------------


# ONE PRODUCE JOB PER EVENT, whoever asks. Three paths start one -- the
# upload that completes a pair, the Re-process button, and the recovery
# sweep below -- and they can overlap, because the sweep's whole job is
# to kick events that LOOK abandoned, and a produce that is merely slow
# looks exactly like one that is dead (the produce queue serialises, so
# the Nth event waits N produce durations). Two jobs on one event means
# two writers on one LongVideoUpload row.
#
# A set in memory is the whole truth here because the backend is one
# uvicorn process (start.sh, no --workers). If that ever becomes
# several, this guard has to move into the database with it.
_event_job_inflight: set[int] = set()
_event_job_lock = threading.Lock()


def _process_camera_event_job(event_id: int,
                              allow_tee_only: bool = False,
                              manual: bool = False) -> None:
    """Produce one camera event — unless it is already being produced.

    The guard lives here rather than at the three call sites so that
    none of them can forget it, and so a fourth caller cannot quietly
    reintroduce double-production.
    """
    with _event_job_lock:
        if event_id in _event_job_inflight:
            log.info(
                "cameras: event %s is already producing in this process — "
                "not starting a second job", event_id,
            )
            return
        _event_job_inflight.add(event_id)
    try:
        _run_camera_event_job(event_id, allow_tee_only, manual)
    finally:
        with _event_job_lock:
            _event_job_inflight.discard(event_id)


def _preview_is_missing(name: str) -> bool:
    """Does this raw still need its browser preview made?

    Two artefacts, and either one absent means the tile on Production
    is broken: the poster JPG the card shows, and the H.264 the browser
    will actually play. Checks the bucket as well as local disk, or a
    redeploy that emptied the ephemeral disk would look like a course
    full of missing previews and redo every one of them.
    """
    from ..services.video import _already_web_ready

    src = CLIPS_DIR / name
    if not src.exists():
        return False              # nothing local to inspect or to fix

    # PLAYABLE? The marker is local-only by design (the storage sweeper
    # skips it), so after a redeploy its absence says nothing at all --
    # ask the file itself before deciding there is work to do.
    if not (src.with_suffix(src.suffix + ".h264-ok").exists()
            or _already_web_ready(src)):
        return True

    # POSTER? Checked in the bucket too, or a redeploy looks like a
    # course full of missing thumbnails and redoes every one of them.
    thumb = Path(name).with_suffix(".jpg").name
    return not ((CLIPS_DIR / thumb).exists() or storage.exists(thumb))


def sweep_missing_previews(limit: int = 60, max_age_hours: int = 72) -> dict:
    """Make the previews for raws that never got one.

    THE BACKLOG THIS EXISTS FOR. The transcode runs from upload_event
    in its own thread, parked on the heavy gate behind whatever is
    producing -- and a restart kills it there. The clip itself is
    untouched and sits on the Production card perfectly intact, with
    "No preview" where its tile should be, and until now nothing ever
    came back for it.

    New captures are covered by the backstop in _run_camera_event_job.
    This is for the ones stranded before that existed, so it is a
    button rather than a timer: bounded, oldest-reasonable-window only,
    and it reports what it found rather than running silently.
    """
    from ..models import CameraEvent as _CE

    done, failed, scanned = [], [], 0
    cutoff = _utcnow_naive() - timedelta(hours=max(1, int(max_age_hours)))
    db = SessionLocal()
    try:
        rows = (
            db.query(_CE)
            .filter(_CE.triggered_at >= cutoff)
            .order_by(_CE.triggered_at.desc())
            .limit(500)
            .all()
        )
        names = []
        for r in rows:
            for n in (r.tee_clip_filename, r.green_clip_filename):
                if n:
                    names.append(n)
    finally:
        db.close()

    for name in names:
        if len(done) >= max(1, int(limit)):
            break
        scanned += 1
        try:
            # Pull it back from the bucket first: after a redeploy the
            # file is there and not here, and a preview cannot be made
            # from a file that is not on disk.
            storage.ensure_local(CLIPS_DIR, name)
            if not _preview_is_missing(name):
                continue
            _post_process_raw_clip(name)
            done.append(name)
        except Exception as exc:  # noqa: BLE001
            log.warning("preview sweep: %s failed: %s", name, exc)
            failed.append(name)

    log.info("preview sweep: %d scanned, %d made, %d failed",
             scanned, len(done), len(failed))
    return {"scanned": scanned, "made": len(done),
            "failed": len(failed), "files": done}


def _ensure_previews(filenames) -> None:
    """Make sure each raw has its browser preview, best-effort.

    Cheap when the upload-time hook already did it -- transcode_for_web
    short-circuits on its marker, and a copy-engine clip is already
    H.264 + faststart so it never encodes at all. Worth doing anyway:
    the upload-time thread can die on the heavy gate during a restart,
    and nothing else was ever going to notice.
    """
    for name in filenames:
        try:
            _post_process_raw_clip(name)
        except Exception as exc:  # noqa: BLE001
            log.warning("cameras: preview backstop failed for %s: %s",
                        name, exc)


def _run_camera_event_job(event_id: int,
                          allow_tee_only: bool = False,
                          # DID A PERSON PRESS RE-PROCESS? Then a paused
                          # queue must not hold it: the button says it
                          # forces one now, and a button that quietly
                          # does nothing is worse than no button.
                          manual: bool = False) -> None:
    """Hand off a fully-uploaded CameraEvent to the long-upload
    pipeline so it benefits from the existing multi-swing auto-detect
    + admin edit-wizard. Creates a LongVideoUpload row pointing at the
    raw files the Pis already saved, links it back via
    LongVideoUpload.camera_event_id, queues it and RETURNS. The
    Production page reads it as a long-upload — same card, same buttons
    (Edit, Re-Produce, Broadcast, Delete).

    Short-lived by design: no media work, no waiting on produce. The
    event's terminal status is derived from the upload row afterwards
    (`_sync_camera_event_from_upload`), not stamped by this thread.

    Idempotent: if the event already has a linked LongVideoUpload, we
    re-use it instead of creating a duplicate.

    Owns its own DB session so the HTTP request that kicked us off
    has long since returned. Best-effort: any failure marks the event
    'failed' with last_error set instead of bubbling out.
    """
    # Imported here to dodge a circular import (admin.py imports
    # heavy modules at top level).
    from .admin import enqueue_produce_job
    from ..models import LongVideoUpload

    db = SessionLocal()
    try:
        event = db.get(CameraEvent, event_id)
        if event is None:
            log.warning("cameras: event %s vanished before processing", event_id)
            return

        # NOTHING IN FRONT OF THE QUEUE. This used to rehydrate both
        # raws from object storage and re-encode them to H.264, in this
        # thread, before the event was queued at all -- two ffmpeg-scale
        # jobs under the heavy gate, on the critical path of every
        # capture. Both were already being done elsewhere:
        #
        #   - produce rehydrates its own sources under its own gate and
        #     times it as its own stage (admin.py `_debugx_job`), and
        #     fails the row with "tee source missing on disk" if they
        #     are not there -- which now reaches the event through
        #     `_sync_camera_event_from_upload`;
        #   - upload_event already starts `_post_process_raw_clip` for
        #     each clip as it lands, and that transcode is for the admin
        #     PREVIEW, not for production: produce reads via cv2, which
        #     is perfectly happy with the Pi's mp4v.
        #
        # So the work was duplicated, and the minutes it took were
        # exactly the window in which a restart stranded the event at
        # 'paired_uploaded' with nobody holding it. An uploaded pair is
        # queued now, immediately, and shows up on Production as queued.
        #
        # has_green comes off the FILENAME rather than a disk probe: on
        # a re-process after a redeploy the file is in the bucket and
        # not yet on disk, and probing would have quietly downgraded a
        # paired event to tee-only.
        green_filename = event.green_clip_filename
        event_tee_name = event.tee_clip_filename
        has_green = bool(green_filename)

        # A PAIRED HOLE IS NOT READY ON ONE CLIP. Produced tee-only, it
        # makes a card with an empty green tile and a composite that
        # cannot be made -- and when the green lands a minute later the
        # whole thing is produced again, so the half-answer cost more
        # than waiting would have.
        #
        # Only the tee-only FALLBACK may force it, long after the green
        # has stopped being plausible, and a human pressing Re-process.
        # Both say so explicitly; nothing arrives here half-ready by
        # accident any more.
        if event.green_camera_id is not None and not has_green:
            if not allow_tee_only:
                log.info(
                    "cameras: event %s is paired and the green clip is not "
                    "in yet — not queueing (the fallback will force it if "
                    "the green never arrives)", event_id,
                )
                return
            log.info(
                "cameras: event %s — producing TEE-ONLY on purpose, the "
                "green never arrived", event_id,
            )

        # Re-use a previously-linked LongVideoUpload row if any (handles
        # Re-Produce flowing back through this code path).
        lvu = (
            db.query(LongVideoUpload)
            .filter(LongVideoUpload.camera_event_id == event.id)
            .first()
        )
        if lvu is None:
            lvu = LongVideoUpload(
                course_id=event.course_id,
                camera_type="tee",
                base_captured_at=event.triggered_at or _utcnow_naive(),
                tee_filename=event.tee_clip_filename,
                green_filename=green_filename if has_green else None,
                tee_original_filename=f"camera-event-{event.id}-tee.mp4",
                green_original_filename=(
                    f"camera-event-{event.id}-green.mp4" if has_green else None
                ),
                swing_count="multiple",
                camera_event_id=event.id,
                processing_status="pending",
            )
            db.add(lvu)
            db.commit()
            db.refresh(lvu)
        elif has_green and not lvu.green_filename:
            # Re-processing an event that was produced TEE-ONLY (fallback)
            # and whose green half has since arrived — backfill it so this
            # run makes the paired composite instead of tee-only again.
            lvu.green_filename = green_filename
            lvu.green_original_filename = f"camera-event-{event.id}-green.mp4"
            db.commit()
            log.info(
                "cameras: event %s — green arrived late, upgrading upload %s "
                "to paired", event.id, lvu.id,
            )

        # No pre-screen: the produce job's own pose pass doubles as the
        # non-golf screen — zero swing candidates and the job deletes
        # the upload + this event itself (a separate mediapipe scan
        # here would just duplicate that work).
        log.info(
            "cameras: event %s -> long-upload %s (auto-detect swings)",
            event.id, lvu.id,
        )

        # HANDED OVER, NOT WAITED ON. This used to pass wait=True and
        # block this thread through the queue wait AND the whole
        # produce -- tens of minutes behind a deep queue -- purely so it
        # could stamp the event's terminal status from the outcome. That
        # made a daemon thread in the web process the only record that
        # the work existed: a deploy, an OOM or a health-check bounce
        # killed it and the event sat at 'paired_uploaded' for good,
        # which is the "Both clips in - STUCK" pill. Worse, the deeper
        # the queue the longer the exposure, so a backlog made each of
        # its members MORE likely to be lost, and one restart took the
        # whole parked set at once -- hence stuck events arriving in
        # runs of consecutive ids.
        #
        # The status is derived now instead of stamped: the upload row
        # is durable, it is already linked by camera_event_id, and
        # `_finish_wizard_produce` -- which every exit path from produce
        # goes through -- mirrors its outcome onto this event. Nothing
        # has to survive anything.
        _lvu_id = lvu.id
        _hole = int(event.hole_number)
        event.status = "queued"
        event.last_error = None
        db.commit()
        db.close()
        try:
            enqueue_produce_job(
                upload_id=_lvu_id, hole_number=_hole, wait=False,
                # Automatic unless a person asked for this one by
                # name. A paused queue holds the automatic ones; a
                # Re-process is the operator in front of the machine
                # and goes through.
                manual=manual,
            )
        finally:
            db = SessionLocal()
        log.info(
            "cameras: event %s queued for produce — lvu=%s hole=%s green=%s",
            event_id, _lvu_id, _hole, bool(has_green),
        )

        # THE PREVIEW, AFTER THE QUEUE AND NEVER IN FRONT OF IT.
        # upload_event already starts this as each clip lands, but that
        # thread parks on the heavy gate behind whatever is producing,
        # and a restart kills it there -- leaving a raw with no poster
        # and no H.264, which is the "No preview" tile on Production
        # with the clip itself sitting right there, intact. This used
        # to be covered because the job did the transcode itself, in
        # front of the queue; doing it behind, in its own thread, keeps
        # the backstop without the cost. For a copy-engine tee clip it
        # is now a probe and nothing else.
        _names = [n for n in (event_tee_name, green_filename) if n]
        threading.Thread(
            target=_ensure_previews, args=(_names,), daemon=True,
            name=f"preview-backstop-{event_id}",
        ).start()
    except Exception as exc:  # pragma: no cover
        log.exception("cameras: event %s processing crashed: %s", event_id, exc)
        try:
            db.rollback()
            event = db.get(CameraEvent, event_id)
            if event is not None:
                event.status = "failed"
                event.last_error = str(exc)[:2000]
                db.commit()
        except Exception:
            pass
    finally:
        db.close()


# Stalled-event recovery ----------------------------------------------------
# How many events one sweep may restart. The produce queue serialises,
# so recovering a backlog all at once puts every stale event AHEAD of
# the capture somebody is standing on the tee waiting for. Two a minute
# drains a bad night without ever being the reason a live shot is late.
_RECOVER_PER_SWEEP = 2


def _recoverable_events(db, status: str, cutoff, floor, max_retries: int,
                        require_tee: bool,
                        # DON'T GIVE UP ON A GREEN THAT IS STILL THERE.
                        # When set, a PAIRED event whose green camera
                        # has been seen since this moment is left alone:
                        # its clip is most likely still on the wire, and
                        # producing tee-only now means producing again
                        # when it lands -- twice the work for a worse
                        # first answer. Unpaired events are untouched by
                        # this; they were never waiting for anything.
                        green_alive_since=None,
                        # ...and the ceiling on that patience. An event
                        # older than this produces from the tee however
                        # healthy the green looks, because a rig can
                        # heartbeat perfectly while its upload is dead,
                        # and a tee-only clip beats no clip.
                        wait_floor=None) -> list[int]:
    """Event ids stuck in `status`: triggered before `cutoff` (old enough
    to be a problem) and after `floor` (recent enough to be worth
    producing). Oldest first, and only those still inside their retry
    budget.

    Split out from the sweep so the window, the floor, the budget and
    the green-still-coming rule can be tested without a produce
    pipeline behind them.
    """
    q = (db.query(CameraEvent)
         .filter(CameraEvent.status == status,
                 CameraEvent.triggered_at < cutoff,
                 CameraEvent.triggered_at >= floor))
    if require_tee:
        q = q.filter(CameraEvent.tee_clip_filename.isnot(None))
    rows = [e for e in q.order_by(CameraEvent.triggered_at.asc()).all()
            if int(getattr(e, "produce_retries", 0) or 0) < max_retries]
    if green_alive_since is None:
        return [e.id for e in rows]
    out: list[int] = []
    for e in rows:
        _gid = getattr(e, "green_camera_id", None)
        _past_ceiling = (wait_floor is not None
                         and e.triggered_at < wait_floor)
        if _gid is not None and not _past_ceiling:
            _cam = db.get(Camera, _gid)
            _seen = getattr(_cam, "last_seen_at", None) if _cam else None
            if _seen is not None and _seen >= green_alive_since:
                log.info(
                    "cameras: event %s waiting on green camera %s, seen "
                    "%.0fs ago — not producing tee-only yet",
                    e.id, _gid,
                    (_utcnow_naive() - _seen).total_seconds())
                continue
        out.append(e.id)
    return out


def _camera_event_recovery_sweep() -> None:
    """Restart camera events that nothing else is going to finish.

    TWO WAYS AN EVENT DIES QUIETLY. Only the first was ever swept.

    `tee_uploaded` — the green half never arrived (dead cellular,
    unplugged, weak signal). _run_camera_event_job already handles a
    missing green (green_clip_filename is None -> tee-only), so we just
    kick it. If green shows up later, upload_event flips the event back
    to paired and re-produces with both.

    `paired_uploaded` — BOTH clips landed, and the job that was going to
    finish the event died. Produce runs in a daemon thread owned by the
    upload request, so a deploy, a restart or an OOM takes it with it.
    Startup's _reap_orphaned_jobs clears the LongVideoUpload row that
    thread left behind, but nothing ever looked at the CameraEvent: it
    sat at 'paired_uploaded' forever, which is the "Both clips in ·
    STUCK" pill on the Cameras page, with the Re-process button the only
    way out. Seen on 19 Oct as four consecutive events on Rivertowne
    hole 8 — every clip uploaded, nothing produced, nobody told.

    THE RETRY BUDGET IS NOT OPTIONAL. The failure being recovered from
    is a process death, and a clip that kills the process on produce
    would otherwise be handed back to produce every minute forever: a
    crash loop built out of a recovery mechanism. The count lives in the
    database for the same reason -- an in-memory counter is wiped by the
    very event it is supposed to be counting.
    """
    from .admin import produce_queue_status

    _fallback = int(settings.camera_tee_only_fallback_seconds or 0)
    _alive = int(settings.camera_green_alive_seconds or 0)
    _ceiling = int(settings.camera_tee_only_max_wait_seconds or 0)
    _stall = int(settings.camera_paired_stall_seconds or 0)
    if _fallback <= 0 and _stall <= 0:
        return
    # NOT WHILE PRODUCE IS BUSY — and this is the whole reason the sweep
    # is safe to run at all. The produce queue is a priority queue keyed
    # on the upload's created_at, so a recovered event from this morning
    # sorts AHEAD of the shot somebody has just hit. Feeding it on a
    # timer put a day's backlog in front of live golf: sixteen captures
    # deep, each one a couple of minutes of 1080p to pose-detect on a
    # shared core, with the group on the tee at the back of it.
    #
    # Recovery is never urgent. Let it have the gaps instead: one quiet
    # queue, two events, and the next quiet queue after that.
    #
    # EXCEPT THAT A QUEUE CAN STOP BEING QUIET. On a busy morning the
    # produce queue has something in it all day, so "wait for a gap"
    # became "never", and events sat at "Both clips in - STUCK" with
    # nothing coming for them -- which is not what this gate was for.
    # It was protecting live golf from a backlog, not protecting the
    # backlog from ever being cleared.
    #
    # So past camera_recover_urgent_seconds an event is taken anyway,
    # ONE at a time rather than _RECOVER_PER_SWEEP, because the whole
    # point is that it is sharing the queue rather than owning it.
    _urgent = int(settings.camera_recover_urgent_seconds or 0)
    _q = produce_queue_status()
    # NOT WHILE THE OPERATOR HAS IT PAUSED. The held jobs would be
    # re-queued and held again, and each attempt SPENDS A RETRY -- so a
    # long pause would quietly exhaust every stalled event's budget and
    # leave them unrecoverable the moment work resumed.
    if _q.get("paused"):
        return
    _busy = bool(_q.get("depth") or _q.get("running_upload_id") is not None)
    if _busy and _urgent <= 0:
        return
    _budget = int(settings.camera_produce_max_retries or 0)
    now = _utcnow_naive()

    def _cut(window: int) -> int:
        """How old an event has to be, given how busy produce is.

        Quiet: its own window. Busy: the urgent age, which is longer --
        so a busy queue narrows recovery to the events that have really
        been abandoned rather than stopping it.
        """
        return max(window, _urgent) if _busy else window

    # NOTHING OLDER THAN THIS. Without a floor the first deploy carrying
    # this sweeper re-produces every stalled event the database has ever
    # held -- weeks of them, ahead of today's golf. A stuck capture is
    # worth rescuing on the day; last month's is a decision for a human
    # with the Re-process button.
    floor = now - timedelta(
        hours=max(0, int(settings.camera_recover_max_age_hours or 0)))
    # (event id, what to say about it). Tee-only first: those events are
    # waiting on a deadline, not on a corpse, and are the older problem.
    # (event id, what to say about it, may it produce without a green)
    todo: list[tuple[int, str, bool]] = []
    db = SessionLocal()
    try:
        if _fallback > 0:
            todo += [
                (eid, "green never arrived — producing from tee alone", True)
                for eid in _recoverable_events(
                    db, "tee_uploaded",
                    now - timedelta(seconds=_cut(_fallback)),
                    floor, _budget, require_tee=True,
                    green_alive_since=now - timedelta(seconds=_alive),
                    wait_floor=now - timedelta(seconds=_ceiling))
            ]
        if _stall > 0:
            todo += [
                (eid, "both clips in but produce never finished — "
                      "restarting it", False)
                for eid in _recoverable_events(
                    db, "paired_uploaded",
                    now - timedelta(seconds=_cut(_stall)),
                    floor, _budget, require_tee=False)
            ]
    finally:
        db.close()

    # One at a time while produce is busy: this is sharing the queue,
    # not taking it over.
    for eid, why, _tee_only in todo[:(1 if _busy else _RECOVER_PER_SWEEP)]:
        # Spend the retry BEFORE starting the job, not after it comes
        # back: a job that kills the process never comes back, and that
        # is precisely the case the budget exists to bound.
        db = SessionLocal()
        try:
            ev = db.get(CameraEvent, eid)
            if ev is None:
                continue
            ev.produce_retries = int(
                getattr(ev, "produce_retries", 0) or 0) + 1
            _n = ev.produce_retries
            db.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning("cameras: could not count a retry for event %s: %s",
                        eid, exc)
            continue
        finally:
            db.close()

        log.info("cameras: recovery sweep — event %s: %s (attempt %s of %s)",
                 eid, why, _n, _budget)
        threading.Thread(
            target=_process_camera_event_job, args=(eid, _tee_only),
            daemon=True, name=f"event-recovery-{eid}",
        ).start()


def start_camera_event_recovery_sweeper(interval_sec: float = 60.0) -> None:
    """Periodically restart camera events nothing is finishing: a paired
    event whose green half is overdue, and one whose produce died with
    the process. No-op when both windows are disabled. Idempotent to
    start."""
    if (int(settings.camera_tee_only_fallback_seconds or 0) <= 0
            and int(settings.camera_paired_stall_seconds or 0) <= 0):
        return
    if getattr(start_camera_event_recovery_sweeper, "_started", False):
        return
    start_camera_event_recovery_sweeper._started = True  # type: ignore[attr-defined]

    def _loop() -> None:
        log.info(
            "cameras: event recovery sweeper started (tee-only after %ss, "
            "stalled produce after %ss, %s attempts each)",
            settings.camera_tee_only_fallback_seconds,
            settings.camera_paired_stall_seconds,
            settings.camera_produce_max_retries,
        )
        while True:
            try:
                _camera_event_recovery_sweep()
            except Exception as exc:  # noqa: BLE001
                log.warning("cameras: event recovery sweep failed: %s", exc)
            time.sleep(interval_sec)

    threading.Thread(
        target=_loop, daemon=True, name="camera-event-recovery-sweeper"
    ).start()
