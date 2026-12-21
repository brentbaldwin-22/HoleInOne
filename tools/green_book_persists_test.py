#!/usr/bin/env python3
"""A green camera's calibration, and the page it was set up from, stay put.

THE ASK, IN THE OPERATOR'S WORDS: "if i set that calibration (also
upload the green graphic), have that persist for every swing until
it's changed."

HALF OF THAT WAS ALREADY TRUE AND INVISIBLE. The fit is a column on
the camera row and every swing measures through it, so it already
stood until changed -- but the screen said only "ready", and a stored
fit looked exactly like no fit at all. The other half was not true:
the page was read in the browser and thrown away, so checking a
distance meant finding the screenshot again and dragging an untouched
rectangle onto the green from scratch.

WHAT IS PINNED HERE is the part that can rot quietly: that the page
and its corners survive, that they are stamped with the fit they
produced so a camera re-done another way cannot show stale corners as
live, and that replacing the page does not leave corners pinned to
pixels that have moved.

    python3 tools/green_book_persists_test.py
"""
import asyncio
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from starlette.datastructures import Headers, UploadFile  # noqa: E402

from app.database import Base  # noqa: E402
from app.models import Camera, Course  # noqa: E402
from app.routers.admin import (  # noqa: E402
    GREEN_BOOKS_DIR, calibrate_green_camera, clear_green_book,
    get_green_calibration, upload_green_book,
)

FAILED = []


def book(db):
    """This camera's stored page, never None, so a missing key fails the
    check that asks for it rather than raising past it.

    EXPIRED FIRST, so this is a READ OF THE DATABASE and not of the
    object still sitting in the session. A JSON column mutated in place
    is not flagged dirty and never reaches the disk, and every check in
    this file would pass anyway off the in-memory copy -- a failure
    that reads like a result, which is how "it persists" gets claimed
    for something that does not.
    """
    db.expire_all()
    return dict((db.get(Camera, 8).green_book or {}))


def readback(db):
    return dict((get_green_calibration(8, db=db) or {}).get("book") or {})


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


def fresh():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    db.add(Course(id=1, name="Rivertowne"))
    db.add(Camera(id=8, course_id=1, assigned_hole=8, assigned_role="green"))
    db.commit()
    return db


# A square of green, seen square-on: four corners, no perspective. The
# point of this file is what gets KEPT, not what gets fitted.
CORNERS = [[100, 100], [900, 100], [900, 700], [100, 700]]
# Where the four controls -- move, size, rotate, tilt -- were left. It
# is these that reopen the page exactly where it was placed; the
# corners are what the fit is computed from.
PARAMS = {"cx": 500.0, "cy": 400.0, "s": 400.0, "rot": 0.0, "tilt": 0.0}
WORLD = [[-30.0, 30.0], [30.0, 30.0], [30.0, -30.0], [-30.0, -30.0]]


def _png(w, h):
    """A real image of a given size, encoded the way a browser would
    hand one over."""
    import cv2
    import numpy as np

    img = np.full((h, w, 3), 160, dtype=np.uint8)
    # A grid, so the page is at least plausibly a yardage book.
    img[::20, :, :] = 40
    img[:, ::20, :] = 40
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return bytes(buf)


def _upload(db, data, name="page.png"):
    f = UploadFile(file=io.BytesIO(data), filename=name,
                   headers=Headers({"content-type": "image/png"}))
    return asyncio.run(upload_green_book(8, image=f, db=db))


print(__doc__.strip().splitlines()[0])
print()

print("the fit and its working are saved together")
db = fresh()
r = calibrate_green_camera(8, payload={
    "image_points": CORNERS, "world_points": WORLD,
    "book": {"corners": CORNERS, "params": PARAMS, "turned": True,
             "feet_per_px": 0.0484, "pitch_px": 61.9, "dims": [1986, 1889]},
}, db=db)
cam = db.get(Camera, 8)
check("the camera is calibrated", bool(cam.green_homography.get("homography")))
# FOUR POINTS FIT EXACTLY, so there is no residual and the endpoint
# reports None rather than a 0.00 that reads as perfect.
check("...with no residual to report, and it says so",
      r["rms_error_ft"], None)
