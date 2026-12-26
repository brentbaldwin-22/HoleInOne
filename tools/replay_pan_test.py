#!/usr/bin/env python3
"""THE 9:16 PAN FOLLOWS THE REPLAY'S TRACER TOO.

A green-view replay shows the flight AGAIN from earlier in the same
recording. The pan cannot find it the way it finds the tee->green cut,
because there is no scene change to detect: the replay opens on a view
already on screen. The produce writes the geometry down instead.

    composite_second = replay_at + (frame / green_cut_fps - replay_src)

Without a replay nothing changes -- the crop stops on the flag, which
is what a clip of ten or fifteen seconds has always done.

    python3 tools/replay_pan_test.py
"""
import pathlib
import re
import subprocess
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "backend/app/routers/admin.py").read_text()
VID = (ROOT / "backend/app/services/video.py").read_text()
REV = (ROOT / "backend/app/services/produce_queue.py").read_text()

_ns: dict = {}
for _m in re.finditer(r"^([A-Z_][A-Z0-9_]*)\s*=\s*([-\d.]+)\s*$", SRC, re.M):
    _ns[_m.group(1)] = (float(_m.group(2)) if "." in _m.group(2)
                        else int(_m.group(2)))
for _fn in ("_replay_waypoints", "_vertical_pan_path"):
    _i = SRC.index(f"\ndef {_fn}(")
    exec(SRC[_i:SRC.index("\ndef ", _i + 1)], _ns)
replay_wp = _ns["_replay_waypoints"]
pan_path = _ns["_vertical_pan_path"]

GF, W, FPS = 60.0, 1920.0, 60.0
CUT, GREEN = 6.1, 10.0
AT = CUT + GREEN              # the replay opens here
FAILED = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}"
          f"  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


# A 1080-wide crop in a 1920 frame can only be centred between
# 0.281 and 0.719; outside that the solver clamps and no pan can
# put the tracer dead centre. These stay inside it on purpose.
def geom(at=AT, src=40.0, dur=8.0, n=13, x0=0.32, x1=0.68):
    return {"at": at, "src": src, "dur": dur,
            "pts": [[int((src + k * 0.25) * GF),
                     (x0 + (x1 - x0) * k / max(1, n - 1)) * W]
                    for k in range(n)]}


def swing(**kw):
    return {"green_cut_fps": GF, "replay_geom": geom(**kw)}


print("\n1. green frames land on the right composite seconds")
pts, a, b = replay_wp(swing(), W)
check("the replay opens where the produce said it does",
      abs(a - AT) < 1e-9, f"{a}")
check("and runs for its recorded length", abs(b - (AT + 8.0)) < 1e-9)
check("the first tracer point is at the opening frame",
      abs(pts[0][0] - AT) < 1e-9, f"{pts[0][0]:.3f}")
check("later points follow at the recording's own spacing",
      abs((pts[1][0] - pts[0][0]) - 0.25) < 1e-9)
check("x is a frame fraction, not pixels",
      abs(pts[0][1] - 0.32) < 1e-9 and all(0 <= x <= 1 for _, x in pts))
# Two points 30 frames apart: a second at 30fps, half of one at 60.
_rate = {"green_cut_fps": 30.0, "replay_geom": {
    "at": AT, "src": 10.0, "dur": 4.0,
    "pts": [[300, 0.32 * W], [330, 0.5 * W]]}}
check("the green's OWN fps does the dividing, not the composite's",
      abs(replay_wp(_rate, W)[0][1][0] - (AT + 1.0)) < 1e-9,
      f"{replay_wp(_rate, W)[0][1][0] - AT:.2f}s apart at 30fps")
check("...and the same frames at 60fps would not even be in the window",
      replay_wp({**_rate, "green_cut_fps": 60.0}, W) is None)

print("\n2. only what is actually on screen during the replay")
_g = geom()
_g["pts"] = [[int(30.0 * GF), 100.0]] + _g["pts"] + [[int(99.0 * GF), 900.0]]
_sw = {"green_cut_fps": GF, "replay_geom": _g}
check("a point from before the window is dropped",
      len(replay_wp(_sw, W)[0]) == 13, f"{len(replay_wp(_sw, W)[0])} of 15")
