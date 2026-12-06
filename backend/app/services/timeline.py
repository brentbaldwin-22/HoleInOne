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
           "map_across", "map_back", "unit_mismatch"]

# HOW MANY EVENLY-SPACED, IDENTICAL HOLES BEFORE IT IS NOT A
# RECORDING ANY MORE. Two or three in a row is a rig having a bad
# minute; dozens, all the same width, at every segment boundary, is
# arithmetic. See `unit_mismatch`.
UNIFORM_MIN = 8
# Milliseconds of slack when calling two of them "the same". The ring
# rounds to 3dp, so this is a rounding tolerance, not a judgement.
UNIFORM_TOL = 0.002


def unit_mismatch(gaps) -> "str | None":
    """Why this gap map is arithmetic rather than a recording, or None.

    THE BUG THIS CATCHES IS ONE OF OURS. `gap_map` measures a hole as
    `(start[i] - start[i-1]) - unit`, and `unit` used to come from
    the `copy_segment_seconds` SETTING. `-segment_time` is a lower
    bound under `-c:v copy` -- ffmpeg cuts at the next keyframe -- so
    a camera whose GOV is 2s writes 2s segments however the setting
    reads. Measure those against a configured 1s and EVERY boundary
    becomes a 1.000s hole: a clean recording reported as half
    missing. `segment_unit` fixes it at the source by measuring the
    unit, and that fix ships with the agent.

    WHICH IS NOT THE SAME AS IT BEING FIXED. Every clip already
    recorded carries a map built the old way, and those maps are in
    the database being used. On #2071 the green's map claimed 64.8s
    absent before the strike, so the conversion put a tee instant at
    green f3876 while the frame it is actually on is f7762 -- a
    minute out, on a map nobody could see. The produced green cut is
    placed through the same conversion.

    So the artefact is refused on sight, by its shape. Dozens of
    holes, all the same width to the millisecond, evenly spaced at
    every segment boundary, is not how a ring drops segments -- a
    real one loses them where the disk or the network happened to
    stall, in runs of different lengths at irregular places. This is
    the signature of a subtraction against the wrong unit, and
    nothing else makes it.

    Refusing costs the plain `green = tee - delta` the pipeline used
    before gap maps existed, which is right on a clean recording and
    was the behaviour for every clip until last week. Accepting a
    bad one moves every cut.
    """
    if not gaps or len(gaps) < UNIFORM_MIN:
        return None
    # EVERY BOUNDARY A HOLE, which is the test. `gap_map` records an
    # entry at `i * unit` for each segment index i it found a hole
    # after, and i counts the segments that SURVIVED -- so entries
    # exactly `unit` apart are consecutive boundaries, and a run of
    # them means the ring lost something between every pair of
    # segments it wrote. That is not a recording; it is `unit` being
    # smaller than the segments really are.
    #
    # THE FIRST VERSION ALSO REQUIRED EVERY HOLE TO BE THE SAME
    # WIDTH, and that let through the case most likely to be in the
    # database. A clip with the wrong unit AND a genuinely dropped
    # segment has 1.000s at every boundary and 3.000s where the drop
    # is -- mixed widths, so the map passed, on a rig whose whole
    # problem is that it drops segments. The widths are a symptom.
    # The spacing is the proof.
    _at = [float(g[0]) for g in gaps]
    _steps = [_at[i] - _at[i - 1] for i in range(1, len(_at))]
    if not _steps or max(_steps) - min(_steps) > UNIFORM_TOL:
        return None
    _miss = [float(g[1]) for g in gaps]
    _same = all(abs(m - _miss[0]) <= UNIFORM_TOL for m in _miss)
    return ("%d holes, one after every single %.3fs segment%s — the ring "
            "cannot have lost something between every pair of segments it "
            "wrote, so this is a segment length measured against the wrong "
            "unit rather than a recording with %.1fs missing"
            % (len(gaps), _steps[0],
               " and all exactly %.3fs" % _miss[0] if _same else "",
               sum(_miss)))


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
    # ...AND ONE LAST REFUSAL, on the shape of the whole map rather
    # than on any entry of it. See `unit_mismatch`: every entry here
    # is individually well-formed, and together they are a sum, not a
    # recording.
    _why = unit_mismatch(out)
    if _why:
        log.warning("timeline: ignoring a gap map — %s", _why)
        return None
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


def map_back(green_sec: float, delta_sec: float,
             tee_gaps=None, green_gaps=None) -> "tuple[float, bool]":
    """Green-file seconds -> tee-file seconds. The inverse of
    `map_across`, and it has to exist for the same reason that one
    does.

    `map_across` places the green half of a cut from a tee instant.
    Going the other way places the TEE half from a green instant,
    which is what the cutover is: the clip changes camera a lead
    before the green first sees the ball, so the moment is known on
    the green clock and the tee half has to end on the same one.

    THAT DIRECTION WAS A PLAIN `+ delta`, which is right only while
    both files run with wall time -- the exact assumption the gap
    maps exist to retire. On #2074 the tee file was missing 6.00s
    before the strike, so the tee second that shares an instant with
    the green cutover is six seconds EARLIER than the addition
    believes, and the produced clip held the tee for six seconds
    after the tracer had stopped moving.

    With no holes on either camera this is `green_sec + delta_sec`
    exactly, so a clean pair keeps the behaviour it had.
    """
    return file_at(wall_at(green_sec, green_gaps) + float(delta_sec),
                   tee_gaps)
