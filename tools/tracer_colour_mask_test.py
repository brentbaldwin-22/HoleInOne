#!/usr/bin/env python3
"""DOES THE TRACER DETECTOR LOOK FOR THE COLOUR WE ACTUALLY DRAW?

`open@cut 0.761` on a clip whose tracer sits near 0.39. The scan was a
hard-coded blue-dominance test -- b>=175, b-r>=70, b-g>=30 -- while
tracer_style.DEFAULT has been "broadcast-orange" (B=34, G=87, R=255).
An orange stroke has almost no blue, so the test could never match it;
the scan settled on whatever else in frame was bluest, which on a green
is the flag or a rake handle.

numpy is absent here, so the mask's array arithmetic is re-applied to
single pixels in pure Python, with the thresholds READ FROM THE SOURCE
so this cannot pass while the shipping numbers say something else.

    python3 tools/tracer_colour_mask_test.py
"""
import os
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
SRC = (ROOT / "backend/app/routers/admin.py").read_text()
from app.services import tracer_style as TS  # noqa: E402

FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


# ── THE SHIPPING CODE ITSELF, EXEC'D ──────────────────────────────
# Re-implementing the ordering and the helper here would mean a test
# that passes while the real ones are wrong, which is exactly what it
# is for. admin.py cannot be imported (fastapi, and py3.9 on deps.py),
# so the two pieces are exec'd alone against a stub package so their
# relative import resolves.
import types  # noqa: E402

sys.modules.setdefault("app.routers", types.ModuleType("app.routers"))


def _exec(src, **extra):
    ns = {"__package__": "app.routers", "__name__": "app.routers.admin"}
    ns.update(extra)
    exec(src, ns)
    return ns


_helper_src = SRC[SRC.index("def _tracer_style_bgr("):
                  SRC.index("def _tracer_start_x(")]
tracer_style_bgr = _exec(_helper_src)["_tracer_style_bgr"]

_rule_src = SRC[SRC.index("        _bgr = _tracer_style_bgr()"):
                SRC.index("        def _blue(frame):")]
BRIGHT = int(re.search(r"\(c\[_hi\] >= (\d+)\)", SRC).group(1))
LO_MIN = int(re.search(r"_sep_lo = max\((\d+)", SRC).group(1))
MID_MIN = int(re.search(r"_sep_mid = max\((\d+)", SRC).group(1))


def rule(bgr):
    """_lo/_mid/_hi and the two separations, from the shipping lines."""
    ns = _exec("def _f():\n"
               + "".join("    " + ln[8:] + "\n"
                         for ln in _rule_src.splitlines() if ln.strip())
               + "    return _lo, _mid, _hi, _sep_lo, _sep_mid\n",
               _tracer_style_bgr=lambda: bgr)
    lo, mid, hi, slo, smid = ns["_f"]()
    return hi, lo, mid, slo, smid


def matches(bgr_style, px_bgr):
    hi, lo, mid, slo, smid = rule(bgr_style)
    return (px_bgr[hi] >= BRIGHT
            and (px_bgr[hi] - px_bgr[lo]) >= slo
            and (px_bgr[hi] - px_bgr[mid]) >= smid)


def rgb(r, g, b):
    return (b, g, r)


ORANGE, BLUE = TS.ORANGE_BGR, TS.BLUE_BGR

print("\n1. the default style is the orange one that is drawn")
check("tracer_style defaults to broadcast-orange",
      TS.DEFAULT == "broadcast-orange", TS.DEFAULT)
check("...and that style's colour is orange, not blue",
      TS.STYLES[TS.DEFAULT]["bgr"] == ORANGE and ORANGE[2] > ORANGE[0],
      f"BGR{ORANGE}")

print("\n2. the blue style still gets EXACTLY the old numbers")
hi, lo, mid, slo, smid = rule(BLUE)
check("dominant channel is blue", hi == 0)
check("brightness threshold is still 175", BRIGHT == 175, str(BRIGHT))
check("separation from red is still 70", slo == 70, str(slo))
check("separation from green is still 30", smid == 30, str(smid))

