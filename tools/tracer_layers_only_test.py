#!/usr/bin/env python3
"""The tracer's geometry without decoding or encoding a video.

`render_tracer_video` decodes the tee recording, composites the line
onto every frame and encodes a tee half. Measured on one core, six
seconds of 1080p60, with NO DRAWING AT ALL:

    seek 0.3s + decode 5.6s + encode 10.3s + drain 0.3s = 16.6s

against a stage that reports 24.5s. So two thirds of "render tracer"
is not the tracer, and the line itself draws in under a second.

THE ~1000 LINES OF GEOMETRY TOUCH THE VIDEO FOR THREE NUMBERS: its
frame rate and its size. The fit, the outlier rejection, the apex,
the reveal schedule, the clipping at the frame edges -- none of them
reads a pixel. So `layers_only` runs exactly that code against a
size hint and hands back the layers, and the single pass has ffmpeg
overlay them while it encodes the clip it was encoding anyway.

SHARED, NOT COPIED. `_visible_count` is the frame loop's own rule for
how far the tip has got, lifted out so the overlay draws the same
prefix the clip would have. Two copies of that is how an overlay and
the picture under it come to disagree about where the ball is.

    python3 tools/tracer_layers_only_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
import numpy as np  # noqa: E402
import app.services.ai_tracer as _AI  # noqa: E402
from app.services.ai_tracer import (  # noqa: E402
    _visible_count, render_tracer_video,
)

# ── 1. THE RULE, WHICH BOTH CALLERS NOW READ ────────────────────────
#
# THE PACED REVEAL IS NO LONGER THE DEFAULT. `TRACER_FULL_ARC` draws
# the whole shape from the frame the tracer begins -- "can we just
# draw the full arc on both tee and green view (it helps for
# visualization)" -- so this section asks for the mode it is about
# rather than relying on which one happens to be shipped. The
# machinery is unchanged and still has to work, because the switch
# exists to be flipped back.
def _vis(f, pts, sched, whole=False):
    _was = _AI.TRACER_FULL_ARC
    try:
        _AI.TRACER_FULL_ARC = whole
        return _visible_count(f, pts, sched)
    finally:
        _AI.TRACER_FULL_ARC = _was


PTS = [(10, 1, 1), (11, 2, 2), (12, 3, 3), (13, 4, 4)]
ok_("nothing is shown before the line starts", _vis(5, PTS, None) == 0)
ok_("a prefix is shown part way through",
    _vis(12, PTS, None) == 3, str(_vis(12, PTS, None)))
ok_("and all of it afterwards", _vis(99, PTS, None) == 4)
ok_("an empty flight shows nothing", _vis(12, [], None) == 0)
# WITH A SCHEDULE the tip advances at the ball's own observed pace
# rather than one point per frame, which is the whole reason the
# schedule exists.
SCHED = (10, 14, [0, 2, 3, 4])
ok_("a reveal schedule decides the prefix when there is one",
    _vis(11, PTS, SCHED) == 2)
ok_("...and is clamped at both ends",
    _vis(1, PTS, SCHED) == 0
    and _vis(500, PTS, SCHED) == 4)
# AND THE SHIPPED DEFAULT, asked for once here so that a change to it
# is a change somebody has to make on purpose.
ok_("the whole arc is what ships",
    _AI.TRACER_FULL_ARC is True
    and _vis(11, PTS, SCHED, whole=True) == 4
    and _vis(1, PTS, SCHED, whole=True) == 0)

# ── 2. GEOMETRY WITHOUT A VIDEO ─────────────────────────────────────
TRACK = [{"frame": 100 + i, "found": True,
          "x": 900 + i * 7.0, "y": 900 - i * 11.0 + 0.04 * i * i}
         for i in range(40)]
info = render_tracer_video(
    input_path=None, output_path=None,
    ball_rest_xy_native=(900.0, 900.0), impact_frame_idx=100,
    track_frames=TRACK, layers_only=True, size_hint=(1920, 1080, 60.0))
ok_("a flight plans with no file to open", info.get("ok"),
    str(info.get("error")))
L = info.get("layers")
ok_("the layers come back built", L is not None and getattr(L, "ok", False))
ok_("the frame rate is carried through", info.get("fps") == 60.0)
ok_("...and every plotted point is in the line", info.get("points") == 41,
    str(info.get("points")))

if L is not None:
    # ── 3. AND THE BOX IS A BOX, WHICH IS THE POINT ─────────────────
    #
    # The overlay's cost is the pixels it blends. Measured: a full
    # 1920x1080 layer costs +5.4s over a bare encode and the tracer's
    # own box +1.6s, so a plan that returned the whole frame would
    # throw away most of the saving.
    w, h = L.x1 - L.x0, L.y1 - L.y0
    ok_("the layer is cropped to what is drawn",
        0 < w < 1920 and 0 < h < 1080, "%dx%d" % (w, h))
    ok_("...and sits inside the frame",
        L.x0 >= 0 and L.y0 >= 0 and L.x1 <= 1920 and L.y1 <= 1080)
    vc = info["visible_count"]
    # THE WHOLE SHAPE, FROM THE FRAME IT STARTS. This asked that the
    # tip ADVANCE -- vc(100) < vc(120) < vc(200) -- which was the
    # paced reveal measured end to end through the real renderer. The
    # reveal is still there and still tested above and in
    # whole_arc_test; what ships is the whole arc, and this is the
    # test that would otherwise have gone on describing the old look
    # while the clips showed a different one.
    ok_("the whole line is drawn from the start",
        vc(100) == info["points"] and vc(120) == info["points"],
        "%d %d of %d" % (vc(100), vc(120), info["points"]))
    ok_("...and is complete by the end", vc(200) == info["points"])
    ok_("...and nothing is drawn before the tracer begins",
        vc(0) == 0, str(vc(0)))
    # IT REALLY DRAWS. A plan that returns empty layers is a clip with
    # no tracer on it and nothing on screen to say so.
    f = np.zeros((1080, 1920, 3), np.uint8)
    L.draw(f, vc(139))
    ok_("drawing the finished line lights pixels",
        int((f.max(axis=2) > 8).sum()) > 1000,
        str(int((f.max(axis=2) > 8).sum())))
    ok_("...inside the layer's own box, not elsewhere",
        int(f[: L.y0, :].max()) == 0 and int(f[L.y1:, :].max()) == 0)

# ── 4. A SWING WITH NOTHING PLOTTED SAYS SO ─────────────────────────
_empty = render_tracer_video(
    input_path=None, output_path=None, ball_rest_xy_native=None,
    impact_frame_idx=0, track_frames=[], layers_only=True,
    size_hint=(1920, 1080, 60.0))
ok_("no flight is not an exception", _empty.get("ok") is False)
ok_("...and it says why", bool(_empty.get("error")),
    str(_empty.get("error")))

# ── 5. THE OLD PATH IS UNTOUCHED ────────────────────────────────────
#
# Everything that renders a tee half still does. `layers_only` is a
# branch taken before the writer, not a replacement for it.
import inspect  # noqa: E402
_src = inspect.getsource(render_tracer_video)
ok_("the renderer still writes a video when asked for one",
    "_FrameWriter(output_path" in _src)
ok_("...and only skips the capture when it is handed a size",
    "if layers_only and size_hint is not None:" in _src)
ok_("the frame loop reads the shared rule rather than its own copy",
    _src.count("_rs_counts") == 0 and "_visible_count(frame_idx" in _src)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
