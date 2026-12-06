#!/usr/bin/env python3
"""The complete single pass, end to end, on whatever cores you give it.

    taskset -c 0 python3 tools/onepass_bench.py        # one core
    REPS=5 taskset -c 0 python3 tools/onepass_bench.py

Builds its own fixtures under BENCH_DIR (default the system temp) --
nobody's real footage is in a container -- so the ABSOLUTE numbers
are not production's. The ratios are, and they are what this is for.

Run it with nothing else on the machine. A first set of medians here
read 45.5s against 20.9s for the same work, the difference being a
test suite running on the other cores of a shared container.
"""
import os, statistics, sys, tempfile
from pathlib import Path
sys.path.insert(0, "/home/user/HoleInOne/backend")
import numpy as np, cv2
cv2.setNumThreads(1)
from app.services import onepass as OP
from app.services.intro_overlay import plan_overlays

B = Path(os.environ.get("BENCH_DIR")
         or (Path(os.environ.get("TMPDIR", "/tmp")) / "produce_bench"))
B.mkdir(parents=True, exist_ok=True)
TEE, GRN = B/"tee_src.mp4", B/"green_src.mp4"
TEE_V, GRN_V, FPS, H = 4.0, 2.0, 60.0, 1080
DUR = TEE_V + GRN_V
LW, LH, LX, LY = 1100, 760, 400, 80

PANDIR = B / "panels"
plan = plan_overlays(PANDIR, "A Player", "Test GC", 8, 4, 150,
                     target_xy=(900, 500), plate_text="12 ft",
                     plate_rest_at_sec=4.0, clip_seconds=DUR)
PANELS, TAIL = plan["panels"], plan["tail_sec"]
print("panels: %d, plate tail %.2fs -> clip runs %.2fs"
      % (len(PANELS), TAIL, DUR + TAIL))

def layers():
    glow = np.zeros((LH, LW, 3), np.uint8); core = np.zeros((LH, LW, 4), np.uint8)
    def g(i):
        cv2.line(glow, (0, LH-1), (min(LW-1, i*3), max(0, LH-1-i*2)),
                 (60, 90, 110), 25, cv2.LINE_AA); return glow.tobytes()
    def c(i):
        cv2.line(core, (0, LH-1), (min(LW-1, i*3), max(0, LH-1-i*2)),
                 (255, 235, 120, 255), 9, cv2.LINE_AA); return core.tobytes()
    return [OP.Layer("screen", LX, LY, LW, LH, g),
            OP.Layer("over", LX, LY, LW, LH, c)]

KEY = OP.cache_key(tee_src=TEE, green_src=GRN, t0=5.0, tee_dur=TEE_V,
                   g0=8.0, green_dur=GRN_V, height=H, fps=FPS,
                   extra={"tail": TAIL})
CLEAN = OP.clean_path(B, 2081, 1, KEY)
TOTAL = DUR + TAIL

def initial(with_clean):
    return OP.run(out_path=B/"full_initial.mp4",
                  sources=[{"path": TEE, "args": ["-ss", "5"]},
                           {"path": GRN, "args": ["-ss", "8"]}],
                  layers=layers(), panels=PANELS,
                  audio={"path": TEE, "args": ["-ss", "5"]},
                  duration=TOTAL, height=H, fps=FPS, from_cache=False,
                  tee_dur=TEE_V, green_dur=GRN_V, tail_sec=TAIL,
                  clean_out=CLEAN if with_clean else None)

def edit():
    return OP.run(out_path=B/"full_edit.mp4", sources=[{"path": CLEAN}],
                  layers=layers(), panels=PANELS, duration=TOTAL,
                  height=H, fps=FPS, from_cache=True)

REPS = int(os.environ.get("REPS", "3"))
for label, fn in (("initial production, one pass", lambda: initial(False)),
                  ("initial + clean composite cached", lambda: initial(True)),
                  ("tracer edit from the cache", edit)):
    rs = [fn() for _ in range(REPS)]
    bad = [r for r in rs if not r.get("ok")]
    if bad:
        print("%-36s FAILED: %s" % (label, bad[0].get("error","")[:400])); continue
    print("%-36s %6.2fs  1 encode  draw %.2fs  out %.2f MB%s"
          % (label, statistics.median(r["seconds"] for r in rs),
             rs[-1].get("draw_sec", 0), rs[-1]["out_bytes"]/1e6,
             ("  cache %.1f MB" % (rs[-1].get("clean_bytes",0)/1e6))
             if rs[-1].get("wrote_clean") else ""))
