"""Video compression for email delivery.

Real iPhone / GoPro footage is 30-100+ MB and gets rejected by every major
email provider. We transcode each uploaded clip down to a target file size
so it fits as an attachment.

Targets ~12MB (well below the ~22MB cap for SendGrid + Gmail). Uses ffmpeg
with bitrate-mode H.264 + AAC at 720p max width. Single-pass; if ffmpeg
isn't available the original file is left untouched.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Optional

log = logging.getLogger("teevision.video")

DEFAULT_TARGET_MB = 5
AUDIO_KBPS = 96

# ── HOW HARD EACH GENERATION SQUEEZES ──────────────────────────────
#
# NONE OF THESE ENCODES SET A QUALITY AT ALL, so every one of them ran
# at x264's default CRF 23 -- and a produced clip is FOUR generations:
# the tracer render, the green cut, the composite, then the distance
# plate and the intro overlay in place. 23 is a reasonable number for
# one encode and a poor one for a stack of them, because each pass
# re-compresses the previous pass's artifacts rather than the picture.
#
# TWO NUMBERS, BECAUSE THE GENERATIONS ARE NOT ALIKE. An intermediate
# is never looked at; its only job is to hand the next stage something
# clean, so it is encoded near-transparently and the compounding
# stops. Only the LAST encode decides what the clip looks like, and
# that is where a delivery-sized number belongs. Squeezing the
# intermediates buys bytes nobody keeps and costs quality everybody
# sees.
# ── HOW ffmpeg IS INVOKED, FROM ONE PLACE ─────────────────────
#
# Every encode below named its own preset and none named a thread
# count, so the production box ran sixteen x264 threads inside a
# one-core quota, at a preset chosen for a stage that has since
# been joined by three others. See `encode`: an intermediate is
# deleted minutes later and a final is served, and they are not
# the same job.
from .encode import AUDIO as _AUD
from .encode import codec_threads as _enc_thr
from .encode import profile as _profile
from .encode import thread_args as _thr
from .encode import video_args as _venc

H264_CRF_INTERMEDIATE = 18
H264_CRF_FINAL = 20
MAX_VIDEO_KBPS = 4000  # cap so short clips don't waste bytes
MIN_VIDEO_KBPS = 220   # floor so we don't produce unwatchable garbage

# ── Impact-clip pacing ────────────────────────────────────────────────────────
# These constants define the cut structure for every produced clip.
# Adjust per round via constant edits; each can also be overridden
# at call-time via the corresponding kwargs on splice_impact_clip.
#
# Dual-camera output (12 s at defaults):
#   [← BEFORE_IMPACT →|impact|← TEE_AFTER →||←── GREEN_AFTER ──→]
#   |       TEE video + uninterrupted TEE audio                   |
#                                          | GREEN video          |
#
# Tee-only fallback (9 s at defaults):
#   [← BEFORE_IMPACT →|impact|←──── TEE_ONLY_AFTER ────→]
CLIP_SECONDS_BEFORE_IMPACT: float = 3.0       # tee footage before the impact
CLIP_SECONDS_TEE_AFTER_IMPACT: float = 3.0    # tee footage after impact (→ hard cut to green)
CLIP_SECONDS_GREEN_AFTER_CUT: float = 6.0     # green footage after the camera switch
CLIP_SECONDS_TEE_ONLY_AFTER_IMPACT: float = 6.0  # post-impact duration when green unavailable


# HOW FAR BACK A TWO-STAGE SEEK JUMPS. See `cut_segment`: it must
# exceed the source's GOP or the cheap pre-seek lands AFTER the frame
# wanted and the cut comes out early. Five seconds is well past any
# keyframe interval these cameras write, and the extra decode is five
# seconds of video instead of however many minutes into the recording
# the swing happened to be.
SEEK_PAD_SEC = 5.0


# HOW LITTLE FREE SPACE MEANS "DO NOT BOTHER". Deliberately small --
# this is not a retention policy and must not start refusing work on a
# disk the retention sweeper is still happy with (its floor is
# settings.clip_retention_min_free_gb). It is the point past which a
# cut is going to fail anyway, and failing before ffmpeg runs is the
# only way the operator gets told why in their own terms.
_CUT_MIN_FREE_BYTES = 250 * 1024 * 1024


def cut_segment(
    input_path: Path,
    output_path: Path,
    start_sec: float,
    end_sec: float,
    fast: bool = False,
    seek_pad_sec: float | None = None,
    why: "list | None" = None,
) -> bool:
    """Cut a [start_sec, end_sec] window out of input_path into a new MP4.

    Default mode is frame-accurate (`-ss` after `-i`) and re-encodes via
    H.264 + AAC so the output is normalized for downstream compression
    — slower but reliable on the few-minute scrubbed segments this is
    used for.

    `fast=True` switches to fast-seek + stream copy (`-ss` before `-i`,
    `-c copy`). The seek snaps to the nearest keyframe (usually within
    a GOP — ~0–2 s of the requested start), but the cut is 50–100×
    faster because no decode/re-encode happens. Use this for preview
    cuts where the operator is just eyeballing segmentation, not for
    deliverables.

    `seek_pad_sec` makes the accurate path FAST AS WELL, and is what
    you want whenever the cut is deep into a long recording.

    THE PROBLEM IT SOLVES. `-ss` after `-i` is accurate because
    ffmpeg DECODES THE FILE FROM THE BEGINNING and throws frames away
    until it reaches the start. Cutting 13 s at 1:47 into a recording
    therefore decodes 107 s of video to write 13 — per angle. On a
    few-minute scrubbed segment, which is what this was written for,
    that is invisible. On a request an operator is waiting on, it is
    the difference between two seconds and two minutes, and it gets
    worse the further into the recording they go.

    WHAT IT DOES. Two-stage seek: `-ss (start - pad)` BEFORE `-i` to
    jump to a keyframe cheaply, then `-ss pad` AFTER `-i` to walk the
    remaining `pad` seconds accurately. Output is frame-identical to
    the plain accurate path — only `pad` seconds are decoded wastefully
    instead of everything before the cut. The pad must exceed the
    source's GOP length or the pre-seek lands after the frame wanted;
    a few seconds is ample for camera footage. Ignored when the start
    is inside the pad, where the plain path is already cheap.
    """
    if not have_ffmpeg():
        log.warning("ffmpeg missing; cannot cut %s", input_path)
        return False
    duration = max(0.1, float(end_sec) - float(start_sec))
    # ── IS THERE ANYWHERE TO PUT IT? ──────────────────────────────
    #
    # ASKED BEFORE FFMPEG, because afterwards it is somebody else's
    # sentence about a file handle. A full disk is the single most
    # likely reason a cut fails on this deployment -- it is why the
    # retention service exists, it took the 20 GB disk down on
    # 2026-10-24, and it took the 42 GB one down on 2026-12-09, where
    # it reached the operator as "ffmpeg could not cut the tee angle"
    # on every clip they touched. The Storage card said "100% used"
    # the whole time, on a different page, and nothing connected the
    # two for them.
    #
    # ffmpeg's own "No space left on device" now comes back too (see
    # below), but it arrives as a half-written file and a line from
    # the muxer. This says it in the operator's terms, before any
    # work is done, and names the control that fixes it.
    try:
        _free = shutil.disk_usage(output_path.parent).free
    except OSError:
        _free = None
    if _free is not None and _free < _CUT_MIN_FREE_BYTES:
        msg = ("the disk is full: %.2f GB free. Clear space on the "
               "Storage card (Clear cached images first -- those are "
               "rebuilt on demand and cost nothing to lose) and try "
               "again." % (_free / 1e9))
        log.warning("refusing to cut %s: %s", input_path, msg)
        if why is not None:
            why.append(msg)
        return False
    if fast:
        # Fast seek: -ss before -i jumps to nearest keyframe without
        # decoding, then -c copy streams bytes through.
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error", *_thr(),
            "-ss", str(float(start_sec)),
            "-i", str(input_path),
            "-t", str(duration),
            "-c", "copy",
            "-movflags", "+faststart",
            str(output_path),
        ]
    else:
        _enc = [
            "-t", str(duration),
            # The produce cuts its green half with this and then
            # composites, plates and overlays on top of it -- an
            # intermediate, three times over.
            *_venc(),
            *_AUD,
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(output_path),
        ]
        _pad = float(seek_pad_sec or 0.0)
        if _pad > 0 and float(start_sec) > _pad:
            # Two-stage: cheap keyframe jump, then an accurate walk of
            # `_pad` seconds. See the docstring.
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error", *_thr(),
                "-ss", str(float(start_sec) - _pad),
                "-i", str(input_path),
                "-ss", str(_pad),
                *_enc,
            ]
        else:
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error", *_thr(),
                "-i", str(input_path),
                "-ss", str(float(start_sec)),
                *_enc,
            ]
    # ── WHY IT FAILED, KEPT ───────────────────────────────────────
    #
    # BOTH FAILURE PATHS USED TO THROW THE REASON AWAY. One logged the
    # command and the exit code, which says a cut failed and nothing
    # about why; ffmpeg's own sentence went to the server's stderr,
    # detached from the request that caused it. The other -- ffmpeg
    # exiting ZERO and writing an empty file, which is what a damaged
    # or half-uploaded source actually does -- returned False with no
    # log at all.
    #
    # The operator got "ffmpeg could not cut the tee angle" either
    # way. That sentence is a category, not a diagnosis: a source that
    # never finished uploading, a disk with nothing left on it and a
    # window past the end of the file are three different problems
    # with three different fixes, and this told them apart for nobody.
    # #2182, where the only honest answer to "why am I getting this
    # all of a sudden" was that the code had not kept it.
    #
    # `why` is an out-parameter because every one of the seventeen
    # callers reads this as a bool and must keep doing so. A caller
    # that wants the sentence passes a list; the rest are unchanged
    # and get it in the log either way.
    def _why(msg: str) -> None:
        log.warning("ffmpeg cut failed for %s (%.2f-%.2fs): %s",
                    input_path, float(start_sec), float(end_sec), msg)
        if why is not None:
            why.append(msg)

    try:
        r = subprocess.run(cmd, timeout=600, capture_output=True)
    except subprocess.TimeoutExpired:
        _why("ffmpeg timed out after 600s")
        output_path.unlink(missing_ok=True)
        return False
    _err = (r.stderr or b"").decode("utf-8", "replace").strip()
    if r.returncode != 0:
        # ffmpeg's LAST line is the one that names the cause; the
        # earlier ones are usually the demuxer narrating its way there.
        _last = _err.splitlines()[-1] if _err else ""
        _why(_last or ("ffmpeg exited %d with nothing to say"
                       % r.returncode))
        output_path.unlink(missing_ok=True)
        return False
    if not output_path.exists() or output_path.stat().st_size == 0:
        # EXIT ZERO AND AN EMPTY FILE. The shape this project keeps
        # being bitten by: a failure that reads like a result. Usually
        # a source whose data stops before the window asked for --
        # the container still declares its full length, so nothing
        # upstream notices -- or a full disk.
        _why(_err.splitlines()[-1] if _err else
             "ffmpeg wrote no frames and reported no error: the source "
             "probably has no data in this window (a short or damaged "
             "upload), or the disk is full")
        output_path.unlink(missing_ok=True)
        return False
    return True


class FrameWriter:
    """cv2.VideoWriter's interface, writing H.264 instead of mp4v.

    THE FIRST GENERATION WAS THE WORST ONE. Every renderer here wrote
    its frames with `cv2.VideoWriter(fourcc="mp4v")` -- MPEG-4 Part 2,
    a codec a generation behind H.264, through an OpenCV wrapper that
    exposes NO quality or bitrate setting at all. That file is
    generation 1 of a produced clip: the composite, the distance
    plate and the intro overlay all re-compress it afterwards, so
    every later stage was spending its bits on MPEG-4 ASP's blocking
    rather than on the picture. Grass and sky gradients under a
    tracer are exactly where that codec is weakest, and exactly what
    these clips are of.

    Raw BGR frames go down a pipe to ffmpeg, which encodes H.264 at a
    stated CRF. Same three methods the call sites already use --
    `isOpened`, `write`, `release` -- so nothing else had to change.

    IT FALLS BACK RATHER THAN FAILS. Without ffmpeg, or if the pipe
    will not open, this is the old cv2 writer again. A worse codec is
    a worse clip; no clip is a job the operator has to redo.

    `ok` is False if any frame was refused or ffmpeg exited non-zero,
    so a caller that cares can tell a finished file from a truncated
    one -- which the cv2 writer could never say.
    """

    def __init__(self, path, fps: float, size, crf: int | None = None,
                 preset: str | None = None):
        self.path = Path(path)
        self.width, self.height = int(size[0]), int(size[1])
        self.fps = float(fps) if fps and float(fps) > 0 else 30.0
        self.ok = True
        self._proc = None
        self._cv = None
        self._expect = self.height * self.width * 3
        # EVERY FILE THIS WRITES IS AN INTERMEDIATE. The tracer half
        # it produces is composited, plated and overlaid afterwards,
        # so three more encodes read it and none of its bytes survive.
        # Defaults come from `encode`; a caller that names a preset or
        # a CRF still gets what it asked for.
        # BY NAME, NOT BY POSITION. These were `_venc_args[3]` and
        # `[5]`; putting `-threads N` in front of that list made the
        # preset the thread count and the crf the preset, and the
        # render died on `int('ultrafast')`. A command line's order
        # belongs to ffmpeg.
        _pf = _profile(crf=None if crf is None else int(crf))
        _preset = preset or _pf["preset"]
        _crf = int(_pf["crf"])
        if self.width <= 0 or self.height <= 0:
            self.ok = False
            return
        if have_ffmpeg():
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error", *_thr(),
                "-f", "rawvideo", "-pix_fmt", "bgr24",
                "-s", "%dx%d" % (self.width, self.height),
                "-r", "%.6f" % self.fps,
                "-i", "-", "-an",
            ]
            # H.264 in yuv420p needs even dimensions, and these come
            # from whatever the source frame is. Cropping a stray odd
            # row is a pixel; letting ffmpeg refuse the encode is the
            # whole render.
            if self.width % 2 or self.height % 2:
                cmd += ["-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2"]
            cmd += [
                *_enc_thr(),
                "-c:v", "libx264", "-preset", _preset, "-crf", str(_crf),
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                str(self.path),
            ]
            try:
                self._proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            except Exception as exc:  # noqa: BLE001
                log.warning("FrameWriter: could not start ffmpeg for %s "
                            "(%s) — falling back to the cv2 writer",
                            self.path.name, exc)
                self._proc = None
        if self._proc is None:
            self._open_cv_fallback()

    def _open_cv_fallback(self) -> None:
        try:
            import cv2  # local: keeps this module importable without it
            self._cv = cv2.VideoWriter(
                str(self.path), cv2.VideoWriter_fourcc(*"mp4v"),
                self.fps, (self.width, self.height))
            if not self._cv.isOpened():
                self._cv = None
        except Exception as exc:  # noqa: BLE001
            log.warning("FrameWriter: cv2 fallback failed for %s: %s",
                        self.path.name, exc)
            self._cv = None
        if self._cv is None:
            self.ok = False

    def isOpened(self) -> bool:  # noqa: N802 — matches cv2.VideoWriter
        return self._proc is not None or self._cv is not None

    def write(self, frame) -> None:
        if self._cv is not None:
            self._cv.write(frame)
            return
        if self._proc is None or self._proc.stdin is None:
            self.ok = False
            return
        try:
            _b = frame.tobytes()
        except AttributeError:
            _b = bytes(frame)
        # A SHORT FRAME DESYNCS EVERY FRAME AFTER IT. The cv2 writer
        # silently drops a mis-sized frame; a raw pipe would shift the
        # whole stream by the difference and the render would come out
        # as diagonal garbage, which looks like a renderer bug rather
        # than a caller handing over the wrong array.
        if len(_b) != self._expect:
            log.warning("FrameWriter: %s got a %d-byte frame, expected %d "
                        "(%dx%d) — dropped", self.path.name, len(_b),
                        self._expect, self.width, self.height)
            self.ok = False
            return
        try:
            self._proc.stdin.write(_b)
        except (BrokenPipeError, ValueError, OSError) as exc:
            log.warning("FrameWriter: ffmpeg stopped reading %s: %s",
                        self.path.name, exc)
            self.ok = False
            self._proc = None

    def release(self) -> None:
        if self._cv is not None:
            self._cv.release()
            self._cv = None
            return
        _p, self._proc = self._proc, None
        if _p is None:
            return
        # `communicate` closes stdin itself and drains stderr at the
        # same time. Closing stdin here first makes it raise on the
        # flush, and draining stderr after a plain `wait` can deadlock
        # on a full pipe when ffmpeg is noisy.
        try:
            _err = _p.communicate(timeout=600)[1]
        except subprocess.TimeoutExpired:
            _p.kill()
            _err = b"timed out"
        if _p.returncode:
            self.ok = False
            log.warning("FrameWriter: ffmpeg exited %s writing %s: %s",
                        _p.returncode, self.path.name,
                        (_err or b"").decode("utf-8", "replace")[-400:])

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.release()
        return False


def have_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def make_vertical(
    src: Path,
    out: Path,
    width: int = 1080,
    height: int = 1920,
    focus_x_frac: float = 0.5,
    style: str = "fill",
) -> bool:
    """Render a 9:16 vertical variant of a landscape clip for social /
    phone viewing.

    style="fill" (default): center-crop a 9:16 window out of the frame
    and scale it to fill the whole portrait canvas — no bars, only
    footage. `focus_x_frac` (0..1) aims the crop window horizontally
    (pass the golfer/ball x-fraction so the action stays centered);
    it's clamped so the window never leaves the frame.

    style="blur": the full landscape frame over a blurred zoomed
    backdrop (nothing cropped) — kept as an option.

    Audio passes through. Returns True on success; never raises."""
    if not have_ffmpeg() or not src.exists():
        return False
    if style == "blur":
        filt = (
            f"split[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=22:4,eq=brightness=-0.06[b];"
            f"[fg]scale={width}:-2[f];"
            f"[b][f]overlay=(W-w)/2:(H-h)/2"
        )
    else:
        fx = max(0.0, min(1.0, float(focus_x_frac)))
        # Crop window: full height, width = ih*(W/H); x centered on the
        # focus fraction, clamped inside the frame.
        filt = (
            f"crop=w=ih*{width}/{height}:h=ih:"
            f"x='min(max({fx:.4f}*iw-ow/2,0),iw-ow)':y=0,"
            f"scale={width}:{height},setsar=1"
        )
    tmp = out.with_suffix(".tmp.mp4")
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", *_thr(),
        "-i", str(src),
        "-filter_complex", filt,
        *_enc_thr(),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-c:a", "aac", "-b:a", "96k",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(tmp),
    ]
    try:
        subprocess.run(
            cmd, check=True, timeout=600,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        err = ""
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            err = exc.stderr.decode(errors="replace")[:300]
        log.warning("make_vertical failed for %s: %s %s", src.name, exc, err)
        tmp.unlink(missing_ok=True)
        return False
    if not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(out)
    return True


def make_vertical_pan(
    src: Path,
    out: Path,
    pan_path: list,
    width: int = 1080,
    height: int = 1920,
    cut_sec=None,
) -> bool:
    """Full-screen 9:16 vertical with a FOLLOW-THE-ACTION pan: the crop
    window glides horizontally along `pan_path` — a list of
    (time_sec, x_fraction 0..1) waypoints (golfer at address, then the
    ball's tracked flight) — like a cameraman panning with the shot.
    Every frame fills the screen; across the clip the whole shot is
    seen. The raw path is speed-limited (~45% of frame width per
    second) and smoothed (~0.25s) so it reads as a camera move, not a
    twitch. Audio is muxed back in from the source. Returns True on
    success; never raises. `cut_sec` is one scene change or a
    sequence of them."""
    try:
        import cv2
        import numpy as np
    except Exception:  # noqa: BLE001
        return False
    if not src.exists() or not pan_path:
        return False
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        return False
    try:
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0) or 30.0
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        cw = int(round(h * width / float(height)))
        if w <= 0 or h <= 0 or n <= 0 or cw >= w or cw < 16:
            return False

        pts = sorted(
            (max(0.0, float(t)), min(1.0, max(0.0, float(x))))
            for t, x in pan_path
        )
        ts = np.arange(n) / fps
        targets = np.interp(
            ts, [p[0] for p in pts], [p[1] for p in pts],
        ) * w
        # Speed limit: the pan chases the target like a camera operator
        # — fast enough to keep the tracer tip centered on a driven
        # ball, never a teleport.
        max_step = 0.75 * w / fps
        # THE CUT IS NOT A CAMERA MOVE. Both the speed limit and the
        # smoothing exist so a pan reads as an operator swinging the
        # camera — and both are wrong across a scene change, where the
        # whole picture is replaced anyway. Easing across it left the
        # crop travelling from the tee's last position toward the ball
        # for a fifth of a second AFTER the green appeared, which is
        # why the first moments of the green half showed empty fairway.
        # A teleport at the cut is invisible and correct.
        #
        # ONE CUT OR SEVERAL. A clip with a green-view replay has a
        # second scene change where the replay begins, and easing
        # across that one is wrong for exactly the reasons easing
        # across the first one was.
        _cs = ([] if cut_sec is None
               else [cut_sec] if isinstance(cut_sec, (int, float))
               else list(cut_sec))
        cis = sorted({
            int(round(float(_c) * fps)) for _c in _cs
            if _c is not None and 0 < float(_c) * fps < n
        })
        # JUMP ONE FRAME EARLY, BUT TO THE POST-CUT TARGET. Leading
        # the jump guards against the detection being a frame late,
        # where the cost lands on the first frame of the green half —
        # the moment the eye arrives at a new picture. But the target
        # has to be the one from AFTER the cut: taking targets[ci-1]
        # lands on the tee position and then crawls to the ball at the
        # speed limit, which is the slow pan this was meant to remove.
        jumps = {max(0, ci - 1): int(min(n - 1, ci)) for ci in cis}
        centers = np.empty(n)
        cur = float(targets[0])
        for i in range(n):
            if i in jumps:
                cur = float(targets[jumps[i]])
            else:
                cur += float(
                    np.clip(targets[i] - cur, -max_step, max_step),
                )
            centers[i] = cur

        # Smooth kinks (~0.18s box), each side of the cut on its own so
        # the box never averages tee frames with green ones.
        def _smooth(a):
            k = max(1, int(round(0.18 * fps)))
            if k <= 1 or a.size < 2:
                return a
            pad = np.concatenate(
                [np.full(k, a[0]), a, np.full(k, a[-1])],
            )
            return np.convolve(pad, np.ones(k) / k, mode="same")[k:-k]

        _edges = [j for j in sorted(jumps) if 0 < j < n]
        if _edges:
            _b = [0] + _edges + [n]
            centers = np.concatenate(
                [_smooth(centers[a:c]) for a, c in zip(_b, _b[1:])],
            )
        else:
            centers = _smooth(centers)
        centers = np.clip(centers, cw / 2.0, w - cw / 2.0)

        tmp_v = out.with_suffix(".pan.mp4")
        # H.264: this is re-encoded below, so it is an intermediate
        # like every other mp4v file this pipeline used to make.
        writer = FrameWriter(
            tmp_v, fps,
            (width, height),
        )
        if not writer.isOpened():
            return False
        i = 0
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            c = centers[min(i, n - 1)]
            x0 = int(round(c - cw / 2.0))
            x0 = max(0, min(w - cw, x0))
            crop = frame[:, x0:x0 + cw]
            writer.write(
                cv2.resize(crop, (width, height), interpolation=cv2.INTER_LINEAR),
            )
            i += 1
        writer.release()
        if i == 0 or not tmp_v.exists() or tmp_v.stat().st_size == 0:
            tmp_v.unlink(missing_ok=True)
            return False
    finally:
        cap.release()

    # H.264 + source audio for browser/social playback.
    if not have_ffmpeg():
        tmp_v.replace(out)
        return True
    tmp_o = out.with_suffix(".tmp.mp4")
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", *_thr(),
        "-i", str(tmp_v), "-i", str(src),
        "-map", "0:v:0", "-map", "1:a:0?",
        *_enc_thr(),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-c:a", "aac", "-b:a", "96k",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-shortest",
        str(tmp_o),
    ]
    try:
        subprocess.run(
            cmd, check=True, timeout=600,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        tmp_o.replace(out)
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        log.warning("make_vertical_pan encode failed for %s: %s", src.name, exc)
        tmp_o.unlink(missing_ok=True)
        # Fall back to the raw mp4v render rather than nothing.
        tmp_v.replace(out)
        return True
    finally:
        tmp_v.unlink(missing_ok=True)


def _moov_before_mdat(path: Path, window: int = 1 << 20) -> bool:
    """Is the moov atom in front of the media data?

    That is what +faststart buys: the player gets the index before the
    payload and can start on the first bytes instead of the last. There
    is no ffprobe field for it, but it is plainly visible in the file --
    whichever of the two box names appears first, wins.

    Read bounded: in a faststart file moov is near the front, so if
    neither name has turned up inside the first megabyte, the answer we
    want is "no" anyway.
    """
    try:
        with path.open("rb") as fh:
            head = fh.read(window)
    except OSError as exc:
        log.warning("faststart probe could not read %s: %s", path.name, exc)
        return False
    i_moov, i_mdat = head.find(b"moov"), head.find(b"mdat")
    if i_moov < 0:
        return False
    return i_mdat < 0 or i_moov < i_mdat


def _already_web_ready(path: Path) -> bool:
    """Is this file ALREADY what transcode_for_web would produce?

    THE TEE CAMERA MAKES ONE EVERY CAPTURE. The copy engine cuts with
    `-c copy -movflags +faststart`, so a tee clip arrives as H.264 with
    the moov atom in front, first-generation from the camera itself --
    and was then re-encoded into a second-generation copy of itself for
    nothing, under the heavy gate, on the critical path of every event.
    The decode engine (green) still writes cv2 mp4v and still needs it.

    FAIL-SAFE BY CONSTRUCTION, which is the whole reason the original
    chose a marker over a probe: every uncertainty returns False and
    transcodes. A wrong False costs one needless encode -- exactly what
    happened before this existed. A wrong True ships a file the browser
    will not play, so nothing is taken on inference: the codec must say
    h264, the tag must agree, any audio must already be AAC, and the
    moov atom must be in front.
    """
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "stream=codec_type,codec_name,codec_tag_string",
                "-of", "json", str(path),
            ],
            stderr=subprocess.STDOUT,
            timeout=30,
        )
        streams = json.loads(out).get("streams") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("web-ready probe failed for %s: %s", path.name, exc)
        return False

    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if len(video) != 1:
        return False
    # Codec AND tag. cv2's mp4v output has been seen mis-reported, and
    # the direction that matters is never claiming h264 for something
    # that is not: requiring the container tag to agree makes that
    # essentially impossible.
    if video[0].get("codec_name") != "h264":
        return False
    if (video[0].get("codec_tag_string") or "").lower() not in ("avc1", "h264"):
        return False
    # Audio is transcoded to AAC by the same pass, so a clip with
    # anything else in it is not finished either. No audio at all is
    # fine -- there is nothing to make playable.
    if any(a.get("codec_name") != "aac" for a in audio):
        return False
    return _moov_before_mdat(path)


def transcode_for_web(path: Path) -> bool:
    """Re-encode an MP4 in-place to H.264 + faststart for browser
    playback. The Pi-agent writes its captures with the mp4v fourcc
    (MPEG-4 Part 2), which most modern browsers refuse to play in
    a <video> tag — this forces the file into the universally-
    supported H.264 mp4 form with the moov atom up front (so the
    browser can start playing before the whole file streams).

    Idempotent via a sibling marker file `<name>.h264-ok`. The first
    call transcodes and writes the marker; later calls find the
    marker and short-circuit. Marker has zero bytes — its existence is
    the signal.

    A file that is ALREADY H.264 + faststart gets the marker without
    the encode — see `_already_web_ready`. That check is deliberately
    one-directional: this used to refuse to probe at all, because
    ffprobe can mis-report cv2-mp4v output and a wrong answer either
    way was unacceptable. Only one direction is unacceptable. Being
    wrong about "needs transcoding" costs one needless pass, which is
    what shipped for months; being wrong about "already fine" ships an
    unplayable file. So the probe may only ever say "skip" on positive
    agreeing evidence, and says "transcode" for everything else,
    including its own failure.
    """
    if not have_ffmpeg():
        return False
    marker = path.with_suffix(path.suffix + ".h264-ok")
    if marker.exists():
        return True
    # ALREADY DONE BY THE CAMERA. A copy-engine capture is H.264 with
    # faststart before it ever reaches here; re-encoding it costs a
    # full pass under the heavy gate and a generation of quality, to
    # arrive back where it started. Drop the marker and leave the file
    # alone. See `_already_web_ready` for why this cannot skip a
    # transcode that was actually needed.
    if _already_web_ready(path):
        log.info("transcode_for_web: %s is already H.264 + faststart, "
                 "skipping the re-encode", path.name)
        marker.touch()
        return True
    # Unique tmp name per call. Two concurrent transcodes for the
    # same source (upload_event background thread vs the sync call
    # inside _process_camera_event_job) used to share one tmp path
    # and collide on os.replace, surfacing as "[Errno 2] No such
    # file or directory" once the faster thread had moved the tmp
    # to the source. With a per-call random suffix, both threads
    # finish independently; the later os.replace just overwrites
    # the earlier one's output, which is fine because the content
    # is equivalent.
    tmp = path.with_suffix(f".{secrets.token_hex(4)}.reencode.mp4")
    try:
        # Capture stderr instead of letting it inherit — libav's
        # warnings while reading a Pi-mp4v source are very noisy and
        # would otherwise flood uvicorn's console at 30 fps.
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error", *_thr(),
                "-i", str(path),
                *_enc_thr(),
                "-c:v", "libx264",
                "-preset", "veryfast",
                # ONLY FILES THAT ARE NOT WEB-READY REACH THIS, so
                # this never touches a camera's own H.264 -- it
                # re-encodes mp4v, where the source is already the
                # weaker codec and a tighter CRF is worth its bytes.
                # It is also the produce's last encode when a clip
                # ships without an intro overlay.
                "-crf", str(H264_CRF_FINAL),
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                "-c:a", "aac", "-b:a", "128k",
                str(tmp),
            ],
            check=True,
            timeout=180,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as exc:
        log.warning(
            "transcode_for_web failed for %s (exit %s): %s",
            path.name,
            exc.returncode,
            (exc.stderr or b"").decode(errors="replace")[:400],
        )
        tmp.unlink(missing_ok=True)
        return False
    except subprocess.TimeoutExpired as exc:
        log.warning("transcode_for_web timed out for %s: %s", path.name, exc)
        tmp.unlink(missing_ok=True)
        return False
    if not (tmp.exists() and tmp.stat().st_size > 0):
        tmp.unlink(missing_ok=True)
        # If our ffmpeg produced nothing but another concurrent call
        # already finished and dropped the marker, the source is
        # already good — report success.
        return marker.exists()
    try:
        os.replace(tmp, path)
    except FileNotFoundError:
        # Defense-in-depth: even with unique tmp names a stray
        # cleanup pass could have removed our tmp between the
        # exists() check above and the rename. If a marker exists,
        # someone else completed; we just lost the race harmlessly.
        tmp.unlink(missing_ok=True)
        return marker.exists()
    marker.touch()
    return True


def mux_audio_into_video(video_path: Path, audio_source: Path) -> bool:
    """Replace video_path's audio with the audio track from audio_source.

    Used after cv2.VideoWriter renders something (which strips audio):
    we mux the original clip's audio back in so the deliverable plays
    with sound. Video stream is copied (no re-encode) — only audio is
    transcoded to AAC. Idempotent — writes to a temp file then atomically
    renames over video_path. Returns False on any failure (ffmpeg
    missing, no audio in source, etc.) and leaves video_path untouched.
    """
    if not have_ffmpeg():
        return False
    if not video_path.exists() or not audio_source.exists():
        return False
    tmp = video_path.with_suffix(".audiomux.tmp.mp4")
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error", *_thr(),
                "-i", str(video_path),    # input 0 — video we want to keep
                "-i", str(audio_source),  # input 1 — audio we want to add
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "96k", "-ac", "2",
                "-map", "0:v:0",
                "-map", "1:a:0?",  # '?' = optional; OK if audio_source has no audio
                "-shortest",
                "-movflags", "+faststart",
                str(tmp),
            ],
            check=True,
            timeout=600,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        log.warning("mux_audio_into_video failed for %s: %s", video_path, exc)
        tmp.unlink(missing_ok=True)
        return False
    if not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(video_path)
    return True


def concat_two_clips(
    first_path: Path,
    first_start_sec: float,
    first_end_sec: float,
    second_path: Path,
    second_start_sec: float,
    second_end_sec: float,
    output_path: Path,
    target_height: "int | None" = None,
    target_fps: "float | None" = None,
) -> bool:
    """Stitch a window of one MP4 onto a window of another.

    THE SAME 720/30 DEFAULTS `splice_impact_clip` CARRIED, and wrong
    for the same reason: normalising the two inputs is what `concat`
    requires, but the numbers to normalise TO are the first input's,
    not two constants. This is the EDIT WIZARD's composite -- the clip
    an operator gets from "save and close" -- so a rig shooting
    1920x1080 at 60 shipped 1280x720 at 30 from here too.

    Defaults to the first input's own height and rate now. Pass
    explicit values only to deliberately downscale.

    Used by the dual-camera upload flow to compose tee-cam → green-cam
    into a single deliverable clip. Both segments are normalized to the
    same height / fps / pixel format before concat so the join is clean
    even if the source cameras shot at different framerates or
    resolutions.

    Tries audio-included concat first (both inputs must have an audio
    stream); on failure (e.g. one input is silent) falls back to a
    video-only concat. The dual-camera pipeline mixes audio in via
    mux_audio_into_video upstream, so by the time we get here both
    inputs should have audio.

    Returns True on success, False if ffmpeg is missing or every encode
    attempt failed; output_path is removed on failure.
    """
    if not have_ffmpeg():
        log.warning("ffmpeg missing; cannot concat clips")
        return False
    if first_end_sec <= first_start_sec or second_end_sec <= second_start_sec:
        log.warning("concat: window has non-positive duration")
        return False

    # CONFORM TO THE FIRST INPUT. `splice_impact_clip` has the long
    # version of why. Probed rather than passed: every call site used
    # the defaults.
    if target_height is None or target_fps is None:
        _fi = probe_video_info(Path(first_path)) or {}
        if target_height is None:
            try:
                target_height = int(_fi.get("height") or 0) or 720
            except (TypeError, ValueError):
                target_height = 720
        if target_fps is None:
            try:
                target_fps = float(_fi.get("fps") or 0.0) or 30.0
            except (TypeError, ValueError):
                target_fps = 30.0
        log.info("concat_two_clips: conforming to the first input — %sp%g",
                 target_height, target_fps)
    # H.264 needs an even height; `scale=-2:H` only guarantees the width.
    target_height = int(target_height) - (int(target_height) % 2)

    def _attempt(with_audio: bool) -> bool:
        if with_audio:
            filter_complex = (
                f"[0:v]trim=start={first_start_sec:.3f}:end={first_end_sec:.3f},"
                f"setpts=PTS-STARTPTS,"
                f"scale=-2:{target_height},fps={target_fps},setsar=1[v0];"
                f"[1:v]trim=start={second_start_sec:.3f}:end={second_end_sec:.3f},"
                f"setpts=PTS-STARTPTS,"
                f"scale=-2:{target_height},fps={target_fps},setsar=1[v1];"
                f"[0:a]atrim=start={first_start_sec:.3f}:end={first_end_sec:.3f},"
                f"asetpts=PTS-STARTPTS,aresample=44100[a0];"
                f"[1:a]atrim=start={second_start_sec:.3f}:end={second_end_sec:.3f},"
                f"asetpts=PTS-STARTPTS,aresample=44100[a1];"
                f"[v0][a0][v1][a1]concat=n=2:v=1:a=1[out_v][out_a]"
            )
            map_args = ["-map", "[out_v]", "-map", "[out_a]", "-c:a", "aac", "-b:a", "96k", "-ac", "2"]
        else:
            filter_complex = (
                f"[0:v]trim=start={first_start_sec:.3f}:end={first_end_sec:.3f},"
                f"setpts=PTS-STARTPTS,"
                f"scale=-2:{target_height},fps={target_fps},setsar=1[a];"
                f"[1:v]trim=start={second_start_sec:.3f}:end={second_end_sec:.3f},"
                f"setpts=PTS-STARTPTS,"
                f"scale=-2:{target_height},fps={target_fps},setsar=1[b];"
                f"[a][b]concat=n=2:v=1:a=0[out]"
            )
            map_args = ["-map", "[out]"]
        try:
            subprocess.run(
                [
                    "ffmpeg", "-y", "-loglevel", "error", *_thr(),
                    "-i", str(first_path),
                    "-i", str(second_path),
                    "-filter_complex", filter_complex,
                    *map_args,
                    *_enc_thr(),
                    "-c:v", "libx264", "-preset", "veryfast",
                    # The wizard plates and overlays on top of this,
                    # so it is an intermediate too.
                    "-crf", str(H264_CRF_INTERMEDIATE),
                    "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart",
                    str(output_path),
                ],
                check=True,
                timeout=600,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            log.warning(
                "ffmpeg concat (%s audio) failed: %s",
                "with" if with_audio else "without", exc,
            )
            output_path.unlink(missing_ok=True)
            return False
        if not output_path.exists() or output_path.stat().st_size == 0:
            output_path.unlink(missing_ok=True)
            return False
        return True

    if _attempt(with_audio=True):
        return True
    log.info("concat: retrying without audio (one input may be silent)")
    return _attempt(with_audio=False)


def _ff_err(exc) -> str:
    """ffmpeg's own last words, trimmed to something loggable.

    With `-loglevel error` the useful line is the last one, and it is
    the difference between "a moov atom was not found" and "returned
    non-zero exit status 1".
    """
    raw = getattr(exc, "stderr", None)
    if not raw:
        return "ffmpeg said nothing"
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return (" / ".join(lines[-3:]))[:400] if lines else "ffmpeg said nothing"


def splice_impact_clip(
    tee_long_path: Path,
    tee_video_dur_sec: float,
    green_seg_path: "Path | None",
    green_video_dur_sec: float,
    output_path: Path,
    target_height: "int | None" = None,
    target_fps: "float | None" = None,
    audio_path: "Path | None" = None,
    audio_start_sec: float = 0.0,
    green_start_sec: float = 0.0,
    comet_pattern: "str | None" = None,
    comet_offset_sec: float = 0.0,
) -> bool:
    """Build the 12-second impact composite: TEE video then GREEN video
    with the TEE audio track playing uninterrupted for the full duration.

    `comet_pattern` IS THE BALL'S DESCENT, AS A TRANSPARENT LAYER.
    Drawing it onto the green half first meant decoding 360 frames of
    1080p60 and re-encoding all of them to put pixels on about forty,
    and then this re-encoded the result a second time. The blend never
    read the frame, so the comet is written on its own and overlaid
    HERE, by the pass that was always going to re-encode the green.
    `green_start_sec` then lets the raw recording come straight in,
    because there is no longer a cut of it to take. The overlay runs
    in RGB and before the scale, which is the order and the colour
    space the drawn version used.

    `audio_path` IS WHERE THE SOUND COMES FROM when the tee video has
    none of its own, which is every traced clip: the tracer renderer
    writes frames and nothing else, so its output has no audio stream
    at all. `-map 0:a?` then matched nothing and the clip shipped
    silent, while the produce rendered six extra seconds of 1080p60
    tee footage for the express purpose of carrying an audio bed it
    could not hold. Pass the RAW recording and the second the clip
    starts at, and the sound comes from there instead -- which is also
    what lets the renderer stop at the last frame anybody sees.

    THESE USED TO DEFAULT TO 720 AND 30, AND NOTHING EVER PASSED
    OTHERWISE. The rigs shoot 1920x1080 at 60, the tracer render
    carries all of it -- full resolution, every frame, in the most
    expensive stage of the whole produce -- and then this threw away
    44% of the pixels and every other frame on the way out. 124M
    pixels per second became 28M: the clip that shipped held 22% of
    what the camera recorded.

    It was not a delivery decision. `concat` requires its inputs to
    agree on size and frame rate, these two normalise them to make
    that true, and 720/30 were safe-looking constants rather than a
    spec anybody chose -- which is visible in the TEE-ONLY branch
    below, which has no scale and no fps filter at all and therefore
    shipped 1080p60. Whether a clip kept its quality depended on
    whether the green camera was in the shot.

    So they default to the TEE SOURCE's own height and rate now. The
    green half is conformed to the tee, concat still gets matching
    inputs, and nothing is discarded. Pass explicit values only to
    deliberately downscale.

    tee_long_path
        The tee source (tracer-overlaid or raw cut) starting at
        ``impact − CLIP_SECONDS_BEFORE_IMPACT``.  Its audio is used
        for the entire output — including the green-video half — because
        the green camera has no microphone.  Must cover at least
        ``tee_video_dur_sec + green_video_dur_sec`` seconds for the
        audio track.

    tee_video_dur_sec
        How many seconds of tee VIDEO appear in the output.  Equals
        ``actual_before_sec + CLIP_SECONDS_TEE_AFTER_IMPACT`` under
        normal conditions; may be shorter when the impact is within
        CLIP_SECONDS_BEFORE_IMPACT of the recording start.

    green_seg_path
        Green cut starting at the real-world moment
        ``impact + CLIP_SECONDS_TEE_AFTER_IMPACT``.  Pass ``None``
        (or a missing/empty file) for the tee-only fallback.

    green_video_dur_sec
        How many seconds of green VIDEO to append.  Should be clamped
        to the green clip's actual duration before calling.

    Output layout
        Video  : tee_long[0 → tee_video_dur_sec] ++ green_seg[0 → green_video_dur_sec]
        Audio  : tee_long[0 → (tee_video_dur_sec + green_video_dur_sec)]
                 — completely uninterrupted across the camera cut.

    Tee-only fallback
        When green_seg_path is absent/missing, the output is a plain
        tee-only clip trimmed to ``tee_video_dur_sec + green_video_dur_sec``
        (total 9 s at defaults) so the clip still covers the full
        expected duration.

    Returns True on success, False otherwise.  ``output_path`` is
    removed on failure.  Never raises.
    """
    # WHY, NOT JUST NO.
    #
    # This returns a bare False and the caller turns that into
    # "composite splice failed" -- a sentence with no cause in it. Of
    # the failure paths below, TWO used to log nothing whatsoever (the
    # output missing or zero-length after ffmpeg reported success), and
    # the one that did log ran ffmpeg without capturing stderr, so the
    # message was "returned non-zero exit status 1" and ffmpeg's actual
    # complaint went to the void. A produce that dies here is a clip the
    # operator does not get, and there was nothing to act on.
    #
    # `_fail` is the one way out: it says what happened, with the inputs,
    # removes the half-written output, and returns False.
    def _fail(why: str, detail: str = "") -> bool:
        log.warning(
            "splice_impact_clip FAILED: %s%s — tee=%s (%.2fs of video), "
            "green=%s (%.2fs of video), out=%s",
            why, f" [{detail}]" if detail else "",
            getattr(tee_long_path, "name", tee_long_path),
            float(tee_video_dur_sec),
            (getattr(green_seg_path, "name", green_seg_path)
             if green_seg_path is not None else "none"),
            float(green_video_dur_sec),
            getattr(output_path, "name", output_path),
        )
        try:
            Path(output_path).unlink(missing_ok=True)
        except OSError:
            pass
        return False

    if not have_ffmpeg():
        return _fail("ffmpeg is not installed on this machine")
    if not Path(tee_long_path).exists():
        return _fail("the tee source is not on disk")

    tee_v = max(0.1, float(tee_video_dur_sec))
    green_v = max(0.1, float(green_video_dur_sec))

    # ── CONFORM TO THE TEE, NOT TO A CONSTANT ──────────────────────
    #
    # The tee half is the one the clip opens on and the one the tracer
    # is drawn over, so it sets the format and the green half is
    # conformed to it. Probed rather than passed: both call sites used
    # the defaults, and a number that has to be threaded through two
    # callers to stay correct is a number that will stop being
    # correct.
    #
    # A probe that comes back empty falls back to the old constants
    # rather than to nothing -- a composite at 720p30 is a clip, and
    # failing the splice over an unreadable header is not.
    if target_height is None or target_fps is None:
        _ti = probe_video_info(Path(tee_long_path)) or {}
        if target_height is None:
            try:
                target_height = int(_ti.get("height") or 0) or 720
            except (TypeError, ValueError):
                target_height = 720
        if target_fps is None:
            try:
                target_fps = float(_ti.get("fps") or 0.0) or 30.0
            except (TypeError, ValueError):
                target_fps = 30.0
        log.info("splice_impact_clip: conforming to the tee source — "
                 "%sp%g", target_height, target_fps)
    # H.264 needs even dimensions; `scale=-2:H` keeps the width even
    # but H itself must be too, and an odd probed height would make
    # ffmpeg refuse the whole encode.
    target_height = int(target_height) - (int(target_height) % 2)

    green_available = (
        green_seg_path is not None
        and Path(green_seg_path).exists()
        and Path(green_seg_path).stat().st_size > 0
    )

    if not green_available:
        # Tee-only fallback: just trim the long tee source to cover the
        # full expected window.  The output length equals tee_v + green_v
        # (or the recording end, whichever comes first).
        total_dur = tee_v + green_v
        log.info(
            "splice_impact_clip: no green — tee-only (%.1f s tee + %.1f s extended "
            "= %.1f s total) → %s",
            tee_v, green_v, total_dur, output_path.name,
        )
        _ain2 = []
        if audio_path is not None and Path(audio_path).exists():
            _ain2 = ["-ss", "%.3f" % max(0.0, float(audio_start_sec)),
                     "-t", "%.3f" % total_dur, "-i", str(audio_path)]
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error", *_thr(),
            "-i", str(tee_long_path),
            *_ain2,
            "-t", str(total_dur),
            *(["-map", "0:v", "-map", "1:a?"] if _ain2 else []),
            # An intermediate: the distance plate and the intro overlay
            # both re-encode this file in place afterwards.
            *_venc(),
            *_AUD,
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(output_path),
        ]
        try:
            subprocess.run(cmd, check=True, timeout=600,
                           stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as exc:
            return _fail("ffmpeg refused the tee-only encode",
                         _ff_err(exc))
        except subprocess.TimeoutExpired:
            return _fail("the tee-only encode did not finish in 600s")
        if not output_path.exists():
            return _fail("ffmpeg reported success but wrote no file")
        if output_path.stat().st_size == 0:
            return _fail("ffmpeg reported success but the file is empty")
        return True

    # Dual-camera composite.
    #
    # Video : tee_long[0 → tee_v] ++ green_seg[0 → green_v]  (hard cut)
    # Audio : tee_long[0 → (tee_v + green_v)] — uninterrupted across the cut.
    #
    # The filter_complex handles only video (concat=a=0).  The tee audio
    # is mapped directly from input 0 without an atrim so it runs for the
    # full tee source duration, covering both the tee and green video
    # halves.  If the tee recording ends before the composite video does,
    # the audio simply stops — no padding, no crash.
    log.info(
        "splice_impact_clip: dual-cam %.1f s tee + %.1f s green → %s",
        tee_v, green_v, output_path.name,
    )
    filter_complex = (
        f"[0:v]trim=end={tee_v:.3f},setpts=PTS-STARTPTS,"
        f"scale=-2:{target_height},fps={target_fps},setsar=1[v0];"
        f"[1:v]trim=end={green_v:.3f},setpts=PTS-STARTPTS,"
        f"scale=-2:{target_height},fps={target_fps},setsar=1[v1];"
        f"[v0][v1]concat=n=2:v=1:a=0[out_v]"
    )
    _total = tee_v + green_v
    # The green comes in at its own offset now, so a seek on the input
    # replaces the cut that used to make a file of it. `-ss` before
    # `-i` is accurate here because this re-encodes.
    _gin = (["-ss", "%.3f" % max(0.0, float(green_start_sec))]
            if green_start_sec else [])
    _ain, _amap = [], "0:a?"
    if audio_path is not None and Path(audio_path).exists():
        # Bounded on the INPUT, so the audio cannot run past the
        # picture and no `-shortest` is needed to hold it back.
        _ain = ["-ss", "%.3f" % max(0.0, float(audio_start_sec)),
                "-t", "%.3f" % _total, "-i", str(audio_path)]
        _amap = "2:a?"
    # ── THE GREEN CHAIN, with the comet on it when there is one ────
    _cin = []
    if comet_pattern:
        _ci = 2 + (1 if _ain else 0)
        _cin = ["-framerate", "%.6f" % float(target_fps or 60.0),
                "-i", str(comet_pattern)]
        filter_complex = (
            f"[0:v]trim=end={tee_v:.3f},setpts=PTS-STARTPTS,"
            f"scale=-2:{target_height},fps={target_fps},setsar=1[v0];"
            f"[1:v]trim=end={green_v:.3f},setpts=PTS-STARTPTS,"
            f"format=rgba[gb];"
            f"[{_ci}:v]setpts=PTS+{max(0.0, float(comet_offset_sec)):.4f}/TB,"
            f"format=rgba[cm];"
            f"[gb][cm]overlay=0:0:eof_action=pass:format=rgb[gc];"
            f"[gc]scale=-2:{target_height},fps={target_fps},setsar=1[v1];"
            f"[v0][v1]concat=n=2:v=1:a=0[out_v]"
        )
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", *_thr(),
        "-i", str(tee_long_path),
        *_gin,
        "-i", str(green_seg_path),
        *_ain,
        *_cin,
        "-filter_complex", filter_complex,
        "-map", "[out_v]",
        "-map", _amap,   # '?' = keep going if that input has no audio
        # An intermediate: the distance plate and the intro overlay
        # both re-encode this file in place afterwards.
        *_venc(),
        *_AUD,
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(output_path),
    ]
    try:
        subprocess.run(cmd, check=True, timeout=600,
                       stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        return _fail("ffmpeg refused the dual-cam splice", _ff_err(exc))
    except subprocess.TimeoutExpired:
        return _fail("the dual-cam splice did not finish in 600s")
    if not output_path.exists():
        return _fail("ffmpeg reported success but wrote no file")
    if output_path.stat().st_size == 0:
        return _fail("ffmpeg reported success but the file is empty")
    return True


def extract_thumbnail(video_path: Path) -> Path | None:
    """Pull a JPG of the first frame so the player has a poster image
    that matches the clip's opening shot. Returns the path or None.
    """
    if not have_ffmpeg():
        return None
    out = video_path.with_suffix(".jpg")
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error", *_thr(),
                "-i", str(video_path),
                "-ss", "00:00:00.001",
                "-frames:v", "1",
                "-q:v", "2",
                "-vf", "scale='min(1280,iw)':-2",
                str(out),
            ],
            check=True,
            timeout=60,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as exc:
        log.warning(
            "thumbnail extract failed for %s (exit %s): %s",
            video_path.name,
            exc.returncode,
            (exc.stderr or b"").decode(errors="replace")[:400],
        )
        out.unlink(missing_ok=True)
        return None
    except subprocess.TimeoutExpired as exc:
        log.warning("thumbnail extract timed out for %s: %s", video_path.name, exc)
        out.unlink(missing_ok=True)
        return None
    if out.exists() and out.stat().st_size > 0:
        return out
    out.unlink(missing_ok=True)
    return None


def probe_fps(path: Path) -> float | None:
    """Fast FPS lookup — reads the video container header via OpenCV
    (no subprocess) and returns the declared frame rate, or None if
    the file isn't openable or OpenCV isn't installed.

    Use this for cheap per-clip metadata on list views. For full
    codec/duration/frame-count diagnostics use probe_video_info()
    instead.
    """
    try:
        import cv2  # type: ignore  # local import keeps the module
                    # importable on systems without OpenCV.
    except Exception:
        return None
    try:
        cap = cv2.VideoCapture(str(path))
    except Exception:
        return None
    if not cap.isOpened():
        return None
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
    finally:
        cap.release()
    try:
        fps_f = float(fps)
    except (TypeError, ValueError):
        return None
    return fps_f if fps_f > 0 else None


def probe_source_device(path: Path) -> str | None:
    """Best-effort guess at the recording device from container metadata.

    Returns a short human-readable label like 'iPhone 14 Pro' or
    'GoPro Hero 11', or None when no useful metadata is present.
    Uses ffprobe; if ffmpeg isn't on PATH, returns None silently.
    Cheap enough to call per-row on list endpoints — one ffprobe
    subprocess that only reads container headers.
    """
    if not have_ffmpeg():
        return None
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format_tags:stream_tags",
                "-of", "json", str(path),
            ],
            stderr=subprocess.STDOUT,
            timeout=10,
        )
        data = json.loads(out)
    except Exception:
        return None

    # Flatten tags from the format and every stream into a single dict
    # so the order of iPhone-vs-GoPro probing below doesn't depend on
    # where the tag happens to live in the container.
    tags: dict[str, str] = {}
    fmt_tags = (data.get("format") or {}).get("tags") or {}
    for k, v in fmt_tags.items():
        tags[str(k).lower()] = str(v)
    for stream in data.get("streams") or []:
        for k, v in (stream.get("tags") or {}).items():
            tags.setdefault(str(k).lower(), str(v))

    # iPhone: Apple writes com.apple.quicktime.{make,model,software}.
    # The model is already nicely formatted ("iPhone 15 Pro"), no need
    # to splice with make.
    model = tags.get("com.apple.quicktime.model") or tags.get("model")
    if model:
        return model.strip()

    # GoPro: doesn't write a clean model tag the way Apple does. The
    # encoder / firmware string almost always contains "GoPro". Try to
    # pull out the model number if present, otherwise return "GoPro".
    for v in tags.values():
        if "gopro" in v.lower():
            m = re.search(
                r"GoPro\s+(?:Hero\s*\d+(?:\s+\w+)?|Max|Fusion)", v, re.IGNORECASE,
            )
            if m:
                return m.group(0).strip()
            return "GoPro"

    # Android: com.android.{manufacturer,model,version}
    android_make = tags.get("com.android.manufacturer")
    android_model = tags.get("com.android.model")
    if android_make and android_model:
        return f"{android_make} {android_model}".strip()
    if android_model:
        return android_model.strip()

    # DJI / Sony / Canon / generic — surface a sanitized encoder string
    # only if it doesn't look like a generic muxer (libav/lavf/x264).
    encoder = tags.get("com.apple.quicktime.software") or tags.get("encoder")
    if encoder:
        e = encoder.strip()
        bad = ("lavf", "libavformat", "libav", "x264", "x265", "ffmpeg")
        if not any(b in e.lower() for b in bad) and len(e) < 60:
            return e
    return None


# AN ANSWER THAT CANNOT CHANGE IS WORTH KEEPING.
#
# A finished clip is immutable: its duration, frame count and size are
# the same on the thousandth read as the first. ffprobe is a process
# spawn and ~100 ms of a core, and the camera-events list probes two
# files per row, fifty rows a page, every time an operator's browser
# polls it. That is a hundred processes for an answer we already had,
# ten seconds later, over and over -- which is what took the site down
# on the morning of 2 Oct: twenty of those requests in flight at once,
# thirty-three of forty threadpool workers inside ffprobe, the database
# pool dry behind them, and /health unanswerable for nine seconds.
#
# Keyed on (path, size, mtime) rather than path alone, so a file that
# is genuinely rewritten -- a re-encode landing on the same name -- is
# probed again rather than answered from a stale entry.
_PROBE_CACHE: "OrderedDict[tuple, dict]" = OrderedDict()
_PROBE_CACHE_MAX = 2048
_PROBE_CACHE_LOCK = threading.Lock()

# NO MORE THAN THIS MANY ffprobes AT ONCE, across the whole process.
# The box is one core. Twenty concurrent probes do not finish twenty
# times sooner; they finish at the same total speed having spent the
# interval making the web server unanswerable. Two leaves the core
# mostly free and is still faster than one for an IO-bound probe.
_PROBE_SLOTS = threading.Semaphore(2)


def _probe_key(path: Path) -> tuple | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path), st.st_size, int(st.st_mtime))


def probe_video_info(path: Path, use_cache: bool = True) -> dict:
    """Return a small dict of video diagnostics: codec, fps, nb_frames,
    duration, width, height. Missing fields are None. Used to verify
    the output of the tracer encode pipeline — cv2's mp4v writer can
    produce files whose container duration looks right but whose
    timestamps are bunched up, so we need to see the actual codec +
    frame count to spot it.

    MEMOISED on the file's identity, and capped at a couple of probes
    at a time — see the comment on _PROBE_CACHE for what the unbounded
    version did to a one-core box. `use_cache=False` for the caller who
    has just rewritten a file and means it.
    """
    info: dict = {
        "codec": None, "fps": None, "nb_frames": None, "duration": None,
        "width": None, "height": None,
    }
    if not have_ffmpeg():
        return info
    # NOT `key`: the parse loop below rebinds that to "width"/"height",
    # which silently filed every entry under a string and turned the
    # cache into a miss on every call.
    cache_key = _probe_key(path) if use_cache else None
    if cache_key is not None:
        with _PROBE_CACHE_LOCK:
            hit = _PROBE_CACHE.get(cache_key)
            if hit is not None:
                _PROBE_CACHE.move_to_end(cache_key)
                return dict(hit)
    try:
        with _PROBE_SLOTS:
            out = subprocess.check_output(
                [
                    "ffprobe", "-v", "error",
                    "-select_streams", "v:0",
                    "-show_entries",
                    "stream=codec_name,r_frame_rate,nb_frames,width,height:"
                    "stream_side_data=rotation:stream_tags=rotate:"
                    "format=duration",
                    "-of", "json", str(path),
                ],
                stderr=subprocess.STDOUT,
                timeout=20,
            )
        data = json.loads(out)
        stream = (data.get("streams") or [{}])[0]
        info["codec"] = stream.get("codec_name")
        rfr = stream.get("r_frame_rate")
        if rfr and "/" in rfr:
            num, den = rfr.split("/", 1)
            try:
                d = float(den)
                info["fps"] = float(num) / d if d else None
            except (TypeError, ValueError):
                info["fps"] = None
        nb = stream.get("nb_frames")
        try:
            info["nb_frames"] = int(nb) if nb is not None else None
        except (TypeError, ValueError):
            info["nb_frames"] = None
        for key in ("width", "height"):
            v = stream.get(key)
            try:
                info[key] = int(v) if v is not None else None
            except (TypeError, ValueError):
                info[key] = None
        # A PHONE HELD UPRIGHT writes a landscape-coded stream with a
        # rotation flag, and every decoder here (ffmpeg, OpenCV) turns the
        # picture by it. ffprobe's width/height are the CODED size, so
        # without this a vertical upload was recorded as 1920x1080 while
        # its frames come out 1080x1920 -- the edit stage was sized to the
        # wrong shape and every plotted point landed in the wrong place.
        try:
            _rot = None
            for _sd in (stream.get("side_data_list") or []):
                if "rotation" in _sd:
                    _rot = float(_sd["rotation"])
            if _rot is None:
                _t = (stream.get("tags") or {}).get("rotate")
                _rot = float(_t) if _t is not None else None
            if (_rot is not None and round(abs(_rot)) % 180 == 90
                    and info["width"] and info["height"]):
                info["width"], info["height"] = info["height"], info["width"]
                info["rotation"] = int(round(_rot))
        except (TypeError, ValueError):
            pass
        dur = (data.get("format") or {}).get("duration")
        try:
            info["duration"] = float(dur) if dur is not None else None
        except (TypeError, ValueError):
            info["duration"] = None
    except Exception as exc:  # pragma: no cover
        log.warning("ffprobe video-info failed for %s: %s", path, exc)
        # A failure is NOT cached: a probe that failed because the file
        # was still being written answers differently a minute later,
        # and a permanent failure costs one spawn per poll rather than
        # a permanently wrong row.
        return info
    if cache_key is not None:
        with _PROBE_CACHE_LOCK:
            _PROBE_CACHE[cache_key] = dict(info)
            while len(_PROBE_CACHE) > _PROBE_CACHE_MAX:
                _PROBE_CACHE.popitem(last=False)
    return info


def _probe_duration(path: Path) -> Optional[float]:
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json", str(path),
            ],
            stderr=subprocess.STDOUT,
            timeout=20,
        )
        data = json.loads(out)
        return float(data["format"]["duration"])
    except Exception as exc:  # pragma: no cover
        log.warning("ffprobe failed for %s: %s", path, exc)
        return None


def compress_for_email(input_path: Path, target_mb: int = DEFAULT_TARGET_MB) -> bool:
    """Replace input_path in place with a transcoded version targeting target_mb.

    Returns True on success, False if ffmpeg is unavailable or the encode
    failed (in which case the original file is preserved).
    """
    if not have_ffmpeg():
        log.warning("ffmpeg not on PATH; skipping compression for %s", input_path)
        return False

    duration = _probe_duration(input_path)
    if not duration or duration <= 0:
        # Constant-quality fallback if we can't probe duration.
        return _encode(input_path, video_kbps=1500, target_mb=target_mb)

    # Bits-per-second budget = target_size_bits / duration. Subtract audio.
    target_bits = target_mb * 8 * 1024 * 1024
    video_kbps = int(target_bits / duration / 1000) - AUDIO_KBPS
    video_kbps = max(MIN_VIDEO_KBPS, min(MAX_VIDEO_KBPS, video_kbps))

    return _encode(input_path, video_kbps=video_kbps, target_mb=target_mb)


def _encode(input_path: Path, video_kbps: int, target_mb: int) -> bool:
    tmp_out = input_path.with_suffix(input_path.suffix + ".tmp.mp4")
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error", *_thr(),
                "-i", str(input_path),
                # Cap the long edge at 1280px, preserving aspect, even dims.
                "-vf",
                "scale='if(gt(iw,ih),min(1280,iw),-2)':'if(gt(iw,ih),-2,min(1280,ih))'",
                *_enc_thr(),
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-b:v", f"{video_kbps}k",
                "-maxrate", f"{int(video_kbps * 1.5)}k",
                "-bufsize", f"{video_kbps * 2}k",
                "-pix_fmt", "yuv420p",
                # Force constant frame rate. cv2's mp4v intermediate
                # sometimes carries weird per-frame timestamps that
                # collapse into a "0→duration in a blink" player
                # experience if we let ffmpeg pass them through.
                "-fps_mode", "cfr",
                "-c:a", "aac",
                "-b:a", f"{AUDIO_KBPS}k",
                "-ac", "2",
                "-movflags", "+faststart",
                str(tmp_out),
            ],
            check=True,
            timeout=600,
        )
    except subprocess.CalledProcessError as exc:
        log.warning("ffmpeg encode failed for %s: %s", input_path, exc)
        tmp_out.unlink(missing_ok=True)
        return False
    except subprocess.TimeoutExpired:
        log.warning("ffmpeg timed out for %s", input_path)
        tmp_out.unlink(missing_ok=True)
        return False

    if not tmp_out.exists() or tmp_out.stat().st_size == 0:
        tmp_out.unlink(missing_ok=True)
        return False

    # Atomic-ish replace
    tmp_out.replace(input_path)
    out_mb = input_path.stat().st_size / 1024 / 1024
    log.info("compressed %s to %.1fMB (target %dMB)", input_path.name, out_mb, target_mb)
    return True
