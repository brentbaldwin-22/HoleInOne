#!/usr/bin/env python3
"""A gap map that is arithmetic is not a recording.

#2071, from the operator: the strike is on green f7762, and the
landing scan went looking at f3876. 3886 frames at 60fps is 64.8
seconds, and that is exactly what the green's stored gap map claims
is absent from the file before the strike. It is not absent. The
footage is there and the ball is in it.

WHERE THE CLAIM COMES FROM, which is our own arithmetic. `gap_map`
measures a hole as `(start[i] - start[i-1]) - unit`, and `unit` used
to be the `copy_segment_seconds` SETTING. `-segment_time` is a lower
bound under `-c:v copy` -- ffmpeg cuts at the next keyframe -- so a
camera whose GOV is 2s writes 2s segments whatever the setting says.
Measure those against a configured 1s and every boundary becomes a
1.000s hole: a clean recording reported as half missing.

`segment_unit` fixed that at the source and ships with the agent.
Every clip ALREADY recorded still carries a map built the old way,
and those maps are in the database being used -- by the landing
scan, by the frame the operator is parked on, and by the produced
green cut, which is placed through the same conversion.

So the artefact is refused by its shape: dozens of holes, all the
same width to the millisecond, one at every segment boundary. A ring
that really drops segments loses them where the disk or the network
stalled, in runs of different lengths at irregular places. Nothing
but a subtraction against the wrong unit makes a map like this.

    python3 tools/phantom_gap_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.timeline import (  # noqa: E402
    map_across, parse_gaps, total_missing, unit_mismatch, wall_at,
)

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])

GFPS = 60.0
TRUE_IMPACT_F = 7762          # where the operator can see the ball
SCANNED_F = 3876              # where the scan went looking

# The map the green's agent built: every segment boundary a 1.000s
# hole, which is what measuring 2s segments against a configured 1s
# produces. 65 of them to cover the span in question.
PHANTOM = [[float(i), 1.0] for i in range(1, 66)]
# A rig genuinely losing segments: runs of different lengths, at
# irregular places, which is what a stalling disk or network does.
REAL = [[12.0, 2.0], [41.0, 1.0], [42.0, 5.0], [103.0, 1.0],
        [150.0, 3.0], [151.0, 1.0], [190.0, 2.0], [240.0, 9.0]]

# ── 1. TOLD APART BY SHAPE ──────────────────────────────────────────
ok_("the artefact is recognised", bool(unit_mismatch(PHANTOM)))
ok_("...and says what it actually is",
    "wrong unit" in (unit_mismatch(PHANTOM) or ""),
    unit_mismatch(PHANTOM))
ok_("a ragged map is not", unit_mismatch(REAL) is None,
    unit_mismatch(REAL) or "")
# THE TWO CLAIM SIMILAR TOTALS, which is the point. The green rig
# really does lose a minute some days -- "the green file ends ~57s
# before the tee's" -- so how MUCH is missing cannot tell them apart
# and this does not try to.
ok_("...even though both claim about a minute",
    abs(total_missing(PHANTOM) - 65.0) < 0.01
    and abs(total_missing(REAL) - 24.0) < 0.01,
    "%.1fs vs %.1fs" % (total_missing(PHANTOM), total_missing(REAL)))
ok_("a short run of identical holes is left alone",
    unit_mismatch([[10.0, 1.0], [11.0, 1.0], [12.0, 1.0]]) is None)
# THE CASE MOST LIKELY TO BE IN THE DATABASE. A clip with the wrong
# unit AND a genuinely dropped segment: 1.000s at every boundary and
# 3.000s where the drop is. The first version of this guard required
# every hole to be the same width, so a map like this passed -- on a
# rig whose whole problem is that it drops segments. The widths are
# a symptom; the spacing is the proof.
MIXED = [[float(i), 3.0 if i in (20, 44) else 1.0] for i in range(1, 66)]
ok_("a mismatch with a real drop in it is still caught",
    bool(unit_mismatch(MIXED)), unit_mismatch(MIXED) or "passed")
ok_("...and the parser refuses it too", parse_gaps(MIXED) is None)
# EVENLY SPACED IS REFUSED WHATEVER THE SPACING, and that is not a
# wider net than intended -- it is the only honest reading. `at` is
# `i * unit`, so the entries' own step IS the unit as far as anything
# downstream can tell: a map stepping 2.000s is "a hole after every
# 2.000s segment", not "every other 1.000s one". A rig dropping
# segments on a perfect metronome would be refused too, and would
# fall back to the subtraction every clip used before gap maps
# existed. That is the cost of not being able to tell the two apart,
# and it is paid in the safe direction.
ok_("evenly spaced is refused whatever the step",
    bool(unit_mismatch([[float(2 * i), 1.0] for i in range(1, 20)])))
ok_("and nothing is refused for being empty or absent",
    unit_mismatch([]) is None and unit_mismatch(None) is None)

# ── 2. REFUSED WHERE EVERY CONSUMER READS IT ────────────────────────
ok_("the parser refuses the artefact", parse_gaps(PHANTOM) is None)
ok_("...and keeps the ragged one", len(parse_gaps(REAL) or []) == len(REAL))
ok_("...and still refuses a malformed map",
    parse_gaps([[1.0, 2.0], [0.5, 1.0]]) is None)

# ── 3. THE MAPPING LANDS ON THE BALL ────────────────────────────────
#
# The observed numbers, run through the conversion the scan and the
# produce both use. `delta` is folded into `tee_sec` here: what is
# being tested is what the GREEN map does to the answer.
_true_sec = TRUE_IMPACT_F / GFPS

_with_phantom, _ = map_across(_true_sec, 0.0, None, PHANTOM)
_f_phantom = int(round(_with_phantom * GFPS))
ok_("the artefact moved the strike about a minute early",
    abs(_f_phantom - SCANNED_F) < 60,
    "f%d, the scan went to f%d" % (_f_phantom, SCANNED_F))

_guarded, _ = map_across(_true_sec, 0.0, None, parse_gaps(PHANTOM))
ok_("refused, it lands on the frame the ball is on",
    int(round(_guarded * GFPS)) == TRUE_IMPACT_F,
    "f%d" % round(_guarded * GFPS))
# AND A REAL MAP STILL DOES ITS JOB, which is the whole reason the
# gap maps exist: a green file missing 24s before the strike really
# does hold that instant 24s earlier than the subtraction believes.
_real, _ = map_across(_true_sec, 0.0, None, parse_gaps(REAL))
# BY THE HOLES BEFORE IT, not by the whole map. The first draft of
# this check compared against `total_missing` and was wrong by the
# holes further down the file, which do not move an instant that
# comes before them -- 9s of the map's 24s precede this one.
_before = 9.0                       # 2.0 at f12, 1.0 at f41, 5.0 at f42
ok_("a real map still moves the answer",
    abs((_true_sec - _real) - _before) < 0.01,
    "moved %.2fs, the holes before it total %.2fs"
    % (_true_sec - _real, _before))
ok_("...and the conversion round-trips",
    abs(wall_at(_real, parse_gaps(REAL)) - _true_sec) < 0.01,
    "%.2fs back from %.2fs" % (wall_at(_real, parse_gaps(REAL)), _true_sec))
ok_("...and a clean pair is the plain subtraction",
    map_across(100.0, 11.04, None, None)[0] == 100.0 - 11.04)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
