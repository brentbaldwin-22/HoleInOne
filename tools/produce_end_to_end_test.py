"""A produce that runs the single pass all the way to a clip row.

THE BUG THIS EXISTS FOR, and the gap that let it reach production.
`_url` was assigned inside `if clip is None:`. The single pass
creates its clip row BEFORE the encode -- it has to, because the
intro panel carries the player's name and the panels are drawn in
the same pass as the picture -- so on that path `clip` is already
set, the assignment never ran, and the swing report at the bottom
of the loop died on "cannot access local variable '_url'".

IT WAS LATENT FOR THE WHOLE CUTOVER. `GR_ONE_PASS` defaulted off,
so `_op_ok` was always False and the legacy branch always assigned
it. Turning the default on made every single produce hit it.

AND NOTHING WOULD HAVE CAUGHT IT. Every test of the cutover reads
the source -- which function calls which, which guard is where --
or calls `build_clip` directly, and `build_clip` is several layers
below the line that broke. pyflakes does not flag it. A static
"assigned only in a branch" check does not either, because the read
is nested inside the loop and the try rather than at the top of the
function; I wrote one and watched it pass on the broken code.

So this runs the thing. A real recording, a real database, the
single pass forced on, and a clip row has to come out.
"""
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.routers.admin as A  # noqa: E402
from app.models import Base, Course, LongVideoUpload, VideoClip  # noqa: E402

W, H, FPS, SECS = 640, 360, 30.0, 14.0
IMPACT = 120                      # f120 at 30fps = 4.0s in


def _video(path, seconds=SECS):
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc2=s=%dx%d:r=%s:d=%s" % (W, H, FPS, seconds),
         "-f", "lavfi", "-i", "sine=f=440:d=%s" % seconds,
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", str(path)], check=True)


def _run(td, *, one_pass, pts, label):
    """One produce, start to finish, on a fresh database."""
    import importlib

    os.environ["GR_ONE_PASS"] = "1" if one_pass else "0"
    from app.services import onepass as _op
    importlib.reload(_op)
    A.CLIPS_DIR = td
    tee, green = td / "tee.mp4", td / "green.mp4"
    if not tee.exists():
        _video(tee)
        _video(green)

    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    course = Course(name="Rivertowne Country Club", par3_holes=[8],
                    minutes_per_hole=14)
    db.add(course)
    db.flush()
    row = LongVideoUpload(
        course_id=course.id, camera_type="tee",
        tee_filename=tee.name, green_filename=green.name,
        base_captured_at=datetime(2026, 11, 2, 12, 0),
        processing_status="processing",
        edit_metrics={"swings": [{"idx": 0}]})
    db.add(row)
    db.flush()

    rep = {"swings": [{"idx": 0, "ball": [118.0, 310.0],
                       "launch_frame": IMPACT + 3,
                       "flight": pts, "impact_frame": IMPACT,
                       "flight_sec": 4.0, "candidates": []}]}
    ok_("[%s] the pipeline under test is the one selected" % label,
        _op.enabled() is one_pass)
    return A._d3_fast_produce(row, tee, db, rep, FPS, hole_number=8), db, td


# A plotted flight: the shape an operator's click-to-plot leaves.
PTS = [{"frame": IMPACT + 3 + i, "found": True,
        "x": 120.0 + i * 9.0, "y": 300.0 - i * 7.0 + i * i * 0.35}
       for i in range(22)]

