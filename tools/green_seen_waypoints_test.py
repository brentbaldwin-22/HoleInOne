#!/usr/bin/env python3
"""FOLLOW THE COMET THE PICTURE SHOWS, AND STOP WHEN IT STOPS.

The stored green track is in GREEN-SOURCE coordinates; the pan needs
the COMPOSITE's. On clip 2352 the metadata put the ball at 0.761 and
the picture put it at 0.297, and the crop believed the metadata --
which is the "pans to the right side of the green" the owner reported.
`_green_seen_waypoints` takes the samples `_tracer_start_x` already
collected off the frames being cropped, so there is no coordinate to
get wrong, and trims the tail where the ball has come to rest.

    python3 tools/green_seen_waypoints_test.py
"""
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
SRC = (ROOT / "backend/app/routers/admin.py").read_text()
sys.modules.setdefault("app.routers", types.ModuleType("app.routers"))

_i = SRC.index("def _green_seen_waypoints(")
_ns = {"__package__": "app.routers", "__name__": "app.routers.admin"}
exec(SRC[_i:SRC.index("\ndef ", _i + 1)], _ns)
seen = _ns["_green_seen_waypoints"]

FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


print("\n1. nothing to follow")
check("None scan", seen(None) is None)
check("no track key", seen({}) is None)
check("empty track", seen({"track": []}) is None)
check("ONE point is a position, not a path",
      seen({"track": [(7.5, 0.31)]}) is None)
check("a None in the samples is dropped, not crashed on",
      seen({"track": [(7.5, 0.31), (None, 0.3), (7.6, 0.29)]}) is not None)

print("\n2. the trim: follow until it stops")
# descends, then sits still for eight samples
t = [(7.50 + i * 0.05, 0.40 - i * 0.02) for i in range(5)] \
    + [(7.75 + i * 0.05, 0.30) for i in range(8)]
w = seen({"track": t})
check("the static tail is trimmed", len(w) < len(t), f"{len(t)} -> {len(w)}")
check("the FIRST resting sample is kept, so the pan starts there",
      abs(w[-1][1] - 0.30) < 1e-9 and len(w) == 6, f"{len(w)} points")
check("every moving sample survives",
      [round(x, 4) for _, x in w[:5]] == [0.40, 0.38, 0.36, 0.34, 0.32])

print("\n3. a ball that never settles keeps every sample")
mv = [(7.5 + i * 0.05, 0.40 - i * 0.02) for i in range(9)]
check("no trim when it is still moving", len(seen({"track": mv})) == 9)

print("\n4. order and shape")
sc = {"track": [(7.9, 0.29), (7.5, 0.33), (7.7, 0.31)]}
w = seen(sc)
check("sorted by time", [t for t, _ in w] == sorted(t for t, _ in w))
check("(seconds, x) pairs of floats",
      all(isinstance(a, float) and isinstance(b, float) for a, b in w))

print("\n5. never returns a single point")
# everything identical -> the trim must still leave a usable path
flat = {"track": [(7.5, 0.3), (7.6, 0.3), (7.7, 0.3), (7.8, 0.3)]}
w = seen(flat)
check("a motionless comet still yields >= 2 waypoints", len(w) >= 2,
      f"{len(w)} points")

print("\n5b. both call sites ask the PICTURE first")
_w = SRC.count("_green_seen_waypoints(_gb)")
check("the vertical renderer prefers it over the stored track",
      _w == 2, f"{_w} of 2 call sites")
check("...with the metadata still there as the fallback",
      SRC.count("or _green_track_waypoints(") == 2)

print("\n6. clip 2352, the numbers measured off the file")
real = [(7.549, 0.3115), (7.566, 0.3115), (7.583, 0.3115), (7.599, 0.3115),
        (7.616, 0.3052), (7.633, 0.3021), (7.649, 0.3021), (7.666, 0.3021),
        (7.683, 0.3021), (7.699, 0.3021), (7.716, 0.3021), (7.733, 0.3021),
        (7.749, 0.2969), (7.766, 0.2969), (7.783, 0.2969), (7.799, 0.2969),
        (7.816, 0.2969), (7.833, 0.2969), (7.849, 0.2969), (7.866, 0.2969),
        (7.883, 0.2969)]
w = seen({"track": real})
check("21 samples trim to 13", len(w) == 13, f"{len(w)}")
check("opens on the comet, nowhere near the metadata's 0.761",
      abs(w[0][1] - 0.3115) < 1e-6 and abs(w[0][1] - 0.761) > 0.4,
      f"opens {w[0][1]:.3f}")
check("ends where the ball rests", abs(w[-1][1] - 0.2969) < 1e-6)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
