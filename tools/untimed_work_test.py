#!/usr/bin/env python3
"""Nothing heavy in the produce is left as "everything else".

`untimed_sec` is the run's total less what the named buckets account
for, so anything nobody wrapped lands there and reads as overhead. On
#2027 it was 13.1s of 93.2 — the fourth largest item on the table and
the only one that could not be acted on, because it had no name.

What was in it:

  GREEN COMET   a full decode, draw and re-encode of the green half.
                Measured at 4.7s over 360 frames of 1080p60 on four
                cores; the produce runs on one. It lived in a module
                nothing had wrapped, so the most expensive thing in
                the remainder was also the least visible.
  PROBE         `ffprobe` is a process launch and the produce makes
                several per clip.
  PLOT          the still the click-to-plot map opens on.
  CLEAN COPY    a whole 1080p60 clip copied on disk before the
                overlay stamps it in place.
  DATABASE      the clip row, the participant match, the cut link.

A timing table's job is to say where to look next. A big unnamed
number says only that the table is incomplete.

    python3 tools/untimed_work_test.py
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-56s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])
_adm = (ROOT / "backend/app/routers/admin.py").read_text()

print("\n1. the heavy untimed calls are named now")
check("ffprobe is a bucket", 'probe_fps = _timed(probe_fps, "probe")'
      in _adm)
check("...for every probe, not just one",
      _adm.count('_timed(probe') >= 3)
check("the green comet is a bucket", 'with _pt("green_comet")' in _adm)
check("the plot still is a bucket", '@_timed_fn("plot_background")'
      in _adm)
check("the clean copy is a bucket", 'with _pt("clean_copy")' in _adm)
check("the database tail is a bucket", 'with _pt("database")' in _adm)

print("\n2. and they actually record")
A._pt_reset()
CLIP = ROOT / "tools"          # a directory: the probes fail fast
with A._pt("green_comet"):
    pass
with A._pt("clean_copy"):
    pass
with A._pt("database"):
    pass
_snap = A._pt_snapshot()
for _b in ("green_comet", "clean_copy", "database"):
    check("%s reaches the report" % _b, _b in _snap)

print("\n3. a real call lands in its own bucket, not in the remainder")
A._pt_reset()
_f = ROOT / "tools" / "untimed_work_test.py"   # not a video; still probed
try:
    A.probe_video_info(_f, use_cache=False)
except Exception:  # noqa: BLE001
    pass
check("probing anything is counted", "probe" in A._pt_snapshot())
check("...with a call count", A._pt_counts().get("probe", 0) >= 1)

print("\n4. the decorator form exists for this module's own functions")
check("_timed_fn wraps in place", "def _timed_fn(name: str):" in _adm)
check("...using the same clock as the rest",
      "return _timed(fn, name)" in _adm)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