check("...and one from after it too",
      all(AT <= t <= AT + 8.0 for t, _ in replay_wp(_sw, W)[0]))
check("waypoints come out in time order",
      all(q[0] <= r[0] for q, r in zip(*[replay_wp(_sw, W)[0]] * 2
                                       )) if False else
      all(replay_wp(_sw, W)[0][k][0] <= replay_wp(_sw, W)[0][k + 1][0]
          for k in range(len(replay_wp(_sw, W)[0]) - 1)))

print("\n3. what it refuses")
for lab, arg in (("no replay recorded", {"green_cut_fps": GF}),
                 ("a width where a swing should be", 1920.0),
                 ("None", None),
                 ("no green fps", {"replay_geom": geom()}),
                 ("a zero-length replay", swing(dur=0.0))):
    check(f"{lab} -> nothing", replay_wp(arg, W) is None)
check("a zero frame width -> nothing", replay_wp(swing(), 0) is None)
check("a single point is not a path",
      replay_wp(swing(n=1), W) is None)

print("\n4. the replay owns the tail of the pan")
TRK = [{"frame": int(t * FPS), "x": 0.5 * W} for t in (0.0, 1.0, 2.0)]
KW = dict(track=TRK, rest_xy=None, fps=FPS, frame_w=W, cut_dur=CUT,
          green_x=0.65, ball_green_x=0.44, total_dur=AT + 8.0,
          green_track=[(CUT, 0.56), (CUT + 0.8, 0.44)])
_r = replay_wp(swing(), W)
with_r = pan_path(**KW, replay=_r[0])
without = pan_path(**KW, replay=None)
check("no waypoint from the green half survives into the replay",
      all(t < AT for t, _ in with_r if (t, _) not in _r[0]),
      f"{len([1 for t, _ in with_r if t >= AT])} at/after {AT}")
check("the replay's own waypoints are all there",
      all(q in with_r for q in _r[0]))
check("the crop is still on the flag one frame before the cut",
      any(abs(t - (AT - 1.0 / FPS)) < 1e-9 for t, _ in with_r))
check("...holding the value it had, not drifting toward the replay",
      next(x for t, x in with_r if abs(t - (AT - 1.0 / FPS)) < 1e-9)
      == next(x for t, x in reversed(with_r) if t < AT - 1.0 / FPS))
check("the tee half is untouched by any of it",
      [q for q in with_r if q[0] < CUT] == [q for q in without if q[0] < CUT])

print("\n5. no replay, no change -- the crop stops on the flag")
check("the path is exactly what it was before this existed",
      pan_path(**KW, replay=None) == pan_path(**KW))
check("...and a swing with the box unticked produces no replay",
      replay_wp({"green_cut_fps": GF, "replay_geom": None}, W) is None)
check("the last thing it points at is the flag",
      abs(without[-1][1] - 0.65) < 0.01, f"{without[-1][1]:.3f}")


def centers(pan, n, fps, cut_sec, w=1920, cw=1080):
    """The crop solver lifted out of make_vertical_pan."""
    body = VID[VID.index("def make_vertical_pan("):]
    sec = body[body.index("        pts = sorted("):
               body.index("tmp_v = out.with_suffix")]
    ns = {"np": np}
    exec("def solve(pan_path, n, fps, w, cw, cut_sec=None):\n"
         + "\n".join(ln[4:] if ln.startswith("    ") else ln
                     for ln in sec.splitlines())
         + "\n    return centers\n", ns)
    return ns["solve"](pan, n, fps, w, cw, cut_sec)


print("\n6. the replay's opening frame is a cut, not a camera move")
N = int((AT + 8.0) * FPS)
c1 = centers(with_r, N, FPS, [CUT])
c2 = centers(with_r, N, FPS, [CUT, AT])
_i = int(round(AT * FPS))
_want = _r[0][0][1] * 1920
check("told about it, the crop is on the tracer as the replay opens",
      abs(c2[_i] - _want) < 40, f"off by {abs(c2[_i] - _want):.0f}px")
check("not told, it is still crawling there",
      abs(c1[_i] - _want) > 120, f"off by {abs(c1[_i] - _want):.0f}px")
