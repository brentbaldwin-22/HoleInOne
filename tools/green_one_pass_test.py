#!/usr/bin/env python3
"""The green half is encoded twice, not three times.

ONE CLIP, THREE ENCODES OF THE SAME SIX SECONDS: an ffmpeg cut out of
the recording, the comet pass over that cut, then the composite over
the result. The first changed no pixel the comet pass does not read
anyway, and cost 18.2s of the 184s on swing 1001 of #2031.

`render_comet` reads the recording and writes the window now. The cut
runs only when nothing was drawn, which is the swing with no descent
-- there it is the one encode it always was, instead of the first of
two.

THE THING THAT MUST NOT MOVE IS THE FRAME ALIGNMENT. A comet drawn a
few frames out puts the ball on the green before it lands, which is
the fault that cost days on #1910 and #1002. So the seek is confirmed
and falls back to walking with `grab()`, and this test draws the same
comet both ways over a recording whose every frame is numbered on its
own face, then compares them pixel by pixel.

    python3 tools/green_one_pass_test.py
"""
import inspect
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import green_flight as gf, video  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])
_adm = (ROOT / "backend/app/routers/admin.py").read_text()
_rc = inspect.getsource(gf.render_comet)

print("\n1. the comet can read the recording itself")
check("it takes a seek and a length",
      "seek_to: int | None = None" in _rc and "n_frames: int | None = None"
      in _rc)
check("the seek is CONFIRMED, not trusted",
      "cap.get(cv2.CAP_PROP_POS_FRAMES) or -1) != _skip" in _rc)
check("...and walks with grab() when it will not confirm",
      "while _walked < _skip and cap.grab()" in _rc)
check("it stops at the end of the window", "idx > int(n_frames)" in _rc)

print("\n2. the produce stopped cutting first")
# BY WHAT IT PASSES, not by how it is indented. Wrapping the call in a
# timer re-indented it and this read as the comet reverting to the cut.
import re as _re  # noqa: E402
# ALL THE CALL SITES, not the first one: `_render_green_comet` is not
# the only caller, and matching whichever came first in the file read
# the wrong one and reported the produce as reverted.
_calls = _re.findall(r"gf\.render_comet\((.{0,200}?)\)", _adm, _re.S)
check("the comet is handed the recording and the window",
      any("green_path, green_seg" in c and "seek_to=_first" in c
          and "n_frames=_nf" in c for c in _calls))
# AND IT IS ON THE CLOCK NOW: a full decode, draw and re-encode of the
# green half that used to land in "everything else".
check("...and timed, not left in the remainder",
      'with _pt("green_comet")' in _adm)
# STRICTER NOW: the comet usually comes back as a transparent LAYER,
# and then there is no cut of the green at all — the composite seeks
# the recording and overlays while it re-encodes. The cut is what is
# left when neither a layer nor a drawn comet produced a green half.
check("the cut runs only when nothing else produced a green",
      "if _glayer is None and not green_seg.exists():" in _adm)
check("...and is still the same cut it always was",
      "cut_segment(\n                                green_path, green_seg, g0,"
      in _adm)

if not video.have_ffmpeg():
    print("\n(ffmpeg missing — the frames themselves are not compared)")
else:
    try:
        import cv2
        import numpy as np
    except ImportError:
        cv2 = None
    if cv2 is None:
        print("\n(cv2/numpy missing — the frames are not compared)")
    else:
        print("\n3. and it lands on exactly the same frames")
        with tempfile.TemporaryDirectory() as _d:
            d = Path(_d)
            W, H, FPS, N = 320, 240, 30.0, 300
            raw = d / "raw.mp4"
            vw = video.FrameWriter(d / "t.mp4", FPS, (W, H))
            for n in range(N):
                f = np.zeros((H, W, 3), dtype=np.uint8)
                cv2.putText(f, str(n), (10, 120), cv2.FONT_HERSHEY_SIMPLEX,
                            2, (255, 255, 255), 3)
                vw.write(f)
            vw.release()
            (d / "t.mp4").rename(raw)

            G0, SECS = 4.0, 2.0
            first = int(round(G0 * FPS))
            nfr = int(round(SECS * FPS))
            pts = [{"frame": first + k, "x": 50 + 2 * k, "y": 60 + 3 * k}
                   for k in range(20)]

            cut = d / "cut.mp4"
            check("the old way still cuts",
                  bool(video.cut_segment(raw, cut, G0, G0 + SECS,
                                         seek_pad_sec=5.0)))
            a_out, b_out = d / "a.mp4", d / "b.mp4"
            check("...and draws on the cut",
                  bool(gf.render_comet(cut, a_out, pts, first)))
            check("the new way draws straight off the recording",
                  bool(gf.render_comet(raw, b_out, pts, first,
                                       seek_to=first, n_frames=nfr)))

            def frames(p):
                c = cv2.VideoCapture(str(p))
                out = []
                while True:
                    ok, fr = c.read()
                    if not ok:
                        break
                    out.append(fr)
                c.release()
                return out

            a, b = frames(a_out), frames(b_out)
            check("the same number of frames", len(b), len(a))
            _n = min(len(a), len(b))
            _d_ = [float(np.abs(a[i].astype(int) - b[i].astype(int)).mean())
                   for i in range(_n)] or [99.0]
            # Encoding noise only. A frame of misalignment on this
            # fixture puts a different NUMBER on screen and the
            # difference is tens, not tenths.
            check("...carrying the same pictures", max(_d_) < 2.0)
            print("     worst frame differs by %.2f (encode noise)"
                  % max(_d_))

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