check("the corners are kept", book(db).get("corners"), CORNERS)
check("...with the turn", book(db).get("turned"), True)
check("...and the scale that was measured off the grid",
      book(db).get("feet_per_px"), 0.0484)
# WITHOUT THESE the page reopens re-derived from four rounded corners
# instead of exactly where it was put, and every visit walks the
# calibration a little.
check("...and the control positions themselves",
      book(db).get("params"), PARAMS)
# THE STAMP IS THE WHOLE POINT OF STORING THEM SEPARATELY: it says
# which fit these corners produced.
check("...stamped with the fit they produced",
      book(db).get("fit_at"),
      cam.green_homography.get("calibrated_at"))
check("and the calibration reads back as the live one",
      readback(db).get("fit_is_this_one"), True)

print("a camera re-done another way keeps its page, loses its claim")
# The typed flow sends no book. It must not silently delete the page --
# the page is the green, and the green did not change -- but the
# corners now describe an older mapping, and an outline drawn from
# them would look live.
calibrate_green_camera(8, payload={
    "image_points": [[110, 100], [900, 100], [900, 700], [100, 700]],
    "world_points": WORLD,
}, db=db)
cam = db.get(Camera, 8)
check("the page and corners are still there",
      book(db).get("corners"), CORNERS)
check("...but they no longer describe the live fit",
      readback(db).get("fit_is_this_one"), False)

print("the page is stored once, against the camera")
db = fresh()
_upload(db, _png(1986, 1889))
cam = db.get(Camera, 8)
check("there is a url to fetch it back by",
      book(db).get("url"), "/uploads/green_books/cam_8.jpg")
check("...and it is on disk where that url points",
      (GREEN_BOOKS_DIR / "cam_8.jpg").exists())
# DIMENSIONS READ OFF THE FILE, not taken from the browser: every
# stored corner is measured against them.
check("...with the dimensions read off the real file",
      book(db).get("dims"), [1986, 1889])

print("replacing the page does not leave the corners behind")
calibrate_green_camera(8, payload={
    "image_points": CORNERS, "world_points": WORLD,
    "book": {"corners": CORNERS, "params": PARAMS, "turned": True,
             "feet_per_px": 0.0484, "pitch_px": 61.9, "dims": [1986, 1889]},
}, db=db)
check("the corners are there to begin with",
      bool(book(db).get("corners")))
# SAME PAGE, RE-UPLOADED: a re-screenshot of the same green at the
# same size describes the same pixels, so the work is not thrown away.
_upload(db, _png(1986, 1889))
check("re-uploading the same size keeps them",
      book(db).get("corners"), CORNERS)
# A DIFFERENT PAGE IS DIFFERENT PIXELS. Corners carried over would put
# the outline somewhere arbitrary and look like a stored fit.
_upload(db, _png(1200, 900))
cam = db.get(Camera, 8)
check("a different-sized page drops them",
      "corners" in book(db), False)
check("...and the control positions with them", "params" in book(db), False)
check("...and drops the claim with them", "fit_at" in book(db), False)
check("...while the calibration itself is untouched",
      bool(db.get(Camera, 8).green_homography.get("homography")))

print("forgetting the page is not forgetting the calibration")
out = clear_green_book(8, db=db)
check("the page is gone", db.get(Camera, 8).green_book, None)
check("...and the file with it", (GREEN_BOOKS_DIR / "cam_8.jpg").exists(),
      False)
check("the fit still measures every swing", out["calibration_kept"], True)

print("a file that is not an image is refused, not stored")
# A REFUSAL HERE IS A SENTENCE ON SCREEN. Stored, it would be an
# overlay that never appears and no reason given.
db = fresh()
try:
    _upload(db, b"this is not a picture", name="notes.txt")
    check("refused", False)
except Exception as exc:  # noqa: BLE001
    check("refused with a 400", getattr(exc, "status_code", None), 400)
check("...and nothing was recorded against the camera",
      db.get(Camera, 8).green_book, None)

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
