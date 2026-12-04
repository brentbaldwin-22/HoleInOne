#!/usr/bin/env python3
"""The tracer is extended, not redrawn, and looks exactly the same.

56% OF THE RENDER, AND O(n^2). `_draw_dashed_tracer` redrew the whole
line on every frame: 106,151 `cv2.line` calls over one render, 222 per
frame, plus a GaussianBlur and a fade map rebuilt from scratch each
time.

It never had to. `_fade` and `_core_t` read only a segment's ABSOLUTE
position in the finished line, so frame N's picture is frame N-1's
with one more segment on it, and `visible` is always a PREFIX of the
smoothed points. `_TracerLayers` keeps the layers and extends them;
only the composite onto the live frame is per-frame, because only the
video underneath it changes.

IDENTICAL IS THE REQUIREMENT, not "close". This is the product's
signature visual. The check draws both ways onto the same background
at many prefix lengths and compares pixels: anything but zero is a
regression.

A NOTE ON HOW THAT WAS NEARLY GOT WRONG. The first comparison ran
through two H.264 encodes and reported a worst-pixel difference of
128, so I went looking for a fault in the drawing and "fixed" one
that was not there. Comparing the frames before they were encoded
gave zero. Two CRF-18 encodes of a thin bright line do not agree, and
nothing about that says anything about the renderer.

    python3 tools/tracer_layers_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.services.ai_tracer as T  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-56s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])

print("\n1. the renderer uses the layers, and can fall back")
_src = (ROOT / "backend/app/services/ai_tracer.py").read_text()
check("the render loop draws from them", "_tlayers.draw(frame, len(visible))"
      in _src)
check("...and redraws the old way if they could not be built",
      "if _tlayers is not None and _tlayers.ok:" in _src
      and "_draw_dashed_tracer(" in _src)
check("the grouped polylines are kept, not replaced by per-segment lines",
      "cv2.polylines(canvas, [pts], False, colour, thickness, cv2.LINE_AA)"
      in _src)

if not T.HAS_NP:
    print("\n(numpy missing — the pictures are not compared)")
else:
    import numpy as np

    print("\n2. and the picture is identical at every prefix")
    H, W, N, F0, F1 = 1080, 1920, 306, 259, 580
    TEE, APEX, END = (1145., 721.), (1590., 185.), (1785., 790.)
    pts_i, frames = [], []
    for k in range(N):
        u = k / (N - 1)
        frames.append(int(round(F0 + u * (F1 - F0))))
        pts_i.append((
            int(round((1-u)**2*TEE[0] + 2*(1-u)*u*APEX[0] + u*u*END[0])),
            int(round((1-u)**2*TEE[1] + 2*(1-u)*u*APEX[1] + u*u*END[1]))))

    def the_old_way(bg, n):
        a = bg.copy()
        runs, cur, cs, prev = [], [], 0, None
        for vi in range(n):
            f = frames[vi]
            if prev is not None and (f - prev) > 2:
                if len(cur) >= 2:
                    runs.append((cs, cur))
                cur = []
            if not cur:
                cs = vi
            cur.append(pts_i[vi])
            prev = f
        if len(cur) >= 2:
            runs.append((cs, cur))
        for off, run in runs:
            T._draw_dashed_tracer(a, run, total_points=N, offset_points=off)
        return a

    bg = np.full((H, W, 3), 90, np.uint8)
    # ── ONE CACHE, EXTENDED, which is what the render does ─────────
    #
    # A FRESH CACHE PER PREFIX HIDES THE ONLY BUGS THIS CAN HAVE. The
    # first version of this test did exactly that and passed while
    # the tail group accumulated anti-aliasing on every frame it grew
    # (110 levels) and the overlap bridged a gap. Both only appear
    # when one cache is carried across frames.
    L = T._TracerLayers(H, W, pts_i, frames, N, max(3.5, H * 0.008))
    worst, checked = 0, 0
    for n in range(3, N + 1, 7):
        a = the_old_way(bg, n)
        b = bg.copy()
        L.draw(b, n)
        worst = max(worst, int(np.abs(a.astype(np.int16)
                                      - b.astype(np.int16)).max()))
        checked += 1
    check("%d prefixes on ONE extended cache, worst difference 0"
          % checked, worst, 0)
    # And every single frame of a flight, not every seventh.
    L2 = T._TracerLayers(H, W, pts_i, frames, N, max(3.5, H * 0.008))
    worst2 = 0
    for n in range(2, N + 1):
        b = bg.copy()
        L2.draw(b, n)
        if n % 23 == 0 or n == N:
            a = the_old_way(bg, n)
            worst2 = max(worst2, int(np.abs(a.astype(np.int16)
                                            - b.astype(np.int16)).max()))
    check("...and after every frame of the flight is drawn", worst2, 0)

    print("\n3. extended in place, not rebuilt each time")
    # ONE OBJECT ACROSS FRAMES is the whole point. Rebuilding it per
    # frame would be identical AND as slow as before, and the test
    # above would not notice.
    L = T._TracerLayers(H, W, pts_i, frames, N, max(3.5, H * 0.008))
    out, prev_n = bg.copy(), 0
    for n in list(range(3, N + 1, 11)) + [N]:
        L.draw(out.copy(), n)
        if L.baked < prev_n:
            FAILED.append("baked went backwards")
        prev_n = L.baked
    check("one cache carried the whole flight", L.baked, N)
    # And the same object gives the same answer as a fresh one.
    f1 = bg.copy()
    L.draw(f1, N)
    f2 = bg.copy()
    T._TracerLayers(H, W, pts_i, frames, N,
                    max(3.5, H * 0.008)).draw(f2, N)
    check("...with the same picture as a fresh one",
          int(np.abs(f1.astype(np.int16) - f2.astype(np.int16)).max()), 0)

    print("\n4. the gap rule still breaks the line")
    # A jump of more than two frames is the clipped apex; joining
    # across it drew a flat bar along the top of the screen.
    gf = list(frames)
    for j in range(150, 160):
        gf[j] += 60
    g1 = bg.copy()
    T._TracerLayers(H, W, pts_i, gf, N, max(3.5, H*0.008)).draw(g1, N)
    g2 = bg.copy()
    T._TracerLayers(H, W, pts_i, frames, N, max(3.5, H*0.008)).draw(g2, N)
    check("a gapped line is not the same picture as a joined one",
          int(np.abs(g1.astype(np.int16) - g2.astype(np.int16)).max()) > 20)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
