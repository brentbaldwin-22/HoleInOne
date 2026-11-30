#!/usr/bin/env python3
"""Rendered frames land as H.264, not as mp4v.

THE FIRST GENERATION WAS THE WORST ONE. Every renderer wrote its
frames with `cv2.VideoWriter(fourcc="mp4v")` -- MPEG-4 Part 2, a
codec a generation behind H.264, through a wrapper that exposes no
quality or bitrate setting at all. That file is generation 1 of a
produced clip: the composite, the distance plate and the intro
overlay each re-compress it afterwards, so three later encodes spent
their bits on MPEG-4 ASP's blocking instead of on the picture. Grass
and sky gradients under a tracer are where that codec is weakest and
what every one of these clips is of.

It is not even a trade. On 180 frames of 1080p60 the old writer took
3.3s and wrote 104MB; this takes 3.1s and writes 25MB. A quarter of
the bytes reach the disk, which pays for the better encode.

    python3 tools/frame_writer_test.py
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import video  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])

print("\n1. nothing in the pipeline writes mp4v any more")
_hits = []
for _f in sorted((ROOT / "backend/app").rglob("*.py")):
    _t = _f.read_text(encoding="utf-8", errors="replace")
    if "VideoWriter_fourcc" in _t:
        _hits.append(_f.relative_to(ROOT).as_posix())
# The one survivor is FrameWriter's OWN fallback, which is the point:
# a worse codec is a worse clip, no clip is a job done again.
check("the only mp4v writer left is the fallback",
      _hits, ["backend/app/services/video.py"])
for _mod, _name in (("ai_tracer", "the tracer render"),
                    ("green_flight", "the green comet"),
                    ("tracer", "the older tracer"),
                    ("video", "the vertical pan")):
    _t = (ROOT / ("backend/app/services/%s.py" % _mod)).read_text()
    check("%s uses FrameWriter" % _name, "FrameWriter(" in _t)

if not video.have_ffmpeg():
    print("\n(ffmpeg not installed — the encode itself is not checked)")
else:
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is None:
        print("\n(numpy missing — the encode itself is not checked)")
    else:
        print("\n2. the file it writes really is H.264")
        W, H, FPS, N = 320, 240, 30.0, 24
        with tempfile.TemporaryDirectory() as _d:
            _out = Path(_d) / "w.mp4"
            fw = video.FrameWriter(_out, FPS, (W, H))
            check("the writer opens", fw.isOpened())
            for i in range(N):
                f = np.zeros((H, W, 3), dtype=np.uint8)
                f[:, (i * 5) % W:((i * 5) % W) + 20] = 255
                fw.write(f)
            fw.release()
            check("it reports success", fw.ok)
            _i = video.probe_video_info(_out) or {}
            check("the codec is h264", _i.get("codec"), "h264")
            check("the size is what was asked for",
                  (_i.get("width"), _i.get("height")), (W, H))
            check("every frame is there", int(_i.get("nb_frames") or 0), N)
            # AND IT IS PLAYABLE AS WRITTEN, which is what removed the
            # caller's obligation to transcode it before serving.
            check("it is already web-ready",
                  video._already_web_ready(_out))

        print("\n3. a mis-sized frame is refused, not written")
        # THE FAILURE A RAW PIPE MAKES WORSE. cv2 silently drops a
        # frame of the wrong shape; a pipe would shift every byte
        # after it and the render would come out as diagonal garbage,
        # which reads as a renderer bug rather than a bad caller.
        with tempfile.TemporaryDirectory() as _d:
            _out = Path(_d) / "bad.mp4"
            fw = video.FrameWriter(_out, FPS, (W, H))
            fw.write(np.zeros((H, W, 3), dtype=np.uint8))
            fw.write(np.zeros((H + 7, W, 3), dtype=np.uint8))
            check("the writer says it went wrong", fw.ok, False)
            fw.release()

        print("\n4. an odd frame size still encodes")
        # H.264 in yuv420p needs even dimensions and these come from
        # whatever the source frame is; refusing would cost the whole
        # render over one row.
        with tempfile.TemporaryDirectory() as _d:
            _out = Path(_d) / "odd.mp4"
            fw = video.FrameWriter(_out, FPS, (W + 1, H + 1))
            for _ in range(6):
                fw.write(np.zeros((H + 1, W + 1, 3), dtype=np.uint8))
            fw.release()
            check("it still wrote a file", fw.ok)
            _i = video.probe_video_info(_out) or {}
            check("cropped to even", (_i.get("width"), _i.get("height")),
                  (W, H))

print("\n5. it degrades rather than fails")
import inspect  # noqa: E402
_s = inspect.getsource(video.FrameWriter)
check("no ffmpeg means the old writer, not no clip",
      "_open_cv_fallback" in _s and "have_ffmpeg()" in _s)
check("a broken pipe is caught", "BrokenPipeError" in _s)
check("release drains stderr with communicate", "communicate(" in _s)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
