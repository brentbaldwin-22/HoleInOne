"""One place that decides how ffmpeg is invoked, and on how much CPU.

WHY THIS EXISTS. Fifteen ffmpeg invocations across four modules each
named their own encoder settings, and not one of them named a thread
count. On the production box that is sixteen x264 threads sharing a
one-core quota, fifteen times over, and a preset chosen in 2024 for a
stage that has since been joined by three others.

TWO PROFILES, BECAUSE THEY ARE NOT THE SAME JOB.

An INTERMEDIATE is deleted minutes later and read exactly once, by the
next stage. Its bytes cost nothing. Its seconds cost the operator, who
is waiting. So it is encoded as fast as x264 can be asked to go.

A FINAL is served to a browser, kept, and never re-encoded. Its bytes
cost bandwidth and storage, so it is encoded for size and quality at
a preset that earns them.

AND THE FAST INTERMEDIATE IS NOT A COMPROMISE. Measured on a six-second
1080p60 clip, one core, intermediate then final:

    intermediate veryfast   11.4s + 10.3s = 21.7s   SSIM 0.9926
    intermediate ultrafast   6.1s +  9.5s = 15.6s   SSIM 0.9943

28% faster AND closer to the source, for 15% more bytes in the final.
Which is not a paradox: at the same CRF a faster preset spends MORE
bits, so the final encode reads a cleaner picture and has less
generation loss to carry. The slow intermediate was paying twice --
once in time, once in the quality it threw away.

THREADS FOLLOW THE QUOTA. `effective_cpus` already reads the cgroup
rather than believing `os.cpu_count()`, and OpenCV is pointed at it.
ffmpeg was not. One thread per usable core, for the encoder and both
filter pools, so x264 stops context-switching between sixteen threads
that are collectively throttled to one.

EVERY NUMBER HERE IS OVERRIDABLE FROM THE ENVIRONMENT, because the
point of centralising them is to be able to change them on a running
deployment and because the machine this runs on is going to get
bigger. Nothing below has to be rewritten when it does.
"""

from __future__ import annotations

import logging
import os

from .cpu import effective_cpus

log = logging.getLogger("golfreelz.encode")

# ── THE TWO PROFILES ───────────────────────────────────────────────
#
# CRF is kept where it was. The preset is what moves: these are the
# same pictures, encoded by a cheaper search.
INTERMEDIATE_PRESET = os.environ.get("GR_PRESET_INTERMEDIATE", "ultrafast")
INTERMEDIATE_CRF = int(os.environ.get("GR_CRF_INTERMEDIATE", "18"))
FINAL_PRESET = os.environ.get("GR_PRESET_FINAL", "veryfast")
FINAL_CRF = int(os.environ.get("GR_CRF_FINAL", "20"))
# Audio is the same on both and has never been the problem.
AUDIO = ["-c:a", "aac", "-b:a", "96k", "-ac", "2"]


def threads() -> int:
    """How many threads any one ffmpeg should start.

    The quota, not the host's core count. `GR_FFMPEG_THREADS` wins
    where it is set, including "0" for ffmpeg's own auto-detection --
    which is the behaviour this replaces, kept reachable so a bad
    guess here can be undone without a deploy.
    """
    _env = os.environ.get("GR_FFMPEG_THREADS")
    if _env is not None:
        try:
            return max(0, int(_env))
        except ValueError:
            log.warning("GR_FFMPEG_THREADS=%r is not a number — ignoring",
                        _env)
    return max(1, effective_cpus())


def thread_args() -> list[str]:
    """Thread flags for an ffmpeg command, before `-i`.

    Returns [] when the count is 0, which hands the decision back to
    ffmpeg. All three pools are set together: an encoder held to one
    thread while the filter graph starts sixteen has only moved the
    contention.
    """
    n = threads()
    if n <= 0:
        return []
    return ["-threads", str(n),
            "-filter_threads", str(n),
            "-filter_complex_threads", str(n)]


def video_args(final: bool = False, crf: int | None = None) -> list[str]:
    """The `-c:v ...` half of a command, for whichever kind of encode.

    `crf` overrides the profile's own, for the two call sites that
    have always wanted a different one (the vertical render and the
    e-mail compression) -- the preset and the thread policy still
    come from here.
    """
    _p = FINAL_PRESET if final else INTERMEDIATE_PRESET
    _c = (FINAL_CRF if final else INTERMEDIATE_CRF) if crf is None else crf
    return ["-c:v", "libx264", "-preset", _p, "-crf", str(_c)]


def describe() -> dict:
    """What was used, for the timing report to carry.

    A produce that was slow and a produce that was fast differ by
    settings as often as by code, and a report that does not say which
    settings it ran under cannot tell those apart.
    """
    return {
        "intermediate_preset": INTERMEDIATE_PRESET,
        "intermediate_crf": INTERMEDIATE_CRF,
        "final_preset": FINAL_PRESET,
        "final_crf": FINAL_CRF,
        "ffmpeg_threads": threads(),
    }
