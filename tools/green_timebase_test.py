#!/usr/bin/env python3
"""THE CHAIN'S TIME BASE IS MEASURED, NOT GUESSED.

`green_track` carries GREEN-SOURCE frame numbers, so something has to
say where in the composite they land. That was `cut + 1.0s`, on the
reasoning that the cut is chosen one lead before the first plotted
point -- true only while the cut is CHOSEN. Once `_detect_cut_sec`
reads it off the picture the two are unrelated, and on clip 2280 the
chain was placed a full second after the comet had come and gone:
the crop sat frozen at 0.594 from the cut to 6.1 while the stroke
fell from 0.557 to 0.457 in front of it.

`end_at` hangs the chain from the last frame the comet was actually
SEEN. Same shape, same spacing, real timing.

    python3 tools/green_timebase_test.py
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "backend/app/routers/admin.py").read_text()
_ns: dict = {}
for _m in re.finditer(r"^([A-Z_][A-Z0-9_]*)\s*=\s*([-\d.]+)\s*$", SRC, re.M):
    _ns[_m.group(1)] = (float(_m.group(2)) if "." in _m.group(2)
                        else int(_m.group(2)))
_i = SRC.index("\ndef _green_track_waypoints(")
exec(SRC[_i:SRC.index("\ndef ", _i + 1)], _ns)
chain_wp = _ns["_green_track_waypoints"]
LEAD = _ns["D3_DESCENT_LEAD_SEC"]

CUT, FPS, W = 5.199, 60.0, 1920
FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}"
          f"  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


def chain(n=49, x0=0.557, x1=0.457, f0=4000):
    """A plotted descent in GREEN-CAMERA pixels."""
    return {"green_track": [
        {"frame": f0 + k, "x": (x0 + (x1 - x0) * k / (n - 1)) * W}
        for k in range(n)]}


SPAN = 48 / FPS          # 49 points at 60fps


print("\n1. end_at hangs the chain from its last point")
w = chain_wp(chain(), W, FPS, CUT, end_at=6.082)
check("the last waypoint lands exactly on end_at",
      abs(w[-1][0] - 6.082) < 1e-9, f"{w[-1][0]:.4f}")
check("the first follows one span earlier",
      abs(w[0][0] - (6.082 - SPAN)) < 1e-9, f"{w[0][0]:.4f}")
check("which is just after the cut, where the comet starts",
      CUT < w[0][0] < CUT + 0.15, f"{w[0][0]:.4f} vs cut {CUT}")

print("\n2. only the clock moves -- never the geometry")
a = chain_wp(chain(), W, FPS, CUT)
b = chain_wp(chain(), W, FPS, CUT, end_at=6.082)
check("every x is identical with and without end_at",
      [x for _, x in a] == [x for _, x in b])
check("so is the spacing between every pair",
      all(abs((b[i + 1][0] - b[i][0]) - (a[i + 1][0] - a[i][0])) < 1e-9
          for i in range(len(a) - 1)))
check("and the point count", len(a) == len(b) == 49)

print("\n3. the 2280 failure, as measured off the file")
# Comet on screen 5.25 -> 6.05. The old placement put the chain
# entirely AFTER it, which is why the crop froze.
old = chain_wp(chain(), W, FPS, CUT)
check("the guessed lead lands the chain after the comet is gone",
      old[0][0] > 6.05, f"chain starts {old[0][0]:.3f}s, comet ends 6.05")
new = chain_wp(chain(), W, FPS, CUT, end_at=6.082)
check("the measured end puts it ON the comet",
      abs(new[0][0] - 5.282) < 0.05 and abs(new[-1][0] - 6.082) < 1e-9,
      f"{new[0][0]:.3f} -> {new[-1][0]:.3f}")
check("...so the crop has a waypoint while the stroke is falling",
      any(5.3 <= t <= 6.0 for t, _ in new))
check("...which the old placement had none of",
      not any(5.3 <= t <= 6.0 for t, _ in old))

print("\n4. it never starts before the cut")
# A long chain (an operator who plotted the roll-out too) would
# otherwise be hung back into the tee half.
w = chain_wp(chain(), W, FPS, CUT, end_at=CUT + 0.1)
check("clamped to the cut", abs(w[0][0] - CUT) < 1e-9, f"{w[0][0]:.4f}")
check("times still increase after the clamp",
      all(b > a for a, b in zip([t for t, _ in w], [t for t, _ in w][1:])))
w = chain_wp(chain(), W, FPS, CUT, end_at=1.0)
check("an end_at before the cut entirely is still clamped",
      abs(w[0][0] - CUT) < 1e-9, f"{w[0][0]:.4f}")

print("\n5. without a measurement the old guess still stands")
w = chain_wp(chain(), W, FPS, CUT, end_at=None)
check(f"end_at None -> cut + {LEAD}s",
      abs(w[0][0] - (CUT + LEAD)) < 1e-9, f"{w[0][0]:.4f}")
w = chain_wp(chain(), W, FPS, CUT, lead_sec=0.25)
check("an explicit lead_sec is still honoured",
      abs(w[0][0] - (CUT + 0.25)) < 1e-9, f"{w[0][0]:.4f}")
check("end_at outranks lead_sec when both are given",
      abs(chain_wp(chain(), W, FPS, CUT, lead_sec=0.25,
                   end_at=6.082)[-1][0] - 6.082) < 1e-9)

print("\n6. the bad inputs it has to survive")
check("one point is not a path", chain_wp(
    {"green_track": [{"frame": 1, "x": 10}]}, W, FPS, CUT, end_at=6.0) is None)
check("no width, no answer",
      chain_wp(chain(), 0, FPS, CUT, end_at=6.0) is None)
check("no fps, no answer",
      chain_wp(chain(), W, 0, CUT, end_at=6.0) is None)
check("no cut, no answer",
      chain_wp(chain(), W, FPS, None, end_at=6.0) is None)
check("x is still clamped into frame",
      all(0.0 <= x <= 1.0 for _, x in
          chain_wp(chain(x0=-5.0, x1=9.0), W, FPS, CUT, end_at=6.0)))

print("\n7. both render paths hand it the measured end")
check("the produce path passes end_at from the picture scan",
      "end_at=(_seen[-1][0] if _seen else None)" in SRC)
check("the on-demand path does too",
      "end_at=(_seen2[-1][0] if _seen2" in SRC)
check("...and each binds its own scan first",
      SRC.count("_seen = _green_seen_waypoints(_gb)") == 1
      and SRC.count("_seen2 = _green_seen_waypoints(_gb)") == 1)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
