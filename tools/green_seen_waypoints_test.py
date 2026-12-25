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
import re
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
SRC = (ROOT / "backend/app/routers/admin.py").read_text()
sys.modules.setdefault("app.routers", types.ModuleType("app.routers"))

_i = SRC.index("def _green_seen_waypoints(")
_ns = {"__package__": "app.routers", "__name__": "app.routers.admin"}
# Read the module-level gates out of the source rather than retyping
# them, so a changed threshold cannot pass a stale test.
for _m in re.finditer(r"^(_[A-Z][A-Z0-9_]*)\s*=\s*([-\d.]+)\s*$", SRC, re.M):
    _ns[_m.group(1)] = (float(_m.group(2)) if "." in _m.group(2)
                        else int(_m.group(2)))
exec(SRC[_i:SRC.index("\ndef ", _i + 1)], _ns)
MAX_SPEED = _ns["_GREEN_TRACK_MAX_SPEED"]
MIN_STEP = _ns["_GREEN_TRACK_MIN_STEP"]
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

print("\n5. the path stays usable")
# everything identical -> the trim must still leave a usable path
flat = {"track": [(7.5, 0.3), (7.6, 0.3), (7.7, 0.3), (7.8, 0.3)]}
w = seen(flat)
check("a motionless comet still yields >= 2 waypoints", len(w) >= 2,
      f"{len(w)} points")

print("\n5b. both call sites ask the DRAWN CHAIN first")
# The tee pans on `timed_points` -- the points the tracer was drawn
# along -- and never wavers. The green now does the same: the stored
# chain IS the comet, and re-reading the rendered frames for orange
# is the fallback for when it is missing, not the primary.
check("the scan is bound once per path, for the fallback and the timing",
      SRC.count("_seen = _green_seen_waypoints(_gb)") == 1
      and SRC.count("_seen2 = _green_seen_waypoints(_gb)") == 1)
check("the chain is never itself the fallback",
      "or _green_track_waypoints(" not in SRC)
# In each selection the chain call must come BEFORE the `or <scan>`.
for _tag in ("or _seen\n", "or _seen2\n"):
    _at = SRC.find(_tag)
    check(f"`{_tag.strip()}` is a fallback, with the chain ahead of it",
          _at != -1
          and "_green_track_waypoints(" in SRC[max(0, _at - 400):_at],
          "chain precedes it" if _at != -1 else "not found")
check("the chain is divided by the GREEN width, not the tee's",
      SRC.count("_green_src_width(") == 3,
      f"{SRC.count('_green_src_width(')} (1 def + 2 call sites)")
# Read the width argument out of each chain call rather than
# pattern-matching one spelling of it: the call is multi-line now and
# a one-token swap back to the tee's width has to be caught.
for _tag, _want in (("_green_track_waypoints(\n                            ",
                     "_gwid"),
                    ("_green_track_waypoints(\n                             "
                     "       ", "_green_src_width(")):
    _at = SRC.find(_tag)
    _args = SRC[_at + len(_tag):SRC.find(")", _at + len(_tag))] if _at != -1 \
        else ""
    check(f"the chain is given {_want}, not the tee width",
          _at != -1 and _want in _args and "_fw," not in _args,
          _args.replace("\n", " ").strip()[:60])
_g = SRC.index("green_ball_x=(")
_head = SRC[_g:_g + 240]
check("the readout reports the end of the track the pan was given",
      "_gtrk[-1][1]" in _head, _head.split("\n")[1].strip())
check("...and the same track object is what the pan receives",
      "green_track=_gtrk," in SRC)

print("\n5c. _green_src_width, exercised not grepped")
# The whole point of the flip is dividing green pixels by the GREEN
# width. A helper that quietly always returned the tee's would look
# identical in the source and be the old bug again.
_j = SRC.index("def _green_src_width(")
_wns = {}
_state2 = {"path": "/green.mp4", "size": (2560, 1440), "boom": False}


class _P:
    def __init__(self, _p):
        self._p = _p

    def exists(self):
        return self._p is not None


def _probe(_p):
    if _state2["boom"]:
        raise RuntimeError("probe blew up")
    return _state2["size"]


