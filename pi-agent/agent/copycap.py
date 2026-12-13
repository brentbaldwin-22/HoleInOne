"""Record by COPYING the camera's own H.264, instead of re-making it.

THE CASE FOR THIS, in the numbers that drove it. Today's capture path
decodes the camera's H.264 to raw frames, re-encodes them with mp4v,
then re-encodes a third time with ffmpeg for upload. Measured on one
22.2s clip off the green camera:

    stream-copy concat   0.42s   (this module)
    re-encode @2500kbps  9.14s   (what the Pi does now)

Twenty-two times the cost, to produce a SECOND-GENERATION copy of
something the camera's hardware encoder already made well. The agent's
own comment has said so for months:

    "The camera itself delivers a rock-steady 50 fps even while
     throttled — the SOFTWARE ENCODER is the pipeline's ceiling."

So stop encoding. Keep a rolling window of the camera's own encoded
segments on disk, and when a swing happens, concatenate the span that
covers it. No decode, no encode, no generation loss.

WHAT IT COSTS, because it is not free. The clip is whatever bitrate the
camera is sending, so the camera's rate control becomes the upload
bitrate — set the camera's profile to what the link can carry rather
than to its maximum. And a copy cannot cut mid-GOP, so the span is
rounded outward to segment boundaries; `extract` reports the span it
actually produced rather than pretending it hit the one requested.

MPEGTS, NOT MP4, for the ring. A segment is being written when the
power goes or the process is killed, and the two containers fail very
differently. Truncating one segment to half its bytes:

    mpegts   6.35s recovered of 7s   (reads up to the damage)
    mp4      6.00s — whole segment lost, "moov atom not found"

An mp4 segment is only valid once its moov atom is written at the end.
A transport stream is valid from any byte, which is the property that
matters for a file that is live at the moment things go wrong.

Deliberately NOT part of this module: detection. A tee decides when to
record by looking at frames, and those should come from the camera's
SUBSTREAM — a second, small profile the camera emits for free — so that
nothing in the recording path ever decodes the full-resolution stream.
This module only answers "give me the video between these two times".

Runs alongside the existing path, never instead of it. Nothing here is
imported by tee.py or green.py; the engine is selected in config and
defaults to the old one.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger("golfreelz_agent.copycap")

# Segment filenames carry their own start time, which is what makes
# "the video between these two times" a filename lookup rather than a
# index to keep in sync. ffmpeg writes them with -strftime.
_NAME_GLOB = "seg-*.ts"
_NAME_FMT = "seg-%Y%m%d-%H%M%S.ts"
_NAME_RE = re.compile(r"^seg-(\d{8}-\d{6})\.ts$")

# How long without a NEW segment before we conclude the stream is gone.
# Generous relative to the segment length: a camera that hiccups for a
# beat is not a camera that has stopped, and tearing down the ring
# costs the whole pre-roll.
_STALL_FACTOR = 4.0
_STALL_FLOOR = 6.0

# ── arriving, and losing anyway ───────────────────────────────────────
# THE STALL TEST CANNOT SEE THIS, and that is the whole reason for what
# follows. `_STALL_FACTOR` asks one question — did a segment arrive
# recently — and a camera delivering four seconds in five answers yes
# to it forever. On 7 Dec the tee ran 4h35m on a single ffmpeg child,
# its restart counter never leaving 1, while every clip cut from it
# came out 15-36% short: 14 holes in 79 s, 10 in 28, 8 in 36. Nothing
# on the rig said a word, because by both of the ring's own tests it
# was healthy. The operator found it by watching a clip jump.
#
# A restart cleared it. The first clip cut after one read 1 s missing
# of 120 s. So the ring now also watches the SEQUENCE it is writing,
# using `gap_map`'s arithmetic live over the recent past rather than
# over a finished clip, and restarts itself when the sequence says it
# is dropping footage.
#
# How far back to judge. Long enough for a share to mean something,
# short enough that this morning's damage is not still being punished
# this afternoon.
#
# RAISED FROM 60s, BECAUSE 60 COULD NOT SEE THE FAULT IT WAS LOOKING
# FOR. On 13 Dec the tee lost 20s in 5 holes of a 193s recording --
# 10% of it, four seconds at a time. Spread like that, a 60-second
# window holds about 1.6 holes, so `_LOSS_MIN_HOLES` below refused it
# every pass; and because the window read clean by its own test, it
# also RESET the give-up latch every pass. The rig restarted nothing
# and logged nothing while one clip in ten was unusable.
#
# Two minutes holds three or four of those holes, which is the sample
# the share was always meant to be read off. It is also about what a
# default ring retains (`copy_window_seconds` ~155s), so on most rigs
# this means "everything the ring still has".
_LOSS_WINDOW = 120.0
# Loss above this share of the judged span is degradation, not a
# hiccup. Measured either side of that restart: 0.8% healthy against
# 15-36% sick. There is a wide empty floor between the two and this
# sits on it — low enough to catch the fault long before an operator
# would, high enough that one dropped second cannot reach it.
_LOSS_FRAC = 0.05
# AND IN MORE THAN A COUPLE OF PLACES. One 3 s dropout is a hiccup,
# and tearing down a working stream is not the cure for it. The shape
# this is for is many small holes, scattered — which is what the tee
# produced and what a clip jumps on.
_LOSS_MIN_HOLES = 3
# ── AND THE SHAPE THAT RULE CANNOT SEE ──────────────────────────────
#
# `_LOSS_MIN_HOLES` encodes "scattered", which was the 7 Dec fault: 14
# holes in 79 s, small and everywhere. It is silent on the opposite
# shape -- FEW HOLES, EACH LARGE -- which loses just as much footage
# and is what the tee did on 13 Dec. Counting holes is a proxy for
# severity, and a proxy that a real fault can walk straight past.
#
# So loss above this share is degradation whatever its shape, and
# needs only enough holes to tell it from a single dropout. The two
# rules together: a lot of small holes, or a meaningful share in more
# than one place.
#
# WHY 8%. The 13 Dec recordings ran 10.4%; one 4s dropout in two
# minutes is 3.3%, and two of them 6.7% -- hiccups, which must not
# tear down a working stream. 8% sits in the gap, nearer the hiccups
# than the fault, because the cost of acting is one short blackout
# and the cost of not acting is a clip the operator cannot use.
_LOSS_FRAC_SEVERE = 0.08
# MORE THAN ONE PLACE. A single wide dropout is the stall watchdog's
# business, not this one's, and tearing the stream down for one is the
# very thing `_LOSS_MIN_HOLES` was written to prevent.
_LOSS_MIN_HOLES_SEVERE = 2
# Below this much of the child's own output the sample is too short to
# read a share off at all. Raised with the window it belongs to: a
# share off twenty seconds of a two-minute window is read from a sixth
# of the evidence, and the restart it might order is not free.
_LOSS_MIN_SPAN = 45.0
# How long a restarted ring is left alone before it is judged again.
# Without this a camera that restarting cannot fix gets restarted
# every sweep, and a blackout each time is worse than the partial
# footage it was meant to rescue.
_LOSS_COOLDOWN = 120.0
# Consecutive loss restarts that failed to clear it before the ring
# stops trying. Partial footage beats a stream torn down on a loop.
# One clean window resets it, because weather passes and a link that
# could not be restarted out of trouble in the morning may be fine
# after lunch.
_LOSS_GIVE_UP = 3
# Below this many segments the measured length is not worth comparing
# to the setting: a ring with three files in it is still filling.
MIN_UNMATCHED_SAMPLE = 8


def _scrub(text: str) -> str:
    """Any rtsp://user:secret@host in this text, with the secret gone."""
    return re.sub(r"(rtsp[s]?://[^:/@\s]+):[^@/\s]*@", r"\1:***@", text)


