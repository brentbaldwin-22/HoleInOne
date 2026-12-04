"""Shared agent utilities: config loading, HTTP client, ring buffer,
heartbeat thread. Imported by both the tee and green role runners.
"""

from __future__ import annotations

import io
import json
import logging
import os
import queue
import re
import shlex
import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

import cv2
import requests
import yaml

log = logging.getLogger("golfreelz_agent.common")

# How many spooled clips one sweep may send before letting the loop
# breathe. A bound, not a budget: it exists so a 300-clip spool cannot
# monopolise the worker, not to pace the link (the backoff does that).
SPOOL_DRAIN_MAX = 20

# ...and a smaller share when fresh clips are waiting, so the backlog
# and the live stream of new clips both make progress.
SPOOL_DRAIN_BUSY = 2

# A clip that keeps failing is usually just too big for what the link is
# giving today. After this many attempts, re-encode it smaller and try
# again — halving each time, down to a floor. A 720p clip at 400 kbps is
# not what we want, but it is a clip; 6.5 MB that never arrives is not.
SHRINK_AFTER_TRIES = 3
SHRINK_FLOOR_KBPS = 400

# Clean uploads in a row before the encode bitrate steps back up toward
# the configured ceiling. Slow on the way up, fast on the way down: a
# brief good patch should not undo an adaptation the link earned.
KBPS_RECOVER_AFTER = 10

# A ceiling on the trigger-provenance blob. It is diagnostics riding on
# the one request a swing cannot afford to lose, on a modem that
# re-enumerates every few minutes -- so it stays small enough to be
# free, and anything that outgrows this is dropped rather than allowed
# to slow the registration down.
_TRIGGER_DETAIL_MAX = 2000

# CHUNK SIZE HAS TO FIT THE LINK, not the other way round. Measured on
# the tee at Snee Farm: the uplink held a steady 12-24 KB/s all morning
# -- not cycling, just slow -- and a 512 KB chunk needs ~34s at that
# rate against a 45s timeout. Every chunk that hit a slow patch died on
# the timeout and re-sent the whole 512 KB from scratch, because there
# is no partial credit WITHIN a chunk. One clip sat at 82% for 36
# minutes that way while the link was moving data the entire time.
#
# So the chunk shrinks when chunks time out and grows back when they
# sail through. At 64 KB even a 12 KB/s link places a chunk in ~5s.
CHUNK_MIN_BYTES = 64 * 1024
CHUNK_GROW_AFTER = 4          # clean chunks before trying a bigger one
# ...and each failed attempt to grow makes the next one wait longer.
# Observed on the tee: at 256 KB the link ran clean, four chunks earned a
# step back to 512 KB, that chunk timed out, and 45 seconds went on
# relearning what we already knew -- every couple of minutes. A fixed
# threshold oscillates forever on a link that is simply slower than the
# ceiling.
CHUNK_GROW_MAX = 64

# Passes over ONE clip, making progress each time but never finishing,
# before we accept that the encode is too big for this link. Distinct
# from SHRINK_AFTER_TRIES, which counts attempts that achieved NOTHING.
# Chunking made that distinction necessary: on a slow-but-working link
# every attempt banks bytes, so `tries` never rises and the bitrate
# never came down -- the tee spent a morning inching 4-5 MB clips across
# a link that would have carried 2 MB ones comfortably.
SHRINK_AFTER_PASSES = 6


# ---------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------

# Capture-mode presets for the Pi HQ Camera (IMX477). The sensor's
# native modes: full-width 2x2 binned 2028x1080 sustains ~50fps, and the
# cropped 1332x990 mode reaches 120fps. Frame rate is pure gold for the
# ball tracer — at 30fps a driven ball crosses hundreds of pixels
# between frames; at 50-60 you get ~2x the track points, half the
# per-frame motion, and less blur smearing the ball into the grass.
# Cost: bigger uploads (same bitrate, more even quality if you bump
# upload_bitrate_kbps) and a bigger RAM pre-roll buffer.
# NOTE on widths: the V4L2 -> OpenCV path needs 32-aligned row widths.
# Requesting the sensor-native 2028/1332 widths produced stride-corrupted
# frames (horizontal smearing) — so every preset asks the ISP for an
# ALIGNED output size while libcamera picks the fast sensor mode
# underneath (1920x1080@50 still runs the 2028x1080 binned 50fps mode).
# ENCODER BUDGET (measured on a Pi 5, mp4v via OpenCV, thermally
# throttled at ~85C): ~31 fps of 1080p. The camera itself delivers a
# rock-steady 50 fps even while throttled — the SOFTWARE ENCODER is
# the pipeline's ceiling, so a mode is only usable if the encoder can
# keep up with it. 720p is ~2.25x cheaper per frame, which is what
# makes 50 fps viable without new hardware.
#
# ON AN IP CAMERA A MODE IS A BELIEF, NOT A REQUEST. open_camera returns
# before the v4l2 tuning for an rtsp:// device, because the sensor
# belongs to the camera and is set in its own web UI. So on the Hanwhas
# a mode does not make the camera do anything — it tells the agent what
# to expect, and everything sized from that (the ring buffer, the clip's
# stamped rate, the "camera stalled" threshold) is right or wrong
# accordingly. Match it to the camera's own profile, which the Cameras
# card reads out under "Camera says".
CAPTURE_MODES = {
    "1080p30": {"width": 1920, "height": 1080, "fps": 30},   # default; fits the budget
    "720p30": {"width": 1280, "height": 720, "fps": 30},     # the Hanwhas' own profile
    "720p50": {"width": 1280, "height": 720, "fps": 50},     # 50fps that the encoder can actually sustain
    "1080p50": {"width": 1920, "height": 1080, "fps": 50},   # needs a COOL, unthrottled Pi
    # What the Hanwhas can be set to send, and what the shutter
    # settings for freezing a ball assume. READ THE TWO CEILINGS
    # BELOW BEFORE USING IT: the software encoder tops out near 31 fps
    # at 1080p once the Pi is throttled, so the frames past that are
    # captured and then lost; and the pre-roll ring buffer wants
    # ~1.9GB of RAM at the default 5s, which is comfortable on an 8GB
    # Pi and not on a 4GB one. Clips are no longer WRONG when the
    # encoder cannot keep up -- the write rate is measured and stamped
    # per recording -- but you are paying for frames you do not get.
    "1080p60": {"width": 1920, "height": 1080, "fps": 60},   # camera's rate; see the two ceilings
    "990p120": {"width": 1280, "height": 960, "fps": 120},   # cropped high-speed experiment
}
_MODE_ALIASES = {
    "default": "1080p30", "30": "1080p30", "30fps": "1080p30",
    "50": "720p50", "50fps": "720p50",
    "60": "1080p60", "60fps": "1080p60",
    "120": "990p120", "120fps": "990p120",
}


def _apply_capture_mode(cfg: dict) -> None:
    """Expand `camera.mode` into width/height/fps (mode wins over any
    explicit values), scale a 1920x1080-authored tee ROI to the new
    frame geometry, and log the pre-roll buffer's RAM appetite so a
    120fps experiment can't silently OOM a Pi."""
    cam = cfg.setdefault("camera", {})
    mode_raw = str(cam.get("mode") or "").strip().lower()
    if mode_raw:
        mode = _MODE_ALIASES.get(mode_raw, mode_raw)
        preset = CAPTURE_MODES.get(mode)
        if preset:
            # SAY SO WHEN THE MODE OVERRULES AN EXPLICIT SETTING. "mode
            # wins" is one line of docstring and a trap in practice:
            # somebody told to fix a wrong frame rate edits `fps:`,
            # restarts, sees no change, and concludes the diagnosis was
            # wrong. The setting that is actually in charge should name
            # itself in the log.
            for _k in ("width", "height", "fps"):
                _had = cam.get(_k)
                if _had is not None and _had != preset[_k]:
                    log.warning(
                        "capture mode %r overrides camera.%s=%s with %s "
                        "— change the MODE, not %s",
                        mode, _k, _had, preset[_k], _k,
                    )
            cam.update(preset)
            log.info(
                "capture mode %r -> %dx%d@%d",
                mode, preset["width"], preset["height"], preset["fps"],
            )
            # The tee ROI was drawn in pixel coords against the old
            # frame. Scale it to the new geometry (approximate — the
            # binned/cropped modes shift FOV slightly; re-draw the ROI
            # if precision matters, this keeps detection working).
            roi = cfg.get("tee_box_roi")
            if (
                isinstance(roi, dict)
                and all(k in roi for k in ("x", "y", "w", "h"))
                and (preset["width"], preset["height"]) != (1920, 1080)
                and roi["x"] + roi["w"] <= 1920
                and roi["y"] + roi["h"] <= 1080
            ):
                sx = preset["width"] / 1920.0
                sy = preset["height"] / 1080.0
                scaled = {
                    "x": int(round(roi["x"] * sx)),
                    "y": int(round(roi["y"] * sy)),
                    "w": int(round(roi["w"] * sx)),
                    "h": int(round(roi["h"] * sy)),
                }
                cfg["tee_box_roi"] = scaled
                log.info(
                    "capture mode: tee ROI scaled %s -> %s", roi, scaled,
                )
        else:
            log.warning(
                "unknown camera.mode %r — valid: %s; keeping explicit "
                "width/height/fps",
                mode_raw, ", ".join(sorted(CAPTURE_MODES)),
            )
    # RAM appetite of the raw-frame pre-roll ring buffer. 5s of
    # 1080p30 ~= 930MB; 1080p50 ~= 1.6GB; 1080p60 ~= 1.9GB;
    # 990p120 ~= 2.4GB. A Pi 5 8GB survives all of them, but log it
    # loudly so nobody 120fps's a 4GB Pi into the OOM killer.
    try:
        _w = int(cam.get("width", 1920))
        _h = int(cam.get("height", 1080))
        _f = float(cam.get("fps", 30))
        _sec = float(cfg.get("buffer_seconds", 5))
        _mb = _w * _h * 3 * _f * _sec / 1e6
        msg = (
            f"pre-roll buffer: ~{_mb:.0f}MB RAM "
            f"({_w}x{_h}@{_f:.0f} x {_sec:.1f}s)"
        )
        # WHAT THIS LINE IS NOT. It reports `buffer_seconds`, and with
        # the copy engine running that is not what gets allocated: the
        # copy ring already holds the pre-roll on disk, so the decode
        # ring is cut to copy_fallback_preroll_seconds (see
        # preroll_seconds in copyengine.py).
        #
        # THIS USED TO SAY "the GREEN allocates the full buffer_seconds
        # either way", and it was right -- preroll_seconds lived in
        # tee.py and green.py never called it, so a green on the copy
        # engine held 1.9GB of frames at 1080p60 for a ring only its
        # decode fallback reads. Documenting an asymmetry is how it
        # survived. Both roles now take the same cut, so this estimate
        # is right for either. Each logs the ring it really took once
        # the camera opens; this is the startup figure.
        try:
            from .copyengine import copy_configured
            if copy_configured(cfg):
                _cut = max(0.5, float(
                    cfg.get("copy_fallback_preroll_seconds", 2.0)))
                msg += (
                    f" — with the copy engine the decode ring is cut to "
                    f"{_cut:.1f}s (~{_mb * _cut / _sec:.0f}MB) on either "
                    f"role; the segment ring on disk is the real pre-roll"
                )
        except Exception:  # noqa: BLE001 - estimate only, never fatal
            pass
        if _mb > 2600:
            log.warning(
                "%s — heavy! reduce buffer_seconds or fps if the Pi "
                "runs out of memory", msg,
            )
        else:
            log.info(msg)
    except (TypeError, ValueError):
        pass


def load_config(path: Path) -> dict:
    """Load YAML config + apply env-variable overrides for sensitive
    fields. `GOLFREELZ_AUTH_TOKEN` and `GOLFREELZ_BACKEND_URL` win
    over file values so the token doesn't have to be committed to the
    SD card if the operator prefers a secrets-manager flow."""
    with open(path) as f:
        cfg = yaml.safe_load(f) or {}
    if os.environ.get("GOLFREELZ_AUTH_TOKEN"):
        cfg["auth_token"] = os.environ["GOLFREELZ_AUTH_TOKEN"]
    if os.environ.get("GOLFREELZ_BACKEND_URL"):
        cfg["backend_url"] = os.environ["GOLFREELZ_BACKEND_URL"]
    if not cfg.get("auth_token"):
        raise RuntimeError(
            "auth_token missing — set it in config.yaml or via the "
            "GOLFREELZ_AUTH_TOKEN env var",
        )
    if not cfg.get("backend_url"):
        raise RuntimeError("backend_url missing")
    _apply_capture_mode(cfg)
    return cfg


# ---------------------------------------------------------------------
# Backend HTTP client
# ---------------------------------------------------------------------

class BackendUnreachable(RuntimeError):
    """We never got a usable answer out of the backend.

    Raised by _retry when every attempt is spent without a 2xx and
    without a hard 4xx — so a dead modem, a DNS failure, a timeout, or
    a 5xx from a server that is up but cannot answer. All of those mean
    THE SAME THING TO A CAPTURE LOOP: nobody told us not to record.

    THE DISTINCTION IS THE WHOLE POINT. A 4xx is the backend answering
    and refusing — wrong token, camera disabled, not a tee camera — and
    recording against that is pointless. Anything else is silence, and
    a swing that happened during silence still happened. The tee used
    to treat the two identically and drop the swing: see the
    `event_trigger` handler in tee.py, and the two swings lost at 17:41
    and 17:42 on 14 Oct to a modem that re-enumerates every three
    minutes.

    Subclasses RuntimeError ON PURPOSE. Every existing `except
    Exception` and `except RuntimeError` around a backend call keeps
    behaving exactly as it did; only the sites that care to tell
    silence from refusal have to say so.
    """


class UnattachableClip(RuntimeError):
    """This clip can never be delivered, however good the link gets.

    Raised when the backend says the event this clip belongs to is not
    there — the operator deleted it from the stuck-events list, or it
    was never created. Seen on the tee: a clip reached 100% banked on
    the server and then got

        POST /upload-complete -> 404: no event for that session_id

    Every byte had arrived; there was simply nothing to attach them to.
    Without this distinction the spool treats it as an ordinary failure
    and re-sends a finished 5.8 MB clip against a dead session for the
    next 24 hours, on a link that can barely carry live footage.

    Deliberately narrow: it covers only the clip-specific rejections.
    "unknown camera token" and "camera is disabled" are ALSO 4xx and
    also permanent until someone intervenes, but they are device-wide
    and operator-fixable — discarding footage over a token typo would
    be far worse than retrying it.
    """


_ORPHAN_MARKERS = (
    "no event for that session_id",
    "not part of that event",
)


def short_body(resp) -> str:
    """A response body worth putting in front of a person.

    AN HTML ERROR PAGE IS NOT INFORMATION. The rig pasted the first
    120 characters of whatever came back into the event detail, which
    reached the operator's card as:

        502: <!DOCTYPE html> <HTML LANG="EN"> <HEAD> <META
        CHARSET="UTF-8"> <META NAME="VIEWPORT" CONTENT="WIDTH=DEVICE-WID

    -- a sentence that fills the card, cuts off mid-attribute, and
    contains exactly one useful fact, which is the number in front of
    it. The host's error page says nothing about this request; the
    STATUS says it all, and the page's <title> ("502 Bad Gateway")
    says it in four words.

    A JSON body is different: the backend's own `detail` is written
    for this reader and is the one case where the body beats the code.
    So: the detail when there is one, the title when it is a web
    page, the text when it is short and plain, and a shape-and-size
    note when it is none of those.
    """
    try:
        _ct = (resp.headers.get("content-type") or "").lower()
    except Exception:  # noqa: BLE001
        _ct = ""
    try:
        _txt = resp.text or ""
    except Exception:  # noqa: BLE001
        return "<unreadable body>"
    if "json" in _ct or _txt[:1] in ("{", "["):
        try:
            _j = resp.json()
            if isinstance(_j, dict):
                _d = _j.get("detail") or _j.get("error") or _j.get("reason")
                if _d:
                    return str(_d)[:160]
        except Exception:  # noqa: BLE001
            pass
    _low = _txt.lstrip()[:200].lower()
    if "html" in _ct or _low.startswith(("<!doctype html", "<html")):
        _m = re.search(r"<title[^>]*>(.*?)</title>", _txt,
                       re.I | re.S)
        _title = re.sub(r"\s+", " ", _m.group(1)).strip()[:80] if _m else ""
        return ("%s (%d-byte HTML error page from the host, not the "
                "backend)" % (_title or "no title", len(_txt)))
    _flat = re.sub(r"\s+", " ", _txt).strip()
    if not _flat:
        return "<empty body>"
    return _flat[:160]


def _clip_is_orphaned(body: str) -> bool:
    low = (body or "").lower()
    return any(m in low for m in _ORPHAN_MARKERS)


# --------------------------------------------------------------------
# DNS, on a link that loses packets
# --------------------------------------------------------------------
# Measured on the tee's cellular modem: the resolvers answer in ~115 ms
# when the query arrives, but roughly one query in five never gets
# there. glibc then waits out its timeout and tries the next server, so
# a name lookup costs 5 s instead of 0.1 s -- and when both are lost the
# request dies with "Temporary failure in name resolution" even though
# the link is up and pinging at 0% loss.
#
# The address had not changed in either case. So: remember it. A cached
# answer serves every connection for TTL_SECONDS, and -- the part that
# actually saves uploads -- a lookup that FAILS falls back to the last
# address we know worked, for as long as STALE_SECONDS. An IP that was
# right ten minutes ago beats an exception every time.
DNS_TTL_SECONDS = 300.0
DNS_STALE_SECONDS = 6 * 3600.0
_dns_cache: dict = {}
_dns_lock = threading.Lock()
_real_getaddrinfo = socket.getaddrinfo


def _cached_getaddrinfo(host, port, *args, **kwargs):
    # Key on everything that changes the answer -- family/type/proto/
    # flags all do, and a cache that ignores them hands back a TCP
    # result for a UDP request.
    key = (host, port, args, tuple(sorted(kwargs.items())))
    now = time.time()
    with _dns_lock:
        hit = _dns_cache.get(key)
    if hit is not None and (now - hit[0]) < DNS_TTL_SECONDS:
        return hit[1]
    try:
        res = _real_getaddrinfo(host, port, *args, **kwargs)
    except socket.gaierror:
        if hit is not None and (now - hit[0]) < DNS_STALE_SECONDS:
            log.warning(
                "dns: lookup of %s failed — using the address from %.0fs "
                "ago rather than giving up", host, now - hit[0],
            )
            return hit[1]
        raise
    with _dns_lock:
        _dns_cache[key] = (now, res)
    return res


def install_dns_cache() -> None:
    """Patch socket.getaddrinfo process-wide. Everything resolves
    through it -- requests, urllib3, anything else -- so this is one
    call at startup rather than a change at every call site."""
    if socket.getaddrinfo is not _cached_getaddrinfo:
        socket.getaddrinfo = _cached_getaddrinfo
        log.info(
            "dns: caching resolver installed (%.0fs ttl, %.0fh stale "
            "fallback) — a dropped query no longer stalls a request",
            DNS_TTL_SECONDS, DNS_STALE_SECONDS / 3600.0,
        )


