"""The broadcast tracer is a tapered ribbon and nothing else.

WHAT IT IS FOR. The glow costs 12.90s of a 23.61s render on one
core, because a screen blend cannot be done in yuv and the round
trip out to planar RGB is most of an overlay's cost. A single
filled band with straight alpha is the cheapest overlay ffmpeg has,
and it is what televised coverage actually draws.

WHAT IS PINNED HERE is the picture, measured off the rendered
alpha -- not the constants that were meant to produce it. A taper
that runs the wrong way, a fade at the wrong end, or a band drawn
across the clipped apex would all pass a test that only read the
style dictionary back.

AND WHAT MUST NOT CHANGE. The flight path, the reveal and where the
line breaks belong to the geometry, not to the style, so the same
points at the same prefix must give the same box and the same
growth whichever tracer is drawn.
"""
import sys
from pathlib import Path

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
import numpy as np  # noqa: E402

from app.services import tracer_style as T  # noqa: E402
from app.services.ai_tracer import (_BroadcastLayers,  # noqa: E402
                                    _TracerLayers, make_tracer_layers)

H, W = 1080, 1920
# A flight that rises and falls, sampled like a real one.
PTS = [(300 + int(i * 11), 980 - int(9.0 * i) + int(i * i * 0.045))
       for i in range(130)]
FR = list(range(990, 990 + 130))
BASE = 8.0

# ── 1. THE REGISTRY ─────────────────────────────────────────────────
ok_("the shipped glow is still a style you can ask for",
    T.get("glow")["kind"] == "glow")
ok_("a typo falls back to the default rather than to nothing",
    T.get("not-a-style")["name"] == T.DEFAULT)
ok_("...and the default is a style that exists",
    T.DEFAULT in T.STYLES)
ok_("#FF5722 is carried as BGR, because every array here is OpenCV's",
    T.get("broadcast-orange")["bgr"] == (34, 87, 255))
ok_("...and #258AFF likewise",
    T.get("broadcast-blue")["bgr"] == (255, 138, 37))
_w0, _w1 = T.scaled(T.get("broadcast-orange"), 1080)
ok_("the widths are half-widths in pixels at 1080",
    abs(_w0 - 7.5) < 1e-6 and abs(_w1 - 1.25) < 1e-6, "%s %s" % (_w0, _w1))
ok_("...and scale with the frame, not with the file",
    T.scaled(T.get("broadcast-orange"), 2160)[0] == 2 * _w0)

# ── 2. THE FACTORY PICKS THE RIGHT PICTURE ──────────────────────────
_g = make_tracer_layers(H, W, PTS, FR, len(PTS), BASE, "glow")
_b = make_tracer_layers(H, W, PTS, FR, len(PTS), BASE, "broadcast-orange")
ok_("glow asks for the layered glow", isinstance(_g, _TracerLayers))
ok_("broadcast asks for the ribbon", isinstance(_b, _BroadcastLayers))
ok_("both built", _g.ok and _b.ok)

# ── 3. NO GLOW MEANS NO GLOW ────────────────────────────────────────
ok_("the ribbon says it has no glow", _b.has_glow is False)
ok_("...and hands back no glow bytes to pipe", _b.glow_bytes(60) is None)
ok_("the layered tracer still says it has one", _g.has_glow is True)


def _alpha(lay, n):
    a = lay.core_bytes(n)
    return None if a is None else a[:, :, 3]


A = _alpha(_b, len(PTS))

# ── 4. IT TAPERS, AND IN THE RIGHT DIRECTION ────────────────────────
#
# Measured off the rendered alpha by counting covered rows in a
# column near the launch and a column near the tip. A taper that ran
# the wrong way would satisfy every constant in the style.
def _thick_at(px):
    col = A[:, px]
    return int((col > 0).sum())


_x_start = PTS[3][0] - _b.x0
_x_end = PTS[-4][0] - _b.x0
_t_start, _t_end = _thick_at(_x_start), _thick_at(_x_end)
ok_("the band is thick at the launch and thin at the tip",
    _t_start > _t_end + 2, "launch %d px, tip %d px" % (_t_start, _t_end))
ok_("...and the tip is still drawn, not tapered away to nothing",
    _t_end >= 2, str(_t_end))

