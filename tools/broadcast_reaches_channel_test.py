#!/usr/bin/env python3
"""Pressing Broadcast puts the clip where a viewer can see it.

THE FAILURE THIS GUARDS READ EXACTLY LIKE A RESULT. "Broadcast" is
written down twice in this database:

  `is_highlight` IS the Broadcast channel. The Broadcast page's clip
  list, /broadcast/channels, every channel playlist and /broadcast/next
  filter on that column and on no other.

  `broadcast_at` is the Production Flow page's own note of WHEN a clip
  went out, read by that page's card and by the three delete guards.

The flow page's Broadcast button set only the second one. So the press
did nothing a viewer could see -- and every signal it gave back said
otherwise: the button flipped to "un-broadcast", the strip's broadcast
count went up, the delete guard began refusing to throw the clip away.
About a hundred clips were promoted into that silence before anybody
went looking for them on a clubhouse TV.

So this asks the question a viewer asks -- is the clip on the channel
query -- rather than whether the endpoint wrote its own column, which
it always did.

AND THE OTHER DIRECTION. The Production page's button writes only
`is_highlight`, so a clip promoted there arrives on the flow page with
no time to show. Reading the timestamp alone called it un-broadcast:
the card offered to broadcast something already playing, and the
delete guards waved it through.

    python3 tools/broadcast_reaches_channel_test.py
"""
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database import Base  # noqa: E402
from app.models import Course, VideoClip  # noqa: E402
from app.routers.production_flow import (  # noqa: E402
    _clip_row, _is_broadcast, broadcast_clip, delete_flow_clip,
)

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-64s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


def fresh():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    db.add(Course(id=1, name="Rivertowne"))
    db.add(VideoClip(id=7, course_id=1, hole_number=4,
                     source_url="/uploads/clips/a.mp4",
                     captured_at=datetime(2026, 12, 11, 9, 0),
                     stage="draft"))
    db.commit()
    return db


def on_the_channel(db):
    """The query every viewer-facing endpoint runs, and nothing more."""
    return [c.id for c in db.query(VideoClip)
            .filter(VideoClip.is_highlight.is_(True)).all()]


print("the press reaches the channel")
db = fresh()
check("before the press, the channel is empty", on_the_channel(db), [])
broadcast_clip(7, on=True, db=db)
check("after the press, the clip is ON THE CHANNEL", on_the_channel(db), [7])
check("and the time it went out is recorded",
      db.get(VideoClip, 7).broadcast_at is not None)
check("the card is told it is broadcast", _clip_row(db.get(VideoClip, 7))
      ["broadcast"])

print("un-broadcast takes it off the channel")
broadcast_clip(7, on=False, db=db)
check("off the channel", on_the_channel(db), [])
check("and the time is cleared", db.get(VideoClip, 7).broadcast_at, None)
check("the card is told it is not broadcast",
      _clip_row(db.get(VideoClip, 7))["broadcast"], False)

print("a clip promoted from the Production page counts as broadcast")
db = fresh()
c = db.get(VideoClip, 7)
c.is_highlight = True          # what admin /clips/{id}/broadcast writes
db.commit()
check("it is on the channel", on_the_channel(db), [7])
check("there is no time to show", c.broadcast_at, None)
check("_is_broadcast says yes anyway", _is_broadcast(c))
check("the card does not offer to broadcast it again",
      _clip_row(c)["broadcast"])
_guarded = False
try:
    delete_flow_clip(7, db=db)
except Exception as exc:  # noqa: BLE001
    _guarded = "broadcast" in str(getattr(exc, "detail", exc))
check("THE DELETE GUARD HOLDS for it", _guarded)

print("the catch-up puts the already-pressed clips on the channel")
db = fresh()
c = db.get(VideoClip, 7)
c.broadcast_at = datetime(2026, 12, 11, 9, 30)   # pressed before the fix
c.is_highlight = False
db.commit()
check("it is not on the channel yet", on_the_channel(db), [])
# The body of main._heal_broadcast_flags, against this session.
_rows = (db.query(VideoClip)
         .filter(VideoClip.broadcast_at.isnot(None),
                 VideoClip.is_highlight.is_(False)).all())
for _c in _rows:
    _c.is_highlight = True
db.commit()
check("the catch-up found it", [c.id for c in _rows], [7])
check("and it is on the channel now", on_the_channel(db), [7])
_again = (db.query(VideoClip)
          .filter(VideoClip.broadcast_at.isnot(None),
                  VideoClip.is_highlight.is_(False)).count())
check("a second boot finds nothing left to do", _again, 0)

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
