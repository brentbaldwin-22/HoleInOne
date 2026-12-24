#!/usr/bin/env python3
"""THE TEE'S LAST WAYPOINT MUST NOT LAND AFTER THE CUT.

The hold that parks the crop on the flight's end was placed at
`max(t_last + 0.01, cut_dur - 0.01)`. When the tee track ran to within
10ms of the cut that is AFTER it -- so once the green's opening
waypoint was sorted in, the very next waypoint pulled the crop back
toward the tee. On clip 2352 the crop left the cut at 0.41, swung out
to 0.496 and only reached the comet at 0.31 three tenths of a second
later: the "half a second where the tracer is not centred".

    python3 tools/cut_handoff_test.py
"""
import pathlib
import re
import sys

_SRC = (pathlib.Path(__file__).resolve().parents[1]
        / "backend/app/routers/admin.py").read_text()
_HDR = "\n".join(
    f"{n} = {v}" for n, v in
    re.findall(r"^(_GREEN_[A-Z_]+)\s*=\s*([0-9.]+)", _SRC, re.M)
) + "\n"
_ns: dict = {}
exec(_HDR + _SRC[_SRC.index("def _vertical_pan_path("):
                 _SRC.index("def _auto_delete_upload(")], _ns)
pan = _ns["_vertical_pan_path"]

FW, FPS, CUT, DUR = 1920, 60.0, 7.00, 14.75
PIN, TEE_X = 0.52, 0.886
FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


def track_to(t_end):
    """A tee flight whose last point sits `t_end` seconds in."""
    return [{"frame": int(t * FPS), "x": x * FW} for t, x in
            [(2.0, 0.60), (3.0, 0.70), (4.5, 0.80), (t_end, TEE_X)]]


# the comet, as the picture gives it: (secs, x)
GREEN = [(7.549, 0.3115), (7.616, 0.3052), (7.683, 0.3021), (7.749, 0.2969)]


def build(t_end):
    return pan(track_to(t_end), None, FPS, FW, CUT, golfer_x=0.5,
               impact_t=2.0, green_x=PIN, ball_green_x=0.2969,
               total_dur=DUR, green_track=GREEN, opening_x=0.60,
               opening_t=2.0)


print("\n1. the tee's hold never outlives the cut")
for t_end in (6.999, 6.995, 6.99, 6.95, 6.80, 5.00):
    p = build(t_end)
    bad = [(t, x) for t, x in p if t >= CUT and abs(x - TEE_X) < 1e-6]
    check(f"tee track ending at {t_end:.3f}s leaves nothing at/after the cut",
          not bad, f"{bad[:2]}" if bad else "")

print("\n2. the green still opens on the comet")
for t_end in (6.999, 6.95, 5.00):
    p = build(t_end)
    at_cut = [x for t, x in p if abs(t - CUT) < 1e-9]
    check(f"...and opens at 0.3115 (track ended {t_end:.3f}s)",
          at_cut and abs(at_cut[0] - GREEN[0][1]) < 1e-9,
          f"{at_cut}")

print("\n3. the path is still monotonic in time and sane")
for t_end in (6.999, 6.95, 5.00):
    p = build(t_end)
    ts = [t for t, _ in p]
    check(f"non-decreasing times (track ended {t_end:.3f}s)",
          ts == sorted(ts), f"{ts}")
    check(f"every x within the frame (track ended {t_end:.3f}s)",
          all(0.0 <= x <= 1.0 for _, x in p))

print("\n4. the tee half is NOT otherwise disturbed")
p_long, p_short = build(5.00), build(6.999)
pre = [(t, x) for t, x in p_long if t < CUT - 0.02]
check("a track ending well before the cut keeps its hold waypoint",
      any(abs(x - TEE_X) < 1e-6 for _, x in pre), f"{len(pre)} pre-cut pts")
check("the hold sits just before the cut, not long before",
      max(t for t, x in p_long if abs(x - TEE_X) < 1e-6) > CUT - 0.05)

print("\n5. the guard is in the shipping source")
check("the hold is clamped below cut_dur",
      "float(cut_dur) - 1e-3" in _SRC)
check("...and skipped when there is no room for it",
      "if _hold_t > t_last:" in _SRC)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
