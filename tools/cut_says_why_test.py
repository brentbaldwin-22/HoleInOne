#!/usr/bin/env python3
"""A cut that fails has to say what went wrong.

#2182: "500: ffmpeg could not cut the tee angle", on a 45s recording
with the window well inside it, and the owner's question was the right
one -- "why am I getting this all of a sudden?" The honest answer was
that nobody could tell, because the code had not kept the reason.

`cut_segment` had two failure paths and both discarded it. The first
logged the command and the exit code; ffmpeg's own sentence went to
the server's stderr, detached from the request that caused it. The
second -- ffmpeg exiting ZERO and writing an empty file, which is
exactly what a damaged or half-uploaded source does -- returned False
with no log at all. A source that never finished uploading, a disk
with nothing left on it, and a window past the end of the data are
three problems with three different fixes, and the operator got one
sentence for all three.

Run against real ffmpeg and real broken files, because the whole
point is what ffmpeg says, and a fake cannot be wrong in the ways
ffmpeg is wrong.

    python3 tools/cut_says_why_test.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.video import cut_segment, have_ffmpeg  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


if not have_ffmpeg():
    print("ffmpeg not available — skipping")
    sys.exit(0)

TMP = Path(tempfile.mkdtemp(prefix="cutwhy-"))
try:
    GOOD = TMP / "good.mp4"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc=size=320x180:rate=30", "-t", "20",
         "-c:v", "libx264", "-g", "60", "-keyint_min", "60",
         "-sc_threshold", "0", "-pix_fmt", "yuv420p", str(GOOD)],
        check=True, capture_output=True)

    # ── A CUT THAT WORKS IS UNCHANGED ─────────────────────────────
    _w: list = []
    ok_("a good cut still returns True",
        cut_segment(GOOD, TMP / "a.mp4", 5.0, 12.0, fast=True, why=_w) is True)
    ok_("...and says nothing when there is nothing to say", _w == [],
        "got %r" % (_w,))
    ok_("...and the old call shape still works",
        cut_segment(GOOD, TMP / "b.mp4", 5.0, 12.0, fast=True) is True,
        "seventeen callers pass no `why`")

    # ── A HALF-UPLOADED SOURCE ────────────────────────────────────
    #
    # The shape that produced #2182's symptom locally: the container's
    # header is gone, so nothing downstream can read it at all.
    TRUNC = TMP / "trunc.mp4"
    shutil.copy(GOOD, TRUNC)
    os.truncate(TRUNC, int(os.path.getsize(TRUNC) * 0.55))
    _w = []
    ok_("a damaged source fails", cut_segment(TRUNC, TMP / "c.mp4", 5.0, 12.0,
                                              fast=True, why=_w) is False)
    ok_("...and the reason comes back", len(_w) == 1 and _w[0].strip() != "",
        "got %r" % (_w,))
    ok_("...and it is ffmpeg's own sentence, not a category",
        any(k in _w[0].lower() for k in
            ("invalid data", "moov", "error opening", "end of file")),
        "got %r" % (_w[0] if _w else None,))
    ok_("...and no stub file is left behind",
        not (TMP / "c.mp4").exists())

    # ── A WINDOW PAST THE END OF THE DATA ─────────────────────────
    #
    # Measured here rather than assumed, and it is not what I expected
    # going in: a fast cut at 60s of a 20s file does NOT fail. ffmpeg
    # clamps the seek to the last keyframe and hands back the last GOP
    # of the file, so `cut_segment` returns True on a cut holding
    # two seconds of the wrong moment.
    #
    # That is a worse shape than #2182's -- a failure that reads like
    # a SUCCESS -- but it is not what #2182 was, and the hand-cut
    # endpoint is already closed to it: it refuses an impact at or
    # past the recording's duration, and clamps the end to it. So
    # what is pinned here is that guard, because the guard is the
    # only thing standing in front of this.
    _w = []
    _past = cut_segment(GOOD, TMP / "d.mp4", 60.0, 72.0, fast=True, why=_w)
    ok_("a window past the end does not fail -- it returns the wrong GOP",
        _past is True and _w == [],
        "behaviour changed; the endpoint guard below is now load-bearing "
        "for a different reason")
    _pf0 = (ROOT / "backend" / "app" / "routers" /
            "production_flow.py").read_text()
    ok_("...so the endpoint refuses an impact past the end",
        "is past the end of this %.2fs recording" in _pf0)
    ok_("...and clamps the window to the recording",
        "end = min(end, _dur)" in _pf0)

    # ── A FULL DISK IS SAID IN THE OPERATOR'S TERMS ───────────────
    #
    # What #2182 actually was. The Storage card read "100% used --
    # writes are failing or about to" the whole time, on a different
    # page, and the cutting room said "ffmpeg could not cut the tee
    # angle" on every clip. Nothing connected the two.
    import app.services.video as V  # noqa: E402
    _real = V.shutil.disk_usage

    class _Usage:
        total, used = 42_090_000_000, 42_090_000_000
        free = 10_000_000          # 0.01 GB

    V.shutil.disk_usage = lambda _p: _Usage()
    try:
        _w = []
        _full = cut_segment(GOOD, TMP / "e.mp4", 5.0, 12.0, fast=True, why=_w)
    finally:
        V.shutil.disk_usage = _real
    ok_("a cut onto a full disk fails", _full is False)
    ok_("...before ffmpeg runs, so no half file is left",
        not (TMP / "e.mp4").exists())
    ok_("...and says the disk is full in words, not ffmpeg's",
        _w and "disk is full" in _w[0], "got %r" % (_w,))
    ok_("...and names the control that fixes it",
        _w and "Storage card" in _w[0] and "cached images" in _w[0],
        "got %r" % (_w,))
    ok_("...and reports how little is left",
        _w and "0.01 GB" in _w[0], "got %r" % (_w,))
    # IT MUST NOT BECOME A RETENTION POLICY. A threshold anywhere near
    # the sweeper's floor would start refusing work on a disk the
    # sweeper is perfectly happy with.
    from app.config import settings as _st  # noqa: E402
    ok_("the refusal threshold sits well below the sweeper's floor",
        V._CUT_MIN_FREE_BYTES < _st.clip_retention_min_free_gb * 1e9 / 4,
        "%.2f GB vs a %.1f GB floor"
        % (V._CUT_MIN_FREE_BYTES / 1e9, _st.clip_retention_min_free_gb))
    ok_("a disk with room is not refused",
        cut_segment(GOOD, TMP / "f.mp4", 5.0, 12.0, fast=True) is True)

    # ── THE ENDPOINT PUTS IT ON THE CARD ──────────────────────────
    _pf = (ROOT / "backend" / "app" / "routers" /
           "production_flow.py").read_text()
    # .find, not .index: when this is backed out the check has to
    # REPORT, not raise. A test that dies on the thing it is testing
    # tells you less than one that says which line is missing.
    _at = _pf.find("ffmpeg could not cut the tee angle at")
    ok_("the endpoint names the reason in its 500", _at >= 0,
        "the message is still the bare category")
    _near = _pf[max(0, _at - 400):_at + 400] if _at >= 0 else ""
    ok_("the hand-cut endpoint no longer raises a bare sentence",
        '500, "ffmpeg could not cut the tee angle")' not in _pf)
    ok_("...it passes a collector to cut_segment",
        "why=_tee_why" in _pf)
    ok_("...and puts the reason in the 500 the card shows",
        "_tee_why[0] if _tee_why" in _near)
    ok_("...with the window, so a bad window is obvious on sight",
        "%.1f-%.1fs" in _near)

    # ── AND THE LOG, FOR THE CALLERS THAT PASS NOTHING ────────────
    _v = (ROOT / "backend" / "app" / "services" / "video.py").read_text()
    _fn_at = _v.find("def cut_segment(")
    _fn_nx = _v.find("\nclass ", _fn_at) if _fn_at >= 0 else -1
    _fn = _v[_fn_at:_fn_nx] if _fn_at >= 0 and _fn_nx > 0 else ""
    ok_("every failure path logs, not just the ones with a collector",
        _fn.count("_why(") == 4 and "log.warning" in _fn,
        "found %d _why calls" % _fn.count("_why("))
    ok_("the empty-output path is no longer a bare return",
        "ffmpeg wrote no frames" in _fn)
    ok_("stderr is captured now",
        "capture_output=True" in _fn,
        "without this the reason goes to the server's own stderr")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
