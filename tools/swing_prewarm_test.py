#!/usr/bin/env python3
"""THE QUIET PERIOD RESTARTS ON EVERY CLIP, AND THAT IS THE POINT.

The obvious way to pre-build a golfer's swing review is to start a
timer when their first clip lands. It is wrong. The gallery-ready
email fires on that same first clip, but the par 3s of one round can
be hours apart -- hole 2 and hole 17 are most of a round apart -- so a
timer started on the first clip runs out while the golfer is still
playing. It would build an analysis of ONE swing and cache it for the
round, and a one-swing read cannot say what repeats, which is the only
thing a round-level analysis is for. We shipped exactly that failure
once already, visibly, in a gallery that said "with only one swing
from the round to look at, I can't tell you what repeats".

So every assigned clip restarts the clock and drops any review built
before it.

    python3 tools/swing_prewarm_test.py
"""
import importlib.util
import pathlib
import sys
import types
from datetime import datetime, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[1]
FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


# Loaded by path with its package imports stubbed: pulling
# backend.app.services for real needs 3.10 (deps.py uses `str | None`
# in a runtime signature) and a database.
def _load():
    pkg = types.ModuleType("_swp_pkg"); pkg.__path__ = []
    cfg = types.ModuleType("_swp_pkg.config")
    cfg.settings = types.SimpleNamespace(upload_dir="uploads",
                                         swing_review_delay_min=45.0)
    svc = types.ModuleType("_swp_pkg.services"); svc.__path__ = []
    storage = types.ModuleType("_swp_pkg.services.storage")
    storage.ensure_local = lambda d, n: True
    review = types.ModuleType("_swp_pkg.services.swing_review")
    review.available = lambda: (True, "")
    review.analyse_round = lambda *a, **k: {"ok": True, "summary": "x"}
    for name, mod in (("_swp_pkg", pkg), ("_swp_pkg.config", cfg),
                      ("_swp_pkg.services", svc),
                      ("_swp_pkg.services.storage", storage),
                      ("_swp_pkg.services.swing_review", review)):
        sys.modules[name] = mod
    src = (ROOT / "backend/app/services/swing_prewarm.py").read_text()
    src = src.replace("from ..config import", "from _swp_pkg.config import")
    src = src.replace("from . import storage, swing_review",
                      "from _swp_pkg.services import storage, swing_review")
    mod = types.ModuleType("_swp_pkg.services.swing_prewarm")
    mod.__package__ = "_swp_pkg.services"
    mod.__file__ = str(ROOT / "backend/app/services/swing_prewarm.py")
    exec(compile(src, "swing_prewarm.py", "exec"), mod.__dict__)
    return mod, cfg


sp, cfg = _load()


class P:
    def __init__(self):
        self.swing_review = None
        self.swing_review_due_at = None


print("1. every clip restarts the quiet period")
p = P()
sp.schedule(p)
first = p.swing_review_due_at
check("the first clip stamps a due time", first is not None)
check("it is in the future, by the configured delay",
      abs((first - datetime.utcnow()).total_seconds() / 60 - 45) < 1,
      f"{round((first - datetime.utcnow()).total_seconds() / 60)} min")

# The second par 3, an hour later.
p.swing_review_due_at = datetime.utcnow() - timedelta(minutes=10)   # was due
sp.schedule(p)
check("a later clip pushes the due time back out",
      p.swing_review_due_at > datetime.utcnow(),
      "would otherwise build mid-round off one swing")

print("\n2. a new clip invalidates a review already built")
p = P()
p.swing_review = {"ok": True, "summary": "built off two swings",
                  "swings_used": 2}
sp.schedule(p)
check("the stale review is dropped", p.swing_review is None,
      "a review that silently omits a swing is worse than a slow one")
check("and a rebuild is queued", p.swing_review_due_at is not None)

print("\n3. the delay is an off switch at zero")
cfg.settings.swing_review_delay_min = 0
p = P()
p.swing_review = {"ok": True}
sp.schedule(p)
check("nothing is scheduled", p.swing_review_due_at is None)
check("and an existing review is NOT thrown away",
      p.swing_review is not None,
      "turning the pre-build off must not delete anyone's analysis")
cfg.settings.swing_review_delay_min = 45.0

print("\n4. the sweeper only claims rounds that are ready")
# generate_for and sweep_due need a live session; what matters here is
# which rounds the query claims, and that is readable from the source.
WHOLE = (ROOT / "backend/app/services/swing_prewarm.py").read_text()
src = WHOLE[WHOLE.index("def sweep_due"):WHOLE.index("def start_sweeper")]
check("it skips golfers who already have a review",
      "swing_review.is_(None)" in src)
check("it skips unpaid registrations",
      "paid.is_(True)" in src,
      "an unpaid gallery 402s, so building for one burns a call for nobody")
check("it takes the oldest first", "asc()" in src)
check("and caps the batch", "_BATCH" in src)
src_gen = WHOLE[WHOLE.index("def generate_for"):WHOLE.index("def sweep_due")]
check("a successful build clears the due time",
      "swing_review_due_at = None" in src_gen)

print()
if FAILED:
    print(f"FAILED ({len(FAILED)}): " + ", ".join(FAILED))
    sys.exit(1)
print("all good")
