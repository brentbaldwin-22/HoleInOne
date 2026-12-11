#!/usr/bin/env python3
"""A sweep that frees nothing has to say which guard stopped it.

A disk at 98.7% — 0.55 GB free of 42, writes failing, 2318 raw files
sitting on it — and pressing "Free space" answered:

    Nothing old enough to remove.

Which is not a reason, and worse, names a rule this sweep does not
have. The age horizon belongs to `sweep_clips`; `sweep_to_headroom`
takes the OLDEST files regardless of age, and refuses only on three
things: the floor, protection, and `min_age_hours`. "Nothing old
enough" sent its reader to the wrong function.

It came from the page, not the sweep: the report carried `candidates:
0` and no `skipped`, and the UI filled the silence with a guess. Every
counter needed to answer properly was already in that report and none
of them were reported.

    python3 tools/sweep_says_why_test.py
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


def run(files, protected=(), min_age_hours=12.0):
    """`files` is (name, age_hours). Returns the report."""
    with tempfile.TemporaryDirectory() as d:
        _dir = Path(d)
        for name, age_h in files:
            p = _dir / name
            p.write_bytes(b"x" * 1024)
            _t = time.time() - age_h * 3600.0
            import os
            os.utime(p, (_t, _t))
        _was = R.protected_names
        try:
            R.protected_names = lambda db: set(protected) or {"__none__"}
            return R.sweep_to_headroom(
                None, min_free_gb=1e6, min_age_hours=min_age_hours,
                dry_run=True, clips_dir=_dir)
        finally:
            R.protected_names = _was


# ── EVERYTHING IS PROTECTED ───────────────────────────────────────
_r = run([("a.mp4", 100), ("b.mp4", 200)], protected=["a.mp4", "b.mp4"])
ok_("it refuses and says protection did it",
    _r.get("candidates") == 0 and "protected" in (_r.get("skipped") or ""),
    _r.get("skipped"))
ok_("...and names the setting that would relax it",
    "clip_retention_keep_produced" in (_r.get("skipped") or ""),
    "the docstring offers it; the refusal should too")

# ── EVERYTHING IS TOO YOUNG ───────────────────────────────────────
_r2 = run([("a.mp4", 1), ("b.mp4", 2)], protected=["zzz.mp4"])
ok_("it refuses and says the age floor did it",
    _r2.get("candidates") == 0
    and "younger than" in (_r2.get("skipped") or ""), _r2.get("skipped"))
ok_("...and gives the number it compared against",
    "12h" in (_r2.get("skipped") or ""), _r2.get("skipped"))

# ── THERE IS NOTHING THERE AT ALL ─────────────────────────────────
_r3 = run([], protected=["zzz.mp4"])
ok_("an empty directory says so rather than blaming age",
    "no raw footage" in (_r3.get("skipped") or ""), _r3.get("skipped"))

# ── AND NONE OF THEM SAY THE WRONG RULE ───────────────────────────
#
# This sweep has no age horizon. A refusal that says "old enough"
# describes `sweep_clips` and points at a setting that would not have
# helped.
for _name, _rep in (("protected", _r), ("too young", _r2),
                    ("empty", _r3)):
    ok_("the %s refusal never claims nothing was old enough" % _name,
        "old enough" not in (_rep.get("skipped") or "").lower(),
        _rep.get("skipped"))

# ── AND WHEN THERE IS SOMETHING, IT PLANS INSTEAD ─────────────────
_r4 = run([("old.mp4", 100), ("new.mp4", 1)], protected=["zzz.mp4"])
ok_("a sweepable file is a plan, not a refusal",
    _r4.get("candidates", 0) >= 1 and not _r4.get("skipped"),
    _r4)
ok_("...and the young one is still counted as held back",
    _r4.get("too_young") == 1, _r4)
ok_("...and the report says how many it looked at",
    _r4.get("examined") == 2, _r4.get("examined"))

# ── THE GUARDS THAT ALREADY SPOKE STILL SPEAK ─────────────────────
with tempfile.TemporaryDirectory() as _d:
    _was = R.protected_names
    try:
        R.protected_names = lambda db: set()
        _r5 = R.sweep_to_headroom(None, min_free_gb=1e6, dry_run=True,
                                  clips_dir=Path(_d))
    finally:
        R.protected_names = _was
ok_("an empty protected set is still its own refusal",
    "protected set is empty" in (_r5.get("skipped") or ""),
    "'I could not find out' must not read as 'nothing is worth "
    "keeping'")

_r6 = R.sweep_to_headroom(None, min_free_gb=0, dry_run=True)
ok_("a zero floor is still the off switch",
    "disabled" in (_r6.get("skipped") or ""), _r6.get("skipped"))

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