def _seg_start(path: Path) -> Optional[float]:
    """Epoch seconds this segment began, from its own name."""
    m = _NAME_RE.match(path.name)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")
    except ValueError:
        return None
    # -strftime writes LOCAL time, which is what the agent's own
    # time.time() is compared against after the same conversion.
    return dt.replace(tzinfo=None).timestamp()


def segment_unit(starts: "list[float]", configured: float) -> float:
    """How long the segments ACTUALLY are, measured not configured.

    `-segment_time` is a LOWER BOUND under `-c:v copy`: ffmpeg cannot
    cut mid-GOP, so it closes each segment at the first keyframe at or
    after that time. A camera whose GOV is 2s therefore produces 2s
    segments however `copy_segment_seconds` is set, and the config
    file says as much -- "match the camera's GOV" -- which makes the
    setting a thing that has to be kept in step by hand, per camera,
    and silently wrong when it is not.

    Everything downstream assumed the configured value. On #2074 the
    green camera's GOV is 2s against a 1s setting, so every boundary
    looked like a one-second hole: the card reported "green 77s in 77"
    -- 77 gaps of exactly 1.000s -- for a recording that had lost
    nothing at all. Real loss does not look like that; the same card's
    tee read "7s in 5", uneven, which is what dropped segments are.

    A hole can only make the spacing between two segments LARGER, so
    the smallest spacing observed is the segment length. That needs no
    configuration to be right, and it is right per recording rather
    than per deployment.

    THE MEDIAN, NOT THE MINIMUM, AND THAT IS THE SECOND CORRECTION.
    The reasoning above is sound about HOLES and wrong about
    everything else that can make one spacing short: a restart join,
    an agent restart whose ring still holds the last run's segments,
    one irregular GOV. `min` lets any single one of those decide the
    answer for the whole listing, and the listing is 185 seconds long.

    On the green, 9 Dec, that cost a morning. Its GOV is 2s -- the
    very camera #2074 was about -- so every real boundary measured
    1.0s of "hole" the moment the unit read 1.0 instead of 2.0: 28
    holes in 59 seconds, 49%, on a camera delivering a clean 60 fps.
    The loss watch then restarted the ring, the restart left another
    short join, and the false reading sustained itself every two
    minutes from 07:00 until it was found.

    A median cannot be moved by a minority of short spacings, and it
    is still the segment length whenever most segments arrive -- which
    is the case the unit has to be right for. It gives up the ability
    to measure a stream losing MORE than half its segments uniformly;
    that case reads as a longer segment, and the delivery meter on the
    Cameras card is what catches it.
    """
    steps = [starts[i] - starts[i - 1] for i in range(1, len(starts))]
    steps = [s for s in steps if s > 0]
    if not steps:
        return float(configured)
    steps.sort()
    return steps[len(steps) // 2]


def gap_map(starts: "list[float]", segment_seconds: float,
            unit: "float | None" = None) -> list:
    """Where the holes are in a clip concatenated from `starts`.

    Each entry is `[file_offset_sec, missing_sec]`: `missing_sec` of
    wall-clock time are absent immediately BEFORE `file_offset_sec`,
    which is the first frame after the hole. Segment i lands at
    `i * segment_seconds` in the output because the concat lays the
    segments end to end and `-reset_timestamps` re-bases each one.

    The whole point is the conversion it enables. `wall = file +
    everything missing before file` -- without the map, "t seconds
    into this file" reads as "t seconds after it started", which
    stops being true at the first hole and stays untrue for the rest
    of the clip.

    Returns [] for a clean run, which is the common case: a caller
    must not be able to tell "no holes" from "nobody looked".
    """
    # MEASURED, NOT CONFIGURED -- see `segment_unit`. Using the
    # setting here turned a camera whose GOV did not match it into a
    # recording that looked a third missing.
    #
    # `unit` is passed in where the caller has a better sample than
    # this window does: two segments with a hole between them are two
    # starts 2 units apart, and measuring THAT gives the hole's width
    # as the segment length and reports no hole at all. The ring's
    # whole listing does not have that problem.
    if unit is None:
        unit = segment_unit(starts, segment_seconds)
    out: list[list[float]] = []
    for i in range(1, len(starts)):
        miss = (starts[i] - starts[i - 1]) - unit
        # Half a segment of tolerance. The ring's writes jitter by
        # milliseconds; rounding that up into a "hole" would shift
        # every later frame by the jitter.
        if miss > unit * 0.5:
            # The file offset is in SEGMENTS of the real length too.
            out.append([round(i * unit, 3), round(miss, 3)])
    return out


def wall_offset(file_sec: float, gaps) -> float:
    """How long after the file's first frame `file_sec` really is.

    The inverse of what the concat did. Everything missing at or
    before `file_sec` has to be added back, because the output closed
    over each hole: a clip with four seconds gone at file offset 3
    reaches its own second 3 a full seven seconds after it started.
    """
    out = float(file_sec)
    for at, miss in (gaps or ()):
        if at <= file_sec:
            out += miss
        else:
            break
    return out


def drop_gaps(pcm: bytes, gaps, bytes_per_sec: float,
              sample_bytes: int = 2) -> bytes:
    """Wall-true audio, re-cut onto the VIDEO's own timeline.

    THE TWO HALVES WERE EACH RIGHT AND DISAGREED WITH EACH OTHER. The
    audio ring FILLS its holes -- see `AudioRing.read`, which says so
    at length and proves it on a fixture whose samples encode their
    own position -- so a span of audio is always as long as the wall
    clock says. The video concat CLOSES its holes, which is the whole
    reason `wall_offset` has to exist.

    So after a hole of N seconds the sound runs N seconds behind the
    picture, and it stays that way for the rest of the clip, growing
    at every further hole. Measured on a fixture: a gap map of
    [[3, 4], [9, 1]] puts the audio 4.0s out at the first hole and
    5.0s out after the second. No single `audio_delay_seconds` can
    follow that -- it is applied once, at the start.

    A clip's own gap map is already carried this far (`res["gaps"]`),
    so the fix needs no new measurement: delete from the sound exactly
    what the picture deleted.

    `gaps` entries are `[file_offset_sec, missing_sec]`, the missing
    time sitting immediately BEFORE the offset, so the hole's place in
    the WALL timeline is its file offset plus everything removed ahead
    of it.
    """
    if not gaps or not pcm or bytes_per_sec <= 0:
        return pcm
    _sb = max(1, int(sample_bytes))
    out = bytearray()
    cursor = 0
    removed = 0.0
    for at, miss in sorted(
            ((float(a), float(m)) for a, m in gaps), key=lambda g: g[0]):
        if miss <= 0:
            continue
        # ON A SAMPLE BOUNDARY, or every sample after the cut is half
        # of one and half of the next.
        hole = int(round((at + removed) * bytes_per_sec)) // _sb * _sb
        hole = max(cursor, min(hole, len(pcm)))
        out += pcm[cursor:hole]
        cursor = min(len(pcm),
                     hole + (int(round(miss * bytes_per_sec)) // _sb * _sb))
        removed += miss
    out += pcm[cursor:]
    return bytes(out)


def slice_gaps(gaps, start_sec: float, end_sec: float) -> list:
    """The hole map of a sub-cut taken from [start_sec, end_sec).

    Offsets are re-based to the sub-cut's own first frame. A hole
    sitting exactly AT `start_sec` is not in the sub-cut at all -- it
    is before its first frame -- and belongs to that cut's start
    stamp instead, which is why the bound is strict.
    """
    out = []
    for at, miss in (gaps or ()):
        if start_sec < at < end_sec:
            out.append([round(at - start_sec, 3), miss])
    return out


class SegmentRing:
    """A rolling window of the camera's encoded video, on disk.

    One ffmpeg process copies the stream into one-second transport
    stream segments; a sweeper deletes the ones that have aged out of
    the window. Nothing decodes, so the cost is roughly the cost of
    writing the bytes.
    """

    def __init__(
        self,
        source: str,
        work_dir: Path | str,
        *,
        segment_seconds: float = 1.0,
        window_seconds: float = 90.0,
        keep_audio: bool = False,
        min_free_mb: float = 1024.0,
        window_max_mb: float = 0.0,
        rtsp_transport: str = "tcp",
        input_args: Optional[list[str]] = None,
        ffmpeg: str = "ffmpeg",
    ) -> None:
        self.source = source
        self.dir = Path(work_dir)
        self.segment_seconds = max(0.5, float(segment_seconds))
        # WHAT THE SEGMENTS ACTUALLY ARE, kept alongside what was
        # asked for. `-segment_time` is a lower bound under
        # `-c:v copy` (see `segment_unit`), so these two differ on any
        # camera whose GOV does not match the setting -- and the
        # setting is per-rig, hand-maintained, and silently wrong when
        # it drifts. Everything that reasons about how long a segment
        # is reads this; only the ffmpeg command asks for the
        # configured value, which is the one thing it means.
        self._seg_len = self.segment_seconds
        # The window has to hold the pre-roll AND the longest clip, or
        # the oldest part of a swing is swept while it is being written.
        self.window_seconds = max(10.0, float(window_seconds))
        # AGE IS NOT A SIZE. The window is in seconds and the segments
        # are whatever bitrate the camera is sending, which the
        # operator sets — so an hour of retention is 1.8 GB at 4000
        # kbps and 7.2 GB at 16000, and nothing in an age-only sweep
        # notices the difference. The spool (2 GB) lives on the same
        # filesystem. A full card on a golf course is a dead camera
        # nobody can reach, so retention yields to disk, in both
        # directions: a byte cap if one is set, and always a floor of
        # free space.
        # Whether the segments carry the camera's audio track. See
        # audio_in_segments() in common.py for why this is one setting
        # rather than two.
        self.keep_audio = bool(keep_audio)
        self.min_free_bytes = max(0.0, float(min_free_mb)) * 1024 * 1024
        self.window_max_bytes = max(0.0, float(window_max_mb)) * 1024 * 1024
        self._short_logged = False
        self.evicted_for_space = 0
        self.rtsp_transport = rtsp_transport
        self._input_args = input_args
        self.ffmpeg = ffmpeg

        self._proc: Optional[subprocess.Popen] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._last_seen_name: Optional[str] = None
        self._last_seen_at = 0.0
        self._restarts = 0
        self._started_at = 0.0
        # WHEN THIS ffmpeg STARTED, which is not when the ring did. The
        # ring restarts its child without restarting itself, so using
        # the ring's own start time reported "ffmpeg exited after 619s"
        # for a process that had run 353s — and how long a stream
        # survives before dropping is the whole question when it keeps
        # dropping.
        self._child_started_at = 0.0
        # THE LOSS WATCH. `_restarts` counts every restart of the
        # child, whichever reason sent it there — the run loop bumps it
        # on any return from `_watch_until_dead`, this one included —
        # so this is the SUBSET of them that were for dropped footage.
        # A stream that died and a stream that kept arriving while
        # losing a fifth of itself are different faults wanting
        # different cures, and one total cannot tell them apart.
        self._unmatched_logged = False
        self._loss_restarts = 0
        self._loss_restart_at = 0.0
        self._loss_gave_up = False

    # -------- lifecycle ------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        self._stop.clear()
        self._started_at = time.time()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="copycap-ring",
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._kill()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _cmd(self) -> list[str]:
        if self._input_args is not None:
            inp = list(self._input_args)
        else:
            # NO SOCKET-TIMEOUT FLAG HERE, deliberately. -rw_timeout was
            # added to make a stalled read fail loudly; the tee's ffmpeg
            # rejects it outright ("Option rw_timeout not found", rc=8)
            # while the green's accepts it, and the alternatives
            # (-timeout, -stimeout) have been renamed between versions
            # and mean different things in seconds and microseconds
            # depending on build. A flag that silently bricks the ring on
            # some rigs is worse than no flag: the watchdog below already
            # notices a stream that stops producing segments, which was
            # the whole point.
            inp = ["-rtsp_transport", self.rtsp_transport, "-i", self.source]
        return [
            self.ffmpeg, "-nostdin", "-loglevel", "error", "-y",
            *inp,
            # VIDEO COPIED, AND AUDIO TOO WHEN THE CAMERA HAS A MIC.
            #
            # -an was right while the pipeline had no use for sound and
            # the Hanwhas' profile carried none. Both stopped being
            # true: the server's detect_swings_from_audio reads it, and
            # a mic wired into the camera puts an AAC track in the
            # stream. Stripping it then costs the pre-roll its sound --
            # the ring holds footage from before the trigger, and a
            # recorder started AT the trigger has nothing for it, which
            # is the silent head on every clip.
            #
            # Copied, never re-encoded: 16 kHz mono AAC is ~2 KB/s,
            # which is nothing next to the video, and a re-encode here
            # would cost a pass per segment forever.
            *(["-c:a", "copy"] if self.keep_audio else ["-an"]),
            "-c:v", "copy",
            "-f", "segment",
            "-segment_time", f"{self.segment_seconds:g}",
            "-segment_format", "mpegts",
            # Each segment restarts at zero so a concat of any subset
            # produces a clip that starts at zero too.
            "-reset_timestamps", "1",
            "-strftime", "1",
            str(self.dir / _NAME_FMT),
        ]

    def _kill(self) -> None:
        p, self._proc = self._proc, None
        if p is None or p.poll() is not None:
            return
        try:
            p.send_signal(signal.SIGINT)   # lets ffmpeg close the segment
            try:
                p.wait(timeout=3)
                return
            except subprocess.TimeoutExpired:
                pass
            p.kill()
            p.wait(timeout=3)
        except Exception as exc:  # noqa: BLE001
            log.debug("copycap: killing ffmpeg failed: %s", exc)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._proc = subprocess.Popen(
                    self._cmd(),
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                )
            except FileNotFoundError:
                log.error("copycap: %s not found — ring cannot run",
                          self.ffmpeg)
                return
            self._child_started_at = time.time()
            log.info("copycap: ring started (%.0fs segments, %.0fs window)",
                     self.segment_seconds, self.window_seconds)
            self._watch_until_dead()
            if self._stop.is_set():
                break
            self._restarts += 1
            # A stream that drops is normal on a cellular rig; a stream
            # that drops in a tight loop is a config error, and the
            # backoff is what keeps the second case from filling the
            # journal.
            time.sleep(min(30.0, 2.0 * self._restarts))

    def _watch_until_dead(self) -> None:
        """Sweep the window and notice when the stream stops arriving."""
        # ON THE MEASURED LENGTH. A 2s camera under a 1s setting got
        # the 6s floor -- three real segments -- where four was
        # intended, so a link hiccup read as a dead stream sooner than
        # anywhere else on the rig.
        stall_after = max(_STALL_FLOOR,
                          _STALL_FACTOR * self._seg_len)
        while not self._stop.is_set():
            p = self._proc
            if p is None or p.poll() is not None:
                err = b""
                try:
                    if p is not None and p.stderr is not None:
                        err = p.stderr.read() or b""
                except Exception:  # noqa: BLE001
                    pass
                rc = p.returncode if p is not None else None
                # SCRUB THE PASSWORD. ffmpeg echoes the URL it failed to
                # open, credentials and all, so an ordinary error put the
                # camera's password into the journal in clear text -- a
                # file that gets tailed, pasted into chats and attached to
                # bug reports.
                msg = _scrub(err.decode("utf-8", "replace").strip())[:300]
                # EXIT CODE WHEN THERE IS NO MESSAGE. -loglevel error
                # means a clean exit says nothing at all, so "no
                # message" on its own cannot distinguish our own SIGINT
                # from a camera that hung up — and those call for
                # opposite responses. 255/-2 is ffmpeg taking an
                # interrupt; anything else arrived from outside.
                log.warning(
                    "copycap: ffmpeg exited rc=%s after %.0fs holding %d "
                    "segment(s)%s%s",
                    rc, time.time() - (self._child_started_at
                                       or self._started_at),
                    len(self.segments(include_current=True)),
                    f": {msg}" if msg else " with no message",
                    ("" if self._stop.is_set() else
                     " — if this repeats, the camera may not allow a second "
                     "concurrent RTSP session (detection already holds one)"),
                )
                return
            self._sweep()
            # BEFORE THE STALL TEST, because the stall test will never
            # fire on this fault — segments keep arriving throughout —
            # and a ring that is losing a fifth of them is sick now,
            # not in six seconds' time.
            if self._losing():
                return
            if (self._last_seen_at
                    and time.time() - self._last_seen_at > stall_after):
                log.warning(
                    "copycap: no new segment in %.0fs — restarting the ring",
                    time.time() - self._last_seen_at,
                )
                self._last_seen_at = 0.0
                self._kill()
                return
            time.sleep(min(1.0, self.segment_seconds / 2.0))

    def _measure(self, segs) -> float:
        """Update and return the measured segment length."""
        _st = [t for t in (_seg_start(q) for q in segs) if t is not None]
        if len(_st) >= 2:
            self._seg_len = segment_unit(_st, self.segment_seconds)
            self._say_if_unmatched(len(_st))
        return self._seg_len

    def _say_if_unmatched(self, n_samples: int) -> None:
        """Say once when the camera's GOV is not what the config says.

        THE RING HAS ALWAYS KNOWN AND NEVER SAID. `status()` has
        carried both numbers since it was written, with a comment
        reading "a gap between them is the rig telling you its
        `copy_segment_seconds` no longer matches its camera" -- and
        nothing logged it and no card showed it, so the rig told
        nobody.

        It cost 9 Dec. The green's GOV is 2s against a 1s setting;
        every clip report counted its real boundaries as holes and the
        ring tore itself down every two minutes on the strength of it.
        One line would have ended that in a minute, and the line was
        one `if` away the whole time.
        """
        if self._unmatched_logged or n_samples < MIN_UNMATCHED_SAMPLE:
            return
        _cfg = float(self.segment_seconds)
        if _cfg <= 0 or abs(self._seg_len - _cfg) <= _cfg * 0.25:
            return
        self._unmatched_logged = True
        log.warning(
            "copycap: this camera's segments measure %.2fs but "
            "copy_segment_seconds is %.2f — `-segment_time` is a LOWER "
            "bound under -c:v copy, so the camera's GOV is what you "
            "get. Clip starts are quantised to %.0fs, not %.0f. Set "
            "the camera's GOV to %.0fs, or copy_segment_seconds to "
            "%.2f so the two agree.",
            self._seg_len, _cfg, self._seg_len, _cfg, _cfg,
            self._seg_len,
        )

    def _recent_loss(self, segs=None) -> tuple[float, int, float]:
        """(seconds missing, holes, span judged) over the recent past.

        JUDGED ON THIS CHILD'S OWN OUTPUT, not on the window. A restart
        leaves a hole of its own and every hole from before it is still
        on the disk, so a ring that counted the whole window would
        restart itself for the damage its last restart did, and go on
        doing it until the window rolled over. Starting the sample at
        `_child_started_at` draws the line in the only place that
        cannot accuse a stream of a fault it inherited.

        Zeroes when there is not enough yet to judge: a share read off
        four seconds of footage is noise with a percent sign on it.
        """
        if segs is None:
            segs = self.segments(include_current=True)
        floor = max(self._child_started_at, time.time() - _LOSS_WINDOW)
        starts = [t for t in (_seg_start(p) for p in segs)
                  if t is not None and t >= floor]
        if len(starts) < 2:
            return (0.0, 0, 0.0)
        span = (starts[-1] + self._seg_len) - starts[0]
        if span < _LOSS_MIN_SPAN:
            return (0.0, 0, round(span, 3))
        # MEASURED UNIT, passed in. `gap_map` would otherwise measure it
        # off this sample, and a sample that is mostly holes measures
        # the hole as the segment length and reports nothing wrong —
        # which is the failure this whole check exists to catch.
        holes = gap_map(starts, self.segment_seconds, unit=self._seg_len)
        return (round(sum(h[1] for h in holes), 3), len(holes),
                round(span, 3))

    def _losing(self) -> bool:
        """Is the ring dropping footage — and if so, was it restarted?

        Returns True only when it tore the child down, so the caller
        can stop watching a process that is already gone.
        """
        missing, holes, span = self._recent_loss()
        if span <= 0:
            return False
        share = missing / span
        # ── TWO SHAPES OF THE SAME FAULT ────────────────────────────
        #
        # SCATTERED: a lot of small holes, the 7 Dec tee. MASSED: a
        # few large ones, the 13 Dec tee -- 10% of a recording gone
        # four seconds at a time, which the first rule refused every
        # pass because it never saw three holes at once.
        _scattered = share > _LOSS_FRAC and holes >= _LOSS_MIN_HOLES
        _massed = (share > _LOSS_FRAC_SEVERE
                   and holes >= _LOSS_MIN_HOLES_SEVERE)
        if not (_scattered or _massed):
            # A CLEAN WINDOW IS WHAT CLEARS THE LATCH. A give-up that
            # only ever closed would leave the ring blind for the rest
            # of the day over a squall that passed in ten minutes.
            if span >= _LOSS_MIN_SPAN:
                self._loss_restarts = 0
                self._loss_gave_up = False
            return False
        _rule = "scattered" if _scattered else "few but wide"
        now = time.time()
        if now - self._loss_restart_at < _LOSS_COOLDOWN:
            return False
        if self._loss_restarts >= _LOSS_GIVE_UP:
            if not self._loss_gave_up:
                self._loss_gave_up = True
                log.error(
                    "copycap: still losing %.0fs in %d hole(s) of the last "
                    "%.0fs (%.0f%%, %s) after %d restart(s) — leaving the "
                    "ring up. Restarting is not clearing it, so the camera "
                    "or the link is dropping the stream, not the recorder. "
                    "Clips cut from here will have holes and will say so.",
                    missing, holes, span, 100.0 * share, _rule,
                    self._loss_restarts,
                )
            return False
        self._loss_restarts += 1
        self._loss_restart_at = now
        log.warning(
            "copycap: the ring is arriving but LOSING — %.0fs missing in "
            "%d hole(s) of the last %.0fs (%.0f%%, %s). Restarting it. "
            "The stall watchdog cannot see this: segments are arriving, "
            "just not all of them. (loss restarts: %d)",
            missing, holes, span, 100.0 * share, _rule,
            self._loss_restarts,
        )
        self._last_seen_at = 0.0
        self._kill()
        return True

    def _sweep(self) -> None:
        """Drop segments that have aged out; note the newest arrival."""
        segs = self.segments(include_current=True)
        self._measure(segs)
        if segs:
            newest = segs[-1]
            if newest.name != self._last_seen_name:
                self._last_seen_name = newest.name
                self._last_seen_at = time.time()
        cutoff = time.time() - self.window_seconds
        for p in segs[:-1]:            # never the one being written
            ts = _seg_start(p)
            if ts is not None and ts < cutoff:
                try:
                    p.unlink()
                except OSError:
                    pass
        self._sweep_for_space()

    def _free_bytes(self) -> Optional[float]:
        """Free space on the ring's filesystem, or None if unknowable.

        None means "cannot tell", and the caller treats that as "do not
        evict" — guessing low would throw footage away for a stat call
        that failed, which is the opposite of what the guard is for.
        """
        try:
            import os
            st = os.statvfs(self.dir)
            return float(st.f_bavail) * float(st.f_frsize)
        except Exception:  # noqa: BLE001
            return None

    def _sweep_for_space(self) -> int:
        """Evict oldest-first until the ring fits in the disk it has.

        Runs AFTER the age sweep, so a ring comfortably inside its
        window never reaches here. Returns how many were dropped.

        The newest segment is never touched — ffmpeg is writing into
        it, and unlinking it costs the second currently being recorded
        for no gain.
        """
        need_cap = self.window_max_bytes > 0
        need_free = self.min_free_bytes > 0
        if not (need_cap or need_free):
            return 0

        segs = self.segments(include_current=True)
        if len(segs) < 2:
            return 0
        sizes = {}
        held = 0.0
        for p in segs:
            try:
                sz = float(p.stat().st_size)
            except OSError:
                sz = 0.0
            sizes[p] = sz
            held += sz

        free = self._free_bytes() if need_free else None
        dropped = 0
        for p in segs[:-1]:
            over_cap = need_cap and held > self.window_max_bytes
            short = (need_free and free is not None
                     and free < self.min_free_bytes)
            if not (over_cap or short):
                break
            try:
                p.unlink()
            except OSError:
                continue
            held -= sizes.get(p, 0.0)
            if free is not None:
                free += sizes.get(p, 0.0)
            dropped += 1

        if dropped:
            self.evicted_for_space += dropped
            if not self._short_logged:
                self._short_logged = True
                log.warning(
                    "copycap: retention is being cut short by DISK, not by "
                    "window_seconds=%.0f — dropped %d segment(s) to stay "
                    "under %s%s. The window is in seconds and the segments "
                    "are whatever bitrate the camera sends; lower the "
                    "camera's bitrate or shorten the window if recovery "
                    "footage matters.",
                    self.window_seconds, dropped,
                    ("%.0f MB" % (self.window_max_bytes / 1e6)
                     if need_cap else ""),
                    (" and keep %.0f MB free" % (self.min_free_bytes / 1e6)
                     if need_free else ""),
                )
        return dropped

    # -------- reading --------------------------------------------------

    def segments(self, include_current: bool = False) -> list[Path]:
        """Every segment in the ring, oldest first.

        The newest file is the one ffmpeg is WRITING INTO, so it is held
        back by default: its last bytes are mid-flight and its duration
        is whatever has landed so far.
        """
        try:
            found = sorted(
                (p for p in self.dir.glob(_NAME_GLOB)
                 if _seg_start(p) is not None),
                key=lambda p: p.name,
            )
        except OSError:
            return []
        if include_current or not found:
            return found
        return found[:-1]

    def span(self) -> tuple[Optional[float], Optional[float]]:
        """The wall-clock range the ring can currently answer for."""
        segs = self.segments()
        if not segs:
            return (None, None)
        first = _seg_start(segs[0])
        last = _seg_start(segs[-1])
        if first is None or last is None:
            return (None, None)
        return (first, last + self._measure(segs))

    def healthy(self) -> bool:
        p = self._proc
        if p is None or p.poll() is not None:
            return False
        if not self._last_seen_at:
            # Give a freshly started ring one window to produce its
            # first segment before calling it sick.
            return time.time() - self._started_at < max(
                _STALL_FLOOR, 4.0 * self._seg_len)
        return (time.time() - self._last_seen_at
                <= max(_STALL_FLOOR, _STALL_FACTOR * self._seg_len))

    def status(self) -> dict:
        first, last = self.span()
        segs = self.segments()
        try:
            bytes_held = sum(p.stat().st_size for p in segs)
        except OSError:
            bytes_held = 0
        # WHAT IT HOLDS IS NOT WHAT IT COVERS, and reporting the second
        # as the first is how a ring losing a fifth of its seconds read
        # as full. `last - first` is the wall-clock distance between
        # the oldest segment and the newest — a number no hole can
        # dent, because a hole leaves both ends where they were. On 7
        # Dec the tee reported a 275s ring the whole morning while
        # holding nearer 215s, and the card had no way to know.
        #
        # The count times the measured length is what is actually on
        # the disk and answerable for. Both are here, because their
        # difference is the thing worth seeing.
        _span = round((last - first), 1) if first and last else 0.0
        _held = round(len(segs) * self._seg_len, 1)
        _missing, _holes, _loss_span = self._recent_loss()
        return {
            "healthy": self.healthy(),
            "segments": len(segs),
            "seconds_held": _held,
            "seconds_span": _span,
            "seconds_missing": round(max(0.0, _span - _held), 1),
            # THE RECENT PAST, separately from the window. The window
            # carries every hole since the ring started, including the
            # ones its own restarts made; this is the judgement the
            # loss watch is acting on right now.
            "losing": bool(_loss_span > 0
                           and _holes >= _LOSS_MIN_HOLES
                           and _missing > _loss_span * _LOSS_FRAC),
            "recent_missing": _missing,
            "recent_holes": _holes,
            "recent_span": _loss_span,
            "loss_restarts": self._loss_restarts,
            "loss_gave_up": self._loss_gave_up,
            "bytes_held": bytes_held,
            "restarts": self._restarts,
            "segment_seconds": self.segment_seconds,
            # Both, because a gap between them is the rig telling you
            # its `copy_segment_seconds` no longer matches its camera.
            "segment_seconds_measured": round(self._seg_len, 3),
            "window_seconds": self.window_seconds,
            "evicted_for_space": self.evicted_for_space,
            "free_mb": (round(fb / 1e6) if (fb := self._free_bytes())
                        is not None else None),
        }

    # -------- extraction -----------------------------------------------

    def extract(self, start_ts: float, end_ts: float,
                out_path: Path | str, timeout: float = 60.0) -> dict:
        """Write the video covering [start_ts, end_ts] to `out_path`.

        ROUNDED OUTWARD, and the result says by how much. A copy cannot
        cut inside a GOP, so the clip begins at the start of the segment
        containing `start_ts` and ends at the end of the one containing
        `end_ts`. That is at most ONE SEGMENT of extra footage at each
        end — a second on a camera whose GOV is a second, two on one
        whose GOV is two, which is a better trade than a re-encode
        either way. The caller gets `start`/`end` back so nothing
        downstream has to assume it got what it asked for.

        The segment length is measured here rather than read from
        `copy_segment_seconds`: `-segment_time` is a lower bound under
        `-c:v copy`, so the setting is a request and the camera's GOV
        is the answer. See `segment_unit`.
        """
        out_path = Path(out_path)
        if end_ts < start_ts:
            start_ts, end_ts = end_ts, start_ts
        segs = self.segments()
        if not segs:
            return {"ok": False, "why": "ring is empty"}
        # MEASURED OFF THE WHOLE RING, before anything is chosen. The
        # coverage test below needs to know how much ground a segment
        # covers, and getting that from the SETTING is how a 2s camera
        # under a 1s config lost footage: a segment beginning at `s`
        # really holds [s, s+2), the test asked [s, s+1), and a cut
        # starting in the second half matched nothing and quietly
        # began at the next segment instead.
        _unit = self._measure(segs)

        # KEEP EACH SEGMENT'S WALL CLOCK, not just its path. The concat
        # below lays the segments end to end, so a segment the ring
        # never wrote leaves NO trace in the output -- the file's own
        # timeline closes over the hole and runs contiguously. Which
        # means file-time stops tracking wall-time at the first hole,
        # and every consumer that treats "x seconds into this file" as
        # "x seconds after it started" is quietly wrong from there on.
        # The starts are what lets us say where the holes are.
        chosen: list[tuple[Path, float]] = []
        for p in segs:
            s = _seg_start(p)
            if s is None:
                continue
            e = s + _unit
            if e > start_ts and s < end_ts:
                chosen.append((p, s))
        if not chosen:
            first, last = self.span()
            return {
                "ok": False,
                "why": (f"nothing covering {start_ts:.0f}..{end_ts:.0f}; "
                        f"ring holds {first and first:.0f}..{last and last:.0f}"),
            }


        # COPY THE SEGMENTS ASIDE FIRST. The sweeper is deleting from
        # under us on another thread and a concat list that names a file
        # removed mid-read fails the whole clip. They are small and the
        # copy is local.
        staging = out_path.parent / f".{out_path.stem}-parts"
        try:
            staging.mkdir(parents=True, exist_ok=True)
            parts: list[Path] = []
            kept: list[float] = []
            for i, (p, _s) in enumerate(chosen):
                dst = staging / f"{i:04d}.ts"
                # A HARD LINK, NOT A COPY. The sweeper is unlinking from
                # under us on another thread, and a link pins the inode
                # just as well while costing nothing -- the first
                # version copied the bytes, which on a long clip meant
                # moving 200MB through an SD card twice and turned a
                # 0.4s extract into 17s. Falls back to copying if the
                # staging directory ever lands on another filesystem.
                try:
                    os.link(p, dst)
                except OSError:
                    try:
                        shutil.copy2(p, dst)
                    except OSError as exc:
                        log.debug("copycap: segment vanished mid-extract (%s)",
                                  exc)
                        continue
                parts.append(dst)
                kept.append(_s)
            if not parts:
                return {"ok": False, "why": "segments vanished before copy"}

            # WHAT THE FILE ACTUALLY HOLDS, measured off the segments
            # that survived the link above rather than off `chosen`. A
            # segment the sweeper removed mid-extract is just as absent
            # from the output as one the ring never wrote, and reading
            # the last CHOSEN segment's clock would claim footage the
            # concat does not contain.
            actual_start = kept[0]
            actual_end = kept[-1] + _unit

            listing = staging / "list.txt"
            listing.write_text(
                "".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8",
            )
            cmd = [
                self.ffmpeg, "-nostdin", "-loglevel", "error", "-y",
                "-f", "concat", "-safe", "0", "-i", str(listing),
                "-c", "copy", "-movflags", "+faststart", str(out_path),
            ]
            t0 = time.time()
            r = subprocess.run(
                cmd, cwd=str(staging), capture_output=True, timeout=timeout,
            )
            took = time.time() - t0
            if r.returncode != 0 or not out_path.exists():
                return {
                    "ok": False,
                    "why": (r.stderr or b"").decode("utf-8", "replace")[:300],
                }
            # THE SPAN IS NOT THE DURATION when the ring dropped
            # segments. A restart leaves a hole, and reporting the
            # wall-clock distance between the first and last segment
            # claimed 156s for a clip that held 144s of video -- the
            # 12 missing seconds being exactly what two ring restarts
            # had cost. Count what is actually there and say when some
            # of it is missing, because a clip with holes in it is a
            # thing an operator needs told, not left to discover.
            span = actual_end - actual_start
            # WHERE THE HOLES ARE, not merely how many seconds are
            # gone. A count tells an operator the clip is damaged; it
            # does not let anything REPAIR the arithmetic, and the
            # arithmetic is what breaks. The concat closes each hole,
            # so from the first one onward "t seconds into this file"
            # is no longer "t seconds after it started" -- it is t
            # PLUS everything missing before it. The dual-camera cut
            # is placed by exactly that conversion
            # (`green = tee - delta`), so a hole in one file and not
            # the other walks the green cut off the strike by the
            # difference, which is how a golfer ended up hitting the
            # ball 9 seconds into a 12-second green clip.
            #
            # Each entry is [file_offset_sec, missing_sec]: the hole
            # sits immediately BEFORE that file offset, which is the
            # first frame after it. Segment i lands at i *
            # segment_seconds in the output because the concat lays
            # them end to end.
            # The ring-wide measurement, not one taken from the few
            # segments this window happens to hold.
            gaps = gap_map(kept, self.segment_seconds, unit=_unit)
            # DERIVED FROM THE MAP, so the number and the map cannot
            # disagree. This is the same quantity the old
            # `expected - len(parts)` counted -- the sum of the jumps
            # telescopes to span - len(kept) * segment_seconds -- but
            # computed from the thing that now has to be right.
            missing = round(sum(g[1] for g in gaps), 3)
            if missing:
                log.warning(
                    "copycap: %.0fs of this %.0fs clip are missing in %d "
                    "hole(s) at %s -- the ring was not recording for part "
                    "of the span (restarts so far: %d)",
                    missing, span, len(gaps),
                    ", ".join("%.0fs" % g[0] for g in gaps), self._restarts,
                )
            return {
                "ok": True,
                "path": str(out_path),
                "bytes": out_path.stat().st_size,
                "segments": len(parts),
                "start": actual_start,
                "end": actual_end,
                # What the clip actually holds.
                "seconds": round(len(parts) * _unit, 3),
                # The wall-clock window it was cut from, and the gap
                # between the two.
                "span_seconds": round(span, 3),
                "missing_seconds": missing,
                # [[file_offset_sec, missing_sec], ...] -- see above.
                # Empty on a clean extract, which is the common case
                # and must stay indistinguishable from "no holes".
                "gaps": gaps,
                # What the caller asked for, so a log can show the slop.
                "requested_start": start_ts,
                "requested_end": end_ts,
                "took": round(took, 3),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "why": f"concat timed out after {timeout}s"}
        finally:
            shutil.rmtree(staging, ignore_errors=True)
