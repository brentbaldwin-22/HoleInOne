#!/usr/bin/env python3
"""The produce's tail as one invocation, and what it declines to do.

Four encodes of the same six seconds become one ffmpeg invocation:
the recordings trimmed and concatenated in the filtergraph, both
tracers piped in as cropped layers, the panels overlaid at their own
expressions, and the pre-overlay picture tapped to a cache.

Measured through `build_clip` with real tracer geometry, a comet and
the real panels, one core, 8.5s of output (510 frames):

    initial production  20.3s  cache miss  1 invocation, 2 encoders
    a tracer edit       13.7s  cache HIT   1 invocation, 1 encoder
    boundary changed    20.7s  cache miss  1 invocation, 2 encoders

INVOCATIONS AND ENCODER OUTPUTS ARE NOT THE SAME NUMBER, and both
are reported. One ffmpeg writing the final and the clean composite
still runs two encoders, and calling that "one encode" would be
counting the convenience rather than the work.

AND THE PICTURE IS THE SAME ONE. The layers are the arrays
`_TracerLayers.draw` composites, read out instead of applied, and
the graph does the same two blends in the same order. Against
`draw()` on a real flight: max difference 1, mean 0.0024.

    python3 tools/produce_onepass_test.py
"""
import os
import sys
import tempfile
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
from app.services import produce_onepass as PO  # noqa: E402
from app.services.ai_tracer import render_tracer_video  # noqa: E402

# ── 1. IT DECLINES RATHER THAN GUESSES ──────────────────────────────
#
# Every precondition missing is a reason, not an exception, because
# the caller's answer to "no" is to run the path that was there
# before -- and a path that raises cannot be fallen back from.
# ASKED FOR FIRST. The flag defaults to off now that this is wired
# into the produce, so every one of these would otherwise decline
# with "GR_ONE_PASS is off" and prove nothing about the precondition
# it is named for -- a test passing for the wrong reason.
os.environ["GR_ONE_PASS"] = "1"
_r = PO.build_clip(out_path="/tmp/x.mp4", tee_src="/nope/missing.mp4",
                   tee_start=0.0, tee_dur=4.0)
ok_("a missing recording is declined, not raised", _r["ok"] is False)
ok_("...with a reason on it", bool(_r.get("why")), str(_r))
with tempfile.NamedTemporaryFile(suffix=".mp4") as _f:
    _r = PO.build_clip(out_path="/tmp/x.mp4", tee_src=_f.name,
                       tee_start=0.0, tee_dur=0.0)
    ok_("a clip with no frames is declined",
        _r["ok"] is False and "no frames" in (_r.get("why") or ""),
        str(_r.get("why")))
    _old = os.environ.get("GR_ONE_PASS")
    try:
        os.environ["GR_ONE_PASS"] = "0"
        _r = PO.build_clip(out_path="/tmp/x.mp4", tee_src=_f.name,
                           tee_start=0.0, tee_dur=4.0)
        ok_("the rollback switch declines everything",
            _r["ok"] is False and "GR_ONE_PASS" in (_r.get("why") or ""))
    finally:
        if _old is None:
            os.environ.pop("GR_ONE_PASS", None)
        else:
            os.environ["GR_ONE_PASS"] = _old

# ── 2. THE BOX ffmpeg WILL ACCEPT ───────────────────────────────────
#
# THE BUG THIS CAUGHT, by running it rather than reasoning about it.
# The single pass crops the base to the tracer's box and screens the
# glow into it, and `crop` in a yuv420 chain rounds its size DOWN to
# even -- chroma is subsampled, so half a pixel is not expressible.
# A 437-wide box became a 436-wide crop and blend refused the pair.
TRACK = [{"frame": 300 + i, "found": True,
          "x": 900 + i * 7.0, "y": 900 - i * 11.0 + 0.04 * i * i}
         for i in range(40)]
# NAMED, NOT INHERITED. This block is specifically about the glow's
# two layers composing back into `draw`'s picture, so it asks for the
# glow rather than for whatever this deployment happens to draw --
# the default is `broadcast-orange` now and a test that silently
# changed subject with it would be checking nothing in particular.
_t = render_tracer_video(input_path=None, output_path=None,
                         ball_rest_xy_native=(900.0, 900.0),
                         impact_frame_idx=300, track_frames=TRACK,
                         layers_only=True, size_hint=(1920, 1080, 60.0),
                         style="glow")
L = _t.get("layers")
ok_("the tracer plans without a video", _t.get("ok") and L is not None)
if L is not None:
    _w, _h = L.x1 - L.x0, L.y1 - L.y0
    ok_("the tracer's box has even sides", _w % 2 == 0 and _h % 2 == 0,
        "%dx%d" % (_w, _h))
    ok_("...and is still a crop, not the frame", _w < 1920 and _h < 1080,
        "%dx%d" % (_w, _h))
    # ── 3. THE LAYER IS THE SAME PICTURE `draw` COMPOSITES ──────────
    #
    # Not asserted -- composed the way ffmpeg will and compared. The
    # tracer's appearance is the thing this whole change is not
    # allowed to move.
    import cv2  # noqa: E402

    n = _t["visible_count"](339)
    g = np.frombuffer(L.glow_bytes(n), np.uint8).reshape(_h, _w, 3)
    c = L.core_bytes(n)
    base = np.full((_h, _w, 3), 90, np.uint8)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[L.y0:L.y1, L.x0:L.x1] = 90
    L.draw(frame, n)
    want = frame[L.y0:L.y1, L.x0:L.x1]
    got = 255 - cv2.multiply(255 - base, 255 - g, scale=1 / 255.0)
    a = c[:, :, 3:4].astype(np.float32) / 255.0
    got = (got.astype(np.float32) * (1 - a)
           + c[:, :, :3].astype(np.float32) * a).astype(np.uint8)
    d = cv2.absdiff(want, got)
    ok_("screening the glow then alphaing the core gives `draw`'s picture",
        int(d.max()) <= 1, "max %d, mean %.4f" % (int(d.max()), d.mean()))
    ok_("...which is under what the encode quantises away anyway",
        float(d.mean()) < 0.01, "%.4f" % float(d.mean()))

