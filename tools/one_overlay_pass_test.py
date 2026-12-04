#!/usr/bin/env python3
"""Both overlays go on in one encode, not two.

43.6s OF 184s TO ADD TWO PNGs. The intro panels and the distance
plate were separate ffmpeg calls, each a full decode and re-encode of
the finished 1080p60 clip. They are both `overlay` filters on a still
image, so they chain -- the plate last, which is the order the two
calls had and the reason the plate is not painted over.

Measured on a 10s 1080p60 clip: 10.6s as two passes, 5.0s as one, and
the plate row of the output agrees to within encoding noise. It also
removes a quality generation, which was the other half of what the
second pass cost.

    python3 tools/one_overlay_pass_test.py
"""
import inspect
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402
from app.services import intro_overlay as IO  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])
_adm = (ROOT / "backend/app/routers/admin.py").read_text()
_io = inspect.getsource(IO.apply_intro_overlay)

print("\n1. the intro pass can draw the plate")
check("it takes the plate's text", "plate_text: str | None = None" in _io)
check("...and when it rests", "plate_rest_at_sec" in _io)
check("the plate overlay is chained last, so nothing paints over it",
      _io.index("[vp];[vp][") > _io.index("overlay=x='{right_x_expr}'"))
check("the tail is prepended, since the drop is scheduled against it",
      'filter_complex.replace("[0:v]", "[tp]", 1)' in _io)
# INPUT INDICES ARE COUNTED, NOT WRITTEN DOWN. The target sign is
# optional, so a hard-coded [3:v] for the plate would point at the
# wrong input on exactly the clips that have a target.
check("input indices are counted", "_n = 3" in _io and "_n += 1" in _io)

print("\n1b. THE FUNCTION THE PRODUCE ACTUALLY CALLS takes them")
# THIS IS THE ONE THAT WAS MISSING, and it cost a production run:
# "apply_intro_overlay_inplace() got an unexpected keyword argument
# 'plate_text'". The plate moved into the intro's pass, the produce
# calls the _inplace wrapper, and the wrapper had a fixed argument
# list. Every assertion above passed while the produce could not run,
# because they all exercised `apply_intro_overlay` directly -- which
# is not what the produce calls.
import inspect as _i  # noqa: E402
_sig = _i.signature(IO.apply_intro_overlay_inplace)
check("the wrapper forwards whatever the plate needs",
      any(p.kind == p.VAR_KEYWORD for p in _sig.parameters.values()))
try:
    IO.apply_intro_overlay_inplace(Path("/nonexistent-xyz.mp4"), "P", "C",
                                   8, 3, 165, plate_text="142 YDS",
                                   plate_rest_at_sec=6.0)
    _called = True
except TypeError:
    _called = False
check("...and the produce's exact call reaches it", _called)

print("\n2. the produce measures the plate and hands it over")
check("the measurement can be collected instead of stamped",
      "stamp=None" in _adm and "_stamp = stamp or _stamp_distance_plate"
      in _adm)
check("the produce collects it", "stamp=_collect_plate" in _adm)
check("...and passes it to the one overlay call",
      "plate_text=_plate_spec.get(\"text\")" in _adm)
check("nothing stamps the plate on its own pass any more",
      "_apply_distance_plate(db, row, clip, final, _slot,\n"
      "                                              rep=out, "
      "rest_at_sec=_rest_at)" in _adm, False)
check("the landing clock is still read once and checked once",
      "def _plate_rest_at(" in _adm)
# ── EVERY BRANCH THAT STAMPS, NOT JUST THE LAST ONE ───────────────
#
# `_apply_distance_plate` has THREE places that draw the plate: the
# operator's own marks, the hole's pin, and the calibration. I routed
# only the last through the collector, so on any swing where somebody
# had marked the pin -- which is most of them -- the early branch
# returned after burning the plate in on its own pass and the clip was
# still encoded twice. "ffmpeg overlay 46.3s x2" on #2027: half that
# run, after the merge was supposed to have removed it.
import re as _re  # noqa: E402
_body = _adm[_adm.index("def _apply_distance_plate("):
             _adm.index("def _saved_green_track(")]
check("no branch calls the stamper directly any more",
      len(_re.findall(r"^\s+(?:if [^\n]*and )?_stamp_distance_plate\(",
                      _body, _re.M)), 0)
check("...they all go through the one the caller can replace",
      len(_re.findall(r"_stamp\(", _body)) >= 3)
check("...which is settled before the first branch can use it",
      _body.index("_stamp = stamp or _stamp_distance_plate")
      < _body.index("_text_h"))

if not IO._have_ffmpeg():
    print("\n(ffmpeg missing — the graph itself is not checked)")
else:
    print("\n3. and the graph builds a real clip, every shape of it")
    with tempfile.TemporaryDirectory() as _d:
        d = Path(_d)
        src = d / "in.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", "testsrc2=s=640x360:r=30:d=6", "-f", "lavfi",
             "-i", "sine=f=440:d=6", "-c:v", "libx264", "-preset",
             "ultrafast", "-c:a", "aac", "-pix_fmt", "yuv420p", str(src)],
            check=True, timeout=300)

        def dur(p):
            r = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries",
                 "format=duration", "-of", "csv=p=0", str(p)],
                capture_output=True, text=True)
            try:
                return round(float(r.stdout.strip()), 1)
            except ValueError:
                return None

        a = d / "intro.mp4"
        check("intro alone still works",
              bool(IO.apply_intro_overlay(src, a, "P", "Course", 8, 3, 165)))
        check("...and does not add a tail", dur(a), 6.0)
        b = d / "both.mp4"
        check("intro + plate builds",
              bool(IO.apply_intro_overlay(src, b, "P", "Course", 8, 3, 165,
                                          plate_text="142 YDS",
                                          plate_rest_at_sec=4.0)))
        check("...and adds the plate's tail", dur(b), 8.5)
        c = d / "all.mp4"
        # THE SHAPE THAT WOULD CATCH A WRONG INPUT INDEX.
        check("intro + target sign + plate builds",
              bool(IO.apply_intro_overlay(src, c, "P", "Course", 8, 3, 165,
                                          target_xy=(400, 150),
                                          plate_text="142 YDS",
                                          plate_rest_at_sec=4.0)))
        check("...to the same length", dur(c), 8.5)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
