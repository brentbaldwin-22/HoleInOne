#!/usr/bin/env python3
"""LAND, HOLD THREE SECONDS, THEN GO TO THE FLAG.

The green half used to leave for the pin on the comet's last frame.
The landing -- which is the shot -- was never actually held on, and
on a clip whose track overran the ball the crop swung out past the
flag and walked back to it, which is what the owner kept seeing.

The order is the whole point: the comet's end, a hold ON that spot,
then one pan to the flag and nothing after it. The crop must never
pass the flag on the way.

    python3 tools/green_land_hold_test.py
"""
import pathlib
import re
import sys

_SRC = (pathlib.Path(__file__).resolve().parents[1]
        / "backend/app/routers/admin.py").read_text()
# Constants read from the source, never retyped, so a changed gate
# cannot pass a stale test.
_HDR = "\n".join(
    f"{n} = {v}" for n, v in
    re.findall(r"^(_GREEN_[A-Z_]+)\s*=\s*([0-9.]+)", _SRC, re.M)
) + "\n"
_ns: dict = {}
exec(_HDR + _SRC[_SRC.index("def _vertical_pan_path("):
                 _SRC.index("def _auto_delete_upload(")], _ns)
pan = _ns["_vertical_pan_path"]
HOLD = _ns["_GREEN_LAND_HOLD_SEC"]
PAN = _ns["_GREEN_PIN_PAN_SEC"]
PAN_MIN = _ns["_GREEN_PIN_PAN_MIN_SEC"]
END = _ns["_GREEN_END_HOLD_SEC"]

FW, FPS, CUT = 1920, 60.0, 5.199
FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}"
          f"  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


def comet(end_t=6.066, end_x=0.4365):
    """A descent that finishes at (end_t, end_x)."""
    return [(5.799, 0.4714), (5.9, 0.4667), (6.0, 0.4604), (end_t, end_x)]


def green_of(path):
    return [(t, x) for t, x in sorted(path) if t >= CUT - 1e-9]


def run(pin=0.645, dur=23.61, track=None, end_x=0.4365):
    return green_of(pan(
        [], None, FPS, FW, CUT, golfer_x=0.886, impact_t=None,
        green_x=pin, ball_green_x=end_x, total_dur=dur,
        opening_x=0.886, opening_t=1.0,
        green_track=comet(end_x=end_x) if track is None else track))


print("\n0. the hold is three seconds, because that is what was asked")
# Every other gate here is read from the source so the test cannot
# drift. This one is pinned to its literal: the length was asked
# for -- three seconds first, then two -- so a change to it is a
# change to the request, not a tuning detail.
check("_GREEN_LAND_HOLD_SEC is 2.0s", HOLD == 2.0, f"{HOLD}")

print("\n1. the three beats, in order, on clip 2280's own numbers")
g = run()
a, b, c = g[-3], g[-2], g[-1]
check("the comet's end is a waypoint", abs(a[1] - 0.4365) < 1e-9, f"{a}")
check("the crop HOLDS there, it does not leave on the last frame",
      abs(b[1] - a[1]) < 1e-9, f"held at {b[1]}")
check(f"the hold is {HOLD}s", abs((b[0] - a[0]) - HOLD) < 1e-6,
      f"{b[0] - a[0]:.3f}s")
check(f"then one pan of {PAN}s to the flag",
      abs((c[0] - b[0]) - PAN) < 1e-6 and abs(c[1] - 0.645) < 1e-9,
      f"{c[0] - b[0]:.3f}s to {c[1]}")
check("and nothing after it -- interpolation holds the flag",
      c is g[-1])

print("\n2. after the landing it goes ONE way, and stops at the flag")
# The complaint that started this: out past the pin, then back to it.
# Bound the tail from the landing onward -- the descent before it is
# the comet's own path and may sit anywhere.
for _ex, _pin, _why in ((0.4365, 0.645, "landing left of the flag"),
                        (0.850, 0.645, "landing RIGHT of the flag"),
                        (0.500, 0.500, "landing on the flag")):
    _g = run(pin=_pin, end_x=_ex)
    _tail = [x for t, x in _g if t >= 6.066 - 1e-9]
    _lo, _hi = min(_tail), max(_tail)
    check(f"{_why}: tail stays within [land, flag]",
          _lo >= min(_ex, _pin) - 1e-9 and _hi <= max(_ex, _pin) + 1e-9,
          f"tail {_lo:.4f}-{_hi:.4f}")
    _mono = (all(b >= a - 1e-9 for a, b in zip(_tail, _tail[1:]))
             or all(b <= a + 1e-9 for a, b in zip(_tail, _tail[1:])))
    check(f"   ...and never doubles back", _mono,
          f"{[round(v, 4) for v in _tail]}")

print("\n3. a flag already under the crop needs no move at all")
g = run(pin=0.4400, end_x=0.4365)      # within the 0.01 dead band
check("nothing is appended past the comet's end",
      abs(g[-1][1] - 0.4365) < 1e-9 and abs(g[-1][0] - 6.066) < 1e-6,
      f"last {g[-1]}")

print("\n4. a short clip gives up the hold, never the pan")
# The pan is what reaches the flag; losing it strands the clip on the
# ball. The hold is the beat that yields.
_land_t = 6.066
for _room in (HOLD + PAN + 1.0, HOLD + PAN, PAN + 0.5, PAN,
              PAN_MIN, PAN_MIN / 2, 0.0):
    _dur = _land_t + END + _room
    g = run(dur=_dur)
    # Beats measured off the path: landing -> (hold) -> flag.
    _tail = [(t, x) for t, x in g if t >= _land_t - 1e-9]
    _flag_t = _tail[-1][0]
    _hold_t = _tail[-2][0] if len(_tail) > 2 else _land_t
    _pan_got = _flag_t - _hold_t
    _hold_got = _hold_t - _land_t
    _want_pan = max(PAN_MIN, min(PAN, _room))
    _want_hold = max(0.0, min(HOLD, _room - _want_pan))
    check(f"room {_room:4.2f}s -> pan {_want_pan:.2f}s hold {_want_hold:.2f}s",
          abs(_pan_got - _want_pan) < 1e-6
          and abs(_hold_got - _want_hold) < 1e-6,
          f"got pan {_pan_got:.3f} hold {_hold_got:.3f}")
    check("   ...and the flag is reached regardless",
          abs(_tail[-1][1] - 0.645) < 1e-9, f"{_tail[-1][1]}")

print("\n5. the hold cannot be negative, whatever the room")
g = run(dur=6.0)          # total_dur BEFORE the landing
_ts = [t for t, _ in g]
check("waypoints stay in order", _ts == sorted(_ts), f"{_ts[-3:]}")
check("the flag is still the last thing", abs(g[-1][1] - 0.645) < 1e-9)

print("\n6. no flag marked -> no hold-and-pan invented")
g = run(pin=None)
check("nothing is appended past the comet when there is no pin",
      abs(g[-1][1] - 0.4365) < 1e-9, f"{g[-1]}")

print("\n7. the renderer's revision moved, or none of this ships")
# fingerprint() folds RENDER_REV in; without a bump an unchanged
# swing re-produces to the cached file and the fix is invisible.
_pq = (pathlib.Path(__file__).resolve().parents[1]
       / "backend/app/services/produce_queue.py").read_text()
_rev = re.search(r'RENDER_REV = "([^"]+)"', _pq).group(1)
check("RENDER_REV is past the pace-change revision",
      _rev > "2026-12-24-replay-pace", _rev)
check("it is still folded into the fingerprint", '"rev": RENDER_REV' in _pq)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
