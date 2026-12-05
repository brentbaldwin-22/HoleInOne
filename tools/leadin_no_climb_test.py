#!/usr/bin/env python3
"""The lead-in must fall. It must never climb and turn over.

"What is happening with the descent tracer?" -- on #2076 the comet
entered near the BOTTOM of the green view, flew up to the top of the
frame, hooked over, and only then came down the plotted chain. The
ball appeared to be struck from off the bottom of the picture.

`lead_in` fits a quadratic to the plotted descent and extrapolates it
backwards to fill the gap between the cut and the first plotted
point. The loop stopped only when the extrapolation left the frame --
and a quadratic run backwards far enough TURNS OVER. Past its vertex
it is no longer describing the approach; it is inventing the ascent.

That vertex is not the shot's apex. It is an artefact of fitting a
parabola to twenty frames of a steep fall, and on a steep one it sits
only a few frames back. Measured before the fix, on a descent like
#2076's: 32 lead-in frames entering at y=1047, rising to y=241, then
falling again -- and `capped_by` reported "the frame edge", which was
true and misleading, because it had left through the BOTTOM of the
picture flying upwards.

The plotted points are a DESCENT. The honest lead-in is the part of
the fit that still falls, and nothing beyond it.

    python3 tools/leadin_no_climb_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.green_flight import lead_in  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


def chain(y0, v, a, n=20, f0=577, x0=490, vx=-13.7):
    return [{"frame": f0 + k, "x": x0 + vx * k, "y": y0 + v * k + a * k * k}
            for k in range(n)]


print(__doc__.strip().splitlines()[0])

CASES = {
    # A fall that has only just begun: the fit's vertex is a handful
    # of frames back, which is where this went most wrong.
    "a descent caught early": chain(260, 9.0, 1.05),
    # #2076's shape: already falling fast when the operator picked it up.
    "a descent already moving": chain(260, 15.0, 0.47),
    # A long, shallow one, where there is plenty to extrapolate.
    "a shallow descent": chain(200, 14.0, 0.25),
}

for label, pts in CASES.items():
    print("\n-- %s" % label)
    dbg = {}
    out = lead_in(pts, cut_frame=400, fps=60.0, frame_w=1920, frame_h=1080,
                  debug=dbg)
    ys = [p["y"] for p in out]
    info = dbg.get("lead_in") or {}
    print("     %d frames (%.2fs), capped by %s"
          % (len(out), len(out) / 60.0, info.get("capped_by")))

    # THE WHOLE BUG. Time runs forward through this list, so y must
    # never decrease -- the ball may not climb on its way in.
    climbs = [i for i in range(1, len(ys)) if ys[i] < ys[i - 1]]
    ok_("it never climbs", not climbs,
        "%d upward step(s), first at index %d" % (len(climbs),
                                                  climbs[0] if climbs else -1))

    if out:
        # ...AND IT COMES IN FROM ABOVE. Entering below where the
        # plotted chain starts is the symptom an operator sees: the
        # ball arriving from off the bottom of the picture.
        ok_("it enters above the plotted chain",
            ys[0] <= pts[0]["y"],
            "enters at y=%.0f, chain starts at y=%.0f"
            % (ys[0], pts[0]["y"]))
        # ...and hands over without a jump.
        ok_("and joins it without a step",
            abs(ys[-1] - pts[0]["y"]) <= 40,
            "ends at y=%.0f, chain starts at y=%.0f"
            % (ys[-1], pts[0]["y"]))

print("\n-- the cap says which limit it hit")
# It used to report "the frame edge" for a lead-in that had flown out
# of the BOTTOM of the picture. A reason that is true and misleading
# is worse than none.
dbg = {}
lead_in(CASES["a descent caught early"], cut_frame=400, fps=60.0,
        frame_w=1920, frame_h=1080, debug=dbg)
ok_("a steep fall is capped at the top of the fit",
    dbg["lead_in"]["capped_by"] == "the top of the fitted flight",
    dbg["lead_in"]["capped_by"])

print("\n-- a shallow descent still gets a useful lead-in")
# THE NON-REGRESSION. The point of this function is to fill the gap
# between the cut and the chain; stopping at the vertex must not turn
# it into nothing on an ordinary shot.
out = lead_in(CASES["a shallow descent"], cut_frame=0, fps=60.0,
              frame_w=1920, frame_h=1080)
ok_("it is worth running", len(out) >= 15, "%d frames" % len(out))

print()
if FAIL:
    print("%d FAILED: %s" % (len(FAIL), ", ".join(FAIL)))
    sys.exit(1)
print("all good")
