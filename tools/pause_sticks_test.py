#!/usr/bin/env python3
"""A paused produce queue stays paused across a restart.

"I'VE PAUSED AUTO PRODUCE. IT'S UN-PAUSED A COUPLE OF TIMES." It
would: the flag lived only in memory, and the banner said so on
purpose -- "a backend restart resumes too, so this can't be left on by
accident".

That reasoning holds for somebody walking away from a console. It does
not hold for a deploy, which happens several times a day here, and on
every one of them the queue quietly started producing again under an
operator who had deliberately stopped it. The guard was protecting
against the rarer mistake and causing the common one.

It is written to `app_settings` now and read back at startup. Resuming
is one button, which is a better guard than forgetting.

    python3 tools/pause_sticks_test.py
"""
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])

print("\n1. it is written down when it changes")
_set = inspect.getsource(A.set_produce_paused)
check("pausing saves it", "_save_produce_paused(bool(paused))" in _set)
_save = inspect.getsource(A._save_produce_paused)
check("...to the site's own settings table", "AppSetting" in _save)
check("...under one key", A.PRODUCE_PAUSE_KEY, "produce_queue_paused")
check("...and resuming overwrites it rather than deleting it",
      '"paused": bool(paused)' in _save)

print("\n2. it is read back when the process starts")
_load = inspect.getsource(A._load_produce_paused)
check("startup restores it", "_load_produce_paused" in
      (ROOT / "backend/app/main.py").read_text())
check("...only when it was actually paused",
      '(row.value or {}).get("paused")' in _load)
check("a boot never fails over this", "except Exception" in _load
      and "log.warning" in _load)
check("...and neither does a pause that cannot be written",
      "except Exception" in _save and "log.warning" in _save)

print("\n3. it survives a restart, run rather than read")
# THE ROUND TRIP, against a real sqlite database: save, forget, load.
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
import app.database as DB  # noqa: E402
from app.models import Base  # noqa: E402

_eng = create_engine("sqlite://")
Base.metadata.create_all(_eng)
_real = DB.SessionLocal
DB.SessionLocal = sessionmaker(bind=_eng)
try:
    A._produce_paused = False
    A._save_produce_paused(True)
    A._produce_paused = False          # the restart
    A._load_produce_paused()
    check("paused, restarted, still paused", A._produce_paused, True)
    A._save_produce_paused(False)
    A._produce_paused = True           # another restart
    A._load_produce_paused()
    check("resumed, restarted, still running", A._produce_paused, False)
    # AND A DATABASE THAT IS NOT THERE must not hold up the boot.
    DB.SessionLocal = None
    A._produce_paused = False
    A._load_produce_paused()
    check("an unreadable setting leaves the queue running",
          A._produce_paused, False)
finally:
    DB.SessionLocal = _real
    A._produce_paused = False

print("\n4. and the banner no longer says the opposite")
_p = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
check("it says the pause sticks", "stays paused across deploys and "
      "restarts" in _p)
check("...and the old promise is gone",
      "A backend restart resumes too" in _p, False)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
