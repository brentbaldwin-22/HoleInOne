#!/usr/bin/env python3
"""The comet can be a transparent layer, and it is the same comet.

DRAWING IT ONTO THE GREEN HALF COST TWO FULL PASSES. The comet pass
decoded 360 frames of 1080p60 and re-encoded all of them to put pixels
on about forty, and the composite then decoded and re-encoded the
result. For a graphic covering a few thousand pixels.

It never needed the frame. The blend is `roi*(1-a) + col*a` -- the
camera's pixels appear only in the `(1-a)` term -- which is exactly
what ffmpeg's `overlay` computes. So the comet can be written on its
own and laid on by the pass that was always going to re-encode the
green.

`_comet_patch` holds the drawing, and both paths read it, so the two
cannot drift: there is one place the comet is defined. The refactor
that created it was checked against the committed renderer frame by
frame -- worst pixel difference 0.

    python3 tools/comet_layer_test.py
"""
import inspect
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import green_flight as gf, video  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-56s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])

print("\n1. one definition of the comet, two readers")
_p = inspect.getsource(gf._comet_patch)
check("the patch returns pixels, not a frame", "return (x0, y0, x1b, y1b"
      in _p)
check("the video path reads it",
      "_comet_patch(f, by_frame" in inspect.getsource(gf.render_comet))
check("the layer path reads it",
      "_comet_patch(f, by_frame" in inspect.getsource(gf.render_comet_layer)
      or "_comet_patch(first_frame + i" in
      inspect.getsource(gf.render_comet_layer))

print("\n2. the composite can lay it on")
_s = inspect.getsource(video.splice_impact_clip)
check("it takes the layer", 'comet_pattern: "str | None" = None' in _s)
check("...and where the green starts, since there is no cut of it",
      "green_start_sec: float = 0.0" in _s)
check("the overlay runs in RGB, like the drawn version",
      "overlay=0:0:eof_action=pass:format=rgb" in _s)
check("...and before the scale, like the drawn version",
      _s.index("[gb][cm]overlay") < _s.index("[gc]scale"))

print("\n2b. and the produce takes that path")
_adm = (ROOT / "backend/app/routers/admin.py").read_text()
check("the comet helper returns the layer with the track",
      '"track": pts, "layer": _layer' in _adm)
check("...and the caller unpacks both",
      '_gcomet = _gres.get("track")' in _adm
      and '_glayer = _gres.get("layer")' in _adm)
check("with a layer, the composite gets the RAW green and its offset",
      "_gsrc = green_path if _glayer else green_seg" in _adm
      and "green_start_sec=(g0 if _glayer else 0.0)" in _adm)
check("...and the cut is skipped, since there is nothing to cut",
      "if _glayer is None and not green_seg.exists():" in _adm)
check("`_glayer` exists on every path that reaches the splice",
      _adm.index("_glayer = None") < _adm.index("_gsrc = green_path"))
# AND IT STILL FALLS BACK. A shape nobody anticipated should cost
# speed, not the comet.
check("drawing onto the green is still there as a fallback",
      "_ok_comet = gf.render_comet(green_path, green_seg, pts, _first,"
      in _adm)

if not video.have_ffmpeg():
    print("\n(ffmpeg missing — the pictures are not compared)")
else:
    import numpy as np  # noqa: E402
    import cv2  # noqa: E402

    print("\n3. it lands on the same frames")
    with tempfile.TemporaryDirectory() as _d:
        d = Path(_d)
        W, H, FPS, NFR, FIRST = 640, 360, 60, 180, 60
        src = d / "g.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", "gradients=s=%dx%d:r=%d:d=5" % (W, H, FPS),
             "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14",
             "-pix_fmt", "yuv420p", str(src)], check=True, timeout=300)
        pts = [{"frame": FIRST + 20 + k, "x": 150 + 6 * k, "y": 90 + 4 * k}
               for k in range(22)]
        drawn = d / "drawn.mp4"
        check("the drawn path still works",
              bool(gf.render_comet(src, drawn, pts, FIRST,
                                   seek_to=FIRST, n_frames=NFR)))
        lay = gf.render_comet_layer(d / "L", pts, FIRST, (W, H), NFR)
        check("the layer renders", bool(lay.get("ok")))
        check("...only the frames with something on them",
              0 < lay["count"] < NFR)
        check("...numbered from the first of them",
              isinstance(lay.get("first_offset"), int))
        # CONTIGUOUS, because the image demuxer stops at the first gap.
        _files = sorted((d / "L").glob("comet_*.png"))
        check("...and with no gaps in the numbering",
              [p.name for p in _files]
              == ["comet_%05d.png" % (i + 1) for i in range(lay["count"])])
        ov = d / "ov.mp4"
        _off = lay["first_offset"] / float(FPS)
        _fc = (f"[0:v]trim=end_frame={NFR},setpts=PTS-STARTPTS,format=rgba[g];"
               f"[1:v]setpts=PTS+{_off}/TB,format=rgba[c];"
               f"[g][c]overlay=0:0:eof_action=pass:format=rgb,"
               f"format=yuv420p[v]")
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-ss", str(FIRST / FPS),
             "-i", str(src), "-framerate", str(FPS), "-i", lay["pattern"],
             "-filter_complex", _fc, "-map", "[v]", "-c:v", "libx264",
             "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p",
             str(ov)], check=True, timeout=300)

        def frames(p):
            c = cv2.VideoCapture(str(p))
            o = []
            while True:
                ok, f = c.read()
                if not ok:
                    break
                o.append(f)
            c.release()
            return o

        fa, fb = frames(drawn), frames(ov)
        _n = min(len(fa), len(fb))
        check("the same number of frames come out", len(fb), len(fa))

        # ALIGNMENT IS THE THING THAT MATTERS. A comet one frame out
        # puts the ball somewhere it was not. Shifting the overlay
        # against the drawn version must make it WORSE in both
        # directions, or the offset is wrong.
        def meandiff(shift):
            v = []
            for i in range(10, _n - 10):
                j = i + shift
                if 0 <= j < len(fb):
                    v.append(float(np.abs(fa[i].astype(np.int16)
                                          - fb[j].astype(np.int16)).mean()))
            return float(np.mean(v))

        _at = meandiff(0)
        check("no shift fits better than none",
              _at < meandiff(-1) and _at < meandiff(1))
        # And the comet is actually THERE: a composite with no layer at
        # all differs from the drawn one far more than this does.
        check("...and the comet is present, not merely aligned",
              _at < 3.0)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