class BackendClient:
    """Wraps the four /api/cameras/{token}/... endpoints. Retries
    transient network / 5xx errors with exponential backoff;
    auth/validation errors (4xx) fail fast."""

    def __init__(self, base_url: str, auth_token: str):
        self.base_url = base_url.rstrip("/")
        self.token = auth_token
        self.session = requests.Session()

    def _url(self, path: str) -> str:
        return f"{self.base_url}/api/cameras/{self.token}{path}"

    def _retry(self, method: str, path: str, *, retries: int = 4,
               timeout: int = 30, make_files=None, **kwargs) -> dict:
        delay = 1.0
        last_err: str = ""
        for attempt in range(retries):
            # Rebuild any multipart file payload fresh for every attempt.
            # A single shared file handle gets consumed by the first
            # attempt; if that attempt times out, the retry would upload
            # an empty body and the server rejects it with 400 "empty
            # upload" — turning a transient stall into a fatal error.
            files = make_files() if make_files is not None else None
            try:
                call_kwargs = dict(kwargs)
                if files is not None:
                    call_kwargs["files"] = files
                resp = self.session.request(
                    method, self._url(path), timeout=timeout, **call_kwargs,
                )
                if 200 <= resp.status_code < 300:
                    return resp.json() if resp.content else {}
                if resp.status_code in (400, 401, 403, 404):
                    # Hard fail — auth or validation problem, retry won't help.
                    # The orphan check reads the BACKEND's own words,
                    # so it gets the raw body; the message a person
                    # reads gets the short one. See `short_body`.
                    _body = resp.text[:200]
                    _err = (UnattachableClip
                            if _clip_is_orphaned(_body) else RuntimeError)
                    _body = short_body(resp)
                    raise _err(
                        f"{method} {path} -> {resp.status_code}: {_body}",
                    )
                last_err = f"{resp.status_code}: {short_body(resp)}"
                log.warning(
                    "backend %s %s status %s (attempt %d/%d)",
                    method, path, resp.status_code, attempt + 1, retries,
                )
            except (requests.RequestException, socket.error) as e:
                last_err = str(e)
                log.warning(
                    "backend %s %s network error %s (attempt %d/%d)",
                    method, path, e, attempt + 1, retries,
                )
            finally:
                # Close handles opened for this attempt so the next attempt
                # re-reads the file from the start.
                if files:
                    for v in files.values():
                        fh = v[1] if isinstance(v, (tuple, list)) else v
                        try:
                            fh.close()
                        except Exception:
                            pass
            time.sleep(delay)
            delay = min(delay * 2, 30)
        # NOT a plain RuntimeError. Reaching here means the retries are
        # spent with no 2xx and no hard 4xx — the backend never refused,
        # it just never answered. See BackendUnreachable.
        raise BackendUnreachable(
            f"backend {method} {path} failed: {last_err}")

    def heartbeat(
        self, firmware_version: str = "", extra: dict | None = None,
    ) -> dict:
        data = {"firmware_version": firmware_version}
        if extra:
            data.update(extra)
        return self._retry(
            "POST", "/heartbeat",
            data=data,
            retries=2,
        )

    def event_trigger(self, session_id: str,
                      impact_at: float | None = None,
                      clock_offset_sec: float | None = None,
                      detail: dict | None = None) -> dict:
        """Register an event. With `impact_at`, register it AROUND one.

        Without it this means what it always has -- somebody is on the
        tee, start recording -- and the green starts a recorder. With
        it, the club has ALREADY met the ball at that instant and the
        green cuts backwards out of its own ring instead, which is the
        only way a sound that has already happened can still produce a
        paired clip.

        `clock_offset_sec` travels with it because `impact_at` is on
        THIS Pi's clock and the green will do arithmetic with it
        against its own. The two were 0.69s apart when this was
        written, which is most of a ball flight's worth of error.
        """
        data = {"session_id": session_id}
        if impact_at is not None:
            data["impact_at"] = repr(float(impact_at))
            if clock_offset_sec is not None:
                data["clock_offset_sec"] = repr(float(clock_offset_sec))
        # WHY THIS FIRED, for the operator reading the events page
        # afterwards. The row has always said an event happened and
        # never which mechanism produced it, so a dwell on a walker and
        # a crack off the back tee look identical once the clip is in.
        #
        # Never fatal: a detail that will not serialise must not cost
        # the trigger it describes.
        if detail:
            try:
                blob = json.dumps(detail, default=str)
                if len(blob) <= _TRIGGER_DETAIL_MAX:
                    data["trigger_detail"] = blob
                else:
                    log.debug("trigger detail too long (%d bytes), dropped",
                              len(blob))
            except (TypeError, ValueError) as exc:
                log.debug("trigger detail would not serialise (%s)", exc)
        return self._retry("POST", "/event-trigger", data=data)

    def verify_swing(self, image_path, timeout: float = 25.0,
                     frames_path=None, shots=None, crop=None,
                     zones=None, geo=None, offsets=None,
                     ratio=None, attack_ms=None, session_id=None) -> dict:
        """Ask the backend whether this composite shows a club swing.

        Returns {"is_swing": True|False|None, ...}. NULL IS NOT FALSE
        and callers must not treat it as one: no key on the server, a
        model that would not answer, a link that dropped -- all arrive
        as None, and the clip they describe is as likely a swing as
        any other. Upload on None.

        One attempt, short timeout. This is spent to AVOID spending
        ~7 MB on a clip nobody wanted; a verification that costs more
        than the upload it saves has defeated itself.
        """
        out = {"is_swing": None, "confidence": None, "reason": None,
               # WHAT THE JUDGE WAS LOOKING AT. The server keeps the
               # composite and names it back; carrying the name onto
               # the event is what lets the picture be found again when
               # a verdict is argued with.
               "image": None,
               # AND THE TWO ANSWERS SEPARATELY, when the backend sent
               # frames as well and asked both questions. `is_swing`
               # above is still the headline -- the frames answer --
               # so a rig reading only that behaves exactly as it did.
               # These let the caller see a SPLIT and break it on the
               # x-ratio, which never leaves the rig. A backend too old
               # to send them leaves them None, and
               # swingjudge.tiebreak treats a None as "no opinion"
               # rather than a contradiction, so the old behaviour
               # survives an upgrade in either order.
               "heat_is_swing": None, "heat_confidence": None,
               "heat_reason": None,
               "frames_is_swing": None, "frames_confidence": None,
               "frames_reason": None,
               # WHAT THE SERVER DECIDED AND HOW, when it did the
               # analysing. The rig records these on the event so a
               # verdict can be argued with without the pictures.
               "ball_left": None, "ball_why": None,
               "picked_front": None, "decided_by": None}
        # THE FRAMES AS WELL, WHEN THERE ARE ANY. The composite is a
        # one-second projection of motion: it says where something
        # moved and throws away both when and what. Four real frames
        # around the impact say what it was, which is the question a
        # heat blob cannot answer -- and on 6 Nov most of a day's
        # accepted clips turned out not to be swings. Optional on the
        # wire so a rig and a backend can be updated in either order.
        try:
            _fh2 = None
            try:
                _files = []
                _data = {}
                with open(image_path, "rb") as fh:
                    _files.append(("image", ("heat.jpg", fh, "image/jpeg")))
                    # THE SIX RAW FRAMES, when we have them. With
                    # these the server does ALL the judging -- who is
                    # on the tee, which one is hitting, where to crop,
                    # what the ball did -- and this agent stops
                    # deciding anything. See
                    # backend/app/services/swinganalysis.
                    #
                    # The old `frames` tile is still sent when there
                    # are no raw shots, so a new agent against an old
                    # backend is judged exactly as before.
                    for _i, (_off, _buf) in enumerate(shots or []):
                        _files.append(
                            ("shots", ("f%d.jpg" % _i, _buf, "image/jpeg")))
                    if shots and crop:
                        _data["crop"] = ",".join(str(int(v)) for v in crop)
                        _data["zones"] = json.dumps(
                            [[int(v) for v in b] for b in (zones or [])])
                        _data["geo"] = json.dumps(geo or {})
                        _data["offsets"] = json.dumps(
                            [o for o, _ in (shots or [])])
                        if ratio:
                            _data["ratio"] = str(float(ratio))
                        if attack_ms:
                            _data["attack_ms"] = str(float(attack_ms))
                        # WHICH EVENT, so the server can keep what it
                        # works out here. Sent only with the six
                        # frames, because that is the only shape
                        # where the server does the finding; with the
                        # old pictures there is nothing to keep.
                        if session_id:
                            _data["session_id"] = str(session_id)[:80]
                    elif frames_path is not None:
                        _fh2 = open(frames_path, "rb")
                        _files.append(
                            ("frames", ("frames.jpg", _fh2, "image/jpeg")))
                    r = self._retry(
                        "POST", "/verify-swing",
                        files=_files, data=_data or None,
                        retries=1, timeout=timeout,
                    ) or {}
            finally:
                if _fh2 is not None:
                    _fh2.close()
            for k in out:
                if k in r:
                    out[k] = r[k]
        except Exception as exc:  # noqa: BLE001
            out["reason"] = "ask failed: %s" % exc
        return out

    def recover_event(self, session_id: str) -> dict:
        # Re-register a session whose trigger was lost, so an already
        # recorded clip has something to attach to. `recover` keeps the
        # backend from waking the green Pi for a swing minutes past.
        return self._retry(
            "POST", "/event-trigger",
            data={"session_id": session_id, "recover": "true"},
            retries=2,
            timeout=20,
        )

    def event_stop(self, session_id: str) -> dict:
        # Called by the tee Pi the instant its writer.release()
        # returns, before the (potentially slow) upload. Short
        # retries — if it really can't get through, the green Pi
        # still bails out at its runaway-safety cap.
        return self._retry(
            "POST", "/event-stop",
            data={"session_id": session_id},
            retries=2,
            timeout=10,
        )

    def event_status(self, session_id: str) -> dict:
        # Polled by the green Pi every ~1s while recording so it can
        # mirror the tee's stop decision. Short timeout + retries —
        # the loop will try again next tick on transient failure.
        return self._retry(
            "GET", f"/event-status?session_id={session_id}",
            retries=1,
            timeout=8,
        )

    def poll_trigger(self, timeout_seconds: int = 25) -> dict:
        # HTTP timeout slightly exceeds the server-side long-poll
        # timeout so the request actually gets the response.
        return self._retry(
            "GET", f"/poll-trigger?timeout={timeout_seconds}",
            timeout=timeout_seconds + 10,
            retries=2,
        )

    def upload_event(
        self,
        session_id: str,
        video_path: Path,
        recording_started_at: float | None = None,
        retries: int = 5,
        timeout: int = 180,
        gaps: list | None = None,
    ) -> dict:
        # SIZE AND THROUGHPUT, MEASURED. When a clip never arrives the
        # only thing in the log is "network error", and the admin card
        # guesses "usually a weak uplink". Guessing is what this is for:
        # a 64 MB clip needs 2.9 Mbps sustained to finish inside the 180s
        # timeout, and whether the link can do that is a number, not an
        # opinion. Logged before the attempt so it survives a hang.
        try:
            _bytes = video_path.stat().st_size
        except OSError:
            _bytes = 0
        _mb = _bytes / (1024 * 1024)
        _need = (_bytes * 8 / 1024) / float(timeout) if _bytes else 0.0
        log.info(
            "upload: %s is %.1f MB — needs ~%.0f kbps sustained to finish "
            "inside the %ds timeout",
            video_path.name, _mb, _need, int(timeout),
        )
        _t0 = time.time()
        data = {"session_id": session_id}
        # Wall-clock epoch of this clip's first frame. The backend uses
        # the tee/green delta to align the dual-camera cut by real time.
        if recording_started_at is not None:
            data["recording_started_at"] = repr(float(recording_started_at))
            # ...AND HOW MUCH THAT STAMP IS WORTH. The stamp above is
            # only as good as this Pi's clock, and the backend has no
            # other way to know. See clock_offset().
            _off, _err = clock_offset()
            if _off is not None:
                data["clock_offset_sec"] = repr(float(_off))
                data["clock_error_sec"] = repr(float(_err or 0.0))
        # WHERE THIS FILE'S HOLES ARE. The stream-copy ring concatenates
        # one-second segments, so a segment the ring never wrote leaves
        # no trace -- the file runs contiguously over the hole and
        # "t seconds in" stops meaning "t seconds after it started".
        # The backend places the green cut by exactly that conversion,
        # so without this it walks off the strike by however much is
        # missing. `None` means unmeasured and is simply not sent; `[]`
        # means measured and clean, and IS sent, because the two are
        # different claims.
        if gaps is not None:
            data["gaps"] = json.dumps(gaps)

        # Hand _retry a factory so it re-opens the file for each attempt.
        # The tee's clips are larger than the green's and can stall long
        # enough to trip the write timeout when the single-core backend is
        # busy transcoding a sibling upload; a clean re-open lets the next
        # attempt actually succeed instead of sending an empty body.
        def _make_files():
            return {"video": (video_path.name, open(video_path, "rb"), "video/mp4")}

        try:
            out = self._retry(
                "POST", "/upload-event",
                data=data,
                make_files=_make_files,
                timeout=int(timeout),
                retries=int(retries),
            )
        except Exception:
            _el = max(0.001, time.time() - _t0)
            # The link's ACTUAL rate, from the work it did manage. This is
            # the number that says whether the answer is a shorter clip, a
            # lower bitrate, or a longer timeout.
            log.error(
                "upload FAILED: %s, %.1f MB, gave up after %.0fs across "
                "%d attempt(s) of %ds — this link could not move it (it "
                "would need ~%.0f kbps sustained)",
                video_path.name, _mb, _el, int(retries), int(timeout),
                (_bytes * 8 / 1024) / float(timeout),
            )
            raise
        _el = max(0.001, time.time() - _t0)
        log.info(
            "upload OK: %s, %.1f MB in %.1fs (~%.0f kbps)",
            video_path.name, _mb, _el, (_bytes * 8 / 1024) / _el,
        )
        return out

    # ---- resumable upload -------------------------------------------

    def _upload_offset(self, upload_id: str, total_size: int,
                       fallback: int) -> int:
        """Ask the server how much of this clip it already holds.
        Falls back to our own count if the link is down for the ask —
        a wrong guess is harmless, the next chunk gets a `resync`."""
        try:
            out = self._retry(
                "GET",
                f"/upload-status?upload_id={upload_id}&total_size={total_size}",
                retries=1, timeout=20,
            )
            return int(out.get("received") or 0)
        except Exception:  # noqa: BLE001
            return int(fallback)

    def upload_event_chunked(
        self,
        session_id: str,
        video_path: Path,
        recording_started_at: float | None = None,
        gaps: list | None = None,
        chunk_bytes: int = 512 * 1024,
        chunk_max: int = 0,
        chunk_timeout: int = 45,
        deadline_seconds: int = 300,
        max_stalls: int = 40,
        stall_wait: float = 6.0,
        on_progress=None,
        on_chunk_size=None,
    ) -> dict:
        """Upload a clip in resumable slices.

        WHY THIS EXISTS. The tee's uplink is a USB cellular modem that
        reboots every ~30 seconds under load — ~23s alive at ~125 KB/s,
        then ~8s gone while it re-enumerates on the USB bus. A 6.5 MB
        clip needs ~52s of live wire. It therefore CANNOT complete
        inside one modem lifetime, and every whole-file POST spent its
        timeout in a dead window and discarded everything it had sent.
        The clip that failed thirty times was never too big for the
        link; it was too big for the link's uptime.

        Chunks are ~4s of wire each, so a reset costs one chunk, not the
        whole clip, and the next window picks up where the last left
        off. Progress is banked on the SERVER, so it also survives the
        agent restarting.
        """
        try:
            total = video_path.stat().st_size
        except OSError as exc:
            raise RuntimeError(f"cannot stat {video_path}: {exc}") from exc
        if total <= 0:
            raise RuntimeError(f"{video_path.name} is empty")
        _mb = total / (1024 * 1024)
        upload_id = str(session_id)[:80]
        _t0 = time.time()

        sent = self._upload_offset(upload_id, total, 0)
        if sent:
            log.info(
                "upload: resuming %s at %.1f/%.1f MB (%.0f%% already banked "
                "on the server)",
                video_path.name, sent / (1024 * 1024), _mb, 100.0 * sent / total,
            )
        else:
            log.info(
                "upload: %s is %.1f MB — sending in %d KB chunks, %ds budget",
                video_path.name, _mb, int(chunk_bytes // 1024),
                int(deadline_seconds),
            )

        stalls = 0
        _last_log = 0.0
        _started_at = sent
        # Adapted DOWN on a timeout and back up on a run of clean chunks.
        # Local to this attempt plus whatever the caller learned before.
        _chunk = max(CHUNK_MIN_BYTES, int(chunk_bytes))
        # WHERE IT MAY CLIMB BACK TO, which is NOT where it started.
        #
        # This used to grow back only as far as `chunk_bytes` -- the
        # size the caller handed in, which is the size it had already
        # been beaten down to. That made the chunk size a RATCHET: every
        # bad patch halved it, the lower value was saved to
        # learned_kbps.json, the next upload started there and could
        # never exceed it, and a restart restored the lower value too.
        # Nothing in the system could ever raise it again.
        #
        # It cost a day. The tee's SIM expired mid-upload on 15 Oct, so
        # every chunk timed out and the size walked down to the 64 KB
        # floor. Refilling the SIM fixed the link and the uploads stayed
        # broken -- 23.7 MB in 64 KB slices is 371 separate round trips,
        # which on a cellular link is most of the wall clock. The owner's
        # report was that uploads "slow down with each successive upload
        # to the point where it's unusable", which is this ratchet
        # described exactly.
        #
        # The bitrate ladder beside it has always had a fixed ceiling to
        # climb back to (compress_kbps, from config). The chunk size now
        # has one too.
        # `or int(chunk_bytes)` used to sit on the end of this and was
        # dead: _chunk is already max(floor, chunk_bytes), so it is
        # always the lower bound here and the fallback could never
        # change the result. A mutation run proved it by deleting it
        # with no test noticing.
        _chunk_max = max(_chunk, int(chunk_max))
        _clean = 0
        _grow_need = CHUNK_GROW_AFTER

        def _note(now: int) -> None:
            # Tell the caller what is banked, even on the failure paths.
            # A chunked attempt that dies at 86% is not the same event as
            # one that never connected, and the backoff needs to know.
            if on_progress is not None:
                try:
                    on_progress(max(0, int(now) - int(_started_at)), total)
                except Exception:  # noqa: BLE001
                    pass

        with open(video_path, "rb") as fh:
            while sent < total:
                _el = time.time() - _t0
                if _el > deadline_seconds:
                    raise RuntimeError(
                        f"{video_path.name}: {sent / (1024 * 1024):.1f}/"
                        f"{_mb:.1f} MB after {_el:.0f}s — out of budget, "
                        f"keeping the progress for the next attempt"
                    )
                fh.seek(sent)
                body = fh.read(int(_chunk))
                if not body:
                    # The file shrank under us (re-encoded mid-flight).
                    raise RuntimeError(
                        f"{video_path.name} ended at {sent} of {total} bytes"
                    )
                try:
                    out = self._retry(
                        "POST", "/upload-chunk",
                        data={
                            "upload_id": upload_id,
                            "offset": str(sent),
                            "total_size": str(total),
                        },
                        make_files=lambda b=body: {
                            "chunk": ("chunk.bin", io.BytesIO(b),
                                      "application/octet-stream"),
                        },
                        timeout=int(chunk_timeout),
                        retries=1,
                    )
                except Exception as exc:  # noqa: BLE001
                    # A dead window, almost certainly. Don't abandon the
                    # clip — wait for the modem to come back and re-ask
                    # where we are, because this chunk may have landed
                    # and only its reply was lost.
                    stalls += 1
                    _clean = 0
                    # A timeout means this chunk was too big for what the
                    # link is currently giving. Halving costs one more
                    # round trip; not halving costs the whole chunk again
                    # every time, which is how 82% became a plateau.
                    if _chunk > CHUNK_MIN_BYTES:
                        _chunk = max(CHUNK_MIN_BYTES, _chunk // 2)
                        # Every drop is evidence the ceiling is wrong for
                        # this link, so make the next attempt at it dearer.
                        _grow_need = min(CHUNK_GROW_MAX, _grow_need * 2)
                        log.info(
                            "upload: dropping to %d KB chunks — the link is "
                            "not placing %d KB inside %ds",
                            _chunk // 1024, (_chunk * 2) // 1024,
                            int(chunk_timeout),
                        )
                        if on_chunk_size is not None:
                            try:
                                on_chunk_size(_chunk)
                            except Exception:  # noqa: BLE001
                                pass
                    if stalls > max_stalls:
                        raise RuntimeError(
                            f"{video_path.name}: {stalls} stalled chunks at "
                            f"{sent / (1024 * 1024):.1f}/{_mb:.1f} MB ({exc})"
                        ) from exc
                    log.info(
                        "upload: %s stalled at %.1f/%.1f MB (%s) — waiting "
                        "%.0fs for the link, progress is kept",
                        video_path.name, sent / (1024 * 1024), _mb,
                        str(exc)[:80], stall_wait,
                    )
                    time.sleep(stall_wait)
                    sent = self._upload_offset(upload_id, total, sent)
                    _note(sent)
                    continue
                stalls = 0
                # Earn the size back, slowly: a run of clean chunks means
                # the link has room for a bigger one, and bigger chunks
                # are fewer round trips.
                _clean += 1
                if _clean >= _grow_need and _chunk < _chunk_max:
                    _clean = 0
                    _chunk = min(_chunk_max, _chunk * 2)
                    log.info("upload: back up to %d KB chunks",
                             _chunk // 1024)
                    if on_chunk_size is not None:
                        try:
                            on_chunk_size(_chunk)
                        except Exception:  # noqa: BLE001
                            pass
                if out.get("resync"):
                    # Server and Pi disagreed on progress; the server wins.
                    sent = int(out.get("received") or 0)
                    _note(sent)
                    continue
                sent = int(out.get("received") or (sent + len(body)))
                _note(sent)
                if time.time() - _last_log >= 15.0:
                    _last_log = time.time()
                    log.info(
                        "upload: %s %.1f/%.1f MB (%.0f%%)",
                        video_path.name, sent / (1024 * 1024), _mb,
                        100.0 * sent / total,
                    )

        data = {
            "session_id": session_id,
            "upload_id": upload_id,
            "total_size": str(total),
            "filename": video_path.name,
        }
        if recording_started_at is not None:
            data["recording_started_at"] = repr(float(recording_started_at))
            # ...AND HOW MUCH THAT STAMP IS WORTH. The stamp above is
            # only as good as this Pi's clock, and the backend has no
            # other way to know. See clock_offset().
            _off, _err = clock_offset()
            if _off is not None:
                data["clock_offset_sec"] = repr(float(_off))
                data["clock_error_sec"] = repr(float(_err or 0.0))
        # WHERE THIS FILE'S HOLES ARE. The stream-copy ring concatenates
        # one-second segments, so a segment the ring never wrote leaves
        # no trace -- the file runs contiguously over the hole and
        # "t seconds in" stops meaning "t seconds after it started".
        # The backend places the green cut by exactly that conversion,
        # so without this it walks off the strike by however much is
        # missing. `None` means unmeasured and is simply not sent; `[]`
        # means measured and clean, and IS sent, because the two are
        # different claims.
        if gaps is not None:
            data["gaps"] = json.dumps(gaps)
        out = self._retry(
            "POST", "/upload-complete", data=data, timeout=60, retries=3,
        )
        if out.get("resync"):
            # Rare: the server holds less than we think (a part pruned
            # mid-flight). Report it as a failure so the spool retries
            # the whole clip rather than silently losing it.
            raise RuntimeError(
                f"{video_path.name}: server has "
                f"{int(out.get('received') or 0)} of {total} bytes at commit"
            )
        _el = max(0.001, time.time() - _t0)
        log.info(
            "upload OK (chunked): %s, %.1f MB in %.1fs (~%.0f kbps)",
            video_path.name, _mb, _el, (total * 8 / 1024) / _el,
        )
        return out


# ---------------------------------------------------------------------
# Heartbeat thread
# ---------------------------------------------------------------------

class HeartbeatThread(threading.Thread):
    """Daemon thread that pings /heartbeat at a fixed interval so the
    admin UI can see this camera as alive. Failures are warnings,
    not fatal — the main capture loop keeps running even if the
    backend is briefly unreachable."""

    def __init__(
        self, client: BackendClient, interval: int, firmware: str,
        extra_fn=None,
    ):
        super().__init__(daemon=True, name="heartbeat")
        self.client = client
        self.interval = max(15, int(interval))
        self.firmware = firmware
        # Optional callable returning a dict of extra form fields to
        # ride along on each heartbeat (e.g. battery telemetry).
        # Failures inside it must never kill the heartbeat.
        self.extra_fn = extra_fn
        self.stopping = threading.Event()
        # Focus mode: report far more often for a while, so someone at
        # the mount can turn a ring against a live number instead of
        # waiting a minute per adjustment. `_wake` cuts the current sleep
        # short so arming it is felt immediately rather than up to a full
        # interval later.
        self._wake = threading.Event()
        self.fast_interval = 3
        self._fast_until = 0.0

    def report_soon(self) -> None:
        """Send the next heartbeat immediately instead of at the next
        interval. For an answer the operator is waiting on — the camera's
        exposure read-back — where a minute of silence reads as failure.
        """
        self._wake.set()

    def set_fast_until(self, monotonic_deadline: float) -> None:
        """Report at fast_interval until this monotonic time."""
        was_fast = self._fast_until > time.monotonic()
        self._fast_until = float(monotonic_deadline)
        if not was_fast:
            self._wake.set()

    def _sleep_interval(self) -> float:
        if self._fast_until > time.monotonic():
            return max(1, int(self.fast_interval))
        return self.interval

    def run(self) -> None:
        # First heartbeat immediately so admin UI sees the camera
        # come online without waiting a full interval.
        while not self.stopping.is_set():
            # CLEARED BEFORE THE PAYLOAD IS BUILT, not after the send. A
            # request that arrives while this heartbeat is in flight has
            # nothing in this payload, so the flag has to survive to the
            # next loop — clearing it afterwards would swallow it and
            # leave the operator waiting a full interval for an answer.
            self._wake.clear()
            extra = None
            if self.extra_fn is not None:
                try:
                    extra = self.extra_fn()
                except Exception as exc:  # noqa: BLE001
                    log.warning("heartbeat extra_fn failed: %s", exc)
            try:
                self.client.heartbeat(
                    firmware_version=self.firmware, extra=extra,
                )
                log.debug("heartbeat ok")
            except Exception as exc:  # pragma: no cover
                log.warning("heartbeat failed: %s", exc)
            # Wait the interval, but wake early if focus mode is armed
            # mid-sleep. Polling in short slices keeps stop() responsive
            # without a second event to reason about.
            _deadline = time.monotonic() + self._sleep_interval()
            while time.monotonic() < _deadline:
                if self.stopping.wait(0.25):
                    return
                if self._wake.is_set():
                    break

    def stop(self) -> None:
        self.stopping.set()


# ---------------------------------------------------------------------
# Recording a swing the backend never heard about
# ---------------------------------------------------------------------

class TriggerGate:
    """May the tee record a swing whose /event-trigger never landed?

    THE LINK IS NOT UP WHEN THE SWING HAPPENS. Measured on the tee rig,
    14 Oct: the modem re-enumerates roughly every three minutes, which
    on a good run leaves ten seconds an hour where a trigger POST cannot
    complete. Two swings died in consecutive minutes that way, each one
    logged as `event_trigger failed — skipping` and then never recorded
    at all. The clip was not lost in transit; it was never cut.

    Everything DOWNSTREAM of the trigger already survives an unreachable
    backend. The spool holds a clip for 24 hours, the bitrate ladder
    backs off, and _recover_lost_event re-registers a session the server
    has no row for at the moment the clip finally goes up. The trigger
    is the one call on the capture path with no fallback, and it is the
    first one, so its failure takes the whole swing with it.

    So: record anyway, and let the recovery that already exists do its
    job. The only thing that should stop the tee recording is the
    operator having PAUSED it — and that answer comes from the backend,
    which by definition we cannot reach at the moment we need it.

    Hence this gate. The backend states `triggering_enabled` on every
    watch-status poll (about once a second), and this remembers the last
    answer it gave:

      last answer was ENABLED  -> record. The swing is real.
      last answer was PAUSED   -> do not. The operator said no, and
                                  nothing since has said otherwise.
      no answer ever seen      -> record.

    THAT LAST LINE IS A CHOICE, and it is the one that keeps footage.
    A rig that has never had a successful poll is far more likely to be
    a camera on a tee box with a sick modem than a paused camera on a
    bench, and the cost of being wrong is bounded: the spool is capped
    by size and age, so the worst case is some clips that get dropped
    without ever being sent. The cost of the other default is every
    swing of the round.

    REMEMBERED ON DISK, because the case that defeats an in-memory
    answer is a Pi that reboots during an outage — exactly what a
    browning-out rig does. Without the file it would wake up with no
    answer, take the keep-footage default, and spool clips for a camera
    the operator paused hours ago.

    An older backend omits the field. ABSENT IS NOT PAUSED: a missing
    key teaches this nothing and leaves the memory alone, so a Pi
    running ahead of its backend keeps recording rather than going
    quiet.
    """

    FILENAME = "trigger-gate.json"

    def __init__(self, state_dir: Optional[Path] = None):
        self._path = (Path(state_dir) / self.FILENAME) if state_dir else None
        self._enabled: Optional[bool] = self._load()

    # ---- the backend's answer ---------------------------------------

    def note_backend_state(self, triggering_enabled) -> None:
        """Remember what watch-status just said. Called on every poll.

        `None` means the key was absent -- an older backend -- and is
        not an answer, so it changes nothing.
        """
        if triggering_enabled is None:
            return
        val = bool(triggering_enabled)
        if val == self._enabled:
            return
        self._enabled = val
        log.info(
            "triggering is %s for this camera (per the backend)",
            "enabled" if val else "PAUSED",
        )
        self._save()

    @property
    def last_known_enabled(self) -> Optional[bool]:
        """True, False, or None for "never heard"."""
        return self._enabled

    # ---- the decision -----------------------------------------------

    def should_record_unregistered(self, session_id: str = "") -> bool:
        """The trigger did not land. Record this swing anyway?"""
        if self._enabled is False:
            log.info(
                "trigger: session=%s not recorded — the backend is "
                "unreachable AND the last thing it told us was that "
                "triggering is paused for this camera", session_id,
            )
            return False
        log.warning(
            "trigger: session=%s did not reach the backend — recording it "
            "anyway%s. The clip will spool and re-register itself when the "
            "link returns.", session_id,
            "" if self._enabled else " (we have never had an answer from "
                                     "the backend about this camera)",
        )
        return True

    # ---- persistence ------------------------------------------------

    def _load(self) -> Optional[bool]:
        if self._path is None:
            return None
        try:
            val = json.loads(self._path.read_text()).get("triggering_enabled")
        except Exception:  # noqa: BLE001 - absent, truncated, not ours
            return None
        return None if val is None else bool(val)

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.write_text(
                json.dumps({"triggering_enabled": self._enabled}))
        except Exception as exc:  # noqa: BLE001
            log.debug("trigger gate: could not persist state: %s", exc)


# ---------------------------------------------------------------------
# Background upload worker
# ---------------------------------------------------------------------

class BackgroundUploader(threading.Thread):
    """Serialized background upload worker.

    Capture loops enqueue a finished clip and return IMMEDIATELY, so the
    (slow, on cellular) compress + upload never blocks detecting/polling
    for the next event. That blocking was why the green — busy uploading
    the previous clip — missed the start of the next event and recorded a
    short clip out of sync with the tee. With this, the loop is back
    listening within milliseconds, so it catches every trigger and records
    the full window.

    Uploads are processed one at a time (a single worker) so we never run
    several ffmpeg encodes / uploads at once on the Pi. Optional
    `compress_kbps` re-encodes each clip to H.264 before sending.
    """

    def __init__(
        self,
        client: "BackendClient",
        *,
        compress_kbps: int = 0,
        scale_height: Optional[int] = None,
        spool_dir: Optional[Path] = None,
        spool_max_mb: int = 2048,
        spool_max_age_hours: float = 24.0,
        # A 6.5 MB clip goes in ~10s on a clear link. These are the point
        # at which we stop believing the link is merely busy and start
        # believing it is congested — generous multiples of 10s, not the
        # minutes they used to be. A long attempt is not patience, it is
        # occupation.
        fresh_timeout: int = 60,
        idle_timeout: int = 90,
        patient_timeout: int = 120,
        backoff_base: float = 20.0,
        backoff_max: float = 600.0,
        settle_seconds: float = 120.0,
        chunked: bool = True,
        chunk_kb: int = 512,
    ):
        super().__init__(daemon=True, name="uploader")
        self.client = client
        self.compress_kbps = int(compress_kbps)
        self.scale_height = scale_height
        self._q: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        # THE SPOOL. A clip whose upload fails used to be deleted in a
        # `finally`, so five swings of footage were destroyed on a link
        # that was merely down for twenty minutes. Failures now go here,
        # already compressed, and are retried when the queue is idle.
        # Bounded by size and age so a week offline cannot fill the card.
        self.spool_dir = Path(spool_dir) if spool_dir else None
        self.spool_max_bytes = int(spool_max_mb) * 1024 * 1024
        self.spool_max_age = float(spool_max_age_hours) * 3600.0
        self._next_spool_sweep = 0.0
        # True while a clip is actually on the wire, so pending_count()
        # does not read zero in the gap between dequeue and send.
        self._sending = False
        # Fresh clip with others waiting / fresh clip alone / spool retry.
        self.fresh_timeout = int(fresh_timeout)
        self.idle_timeout = int(idle_timeout)
        # THE SPOOL RETRY CAN AFFORD TO WAIT — and with chunking it can
        # afford far more than it could before. A long whole-file attempt
        # was occupation: it held the wire for minutes and, if it missed,
        # left nothing behind, which is why this was cut to two minutes.
        # A long chunked attempt is the opposite — every slice that lands
        # stays landed. The spool sweep only runs when the queue is empty
        # and the link is quiet, so the wait costs nothing and is exactly
        # what a 6 MB clip needs to cross twenty modem lifetimes.
        self.patient_timeout = int(patient_timeout) * (5 if chunked else 1)
        # BACK OFF WHEN THE LINK IS FAILING. Measured at Snee Farm: with
        # both agents retrying back-to-back the uplink delivered 4.8 KB/s;
        # with them stopped, 162 KB/s. Same link, same minute, 35x. The
        # retries were starving the very transfers they existed to
        # complete — congestion collapse, and it cannot recover on its own
        # because nothing ever lets the link go idle.
        #
        # So after a failure the uploader waits, doubling each time, and
        # during that wait it does not attempt ANYTHING — a fresh clip is
        # spooled without a try. That is what creates the idle window. One
        # success resets it.
        self.backoff_base = float(backoff_base)
        self.backoff_max = float(backoff_max)
        self._fails = 0
        self._quiet_until = 0.0
        # ADAPTIVE BITRATE. compress_kbps is the ceiling we would like;
        # this is what the link has shown it will actually take. Shrinking
        # spooled clips after the fact only mops up — while the tee keeps
        # ENCODING at 1500 kbps, it keeps manufacturing 6 MB files the
        # link cannot move, faster than the spool can rescue them. Lower
        # it on repeated failure, recover it slowly on sustained success.
        # ...and REMEMBERED ACROSS RESTARTS. It resets to the configured
        # ceiling in __init__, so every restart re-learned from scratch:
        # the tee spent an afternoon discovering the link would only take
        # 400 kbps, then a service restart put it straight back to 1500
        # and it started manufacturing 17 MB clips again. Restarts are
        # frequent (every update is one). The state belongs on disk.
        self._kbps_now = int(compress_kbps)
        self._wins = 0
        # DO ONE THING AT A TIME. Observed on the course: a single golfer
        # coming through with nothing else happening uploaded fine; the
        # same Pi triggering, recording, compressing and uploading at once
        # could not move 3.1 MB needing 212 kbps, on a link that had just
        # measured 1300. So the uploader now stands down entirely while a
        # capture is running, and for a settle period after it ends. Clips
        # recorded in the meantime are compressed and spooled, not sent.
        self._capture_active = False
        self._last_capture_end = 0.0
        self.settle_seconds = float(settle_seconds)
        # SEND IN SLICES. The tee's modem is up ~23s at a time before it
        # re-enumerates; a whole-file POST of a 6.5 MB clip cannot finish
        # inside that and threw away every byte it had sent. Chunks bank
        # progress server-side, so a clip crosses as many modem lifetimes
        # as it needs. Set upload_chunked: false in config to go back to
        # whole-file POSTs.
        self.chunked = bool(chunked)
        self.chunk_bytes = max(CHUNK_MIN_BYTES, int(chunk_kb) * 1024)
        # What the link has actually accepted, remembered across attempts.
        # Re-learning it from 512 KB on every retry means re-paying the
        # timeouts that taught us in the first place, and on a spooled
        # clip that is most of the attempt.
        self._chunk_now = self.chunk_bytes
        self._last_progress = 0
        self._last_orphaned = False
        if self.spool_dir is not None:
            try:
                self.spool_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                log.warning("uploader: no spool dir (%s) — failures will be "
                            "dropped as before", exc)
                self.spool_dir = None
        self._load_kbps()

    def pending_count(self) -> int:
        """Clips still owed to the backend: queued, in flight, or spooled.

        FOR THE CURFEW, which must not power the rig off mid-upload. A
        clip spooled at 20:55 survives the halt — the spool is on the SD
        card precisely so it does — but it does not reach anybody until
        the Pi wakes at 06:00, and a hole-in-one that arrives the next
        morning has missed the moment it was recorded for.
        """
        n = self._q.qsize() + (1 if self._sending else 0)
        if self.spool_dir is not None:
            try:
                n += len(list(self.spool_dir.glob("*.mp4")))
            except OSError:
                pass
        return n

    def enqueue(self, session_id: str, clip_path: Path,
                recording_started_at: Optional[float],
                real_fps: Optional[float] = None,
                precompressed: bool = False,
                gaps: Optional[list] = None) -> None:
        """Hand a finished clip to the worker and return at once.

        `real_fps` (measured delivered rate) re-clocks the clip during
        compression so a frame-dropping capture still plays in real time.

        `precompressed` says the clip is ALREADY what we want to send —
        the stream-copy engine hands over the camera's own H.264 at the
        camera's own bitrate, and putting that through compress_for_upload
        would spend an ffmpeg pass to produce a second-generation copy of
        a first-generation file. The spool's existing retry ladder still
        applies: a clip that keeps failing is re-encoded smaller, because
        at that point losing quality beats losing the clip.

        `gaps` is this clip's hole map from the stream-copy ring --
        [[file_offset_sec, missing_sec], ...] -- which the backend
        needs to turn a position in this file back into a real
        instant. None means nobody measured (the decode path, which
        fills its own gaps as it encodes); [] means measured and
        clean. Those are different answers and must not collapse into
        one, or an unmeasured clip would read as a perfect one."""
        self._q.put(
            (session_id, clip_path, recording_started_at, real_fps,
             bool(precompressed), gaps),
        )
        depth = self._q.qsize()
        if depth > 1:
            log.info("uploader: %d clip(s) queued", depth)

    # ---- spool ------------------------------------------------------

    def _spool(self, session_id: str, clip_path: Path,
               ts: Optional[float], tries: int,
               compressed: bool = True,
               gaps: Optional[list] = None) -> bool:
        """Park a failed clip for a later attempt. True if it was kept."""
        if self.spool_dir is None or not clip_path.exists():
            return False
        try:
            dest = self.spool_dir / clip_path.name
            clip_path.replace(dest)
            dest.with_suffix(".json").write_text(json.dumps({
                "session_id": session_id,
                "recording_started_at": ts,
                # THE HOLE MAP TRAVELS WITH THE CLIP. A spooled clip is
                # retried hours later from this file alone; dropping the
                # map here would land a holed clip on the backend looking
                # perfectly clean, which is the exact arithmetic this
                # whole path exists to protect.
                "gaps": gaps,
                "tries": int(tries),
                # What it is currently encoded at, so repeated failures
                # can step it down instead of retrying the same bytes.
                "kbps": int(self._kbps_now or 0),
                # Already carrying the encode we mean to send — whether
                # this uploader made it or the camera did. Re-encoding on
                # every retry would cost an ffmpeg pass and degrade it
                # each time. RECORDED, not assumed: a stream-copied clip
                # spooled without an attempt has had nothing done to it,
                # and writing True here would have been a lie the retry
                # ladder then acted on.
                "compressed": bool(compressed),
                # WHEN THIS CLIP JOINED THE SPOOL, and the key the
                # queue is ordered and expired by. It used to be the
                # file's mtime, which the shrink ladder rewrites every
                # time it re-encodes a clip -- see _spool_entries.
                "spooled_at": time.time(),
            }))
            log.warning(
                "uploader: kept %s (%.1f MB) for a later attempt — %d clip(s) "
                "now waiting on the link",
                dest.name, dest.stat().st_size / (1024 * 1024),
                len(list(self.spool_dir.glob("*.mp4"))),
            )
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("uploader: could not spool %s: %s", clip_path.name, exc)
            return False

    def _spool_entries(self) -> list:
        """Every spooled clip as (joined_at, path, meta), oldest first.

        ORDERED BY WHEN THE CLIP JOINED THE SPOOL, NOT BY ITS mtime.
        Those were the same thing right up until the shrink ladder
        re-encoded a clip: `compress_for_upload` replaces the file, so
        the clip the sweep had been patiently grinding on acquired a
        brand-new mtime and sorted to the BACK of the queue. The sweep
        moved to a different clip, banked a little of that one, shrank
        it, and lost it the same way.

        The result was the thing _retry_one_spooled's "DO NOT ROTATE"
        comment was written to prevent, arriving through the one door
        that comment did not cover: a spool where every clip was 10-25%
        uploaded and not one of them had finished.

        mtime also decided EVICTION, so a re-encode reset the clip's
        24-hour clock — a shrunk clip could outlive the cap forever
        while genuinely older footage was dropped to make room for it.

        `spooled_at` is written once, by _spool, and carried across
        every meta rewrite after that. Clips spooled by an older agent
        have no such key, so mtime remains the fallback — and
        compress_for_upload now restores mtime across a re-encode, which
        keeps that fallback honest for them too.
        """
        if self.spool_dir is None:
            return []
        try:
            paths = list(self.spool_dir.glob("*.mp4"))
        except OSError:
            return []
        out: list = []
        for p in paths:
            side = p.with_suffix(".json")
            try:
                meta = json.loads(side.read_text()) if side.exists() else {}
            except Exception:  # noqa: BLE001
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            try:
                joined = float(meta.get("spooled_at") or 0)
            except (TypeError, ValueError):
                joined = 0.0
            if joined <= 0:
                try:
                    joined = p.stat().st_mtime
                except OSError:
                    continue      # vanished under us; nothing to send
            out.append((joined, p, meta))
        out.sort(key=lambda e: e[0])
        return out

    def _spooled_count(self) -> int:
        """How many clips are waiting on the link."""
        return len(self._spool_entries())

    def _park_fresh(self) -> tuple:
        """Should a fresh clip be parked rather than attempted?

        Returns (quiet_seconds, backlog_depth); non-zero in either slot
        means park it. DECIDED ONCE, and in one place, because the
        answer has two independent reasons and the log line downstream
        has to say which one applied.
        """
        return (max(self._in_backoff(), self._settling()),
                self._spooled_count() if self.spool_dir else 0)

    def _prune_spool(self) -> None:
        """Keep the spool inside its size and age bounds, oldest out first."""
        if self.spool_dir is None:
            return
        entries = self._spool_entries()
        now = time.time()
        total = 0
        keep: list = []
        for joined, p, _meta in reversed(entries):     # newest first
            try:
                st = p.stat()
            except OSError:
                continue
            if (now - joined) > self.spool_max_age:
                continue
            if total + st.st_size > self.spool_max_bytes:
                continue
            total += st.st_size
            keep.append(p)
        for _joined, p, _meta in entries:
            if p in keep:
                continue
            log.warning("uploader: dropping spooled %s (spool full or stale)",
                        p.name)
            p.unlink(missing_ok=True)
            p.with_suffix(".json").unlink(missing_ok=True)

    def _next_spooled(self):
        """The oldest clip waiting on the link, or None."""
        entries = self._spool_entries()
        if not entries:
            return None
        _joined, path, meta = entries[0]
        return path, meta

    # ---- worker -----------------------------------------------------

    def _kbps_file(self):
        return self.spool_dir / "learned_kbps.json" if self.spool_dir else None

    def _load_kbps(self) -> None:
        """Pick up what the link taught us before the last restart."""
        f = self._kbps_file()
        if f is None or not f.exists():
            return
        try:
            _saved = json.loads(f.read_text()) or {}
            v = int(_saved.get("kbps") or 0)
        except Exception:  # noqa: BLE001
            return
        # The chunk size too. Relearning it costs a full chunk timeout
        # per halving, and the agent restarts often -- every update is
        # one, and the tee's log shows a restart landing mid-clip. Paying
        # 45s to rediscover a number we already had is the same waste the
        # adaptation exists to avoid.
        try:
            _cs = int(_saved.get("chunk_bytes") or 0)
            if CHUNK_MIN_BYTES <= _cs < self._chunk_now:
                log.info(
                    "uploader: resuming with %d KB chunks (learned before "
                    "the last restart)", _cs // 1024,
                )
                self._chunk_now = _cs
        except Exception:  # noqa: BLE001
            pass
        # Never above the configured ceiling — the operator may have
        # lowered it since — and never below the floor.
        if SHRINK_FLOOR_KBPS <= v < self._kbps_now:
            log.info(
                "uploader: resuming at %d kbps (learned before the last "
                "restart; ceiling is %d)", v, self._kbps_now,
            )
            self._kbps_now = v

    def _save_kbps(self) -> None:
        f = self._kbps_file()
        if f is None:
            return
        try:
            f.write_text(json.dumps({
                "kbps": int(self._kbps_now),
                "chunk_bytes": int(self._chunk_now),
            }))
        except Exception:  # noqa: BLE001
            pass

    def capture_started(self) -> None:
        """The camera is recording. Get off the wire."""
        self._capture_active = True

    def capture_ended(self) -> None:
        """Recording finished; start the settle clock."""
        self._capture_active = False
        self._last_capture_end = time.time()

    def _settling(self) -> float:
        """Seconds until it is polite to transmit again. 0 = go ahead."""
        if self._capture_active:
            return self.settle_seconds
        if not self._last_capture_end:
            return 0.0
        return max(0.0,
                   (self._last_capture_end + self.settle_seconds) - time.time())

    def _note_result(self, ok: bool, held_seconds: float = 0.0,
                     progressed_bytes: int = 0) -> None:
        """Widen or clear the quiet window after an attempt.

        `held_seconds` is how long the failed attempt occupied the wire,
        and the quiet window is at least that long. A flat 20s after an
        attempt that burned 316 seconds is a 94% duty cycle — the same
        congestion loop the backoff exists to break, just slower. Silence
        has to be proportional to the noise that preceded it.

        `progressed_bytes` is what a chunked attempt banked on the server
        before it stopped. That distinction did not exist when this was
        written: a whole-file attempt either arrived or achieved nothing,
        so long-and-failed meant pure occupation and deserved a long
        silence. Chunked changes it. Observed on the tee: an attempt
        carried a clip from 51% to 86% across five modem deaths and was
        then sent quiet for 452 seconds for its trouble — punished for
        the very progress it exists to make. An attempt that moved bytes
        is the link WORKING, just slowly, so it takes the base pause and
        does not escalate.
        """
        if not ok and progressed_bytes > 0:
            self._quiet_until = time.time() + self.backoff_base
            log.info(
                "uploader: attempt ended with %.1f MB banked on the server — "
                "not a failed link, a slow one. Pausing %.0fs, then resuming "
                "from where it stopped.",
                progressed_bytes / (1024 * 1024), self.backoff_base,
            )
            return
        if ok:
            if self._fails:
                log.info("uploader: link is back — backoff cleared after "
                         "%d failure(s)", self._fails)
            self._fails = 0
            self._quiet_until = 0.0
            # Earn quality back slowly. Ten clean uploads in a row is the
            # link telling us it has room; step up rather than jump, so a
            # brief good patch does not undo the adaptation.
            self._wins += 1
            if (self._wins >= KBPS_RECOVER_AFTER
                    and self._kbps_now < self.compress_kbps):
                self._wins = 0
                _up = min(self.compress_kbps, int(self._kbps_now * 1.5))
                log.info("uploader: %d clean upload(s) — raising the encode "
                         "bitrate %d -> %d kbps", KBPS_RECOVER_AFTER,
                         self._kbps_now, _up)
                self._kbps_now = _up
                self._save_kbps()
            return
        self._wins = 0
        self._fails += 1
        wait = min(
            self.backoff_max,
            max(self.backoff_base * (2 ** (self._fails - 1)),
                float(held_seconds)),
        )
        self._quiet_until = time.time() + wait
        log.warning(
            "uploader: %d consecutive failure(s), last one held the link "
            "%.0fs — going quiet for %.0fs so it can actually drain. Clips "
            "recorded meanwhile are spooled without an attempt.",
            self._fails, held_seconds, wait,
        )
        # ...and stop MAKING clips this link cannot carry.
        if (self._fails >= self._shrink_after()
                and self._kbps_now > SHRINK_FLOOR_KBPS):
            _new = max(SHRINK_FLOOR_KBPS, self._kbps_now // 2)
            log.warning(
                "uploader: %d failures in a row — dropping the encode "
                "bitrate %d -> %d kbps so new clips are small enough to "
                "get through. It recovers after %d clean uploads.",
                self._fails, self._kbps_now, _new, KBPS_RECOVER_AFTER,
            )
            self._kbps_now = _new
            self._save_kbps()

    def _in_backoff(self) -> float:
        """Seconds left of the quiet window, 0 if we may transmit."""
        return max(0.0, self._quiet_until - time.time())

    def _shrink_after(self) -> int:
        """How many failures before we re-encode smaller.

        Chunked uploads change the arithmetic. A failed whole-file POST
        left nothing behind, so shrinking cost only quality. A failed
        chunked attempt has banked most of the clip on the server —
        re-encoding changes the byte count, which correctly invalidates
        that progress and starts over. So when chunking, shrinking is a
        last resort rather than a third-strike reflex: give the clip
        several more passes to inch across first.
        """
        return SHRINK_AFTER_TRIES * 3 if self.chunked else SHRINK_AFTER_TRIES

    def _deliver(self, session_id: str, clip_path: Path, ts: Optional[float],
                 retries: int, timeout: int,
                 gaps: Optional[list] = None) -> dict:
        """One delivery of an already-compressed clip. Raises on failure."""
        if not self.chunked:
            return self.client.upload_event(
                session_id, clip_path, recording_started_at=ts,
                retries=retries, timeout=timeout, gaps=gaps,
            )
        # `timeout` x `retries` is the budget the caller already sized for
        # this clip's place in the queue; chunked spends it as ONE deadline
        # rather than N whole-file attempts that each discard their own
        # progress. A short budget is no longer a wasted one — a fresh clip
        # behind a queue banks whatever it manages and the spool resumes
        # from there.
        def _seen(nbytes, _total):
            self._last_progress = int(nbytes)

        def _sized(nbytes):
            self._chunk_now = int(nbytes)
            self._save_kbps()

        return self.client.upload_event_chunked(
            session_id, clip_path, recording_started_at=ts, gaps=gaps,
            chunk_bytes=self._chunk_now,
            # Start where the link left us, but allow the climb back to
            # the CONFIGURED size rather than to wherever we were beaten
            # down to. See _chunk_max in upload_event_chunked.
            chunk_max=self.chunk_bytes,
            chunk_timeout=min(45, max(20, int(timeout))),
            deadline_seconds=int(timeout) * max(1, int(retries)),
            on_progress=_seen,
            on_chunk_size=_sized,
        )

    # What _recover_lost_event managed. Three outcomes, not two,
    # because "no event can ever exist for this clip" and "we could not
    # ask" must not share an answer -- the first one deletes footage.
    RECOVERED = "registered"
    RECOVER_REFUSED = "refused"
    RECOVER_UNREACHABLE = "unreachable"

    def _recover_lost_event(self, session_id: str) -> str:
        """Re-register a session the server has no event for.

        A trigger can be lost — the backend mid-deploy, the modem between
        lives — and the tee then records and uploads a clip for a session
        that was never registered. /event-trigger is idempotent and will
        create the row, so the footage lands instead of being binned. The
        `recover` flag stops it waking the green Pi: the swing is minutes
        in the past, so the green would only record an empty tee box.

        Only the tee can do this; the backend rejects event-trigger from a
        green camera, and a green clip with no tee half is unusable anyway.
        """
        try:
            out = self.client.recover_event(session_id)
        except BackendUnreachable as exc:
            # WE DID NOT GET AN ANSWER, which is not the same as being
            # told no. The caller must keep the clip: a 404 on the
            # upload plus a dead modem on the recovery looks exactly
            # like an orphan and is not one, and treating it as one
            # DELETES the footage. On the tee rig, where the modem
            # re-enumerates every three minutes, a recovery landing in
            # one of those gaps is routine.
            log.warning(
                "uploader: could not re-register %s — the backend did not "
                "answer (%s). Keeping the clip; this says nothing about "
                "whether an event can exist for it.", session_id, exc,
            )
            return self.RECOVER_UNREACHABLE
        except Exception as exc:  # noqa: BLE001
            # The backend answered and refused -- most often because the
            # operator deleted the session, which /event-trigger
            # declines to undo. Nothing to keep the clip for.
            log.warning("uploader: backend refused to re-register %s: %s",
                        session_id, exc)
            return self.RECOVER_REFUSED
        log.warning(
            "uploader: %s had no event on the server — re-registered it as "
            "event %s (tee-only) so the clip is not lost",
            session_id, out.get("event_id"),
        )
        return self.RECOVERED

    def _compress_this(self, precompressed: bool) -> bool:
        """Should this clip be re-encoded before it goes up?

        ONE ANSWER, ASKED IN FOUR PLACES. The pre-spool path, _send, and
        both _spool calls each used to spell this out as
        `not _precompressed`, and that is how a stream-copied clip got
        re-encoded to 720p once already: the flag guarded _send, and a
        clip spooled during a capture never reaches _send. Four copies
        of a rule is four chances for one of them to be wrong.

        A clip the uploader encoded itself is the ladder's to shrink.

        A PRECOMPRESSED CLIP IS EXEMPT UNTIL THE LINK SAYS OTHERWISE.
        The copy engine hands over the camera's own H.264 and re-encoding
        it spends a pass to make a second-generation copy of a
        first-generation file -- worth avoiding on a link that can carry
        it. On a link that cannot, it is the whole problem: the ladder
        drops _kbps_now after six passes of a clip inching across, which
        is exactly the right response, and on a copy-engine rig that
        lowered ceiling was spent nowhere, because every future clip was
        exempt too. The tee sat at 36% of 1.7 MB with the one lever that
        could have helped it wired to nothing.

        So the exemption lasts while the ceiling is untouched, and lifts
        once the link has forced the encode below it. It restores itself:
        KBPS_RECOVER_AFTER clean sends walk _kbps_now back up, and when
        it reaches the ceiling again copy clips go back to
        first-generation. Losing quality beats losing the clip -- but
        only for as long as the link actually demands it.
        """
        if self._kbps_now <= 0:
            return False
        if not precompressed:
            return True
        return self._kbps_now < self.compress_kbps

    def _send(self, session_id: str, clip_path: Path, ts: Optional[float],
              real_fps: Optional[float], compress: bool, retries: int,
              timeout: int, gaps: Optional[list] = None) -> bool:
        # Bytes this attempt banked on the server, for _note_result. Zero
        # on the whole-file path, which has no partial state to speak of.
        self._last_progress = 0
        self._last_orphaned = False
        try:
            if compress and self._kbps_now > 0:
                compress_for_upload(
                    clip_path,
                    target_kbps=self._kbps_now,
                    scale_height=(
                        int(self.scale_height) if self.scale_height else None
                    ),
                    force_input_fps=real_fps,
                )
        except Exception as exc:  # pragma: no cover
            log.error("compress failed for %s: %s", session_id, exc)
            return False

        # Two passes at most. The second happens only when the first was
        # rejected for having no event AND we managed to re-register one.
        for _pass in (0, 1):
            try:
                result = self._deliver(
                    session_id, clip_path, ts, retries, timeout, gaps,
                )
            except UnattachableClip as exc:
                if _pass == 0:
                    _recovery = self._recover_lost_event(session_id)
                    if _recovery == self.RECOVERED:
                        continue
                    if _recovery == self.RECOVER_UNREACHABLE:
                        # Deliberately NOT orphaned: _last_orphaned
                        # deletes the clip, and we do not know that it
                        # is undeliverable -- only that we could not
                        # find out. An ordinary failure keeps it
                        # spooled for the next attempt.
                        log.warning(
                            "upload of %s has no event to attach to and the "
                            "backend could not be asked to make one — "
                            "keeping the clip for the next attempt",
                            session_id,
                        )
                        return False
                self._last_orphaned = True
                log.error(
                    "upload rejected for %s: %s — there is no event to "
                    "attach it to, so it will not be retried",
                    session_id, exc,
                )
                return False
            except Exception as exc:  # pragma: no cover
                log.error("background upload failed for %s: %s",
                          session_id, exc)
                return False
            log.info(
                "uploaded: event=%s status=%s ready=%s",
                result.get("event_id"), result.get("status"),
                result.get("ready_to_process"),
            )
            return True
        return False

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                (session_id, clip_path, ts, real_fps,
                 _precompressed, _gaps) = self._q.get(timeout=0.5)
                # DECIDED ONCE, for every path this clip can take. The
                # four sites below have to agree about whether this file
                # has been re-encoded, and computing it four times is how
                # they stopped agreeing last time.
                _want_compress = self._compress_this(_precompressed)
                if _precompressed and _want_compress:
                    log.warning(
                        "uploader: re-encoding %s at %d kbps even though the "
                        "capture engine handed it over ready to send — the "
                        "link has pushed the encode below the %d kbps "
                        "ceiling, so this clip goes up second-generation. "
                        "It returns to first-generation once %d clean sends "
                        "walk the ceiling back up.",
                        clip_path.name, self._kbps_now, self.compress_kbps,
                        KBPS_RECOVER_AFTER,
                    )
            except queue.Empty:
                self._sending = False
                self._maybe_sweep_spool()
                continue
            self._sending = True
            # HEAD-OF-LINE. Five attempts x a 180s timeout is 15 minutes
            # per clip. With eight queued that is over two hours, and the
            # 3 MB clips that WOULD have made it die behind a 40 MB one
            # that never will. When clips are waiting, try once and spool.
            # TIMEOUT IS PATIENCE, and how much we can afford depends on
            # what is waiting. This link alternates between ~1300 kbps and
            # nothing at all: a 6.3 MB clip needed only 289 kbps sustained
            # and still died, because every one of its five attempts sat
            # in a dead window for the full 180s. A longer attempt would
            # simply have been in progress when the link came back.
            #
            # But patience costs the queue. So: a fresh clip with a clear
            # run ahead of it gets a short attempt and is spooled if it
            # misses — nothing is lost, the spool will retry it. The
            # patient attempt happens on the spool sweep below, where the
            # worker is idle and a ten-minute wait costs nothing.
            #
            # A BACKLOG MAKES EVERY FRESH CLIP LAST IN LINE, so sending
            # one here is a queue-jump the spool will not honour anyway:
            # the sweep is strictly oldest-first, so whatever this
            # attempt banks is banked on a clip that then waits behind
            # every clip already parked.
            #
            # And it banks something. Observed on the tee: nine clips,
            # each 10-25% uploaded, each stalled over an hour, none
            # finished. The backoff gate below already covered a link
            # that had FAILED — but a link that is merely slow keeps
            # progressing, and _note_result deliberately holds the quiet
            # window at backoff_base for exactly that case. So the gate
            # kept opening, every new swing spent the link painting a
            # sliver onto itself, and the one clip at the head of the
            # queue never got a clear run.
            #
            # Joining the back of the spool costs this clip nothing: it
            # is a rename into the same directory, the sweep runs right
            # after this loop, and the order clips arrive in is now the
            # order they go up in.
            _quiet, _backlog = self._park_fresh()
            if _quiet > 0 or _backlog:
                # THE POINT OF THE BACKOFF. Attempting here is what kept
                # the link permanently busy; spool it and stay off the
                # wire. Compress first, so the retry has nothing left to
                # do but send — unless the clip IS already what we mean
                # to send. This path is how a stream-copied clip got
                # re-encoded to 720p despite precompressed=True: the
                # flag guarded _send, and a clip spooled during a
                # capture never reaches _send.
                if _want_compress:
                    compress_for_upload(
                        clip_path, target_kbps=self._kbps_now,
                        scale_height=(int(self.scale_height)
                                      if self.scale_height else None),
                        force_input_fps=real_fps,
                    )
                if _quiet > 0:
                    log.info(
                        "uploader: %s — spooling %s without an attempt so the "
                        "link stays idle (%.0fs)",
                        ("a capture is running" if self._capture_active
                         else "settling after a capture"
                         if self._settling() > 0 else "backing off"),
                        clip_path.name, _quiet,
                    )
                else:
                    log.info(
                        "uploader: %d clip(s) already waiting — %s joins the "
                        "back of the spool without an attempt, so the link "
                        "finishes the oldest one instead of starting a tenth",
                        _backlog, clip_path.name,
                    )
                self._spool(session_id, clip_path, ts, tries=0,
                            compressed=_want_compress, gaps=_gaps)
                try:
                    clip_path.unlink(missing_ok=True)
                except Exception:
                    pass
                self._q.task_done()
                continue
            _depth = self._q.qsize()
            _tries = 1 if _depth >= 2 else (2 if _depth else 3)
            _to = self.fresh_timeout if _depth else self.idle_timeout
            if _depth:
                log.info("uploader: %d clip(s) behind this one — %d attempt(s) "
                         "of %ds then spool, so they are not blocked",
                         _depth, _tries, _to)
            _t_send = time.time()
            try:
                ok = self._send(session_id, clip_path, ts, real_fps,
                                gaps=_gaps,
                                compress=_want_compress,
                                retries=_tries, timeout=_to)
            finally:
                # Cleared the moment the wire is free, not on the next
                # idle poll: the curfew asks this to decide whether it
                # may power the rig off, and half a second of "still
                # sending" when nothing is would be half a second in
                # which that answer is wrong.
                self._sending = False
            # An orphaned clip says nothing about the link, so it must
            # not widen the backoff or feed the bitrate adaptation.
            if not self._last_orphaned:
                self._note_result(ok, time.time() - _t_send,
                                  progressed_bytes=self._last_progress)
            # Spooling an orphan would park a clip nothing can ever accept.
            if not ok and not self._last_orphaned:
                self._spool(session_id, clip_path, ts, tries=_tries,
                            compressed=_want_compress, gaps=_gaps)
            try:
                clip_path.unlink(missing_ok=True)
            except Exception:
                pass
            self._q.task_done()
            # The backlog gets a turn after EVERY fresh clip, not only
            # when the queue happens to run empty.
            self._maybe_sweep_spool()

    def _maybe_sweep_spool(self) -> None:
        """Give the spool a turn, whether or not fresh clips are waiting.

        This lived only in the queue-empty branch, and a tee with a loose
        ROI records continuously — so the queue was never empty and the
        spool NEVER drained. 18 clips sat there while the count refused
        to move, and the reason was that the sweep could not get a turn.
        The backlog is finished swings; it cannot be starved by the next
        one.
        """
        if (time.time() < self._next_spool_sweep
                or self._in_backoff() > 0
                or self._settling() > 0):
            return
        self._prune_spool()
        # DRAIN, DON'T TRICKLE. One clip per 60s was sized for a link
        # that seemed to need minutes per clip; it does 6.3 MB in 9.5s.
        # Keep going while it works, stop the moment it does not — and
        # take a smaller share when fresh clips are waiting, so neither
        # the backlog nor the live stream starves the other.
        _budget = SPOOL_DRAIN_MAX if self._q.empty() else SPOOL_DRAIN_BUSY
        _n = 0
        while (not self._stop.is_set()
               and self._in_backoff() <= 0
               and self._settling() <= 0
               and _n < _budget):
            if not self._retry_one_spooled():
                break
            _n += 1
        if _n:
            log.info("uploader: drained %d spooled clip(s) this pass "
                     "(%d fresh waiting)", _n, self._q.qsize())
        # Straight back round while a backlog is moving; the slow cadence
        # is for an empty, quiet spool.
        self._next_spool_sweep = time.time() + (5.0 if _n else 60.0)

    def _retry_one_spooled(self) -> bool:
        """Send one spooled clip. True only if it actually went up."""
        nxt = self._next_spooled()
        if not nxt:
            return False
        path, meta = nxt
        tries = int(meta.get("tries") or 0)
        # SHRINK RATHER THAN GIVE UP. The tee's view (golfer, trees, rain)
        # sits at its full bitrate, so a 35s clip is 6.5 MB; the green's
        # static view undershoots to about 1 MB and sails through on the
        # same link in the same minute. Size is what separates them, so
        # when a clip has failed repeatedly, take the size away.
        _kbps = int(meta.get("kbps") or self._kbps_now or 0)
        if (tries >= self._shrink_after() and _kbps > SHRINK_FLOOR_KBPS
                and path.exists()):
            _new = max(SHRINK_FLOOR_KBPS, _kbps // 2)
            _was = path.stat().st_size / (1024 * 1024)
            _had_tries = tries
            if compress_for_upload(path, target_kbps=_new):
                meta["kbps"] = _new
                meta["tries"] = 0        # a different clip; a fresh budget
                tries = 0
                try:
                    path.with_suffix(".json").write_text(json.dumps(meta))
                except Exception:  # noqa: BLE001
                    pass
                log.warning(
                    "uploader: %s failed %d times at %d kbps (%.1f MB) — "
                    "re-encoded at %d kbps (%.1f MB). Lower quality beats a "
                    "clip that never arrives.",
                    path.name, _had_tries, _kbps, _was, _new,
                    path.stat().st_size / (1024 * 1024),
                )
        log.info("uploader: retrying spooled %s (%d previous attempt(s))",
                 path.name, tries)
        # Nothing is waiting on this — the queue is empty, which is why
        # we are here. So give it the long, patient attempt that a fresh
        # clip cannot afford.
        _t_send = time.time()
        ok = self._send(
            meta.get("session_id") or path.stem, path,
            meta.get("recording_started_at"), None,
            gaps=meta.get("gaps"),
            compress=not meta.get("compressed"), retries=1,
            timeout=self.patient_timeout,
        )
        if not self._last_orphaned:
            self._note_result(ok, time.time() - _t_send,
                              progressed_bytes=self._last_progress)
        if ok:
            path.unlink(missing_ok=True)
            path.with_suffix(".json").unlink(missing_ok=True)
            log.info("uploader: spooled %s finally went up", path.name)
            return True
        if self._last_orphaned:
            # Its event was deleted. The bytes may even all be on the
            # server already — there is just nothing to attach them to,
            # and no future attempt changes that. Let it go rather than
            # spend the link on it for the next 24 hours.
            path.unlink(missing_ok=True)
            path.with_suffix(".json").unlink(missing_ok=True)
            log.warning(
                "uploader: dropped %s — its event no longer exists, so no "
                "amount of retrying can deliver it", path.name,
            )
            return False
        # DO NOT ROTATE. Touching the file to move on to the next clip
        # assumed failures were clip-specific. They are not: every clip is
        # ~6 MB and the link is taking none of them, so rotating just
        # tries the same impossible thing on thirty different files — and
        # no single clip ever reaches the 3 tries that trigger the shrink.
        # Staying on the oldest until it goes up (or shrinks small enough
        # to) is what actually makes progress.
        #
        # An attempt that banked bytes does not count as a try, though.
        # `tries` exists to trigger the shrink, and shrinking re-encodes
        # the clip — which changes its size and so throws away everything
        # the server is holding. A clip inching up 51% -> 86% -> 100%
        # across three sweeps would otherwise re-encode itself back to
        # zero on the very sweep that was about to finish it.
        if self._last_progress > 0:
            # Not a failed try: `tries` triggers the re-encode, and
            # re-encoding changes the byte count, which throws away the
            # progress this pass just banked. Count it separately.
            _passes = int(meta.get("passes") or 0) + 1
            meta["passes"] = _passes
            try:
                path.with_suffix(".json").write_text(json.dumps(meta))
            except Exception:  # noqa: BLE001
                pass
            log.info(
                "uploader: %s banked %.1f MB this pass (%d pass(es) so far) "
                "— not counting it as a failed try, it is getting there",
                path.name, self._last_progress / (1024 * 1024), _passes,
            )
            # ...but a clip that needs SIX passes is evidence the encode
            # is too big for this link, progress or no progress. Lower the
            # bitrate for FUTURE clips and leave this one alone: shrinking
            # it now would discard exactly the bytes it has been earning.
            if (_passes >= SHRINK_AFTER_PASSES
                    and self._kbps_now > SHRINK_FLOOR_KBPS):
                _new = max(SHRINK_FLOOR_KBPS, self._kbps_now // 2)
                log.warning(
                    "uploader: %s has taken %d passes and is still going — "
                    "dropping the encode %d -> %d kbps so the NEXT clips are "
                    "small enough to get through. This one is left as it is; "
                    "re-encoding would throw away what it has banked.",
                    path.name, _passes, self._kbps_now, _new,
                )
                self._kbps_now = _new
                self._save_kbps()
            return False
        try:
            meta["tries"] = tries + 1
            path.with_suffix(".json").write_text(json.dumps(meta))
        except Exception:  # noqa: BLE001
            pass
        return False

    def stop(self, drain_timeout: float = 0.0) -> None:
        """Signal shutdown, then SPOOL whatever is still queued.

        The queue lives in memory. A restart used to drop it on the
        floor: the tee's last shutdown logged "6 clip(s) queued" and
        those six files were left in work_dir with nothing referencing
        them ever again. Six swings, gone to a service restart, on the
        same day the spool was added specifically so a failure could not
        cost footage. Draining to the spool makes the restart survivable.
        """
        if drain_timeout > 0:
            deadline = time.time() + drain_timeout
            while not self._q.empty() and time.time() < deadline:
                time.sleep(0.2)
        self._stop.set()
        n = 0
        while True:
            try:
                (session_id, clip_path, ts, _fps,
                 _pre, _gaps) = self._q.get_nowait()
            except queue.Empty:
                break
            if self._spool(session_id, clip_path, ts, tries=0,
                           compressed=not _pre, gaps=_gaps):
                n += 1
            try:
                clip_path.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        if n:
            log.info("uploader: spooled %d clip(s) that were still queued at "
                     "shutdown — they will go up on the next start", n)


class ClipWriter:
    """MP4 encoder running on its OWN thread behind a deep queue.

    Why this exists: the record loop used to encode every frame inline
    while ALSO running the person detector. When it couldn't drain the
    ring buffer at capture rate — thermally throttled Pi, upload
    contention, a 1080p50 stream — the buffer (only `buffer_seconds`
    deep) wrapped and frames were DESTROYED before they were ever
    written. That is what a multi-second "stall" in a clip actually
    was: not the camera failing to deliver, but our pipeline failing
    to keep up. With the encode behind a queue, a hitch costs RAM for
    a moment instead of costing footage permanently.

    Also owns gap filling: any real capture gap is filled by holding
    the previous frame, so playback time tracks wall-clock time.
    """

    def __init__(self, path, fps, size, max_fill_sec=20.0,
                 queue_bytes=900_000_000):
        self.fps = max(1.0, float(fps))
        self._period = 1.0 / self.fps
        self._max_fill = int(max_fill_sec * self.fps)
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        self._writer = cv2.VideoWriter(str(path), fourcc, self.fps, size)
        self.ok = self._writer.isOpened()
        # Queue depth from a MEMORY budget, not a frame count: 1080p
        # BGR is ~6 MB/frame, so a naive "N seconds" queue would try to
        # hold tens of GB. ~900 MB ≈ 3 s at 1080p50 — ample shock
        # absorption without crowding the ring buffer out of RAM.
        _fb = max(1, int(size[0]) * int(size[1]) * 3)
        self._q = queue.Queue(maxsize=max(30, int(queue_bytes / _fb)))
        # Above this backlog the encoder is losing the race — stop
        # spending encode cycles on cosmetic gap fills (see _run).
        self._backlog_limit = max(5, int(self._q.maxsize * 0.25))
        self.n_written = 0
        self.n_filled = 0
        self.n_gaps = 0
        self.worst_gap = 0.0
        self.n_dropped = 0
        self.n_fills_skipped = 0
        self._prev_ts = None
        self._prev_frame = None
        self._thread = None
        if self.ok:
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="clip-writer",
            )
            self._thread.start()

    def submit(self, ts, frame) -> None:
        """Hand a frame to the encoder. Never blocks the caller."""
        try:
            self._q.put_nowait((ts, frame))
        except queue.Full:
            # Encoder is hopelessly behind (should not happen now that
            # it has its own thread). Skip rather than stall the drain
            # loop; gap filling covers the hole and the count is logged.
            self.n_dropped += 1

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            ts, frame = item
            if self._prev_frame is not None and self._prev_ts is not None:
                gap = ts - self._prev_ts
                if gap > 1.8 * self._period:
                    self.n_gaps += 1
                    self.worst_gap = max(self.worst_gap, gap)
                    n_fill = min(
                        int(round(gap / self._period)) - 1, self._max_fill,
                    )
                    # BACK-PRESSURE: a gap fill costs a full encode, so
                    # when the encoder is already behind, filling steals
                    # the very capacity that would have saved the next
                    # REAL frame — drops make gaps, gaps make fills,
                    # fills make drops. When the queue is backing up,
                    # skip the fill and spend the cycles on real
                    # footage. Timing drifts slightly for that stretch;
                    # real frames are worth more than perfect duration.
                    if self._q.qsize() > self._backlog_limit:
                        self.n_fills_skipped += max(0, n_fill)
                        n_fill = 0
                    for _ in range(max(0, n_fill)):
                        self._writer.write(self._prev_frame)
                        self.n_written += 1
                        self.n_filled += 1
            self._writer.write(frame)
            self.n_written += 1
            self._prev_ts, self._prev_frame = ts, frame

    def close(self, timeout: float = 180.0) -> None:
        """Flush the queue, stop the thread, release the file."""
        if self._thread is not None:
            self._q.put(None)
            self._thread.join(timeout=timeout)
            self._thread = None
        if self.ok:
            self._writer.release()


# ---------------------------------------------------------------------
# Frame ring buffer
# ---------------------------------------------------------------------

# ── has this Pi browned out? ─────────────────────────────────────────
# THE FIRST QUESTION IN THE TRIAGE RUNBOOK, and until now it needed an
# SSH session to answer — on a link that, for the camera you most want
# to ask it about, will not hold one. The battery telemetry that WOULD
# have answered it from the app needs an INA226 on the 12V feed, and a
# rig without that chip reports nothing at all, which is
# indistinguishable from a rig that is fine.
#
# `vcgencmd` is on every Pi and needs no hardware. Bit 0 is
# under-voltage right now; bit 16 is under-voltage at some point since
# boot — and bit 16 alone is the interesting one, because it is the
# brownout that already happened and left no other trace.
_THROTTLED_BITS = {
    0: "under-voltage now",
    1: "arm frequency capped now",
    2: "throttled now",
    3: "soft temperature limit now",
    16: "under-voltage since boot",
    17: "arm frequency capped since boot",
    18: "throttled since boot",
    19: "soft temperature limit since boot",
}


def read_soc_temp(timeout: float = 3.0) -> Optional[float]:
    """SoC temperature in °C from `vcgencmd measure_temp`. None off a Pi.

    THE NUMBER THAT SEPARATES THE TWO DAYTIME THEORIES. The tee is slow
    by day and fine by evening, in three different locations, while the
    green beside it is fine throughout — so it is something about that
    rig rather than the place or the tower. Two candidates fit: it
    saturates its own uplink (its view carries ~6.5 MB a clip against
    the green's ~1 MB, and golfers play in the day), or it throttles,
    because it runs the detector, the copy ring and the live stream in
    a sealed box in the sun while the green mostly waits.

    `throttled` already tells us whether a limit was HIT. Temperature
    tells us how close it is the rest of the time, which is what makes
    a trend readable before it becomes a fault — and the two together,
    beside the clips-owed count, say which theory is right without
    anyone opening an SSH session at noon.
    """
    try:
        out = subprocess.run(
            ["vcgencmd", "measure_temp"],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception:  # noqa: BLE001 - not a Pi, or no vcgencmd
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", out.stdout or "")
    return float(m.group()) if m else None


def read_throttled(timeout: float = 3.0) -> dict | None:
    """What `vcgencmd get_throttled` says, decoded, plus the SoC
    temperature. None off a Pi.

    Best-effort and cheap — two tiny binaries, once a heartbeat. A board
    without vcgencmd (a dev box, a container) returns None and the
    heartbeat goes without it, exactly as the battery reader does.

    The temperature rides along here rather than in its own field
    because it answers the same question — is this Pi in trouble — and
    the card draws both in one pill.
    """
    try:
        out = subprocess.run(
            ["vcgencmd", "get_throttled"],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception:  # noqa: BLE001 - not a Pi, or no vcgencmd
        return None
    text_out = (out.stdout or "").strip()
    if "=" not in text_out:
        return None
    raw = text_out.split("=", 1)[1].strip()
    try:
        value = int(raw, 16)
    except ValueError:
        return None
    return {
        "raw": raw,
        "value": value,
        "flags": [name for bit, name in sorted(_THROTTLED_BITS.items())
                  if value & (1 << bit)],
        "under_voltage_now": bool(value & 1),
        "under_voltage_ever": bool(value & (1 << 16)),
        "temp_c": read_soc_temp(timeout=timeout),
    }


# ── what the uplink can see, without an SSH session ──────────────────
# EVERY BRANCH OF THE TRIAGE RUNBOOK SAID "SSH IN", and on the camera
# you most want to ask about, SSH is the first thing to die: the uplink
# alternates between ~125 KB/s and nothing, and ssh is a held TCP
# connection. So the questions that decide whether a bad link is weak
# signal, a data cap, or hardware were exactly the ones that could not
# be asked.
#
# THE MODEM HANGS OFF THE PI'S USB BUS, so reading it never touches the
# cellular link. That is the whole trick: this works precisely when the
# uplink is too starved to carry anything else, and it rides home on a
# heartbeat that was already being sent.
#
# NOTHING HERE IS LOAD-BEARING. Every reader returns None rather than
# raise, a rig with no modem reports nothing at all, and the heartbeat
# goes without — exactly as the battery and vcgencmd readers do.

# The gateway the modem answers on. NETGEAR's LM/LB series default to
# this; _modem_gateway() prefers whatever the routing table actually
# says and falls back here.
DEFAULT_MODEM_GATEWAY = "192.168.5.1"

# How long a modem reading stays good. The heartbeat is ~60s and this
# costs an HTTP round trip to a device that can be wedged, so it is
# fetched on its own slower cadence and served from cache in between.
MODEM_TTL_SECONDS = 300.0

# What we pull out of whatever the modem serves. The LM1200's JSON
# shape is NOT confirmed on our unit -- the runbook says to confirm
# rather than assume -- so these are matched as substrings against leaf
# key names anywhere in the document instead of being read from fixed
# paths. A firmware that nests them differently still reports.
_MODEM_WANTED = {
    "rsrp": ("rsrp",),
    "rsrq": ("rsrq",),
    "sinr": ("sinr", "snr"),
    "rssi": ("rssi",),
    "bars": ("bars", "signalstrength"),
    "band": ("band",),
    "carrier": ("carrier", "registernetworkdisplay", "operator"),
    # NO UNIT IN THE NAME. The firmware may report bytes, MB, or a
    # cycle total, and claiming one we have not confirmed would put a
    # wrong number on the card with full confidence. The card prints it
    # as the modem gave it.
    "usage": ("datatransferred", "dataused", "billingcycle", "usage"),
}

_modem_cache: dict = {"at": 0.0, "value": None}
_modem_lock = threading.Lock()


def _modem_gateway(timeout: float = 3.0) -> Optional[str]:
    """The address the modem answers on, from the routing table.

    The modem IS the default gateway on these rigs, so `ip route` names
    it. Matching the interface as well keeps a rig that is on Ethernet
    or Wi-Fi for a bench test from being asked about its cellular
    signal and reporting someone's office router.
    """
    try:
        out = subprocess.run(
            ["ip", "route"], capture_output=True, text=True, timeout=timeout,
        )
    except Exception:  # noqa: BLE001 - no iproute2, not Linux
        return None
    for line in (out.stdout or "").splitlines():
        parts = line.split()
        if not parts or parts[0] != "default" or "via" not in parts:
            continue
        gw = parts[parts.index("via") + 1]
        dev = parts[parts.index("dev") + 1] if "dev" in parts else ""
        if re.match(r"^(usb|wwan|enx|eth1)", dev):
            return gw
    return None


def _scavenge(node, out: dict, depth: int = 0, budget: list = None) -> None:
    """Walk a JSON document picking up any leaf whose key we recognise.

    Bounded on purpose: a modem page is small, but this parses output
    from a device we do not control, and an unbounded walk over a
    hostile or merely strange document is a way to hang a heartbeat.
    """
    if budget is None:
        budget = [4000]
    if depth > 8 or budget[0] <= 0:
        return
    budget[0] -= 1
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, (dict, list)):
                _scavenge(v, out, depth + 1, budget)
                continue
            flat = str(k).lower().replace("_", "")
            for field, needles in _MODEM_WANTED.items():
                if field in out:
                    continue
                if any(n in flat for n in needles):
                    out[field] = v
    elif isinstance(node, list):
        for v in node[:200]:
            _scavenge(v, out, depth + 1, budget)


def read_modem(gateway: Optional[str] = None, timeout: float = 4.0,
               ttl: float = MODEM_TTL_SECONDS) -> Optional[dict]:
    """Signal and data usage straight off the USB modem. None if absent.

    Returns a shape whenever a gateway was found, INCLUDING when the
    modem would not answer or answered with something unreadable --
    "there is a modem here and it will not talk" is an answer, and a
    card that cannot tell it from "no modem fitted" sends you to site
    to find out. `ok` says which you have.
    """
    now = time.time()
    with _modem_lock:
        fresh = now - _modem_cache["at"] < ttl
        if _modem_cache["value"] is not None and fresh:
            return _modem_cache["value"]

    gw = gateway or _modem_gateway() or DEFAULT_MODEM_GATEWAY
    result: dict = {"gateway": gw, "ok": False, "at": now}
    try:
        resp = requests.get(
            f"http://{gw}/api/model.json", timeout=timeout,
        )
        if resp.status_code == 200:
            try:
                _scavenge(resp.json(), result)
                result["ok"] = any(k in result for k in _MODEM_WANTED)
                if not result["ok"]:
                    result["error"] = "no known signal fields in model.json"
            except ValueError:
                result["error"] = "model.json was not JSON"
        else:
            result["error"] = f"model.json returned {resp.status_code}"
    except Exception as exc:  # noqa: BLE001 - no modem, wedged, no route
        result["error"] = f"{type(exc).__name__}: {exc}"[:120]

    # A GATEWAY WE ONLY GUESSED AND COULD NOT REACH IS NOT A MODEM.
    # Reporting one would put a permanent "modem unreachable" on every
    # rig that has no cellular modem at all, which is noise, not news.
    if not result["ok"] and gateway is None and _modem_gateway() is None:
        value = None
    else:
        value = result
    with _modem_lock:
        _modem_cache["at"], _modem_cache["value"] = now, value
    return value


def read_usb_resets(timeout: float = 4.0) -> Optional[dict]:
    """How often the USB bus has re-enumerated since boot, plus uptime.

    THE ONE CHECK THAT SPLITS A BANDWIDTH PROBLEM FROM A HARDWARE ONE,
    per the runbook: a count that stays at zero across an upload means
    the modem never re-enumerated and the link is merely full -- stop,
    swap nothing. A count that climbs each upload means the modem is
    really resetting, and the power chain is next.

    Needs `dmesg` readable by this user. Where the kernel restricts it
    (dmesg_restrict=1) this returns None and the card simply does not
    show the row, rather than reporting a misleading zero.
    """
    out: dict = {}
    try:
        with open("/proc/uptime", "r") as fh:
            out["uptime_seconds"] = float(fh.read().split()[0])
    except Exception:  # noqa: BLE001 - not Linux
        pass
    try:
        res = subprocess.run(
            ["dmesg"], capture_output=True, text=True, timeout=timeout,
        )
        if res.returncode != 0:
            return out or None
        text = res.stdout or ""
    except Exception:  # noqa: BLE001 - no dmesg, or not permitted
        return out or None
    resets = len(re.findall(r"usb .*(?:reset|disconnect)", text, re.I))
    out["usb_resets"] = resets
    return out or None


def link_info_fields() -> dict:
    """The uplink's own account of itself, as heartbeat form fields.

    ONE FIELD, TWO READERS, because they answer one question between
    them: is this link weak, capped, or broken? Signal and data usage
    come off the modem; the USB reset count and uptime come off the
    kernel. Splitting them across two columns would mean two card rows
    that have to be read together anyway.

    tee.py and green.py both call this rather than assembling it
    themselves, so the two rigs cannot drift into reporting different
    shapes -- which is how the heartbeat has gone wrong before.
    """
    link: dict = {}
    if (m := read_modem()):
        link.update(m)
    if (u := read_usb_resets()):
        link.update(u)
    return {"link_info": json.dumps(link)[:900]} if link else {}


def agent_build_id() -> str:
    """A short digest of the agent's own source, for the heartbeat.

    THE VERSION STRING NEVER CHANGED. It was a literal — "tee-0.1.0" —
    so the Cameras card reported the same thing before and after every
    update, and "did the new code land on this Pi?" had no answer short
    of reading journalctl on the device. Worse, "are the tee and the
    green running the same code?" had none at all.

    A hash of the installed agent/*.py answers both. It changes whenever
    the code does, with nothing to remember to bump, and two Pis in sync
    print the same seven characters because they hash the same files —
    tee.py and green.py are installed on both.

    Best-effort: a digest nobody can compute is not worth failing a
    startup over.
    """
    try:
        import hashlib
        import pathlib

        h = hashlib.sha256()
        for f in sorted(pathlib.Path(__file__).resolve().parent.glob("*.py")):
            h.update(f.name.encode())
            h.update(f.read_bytes())
        return h.hexdigest()[:7]
    except Exception:  # noqa: BLE001
        return "unknown"


class DeliveryMeter:
    """How many frames a second this camera is ACTUALLY handing over.

    Measured on a rolling window off the capture thread, so it is a
    current answer rather than one that only exists after a recording.
    It is the number the config's `fps` claims and never verifies: on an
    RTSP camera the agent cannot ask for a rate, so the config is a
    belief about what the camera was set to in its own UI, and this is
    the fact to check it against.
    """

    def __init__(self, window_sec: float = 5.0):
        self.window = max(1.0, float(window_sec))
        self._n = 0
        self._t0 = None
        self._fps = None
        self._at = None

    def tick(self) -> None:
        now = time.time()
        if self._t0 is None:
            self._t0 = now
            return
        self._n += 1
        span = now - self._t0
        if span >= self.window:
            self._fps = self._n / span
            self._at = now
            self._n = 0
            self._t0 = now

    def read(self):
        """(fps, measured_at) or (None, None) before the first window."""
        return self._fps, self._at


def stream_info_fields(runner) -> dict:
    """Heartbeat fields describing what this camera is really sending.

    Cheap — everything here is already in memory — so it rides along on
    every heartbeat rather than being asked for. The camera's own
    profile (a SUNAPI call) is NOT cheap and is merged in only when an
    operator asks for it; it stays attached afterwards.
    """
    fps, at = (runner._delivery.read()
               if getattr(runner, "_delivery", None) else (None, None))
    size = getattr(runner, "_open_size", None)
    out = {
        # What OpenCV reported when it opened the stream.
        "open_w": size[0] if size else None,
        "open_h": size[1] if size else None,
        "open_fps": getattr(runner, "_open_fps", None),
        # What the config believes. NOT what clips get stamped at —
        # that is measured per recording now, and reported beside it.
        "config_fps": float(getattr(runner, "fps", 0) or 0) or None,
        # What the LAST clip was really stamped at: the camera's own
        # cadence, measured off the pre-roll. None until this agent has
        # recorded something since it started.
        "stamped_fps": (lambda v: round(float(v), 2) if v else None)(
            getattr(runner, "_last_write_fps", None)),
        # What is actually arriving, now.
        "delivered_fps": round(fps, 2) if fps else None,
        "delivered_at": at,
        "profile": getattr(runner, "_stream_profile", None),
        # WHAT THE CLIP IS REDUCED TO ON THE WAY OUT, which is not the
        # same question as what the camera is sending and was invisible
        # until it cost an afternoon. A tee set to 1920x1080 reported
        # 1920x1080 here, on the card, and in the camera's own web UI --
        # and delivered 1280x720 clips, because upload_scale_height was
        # still 720 from when the link was the thing being optimised.
        # Every number on the page agreed with every other one and all
        # of them were about the wrong half of the pipeline.
        "upload_scale_height": (
            int(v) if (v := getattr(runner, "upload_scale_height", None))
            else None),
        "upload_bitrate_kbps": (
            int(v) if (v := getattr(runner, "upload_bitrate_kbps", None))
            else None),
    }
    # THE LADDER'S CURRENT RUNG, which was invisible from anywhere but
    # the Pi's own journal -- and it is the first thing to suspect when
    # "uploads were fine and then went slow". The ceiling above is what
    # config asked for; this is what the link has actually forced, and
    # one bad patch holds it down for KBPS_RECOVER_AFTER clean sends
    # afterwards. So the slowdown outlives its cause, and the card used
    # to show only the number that had not changed.
    #
    # It cost us a diagnosis on 15 Oct: uploads stalled, every field on
    # this card looked healthy, and the one number that would have said
    # why existed solely inside the spool's sidecar JSON files.
    _up = getattr(runner, "uploader", None)
    if _up is not None:
        # getattr throughout: the heartbeat's first beat fires when the
        # thread starts, which on the tee is BEFORE self.uploader is
        # assigned. A card field is not worth an exception on startup.
        out["upload_kbps_now"] = int(getattr(_up, "_kbps_now", 0) or 0) or None
        out["upload_spooled"] = int(
            getattr(_up, "_spooled_count", lambda: 0)() or 0)
    # WHICH ENGINE IS ACTUALLY RUNNING, and how its ring is doing. Two
    # capture paths now exist and the only honest way to know which one
    # a rig is on is to have the rig say so -- a config file read from
    # a laptop is a belief about a Pi that may not have restarted since
    # it was edited.
    _copy = getattr(runner, "_copy", None)
    out["engine"] = "copy" if _copy is not None else "decode"
    if _copy is not None:
        try:
            out["ring"] = _copy.status()
        except Exception:  # noqa: BLE001
            out["ring"] = {"healthy": False, "why": "status failed"}
    if not any(v is not None for v in out.values()):
        return {}
    return {"stream_info": json.dumps(out)[:4000]}


# ── is this clip's header lying about how long it is? ────────────────

# Below this the file is honest enough to leave alone: a frame or two of
# rounding is not worth a re-encode decision, and the measurement itself
# has noise in it.
RECLOCK_TOLERANCE = 0.05
# Under this many seconds the span is too short to divide by.
RECLOCK_MIN_SPAN = 2.0


# ── what rate to stamp a clip at ──────────────────────────────────────
# WRITE AT THE RATE THE CAMERA IS ACTUALLY DELIVERING. Everything that
# makes a clip smooth hangs off this one number:
#
#   * ClipWriter's gap test fires at 1.8x the frame period, so a clock
#     set too fast makes ordinary network jitter look like a gap and
#     inserts a duplicate frame to "fill" it. At 50 fps the threshold is
#     36 ms against a camera delivering every 33 ms — 2.6 ms of slack,
#     which an RTSP stream exceeds constantly. The clip fills up with
#     duplicates at irregular intervals, which is exactly what stutter
#     is.
#   * What the filler does not catch, reclock_fps corrects on upload by
#     averaging the shortfall across the whole clip — which fixes the
#     duration and smears any real stall over footage that was fine.
#
# Both are repairs for a clock that was wrong to begin with.
#
# THE BOUNDS ARE ABSOLUTE, NOT A BAND AROUND THE CONFIG. They used to be
# "within +/-40% of nominal", which on an IP camera anchors the honest
# measurement to a number the config itself calls a belief: a tee camera
# configured for 50 and delivering 29.9 had its correct measurement
# rejected for being 0.1 fps under the 30.0 floor, and every clip it
# recorded was stamped 50. A measurement is worth distrusting when it is
# absurd — the first capture after boot can span a 150 s warmup and read
# as 1 fps — not when it disagrees with a guess.
MIN_BELIEVABLE_FPS = 4.0
MAX_BELIEVABLE_FPS = 120.0
# Below this many frames the median is not a cadence, it is a coin toss.
MIN_FPS_SAMPLE = 5
# How far measured may sit from the configured rate before it is worth
# a line in the log. Not an error — the measurement still wins — but a
# config that disagrees with the camera by this much is one to fix,
# because every OTHER thing sized from it (ring buffer, gap counters)
# is sized wrong too.
FPS_CONFIG_DRIFT = 0.15


def measured_fps(snapshot) -> float | None:
    """The camera's true cadence, from the pre-roll's own timestamps.

    THE MEDIAN INTERVAL, not the mean: one stall inside the pre-roll
    drags the mean down and would stamp the whole clip slow, while the
    median is what the camera does when it is working.

    None when there is not enough to go on, or when the answer is
    absurd on its face.
    """
    if not snapshot or len(snapshot) < MIN_FPS_SAMPLE:
        return None
    gaps = sorted(
        snapshot[i][0] - snapshot[i - 1][0] for i in range(1, len(snapshot))
    )
    median = gaps[len(gaps) // 2]
    if median <= 1e-4:
        return None
    fps = 1.0 / median
    if not (MIN_BELIEVABLE_FPS <= fps <= MAX_BELIEVABLE_FPS):
        return None
    return fps


def write_fps_for(snapshot, nominal: float,
                  delivered: float | None = None) -> tuple[float, float | None, str]:
    """(rate to stamp the clip at, what was measured, why).

    Shared by both runners so a tee and the green it is spliced with
    cannot end up on different rules. The green's config has always
    matched its camera, so this changes nothing there in practice — but
    it stops that being luck.

    TWO SOURCES, BECAUSE THE FIRST ONE CAN FAIL QUIETLY. The pre-roll
    median is specific to the frames in this clip, which is what you
    want — but it is a median of INTERVALS, and an RTSP stream does not
    arrive on a metronome. OpenCV hands over whatever its buffer holds,
    so frames can come in pairs microseconds apart and then nothing for
    60 ms. Average that and you get the truth; take the median interval
    and you can get an absurd rate that this rejects, falling back to
    the configured one — which is the very number the measurement exists
    to escape.

    `delivered` is the DeliveryMeter's rolling count-over-span, the same
    figure the Cameras card shows. It is immune to burstiness in a way a
    median is not, and it is the better answer whenever the first one
    has nothing to say.
    """
    measured = measured_fps(snapshot)
    source = "measured"
    if measured is None and delivered:
        d = float(delivered)
        if MIN_BELIEVABLE_FPS <= d <= MAX_BELIEVABLE_FPS:
            measured = d
            source = "delivery meter"
    if measured is None:
        return (float(nominal), None,
                "no usable measurement — using the configured rate")
    if nominal > 0 and abs(measured - nominal) / nominal > FPS_CONFIG_DRIFT:
        return (measured, measured,
                f"camera delivers {measured:.1f} fps ({source}) but the "
                f"config says {nominal:.1f} — using the camera's rate, and "
                f"the config is worth correcting")
    return (measured, measured, source)


def reclock_fps(n_written: int, real_span: float, stamped_fps: float):
    """The rate this clip should have been stamped at, or None.

    A clip is written at a fixed `stamped_fps` and the gap filler holds
    the previous frame through real gaps, so playback time normally
    equals wall-clock time and there is nothing to fix. Two things break
    that and both end the same way — a file with FEWER frames than its
    own header claims the duration needs, which plays fast and jumpy:

      * the filler's back-pressure skips fills while the encoder is
        behind (it counts them as n_fills_skipped and says in its own
        comment that timing drifts for that stretch), and
      * a camera delivering steadily BELOW the nominal rate never trips
        the filler at all — its 1.8x-period gap test does not fire at,
        say, 30 fps delivered against a 50 fps clock, because 33 ms is
        under the 36 ms threshold.

    THIS IS NOT THE AVERAGE RE-TIMING BOTH RUNNERS REFUSE. That one
    re-clocked every clip to its mean rate, so one stall inside an
    otherwise healthy recording played the healthy parts slow. This asks
    a narrower question: does the number of frames in the file, over the
    wall-clock span they cover, match what the header says? When gap
    filling did its job the answer is yes and this returns None, whatever
    the camera did mid-clip. It only speaks up when the file is
    genuinely short.

    It is still an average over the clip, so a short file caused by one
    long stall gets its missing time spread across the whole clip rather
    than left where it happened. That is the accepted trade: a clip
    whose duration matches the wall clock — and matches the paired
    camera it will be spliced with — beats one that runs fast.
    """
    if n_written < 2 or real_span < RECLOCK_MIN_SPAN or stamped_fps <= 0:
        return None
    # The duration a player will give this file is n / stamped_fps.
    # We want that to be real_span, so this is the rate that makes it so.
    want = n_written / real_span
    if abs(want - stamped_fps) <= RECLOCK_TOLERANCE * stamped_fps:
        return None
    if not 1.0 <= want <= 120.0:
        return None
    return want


class FrameBuffer:
    """Thread-safe circular buffer of (timestamp, frame) tuples. Sized
    by `seconds * fps` so the operator can configure the pre-roll
    length in real time and have the buffer length match exactly.
    Frames are stored as numpy arrays — the buffer doesn't copy on
    push, so callers should pass already-cloned frames if they plan
    to keep mutating the original."""

    def __init__(self, seconds: float, fps: float):
        self.max_frames = max(1, int(round(seconds * fps)) + 1)
        self.lock = threading.Lock()
        self.frames = deque(maxlen=self.max_frames)

    def push(self, ts: float, frame) -> None:
        with self.lock:
            self.frames.append((ts, frame))

    def snapshot(self) -> list:
        """Return a shallow copy of the buffer's current contents.
        Callers can iterate freely; the underlying deque continues
        to mutate in the capture thread."""
        with self.lock:
            return list(self.frames)

    def latest_ts(self) -> Optional[float]:
        with self.lock:
            return self.frames[-1][0] if self.frames else None

    def clear(self) -> None:
        with self.lock:
            self.frames.clear()


# ---------------------------------------------------------------------
# Camera open helper
# ---------------------------------------------------------------------

# ── driving an IP camera's motorised lens ─────────────────────────────
# Discovered against an XNV-6080R by reading its own attributes.cgi and
# probing: the camera reports ZoomAdjust, FocusAdjust, SimpleFocus and
# ResetFocus as True, and Absolute/Query as False -- so zoom and focus
# are RELATIVE NUDGES and the current position cannot be read back. Any
# caller has to steer by the live picture, not by a number.
#
# Everything lives under one submenu, which is not obvious: zoom is not
# under ptz.cgi (that 404s on this model, RealPTZ=False) but alongside
# focus in image.cgi.
# A run longer than this is clipped. The backend plans moves that are a
# handful of steps; a thousand means something upstream is wrong, and a
# capture agent should not spend a quarter of an hour in SUNAPI calls
# finding that out.
_LENS_MAX_REPEAT = 60

_LENS_PARAM = {
    "zoom":         lambda a: ("Zoom", str(int(a))),
    "focus":        lambda a: ("Focus", str(max(-1, min(1, int(a) or 1)))),
    "simple_focus": lambda a: ("Mode", "SimpleFocus"),
    "reset_focus":  lambda a: ("Mode", "Reset"),
}


# ---- how far this Pi's clock can be trusted ---------------------------

# HOW OFTEN TO RE-MEASURE. The clock does not move fast; the link does.
# Fifteen minutes is often enough to catch a drift that matters and rare
# enough that it costs nothing, and the cached answer is reused for
# every clip in between.
# How much audio may legitimately appear AFTER the stop was stamped:
# whatever ffmpeg flushes out of its buffers on the way down. With
# -flush_packets that is a packet or two -- 64ms at 16 kHz -- so 1.5s
# is twenty times the real figure and still an order of magnitude
# under the eight-second buffering artefact this exists to catch. Set
# it looser and the check stops catching the thing it is for.
_FLUSH_ALLOWANCE_SEC = 1.5

_CLOCK_TTL_SEC = 900.0
_CLOCK_SERVERS = ("time.cloudflare.com", "pool.ntp.org")
_NTP_EPOCH_DELTA = 2208988800  # 1900 -> 1970
_clock_cache: dict = {"at": 0.0, "offset": None, "error": None}


def clock_offset(timeout: float = 5.0, force: bool = False):
    """(offset_sec, error_sec) for this Pi's clock, or (None, None).

    WHY THE AGENT MEASURES THIS AT ALL. The backend aligns a dual-camera
    cut from `green_recording_started_at - tee_recording_started_at`,
    which is only as good as the two Pis agreeing about what time it is.
    Measured 26 Oct, within a quarter of an hour of each other:

        tee    offset -0.018s   round trip  205 ms
        green  offset +0.668s   round trip 1518 ms

    0.69s of skew lands directly in the hang time and shifts the cut by
    the same amount -- and D3_LANDING_LEAD_SEC is 0.75s, so that is very
    nearly the whole lead. On upload 826 the same mechanism was worth
    2.07s and put the ball in the air for 8.4s against the 6.6s the
    green camera's own frames show.

    THE ERROR BAR IS THE POINT, not the offset. SNTP infers the offset
    by assuming the path is symmetric, and on a congested cellular link
    it is not: the worst case is half the round trip, so green's
    reading above is +0.668 +/- 0.76s -- a number whose own uncertainty
    is larger than the thing it is measuring. Shipping the offset alone
    would invite exactly the false confidence this exists to prevent,
    so the round trip travels with it and the backend decides how much
    to believe.

    Never raises and never blocks for long: a rig with no uplink must
    still record, and a clip without this is simply one the backend
    treats the old way.
    """
    import struct

    now = time.monotonic()
    if not force and _clock_cache["offset"] is not None:
        if now - _clock_cache["at"] < _CLOCK_TTL_SEC:
            return _clock_cache["offset"], _clock_cache["error"]

    for host in _CLOCK_SERVERS:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(timeout)
            t1 = time.time()
            sock.sendto(b"\x1b" + 47 * b"\0", (host, 123))
            data, _ = sock.recvfrom(1024)
            t4 = time.time()
            if len(data) < 48:
                continue
            u = struct.unpack("!12I", data[:48])
            t2 = u[8] + u[9] / 2 ** 32 - _NTP_EPOCH_DELTA
            t3 = u[10] + u[11] / 2 ** 32 - _NTP_EPOCH_DELTA
            offset = ((t2 - t1) + (t3 - t4)) / 2.0
            # Round trip minus the server's own processing time, halved:
            # the largest the offset can be wrong by if the path is
            # entirely one-sided.
            error = max(0.0, ((t4 - t1) - (t3 - t2)) / 2.0)
            _clock_cache.update({"at": now, "offset": offset, "error": error})
            log.info("clock: offset %+.3fs +/- %.3fs against %s",
                     offset, error, host)
            return offset, error
        except Exception as exc:  # noqa: BLE001
            log.debug("clock: %s did not answer (%s)", host, exc)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:  # noqa: BLE001
                    pass
    # A STALE READING BEATS NO READING, because the failure mode that
    # produced it -- a link too poor to carry an NTP exchange -- is
    # exactly the one that makes the clock worth doubting. Keep serving
    # the last answer rather than silently falling back to "we have no
    # idea", which the backend cannot tell apart from "fine".
    if _clock_cache["offset"] is not None:
        log.info("clock: no server answered; reusing the last reading "
                 "(%+.3fs +/- %.3fs, %.0fs old)",
                 _clock_cache["offset"], _clock_cache["error"],
                 now - _clock_cache["at"])
        return _clock_cache["offset"], _clock_cache["error"]
    log.info("clock: could not measure the offset; the backend will fall "
             "back to trusting the wall clocks")
    return None, None


def _sunapi(cam_cfg: dict, submenu: str, action: str,
            params: dict | None = None, timeout: float = 8.0,
            cgi: str = "image.cgi"):
    """One SUNAPI call against the RTSP camera this agent is watching.

    Returns (ok, body) — body is the camera's raw text, which is either
    a bare "OK", an "NG" block with a numbered code, or, for a view, a
    run of Key=Value lines.

    Host and credentials come out of the configured rtsp:// URL rather
    than from separate settings: there is exactly one camera here, its
    address is already written down, and a second copy of the password
    is a second thing to get out of step.
    """
    from urllib.parse import urlencode, urlsplit

    device = str(cam_cfg.get("device", ""))
    if not device.startswith(("rtsp://", "rtsps://")):
        return False, "this camera is not an RTSP camera"
    device = device.replace(
        "{password}", os.environ.get("GOLFREELZ_CAM_PASSWORD", ""),
    )
    u = urlsplit(device)
    if not u.hostname:
        return False, "no host in the configured stream URL"

    try:
        import requests
        from requests.auth import HTTPDigestAuth
    except Exception as exc:  # noqa: BLE001
        return False, f"requests unavailable: {exc}"

    query = {"msubmenu": submenu, "action": action}
    query.update(params or {})
    url = f"http://{u.hostname}/stw-cgi/{cgi}?{urlencode(query)}"
    try:
        r = requests.get(
            url, timeout=timeout,
            auth=HTTPDigestAuth(u.username or "admin", u.password or ""),
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"{exc}"
    body = (r.text or "").strip()
    ok = r.status_code == 200 and not body.upper().startswith("NG")
    return ok, body


def lens_control(cam_cfg: dict, op: str, amount: int = 0,
                 timeout: float = 8.0, repeat: int = 1) -> int:
    """Apply a lens nudge `repeat` times. Returns how many took.

    REPEATED RATHER THAN SCALED, because the lens accepts three
    magnitudes and nothing between them: a move of 320 is three coarse
    steps and two fine ones, not one step of 320 (which comes back "NG
    Error Code: 604 Invalid Input Value(s)" and moves nothing). The
    backend plans the run and sends it as one command; the loop is here
    so the run costs one poll instead of one poll per step.

    It stops at the first refusal. A lens that has just said no to a
    step is either at its stop or not listening, and neither gets better
    by asking twenty more times.
    """
    build = _LENS_PARAM.get((op or "").lower())
    if build is None:
        log.warning("lens: unknown op %r", op)
        return 0
    param, value = build(amount)
    times = max(1, min(_LENS_MAX_REPEAT, int(repeat or 1)))
    done = 0
    for _ in range(times):
        ok, body = _sunapi(
            cam_cfg, "focus", "control", {param: value}, timeout=timeout,
        )
        # The camera answers a bare "OK", or an "NG" block with a
        # numbered code. 604 means the value was out of range -- worth
        # logging as itself rather than as a generic failure, because it
        # is the one an operator can act on by nudging less.
        if not ok:
            log.warning("lens: %s %s=%s -> %s (%d of %d applied)",
                        op, param, value,
                        body.replace("\n", " ")[:120], done, times)
            return done
        done += 1
    log.info("lens: %s %s=%s x%d -> ok", op, param, value, done)
    return done


# ── asking the lens where it is (it will probably not say) ────────────
# THE ANSWER IS EXPECTED TO BE "NO". This camera's attributes.cgi
# declares Absolute and Query False, which is the camera saying it has
# no notion of an absolute position to report -- which is why the
# backend counts the nudges it sends instead.
#
# Asked anyway, for two reasons. A declaration is not a read: firmware
# has grown endpoints before, and a model that does report a position
# should not have its answer ignored because a note in this file says it
# cannot. And when the answer is no, "the camera was asked on <date> and
# said nothing" is a better thing for an operator to see on the card
# than silence, because it closes the question rather than leaving it
# looking unimplemented.
_ZOOM_POSITION_KEYS = ("ZoomPosition", "Zoom", "ZoomRatio", "ZoomStep",
                       "ZoomLevel", "ZoomMagnification")
_FOCUS_POSITION_KEYS = ("FocusPosition", "Focus", "FocusStep", "FocusLevel")


def lens_view(cam_cfg: dict, timeout: float = 8.0) -> dict:
    """Whatever the camera will say about where its lens is sitting.

    Zoom and focus live under image.cgi's focus submenu on this model --
    not under ptz.cgi, which 404s here (RealPTZ=False). A value that
    comes back is the camera's own and beats any count we are keeping;
    nothing coming back is itself the answer, and is recorded as one.
    """
    ok, body = _sunapi(cam_cfg, "focus", "view", timeout=timeout)
    if not ok:
        return {"ok": False, "error": body.replace("\n", " ")[:200],
                "source": "image.cgi?msubmenu=focus"}
    view = _parse_sunapi_view(body)
    zoom_key = _first_present(view, _ZOOM_POSITION_KEYS)
    focus_key = _first_present(view, _FOCUS_POSITION_KEYS)
    values = {}
    if zoom_key:
        values["zoom"] = view[zoom_key]
    if focus_key:
        values["focus"] = view[focus_key]
    return {
        "ok": True,
        "source": "image.cgi?msubmenu=focus",
        "keys": {k: v for k, v in
                 (("zoom", zoom_key), ("focus", focus_key)) if v},
        "values": values,
        # Everything it listed. A position under a name nobody has
        # guessed yet is still visible to whoever is reading the card.
        "raw": view,
    }


# ── exposure ──────────────────────────────────────────────────────────
# WHY THIS IS WORTH A CONTROL. A struck ball crosses this frame at
# ~1100 px/s and is about 4 px across. At 1/60 it smears over ~18 px, so
# each pixel along the smear sees it for a fifth of the exposure and its
# contrast against the sky arrives divided by five. The band detector
# thresholds a frame-to-frame difference at 8 grey levels: against blue
# sky a smeared ball still clears it, against pale overcast it does not,
# and the ascent chain never forms. Auto-exposure picks the long shutter
# on exactly the dull days where the margin is already thin.
#
# On a USB camera the agent sets this itself through V4L2. On the Hanwha
# it cannot -- open_camera returns early for an RTSP device because the
# sensor belongs to the camera, not to this process -- so until now the
# only way to change it was the camera's own web UI, from the course LAN.
#
# NAMES ARE DISCOVERED, NOT ASSUMED. Which keys exist under the camera
# submenu varies by model and firmware, and a set to a key this firmware
# does not have returns "NG" while a set to the WRONG key of a pair
# (capping the fast end instead of the slow end) quietly does the
# opposite of what was asked. So every change reads the camera first,
# applies only to keys that are actually there, and reads back after --
# and what the admin card shows is the read-back, never what we hoped we
# sent.
_SHUTTER_MODE_KEYS = ("ShutterMode", "ShutterControl", "Shutter")
# The exact exposure, when the camera exposes a single fixed value.
_SHUTTER_VALUE_KEYS = ("ShutterSpeed", "ShutterValue", "Exposure")
# The SLOWEST exposure auto-exposure may choose. This is the one that
# matters here: it leaves the camera free to expose for the light while
# forbidding the long smear.
_SHUTTER_SLOW_LIMIT_KEYS = ("MaxShutterSpeed", "MaximumShutterSpeed",
                            "SlowShutterLimit", "MaxExposure")
_WDR_KEYS = ("WDR", "WideDynamicRange", "SSDR")


def handle_camera_command(runner, op: str, amount: int = 0,
                          params: dict | None = None,
                          repeat: int = 1) -> None:
    """Apply one operator command to the camera a role runner watches.

    Shared by the tee and the green because the command channel is the
    same for both and a lens is a lens. The runner only has to own a
    `cam_cfg`; a `_hb` heartbeat thread is used when it exists.

    Best-effort throughout: a camera that refuses a step is a message
    for the operator watching the live view, not a reason to disturb a
    capture agent that is otherwise working.

    Exposure differs from a nudge in the one way that matters: the
    camera can be ASKED what it currently has. So the answer is stashed
    on the runner for the next heartbeat and the admin card shows the
    camera's own words rather than the command we sent.
    """
    try:
        if op == "stream_profile_view":
            runner._stream_profile = stream_profile_view(runner.cam_cfg)
            hb = getattr(runner, "_hb", None)
            if hb is not None:
                hb.report_soon()
            return
        if op in ("exposure_set", "exposure_view"):
            if op == "exposure_view":
                result = exposure_view(runner.cam_cfg)
            else:
                p = params or {}
                _wdr = p.get("wdr")
                result = exposure_set(
                    runner.cam_cfg,
                    mode=str(p.get("mode") or "auto"),
                    speed=(str(p["speed"]) if p.get("speed") else None),
                    wdr=(None if _wdr in (None, "")
                         else str(_wdr).lower() in ("1", "true", "on", "yes")),
                )
            runner._camera_settings = result
            # Don't make the operator wait out a whole heartbeat interval
            # to learn whether it took.
            hb = getattr(runner, "_hb", None)
            if hb is not None:
                hb.report_soon()
            return
        lens_control(runner.cam_cfg, op, amount, repeat=repeat)
        # ASK WHERE IT ENDED UP. The expected answer on this model is
        # nothing -- it declares no absolute position, which is why the
        # backend counts the steps it sends -- but a declaration is not
        # a read, and the one moment the question is worth a round trip
        # is just after the lens moved. If a camera ever does answer,
        # the card prefers its word over the count without anybody
        # having to notice that it started doing so.
        runner._lens_info = lens_view(runner.cam_cfg)
        hb = getattr(runner, "_hb", None)
        if hb is not None:
            hb.report_soon()
    except Exception as exc:  # noqa: BLE001
        log.warning("camera command %s failed: %s", op, exc)


def drain_camera_settings(runner) -> dict:
    """The pending exposure read-back as heartbeat fields, and clear it.

    Sent once rather than on every heartbeat: it is the answer to a
    question an operator asked, not a running measurement, and
    re-sending it would keep refreshing a timestamp that ought to go
    stale while nobody is asking.
    """
    out = {}
    result = getattr(runner, "_camera_settings", None)
    if result is not None:
        runner._camera_settings = None
        out["camera_settings"] = json.dumps(result)[:4000]
    lens = getattr(runner, "_lens_info", None)
    if lens is not None:
        runner._lens_info = None
        out["lens_info"] = json.dumps(lens)[:4000]
    return out


def _parse_sunapi_view(body: str) -> dict:
    """The Key=Value lines a view returns, as a dict.

    Values can themselves contain '=' (rare), so split once only. Lines
    without '=' are headers or blanks and are dropped.
    """
    out: dict[str, str] = {}
    for line in (body or "").splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _first_present(view: dict, candidates) -> str | None:
    """The first candidate key this camera actually reports.

    Matched case-insensitively and ignoring any profile prefix the
    firmware adds (e.g. "Camera.0.ShutterMode"), because the name we
    have to send back is the one the camera printed.
    """
    lowered = {k.lower(): k for k in view}
    for cand in candidates:
        c = cand.lower()
        if c in lowered:
            return lowered[c]
        for have_l, have in lowered.items():
            if have_l.rsplit(".", 1)[-1] == c:
                return have
    return None


def exposure_view(cam_cfg: dict, timeout: float = 8.0) -> dict:
    """What the camera says its exposure settings are, right now."""
    ok, body = _sunapi(cam_cfg, "camera", "view", timeout=timeout)
    if not ok:
        return {"ok": False, "error": body.replace("\n", " ")[:200]}
    view = _parse_sunapi_view(body)
    picked = {
        "mode_key": _first_present(view, _SHUTTER_MODE_KEYS),
        "value_key": _first_present(view, _SHUTTER_VALUE_KEYS),
        "slow_limit_key": _first_present(view, _SHUTTER_SLOW_LIMIT_KEYS),
        "wdr_key": _first_present(view, _WDR_KEYS),
    }
    reported = {
        name: view.get(key)
        for name, key in picked.items() if key
    }
    return {
        "ok": True,
        "keys": {k: v for k, v in picked.items() if v},
        "values": reported,
        # Everything the camera listed, so a setting we have no name for
        # yet is still visible to whoever is looking at the card.
        "raw": view,
    }


# WHICH CGI HOLDS THE STREAM PROFILES IS A GUESS, so it is a LIST of
# guesses and the first one that answers wins. SUNAPI's media submenus
# are less uniform across firmware than image.cgi's, and a wrong name
# returns NG rather than anything useful — so ask, do not assume, and
# report what came back either way.
_PROFILE_PROBES = (
    ("media.cgi", "videoprofile"),
    ("media.cgi", "videoprofilepolicy"),
    ("media.cgi", "streamprofile"),
    ("video.cgi", "videoprofile"),
)
# The keys worth pulling to the front of the card, by what they mean.
_PROFILE_FIELDS = {
    "resolution": ("Resolution", "VideoResolution", "Size"),
    "fps": ("FrameRate", "MaxFPS", "FrameRateLimit", "Framerate"),
    "codec": ("EncodingType", "CodecType", "Codec"),
    "bitrate": ("Bitrate", "TargetBitrate", "BitrateLimit"),
    "profile": ("Profile", "ProfileName", "Name"),
}


def stream_profile_view(cam_cfg: dict, timeout: float = 8.0) -> dict:
    """What the camera says its video stream is: size, rate, codec.

    This is the camera's CLAIM, which is exactly why it is worth
    showing: the agent never asks an RTSP camera for a frame rate (it
    cannot — open_camera returns before the v4l2 tuning because the
    sensor belongs to the camera), so the rate in our config is only a
    belief about this. Seeing the two side by side is the whole point.
    """
    tried = []
    for cgi, submenu in _PROFILE_PROBES:
        ok, body = _sunapi(cam_cfg, submenu, "view", timeout=timeout, cgi=cgi)
        tried.append(f"{cgi}?msubmenu={submenu}")
        if not ok:
            continue
        view = _parse_sunapi_view(body)
        if not view:
            continue
        picked = {}
        for name, candidates in _PROFILE_FIELDS.items():
            key = _first_present(view, candidates)
            if key:
                picked[name] = view[key]
        return {
            "ok": True,
            "source": f"{cgi}?msubmenu={submenu}",
            "values": picked,
            # The whole dump: a firmware that names things differently
            # is still readable by whoever is looking at the card, and
            # that is how the right key gets added above.
            "raw": view,
        }
    return {
        "ok": False,
        "error": "no video-profile submenu answered on this camera",
        "tried": tried,
    }


def exposure_set(cam_cfg: dict, mode: str, speed: str | None = None,
                 wdr: bool | None = None, timeout: float = 8.0) -> dict:
    """Set the shutter, by whichever key this camera actually has.

    `mode` is "auto" or "manual"; `speed` is a shutter string in the
    camera's own vocabulary ("1/500"). Returns the read-back, so the
    caller reports what the camera now says rather than what it asked
    for.
    """
    before = exposure_view(cam_cfg, timeout=timeout)
    if not before.get("ok"):
        return before
    keys = before["keys"]
    params: dict[str, str] = {}

    mode = (mode or "auto").strip().lower()
    note = None
    # MANUAL WITHOUT A VALUE KEY IS A TRAP. Pinning the mode on a
    # firmware that exposes no fixed-shutter key leaves the camera in
    # manual at whatever exposure it happened to hold, which is the one
    # outcome worse than not touching it. Fall back to auto with a cap:
    # that is what the operator meant anyway -- do not smear.
    if mode == "manual" and not keys.get("value_key"):
        mode = "auto"
        note = ("this camera exposes no fixed-shutter key, so the limit "
                "was applied to auto exposure instead of pinning it")

    if keys.get("mode_key"):
        params[keys["mode_key"]] = "Manual" if mode == "manual" else "Auto"

    if speed:
        if mode == "manual":
            params[keys["value_key"]] = speed
        elif keys.get("slow_limit_key"):
            # Auto exposure, but it may not expose for longer than this.
            params[keys["slow_limit_key"]] = speed
        elif keys.get("value_key"):
            params[keys["value_key"]] = speed

    if wdr is not None and keys.get("wdr_key"):
        params[keys["wdr_key"]] = "On" if wdr else "Off"

    if not params:
        return {
            "ok": False,
            "error": "this camera reports no shutter key we recognise",
            "raw": before.get("raw"),
        }

    ok, body = _sunapi(cam_cfg, "camera", "set", params, timeout=timeout)
    log.info("exposure: set %s -> %s", params,
             "ok" if ok else body.replace("\n", " ")[:120])
    after = exposure_view(cam_cfg, timeout=timeout)
    after["sent"] = params
    if note:
        after["note"] = note
    if not ok:
        after["ok"] = False
        after["error"] = body.replace("\n", " ")[:200]
    return after


class CameraUnavailable(RuntimeError):
    """The camera could not be opened. Transient by assumption.

    A SEPARATE TYPE BECAUSE THE CALLER'S ANSWER IS DIFFERENT. Any other
    failure in run() is a bug and should take the process down so
    systemd restarts it clean. This one usually means a cable is out,
    the camera lost power, or it is still booting -- none of which a
    restart fixes, and restarting made it worse: the agent died before
    reaching the heartbeat that carries the real firmware string, the
    uploader and the uplink telemetry, so a rig with an unplugged
    camera went dark on the card while systemd span 1062 times in
    twelve hours. Every diagnostic you would want was in the half of
    startup that never ran.
    """


def camera_free_telemetry() -> dict:
    """Heartbeat fields that need no camera, for the waiting loop.

    Deliberately the same readers the running agent uses, so a rig
    waiting on a cable reports its power, its temperature and its
    uplink exactly as one that is working. That is the whole point:
    the moment you most want to see a rig is when it is not running.
    """
    out: dict = {}
    try:
        if (t := read_throttled()):
            out["throttled"] = json.dumps(t)[:500]
    except Exception:  # noqa: BLE001 - telemetry must never be fatal
        pass
    try:
        out.update(link_info_fields())
    except Exception:  # noqa: BLE001
        pass
    return out


def open_camera(cam_cfg: dict):
    """Open the configured camera with OpenCV. `device: "auto"` tries
    /dev/video0..3 and returns the first that opens; otherwise uses
    the supplied device string (path on Linux, index on Windows /
    macOS, or a v4l2 device path)."""
    import cv2

    device = cam_cfg.get("device", "auto")

    # ── AN RTSP CAMERA IS JUST ANOTHER DEVICE STRING ────────────────
    # An IP camera hands over frames the same way a ribbon cable does,
    # so everything downstream -- the detector, the pre-roll buffer,
    # the trigger, the recorder -- is unchanged. Only the opening is
    # different, and it returns early because the v4l2 tuning below
    # (resolution, fps, shutter) describes a sensor this process does
    # not own. The camera's own web UI sets those on a Hanwha.
    if isinstance(device, str) and device.startswith(("rtsp://", "rtsps://")):
        # TCP, NOT UDP. A dropped datagram over cellular arrives as a
        # torn frame, and a torn frame is a false negative in the
        # detector rather than an obvious failure. Set before the
        # capture is constructed; OpenCV reads it at open time.
        os.environ.setdefault(
            "OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp",
        )
        url = device.replace(
            "{password}", os.environ.get("GOLFREELZ_CAM_PASSWORD", ""),
        )
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        if not cap.isOpened():
            raise CameraUnavailable(
                "could not open the RTSP stream — check the host, the "
                "path, and that GOLFREELZ_CAM_PASSWORD is set"
            )
        # A DEEP BUFFER IS LATENCY, NOT SAFETY. Frames queued inside
        # OpenCV are frames the detector sees late, and a trigger that
        # fires two seconds after the golfer addressed the ball has
        # already missed the backswing the pre-roll exists to catch.
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:  # noqa: BLE001
            pass
        aw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        ah = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        af = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        # The password is in the URL, so log the host and never the URL.
        _safe = url.split("@")[-1] if "@" in url else url
        log.info("camera open: rtsp %s — %dx%d@%.1f", _safe, aw, ah, af)
        return cap

    cap = None
    if device == "auto":
        for idx in range(4):
            candidate = cv2.VideoCapture(idx)
            if candidate.isOpened():
                log.info("opened camera at index %d", idx)
                cap = candidate
                break
            candidate.release()
    else:
        try:
            cap = cv2.VideoCapture(int(device))
        except (TypeError, ValueError):
            cap = cv2.VideoCapture(str(device))
    if cap is None or not cap.isOpened():
        raise CameraUnavailable(f"could not open camera device={device!r}")

    width = int(cam_cfg.get("width", 1920))
    height = int(cam_cfg.get("height", 1080))
    fps = int(cam_cfg.get("fps", 30))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, fps)
    actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    actual_fps = float(cap.get(cv2.CAP_PROP_FPS) or fps)
    log.info(
        "camera open: requested %dx%d@%d, got %dx%d@%.1f",
        width, height, fps, actual_w, actual_h, actual_fps,
    )

    # SHUTTER SPEED, when the operator has pinned one.
    #
    # WHY IT MATTERS MORE THAN IT LOOKS. Auto-exposure on an overcast
    # day picks a long shutter, and a struck ball crosses ~1100px/s in
    # this frame -- so at 1/60s it smears over ~18px while the ball
    # itself is about 4. Every pixel along that smear sees the ball for
    # only a fifth of the exposure, so the ball's contrast against the
    # sky arrives divided by five. The band detector thresholds a
    # frame-to-frame difference at 8 grey levels; against blue sky the
    # ball clears that even smeared, against a pale overcast sky it
    # does not, and the chain never forms. Shortening the shutter
    # concentrates the same photons into fewer pixels: at 1/500s the
    # smear is ~2px and the contrast comes back almost whole.
    #
    # The cost is gain. Three stops of shutter is eight times the gain
    # and roughly 2.8x the noise, so this buys about 1.6x in true
    # signal-to-noise -- but against a FIXED 8-level threshold it is
    # the contrast that decides, and that goes up 4-5x. Below about
    # 1/1000 there is nothing left to win: the smear is already
    # shorter than the ball, and only the noise keeps climbing.
    #
    # UNSET = AUTO, exactly as before. This is opt-in per camera, and
    # what the driver actually accepted is read back and logged rather
    # than assumed -- through libcamerify's V4L2 shim a control can be
    # silently ignored, and a shutter you believe you set but did not
    # is worse than one you never touched.
    _shutter_us = cam_cfg.get("shutter_us")
    if _shutter_us:
        try:
            _us = int(_shutter_us)
            # V4L2 exposure_time_absolute is in 100µs units; OpenCV
            # passes the value straight through to it.
            cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)  # 1 = manual
            cap.set(cv2.CAP_PROP_EXPOSURE, _us / 100.0)
            _gain = cam_cfg.get("gain")
            if _gain:
                cap.set(cv2.CAP_PROP_GAIN, float(_gain))
            _got = float(cap.get(cv2.CAP_PROP_EXPOSURE) or 0.0) * 100.0
            if _got > 0:
                log.info(
                    "camera shutter: asked for %dµs (1/%d s), driver "
                    "reports %.0fµs (1/%d s)",
                    _us, round(1e6 / _us), _got, round(1e6 / max(1.0, _got)),
                )
            else:
                log.warning(
                    "camera shutter: asked for %dµs but the driver "
                    "reports nothing back — this camera may not accept "
                    "manual exposure through the V4L2 shim. Check with: "
                    "libcamerify v4l2-ctl -d /dev/video0 --list-ctrls",
                    _us,
                )
        except (TypeError, ValueError) as exc:
            log.warning("camera shutter: shutter_us=%r unusable (%s) — "
                        "leaving auto-exposure alone", _shutter_us, exc)

    # Warm up the sensor before handing the camera to the capture loop.
    # The IMX477 (and most libcamera pipelines) deliver several all-black
    # frames right after open while auto-exposure / auto-white-balance
    # converge — measured ~6 black frames (~0.6s) on the Pi 5 / HQ cam.
    # If those leak through they (a) seed the motion detector's background
    # model with black, so the first real frame reads as a full-frame
    # "lighting shift" and detection is suppressed, and (b) become the
    # first thing the live view shows. Drain frames until the picture
    # actually comes up (non-trivial mean brightness) or a short timeout
    # elapses, so everything downstream only ever sees lit frames.
    warmup_timeout = float(cam_cfg.get("warmup_seconds", 3.0))
    warmup_deadline = time.time() + warmup_timeout
    discarded = 0
    while time.time() < warmup_deadline:
        ok, frame = cap.read()
        if ok and frame is not None and float(frame.mean()) > 5.0:
            break
        discarded += 1
        time.sleep(0.03)
    log.info("camera warmup: discarded %d black frame(s)", discarded)

    return cap


# ---------------------------------------------------------------------
# Audio capture (parallel arecord -> WAV -> ffmpeg mux into MP4)
# ---------------------------------------------------------------------

def _detect_audio_device() -> Optional[str]:
    """Auto-pick an ALSA capture device for the GoPro / USB-mic.

    Reads /proc/asound/cards and returns a plughw:CARD=Name string for
    the first card whose name looks like a real capture interface. Pi
    built-in HDMI cards (vc4hdmi*) and other output-only devices are
    excluded — they open as 'capture' but produce empty WAVs.

    Returns None when no plausible input is attached; callers should
    fall back to silent video rather than picking the wrong device.
    """
    try:
        with open("/proc/asound/cards") as f:
            text = f.read()
    except OSError:
        return None
    # Cards we know are output-only on a Raspberry Pi — never pick
    # these even as a last resort.
    excluded_prefixes = ("vc4hdmi", "headphones", "snd_rpi_")
    preferred = ("hero", "gopro", "uvc", "usb", "mic", "lavalier")
    candidates: list[str] = []
    # Each card is two lines; first line looks like:
    #   " 1 [HERO13Black    ]: USB-Audio - HERO13 Black"
    for m in re.finditer(r"^\s*\d+\s*\[([^\]]+?)\s*\]\s*:.*$", text, re.M):
        name = m.group(1).strip()
        if not name:
            continue
        if any(name.lower().startswith(p) for p in excluded_prefixes):
            continue
        candidates.append(name)
    if not candidates:
        return None
    for name in candidates:
        if any(p in name.lower() for p in preferred):
            return f"plughw:CARD={name}"
    return f"plughw:CARD={candidates[0]}"


class AudioRecorder:
    """Capture audio to a WAV file via `arecord` for the duration of a
    single recording. Designed to bracket the cv2.VideoWriter session
    in tee.py / green.py: start() at writer open, stop() right before
    writer.release(), then mux_audio_into_video() to fold the audio
    into the existing MP4.

    Best-effort: if `arecord` isn't installed, the audio device can't
    be opened, or ffmpeg muxing fails, all methods log a warning and
    return None so the video upload still goes through (just silent).
    """

    def __init__(
        self,
        work_dir: Path,
        device: Optional[str] = None,
        sample_rate: int = 44100,
        channels: int = 1,
        enabled: bool = True,
    ):
        self.work_dir = Path(work_dir)
        self.device = device  # ALSA name, e.g. "plughw:CARD=HERO13Black"
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.enabled = bool(enabled)
        self._proc: Optional[subprocess.Popen] = None
        self._wav_path: Optional[Path] = None
        # How long after start() the first sample actually landed. An
        # ALSA device opens instantly, so this is zero here -- it exists
        # so callers can add it to the mux delay without caring which
        # recorder they were handed.
        self.lead_seconds = 0.0

    def start(self, session_id: str) -> Optional[Path]:
        if not self.enabled:
            return None
        # Resolve device if not specified — do this each start so a Pi
        # that gets the GoPro re-plugged mid-session picks the new card.
        device = self.device or _detect_audio_device()
        if not device:
            log.debug("audio: no ALSA capture device found; skipping")
            return None

        wav_path = self.work_dir / f"{session_id}.wav"
        cmd = [
            "arecord",
            "-q",                       # quiet
            "-D", device,
            "-f", "S16_LE",
            "-c", str(self.channels),
            "-r", str(self.sample_rate),
            "-t", "wav",
            str(wav_path),
        ]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError:
            log.warning(
                "audio: arecord not installed — run "
                "`sudo apt install alsa-utils` to enable audio capture",
            )
            return None
        except Exception as exc:
            log.warning("audio: failed to launch arecord: %s", exc)
            return None
        self._wav_path = wav_path
        log.info("audio: capturing via %s -> %s", device, wav_path.name)
        return wav_path

    def stop(self) -> Optional[Path]:
        proc = self._proc
        wav = self._wav_path
        self._proc = None
        if proc is None:
            return None
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        except Exception as exc:
            log.warning("audio: arecord stop failed: %s", exc)
            return None
        if wav is None or not wav.exists() or wav.stat().st_size < 1024:
            log.warning(
                "audio: WAV missing or too small after stop "
                "(%s) — uploading video without audio",
                wav.name if wav else "?",
            )
            return None
        return wav


def mux_audio_into_video(
    video_path: Path, audio_path: Path, audio_delay_seconds: float = 0.0,
) -> bool:
    """Re-encode audio with AAC and stream-copy the existing video into
    a new MP4, replacing the original on success. Returns True on
    success, False on any failure (caller can carry on uploading the
    original silent file).

    `audio_delay_seconds` pads the audio with leading silence so it
    lines up with the right moment in the video. The clip begins with a
    silent pre-roll (buffered frames captured before recording — and
    thus before `arecord` started), so without this the audio plays
    ~pre-roll-length seconds ahead of the picture.

    `-shortest` matches the end of the shorter stream so a slightly-
    longer audio recording doesn't pad the video with black frames.
    """
    if not (video_path.exists() and audio_path.exists()):
        return False
    tmp_out = video_path.with_suffix(".muxed.mp4")
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel", "error",
        "-i", str(video_path),
        "-i", str(audio_path),
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "128k",
    ]
    # Pad the audio with leading silence so it aligns with the trigger
    # moment instead of the start of the silent pre-roll. adelay pads
    # all channels; requires the audio re-encode above (it does).
    delay_ms = int(round(max(0.0, audio_delay_seconds) * 1000))
    if delay_ms > 0:
        cmd += ["-af", f"adelay={delay_ms}:all=1"]
    cmd += [
        "-movflags", "+faststart",
        "-shortest",
        str(tmp_out),
    ]
    try:
        result = subprocess.run(
            cmd, check=False, capture_output=True, text=True, timeout=60,
        )
    except FileNotFoundError:
        log.warning("audio: ffmpeg not installed — leaving clip silent")
        return False
    except subprocess.TimeoutExpired:
        log.warning("audio: ffmpeg mux timed out — leaving clip silent")
        try:
            tmp_out.unlink(missing_ok=True)
        except Exception:
            pass
        return False
    if result.returncode != 0 or not tmp_out.exists():
        log.warning(
            "audio: ffmpeg mux failed (rc=%s): %s",
            result.returncode, (result.stderr or "")[:200],
        )
        try:
            tmp_out.unlink(missing_ok=True)
        except Exception:
            pass
        return False
    try:
        tmp_out.replace(video_path)
    except OSError as exc:
        log.warning("audio: replacing muxed file failed: %s", exc)
        return False
    try:
        audio_path.unlink(missing_ok=True)
    except Exception:
        pass
    return True


# How close to the clip's own bitrate a re-encode target may come
# before the pass stops being worth taking. At 0.9 a re-encode has to
# promise at least a tenth off; below that the CPU time and the
# generation loss buy nothing.
COMPRESS_MIN_SAVING = 0.9


def source_kbps(video_path: Path, timeout: float = 10.0) -> Optional[int]:
    """The clip's own overall bitrate in kbps, or None if unreadable.

    None means "could not tell", NOT "zero" — and every caller has to
    treat it as permission to carry on. A missing or broken ffprobe
    must never be the reason a clip stays too big to send.
    """
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error",
             "-show_entries", "format=bit_rate",
             "-of", "default=noprint_wrappers=1:nokey=1",
             str(video_path)],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except Exception:  # noqa: BLE001 - no ffprobe, timeout, anything
        return None
    if res.returncode != 0:
        return None
    for line in (res.stdout or "").splitlines():
        try:
            bps = int(line.strip())
        except ValueError:
            continue              # "N/A" for a container with no figure
        if bps > 0:
            return bps // 1000
    return None


def compress_for_upload(
    video_path: Path,
    target_kbps: int = 2500,
    scale_height: Optional[int] = None,
    timeout: int = 240,
    force_input_fps: Optional[float] = None,
) -> bool:
    """Re-encode an MP4 to H.264 at a controlled bitrate to shrink it
    before upload. The raw mp4v clips the agent writes are tens to >100
    MB; on a metered/cellular link those are slow to send (they trip the
    upload write-timeout and lean on retries) and burn through an IoT SIM
    data plan fast. A 2.5 Mbps H.264 re-encode cuts a ~100 MB clip to
    ~10 MB with quality that's plenty for a cosmetic view.

    Replaces the file in place on success. Best-effort: any failure
    (ffmpeg missing, encode error, timeout) leaves the ORIGINAL file
    untouched and returns False, so the upload still happens — just with
    the larger file — rather than dropping the clip.

    `scale_height` (e.g. 720) optionally downscales; leave None to keep
    the capture resolution (safer for the dual-camera composite, which
    pairs this with the tee clip).
    """
    if not video_path.exists() or target_kbps <= 0:
        return False

    # A RE-ENCODE THAT DOES NOT SHRINK THE FILE IS PURE LOSS, and the
    # ladder cannot see that on its own: it picks a target by comparing
    # against its own CEILING, never against the clip. On a stream-copy
    # rig the clip is already the camera's H.264 at the camera's
    # bitrate, so a "degrade" to a target ABOVE that bitrate inflates
    # it. Observed on the tee, 11 Oct: a 2367 kbps clip re-encoded at
    # 4000k went 10.2 MB -> 16.2 MB and then crossed a cellular link
    # 59% slower than the untouched original would have, having first
    # spent a software x264 pass on 1080p60 to get there. The Pi 5 has
    # no hardware H.264 encoder, so that pass is not cheap either.
    #
    # ONLY THE BITRATE-ONLY CASE IS REFUSED. A scale_height or a
    # reclock is asked for because the GEOMETRY or the TIMING is wrong,
    # and those still have to be fixed whatever it costs in bytes.
    if scale_height is None and not force_input_fps:
        src = source_kbps(video_path)
        if src is not None and target_kbps >= src * COMPRESS_MIN_SAVING:
            log.info(
                "compress: %s is already %d kbps — skipping the %d kbps "
                "re-encode, which would make it bigger, not smaller",
                video_path.name, src, int(target_kbps),
            )
            return False

    tmp_out = video_path.with_suffix(".h264.mp4")
    vf = ["-vf", f"scale=-2:{int(scale_height)}"] if scale_height else []
    # When the capture dropped frames, the clip's header fps overstates the
    # real rate, so it plays too fast / short (green fell to ~18 fps but was
    # stamped 30, ending 25 s before the tee). Re-interpret the input at the
    # measured delivered rate so the output plays in real time and stays
    # length-matched to the paired camera. `-r` BEFORE `-i` reclocks input.
    reclock = (
        ["-r", f"{force_input_fps:.3f}"]
        if force_input_fps and force_input_fps > 0
        else []
    )
    # nice +15 and a 2-thread cap keep this encode from starving the
    # CAPTURE thread when a recording overlaps an upload (back-to-back
    # swings): an unconstrained libx264 grabs all 4 cores, and combined
    # with thermal throttling that produced multi-second capture stalls
    # — visible as choppy clips. Slower upload is a fine trade; dropped
    # frames are not.
    cmd = [
        "nice", "-n", "15",
        "ffmpeg", "-y", "-loglevel", "error",
        "-threads", "2",
        *reclock,
        "-i", str(video_path),
        *vf,
        "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", f"{int(target_kbps)}k",
        "-maxrate", f"{int(target_kbps * 1.4)}k",
        "-bufsize", f"{int(target_kbps * 2)}k",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",  # preserve audio track if one was muxed in
        "-movflags", "+faststart",
        "-threads", "2",
        str(tmp_out),
    ]
    try:
        result = subprocess.run(
            cmd, check=False, capture_output=True, text=True, timeout=timeout,
        )
    except FileNotFoundError:
        log.warning("compress: ffmpeg not installed — uploading original")
        return False
    except subprocess.TimeoutExpired:
        log.warning("compress: ffmpeg timed out — uploading original")
        tmp_out.unlink(missing_ok=True)
        return False
    if (
        result.returncode != 0
        or not tmp_out.exists()
        or tmp_out.stat().st_size == 0
    ):
        log.warning(
            "compress: ffmpeg failed (rc=%s): %s — uploading original",
            result.returncode, (result.stderr or "")[:200],
        )
        tmp_out.unlink(missing_ok=True)
        return False
    try:
        _st = video_path.stat()
        orig_mb = _st.st_size / (1024 * 1024)
        tmp_out.replace(video_path)
        # KEEP THE FILE'S AGE. `replace` stamps the new file with now,
        # and the spool falls back to mtime when it has nothing better
        # to order and expire clips by -- so a shrunk clip jumped to the
        # BACK of the queue and had its 24h eviction clock reset, on the
        # very pass that had just made it small enough to send. The
        # shrink ladder exists to finish the oldest clip; rotating away
        # from it there is the exact opposite, and it is how a spool of
        # clips each ended up 10-25% uploaded and none of them finished.
        try:
            os.utime(video_path, (_st.st_atime, _st.st_mtime))
        except OSError:
            pass                      # ordering degrades, the clip is fine
        new_mb = video_path.stat().st_size / (1024 * 1024)
        log.info(
            "compress: %s %.1f MB -> %.1f MB (H.264 %dk)",
            video_path.name, orig_mb, new_mb, target_kbps,
        )
    except OSError as exc:
        log.warning("compress: replacing file failed: %s", exc)
        return False
    return True


class RtspAudioRecorder:
    """Capture the camera's OWN audio track to a WAV, for installations
    where the microphone hangs off the camera instead of off the Pi.

    Same start()/stop() contract as AudioRecorder, so tee.py and green.py
    never have to know which one they were handed. `arecord` cannot help
    here: the mic is wired into the camera, and its audio arrives as an
    AAC track inside the RTSP session rather than as an ALSA device.

    Opens a SECOND, audio-only RTSP session rather than decoding the
    1080p video all over again -- the capture loop already owns the
    video, and this only wants the sound. `-allowed_media_types audio`
    is what keeps the camera from setting up the video track at all.

    Best-effort throughout: every failure path logs and returns None so
    the clip still uploads, just silent.
    """

    def __init__(
        self,
        work_dir: Path,
        device: str,
        sample_rate: int = 16000,
        channels: int = 1,
        enabled: bool = True,
        max_seconds: int = 300,
        connect_timeout: float = 6.0,
        extra_lead_seconds: float = 0.0,
    ):
        self.work_dir = Path(work_dir)
        self.device = device          # rtsp:// URL -- NEVER log this
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.enabled = bool(enabled)
        self.max_seconds = int(max_seconds)
        self.connect_timeout = float(connect_timeout)
        # Trim knob for lip-sync without a code change: positive pushes
        # the audio later in the clip.
        self.extra_lead_seconds = float(extra_lead_seconds)
        self._proc: Optional[subprocess.Popen] = None
        self._wav_path: Optional[Path] = None
        self._err_path: Optional[Path] = None
        self._err_fh = None
        self._t0: Optional[float] = None
        # WHEN THE FIRST SAMPLE LANDED, watched for at the front rather
        # than inferred at the back. See `_watch_first_sample`.
        self._t_first: Optional[float] = None
        self._watcher = None
        self.lead_seconds = 0.0

    def _host(self) -> str:
        from urllib.parse import urlsplit
        return urlsplit(self.device).hostname or "?"

    def _watch_first_sample(self, wav_path: Path) -> None:
        """Record when audio first reached the file.

        MEASURE THE FRONT AT THE FRONT. The connect delay used to be
        inferred as `elapsed - duration`: the window ffmpeg was alive
        for, minus how much audio came out of it, with the remainder
        attributed to the start. That is only true if nothing is
        captured outside the window, and it is not -- `duration` is read
        from the finished file and includes everything ffmpeg flushed
        out of its RTSP buffer AFTER the SIGTERM that `elapsed` stops
        at. Every flushed sample subtracts straight from the lead, and
        `max(0.0, ...)` then silently clamps it to zero, so the
        camera's whole RTSP negotiation goes unaccounted for and the
        audio is padded short -- which plays it EARLY, by about the
        length of the connect.

        This is the same quantity the teardown fix was chasing from the
        other side. That one moved `elapsed` to before terminate()
        because the shutdown was landing in the lead and pushing audio
        LATE ("three claps heard a second or two after they were
        seen"). Both are artefacts of measuring one end and blaming the
        other. The first sample's arrival is observable directly, so
        observe it: poll the file until it grows past its 44-byte
        header. Costs one small stat every 20ms for at most the connect
        timeout, on a thread, and never touches the capture path.
        """
        t0 = self._t0 or time.monotonic()
        deadline = t0 + max(2.0, self.connect_timeout * 3)
        while time.monotonic() < deadline:
            if self._proc is None or self._proc.poll() is not None:
                return
            try:
                if wav_path.stat().st_size > 44:
                    self._t_first = time.monotonic()
                    log.info("audio: first sample after %.2fs",
                             self._t_first - t0)
                    return
            except OSError:
                pass
            time.sleep(0.02)

    def start(self, session_id: str) -> Optional[Path]:
        if not self.enabled:
            return None
        wav_path = self.work_dir / f"{session_id}.wav"
        self._err_path = self.work_dir / f"{session_id}.audio.log"
        cmd = [
            "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
            "-rtsp_transport", "tcp",
            "-allowed_media_types", "audio",
            "-i", self.device,
            "-vn",
            "-ac", str(self.channels),
            "-ar", str(self.sample_rate),
            "-acodec", "pcm_s16le",
            # WRITE THROUGH. Without this ffmpeg holds output in its
            # AVIO buffer, and at 32 kB/s a 256 KB buffer is EIGHT
            # SECONDS before the file grows past its header. The
            # first-sample watcher below polls that file, so without
            # this it times the buffer filling and calls it the
            # connect delay -- measured 7.78s against 0.08s with it.
            # That is not a tuning detail; it is the difference
            # between the watcher measuring the right quantity and the
            # wrong one.
            "-flush_packets", "1",
            "-t", str(self.max_seconds),
            str(wav_path),
        ]
        self._t0 = time.monotonic()
        try:
            # stderr goes to a FILE, not a pipe. A pipe nobody reads
            # fills its kernel buffer and blocks the writer -- that is
            # exactly how the RTSP bridge deadlocked, and a long clip
            # gives ffmpeg plenty of time to do it.
            self._err_fh = open(self._err_path, "wb")
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self._err_fh,
            )
            self._t_first = None
            self._watcher = threading.Thread(
                target=self._watch_first_sample, args=(wav_path,),
                daemon=True, name="audio-first-sample",
            )
            self._watcher.start()
        except FileNotFoundError:
            log.warning("audio: ffmpeg not installed — clip will be silent")
            return None
        except Exception as exc:  # noqa: BLE001
            log.warning("audio: failed to launch ffmpeg: %s", exc)
            return None

        # Only long enough to catch an immediate failure (bad URL, auth
        # refused, camera not serving audio). The connect delay itself
        # is MEASURED in stop(), not guessed at here: ffmpeg buffers the
        # WAV, so watching the file grow reports the timeout rather than
        # the truth, and a wrong lead is worse than none.
        time.sleep(0.5)
        if self._proc.poll() is not None:
            log.warning(
                "audio: ffmpeg exited immediately for %s — clip will be "
                "silent (%s)", self._host(), self._read_err(),
            )
            self._proc = None
            return None

        self._wav_path = wav_path
        log.info(
            "audio: capturing RTSP audio from %s -> %s",
            self._host(), wav_path.name,
        )
        return wav_path

    def _read_err(self) -> str:
        try:
            if self._err_path and self._err_path.exists():
                return " ".join(
                    self._err_path.read_text(errors="replace").split()
                )[:200] or "no stderr"
        except Exception:  # noqa: BLE001
            pass
        return "no stderr"

    def stop(self) -> Optional[Path]:
        proc = self._proc
        wav = self._wav_path
        self._proc = None
        if proc is None:
            return None
        # STAMPED BEFORE THE TEARDOWN, NOT AFTER IT. `elapsed` used to
        # be read at the bottom of this method, after terminate() and a
        # wait() allowed five seconds -- so everything ffmpeg spent
        # shutting down landed in it, and lead_seconds attributes the
        # whole of `elapsed - duration` to the FRONT of the recording.
        #
        # The front is where the connect delay genuinely is. The
        # teardown is at the other end. Counting it as lead pushed the
        # audio LATE by however long the shutdown took -- which on a Pi
        # already decoding 1080p60 is not small, and showed up as three
        # claps heard a second or two after they were seen.
        _t_stop = time.monotonic()
        try:
            # SIGTERM lets ffmpeg patch the WAV header's length fields
            # on the way out; killing it outright leaves them at zero
            # and the mux reads the file as empty.
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        except Exception as exc:  # noqa: BLE001
            log.warning("audio: ffmpeg stop failed: %s", exc)
            return None
        finally:
            # Close the stderr sink whatever happened, so a Pi running
            # for weeks does not leak a file handle per clip.
            try:
                if self._err_fh is not None:
                    self._err_fh.close()
            except Exception:  # noqa: BLE001
                pass
            self._err_fh = None
        if wav is None or not wav.exists() or wav.stat().st_size < 1024:
            log.warning(
                "audio: WAV missing or too small after stop (%s) — "
                "uploading video without audio (%s)",
                wav.name if wav else "?", self._read_err(),
            )
            return None

        # MEASURE THE CONNECT DELAY, DON'T PREDICT IT. Everything
        # between launching ffmpeg and the first sample is silence that
        # never reached the file, so the gap is simply how much shorter
        # the audio is than the window it was recorded in. PCM is a flat
        # 2 bytes per sample per channel, so the duration is exact from
        # the size -- no second ffprobe needed.
        elapsed = _t_stop - (self._t0 or _t_stop)
        bytes_per_sec = self.sample_rate * self.channels * 2
        duration = max(0.0, (wav.stat().st_size - 44) / float(bytes_per_sec))
        # AN IMPOSSIBLE MEASUREMENT IS NOT A MEASUREMENT.
        #
        # Audio spans [t0 + lead, stop + flush], so
        #     duration = elapsed + flush - lead
        # and therefore lead can never exceed
        #     elapsed - duration + flush.
        #
        # Observed on the tee, 26 Oct, before -flush_packets was added:
        # "84.4s captured over 83.8s — lead 6.37s (first sample at
        # 7.62s)". A first sample 7.62s into an 83.8s window leaves
        # room for 76.2s of audio and the file held 84.4s. The two
        # cannot both be true, the agent had everything it needed to
        # say so, and instead it padded the clips by seven seconds and
        # put every strike that far behind its own picture.
        #
        # So: check, and fall back to the inference when it fails. The
        # inference is wrong in a KNOWN direction -- it loses the
        # connect delay and plays audio early by it -- which is a far
        # better failure than an arbitrary one.
        _impossible = None
        if self._t_first is not None and self._t0 is not None:
            _m = max(0.0, self._t_first - self._t0)
            if _m > (elapsed - duration) + _FLUSH_ALLOWANCE_SEC:
                _impossible = _m
        if _impossible is not None:
            log.warning(
                "audio: IGNORING a first-sample time that cannot be right "
                "— %.2fs into a %.1fs window cannot leave room for the "
                "%.1fs of audio in the file. Falling back to the estimate. "
                "This usually means the output is being buffered rather "
                "than written through.",
                _impossible, elapsed, duration,
            )
            self._t_first = None
        if self._t_first is not None and self._t0 is not None:
            # OBSERVED, not inferred. Everything the subtraction got
            # wrong -- the post-SIGTERM flush, the clamp to zero that
            # hid it -- comes from blaming the front for what happened
            # at the back. This is the front.
            measured = max(0.0, self._t_first - self._t0)
            self.lead_seconds = measured + self.extra_lead_seconds
            log.info(
                "audio: %.1fs captured over %.1fs — lead %.2fs "
                "(first sample at %.2fs; the old estimate would have "
                "said %.2fs)",
                duration, elapsed, self.lead_seconds, measured,
                max(0.0, elapsed - duration),
            )
        else:
            # The watcher never saw the file grow -- a very fast clip,
            # or a capture that failed before writing. Fall back to the
            # old inference, which is wrong in a known direction rather
            # than unknown.
            self.lead_seconds = max(
                0.0, elapsed - duration,
            ) + self.extra_lead_seconds
            log.info(
                "audio: %.1fs captured over %.1fs — lead %.2fs "
                "(estimated; the first sample was never seen)",
                duration, elapsed, self.lead_seconds,
            )
        return wav


def audio_in_segments(cfg: dict) -> bool:
    """Does the camera's own audio ride in the ring segments?

    ONE SETTING, BOTH SIDES, because the two audio paths must never
    both be on. The separate recorder's mux maps `0:v:0` and `1:a:0`,
    so a clip that already carries camera audio would have it THROWN
    AWAY and replaced by the separately-recorded WAV -- silently, and
    with the worse of the two winning.

    Segment audio is better where the camera has a mic on it:

      * the pre-roll has sound. The ring holds footage from before
        anything triggered, and a recorder started at the trigger has
        nothing for it -- which is the five seconds of silence at the
        head of every clip, correctly aligned and genuinely empty.
      * sync is sample-accurate by construction, same container, same
        timestamps, instead of two recordings aligned by arithmetic
        and an `extra_lead_seconds` fudge that needs re-tuning.
      * one RTSP session to the camera instead of two.
      * no ffmpeg mux pass per clip.

    Off by default: a rig whose camera profile carries no audio would
    get silent segments and no fallback, and most of them don't. Check
    before turning it on:

        ffprobe -v error -rtsp_transport tcp -show_streams "$URL" \
          | grep codec_type

    THE DECODE PATH IS UNAFFECTED. It builds clips from decoded frames
    and has no container to carry audio in, so it keeps using the
    separate recorder whatever this says -- see build_audio_recorder.
    Only the copy engine honours this.
    """
    a = cfg.get("audio") or {}
    return bool(a.get("enabled", True)) and bool(a.get("in_segments", False))


def build_audio_recorder(cfg: dict, work_dir: Path):
    """Construct the right audio recorder for this camera.

    An RTSP camera carries its own microphone, so its sound arrives in
    the stream and only ffmpeg can reach it. A Pi-attached camera has
    its mic on the Pi, where arecord can. Picking by the configured
    device keeps that decision in one place instead of in both agents.

    Missing `audio:` block → enabled with sensible defaults; explicit
    `enabled: false` disables it either way.
    """
    a = cfg.get("audio") or {}
    enabled = bool(a.get("enabled", True))
    device = str((cfg.get("camera") or {}).get("device", "") or "")

    if device.startswith(("rtsp://", "rtsps://")):
        device = device.replace(
            "{password}", os.environ.get("GOLFREELZ_CAM_PASSWORD", ""),
        )
        return RtspAudioRecorder(
            work_dir=work_dir,
            device=device,
            # The camera encodes at 16 kHz mono; asking for 44.1 here
            # would just resample telephone-band audio upward.
            sample_rate=int(a.get("sample_rate", 16000)),
            channels=int(a.get("channels", 1)),
            enabled=enabled,
            max_seconds=int(a.get("max_seconds", 300)),
            connect_timeout=float(a.get("connect_timeout", 6.0)),
            extra_lead_seconds=float(a.get("extra_lead_seconds", 0.0)),
        )

    return AudioRecorder(
        work_dir=work_dir,
        device=a.get("device") or None,
        sample_rate=int(a.get("sample_rate", 44100)),
        channels=int(a.get("channels", 1)),
        enabled=enabled,
    )