# ── 3b. AND THE RIBBON IS THE SAME PICTURE TOO ──────────────────────
#
# The broadcast style is one straight-alpha layer, so the single
# pass's whole composite is `overlay`. Same obligation as the glow's:
# what ffmpeg puts on the clip must be what `draw` puts on a frame.
_tb = render_tracer_video(input_path=None, output_path=None,
                          ball_rest_xy_native=(900.0, 900.0),
                          impact_frame_idx=300, track_frames=TRACK,
                          layers_only=True, size_hint=(1920, 1080, 60.0),
                          style="broadcast-orange")
_Lb = _tb.get("layers")
ok_("the ribbon plans without a video too",
    _tb.get("ok") and _Lb is not None)
if _Lb is not None:
    import cv2  # noqa: E402,F811
    ok_("...and declares no glow, so no screen layer is ever made",
        _tb.get("has_glow") is False and _Lb.glow_bytes(10) is None)
    _bw, _bh = _Lb.x1 - _Lb.x0, _Lb.y1 - _Lb.y0
    ok_("the ribbon's box has even sides", _bw % 2 == 0 and _bh % 2 == 0,
        "%dx%d" % (_bw, _bh))
    _n = _tb["visible_count"](339)
    _c = _Lb.core_bytes(_n)
    _frame = np.zeros((1080, 1920, 3), np.uint8)
    _frame[_Lb.y0:_Lb.y1, _Lb.x0:_Lb.x1] = 90
    _Lb.draw(_frame, _n)
    _want = _frame[_Lb.y0:_Lb.y1, _Lb.x0:_Lb.x1]
    _a = _c[:, :, 3:4].astype(np.float32) / 255.0
    _got = (np.full((_bh, _bw, 3), 90, np.float32) * (1 - _a)
            + _c[:, :, :3].astype(np.float32) * _a).astype(np.uint8)
    _d = cv2.absdiff(_want, _got)
    ok_("alphaing the ribbon over gives `draw`'s picture",
        int(_d.max()) <= 1, "max %d, mean %.4f" % (int(_d.max()), _d.mean()))

# ── 4. THE COMET IS A LAYER TOO, AND A SMALL ONE ────────────────────
from app.services.green_flight import comet_layer_frames  # noqa: E402

COMET = [{"frame": 20 + i, "x": 800 + i * 9.0, "y": 400 + i * 7.0}
         for i in range(14)]
_cm = comet_layer_frames(COMET, 18, (1920, 1080), 120)
ok_("the comet plans with nothing written to disk", _cm.get("ok"),
    str(_cm.get("why")))
if _cm.get("ok"):
    ok_("...cropped to what it covers",
        _cm["w"] < 400 and _cm["h"] < 400,
        "%dx%d" % (_cm["w"], _cm["h"]))
    ok_("...with even sides, for the same reason",
        _cm["w"] % 2 == 0 and _cm["h"] % 2 == 0)
    _f10 = np.frombuffer(_cm["make"](10), np.uint8).reshape(
        _cm["h"], _cm["w"], 4)
    ok_("a frame the ball is on has alpha on it",
        int((_f10[:, :, 3] > 0).sum()) > 0)
    # A COMET, NOT A LINE: what was on the last frame is not on this
    # one, so the buffer is cleared rather than drawn over.
    _f0 = np.frombuffer(_cm["make"](0), np.uint8).reshape(
        _cm["h"], _cm["w"], 4)
    ok_("...and a frame before it starts is empty",
        int((_f0[:, :, 3] > 0).sum()) == 0)
ok_("a swing with no descent plotted is declined, not drawn",
    comet_layer_frames([], 0, (1920, 1080), 60).get("ok") is False)

# ── 5. A HALF-WRITTEN CACHE IS NOT A CACHE ──────────────────────────
#
# The dangerous kind of broken: ffmpeg reads the part of a truncated
# mp4 that is there, so the clip comes out short with nothing
# anywhere saying why.
with tempfile.TemporaryDirectory() as _d:
    _p = Path(_d) / "trunc.mp4"
    _p.write_bytes(b"not an mp4")
    ok_("a truncated composite is not usable", PO._usable(_p, 6.0, 60.0)
        is False)
    ok_("...nor is an empty one",
        PO._usable(Path(_d) / "nothing.mp4", 6.0, 60.0) is False)

# ── 6. THE COUNTING IS HONEST ───────────────────────────────────────
import inspect  # noqa: E402
_src = inspect.getsource(PO)
ok_("invocations and encoder outputs are counted apart",
    "ffmpeg_invocations" in _src and "encoder_outputs" in _src)
ok_("...and writing the cache is two encoders, not one",
    "encoder_outputs\"] = 2 if _clean is not None else 1" in _src)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
