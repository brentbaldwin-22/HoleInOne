#!/usr/bin/env python3
"""DOES THE GREEN HALF FOLLOW THE TRACER, AND ONLY THEN GO TO THE FLAG?

The complaint: "it starts off perfectly where we want to after the cut,
where the orange tracer is, but then it quickly pans over to the right
side of the green in every clip."

It did, and for a reason that had nothing to do with the shot. The
green beats parked the crop on ONE x -- the tracer's starting point --
held it for `_GREEN_BALL_HOLD_SEC`, then walked to the pin. The walk
was on a timer, so on any clip where the ball was still in the air at
the end of that hold the camera left while the ball was falling. On a
short green half the hold shrank too, which made it leave sooner.

Wanted instead: ride the comet down, and start for the flag at the
moment the tracer stops.

admin.py cannot be imported here (fastapi is absent, and py3.9 chokes
on deps.py's `str | None` at def time), so the functions are read off
the shipping source and exec'd alone -- the same trick the other tools
use.

    python3 tools/green_follow_pan_test.py
"""
import pathlib
import re
import sys

_SRC = (pathlib.Path(__file__).resolve().parents[1]
        / "backend/app/routers/admin.py").read_text()

# CONSTANTS READ FROM SOURCE, never retyped here: a test carrying its
# own copy of the number under test is not testing it.
_HDR = "\n".join(
    f"{n} = {v}" for n, v in
    re.findall(r"^(_GREEN_[A-Z_]+|D3_DESCENT_LEAD_SEC)\s*=\s*([0-9.]+)",
               _SRC, re.M)
) + "\n"
for _needed in ("_GREEN_PIN_PAN_SEC", "_GREEN_BALL_HOLD_SEC",
                "D3_DESCENT_LEAD_SEC"):
    assert _needed in _HDR, f"{_needed} moved or changed shape"

_ns: dict = {}
exec(_HDR + _SRC[_SRC.index("def _green_track_waypoints("):
                 _SRC.index("def _auto_delete_upload(")], _ns)
pan_path = _ns["_vertical_pan_path"]
waypoints = _ns["_green_track_waypoints"]
LEAD = _ns["D3_DESCENT_LEAD_SEC"]
PAN = _ns["_GREEN_PIN_PAN_SEC"]
PAN_MIN = _ns["_GREEN_PIN_PAN_MIN_SEC"]
# The crop now SITS where the comet met the ground before it
# leaves, so the flag arrives a hold later than it used to.
LAND = _ns["_GREEN_LAND_HOLD_SEC"]
END_HOLD = _ns["_GREEN_END_HOLD_SEC"]

FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


def at(path, t):
    """The crop's x at time t -- the same linear read the renderer does."""
    pts = sorted(path)
    if t <= pts[0][0]:
        return pts[0][1]
    for (t0, x0), (t1, x1) in zip(pts, pts[1:]):
        if t0 <= t <= t1:
            if t1 == t0:
                return x1
            return x0 + (x1 - x0) * (t - t0) / (t1 - t0)
    return pts[-1][1]


# ── a clip shaped like the ones in the complaint ──────────────────
FW, FPS = 1920, 30.0
CUT, DUR, PIN = 6.0, 16.0, 0.80
# The comet: ball enters upper-left and settles left of the flag.
# Frames are GREEN-SOURCE numbers; first one is what the lead anchors.
GT_X = [0.30, 0.33, 0.37, 0.41, 0.44, 0.46]
SWING = {"green_track": [{"frame": 500 + i * 6, "x": x * FW, "y": 400}
                         for i, x in enumerate(GT_X)]}

print("\n1. the waypoint helper maps green frames to composite time")
wp = waypoints(SWING, FW, FPS, CUT)
check("a multi-point track becomes waypoints", wp is not None and len(wp) == 6)
check("the first point sits one lead after the cut",
      abs(wp[0][0] - (CUT + LEAD)) < 1e-6, f"t={wp[0][0]:.2f}")
check("spacing comes from the frame numbers",
      abs((wp[1][0] - wp[0][0]) - 6 / FPS) < 1e-6)
check("x is a frame fraction", abs(wp[0][1] - 0.30) < 1e-9)
check("a one-point track is a position, not a path",
      waypoints({"green_track": [{"frame": 500, "x": 100, "y": 1}]},
                FW, FPS, CUT) is None)
check("no track -> None", waypoints({}, FW, FPS, CUT) is None)
check("junk -> None, not an exception",
      waypoints({"green_track": [{"frame": None, "x": None}]},
                FW, FPS, CUT) is None)
check("zero fps -> None", waypoints(SWING, FW, 0, CUT) is None)

print("\n2. the crop rides the comet")
p = pan_path([], None, FPS, FW, CUT, green_x=PIN, ball_green_x=0.30,
             total_dur=DUR, green_track=wp)
check("it is on the comet's first x at the cut",
      abs(at(p, CUT) - GT_X[0]) < 1e-6, f"x={at(p, CUT):.3f}")
