#!/usr/bin/env python3
"""The ring measures how long its segments are. It does not assume.

`-segment_time` is a LOWER BOUND under `-c:v copy`: ffmpeg cannot cut
mid-GOP, so it closes each segment at the first keyframe at or after
that time. A camera whose GOV is 2s writes 2s segments however
`copy_segment_seconds` is set -- and the config file says so, "match
the camera's GOV", which makes it a per-rig setting kept in step by
hand and silently wrong when it drifts.

#2074's green drifted. Its card read "missing green 77s in 77" --
seventy-seven gaps of exactly 1.000s -- for a recording that had lost
nothing at all. Real loss is uneven; the same card's tee read "7s in
5".

The phantom gaps were the loud half. The quiet half was worse:

  * `extract` tested coverage as [s, s + setting). A segment really
    holding [s, s+2) was asked about [s, s+1), so a cut starting in
    its second half matched NOTHING and began at the next segment --
    up to a segment of requested footage dropped off the front,
    silently, on every cut.
  * `actual_end` and `span()` understated the ring by a segment.
  * the stall watchdog allowed 4 x setting before declaring the
    stream dead -- three real segments instead of four.

A hole can only make the spacing between two segments LARGER, so the
smallest spacing observed IS the segment length. Measured per
recording, it cannot fall out of step with a camera.

    python3 tools/segment_length_test.py
"""
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))

from agent.copycap import SegmentRing, gap_map, segment_unit  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


def near(name, got, want, tol=1e-6):
    ok_(name, abs(got - want) <= tol, "got %r want %r" % (got, want))


def ring_with(starts, seg_setting=1.0):
    """A ring whose directory holds segments beginning at `starts`."""
    d = Path(tempfile.mkdtemp())
    for t in starts:
        name = datetime.fromtimestamp(t).strftime("seg-%Y%m%d-%H%M%S.ts")
        (d / name).write_bytes(b"\0" * 2048)
    r = SegmentRing("rtsp://x", d, segment_seconds=seg_setting,
                    window_seconds=600.0)
    return r, d


# A whole minute of 2s segments, starting on a 2s boundary.
BASE = int(time.time()) - 600
BASE -= BASE % 2
STARTS = [BASE + 2 * i for i in range(30)]

print(__doc__.strip().splitlines()[0])

print("\n1. it measures the segments it actually has")
r, d = ring_with(STARTS, seg_setting=1.0)
near("a 2s-GOV ring measures 2s", r._measure(r.segments()), 2.0)
near("...while the configured value is left alone", r.segment_seconds, 1.0)
ok_("and both are reported, so a drift is visible",
    r.status().get("segment_seconds_measured") == 2.0
    and r.status().get("segment_seconds") == 1.0,
    str({k: r.status().get(k) for k in
         ("segment_seconds", "segment_seconds_measured")}))

print("\n2. the ring's span covers the last segment, all of it")
first, last = r.span()
# `segments()` leaves out the one still being written, so the last
# COMPLETE segment is the second-to-last start -- and the span ends a
# full segment after it, which lands exactly on the final start.
near("the span ends a real segment after the last complete one",
     last - STARTS[-2], 2.0)
near("...which is the configured value plus the measured difference",
     last - STARTS[-2] - r.segment_seconds, 1.0)

print("\n3. a cut starting inside a segment finds that segment")
# THE QUIET BUG. Asking for a window that begins 1.2s into a 2s
# segment used to match nothing until the NEXT one.
_calls = {}
_real_run = subprocess.run


def _fake_run(cmd, **kw):
    _calls["cmd"] = cmd
    out = Path(cmd[-1])
    out.write_bytes(b"\0" * 4096)

    class R:
        returncode = 0
        stderr = b""
    return R()


subprocess.run = _fake_run
try:
    want_from = STARTS[5] + 1.2          # 1.2s into a 2s segment
    res = r.extract(want_from, want_from + 6.0, d / "out.mp4")
finally:
    subprocess.run = _real_run

ok_("the extract succeeded", res.get("ok"), res.get("why"))
near("it begins at the segment holding the request, not the next",
     res["start"], float(STARTS[5]))
near("...and ends a whole segment past the last one it took",
     res["end"] - res["start"],
     float(res["segments"]) * 2.0)
near("the duration counts real segments", res["seconds"],
     float(res["segments"]) * 2.0)

print("\n4. and it reports no holes in a recording that has none")
# ok_ takes a BOOLEAN; passing the list itself made an empty one
# read as a failure, which is how this caught its own author.
ok_("no phantom gaps", res["gaps"] == [], str(res["gaps"]))
near("nothing missing", res["missing_seconds"], 0.0)

print("\n5. a genuine drop is still found, on the same camera")
holed = [t for t in STARTS if not (STARTS[10] <= t < STARTS[10] + 6)]
r2, d2 = ring_with(holed, seg_setting=1.0)
near("the segment length is still measured at 2s",
     r2._measure(r2.segments()), 2.0)
_st = [s for s in (__import__("agent.copycap", fromlist=["_seg_start"])
                   ._seg_start(q) for q in r2.segments()) if s is not None]
g = gap_map(_st, 1.0, unit=2.0)
ok_("one hole, of the size that went missing",
    len(g) == 1 and abs(g[0][1] - 6.0) < 1e-6, str(g))

print("\n6. the watchdog counts real segments")
# 4 x the measured length, not 4 x the setting -- which on this
# camera was the 6s floor, three segments instead of four.
ok_("the ring carries a measured length for the watchdog to use",
    abs(r._seg_len - 2.0) < 1e-6, "_seg_len=%r" % r._seg_len)
src = (ROOT / "pi-agent/agent/copycap.py").read_text()
ok_("the stall threshold reads it",
    "_STALL_FACTOR * self._seg_len" in src)
ok_("...and so does healthy()",
    "_STALL_FACTOR * self._seg_len))" in src)
ok_("only the ffmpeg request still uses the configured value",
    '"-segment_time", f"{self.segment_seconds:g}"' in src)

print()
if FAIL:
    print("%d FAILED: %s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("all good")