_wns["Path"] = _P
_wns["_local_green"] = lambda row: _state2["path"]
_wns["_green_frame_size"] = _probe
exec(SRC[_j:SRC.index("\ndef ", _j + 1)], _wns)
gw = _wns["_green_src_width"]

check("the green source's own width wins", gw(object(), 1920) == 2560.0,
      f"{gw(object(), 1920)}")
_state2["size"] = None
check("an unreadable probe falls back to the caller's width",
      gw(object(), 1920) == 1920)
_state2["size"] = (0, 0)
check("a zero width is not a width", gw(object(), 1920) == 1920)
_state2["size"] = (2560, 1440)
_state2["path"] = None
check("no green file at all falls back", gw(object(), 1920) == 1920)
_state2["path"] = "/green.mp4"
_state2["boom"] = True
check("a probe that raises does not take the render down",
      gw(object(), 1920) == 1920)
_state2["boom"] = False
check("and with no fallback offered it says None",
      gw(object(), None) == 2560.0 and (_state2.update(path=None)
                                        or gw(object(), None) is None))
_state2["path"] = "/green.mp4"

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

print("\n7. the comet only -- nothing else wearing orange")
# Clip 2280, hole 8: a sunlit clump of dormant grass at x=0.90 passes
# the orange test on every frame of the green half. The scan reported
# gball 0.807 and the crop panned out to empty rough before turning
# back for the flag.
C2280 = [(5.799 + i * 0.0167, x) for i, x in enumerate(
    [0.4714, 0.4667, 0.4667, 0.4604, 0.4604, 0.4604, 0.4604, 0.4604,
     0.4604, 0.4604, 0.4604, 0.4604, 0.4604, 0.4604, 0.4604, 0.4604,
     0.4365, 0.4365])]
GRASS = [(6.10 + i * 0.0167, 0.807) for i in range(8)]

w = seen({"track": C2280})
check("the clean comet is untouched", len(w) == 17 and w[0][1] == 0.4714,
      f"{len(w)} pts, ends {w[-1][1]}")
_clean_end = w[-1][1]

w = seen({"track": C2280 + GRASS})
check("the grass at 0.807 is cut off the end",
      abs(w[-1][1] - _clean_end) < 1e-9,
      f"ends {w[-1][1]} (want {_clean_end})")
check("...and the comet before it is kept whole", len(w) == 17, f"{len(w)}")
check("the crop therefore never leaves the green",
      max(x for _, x in w) < 0.5, f"max {max(x for _, x in w):.4f}")

# KNOWN LIMIT, asserted so it cannot change unnoticed: the run is
# taken from the EARLIEST sample, so a false reading that lands
# before the comet captures the track and the comet is cut instead.
# Left as-is deliberately -- the obvious alternative, keeping the
# longest run, is worse here: the grass is in frame for the whole
# green half and the comet for a third of a second.
w = seen({"track": [(5.70, 0.807)] + C2280})
check("LIMIT: a false sample EARLIER than the comet wins the run",
      len(w) == 1 and abs(w[0][1] - 0.807) < 1e-9,
      f"{[round(x, 3) for _, x in w]}")
check("...but it still opens somewhere and still pans to the flag",
      w is not None and len(w) >= 1)

print("\n8. the jump gate is a speed, not a fixed step")
# Sparse sampling must not be mistaken for a teleport: the allowance
# grows with the gap, down to a floor for a stroke briefly occluded.
near = [(0.0, 0.40), (0.0167, 0.40 + MIN_STEP * 0.9)]
check("a step under the floor survives at 60fps", len(seen({"track": near})) == 2)
far = [(0.0, 0.40), (0.0167, 0.40 + MIN_STEP * 1.5)]
check("a step over the floor is cut at 60fps", len(seen({"track": far})) == 1)
gap = [(0.0, 0.40), (0.60, 0.40 + MAX_SPEED * 0.5)]
check("the same step survives across a 0.6s gap",
      len(seen({"track": gap})) == 2, "allowance scales with dt")
fast = [(0.0, 0.40), (0.60, 0.40 + MAX_SPEED * 0.8)]
check("but not a step faster than the speed limit",
      len(seen({"track": fast})) == 1)
check("direction does not matter -- a leap LEFT is cut too",
      len(seen({"track": [(0.0, 0.80), (0.0167, 0.80 - MIN_STEP * 1.5)]})) == 1)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