# THE FLOORS, which neither shipping style reaches: orange scales to
# 71/44 and blue to 70/30, both above them. They exist so a washed-out
# style could not scale its own thresholds down to nearly nothing and
# match the whole frame, so they are tested on a synthetic colour.
_, _, _, _flo, _fmid = rule((150, 170, 195))   # a pale, low-contrast red
check("a low-contrast style is floored, not scaled to nothing",
      _flo == LO_MIN and _fmid == MID_MIN, f"{_flo}/{_fmid}")

print("\n3. orange is now found, and blue no longer is")
check("the drawn orange stroke matches under the orange style",
      matches(ORANGE, ORANGE))
check("...and did NOT match the old blue test",
      not matches(BLUE, ORANGE), "this is the bug")
check("a blue stroke matches under the blue style", matches(BLUE, BLUE))
check("a blue flag does NOT match under the orange style",
      not matches(ORANGE, rgb(90, 170, 230)))

print("\n4. the orange test does not fire on a golf course")
SCENE = {
    "dry bunker sand":      rgb(226, 207, 173),
    "pale sand, sunlit":    rgb(240, 225, 195),
    "dormant brown rough":  rgb(150, 132, 104),
    "reddish dirt":         rgb(165, 110, 78),
    "fairway green":        rgb(110, 150, 80),
    "overcast sky":         rgb(205, 210, 215),
    "tree shadow":          rgb(60, 70, 55),
    "white golf ball":      rgb(245, 245, 245),
    # THE ONE THAT NEEDS THE SCALED THRESHOLD. Sunlit tan grass
    # clears a fixed 70/30 on orange (r-g = 35) and is rejected
    # only because the separation is scaled from the style
    # colour's own 168-point red/green gap.
    "sunlit tan grass":     rgb(200, 165, 120),
}
for name, px in SCENE.items():
    check(f"rejects {name}", not matches(ORANGE, px),
          f"RGB{(px[2], px[1], px[0])}")

print("\n5. the stroke still matches when alpha-blended over a scene")
# opacity 0.90 over each background -- what is really on the frame.
op = TS.STYLES[TS.DEFAULT]["opacity"]
for name, bg in [("sky", rgb(205, 210, 215)), ("green", rgb(110, 150, 80)),
                 ("sand", rgb(226, 207, 173)), ("trees", rgb(60, 70, 55))]:
    blend = tuple(round(ORANGE[i] * op + bg[i] * (1 - op)) for i in range(3))
    check(f"stroke over {name} still matches", matches(ORANGE, blend),
          f"BGR{blend}")

print("\n6. the helper picks the colour up from the style module")
# CALLED, not grepped: a helper that ignores the style module or
# hard-codes a colour passes any text check and fails here.
_got = tracer_style_bgr()
check("the helper returns the style module's own colour",
      tuple(_got) == tuple(ORANGE), f"got BGR{tuple(_got)}")
check("...and it is wired into the mask",
      "_bgr = _tracer_style_bgr()" in SRC)
os.environ["GR_TRACER_STYLE"] = "broadcast-blue"
check("it follows GR_TRACER_STYLE when a deployment sets one",
      tuple(_exec(_helper_src)["_tracer_style_bgr"]()) == tuple(BLUE),
      "blue when configured blue")
os.environ.pop("GR_TRACER_STYLE", None)
os.environ["GR_TRACER_STYLE"] = "glow"
check("glow has no colour of its own -> a blue fallback, not a crash",
      _exec(_helper_src)["_tracer_style_bgr"]()[0] > 200)
os.environ.pop("GR_TRACER_STYLE", None)
check("glow (no colour of its own) falls back to a blue",
      "(255, 110, 40)" in SRC)
check("the mask is built from that colour, not a literal",
      "(b >= 175) & ((b - r) >= 70)" not in SRC, "old literal is gone")

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