rode = all(abs(at(p, t) - x) < 1e-6 for t, x in wp)
check("every plotted point is hit exactly", rode)
mid_t, mid_x = wp[len(wp) // 2]
check("mid-descent it is ON the ball, not en route to the flag",
      abs(at(p, mid_t) - mid_x) < 1e-6,
      f"x={at(p, mid_t):.3f} (pin {PIN})")

print("\n3. the flag comes after the tracer stops -- the actual bug")
t_end, x_end = wp[-1]
check("still on the ball the instant the tracer ends",
      abs(at(p, t_end) - x_end) < 1e-6)
check("has NOT started for the flag before then",
      at(p, t_end - 0.01) < x_end + 1e-6)
check("STILL on the landing a hold after the tracer ends",
      abs(at(p, t_end + LAND) - x_end) < 1e-6,
      f"x={at(p, t_end + LAND):.3f} at t={t_end + LAND:.2f}")
check("reaches the pin one hold and one pan after the tracer ends",
      abs(at(p, t_end + LAND + PAN) - PIN) < 1e-6,
      f"t={t_end + LAND + PAN:.2f}")
check("and holds the flag to the last frame",
      abs(at(p, DUR) - PIN) < 1e-6)
check("waypoint times strictly increase",
      all(b[0] > a[0] for a, b in zip(sorted(p), sorted(p)[1:])))

print("\n4. the old timer no longer decides anything")
# THE CLIP THE COMPLAINT IS ABOUT: a descent still running when the
# old fixed hold expired. Under the old beats the camera left for the
# flag at cut+hold with the ball still in the air -- "it quickly pans
# over to the right side of the green".
HOLD = _ns["_GREEN_BALL_HOLD_SEC"]
LONG = {"green_track": [
    {"frame": 500 + i * 12, "x": x * FW, "y": 1}
    for i, x in enumerate([0.30, 0.32, 0.34, 0.36, 0.38, 0.40,
                           0.42, 0.44, 0.45, 0.46, 0.47, 0.48])]}
wl = waypoints(LONG, FW, FPS, CUT)
tl_end, xl_end = wl[-1]
pl = pan_path([], None, FPS, FW, CUT, green_x=PIN, ball_green_x=0.30,
              total_dur=DUR, green_track=wl)
old_leave = CUT + HOLD
check("the descent is still running when the old hold expired",
      tl_end > old_leave, f"tracer ends {tl_end:.2f}s, old hold {old_leave:.2f}s")
check("at that moment the camera is ON the comet, not walking to the flag",
      abs(at(pl, old_leave) - at(wl, old_leave)) < 1e-6,
      f"x={at(pl, old_leave):.3f}, comet {at(wl, old_leave):.3f}, pin {PIN}")
check("it only reaches the flag after the tracer stops",
      abs(at(pl, tl_end + LAND + PAN) - PIN) < 1e-6
      and at(pl, tl_end) < PIN - 0.2)
# What the OLD path does with the same clip, for contrast.
po = pan_path([], None, FPS, FW, CUT, green_x=PIN, ball_green_x=0.30,
              total_dur=DUR)
# The defect is WHEN THE OLD PATH STARTS LEAVING, not when it
# arrives: the camera slides off the falling ball from cut+hold
# onwards, which is what reads as "it pans away in every clip".
_probe = old_leave + 0.5
check("...where the old beats were already sliding off the ball",
      _probe < tl_end and at(po, _probe) > 0.30 + 0.03,
      f"old x={at(po, _probe):.3f} at {_probe:.2f}s, "
      f"{tl_end - _probe:.2f}s before the ball landed; new x="
      f"{at(pl, _probe):.3f} (still on the comet)")

print("\n5. edges")
p2 = pan_path([], None, FPS, FW, CUT, green_x=None, ball_green_x=0.30,
              total_dur=DUR, green_track=wp)
check("no pin known -> rides the comet and stays put",
      abs(at(p2, DUR) - x_end) < 1e-6)
p3 = pan_path([], None, FPS, FW, CUT, green_x=x_end + 0.005,
              ball_green_x=0.30, total_dur=DUR, green_track=wp)
check("flag already in shot -> no pan",
      abs(at(p3, DUR) - x_end) < 1e-6)
short = t_end + 0.5 + END_HOLD
p4 = pan_path([], None, FPS, FW, CUT, green_x=PIN, ball_green_x=0.30,
              total_dur=short, green_track=wp)
_reach = [t for t, x in sorted(p4) if abs(x - PIN) < 1e-9]
check("a short tail shrinks the pan but keeps the floor",
      _reach and (_reach[0] - t_end) >= PAN_MIN - 1e-9,
      f"pan {(_reach[0] - t_end):.2f}s, floor {PAN_MIN}")
# A TRACK WITH REPEATED FRAMES. The plotter can emit two points on
# one frame; without the monotonic bump they become two waypoints at
# the same timestamp and the interpolation runs backwards between
# them -- a visible twitch in the crop.
DUP = {"green_track": [{"frame": f, "x": x * FW, "y": 1} for f, x in
                       [(500, 0.30), (500, 0.31), (506, 0.34),
                        (506, 0.35), (512, 0.38)]]}
wd = waypoints(DUP, FW, FPS, CUT)
pd = pan_path([], None, FPS, FW, CUT, green_x=PIN, ball_green_x=0.30,
              total_dur=DUR, green_track=wd)
_ts = [t for t, _ in pd]
check("repeated frames still give strictly increasing waypoints",
      all(b > a for a, b in zip(_ts, _ts[1:])),
      f"{len(_ts)} waypoints")
check("...and the duplicates are not dropped",
      len([t for t, _ in pd if t >= CUT]) >= len(wd))

p5 = pan_path([], None, FPS, FW, CUT, green_x=PIN, ball_green_x=0.30,
              total_dur=None, green_track=wp)
check("unknown duration still reaches the flag",
      abs(at(p5, t_end + LAND + PAN) - PIN) < 1e-6)

print("\n6. without a track nothing changes")
p6 = pan_path([], None, FPS, FW, CUT, green_x=PIN, ball_green_x=0.30,
              total_dur=DUR)
check("the old beats still run",
      abs(at(p6, CUT) - 0.30) < 1e-6
      and abs(at(p6, CUT + _ns["_GREEN_BALL_HOLD_SEC"]) - 0.30) < 1e-6
      and abs(at(p6, CUT + _ns["_GREEN_BALL_HOLD_SEC"] + PAN) - PIN) < 1e-6)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