with tempfile.TemporaryDirectory() as _td:
    _td = Path(_td)
    # ── 1. THE SINGLE PASS, WHICH IS WHAT SHIPS ─────────────────────
    out, db, td = _run(_td, one_pass=True, pts=PTS, label="one-pass")

    # ── THE ONE ASSERTION THAT MATTERS ──────────────────────────────
    ok_("the produce did not raise its way out",
        not str(out.get("error") or "").startswith("cannot access"),
        str(out.get("error"))[:160])
    ok_("it produced a clip", out.get("ok"), str(out.get("error"))[:200])
    _c = (out.get("clips") or [{}])[0]
    ok_("...with a clip id on it", _c.get("clip_id") is not None, str(_c))
    ok_("...and a url, which is the variable that was unbound",
        bool(_c.get("url")), str(_c))

    if _c.get("clip_id"):
        _row = db.get(VideoClip, _c["clip_id"])
        ok_("the clip row points at a file that exists",
            _row is not None and (td / Path(_row.source_url).name).exists(),
            str(_row and _row.source_url))
        ok_("...and the row's url matches the report's",
            _row is not None and _row.source_url == _c.get("url"))

    # ── AND IT WENT DOWN THE PATH WE THINK IT DID ───────────────────
    _p = (out.get("pipeline") or {}).get("0") or {}
    ok_("the single pass is what produced it",
        _p.get("used") == "one-pass",
        "%s — %s" % (_p.get("used"), _p.get("why")))
    ok_("the timing report names the swing and the pipeline",
        ((out.get("timing") or {}).get("swings") or [{}])[0].get("pipeline")
        == "one-pass")
    ok_("...and the style it drew",
        ((out.get("timing") or {}).get("swings") or [{}])[0].get("style")
        is not None)

    # ── 2. THE LEGACY PATH, WHICH IS THE ROLLBACK ───────────────────
    #
    # `_rv = None` and the hoisted `_url` are in code BOTH pipelines
    # run through. A fix for one that breaks the other would leave
    # GR_ONE_PASS=0 -- the documented way back -- broken.
    out2, db2, _ = _run(_td, one_pass=False, pts=PTS, label="legacy")
    ok_("[legacy] it produced a clip too", out2.get("ok"),
        str(out2.get("error"))[:200])
    _c2 = (out2.get("clips") or [{}])[0]
    ok_("[legacy] ...with a clip id and a url",
        _c2.get("clip_id") is not None and bool(_c2.get("url")), str(_c2))
    ok_("[legacy] ...and it really was the legacy path",
        ((out2.get("pipeline") or {}).get("0") or {}).get("used") != "one-pass"
        or not (out2.get("pipeline") or {}).get("0", {}).get("ok"))

    # ── 3. A SWING WITH NOTHING TO DRAW ─────────────────────────────
    #
    # The newest path of the three, and the one most likely to find a
    # variable the tracer branch always used to set.
    out3, _, _ = _run(_td, one_pass=True, pts=[], label="tracerless")
    ok_("[tracerless] a clip is still cut", out3.get("ok"),
        str(out3.get("error"))[:200])
    ok_("[tracerless] ...with no tracer on it",
        ((out3.get("pipeline") or {}).get("0") or {}).get("tracerless")
        is True,
        str((out3.get("pipeline") or {}).get("0")))

    # ── 4. A SUPERSEDED RENDER PUBLISHES NOTHING ────────────────────
    #
    # The newest-wins guard, exercised rather than read. Everything
    # up to the guard runs for real -- the encode happens, the file
    # is written, the clip row exists -- and then a newer save is
    # declared to have arrived. Nothing may survive that.
    from app.models import VideoClip as _VC  # noqa: E402

    _before = db.query(_VC).count()
    out4, db4, _ = None, None, None
    os.environ["GR_ONE_PASS"] = "1"
    import importlib  # noqa: E402

    from app.services import onepass as _op4  # noqa: E402

    importlib.reload(_op4)
    A.CLIPS_DIR = _td
    _eng4 = create_engine("sqlite://")
    Base.metadata.create_all(_eng4)
    db4 = sessionmaker(bind=_eng4)()
    _c4 = Course(name="Rivertowne Country Club", par3_holes=[8],
                 minutes_per_hole=14)
    db4.add(_c4)
    db4.flush()
    _row4 = LongVideoUpload(
        course_id=_c4.id, camera_type="tee",
        tee_filename=(_td / "tee.mp4").name,
        green_filename=(_td / "green.mp4").name,
        base_captured_at=datetime(2026, 11, 2, 12, 0),
        processing_status="processing",
        edit_metrics={"swings": [{"idx": 0}]})
    db4.add(_row4)
    db4.flush()
    _rep4 = {"swings": [{"idx": 0, "ball": [118.0, 310.0],
                         "launch_frame": IMPACT + 3, "flight": PTS,
                         "impact_frame": IMPACT, "flight_sec": 4.0,
                         "candidates": []}]}
    _files_before = {f.name for f in _td.glob("d3prod-*.mp4")}
    out4 = A._d3_fast_produce(_row4, _td / "tee.mp4", db4, _rep4, FPS,
                              hole_number=8,
                              should_publish=lambda: False)
    _c = (out4.get("clips") or [{}])[0]
    ok_("[superseded] the swing is reported as superseded",
        _c.get("superseded") is True, str(_c))
    ok_("[superseded] ...and no clip id is published",
        _c.get("clip_id") is None, str(_c))
    ok_("[superseded] ...and the run did not claim success",
        not out4.get("ok"), str(out4.get("ok")))
    ok_("[superseded] no clip row survives in the database",
        db4.query(_VC).count() == 0, str(db4.query(_VC).count()))
    # NOT JUST THE CLIP. The clean copy is written before the guard
    # runs and `_KEEP_MARKERS` protects `_clean` names from every
    # retention sweep -- so an abandoned one would sit there forever.
    # This assertion is what found that.
    _files_after = {f.name for f in _td.glob("d3prod-*.mp4")}
    ok_("[superseded] ...and every file it wrote was removed",
        _files_after == _files_before,
        "left behind: %s" % sorted(_files_after - _files_before))
    ok_("[superseded] ...including the clean copy, which no sweep "
        "would ever reclaim",
        not [f for f in _files_after - _files_before if "_clean" in f],
        str(sorted(_files_after - _files_before)))

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