# ── 5. THE OPACITY IS THE NUMBER IN THE STYLE ───────────────────────
#
# Quantising the final alpha made 0.90 arrive as 0.875. A setting
# that lies by 3% is worse than one that is not offered.
_want = int(round(T.get("broadcast-orange")["opacity"] * 255))
ok_("the body is drawn at exactly the configured opacity",
    int(A.max()) == _want, "%d, wanted %d" % (int(A.max()), _want))

# ── 6. THE LAUNCH FADES IN ──────────────────────────────────────────
_near = A[:, max(0, PTS[1][0] - _b.x0)].max()
_body = A[:, PTS[90][0] - _b.x0].max()
ok_("the line is faint at the launch", 0 < _near < _body,
    "launch %d, body %d" % (_near, _body))
ok_("...and solid once it is under way", int(_body) == _want, str(_body))

# ── 7. IT DOES NOT BRIDGE A CLIPPED APEX ────────────────────────────
#
# More than two frames between samples is the ball leaving the top
# of the frame. A band drawn across it is the flat bar along the top
# of the screen that every other path has a rule against.
_fr_gap = list(FR)
for _i in range(60, len(_fr_gap)):
    _fr_gap[_i] += 400
_bg = make_tracer_layers(H, W, PTS, _fr_gap, len(PTS), BASE,
                         "broadcast-orange")
_Ag = _alpha(_bg, len(PTS))
_mid_x = (PTS[59][0] + PTS[60][0]) // 2 - _bg.x0
_gap_cols = [c for c in range(max(0, _mid_x - 1),
                              min(_Ag.shape[1], _mid_x + 2))]
ok_("a gap in the samples is a gap in the band",
    all(int(_Ag[:, c].sum()) == 0 for c in _gap_cols),
    str([int(_Ag[:, c].sum()) for c in _gap_cols]))
ok_("...and both sides of it are still drawn",
    _Ag[:, PTS[30][0] - _bg.x0].max() > 0
    and _Ag[:, PTS[100][0] - _bg.x0].max() > 0)

# ── 8. THE REVEAL AND THE GEOMETRY ARE NOT STYLE'S BUSINESS ─────────
_areas = [int((_alpha(_b, n) > 0).sum()) for n in (10, 40, 80, 130)]
ok_("the band only ever grows as the reveal advances",
    all(_areas[i] < _areas[i + 1] for i in range(len(_areas) - 1)),
    str(_areas))
ok_("nothing is drawn before there are two points to draw between",
    int((_alpha(_b, 1) > 0).sum()) == 0)
ok_("every plotted point is inside the layer's own box",
    all(_b.x0 <= x <= _b.x1 and _b.y0 <= y <= _b.y1 for x, y in PTS))
ok_("the box has even sides, which ffmpeg's crop insists on",
    (_b.x1 - _b.x0) % 2 == 0 and (_b.y1 - _b.y0) % 2 == 0)
# A ribbon needs far less room around it than a blurred halo, and
# that smaller box is itself part of why the overlay is cheaper.
ok_("the ribbon's box is no bigger than the glow's",
    (_b.x1 - _b.x0) <= (_g.x1 - _g.x0)
    and (_b.y1 - _b.y0) <= (_g.y1 - _g.y0),
    "%dx%d vs %dx%d" % (_b.x1 - _b.x0, _b.y1 - _b.y0,
                        _g.x1 - _g.x0, _g.y1 - _g.y0))

# ── 9. IT IS ONE COLOUR, NOT THREE ──────────────────────────────────
#
# No white inner core and no pale highlight: the reference picture
# has one saturated band and the alpha is what varies.
_rgba = _b.core_bytes(len(PTS))
_px = _rgba[:, :, :3].reshape(-1, 3)
_uniq = np.unique(_px, axis=0)
ok_("the ribbon is a single colour everywhere",
    len(_uniq) == 1 and tuple(int(c) for c in _uniq[0])
    == T.get("broadcast-orange")["bgr"], str(_uniq[:3]))

# ── 10. AND IT COMPOSITES ONTO A FRAME THE SAME WAY ─────────────────
_img = np.full((H, W, 3), 120, np.uint8)
_b.draw(_img, len(PTS))
ok_("drawing onto a frame changes it where the band is",
    int(_img[PTS[90][1], PTS[90][0]].sum()) != 360)
ok_("...and leaves the rest of the frame alone",
    int(_img[20, 20].sum()) == 360)

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
