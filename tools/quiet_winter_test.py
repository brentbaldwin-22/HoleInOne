#!/usr/bin/env python3
"""A quiet season must not cost footage.

The age horizon used to run flat. A file older than `clip_retention_days`
was deleted whether or not anything needed the room -- so a winter
fortnight with a handful of swings aged footage out of a disk that was
ninety percent empty, for nothing.

The owner asked the question that found it: "if we are in the winter
and we have few swings over a 14 day period and we are not needing to
free space, we wouldn't, correct?" The answer was no, we would, and
deletion here is PERMANENT -- storage.enabled() is False on Render,
there is no bucket to rehydrate from.

So the horizon is a response to pressure now, not a calendar. Age
still decides WHAT goes; free space decides WHETHER anything does.

What this must NOT change: produced clips are protected at any age by
`protected_names`, and the sweep refuses to run at all if that set
comes back empty. Those are checked here too, because the whole
argument for a shorter horizon rests on them.

    python3 tools/quiet_winter_test.py
"""
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.services.retention as R  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


class _DB:
    """Stands in for the session. `protected_names` is patched, so the
    only thing this has to be is not-None."""


def run(free_gb, *, gate=None, days=14, protected=("kept.mp4",),
        ages_days=(40.0, 2.0), dry_run=False):
    """Sweep a directory of raw footage at a given amount of free space."""
    d = Path(tempfile.mkdtemp(prefix="winter-"))
    made = []
    for n, age in enumerate(ages_days):
        p = d / ("raw-%d.mp4" % n)
        p.write_bytes(b"x" * 1024)
        t = time.time() - age * 86400
        import os
        os.utime(p, (t, t))
        made.append(p)
    # a produced deliverable, old enough to be swept on age alone
    keep = d / "kept.mp4"
    keep.write_bytes(b"x" * 1024)
    import os
    _t = time.time() - 365 * 86400
    os.utime(keep, (_t, _t))

    class _Usage:
        free = int(free_gb * 1e9)

    _du, _pn = R.shutil.disk_usage, R.protected_names
    try:
        R.shutil.disk_usage = lambda _p: _Usage()
        R.protected_names = lambda _db: set(protected)
        rep = R.sweep_clips(_DB(), days=days, dry_run=dry_run, clips_dir=d,
                            when_free_below_gb=gate)
    finally:
        R.shutil.disk_usage, R.protected_names = _du, _pn
    rep["_left"] = sorted(p.name for p in d.iterdir())
    return rep


# ── THE WINTER CASE ───────────────────────────────────────────────
_w = run(free_gb=38.0, gate=15.0)
ok_("a 40-day-old file survives on a disk with 38 GB free",
    "raw-0.mp4" in _w["_left"], "left: %r" % (_w["_left"],))
ok_("...and nothing at all is deleted", _w["deleted"] == 0)
ok_("...and the report says why, in words",
    "the room is not wanted" in (_w.get("skipped") or ""),
    "got %r" % (_w.get("skipped"),))
ok_("...and the free space it saw is on the report",
    abs(float(_w.get("free_gb") or 0) - 38.0) < 0.01)

# ── THE BUSY CASE ─────────────────────────────────────────────────
_b = run(free_gb=9.0, gate=15.0)
ok_("the same 40-day-old file goes when free space is short",
    "raw-0.mp4" not in _b["_left"], "left: %r" % (_b["_left"],))
ok_("...and the 2-day-old one stays, because age still decides what",
    "raw-1.mp4" in _b["_left"], "left: %r" % (_b["_left"],))
ok_("...and it is not reported as skipped", not _b.get("skipped"))

# ── THE GATE IS A GATE, NOT A POLICY ──────────────────────────────
ok_("exactly at the mark, nothing is aged out",
    run(free_gb=15.0, gate=15.0)["deleted"] == 0)
ok_("a hair under the mark, the horizon applies",
    run(free_gb=14.99, gate=15.0)["deleted"] == 1)
ok_("gate 0 means sweep on age alone, as the manual button does",
    run(free_gb=38.0, gate=0)["deleted"] == 1,
    "the Free space button must not refuse to free space")

# ── WHAT MUST NOT HAVE CHANGED ────────────────────────────────────
ok_("a produced clip survives at a year old, under pressure",
    "kept.mp4" in run(free_gb=1.0, gate=15.0)["_left"])
ok_("an empty protected set still refuses the sweep entirely",
    run(free_gb=1.0, gate=15.0, protected=())["deleted"] == 0)
ok_("...and says it refused", "protected set is empty"
    in (run(free_gb=1.0, gate=15.0, protected=())["skipped"] or ""))
ok_("a dry run still deletes nothing but still reports",
    (lambda r: r["deleted"] == 0 and r["candidates"] == 1)(
        run(free_gb=1.0, gate=15.0, dry_run=True)))

# ── A DISK WE CANNOT MEASURE IS NOT ONE WE DELETE FROM ────────────
#
# Falling through to the age rule on an unreadable disk would restore
# the exact behaviour the gate exists to remove, on the one occasion
# nobody could see it happen.
d = Path(tempfile.mkdtemp(prefix="winter-err-"))
(d / "raw.mp4").write_bytes(b"x" * 1024)
import os as _os
_os.utime(d / "raw.mp4", (time.time() - 40 * 86400,) * 2)
_du, _pn = R.shutil.disk_usage, R.protected_names


def _boom(_p):
    raise OSError("no such device")


try:
    R.shutil.disk_usage = _boom
    R.protected_names = lambda _db: {"nothing.mp4"}
    _e = R.sweep_clips(_DB(), days=14, dry_run=False, clips_dir=d,
                       when_free_below_gb=15.0)
finally:
    R.shutil.disk_usage, R.protected_names = _du, _pn
ok_("an unreadable disk deletes nothing", _e["deleted"] == 0
    and (d / "raw.mp4").exists())
ok_("...and says it could not read it",
    "could not read free space" in (_e.get("skipped") or ""),
    "got %r" % (_e.get("skipped"),))

# ── THE MANUAL BUTTON STILL FREES SPACE ───────────────────────────
_adm = (ROOT / "backend" / "app" / "routers" / "admin.py").read_text()
ok_("the Free space endpoint opts out of the gate",
    "when_free_below_gb=0" in _adm,
    "a button that answers 'you have plenty free' refuses what it is for")

# ── AND THE HARD FLOOR IS STILL UNDERNEATH ────────────────────────
from app.config import settings as _st  # noqa: E402
ok_("the gate sits well above the hard floor",
    _st.clip_retention_age_free_gb > _st.clip_retention_min_free_gb,
    "%.1f vs %.1f" % (_st.clip_retention_age_free_gb,
                      _st.clip_retention_min_free_gb))
ok_("the headroom sweep is still pressure-driven on its own floor",
    "free_gb >= floor_gb" in
    (ROOT / "backend" / "app" / "services" / "retention.py").read_text())

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
