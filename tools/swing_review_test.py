#!/usr/bin/env python3
"""IMPACT IS NOT THE LOUDEST MOMENT IN THE SWING.

The obvious way to time a swing off a video is to take the biggest
frame-to-frame change as contact. It is wrong, and it is wrong in a
direction that flatters the golfer. The whole-body motion peaks
MID-DOWNSWING, when the club is sweeping across the widest part of the
crop; by contact it has reached the bottom of its arc and covers less
ground. On the clip this module was built against the gap is 0.12s --
1.90s against a true impact of 2.02s -- which is a third of the
downswing. Reported as tempo that turns a 2:1 swing into a 3:1 one,
and 3:1 is the tour number, so the golfer is told their tempo is
perfect when it is not. No error, no warning, just a flattering lie
with a decimal point in it.

So impact comes from the ball-band signal instead, and these tests pin
that down along with the two landmarks either side of it.

    python3 tools/swing_review_test.py
"""
import importlib.util
import pathlib
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
FAILED = []

# Loaded by path: importing backend.app.services pulls the package
# __init__ and its PEP 604 runtime annotations, which need 3.10.
_spec = importlib.util.spec_from_file_location(
    "swing_review", ROOT / "backend/app/services/swing_review.py")
sr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sr)

FPS = 60.0


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}"
          f"  {label}{'  ' + detail if detail else ''}")
    if not ok:
        FAILED.append(label)


def synth(takeaway, top, impact, n=420, tracer_at=None):
    """Two motion profiles shaped like a real swing, at known times.

    whole: quiet at address, rises through the backswing, DIPS at the
    top, peaks mid-downswing, decays through the follow-through.
    low:   the ball band, which peaks at contact.
    """
    whole = np.full(n, 0.15)
    low = np.full(n, 0.10)
    for i in range(n):
        if takeaway <= i < top:                       # backswing
            f = (i - takeaway) / max(1, top - takeaway)
            whole[i] = 0.2 + 1.4 * np.sin(np.pi * f) ** 0.7
        elif top <= i <= impact + 40:                 # down + through
            f = (i - top) / max(1, impact - top)
            whole[i] = 0.3 + 2.1 * np.exp(-((f - 0.65) ** 2) / 0.22)
            low[i] = 0.2 + 2.0 * np.exp(-((f - 1.0) ** 2) / 0.05)
    whole[top] = 0.18                                 # the club stops
    if tracer_at:                                     # overlay, later
        low[tracer_at:tracer_at + 25] = 2.6
        whole[tracer_at:tracer_at + 25] = 0.9
    return whole, low


print(__doc__.strip().splitlines()[0])

print("\n1. it recovers landmarks it was given")
for tk, tp, im in ((63, 102, 121), (90, 160, 182), (40, 70, 88)):
    w, lo = synth(tk, tp, im)
    k = sr._key_frames(w, lo, FPS)
    ok = k is not None
    check(f"found a swing at takeaway={tk} top={tp} impact={im}", ok)
    if ok:
        check("  impact within 2 frames", abs(k["impact"] - im) <= 2,
              f"got {k['impact']}")
        check("  top within 3 frames", abs(k["top"] - tp) <= 3,
              f"got {k['top']}")
        check("  takeaway within 5 frames", abs(k["takeaway"] - tk) <= 5,
              f"got {k['takeaway']}")

print("\n2. impact is NOT just the whole-box peak")
w, lo = synth(63, 102, 121)
k = sr._key_frames(w, lo, FPS)
check("the whole-box peak really is early", int(w.argmax()) < k["impact"] - 3,
      f"peak {int(w.argmax())} vs impact {k['impact']}")
check("impact follows the ball band, not the peak",
      abs(k["impact"] - int(lo.argmax())) <= 2)

print("\n3. the animated tracer does not steal impact")
# The overlay sweeps the same pixels seconds after the ball is gone,
# and on the reference clip it out-peaked contact 2.20 to 2.17.
w, lo = synth(63, 102, 121, tracer_at=340)
k = sr._key_frames(w, lo, FPS)
check("ball band peaks later than contact", int(lo.argmax()) > 300,
      f"argmax {int(lo.argmax())}")
check("impact still lands at contact", k is not None and abs(k["impact"] - 121) <= 2,
      f"got {k and k['impact']}")

print("\n4. tempo is arithmetic on those frames")
t = sr._tempo({"takeaway": 63, "top": 102, "impact": 121}, FPS)
check("backswing 0.65s", t["backswing_sec"] == 0.65, str(t["backswing_sec"]))
check("downswing 0.32s", t["downswing_sec"] == 0.32, str(t["downswing_sec"]))
check("ratio ~2.05:1", abs(t["ratio"] - 2.05) < 0.02, str(t["ratio"]))

print("\n5. it declines rather than inventing a swing")
flat_w, flat_lo = np.full(400, 0.2), np.full(400, 0.1)
check("flat footage returns None", sr._key_frames(flat_w, flat_lo, FPS) is None)
check("too-short footage returns None",
      sr._key_frames(np.zeros(10), np.zeros(10), FPS) is None)

print("\n6. the model's JSON survives however it is wrapped")
body = '{"summary": "a", "good": ["g"], "costing": [], "improve": ["i"]}'
for label, raw in (
    ("bare", body),
    ("fenced", f"```json\n{body}\n```"),
    ("chatty", f"Here you go:\n{body}\nHope that helps."),
):
    got = sr._extract_json(raw)
    check(f"{label} parses", isinstance(got, dict) and got.get("summary") == "a")
check("junk returns None", sr._extract_json("no json here") is None)

print()
if FAILED:
    print(f"FAILED ({len(FAILED)}): " + ", ".join(FAILED))
    sys.exit(1)
print("all good")
