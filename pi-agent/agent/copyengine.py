"""The stream-copy capture engine, as an alternative to the decoder.

SELECTED IN CONFIG, OFF BY DEFAULT. `capture_engine: "copy"` turns it
on; anything else (including absent) leaves the agent on the path it
has always used. Both engines live in the tree at once on purpose —
this one has to be proven on a real course across real weather before
anything is retired, and a rig that misbehaves should be revertible by
editing one line of YAML rather than by rolling back code over a
cellular link that may not hold an SSH session.

WHAT CHANGES. The decode engine turns the camera's H.264 into raw
frames, re-encodes them with mp4v, and then re-encodes a third time for
upload. This one keeps a rolling window of the camera's own encoded
segments (see copycap.SegmentRing) and, when a trigger fires, copies
out the span that covers it. Measured on 22.2s of real 1080p60 footage
from the green camera: 0.42s to copy against 9.14s to re-encode, and
the copy is first-generation.

WHAT DOES NOT CHANGE. Detection. Without a substream configured there
is still only one stream worth decoding, so the capture thread and the
frame buffer go on exactly as before and the trigger logic is untouched
— this engine replaces the RECORDER, not the decision to record. That
is also why it is safe to switch on: if the ring is unhealthy the
engine says so and the runner falls back to the old path for that clip
rather than losing the swing.

THE PRE-ROLL ARRIVES FOR FREE. The decode engine keeps `buffer_seconds`
of raw frames in RAM — about 1.9 GB at 1080p60 — purely so that a
trigger can reach backwards. The ring has already written those seconds
to disk as a few MB of encoded video, so the pre-roll is just an
earlier timestamp to ask for. `buffer_seconds` still governs how far
back we ask, and is still needed by the decode path, so it is left
alone here.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from .common import (
    audio_in_segments,
    build_audio_recorder,
    mux_audio_into_video,
)
from . import tee_roi
from .copycap import SegmentRing, slice_gaps, wall_offset
from .audiocap import gap_align_wav
from .swingfind import coverage_fraction, find_swings, merge_windows

log = logging.getLogger("golfreelz_agent.copyengine")

# "The caller did not say", which is NOT the same as "the caller said
# None". None means a person detector never ran and the swing gate must
# stand down; [] means it ran and saw nobody, and the gate applies. See
# _enqueue_swings. A default of None would merge the two.
_UNSET = object()

# A clip is extracted only once the segment covering its last moment has
# been closed by ffmpeg, which happens when the NEXT one opens. Waiting
# is normally one segment; this is the bound on how long we will wait
# before taking what the ring has.
_CLOSE_WAIT_MAX = 8.0


def engine_name(cfg: dict) -> str:
    """Which capture engine this config asks for. 'decode' unless told."""
    name = str((cfg.get("camera") or {}).get("engine")
               or cfg.get("capture_engine") or "decode").strip().lower()
    return "copy" if name in ("copy", "stream-copy", "streamcopy") else "decode"


def deadline_extension(now: float, fixed_seconds, extend) -> "float | None":
    """At the length cap: how much longer, or None to stop.

    A FUNCTION SO IT CAN BE TESTED. The loop around it cannot be driven
    without a segment ring, an ffmpeg and an uploader, so the one
    decision inside it with rules worth having was unreachable from a
    test and the rules went unchecked.

    `fixed_seconds` means the caller asked for an exact length and is
    not to be argued with. `extend` is the stop policy's own offer,
    absent on a policy that has none -- the tee's -- which is therefore
    capped exactly as it always was.
    """
    if fixed_seconds is not None or extend is None:
        return None
    try:
        more = extend(now)
    except Exception as exc:  # noqa: BLE001
        log.error("copy: stop policy extend raised (%s) — capping the "
                  "clip", exc)
        return None
    try:
        more = float(more) if more else 0.0
    except (TypeError, ValueError):
        return None
    return more if more > 0 else None


def copy_configured(cfg: dict) -> bool:
    """Will the copy engine actually run on this config?

    Both gates, not just the name: `capture_engine: copy` on a camera
    that is not RTSP leaves the agent on the decode path. The tee has to
    know this BEFORE it sizes its pre-roll ring, which is long before
    from_config() is called, and a second hand-rolled version of the
    same test would drift from this one the first time either moved.
    """
    if engine_name(cfg) != "copy":
        return False
    device = str((cfg.get("camera") or {}).get("device") or "")
    return device.startswith(("rtsp://", "rtsps://"))


# WHAT THE SHORTER DEFAULT COSTS, stated plainly: if the segment ring is
# unhealthy at the moment of a swing, that clip opens 2s before the
# trigger instead of 5s. That is the downswing and impact but probably
# not the address. It applies only on the degraded path, which is
# already the "something is wrong" case -- and 1.9GB of RAM to hold a
# pre-roll nothing reads is the wrong price for it.
DEFAULT_COPY_FALLBACK_PREROLL = 2.0


def preroll_seconds(cfg: dict) -> float:
    """Seconds of DECODED frames to keep in RAM.

    `buffer_seconds` when the decode path is doing the recording, and
    the smaller fallback depth when the copy engine is. Pure, so the
    rule can be tested without standing up an agent.

    IT LIVES HERE SO BOTH ROLES GET IT. It was written in tee.py, which
    is where the copy engine was first switched on, and the green went
    on allocating `buffer_seconds * fps` frames whatever engine it ran
    -- 1.9GB at 1080p60 for a ring only the decode fallback ever reads,
    on a Pi that is also holding the segment ring on disk. The comment
    in common.py describing the startup estimate said as much, as a
    known asymmetry, which is how it survived: it was documented rather
    than fixed.

    The green has LESS use for the pre-roll than the tee, not more. It
    records a landing on a trigger the tee already fired, so there is
    no backswing of its own to catch.
    """
    if not copy_configured(cfg):
        return float(cfg.get("buffer_seconds", 5))
    return max(0.5, float(
        cfg.get("copy_fallback_preroll_seconds",
                DEFAULT_COPY_FALLBACK_PREROLL)))


# Below this, cutting is not worth it. Four swings in two minutes
# makes the windows nearly tile the session, and then several uploads
# with their overlaps cost MORE than the one clip -- plus every extra
# upload is another chance for the modem to drop mid-transfer. Measured
# on event-736 the saving was 74% and on event-859 51%; at 70% coverage
# there is nothing left to win.
_CUT_WORTH_IT_BELOW = 0.70

# Sub-cuts are stream copies of a stream copy: no re-encode, so the
# clip stays first-generation and a cut costs well under a second.
_SUBCUT_TIMEOUT = 120


def _subcut(src: Path, dst: Path, start: float, end: float) -> bool:
    """Copy [start, end) out of src. No re-encode; never raises."""
    import subprocess
    dur = max(0.1, end - start)
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        # -ss BEFORE -i seeks the container, which is fast but lands
        # on a keyframe. That is exactly what we want: the camera is
        # on GOV 60 at 60 fps, so keyframes are one per second and the
        # cut lands within a second of the asked-for point, on a clean
        # frame, with no re-encode to make it exact.
        "-ss", f"{max(0.0, start):.3f}", "-i", str(src),
        "-t", f"{dur:.3f}", "-c", "copy", "-movflags", "+faststart",
        str(dst),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=_SUBCUT_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        log.warning("copy: sub-cut failed to run (%s)", exc)
        return False
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        log.warning("copy: sub-cut %.1f-%.1fs failed (rc=%s) %s",
                    start, end, r.returncode, (r.stderr or "")[:160])
        dst.unlink(missing_ok=True)
        return False
    return True


# How long a refused clip stays on the card, and how much of the card
# they may hold between them.
#
# THEY ARE KEPT BECAUSE THE VERDICT MIGHT BE WRONG -- a swing thrown
# away is the one failure this whole path must not have -- and they are
# swept because nothing else sweeps them. The spool has `_prune_spool`;
# the work directory has nothing, so an unswept 7 MB per false positive
# accumulates until the card is full. The audio ring made exactly this
# mistake and went unnoticed for a week.
REFUSED_DIR = "notswing"
REFUSED_MAX_AGE_SEC = 48 * 3600
REFUSED_MAX_BYTES = 1024 * 1024 * 1024


# HOW SURE THE JUDGE WAS, as a number that can be compared. Anything
# it has not been taught ranks below everything it has, so a new
# confidence string can never beat a known one by accident.
_CONFIDENCE_RANK = {"high": 3, "medium": 2, "low": 1}

# HOW MANY CANDIDATES ONE WINDOW WILL ENTERTAIN. The ears stay open
# while a window is running, so a noisy tee could cut and judge a clip
# every couple of seconds for the whole period -- each one an ffmpeg
# concat, a composite and a vision call. Four is more than a golfer
# produces (waggle, practice swing, strike) and bounds the worst case.
_PICK_BEST_MAX_ENTRANTS = 4


def _confidence_rank(conf) -> int:
    return _CONFIDENCE_RANK.get(str(conf or "").strip().lower(), 0)


def _swing_strength(conf, detail) -> tuple:
    """How good a swing a candidate looks, for ranking it against the
    one currently held.

    A COPY OF THE SERVER'S `_swing_strength`, and it has to stay one.
    The test-cut endpoint resolves the same contest over a whole clip
    and the rig resolves it in real time over a hold window, so the
    two can never share code -- but a rig that picks a different
    candidate from the one the operator's tuning table picks on the
    same audio is worse than either rule on its own, because the table
    is how the rule gets tuned. tools/pick_best_rank_test.py holds
    them to the same answers.

    THE JUDGE OUTRANKS THE MICROPHONE. The ratio is how LOUD the noise
    was and a cart door is loud; the judge has looked at four seconds
    of motion heat and seen whether a body swung a club.

    THE RATIO IS THE TIEBREAK INSIDE A BAND, which is a deliberate
    change from what stood here. The rule used to be "strictly higher
    confidence replaces the leader, a tie keeps the FIRST", on the
    argument that a golfer lowering his follow-through paints the same
    figure-and-plume and arrives AFTER the strike -- so preferring the
    later of two equal candidates would hand it the clip.

    That argument is real and it is what loudness answers: a strike is
    the loud one. A waggle, a practice swing and a lowered follow
    through are all quiet, so between two candidates the judge is
    equally sure about, the louder is the strike and the earlier-is-
    safer rule was keeping the rehearsal. Event 1492 is the case where
    the judge separated them; this is the case where it could not.

    NOT min_separation_sec, which sorted by loudness ALONE and let a
    false positive at 15.43s delete a genuine swing 5.6s later. The
    ratio is read only after the judge has already said swing, and
    only to separate candidates it rated the same.

    An exact tie on both still keeps the first, so the original
    argument survives where nothing distinguishes the two.
    """
    try:
        _ratio = float((detail or {}).get("ratio") or 0.0)
    except (TypeError, ValueError):
        _ratio = 0.0
    return (_confidence_rank(conf), _ratio)


def _keep_refused(clips_dir, clip_path):
    """Park a clip the judge refused. Its name, or None if it is gone.

    Never raises: this runs on a path whose whole purpose is that
    nothing it does may cost a swing, and the swing in question has
    already been declined.
    """
    try:
        d = Path(clips_dir) / REFUSED_DIR
        d.mkdir(parents=True, exist_ok=True)
        dest = d / clip_path.name
        try:
            clip_path.rename(dest)
        except OSError:
            clip_path.unlink(missing_ok=True)
            return None
        # Oldest out first, by age then by total size.
        now = time.time()
        kept = []
        for q in sorted(d.glob("*.mp4"), key=lambda x: -x.stat().st_mtime):
            try:
                st = q.stat()
            except OSError:
                continue
            if now - st.st_mtime > REFUSED_MAX_AGE_SEC:
                q.unlink(missing_ok=True)
                continue
            kept.append((q, st.st_size))
        total = 0
        for q, size in kept:
            total += size
            if total > REFUSED_MAX_BYTES:
                q.unlink(missing_ok=True)
        return str(dest)
    except Exception as exc:  # noqa: BLE001
        log.warning("copy: could not park a refused clip (%s)", exc)
        try:
            clip_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None


class CopyEngine:
    """Owns the ring and turns a trigger into an uploaded clip."""

    def __init__(self, source: str, work_dir: Path, *,
                 segment_seconds: float = 1.0,
                 window_seconds: float = 90.0,
                 min_free_mb: float = 1024.0,
                 window_max_mb: float = 0.0,
                 keep_audio: bool = False) -> None:
        self.ring = SegmentRing(
            source=source,
            work_dir=Path(work_dir) / "ring",
            segment_seconds=segment_seconds,
            window_seconds=window_seconds,
            keep_audio=keep_audio,
            min_free_mb=min_free_mb,
            window_max_mb=window_max_mb,
        )
        # Remembered so record_and_upload does not have to re-read the
        # config to know whether it still owes this clip a WAV.
        self.keep_audio = bool(keep_audio)
        self.clips_dir = Path(work_dir)
        self._extracted = 0
        self._failed = 0
        # THE SWING CURRENTLY WINNING ITS WINDOW, or None. See
        # _hold_candidate: a confirmed swing is held rather than
        # shipped while a better one might still arrive.
        #
        # LOCKED, because three threads reach it. The cut queue's
        # worker enters it from `cut_at_impact` and leaves it from
        # `flush_pick_best`, and the watch-status thread flushes it
        # from under both when the ears are switched off mid-contest.
        # That last one was already a race before the queue existed --
        # two threads could each read the same `_held` and ship it
        # twice, registering one swing as two events. The lock is only
        # ever held long enough to SWAP the candidate out; shipping it
        # is an upload and happens outside.
        self._held: dict | None = None
        self._held_lock = threading.Lock()
        self._last: dict = {}

    # ---- construction --------------------------------------------------

    @classmethod
    def from_config(cls, cfg: dict, work_dir: Path) -> Optional["CopyEngine"]:
        """The engine this config asks for, or None to leave the agent
        on the decode path. Returns None rather than raising for every
        reason it cannot run, because a misconfigured experiment must
        not stop a camera recording golf."""
        if engine_name(cfg) != "copy":
            return None
        cam = cfg.get("camera") or {}
        device = str(cam.get("device") or "")
        if not copy_configured(cfg):
            log.error(
                "capture_engine: copy needs an rtsp:// camera (this one is "
                "%r) — staying on the decode engine",
                device[:40],
            )
            return None
        import os
        url = device.replace(
            "{password}", os.environ.get("GOLFREELZ_CAM_PASSWORD", ""),
        )
        # The window has to span the pre-roll AND the longest clip we
        # might be asked for, or the front of a long session is swept
        # while its tail is still being recorded.
        preroll = float(cfg.get("buffer_seconds", 5))
        longest = float(cfg.get("max_clip_seconds", 120))
        seg = float(cfg.get("copy_segment_seconds", 1.0))
        window = float(cfg.get("copy_window_seconds", 0)) or (
            preroll + longest + 30.0)
        # RETENTION IS BOUNDED BY DISK AS WELL AS BY TIME. The window
        # is seconds; the segments are whatever bitrate the camera is
        # sending. An hour is 1.8 GB at 4000 kbps and 7.2 GB at 16000,
        # and the upload spool shares this filesystem. So a free-space
        # floor is always on, and a byte cap is available for a rig
        # whose card is small.
        min_free = float(cfg.get("copy_min_free_mb", 1024))
        max_mb = float(cfg.get("copy_window_max_mb", 0))
        log.info(
            "capture engine: COPY (%.0fs segments, %.0fs window, keeping "
            "%.0f MB free%s) — the camera's own H.264 is written to disk "
            "and cut out; nothing is decoded or re-encoded to make a clip",
            seg, window, min_free,
            (", %.0f MB cap" % max_mb) if max_mb else "",
        )
        _keep_audio = audio_in_segments(cfg)
        if _keep_audio:
            log.info(
                "capture engine: the camera's audio rides in the segments, "
                "so the pre-roll has sound and no WAV is muxed in after",
            )
        return cls(url, work_dir, segment_seconds=seg, window_seconds=window,
                   min_free_mb=min_free, window_max_mb=max_mb,
                   keep_audio=_keep_audio)

    def _audio_recorder_for(self, runner):
        """The WAV recorder this clip needs, or None.

        THE LOCK, and it is a method so a test can ask the real code
        rather than restate the condition. The first version of this
        was an `if` inline in record_and_upload, and the test that
        "covered" it had copied the condition into itself -- so
        deleting the guard entirely changed nothing the test could see.

        None when the segments already carry the camera's audio: there
        is nothing a second recorder could add, and plenty it would
        destroy. mux_audio_into_video maps 0:v:0 and 1:a:0, so it would
        discard the camera's track and substitute its own WAV --
        silently, with the worse of the two winning.
        """
        if self.keep_audio:
            return None
        # PREFER THE RING, when one is running. A second RTSP session to
        # the same camera cost eight seconds to establish on the tee --
        # against ~0.9s before the ring existed -- and every one of
        # those seconds then has to be measured and padded back out.
        # The ring has already got the audio, including the pre-roll
        # the separate recorder can never have, so there is nothing a
        # second session could add.
        ring = getattr(getattr(runner, "_audio_trigger", None), "ring", None)
        if ring is not None:
            from .audiocap import RingAudioRecorder
            return RingAudioRecorder(ring)
        return build_audio_recorder(runner.cfg, self.clips_dir)

    # ---- lifecycle -----------------------------------------------------

    def start(self) -> None:
        self.ring.start()

    def stop(self) -> None:
        self.ring.stop()

    def status(self) -> dict:
        st = self.ring.status()
        st.update({
            "engine": "copy",
            "clips_extracted": self._extracted,
            "clips_failed": self._failed,
            "last": dict(self._last),
        })
        return st

    def ready(self) -> bool:
        """Can this engine be trusted with the next swing?

        Asked BEFORE a trigger commits to it, so an unhealthy ring sends
        the runner back to the decode path for that clip instead of
        discovering the problem once the golfer has already hit.
        """
        if not self.ring.healthy():
            return False
        first, last = self.ring.span()
        return first is not None and last is not None and last > first

    # ---- recording -----------------------------------------------------

    def record_and_upload(
        self,
        runner,
        session_id: str,
        should_stop: Callable[[float], Optional[str]],
        *,
        on_recording_ended: Optional[Callable[[], None]] = None,
        fixed_seconds: Optional[float] = None,
        not_before: Optional[float] = None,
        tick: float = 0.2,
        defer: Optional[Callable[[dict], None]] = None,
    ) -> str:
        """Wait out the swing, then cut it from the ring and upload it.

        TWO PHASES, AND ONLY THE FIRST BELONGS TO THE CALLER'S THREAD.
        Watching for the end of the swing has to happen there -- the
        stop policy polls the person detector, which the detection loop
        owns. Everything after it is ffmpeg and the link: waiting for
        the last segment to close (up to 8s), the extract (9.25s on a
        126s clip, measured on the tee 4 Nov), the audio mux, and the
        hand-off to the uploader. `defer`, when given, is handed that
        second phase as a job and this returns as soon as the swing has
        ended. See cutqueue for why that matters -- the same thread
        reads the microphone.

        The reason string is settled before the split, so a caller's
        dwell state machine sees exactly what it always did. The one
        exception is `copy_extract_failed`, which can only be known
        after the cut: deferred, the caller is told `length_cap` or
        `no_person` instead. That changes nothing about splits or
        cooldowns -- a person still standing in the ROI is still
        standing there whether or not ffmpeg managed the cut.

        `should_stop(now)` is the RUNNER'S policy, not ours — the tee
        ends a clip when nobody has been in the tee box for a while, the
        green when the tee tells it to. This engine only decides when
        there is enough video on disk and where to cut it, so the two
        runners keep their own very different reasons for stopping.

        Returns the same kind of reason string the decode path returns,
        so a caller can treat the two identically.

        `on_recording_ended` fires the moment the window closes, BEFORE
        the clip is cut. On a tee that is where /event-stop goes: the
        paired green is sitting in its own loop waiting to be told, and
        until it is told it records until its length cap. Extraction
        takes between one and seventeen seconds depending on the clip,
        and every one of those is a second the green keeps rolling, so
        this cannot wait until the end.
        """
        t_trigger = float(not_before or time.time())
        preroll = float(getattr(runner, "buffer_seconds", 5.0))
        longest = float(getattr(runner, "max_clip_seconds", 120.0))

        # AUDIO IS NOT IN THE RING. It is deliberately left out of the
        # segments (-an) because the Hanwhas' current profile carries
        # none, and a mic that hangs off the Pi could never be in them
        # anyway. So the engine does exactly what the decode path does:
        # bracket the recording with the same recorder, and fold the WAV
        # in at the end. Switching engines must not quietly produce
        # silent clips -- the server's own swing detector reads this
        # audio (detect_swings_from_audio), so losing it would break
        # something a long way from here.
        #
        # AND "NO RECORDER" IS NOT A FAILURE. `_audio_recorder_for`
        # returns None on purpose when `keep_audio` is set -- the
        # camera's own track is already in the segments and a second
        # recorder would overwrite it with something worse. That None
        # used to fall straight into `audio.start(...)`, raise
        # AttributeError, and be reported as "audio capture did not
        # start — the clip will be silent", on every single clip, on
        # exactly the rigs whose clips are NOT silent. The guard, not
        # the except, is what tells those two apart.
        audio = self._audio_recorder_for(runner)
        if audio is not None:
            try:
                audio.start(session_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("copy: audio capture did not start (%s) — the "
                            "clip will be silent", exc)
                audio = None

        # NOTHING IS RECORDED HERE. The video is already being written
        # by the ring; this loop only watches for the end of the swing.
        deadline = t_trigger + (float(fixed_seconds) if fixed_seconds
                                else longest)
        reason = "unknown"
        stopping = getattr(runner, "stopping", None)
        while True:
            now = time.time()
            if stopping is not None and stopping.is_set():
                reason = "agent_stopping"
                break
            if now >= deadline:
                # ── THE CAP MAY BE A BACKSTOP RATHER THAN A LENGTH ──
                #
                # The tee's cap IS the clip length: a tee box that has
                # been occupied for two minutes gets split, deliberately
                # and with a cooldown behind it. The green's is not --
                # it is a guard against a stop signal that never comes,
                # and firing it on a clip whose signal was merely late
                # truncated the green half of every long tee clip.
                # #2236: tee 3m07s, green 2m35s, and the last golfer
                # had no green view to be produced from.
                #
                # So the policy gets asked. A runner with nothing to
                # say -- the tee -- is capped exactly as before.
                _more = deadline_extension(
                    now, fixed_seconds,
                    getattr(should_stop, "extend", None))
                if _more:
                    deadline = now + float(_more)
                    continue
                reason = ("fixed_seconds" if fixed_seconds
                          else "length_cap")
                break
            if fixed_seconds is None:
                try:
                    why = should_stop(now)
                except Exception as exc:  # noqa: BLE001
                    log.error("copy: stop policy raised (%s) — ending clip",
                              exc)
                    why = "policy_error"
                if why:
                    reason = why
                    break
            time.sleep(tick)

        t_end = time.time()
        t_start = max(0.0, t_trigger - preroll)

        # ── WHY IT ENDED, WITH THE WORKING ──────────────────────────
        #
        # The stop policy's own counters were logged on ONE ending --
        # the length cap, which is a failure to hear the end. The
        # ending an operator actually asks about is the opposite one:
        # "it stopped while everybody was still standing there", and
        # that one logged nothing whatsoever. #2113 ended a second
        # after a swing with four people in frame and left no line in
        # the journal to read.
        #
        # `in_roi` against `polls` is the first fork in that question
        # and the one no amount of watching the clip can answer: a
        # golfer the DETECTOR never saw and a golfer it saw outside
        # every zone look identical in the footage and want opposite
        # fixes -- a bigger `detect_width` for the first, zone
        # geometry for the second. `on_deck` splits the second case
        # again.
        log.info(
            "copy: session=%s ended after %.0fs — %s. Stop policy: %s",
            session_id, t_end - t_trigger, reason,
            getattr(should_stop, "stats", "no diagnostics"),
        )

        # TELL THE PARTNER FIRST. Best-effort, exactly as the decode
        # path treats it: a green that records a few seconds too much
        # is a far smaller problem than one that stops too early, and a
        # failed call here must not cost us the clip we just recorded.
        if on_recording_ended is not None:
            try:
                on_recording_ended()
            except Exception as exc:  # noqa: BLE001
                log.warning("copy: could not signal the end of session=%s "
                            "(%s) — a paired green will record on until "
                            "its length cap", session_id, exc)

        # A LENGTH CAP IS A FAILURE TO HEAR THE END, not an ending. The
        # clip is as long as the rig is willing to make it, which on a
        # green is 150s and 200MB of cellular upload, so whatever the
        # stop policy was doing for all that time is worth one line.
        if reason == "length_cap":
            # The counters are on the line above now, on every ending,
            # so this one says only the thing that is specific to a
            # cap. Repeating them would make the pair read as two
            # different measurements.
            log.warning(
                "copy: session=%s ran to its length cap (%.0fs) — the stop "
                "signal never arrived",
                session_id, t_end - t_trigger,
            )

        # THE SIGHTINGS ARE SNAPSHOT HERE, ON THE CALLER'S THREAD.
        # `_person_seen_at` is a deque the detection loop appends to,
        # and iterating a deque while it is appended to raises "deque
        # mutated during iteration". Today the swing gate reads it from
        # that same thread, so it is safe; read it from the worker and
        # the race is real -- and it fails QUIETLY, because
        # _enqueue_swings catches everything and returns 0, which means
        # "upload the session whole". A 126s clip is 60 MB on a
        # cellular modem, which is the exact bill the swing gate exists
        # to avoid. So it is copied to a plain list before the hand-off,
        # keeping None distinct from [].
        _seen = getattr(runner, "_person_seen_at", None)
        job = {
            "runner": runner, "session_id": session_id,
            "t_start": t_start, "t_end": t_end, "t_trigger": t_trigger,
            "reason": reason, "audio": audio,
            "sightings": None if _seen is None else tee_roi.seen_times(_seen),
        }
        if defer is not None and self.clip_tail_is_deferrable(audio):
            # THE SWING HAS ENDED; THE CUTTING HAS NOT STARTED. Handing
            # it over here is the whole point: the caller gets its
            # thread back before a second of ffmpeg is spent.
            defer(job)
            return reason
        return self.finish_clip(job)

    def clip_tail_is_deferrable(self, audio) -> bool:
        """Can this clip's cut be finished on another thread?

        ONLY THE RECORDER DECIDES. The cut itself is thread-safe --
        reading segments and running ffmpeg over them -- and the
        counters it touches are only touched there. What is not safe is
        a SECOND RTSP audio session: deferring the tail keeps this
        clip's recorder open across the queue wait, and the detection
        loop may open the next clip's meanwhile. Two sessions to the
        same camera cost eight seconds each to establish on the tee and
        would fight for the one the pre-roll needs.

        A RingAudioRecorder is not a session -- it reads the ring the
        video already comes from, and is told apart by `extract_span`,
        which is the same discriminator the mux below uses. That is the
        path every rig with the ears on takes, including both of ours.
        A rig using a real recorder keeps today's behaviour exactly.
        """
        return audio is None or hasattr(audio, "extract_span")

    def finish_clip(self, job: dict) -> str:
        """Cut the clip from the ring, mux its audio, hand it up.

        RUNS ON THE CUT QUEUE'S WORKER when the caller gave
        `record_and_upload` a `defer`, and inline on the caller's
        thread when it did not. Nothing here touches the detection
        loop's state: everything it needs was settled in phase one and
        travels in `job`.
        """
        runner = job["runner"]
        session_id = job["session_id"]
        t_start, t_end = job["t_start"], job["t_end"]
        t_trigger, reason = job["t_trigger"], job["reason"]
        audio = job["audio"]
        sightings = job.get("sightings", _UNSET)

        # WAIT FOR THE LAST SEGMENT TO CLOSE. The newest file is the one
        # ffmpeg is writing into, and the ring deliberately will not hand
        # it over mid-write — so the final second of a swing only becomes
        # available when the segment after it opens.
        waited_until = time.time() + _CLOSE_WAIT_MAX
        while time.time() < waited_until:
            _, last = self.ring.span()
            if last is not None and last >= t_end:
                break
            time.sleep(0.1)

        clip_path = self.clips_dir / f"copy-{session_id[:8]}-{uuid.uuid4().hex[:6]}.mp4"
        up = getattr(runner, "uploader", None)
        if up is not None:
            up.capture_ended()
        res = self.ring.extract(t_start, t_end, clip_path)
        if not res.get("ok"):
            if audio is not None:
                try:
                    audio.stop()
                except Exception:  # noqa: BLE001
                    pass
            self._failed += 1
            self._last = {"ok": False, "why": res.get("why"),
                          "at": time.time()}
            log.error(
                "copy: could not cut session=%s from the ring (%s) — this "
                "swing is lost; check the ring's health",
                session_id, res.get("why"),
            )
            return "copy_extract_failed"

        # The clip really does begin at a segment edge, which is at or
        # before the pre-roll we asked for -- so the audio's lead is
        # measured from what we GOT, not from what we requested. The
        # decode path has to approximate this; here it is known.
        if audio is not None:
            try:
                wav = audio.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("copy: audio capture failed (%s)", exc)
                wav = None
            # CUT FROM THE RING INSTEAD, when the recorder can. The
            # span is known exactly here -- it is what the extract
            # actually gave us -- so the audio is cut to match and
            # needs NO delay. That is the point: a zero nobody has to
            # get right, rather than a measurement that has been wrong
            # in both directions inside one month.
            _span = getattr(audio, "extract_span", None)
            if _span is not None:
                _out = clip_path.with_suffix(".ring.wav")
                try:
                    # THE VIDEO'S HOLES GO IN TOO. Cutting by wall
                    # clock lines the two up at the start and nowhere
                    # after the first hole, because the picture closed
                    # over its holes and this did not.
                    wav = _span(float(res["start"]), float(res["end"]),
                                _out, gaps=res.get("gaps"))
                except TypeError:
                    # A recorder from before the gap map reached here.
                    wav = _span(float(res["start"]), float(res["end"]), _out)
                except Exception as exc:  # noqa: BLE001
                    log.warning("copy: ring audio failed (%s)", exc)
                    wav = None
                if wav is not None:
                    try:
                        if mux_audio_into_video(clip_path, wav,
                                                audio_delay_seconds=0.0):
                            log.info("copy: audio cut from the ring "
                                     "(delay=0, aligned by wall clock)")
                            res["bytes"] = clip_path.stat().st_size
                    except Exception as exc:  # noqa: BLE001
                        log.warning("copy: muxing ring audio failed (%s) — "
                                    "uploading the silent clip", exc)
                    finally:
                        _out.unlink(missing_ok=True)
                wav = None
            if wav is not None:
                lead = max(0.0, t_trigger - float(res["start"]))
                _delay = lead + audio.lead_seconds
                # ── A DELAY CANNOT SURVIVE A HOLE ──────────────────
                #
                # It is applied once, at the start. The picture closed
                # over every hole and this recording did not, so from
                # the first one the sound runs behind by the whole of
                # the loss and keeps falling further behind. Where
                # there are holes the lead is written as real silence
                # and they are taken out, which leaves a recording the
                # mux can take at zero.
                _gaps = res.get("gaps")
                _aligned = None
                if _gaps:
                    _aligned = clip_path.with_suffix(".aligned.wav")
                    if gap_align_wav(wav, _aligned, _gaps, _delay):
                        wav, _delay = _aligned, 0.0
                    else:
                        _aligned = None
                try:
                    if mux_audio_into_video(
                        clip_path, wav,
                        audio_delay_seconds=_delay,
                    ):
                        # The applied delay is lead + the RTSP connect
                        # time; logging lead alone understated it by
                        # exactly the amount you'd be hunting for when
                        # a clap lands off its frame.
                        log.info(
                            "copy: audio muxed in (delay=%.2fs%s)",
                            _delay,
                            (" = preroll %.2fs + connect %.2fs"
                             % (lead, audio.lead_seconds)) if not _aligned
                            else (" — the %.2fs of preroll and connect is "
                                  "silence in the file now, and the %d "
                                  "hole(s) the video closed over have been "
                                  "taken out of the sound too"
                                  % (lead + audio.lead_seconds, len(_gaps))),
                        )
                        res["bytes"] = clip_path.stat().st_size
                except Exception as exc:  # noqa: BLE001
                    log.warning("copy: muxing audio failed (%s) — uploading "
                                "the silent clip", exc)
                finally:
                    if _aligned is not None:
                        Path(_aligned).unlink(missing_ok=True)

        self._extracted += 1
        self._last = {
            "ok": True, "at": time.time(),
            "seconds": res["seconds"], "bytes": res["bytes"],
            "took": res["took"], "segments": res["segments"],
            "missing_seconds": res.get("missing_seconds", 0),
            "span_seconds": res.get("span_seconds"),
            "reason": reason,
        }
        log.info(
            "copy: session=%s cut %.1fs of video (%.1f MB) from %d segments "
            "in %.2fs — asked for %.1fs%s (%s)",
            session_id, res["seconds"], res["bytes"] / 1e6, res["segments"],
            res["took"], (t_end - t_start),
            (f", {res['missing_seconds']}s MISSING from the span"
             if res.get("missing_seconds") else ""),
            reason,
        )

        if up is not None:
            # real_fps is None ON PURPOSE. Re-clocking exists because the
            # decode path stamps a rate it guessed and then fills gaps to
            # match; these frames carry the camera's own timestamps and
            # were never re-timed, so there is nothing to correct.
            # precompressed likewise: this IS the camera's encode.
            sent = self._enqueue_swings(
                runner, up, session_id, clip_path, res, t_trigger,
                sightings=sightings)
            if not sent:
                up.enqueue(
                    session_id, clip_path, res["start"],
                    real_fps=None, precompressed=True,
                    gaps=res.get("gaps"),
                )
        return reason

    # ---- audio-triggered cuts -------------------------------------------

    def cut_at_impact(self, runner, impact_ts: float, *,
                      before_sec: float, after_sec: float,
                      clock_offset_sec=None, detail=None) -> Optional[str]:
        """Cut a swing the microphone already heard. Session id, or None.

        BACKWARDS, WHICH IS THE POINT. A dwell says "somebody is here,
        start recording"; a crack says "the ball has already gone".
        Nothing can be started in time for that, so both rings are read
        backwards instead -- which is what a ring is for, and why this
        is a cut rather than a recording.

        The event is registered WITH the impact instant, so the paired
        green does the same thing to its own ring rather than starting
        a recorder it is seconds too late to start.

        Returns None on any failure, having uploaded nothing. The dwell
        is still running and still records; this adds clips, and a
        failure here costs a swing nothing.
        """
        t0 = float(impact_ts) - float(before_sec)
        t1 = float(impact_ts) + float(after_sec)
        first, last = self.ring.span()
        if first is None or t0 < first or t1 > last:
            log.info("copy: impact at %.1f needs %.1f..%.1f and the ring "
                     "holds %s..%s — not cutting", impact_ts, t0, t1,
                     first, last)
            return None

        session_id = str(uuid.uuid4())
        clip_path = self.clips_dir / f"{session_id}.mp4"
        res = self.ring.extract(t0, t1, clip_path)
        if not res.get("ok"):
            log.warning("copy: could not cut the impact at %.1f (%s)",
                        impact_ts, res.get("why"))
            return None

        # Audio for exactly the span the video actually covers. From
        # the ring, so there is no connect to measure and no pad to get
        # wrong -- see RingAudioRecorder.
        ring = getattr(getattr(runner, "_audio_trigger", None), "ring", None)
        if ring is not None and not self.keep_audio:
            from .audiocap import RingAudioRecorder
            _wav = clip_path.with_suffix(".ring.wav")
            try:
                if RingAudioRecorder(ring).extract_span(
                        float(res["start"]), float(res["end"]), _wav):
                    mux_audio_into_video(clip_path, _wav,
                                         audio_delay_seconds=0.0)
            except Exception as exc:  # noqa: BLE001
                log.warning("copy: ring audio failed (%s) — silent clip", exc)
            finally:
                _wav.unlink(missing_ok=True)

        _verdict = None
        _vconf = _vreason = _vwhy = None
        _t = getattr(runner, "_audio_trigger", None)
        if _t is not None and getattr(_t, "verify", False):
            # ASKED IS NOT ANSWERED. Recording only the answer makes
            # "nobody asked" and "asked, and nothing came back" the
            # same absent field on the event, and those call for
            # opposite fixes: turn verify on, or find out why the
            # judge could not be reached. The flag goes down before
            # the attempt so it survives anything the attempt raises.
            if detail is not None:
                detail["verdict_asked"] = True
            try:
                from . import swingheat, swingjudge
                _crop = swingheat.zone_crop(
                    getattr(runner, "roi", None), tee_roi.boxes)
                _zspan = swingheat.zone_span(
                    getattr(runner, "roi", None), tee_roi.boxes)
                _meta: dict = {}
                _strip = clip_path.with_suffix(".frames.jpg")
                _stance0 = (detail or {}).get("stance")
                _img = swingheat.build(
                    clip_path, float(impact_ts) - float(res["start"]),
                    before_sec=_t.verify_window_sec,
                    after_sec=_t.verify_window_sec,
                    crop=_crop,
                    meta=_meta, frames_out=_strip,
                    prefer_xy=_stance0,
                    prefer_span=_zspan,
                )
                # WHAT THE PICTURE ACTUALLY CONTAINS, before anyone is
                # asked about it. On 5 Nov the judge called a 150x199
                # near-square mass a golfer with a club, 837 px from
                # the only person the detector saw -- and on 6 Nov, of
                # 29 accepted clips the operator read most as not
                # swings. A tape measure answers that question for
                # nothing; a judge call costs ~13s on a cellular link
                # and has been answering it wrong.
                _geo = _meta.get("geo") or {}
                _stance = (detail or {}).get("stance")
                _pre = swingjudge.prejudge(_geo, _stance)
                if detail is not None:
                    _m = _geo.get("main") or {}
                    detail["heat_blob"] = (
                        [_m.get("w"), _m.get("h"), _m.get("aspect")]
                        if _m else None)
                    if not _pre["ask"]:
                        detail["refused_by"] = _pre["why"][:160]
                if _img is not None and not _pre["ask"]:
                    # NOT ASKED, AND COUNTED AS A NO. The clip is
                    # parked like any other refusal below, so a gate
                    # that turns out to be wrong costs a review rather
                    # than the footage.
                    _verdict = False
                    _vreason = _pre["why"]
                    _vconf = "gate"
                    log.info("copy: not asking the judge about %s — %s",
                             session_id, _pre["why"])
                    _img.unlink(missing_ok=True)
                    _strip.unlink(missing_ok=True)
                elif _img is not None:
                    # THE SIX RAW FRAMES, AND THE SERVER DOES THE
                    # REST. This agent no longer decides who is on the
                    # tee, which of them is hitting, where to crop or
                    # what the ball did -- all of that lived here AND
                    # in tracer.swing_heat_check, held in step by
                    # hand, and drifted anyway. Now it cuts, it
                    # accumulates the heat, and it posts both cropped
                    # to the trigger zone. See
                    # backend/app/services/swinganalysis.
                    _shots = []
                    try:
                        if _crop:
                            _shots = swingheat.zone_frames(
                                clip_path,
                                float(impact_ts) - float(res["start"]),
                                _crop, swingheat.AUDIO2_OFFSETS_SEC)
                    except Exception as _sx:  # noqa: BLE001
                        log.debug("copy: could not cut raw frames (%s)", _sx)
                    _v = runner.client.verify_swing(
                        _img, frames_path=(_strip if _strip.exists()
                                           else None),
                        shots=_shots, crop=_crop,
                        zones=swingheat.zone_boxes(
                            getattr(runner, "roi", None), tee_roi.boxes),
                        geo=_meta.get("geo"),
                        ratio=(detail or {}).get("ratio"),
                        attack_ms=(detail or {}).get("attack_ms"),
                        # WHICH EVENT THIS IS, so the server can keep
                        # what it works out here for the produce. It
                        # finds the golfer, crops to them and measures
                        # the ball at rest in order to answer us, and
                        # without this the produce re-derives all
                        # three from the uploaded clip minutes later.
                        session_id=session_id)
                    _verdict = _v.get("is_swing")
                    _vconf, _vreason = _v.get("confidence"), _v.get("reason")
                    # WHEN THE TWO JUDGES CONTRADICT EACH OTHER, THE
                    # MICROPHONE DECIDES. The backend asks both the
                    # heat map and the four frames and returns both
                    # answers; `is_swing` is the frames one, which is
                    # what a rig that knows nothing about the pair
                    # keeps using. A split is the informative case and
                    # the x-ratio is the one piece of evidence neither
                    # judge can see -- and it never leaves this
                    # machine, which is why the tie is broken here and
                    # not on the server. See swingjudge.tiebreak.
                    #
                    # A backend too old to send the pair leaves both
                    # None, which tiebreak reads as "no opinion" rather
                    # than a contradiction, so nothing changes.
                    # UNLESS THE SERVER ALREADY DECIDED. When it
                    # sends `decided_by` it ran the whole pipeline --
                    # both judges, the ball, and the majority between
                    # all three -- and re-running a two-way tie-break
                    # here would overturn that majority with the ball
                    # left out of it. The rig only arbitrates for a
                    # backend that did not.
                    _served = _v.get("decided_by") is not None
                    _tb = ({"split": False, "is_swing": None,
                            "why": "the server decided"} if _served
                           else swingjudge.tiebreak(
                               _v.get("heat_is_swing"),
                               _v.get("frames_is_swing"),
                               (detail or {}).get("ratio")))
                    if detail is not None:
                        detail["verdict_heat"] = _v.get("heat_is_swing")
                        detail["verdict_frames"] = _v.get("frames_is_swing")
                        # WHAT THE SERVER SAW AND HOW IT DECIDED, so a
                        # verdict can be argued with from the event
                        # alone, without going back for the pictures.
                        for _k in ("ball_left", "ball_why",
                                   "picked_front", "decided_by"):
                            if _v.get(_k) is not None:
                                detail[_k] = (str(_v[_k])[:200]
                                              if isinstance(_v[_k], str)
                                              else _v[_k])
                    if _tb["split"]:
                        _verdict = _tb["is_swing"]
                        # "tiebreak" ON PURPOSE: postjudge below
                        # narrows HEDGED yeses on quiet strikes, and a
                        # verdict the ratio has just decided is not a
                        # hedge for it to second-guess.
                        _vconf, _vreason = "tiebreak", _tb["why"]
                        if detail is not None:
                            detail["tiebreak"] = _tb["why"][:200]
                        log.info("copy: the judges split on %s — %s",
                                 session_id, _tb["why"])
                    # AND A HEDGED YES NEEDS THE MICROPHONE BEHIND IT.
                    # Eleven of those 29 accepted clips were between
                    # x4.1 and x5.0 against a x4.0 gate; a medium
                    # verdict on a barely-audible strike is two weak
                    # signals being counted as one strong one.
                    # SAME REASON. postjudge narrows a HEDGED yes
                    # against the x-ratio, and a verdict the server
                    # reached by majority -- or by that same ratio --
                    # is not a hedge for it to second-guess.
                    _post = ({"keep": True, "why": "the server decided"}
                             if _served else swingjudge.postjudge(
                                 _verdict, _vconf,
                                 (detail or {}).get("ratio"),
                                 getattr(_t, "min_ratio", None)))
                    if not _post["keep"]:
                        log.info("copy: overruling the judge on %s — %s",
                                 session_id, _post["why"])
                        if detail is not None:
                            detail["refused_by"] = _post["why"][:160]
                        _verdict = False
                        _vreason = _post["why"]
                    if detail is not None:
                        # THE PICTURE AND THE INSTANT IT WAS BUILT FROM.
                        # Test Cut re-derives the impact from the cut
                        # clip and can land somewhere else entirely;
                        # without this number the two composites cannot
                        # be compared, only their verdicts, which is how
                        # a disagreement becomes unarguable.
                        if _v.get("image"):
                            detail["verdict_image"] = str(_v["image"])[:120]
                        detail["verdict_at_sec"] = round(
                            float(impact_ts) - float(res["start"]), 2)
                    log.info("copy: swing check on %s — %s (%s) %s%s",
                             session_id,
                             {True: "SWING", False: "not a swing"}.get(
                                 _verdict, "could not tell"),
                             _vconf or "-", _vreason or "",
                             " [+frames]" if _strip.exists() else "")
                    _img.unlink(missing_ok=True)
                    _strip.unlink(missing_ok=True)
                    if _verdict is None:
                        _vwhy = _vreason or "no answer"
                else:
                    _vwhy = "no composite"
                    log.info("copy: no composite for %s — uploading unjudged",
                             session_id)
            except Exception as exc:  # noqa: BLE001
                _vwhy = "check failed: %s" % (exc,)
                log.warning("copy: swing check failed (%s) — uploading", exc)
            if _verdict is False and _t.verify_drops:
                # SPOOLED, NOT DELETED, while this is young. A verdict
                # that is wrong costs a swing, and the cheapest
                # insurance against finding that out too late is the
                # clip still being on the card.
                _kept = _keep_refused(self.clips_dir, clip_path)
                log.info("copy: NOT UPLOADING %s — judged not a swing (%s). "
                         "%s", session_id, _vreason or "no reason",
                         ("Kept as %s" % _kept) if _kept else "Clip removed")
                if detail is not None:
                    detail["verdict"] = False
                return None
        if detail is not None and _verdict is not None:
            detail["verdict"] = bool(_verdict)
            detail["verdict_confidence"] = _vconf
            detail["verdict_reason"] = _vreason
        elif detail is not None and _vwhy:
            # Capped: this rides on the one request a swing cannot
            # afford to lose, and an exception's text has no bound.
            detail["verdict_why"] = str(_vwhy)[:200]

        # A WAGGLE IS A SWING TO THE JUDGE. A golfer waggles, takes a
        # practice swing, then hits, and all three paint the compact
        # figure and thin plume the judge is looking for -- so a sound
        # that coincides with one of the first two is enough to cut
        # on, and the first candidate used to be the only entrant:
        # the refractory closed the ears behind it before the real
        # strike arrived. Event 1492: waggle at 4.85s judged a swing
        # with MEDIUM confidence, the strike at 10.46s judged one with
        # HIGH, and the strike was never cut at all.
        #
        # So a confirmed swing opens a window instead of ending one.
        _hold = (float(getattr(_t, "pick_best_sec", 0.0) or 0.0)
                 if (_verdict is True and _t is not None) else 0.0)
        if _hold > 0:
            return self._hold_candidate(
                runner, session_id, clip_path, impact_ts, clock_offset_sec,
                detail, res, _vconf, _hold)
        return self._ship_impact(
            runner, session_id, clip_path, impact_ts, clock_offset_sec,
            detail, res, confirmed=(_verdict is True))

    def _hold_candidate(self, runner, session_id, clip_path, impact_ts,
                        clock_offset_sec, detail, res, conf, hold_sec):
        """Keep this confirmed swing; ship the best one when time is up.

        A STRONGER CANDIDATE REPLACES THE HELD ONE: higher confidence
        from the judge, or -- where the judge rated them the same --
        a louder strike. See `_swing_strength` for why loudness is the
        tiebreak and why it is safe here when `min_separation_sec`
        was not. An exact tie on both keeps the FIRST, because a
        golfer lowering his follow-through paints the same
        figure-and-plume and arrives AFTER the strike.

        TWO MOMENTS, NOT TWO CLOCKS. Both are Unix timestamps off
        the same `time.time()`; what differs is the event each one
        marks -- when the ball was STRUCK, and when the cut came off
        the queue. They are the same number on an idle rig and minutes
        apart on a busy one, which is why using the wrong one cost a
        round of swings and looked like nothing at all in testing.

        WHICH CANDIDATES CONTEST is a question about the GOLFER, so it
        is asked in IMPACT time: a waggle, a practice swing and the
        strike are seconds apart at the tee, and that is true however
        long the cut queue took to get to them. It used to be asked in
        WALL time -- `time.time() + hold_sec` at the moment the cut was
        processed -- and a queue running behind flushes a backlog far
        faster than real time. Nine cuts came off the queue in eight
        seconds carrying impacts that spanned two minutes of golf;
        every one of them landed in one 12s window, four were allowed
        in, and the rest were parked as rehearsals for a swing they had
        nothing to do with. Five separate swings, one event.

        WHEN TO SHIP stays in WALL time, because shipping is a thing
        that happens in the world and the deadline is really "nothing
        else has turned up". It needs no backlog arithmetic: a cut
        whose impact falls outside the held window ends that window on
        the spot -- impacts arrive from the queue in order, so a later
        one proves no earlier one is still coming -- and the held swing
        ships then and there. The wall deadline is only what closes a
        window that never got a successor at all.
        """
        cand = {
            "session_id": session_id, "clip_path": clip_path,
            "impact_ts": float(impact_ts),
            "clock_offset_sec": clock_offset_sec, "detail": detail,
            "res": res, "conf": conf,
            "rank": _swing_strength(conf, detail),
            # THE DEADLINE BELONGS TO THE WINDOW, not to its current
            # leader: a late challenger must not be able to extend it
            # indefinitely and sit on a swing that should have shipped.
            # Both deadlines are inherited by the winner below, for the
            # same reason.
            "until": time.time() + float(hold_sec),
            # THE LAST IMPACT THAT STILL BELONGS TO THIS SWING. See the
            # docstring: this is the one the contest is decided on.
            "until_impact": float(impact_ts) + float(hold_sec),
            "entrants": 1,
        }
        # DECIDED UNDER THE LOCK, ACTED ON OUTSIDE IT. Parking moves a
        # file and shipping is an upload; neither may be done while
        # holding a lock the cut queue's next job wants. So the whole
        # contest is settled here and the two slow verbs are handed out
        # as `_park_me` and `_ship`.
        _park_me = None
        _ship = None
        with self._held_lock:
            held = self._held
            if held is None:
                self._held = cand
                log.info("copy: HOLDING %s (%s) for %.0fs — looking for a "
                         "better swing before spending the link",
                         session_id, conf or "no confidence", hold_sec)
                return None

            # A DIFFERENT SWING, NOT A CHALLENGER. Its impact is past
            # everything this window can still account for, so the
            # contest is over and the held swing has won it. Ship that
            # one and hold this one, each with its own window: nothing
            # is parked, because neither was a rehearsal for the other.
            if float(impact_ts) > held["until_impact"]:
                # SHIPPED BY THE TAIL, NOT HERE. `_ship_one` uploads,
                # and the lock this is holding is the one the cut
                # queue's next job wants -- which is the whole reason
                # the two slow verbs are handed out rather than done.
                log.info(
                    "copy: %s is a separate swing — its impact is %.1fs "
                    "past the window held by %s, so that one ships now "
                    "(best of %d) and this one starts a fresh window",
                    session_id, float(impact_ts) - held["until_impact"],
                    held["session_id"], held["entrants"])
                _ship, self._held = held, cand
            else:
                cand["until"] = held["until"]
                cand["until_impact"] = held["until_impact"]
                cand["entrants"] = held["entrants"] + 1
                # WHY IT WON OR LOST, in the numbers that decided it.
                # "beats held" said nothing about whether the judge or
                # the microphone separated them, and the whole point of
                # the tiebreak is that those are different events.
                _how = "%s x%.1f vs %s x%.1f" % (
                    conf or "no confidence", cand["rank"][1],
                    held["conf"] or "no confidence", held["rank"][1])
                if cand["entrants"] > _PICK_BEST_MAX_ENTRANTS:
                    # Enough. Ship the leader now and let the refractory
                    # it starts quieten whatever else is making this
                    # noise.
                    log.info("copy: %d candidates in one window — "
                             "shipping %s and closing it",
                             cand["entrants"], held["session_id"])
                    _park_me, _ship, self._held = cand, held, None
                elif cand["rank"] > held["rank"]:
                    log.info("copy: %s beats held %s (%s) — the earlier "
                             "one was the rehearsal", session_id,
                             held["session_id"], _how)
                    _park_me, self._held = held, cand
                else:
                    log.info("copy: %s does not beat held %s (%s) — "
                             "parked", session_id, held["session_id"], _how)
                    _park_me = cand
                    self._held["entrants"] = cand["entrants"]
        if _park_me is not None:
            self._park(_park_me)
        if _ship is not None:
            return self._ship_one(runner, _ship)
        return None

    def _park(self, cand):
        """Set a losing candidate aside on the card, never delete it.

        A pick that is wrong costs the swing, and the clip still being
        here is the cheapest insurance -- the same reason a refused
        clip is parked rather than removed. Same directory, same
        sweeper.
        """
        try:
            _kept = _keep_refused(self.clips_dir, cand["clip_path"])
            log.info("copy: not uploading %s — a better swing was found "
                     "in the same window. %s", cand["session_id"],
                     ("Kept as %s" % _kept) if _kept else "Clip removed")
        except Exception as exc:  # noqa: BLE001
            log.warning("copy: could not park %s (%s)",
                        cand["session_id"], exc)

    def _flush_held(self, runner):
        """Ship whatever is holding. Returns its session id, or None."""
        with self._held_lock:
            cand, self._held = self._held, None
        return self._ship_one(runner, cand)

    def _ship_one(self, runner, cand):
        """Ship a candidate already taken out of `_held`, or nothing.

        TAKEN OUT FIRST, DELIBERATELY. Every caller swaps the
        candidate out under the lock and then calls this, so two
        threads racing to flush the same window cannot both ship it --
        the loser gets None. Before the lock existed that race
        registered one swing as two events.
        """
        if cand is None:
            return None
        # Only a confirmed swing is ever held, so shipping one always
        # starts the quiet period.
        return self._ship_impact(
            runner, cand["session_id"], cand["clip_path"], cand["impact_ts"],
            cand["clock_offset_sec"], cand["detail"], cand["res"],
            confirmed=True)

    def ship_held_now(self, runner):
        """Ship the held swing immediately, window or no window.

        FOR SWITCHING THE EARS OFF, and nothing else. A candidate
        waiting out its contest can only be beaten by another strike,
        and there are about to be none -- so waiting out the rest of
        the window buys nothing and leaves a clip sitting on the card
        for twelve seconds after the operator asked for it.

        `flush_pick_best` deliberately refuses before the deadline,
        which is right while the ears are open and was WRONG here: the
        switch-off path called it believing it shipped, and so a swing
        heard a second before the switch was never uploaded at all.
        """
        return self._flush_held(runner)

    def flush_pick_best(self, runner, now=None):
        """Ship a held swing once its window has closed.

        DRIVEN FROM THE CUT QUEUE'S WORKER -- after every job and on
        every idle tick, so the window closes on schedule whether or
        not another strike arrives. It used to be driven from the
        detection loop, which is also where the ship's /event-trigger
        round trip was paid; see cutqueue for why that moved.

        Nothing else would ever call it, and a swing that is held and
        never shipped is worse than one that was never held: the clip
        is on the card and nobody is waiting for it.
        """
        _now = now if now is not None else time.time()
        with self._held_lock:
            cand = self._held
            if cand is None or _now < cand["until"]:
                return None
            self._held = None
        log.info("copy: window closed — shipping %s (%s), best of %d",
                 cand["session_id"], cand["conf"] or "no confidence",
                 cand["entrants"])
        return self._ship_one(runner, cand)

    def _ship_impact(self, runner, session_id, clip_path, impact_ts,
                     clock_offset_sec, detail, res, confirmed=False):
        """Register the event and hand the clip to the uploader.

        SPLIT OUT so a held candidate can be shipped later by
        flush_pick_best without a second copy of this, which is the
        one place where getting the ORDER wrong strands the green
        half for ever.
        """
        # REGISTER ONLY ONCE IT IS WORTH REGISTERING -- the verdict
        # above has already run, because registration wakes the green
        # and a clip refused afterwards would leave an event with a
        # green half and no tee half for ever.
        #
        # Register before UPLOADING, so the green hears about it while
        # its own ring still holds the flight. Registration failing is
        # not fatal: the uploader's _recover_lost_event picks the
        # session up when the link returns, and the tee half survives
        # even though the green half cannot.
        _ack = None
        try:
            _ack = runner.client.event_trigger(
                session_id, impact_at=float(impact_ts),
                clock_offset_sec=clock_offset_sec, detail=detail) or {}
        except Exception as exc:  # noqa: BLE001
            log.warning("copy: could not register the impact event (%s) — "
                        "the clip will be recovered later, but the green "
                        "half is lost", exc)

        # A REFUSAL IS NOT A FAILURE, and this path could not tell them
        # apart because it threw the answer away.
        #
        # An EXCEPTION above means the backend was not reached, and the
        # clip goes up regardless: _recover_lost_event registers the
        # session when the link returns, which is the whole reason the
        # upload does not wait on registration. But an ANSWER saying
        # `triggering_disabled` is the operator having switched this
        # mechanism off, and spending a minute pushing 6 MB up a modem
        # for an event the backend has already declined to create is
        # exactly what they turned it off to stop.
        #
        # The dwell side has read this ack for a while -- "nothing is
        # recorded and nothing is uploaded" -- and the audio side never
        # did, so the two halves of the same switch behaved differently
        # on the same rig.
        if isinstance(_ack, dict) and _ack.get("triggering_disabled"):
            log.info(
                "copy: session=%s not uploaded — the backend declined the "
                "trigger (%s). Nothing is recorded and nothing is sent.",
                session_id,
                _ack.get("trigger_mechanism_disabled")
                or "triggering is paused for this camera",
            )
            clip_path.unlink(missing_ok=True)
            return None

        up = getattr(runner, "uploader", None)
        if up is None:
            clip_path.unlink(missing_ok=True)
            return None
        up.enqueue(session_id, clip_path, res["start"],
                   real_fps=None, precompressed=True,
                   gaps=res.get("gaps"))
        # AND NOW GO QUIET -- but ONLY for a confirmed swing. The
        # refractory starts when the swing SHIPS rather than when the
        # first candidate was confirmed, because starting it earlier is
        # exactly what stopped the real strike on event 1492 from ever
        # being cut. Moving it here must not also hand the quiet period
        # to a clip that merely uploaded: "could not tell" is not "yes",
        # and a verdict that could not be had must never close the ears.
        _t = getattr(runner, "_audio_trigger", None)
        if confirmed and _t is not None:
            try:
                _t.note_swing(float(impact_ts))
            except Exception:  # noqa: BLE001
                pass
        log.info(
            "copy: IMPACT CUT session=%s — %.1fs (%.1f MB) around the "
            "impact at %.3f", session_id, res["seconds"],
            res["bytes"] / 1e6, impact_ts,
        )
        return session_id

    # ---- swing selection -----------------------------------------------

    def _enqueue_swings(self, runner, up, session_id, clip_path, res,
                        t_trigger, *, sightings=_UNSET) -> int:
        """Upload only the swings. Returns how many clips were sent.

        ZERO MEANS "SEND THE WHOLE THING", and every failure path
        returns zero. That is the whole safety story: this can decline,
        it can throw, ffmpeg can refuse, the tracker can be absent —
        and the caller still uploads the session exactly as it did
        before. Nothing here can lose a swing that was recorded; the
        worst it can do is fail to save bandwidth.

        Why selection is worth the trouble: a 120 s session at 4000
        kbps is 60 MB, eleven minutes on a link that re-enumerates
        every couple of minutes, and it usually does not finish. The
        same session as two 13.5 s cuts is 6.75 MB each, about seventy
        seconds, and those fit between the drops. The win is not the
        byte count — it is landing inside the gap.
        """
        tracker = getattr(runner, "motion", None)
        if tracker is None:
            return 0
        try:
            clip_start = float(res["start"])
            clip_secs = float(res["seconds"])
            times, motion = tracker.span(clip_start, clip_start + clip_secs)
            if len(times) < 10:
                log.info("copy: only %d motion samples for session=%s — "
                         "uploading the session whole", len(times), session_id)
                return 0

            # None and [] MEAN DIFFERENT THINGS and must not be
            # conflated. None is "no detector ran" -> do not gate, or a
            # green camera would reject every swing. [] is "the
            # detector ran and saw nobody" -> gate, and the session
            # falls back to uploading whole. Writing `if people else
            # None` collapsed the two and let cloud movement through on
            # a camera with no golfer in it.
            # PREFER THE SNAPSHOT the caller took on its own thread;
            # see record_and_upload on why reading the live deque from
            # the cut queue's worker is not safe. _UNSET means nobody
            # offered one, which is the inline callers, and reading it
            # here is what they have always done.
            if sightings is _UNSET:
                _s = getattr(runner, "_person_seen_at", None)
                seen = None if _s is None else tee_roi.seen_times(_s)
            else:
                seen = sightings
            people = (None if seen is None
                      else [t - clip_start for t in seen])

            dbg: dict = {}
            windows = merge_windows(find_swings(
                times, motion, duration_sec=clip_secs, person_times=people,
                debug=dbg))
            if not windows:
                # SAY HOW CLOSE IT CAME. "No swing found" is the same
                # message whether the best peak was 3.9 against a 4.0
                # threshold or 1.1 against it, and those are different
                # problems with different fixes -- one is a number to
                # lower, the other is a camera to re-aim.
                log.info(
                    "copy: no swing found in %.0fs for session=%s — "
                    "uploading whole (nothing is discarded). Best peak was "
                    "%.2f at t=%.1fs against a threshold of %.1f; %d "
                    "sample(s) cleared it, %d rejected for nobody in the "
                    "ROI (%s sighting(s) to check against), %d for "
                    "too wide a burst%s. %d samples at %.1f Hz.",
                    clip_secs, session_id, dbg.get("best_ratio", 0),
                    dbg.get("best_at") or -1, dbg.get("min_ratio", 0),
                    dbg.get("above_threshold", 0),
                    dbg.get("rejected_no_person", 0),
                    ("gate off" if dbg.get("n_person_times") is None
                     else dbg.get("n_person_times")),
                    dbg.get("rejected_too_wide", 0),
                    (" (widest %.1fs)" % dbg["widest_rejected_sec"]
                     if dbg.get("widest_rejected_sec") else ""),
                    dbg.get("samples", 0), dbg.get("rate_hz", 0),
                )
                return 0

            cov = coverage_fraction(windows, clip_secs)
            if cov >= _CUT_WORTH_IT_BELOW:
                log.info("copy: %d swing(s) cover %.0f%% of session=%s — "
                         "cutting would not save anything, uploading whole",
                         len(windows), cov * 100, session_id)
                return 0

            # CUT EVERYTHING FIRST, ENQUEUE NOTHING UNTIL ALL OF IT
            # WORKED. An enqueue cannot be taken back: handing the
            # uploader a clip and then deciding to send the whole
            # session instead means the backend receives both, and the
            # cut file gets deleted out from under a worker that is
            # about to read it. So the two phases stay separate.
            cuts = []
            for n, w in enumerate(windows, 1):
                dst = clip_path.with_name(
                    "%s-sw%d%s" % (clip_path.stem, n, clip_path.suffix))
                if not _subcut(clip_path, dst, w["start_sec"], w["end_sec"]):
                    break
                cuts.append((n, w, dst))

            if len(cuts) < len(windows):
                # A partial set silently loses the swings whose cuts
                # did not make it. Throw the lot away and let the
                # caller send the session whole.
                log.warning("copy: only %d of %d cuts succeeded for "
                            "session=%s — uploading whole instead so no "
                            "swing is lost", len(cuts), len(windows),
                            session_id)
                for _, _, dst in cuts:
                    dst.unlink(missing_ok=True)
                return 0

            _gaps = res.get("gaps")
            for n, w, dst in cuts:
                # Each cut is its own session for the backend, derived
                # from the parent so the two can be matched up later.
                #
                # THROUGH THE HOLES, NOT OVER THEM. `w["start_sec"]` is
                # an offset into the PARENT file, and the parent has
                # already closed over every segment the ring dropped --
                # so `clip_start + start_sec` names an instant EARLIER
                # than this cut's real first frame, by everything
                # missing before it. That stamp is the one the backend
                # differences to get the tee->green delta, so the error
                # does not stay in this clip: it lands in the
                # dual-camera cut, where a hole on one camera and not
                # the other walks the green clip off the strike.
                up.enqueue("%s-s%d" % (session_id, n), dst,
                           clip_start + wall_offset(w["start_sec"], _gaps),
                           real_fps=None, precompressed=True,
                           gaps=slice_gaps(_gaps, w["start_sec"],
                                           w["end_sec"]))
                log.info(
                    "copy: swing %d/%d of session=%s — %.1f-%.1fs "
                    "(%.1fs, %.1f MB, ratio %.1f, %s)",
                    n, len(windows), session_id, w["start_sec"],
                    w["end_sec"], w["end_sec"] - w["start_sec"],
                    dst.stat().st_size / 1e6, w["ratio"], w["confidence"],
                )

            log.info("copy: session=%s sent as %d swing clip(s), %.0f%% of "
                     "the footage — %.0f%% less to upload",
                     session_id, len(cuts), cov * 100, (1 - cov) * 100)
            clip_path.unlink(missing_ok=True)
            return len(cuts)
        except Exception as exc:  # noqa: BLE001
            log.warning("copy: swing selection failed for session=%s (%s) — "
                        "uploading the session whole", session_id, exc)
            return 0
