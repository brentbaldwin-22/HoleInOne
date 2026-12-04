"""File-time <-> wall-time for clips cut from a segment ring.

THE CONVERSION EVERY DUAL-CAMERA CUT DEPENDS ON, and the one that
was missing.

The Pis record one-second segments and the extract concatenates them
with `-c copy`. A segment the ring never wrote leaves NO trace in the
output: the concat lays the survivors end to end and the file's own
timeline runs contiguously straight over the hole. So from the first
dropped segment onward, "t seconds into this file" is no longer "t
seconds after this file started" -- it is t PLUS everything missing
before t.

Nothing downstream knew that. The green cut is placed by

    green_time = tee_time - delta,  delta = green_start - tee_start

which is correct only while both files' clocks run with wall time. Put
five dropped seconds in the tee file ahead of the strike and the green
cut lands five seconds early -- the ball is struck 9 seconds into a
12-second green clip instead of 4 -- and it varies shot to shot with
whatever the ring happened to drop, which is exactly how it read from
the outside: "the green cuts are inconsistent".

A gap map is `[[file_offset_sec, missing_sec], ...]`, sorted, where
`missing_sec` of wall-clock time are absent immediately BEFORE
`file_offset_sec` -- that offset being the first frame after the hole.
See `copycap.gap_map`, which measures it at extraction.

NULL AND [] ARE DIFFERENT ANSWERS. None means nobody measured (an old
clip, or the decode path, which fills its own gaps as it encodes); []
means measured and clean. Both behave identically here -- and both
reduce every function below to the plain arithmetic the pipeline did
before -- but they must stay distinguishable to a human reading a row,
because "we checked" and "we never looked" are not the same claim.
"""
from __future__ import annotations

import json
import logging

log = logging.getLogger(__name__)

__all__ = ["parse_gaps", "total_missing", "wall_at", "file_at",
           "map_across"]


def parse_gaps(raw) -> "list | None":
    """A gap map from whatever the Pi sent, or None if it is not one.

    DEFENSIVE ON PURPOSE. This arrives over the wire from a device in
    a shed on a golf course, and a malformed map is worse than no map:
    no map falls back to the old arithmetic, while a bad one silently
    moves every cut. Anything that is not a clean, sorted,
    non-negative list of pairs is refused as a whole rather than
    repaired in part.
    """
    if raw is None or raw == "":
        return None
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            log.warning("timeline: ignoring an unparseable gap map (%.80r)",
                        raw)
            return None
    if not isinstance(raw, (list, tuple)):
        log.warning("timeline: ignoring a gap map that is not a list (%s)",
                    type(raw).__name__)
        return None
    out: list[list[float]] = []
    last = float("-inf")
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            log.warning("timeline: ignoring a gap map with a bad entry (%.60r)",
                        item)
            return None
        try:
            at, miss = float(item[0]), float(item[1])
        except (TypeError, ValueError):
            log.warning("timeline: ignoring a gap map with a non-number "
                        "(%.60r)", item)
            return None
        # NaN fails every comparison, so it would slip past the bounds
        # below and poison the arithmetic silently.
        if not (at >= 0.0) or not (miss > 0.0) or at < last:
            log.warning("timeline: ignoring an out-of-order or negative gap "
                        "map entry (%.60r)", item)
            return None
        last = at
        out.append([at, miss])
    return out


def total_missing(gaps) -> float:
    """Seconds of wall-clock time absent from the file."""
    return round(sum(float(g[1]) for g in (gaps or ())), 3)


def wall_at(file_sec: float, gaps=None) -> float:
    """Seconds of REAL time between the file's first frame and `file_sec`.

    With no holes this is `file_sec`, which is what the pipeline has
    always assumed.
    """
    out = float(file_sec)
    for at, miss in (gaps or ()):
        if at <= file_sec:
            out += float(miss)
        else:
            break
    return out


def file_at(wall_sec: float, gaps=None) -> "tuple[float, bool]":
    """The inverse: where in the file an instant `wall_sec` after its
    first frame can be found.

    Returns `(file_sec, clamped)`. `clamped` is True when the instant
    falls INSIDE a hole -- the footage does not exist, and the answer
    is the first frame after it. The caller is told rather than handed
    a plausible-looking number, because "the camera missed this" and
    "here it is" are the two answers that must never be confused.
    """
    shift = 0.0
    for at, miss in (gaps or ()):
        hole_starts = float(at) + shift
        if wall_sec < hole_starts:
            break
        if wall_sec < hole_starts + float(miss):
            return float(at), True
        shift += float(miss)
    return wall_sec - shift, False


def map_across(tee_sec: float, delta_sec: float,
               tee_gaps=None, green_gaps=None) -> "tuple[float, bool]":
    """Tee-file seconds -> green-file seconds, through real time.

        real   = tee_start + wall_at(tee_sec, tee_gaps)
        green  = file_at(real - green_start, green_gaps)

    with `delta_sec = green_start - tee_start` as the pipeline has
    always defined it. With no holes on either camera this collapses
    to `tee_sec - delta_sec` exactly -- the arithmetic that is already
    there -- so a clean pair of recordings is not touched.
    """
    return file_at(wall_at(tee_sec, tee_gaps) - float(delta_sec), green_gaps)