# A DOCUMENTED LIMIT, not a bug: the crop is 1080 of 1920, so its
# centre lives in [0.281, 0.719] and a tracer outside that cannot be
# centred by any pan. It is clamped to the nearest reachable framing.
_edge = {"green_cut_fps": GF, "replay_geom": geom(x0=0.05, x1=0.10)}
_er = replay_wp(_edge, W)
_ec = centers(pan_path(**KW, replay=_er[0]), N, FPS, [CUT, AT])
check("a tracer near the frame edge is clamped, not chased off-frame",
      abs(_ec[_i] - 540.0) < 1e-6, f"{_ec[_i]:.1f}px (floor is 540)")
check("...and the crop never leaves the frame anywhere",
      float(_ec.min()) >= 540.0 - 1e-6 and float(_ec.max()) <= 1380.0 + 1e-6)
check("the tee->green cut still works the same with two cuts given",
      float(np.abs(c1[:int(CUT * FPS) - 2] - c2[:int(CUT * FPS) - 2]).max())
      == 0.0)

print("\n7. one cut behaves exactly as it always did")
_old = subprocess.run(["git", "-C", str(ROOT), "show",
                       "HEAD:backend/app/services/video.py"],
                      capture_output=True, text=True).stdout
_ob = _old[_old.index("def make_vertical_pan("):]
_os = _ob[_ob.index("        pts = sorted("):_ob.index("tmp_v = out.with_suffix")]
_ons = {"np": np}
exec("def solve(pan_path, n, fps, w, cw, cut_sec=None):\n"
     + "\n".join(ln[4:] if ln.startswith("    ") else ln
                 for ln in _os.splitlines()) + "\n    return centers\n", _ons)
rng = np.random.default_rng(11)
_worst = 0.0
for _ in range(120):
    _n = int(rng.integers(60, 1200))
    _f = float(rng.choice([30.0, 60.0]))
    _p = sorted((float(rng.uniform(0, _n / _f)), float(rng.uniform(0, 1)))
                for _ in range(int(rng.integers(2, 20))))
    _c = float(rng.uniform(0, _n / _f))
    _a = _ons["solve"](_p, _n, _f, 1920, 1080, _c)
    _worst = max(_worst,
                 float(np.abs(_a - centers(_p, _n, _f, _c)).max()),
                 float(np.abs(_a - centers(_p, _n, _f, [_c])).max()))
check("120 random clips, bit-identical to HEAD", _worst == 0.0,
      f"worst {_worst:.12f}px")
check("a bare float is still accepted", centers(with_r, N, FPS, CUT) is not None)
check("and no cut at all", centers(with_r, N, FPS, None) is not None)

print("\n8. the produce writes it down and both paths read it")
check("the one-pass records where the replay landed",
      'out_rep["replay_geom"] = {' in SRC)
check("...at tee + green, which is where it plays",
      '"at": round(float(tee_video_dur) + float(green_sec), 4),' in SRC)
check("...with the green-clock start it replays from",
      '"src": round(float(_replay[0]), 4),' in SRC)
check("...and the tracer points themselves", '"pts": [[int(q["frame"])' in SRC)
check("it is saved against the swing",
      '_sw_rec["replay_geom"] = (_op or {}).get("replay_geom")' in SRC)
check("...through the save that was already there, not a second write",
      SRC.count("_d3_save_swing(db, row.id, _slot") == 1)
check("the produce path builds replay waypoints",
      "_rp = _replay_waypoints(_sw, _gwid)" in SRC)
check("...hands them to the pan", "replay=(_rp[0] if _rp else None)," in SRC)
check("...and gives the renderer both cuts",
      "cut_sec=([_cut] + ([_rp[1]] if _rp else []))," in SRC)
check("the on-demand path does the same",
      "_rp2 = _replay_waypoints(" in SRC
      and "replay=(_rp2[0] if _rp2 else None)," in SRC
      and "cut_sec=([_cut] + ([_rp2[1]] if _rp2 else []))," in SRC)
check("...off the SWING there, not the width beside it",
      "_rp2 = _replay_waypoints(\n                            seg," in SRC)
check("RENDER_REV moved, so existing clips re-render",
      'RENDER_REV = "2026-12-26-replay-pan"' in REV)

print()
if FAILED:
    print(f"{len(FAILED)} FAILED:")
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("all good")
