"""The green comet wears the same clothes as the tee tracer.

IT IS ONE SHOT. A blue halo falling onto the green after an orange
ribbon left the tee is two graphics for one ball, and the cut
between cameras is exactly where anybody would notice.

BROADCAST DROPS TWO THINGS AND KEEPS THE REST. The Gaussian goes --
the trail is drawn with LINE_AA, so what is lost is the halo and not
the smooth edge -- and the ramp to a pale inner highlight goes, so
the colour is flat. What makes it a comet is untouched: the tail
still tapers from a thin wisp to a thick head, still fades back
through the frames behind the ball, and the resting dot still
appears, holds and goes.

THE GLOW STYLE IS NOT CHANGED BY ANY OF THIS, which is half of what
this file checks. `GR_TRACER_STYLE=glow` has to still produce the
comet it always produced.
"""
import ast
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
from app.services.green_flight import comet_layer_frames  # noqa: E402

PTS = [{"frame": 100 + i, "x": 700.0 + i * 42, "y": 180.0 + i * 34}
       for i in range(16)]
FIRST, NF = 95, 60


def _layer(style, i=14):
    r = comet_layer_frames(PTS, FIRST, (1920, 1080), NF, style=style)
    if not r.get("ok"):
        return r, None
    b = np.frombuffer(r["make"](i), np.uint8).reshape(r["h"], r["w"], 4)
    return r, b.copy()


_rg, _G = _layer("glow")
_rb, _B = _layer("broadcast-orange")
ok_("the comet renders in both styles", _G is not None and _B is not None)

# ── 1. FLAT COLOUR, AND IT IS THE STYLE'S ───────────────────────────
_drawn = _B[_B[:, :, 3] > 30][:, :3]
_uniq = np.unique(_drawn, axis=0)
ok_("the broadcast comet is one colour everywhere",
    len(_uniq) == 1, "%d colours" % len(_uniq))
ok_("...and it is the style's own, not the tracer module's blue",
    tuple(int(c) for c in _uniq[0]) == T.get("broadcast-orange")["bgr"],
    str(tuple(int(c) for c in _uniq[0])))
ok_("the glow comet still ramps to a hot core",
    len(np.unique(_G[_G[:, :, 3] > 30][:, :3], axis=0)) > 20,
    str(len(np.unique(_G[_G[:, :, 3] > 30][:, :3], axis=0))))

# ── 2. NO HALO ──────────────────────────────────────────────────────
#
# A Gaussian spreads alpha out into a wide skirt of faint pixels; an
# antialiased edge is a thin one. Counting the faint pixels against
# the solid ones separates them without asserting on the blur call.
def _skirt(b):
    _a = b[:, :, 3]
    _faint = int(((_a > 0) & (_a < 40)).sum())
    _solid = int((_a >= 40).sum())
    return _faint / float(max(1, _solid))


ok_("the broadcast comet has no halo around it",
    _skirt(_B) < _skirt(_G) / 3.0,
    "skirt ratio %.2f against the glow's %.2f" % (_skirt(_B), _skirt(_G)))
ok_("...and the glow still has one", _skirt(_G) > 0.5,
    "%.2f" % _skirt(_G))
# AND THE EDGE IS STILL SMOOTH. Losing the halo must not mean losing
# antialiasing: a hard-edged comet is a different complaint.
ok_("...but its edges are still antialiased",
    int(((_B[:, :, 3] > 0) & (_B[:, :, 3] < 229)).sum()) > 50,
    str(int(((_B[:, :, 3] > 0) & (_B[:, :, 3] < 229)).sum())))

# ── 3. THE OPACITY IN THE STYLE IS THE OPACITY ON SCREEN ────────────
_want = int(round(T.get("broadcast-orange")["opacity"] * 255))
ok_("the broadcast comet is drawn at the configured opacity",
    abs(int(_B[:, :, 3].max()) - _want) <= 1,
    "%d, wanted %d" % (int(_B[:, :, 3].max()), _want))
ok_("the glow comet is still fully opaque at its core",
    int(_G[:, :, 3].max()) == 255, str(int(_G[:, :, 3].max())))

# ── 4. IT IS STILL A COMET ──────────────────────────────────────────
#
# Head thick and bright, tail thin and faint, and it moves. None of
# that is style's business and none of it may have changed.
# WHERE THE BALL ACTUALLY IS ON THIS FRAME. Output frame 14 is
# green frame FIRST+14, and the points start at frame 100 -- so the
# head is index (FIRST + 14) - 100 and the tail is a few behind it.
# Reading columns past the head measures empty sky, which is how
# this test first "failed": head 0, tail 22.
_HEAD_I = (FIRST + 14) - PTS[0]["frame"]
_headx = int(round(PTS[_HEAD_I]["x"])) - _rb["x"]
_tailx = int(round(PTS[_HEAD_I - 5]["x"])) - _rb["x"]


def _thick(b, px):
    px = max(0, min(b.shape[1] - 1, px))
    return int((b[:, px, 3] > 20).sum())


ok_("the comet is thicker at the head than down the tail",
    _thick(_B, _headx) > _thick(_B, _tailx),
    "head %d, tail %d" % (_thick(_B, _headx), _thick(_B, _tailx)))
ok_("...and brighter at the head than down the tail",
    int(_B[:, _headx, 3].max()) > int(_B[:, _tailx, 3].max()),
    "head %d, tail %d" % (int(_B[:, _headx, 3].max()),
                          int(_B[:, _tailx, 3].max())))
_, _B_early = _layer("broadcast-orange", i=6)
ok_("...and it is somewhere else a few frames earlier",
    int((_B_early[:, :, 3] > 0).sum()) > 0
    and not np.array_equal(_B_early[:, :, 3], _B[:, :, 3]))
ok_("nothing is drawn before the ball arrives",
    int((_layer("broadcast-orange", i=0)[1][:, :, 3] > 0).sum()) == 0)

# ── 5. BOTH PIPELINES ASK FOR THE SAME STYLE ────────────────────────
_PO = (ROOT / "backend/app/services/produce_onepass.py").read_text()
_AD = (ROOT / "backend/app/routers/admin.py").read_text()
ok_("the single pass draws the comet in the tracer's own style",
    'style=(tracer or {}).get("style")' in _PO)
ok_("the legacy layer path asks for the deployment's style",
    "render_comet_layer(" in _AD and "_ts_mod.current()" in _AD)
ok_("...and so does the draw-onto-the-green fallback",
    _AD.count("_ts_mod.current()") >= 2, str(_AD.count("_ts_mod.current()")))

_GF = ast.parse((ROOT / "backend/app/services/green_flight.py").read_text())
for _fn in ("render_comet", "render_comet_layer", "comet_layer_frames"):
    _f = next((n for n in ast.walk(_GF)
               if isinstance(n, ast.FunctionDef) and n.name == _fn), None)
    ok_("%s takes a style" % _fn,
        _f is not None and "style" in [a.arg for a in _f.args.args])

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
