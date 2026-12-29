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

print("\n7. few frames go to the positions, not an even sweep")
# Five evenly spaced frames across the window land at
# 0.70/1.23/1.77/2.32/2.85 on the reference swing, which misses impact
# at 2.00 -- the single most informative frame there is. A round read
# only gets five frames a swing, so this is the difference between
# seeing contact and not.
K = {"takeaway": 63, "top": 102, "impact": 120}
for n in (2, 3, 4, 5):
    plan = sr._frame_plan(K, FPS, n)
    check(f"n={n} returns {n} frames", len(plan) == n, str(len(plan)))
    check(f"  n={n} is in order", plan == sorted(plan))
    check(f"  n={n} includes impact", K["impact"] in plan)
    if n >= 3:
        check(f"  n={n} includes the top", K["top"] in plan)
check("a large n sweeps evenly instead",
      len(set(np.diff(sr._frame_plan(K, FPS, 12)))) <= 2)

print("\n8. tempo across a round reports the spread, not just the mean")
# A golfer repeating 2.1 every hole and one swinging 1.5 to 3.1 have
# the same average and completely different problems. The mean alone
# hides that, so the spread is carried separately.
steady = sr._spread([2.3, 2.3, 2.3, 2.3])
wild = sr._spread([1.5, 2.1, 2.7, 2.9])
check("these two rounds have the SAME mean",
      steady["mean"] == wild["mean"] == 2.3,
      f"{steady['mean']} vs {wild['mean']}")
check("only the spread tells them apart",
      steady["spread"] == 0.0 and wild["spread"] == 1.4,
      f"{steady['spread']} vs {wild['spread']}")
check("n counts the swings", wild["n"] == 4)
check("missing ratios are dropped, not counted as zero",
      sr._spread([2.0, None, 3.0]) == {"mean": 2.5, "low": 2.0, "high": 3.0,
                                       "spread": 1.0, "n": 2},
      str(sr._spread([2.0, None, 3.0])))
check("no ratios at all returns empty", sr._spread([None, None]) == {})

print("\n9. a round survives one unreadable clip")
check("analyse_round with no swings refuses",
      sr.analyse_round([]).get("ok") is False)

print("\n10. the tool schema is the contract _shaped reads")
# These two drifted apart once already, as a prompt asking for JSON
# and a reader expecting keys. Now the schema is enforced by the API,
# so a rename here must fail loudly rather than come back at a golfer
# as "we couldn't read your swing".
schema = sr._TOOL["input_schema"]
check("tool is named for the forced tool_choice",
      sr._TOOL["name"] == "swing_review")
check("every key _shaped reads is required by the schema",
      set(schema["required"]) == {"summary", "good", "costing", "improve"},
      str(sorted(schema["required"])))
check("required keys are all declared as properties",
      set(schema["required"]) <= set(schema["properties"]))
check("summary is a string, the three lists are arrays",
      schema["properties"]["summary"]["type"] == "string"
      and all(schema["properties"][k]["type"] == "array"
              for k in ("good", "costing", "improve")))
# _shaped must survive a reply that the schema permits but is thin.
thin = sr._shaped({"summary": "x", "good": [], "costing": [], "improve": []})
check("_shaped accepts a sparse but valid reply", thin["ok"] is True)
check("_shaped coerces missing lists rather than raising",
      sr._shaped({"summary": "x"})["good"] == [])
check("_shaped records which model wrote it", thin["model"] == sr.MODEL)

print("\n11. the stillness at the top no longer ends the takeaway search")
# Clip 2163 in production: top value 0.76 against a threshold of
# 0.94. The backward search began at top-1, hit a frame already below
# the threshold -- because the club is nearly stopped EITHER side of
# the top, which is the very thing that identifies it -- and reported
# a one-frame backswing. The sibling clip that worked only worked
# because its top happened to land above its threshold.
w, l = synth(takeaway=70, top=150, impact=190)
w[147:154] = 0.16          # a real pause at the top is several frames
keys = sr._key_frames(w, l, FPS)
check("a swing with a wide pause at the top is still found", keys is not None)
if keys:
    check("the backswing is not one frame long",
          keys["top"] - keys["takeaway"] >= int(FPS * 0.15),
          f"{keys['top'] - keys['takeaway']} frames")
    check("takeaway lands near the real one (70)",
          abs(keys["takeaway"] - 70) <= 8, f"got {keys['takeaway']}")

print("\n12. the golfer box ignores the ball flight")
# These are produced clips with the tracer composited in, so the
# brightest moving thing in a tee segment is a line sweeping the sky,
# not the player. On clip 2160 it won and the box came out at y=0.
acc = np.zeros((180, 320), dtype=float)
acc[18:40, 250:300] = 9.0        # tracer across the sky, very bright
acc[105:130, 150:190] = 3.0      # the golfer, dimmer, on the ground
check("a plain argmax picks the sky -- this is the bug",
      np.unravel_index(int(acc.argmax()), acc.shape)[0] < 40)
row, col = sr._ground_peak(acc)
check("_ground_peak stays out of the sky band",
      row >= int(180 * sr._SKY_BAND), f"row {row}")
check("_ground_peak lands on the golfer",
      105 <= row < 130 and 150 <= col < 190, f"({row}, {col})")
check("the caller's array is left alone", acc[18, 250] == 9.0)

print("\n13. a returning golfer is given last time, not told to improvise")
# A swing does not change much between rounds, so an honest second
# analysis WILL find the same fault. Variety has to come from
# comparison -- what moved since last time -- not from inventing a
# new finding, which is how a coaching product starts lying.
hist = sr._history_lines([
    {"when": "2026-11-02", "course": "RiverTowne",
     "tempo": {"mean": 2.1, "spread": 1.1, "low": 1.5, "high": 2.6, "n": 4},
     "improve": ["Smooth the transition.", "Hold the finish.", "c", "d"]},
    {"when": "2026-10-05", "course": "RiverTowne", "tempo": {}, "improve": []},
])
blob = "\n".join(hist)
check("the measured numbers are carried over", "2.1:1" in blob and "spread 1.1" in blob)
check("so is what they were told to work on", "Smooth the transition." in blob)
check("at most three of those per round", blob.count("you told them:") == 3)
check("a round with no tempo still lists", "tempo not measured" in blob)
check("prose from last time is NOT handed back",
      "summary" not in blob.lower())
check("no history produces no lines", sr._history_lines([]) == []
      and sr._history_lines(None) == [])
# A returning golfer gets extra instructions; a first-timer must not.
check("the returning-golfer prompt forbids inventing progress",
      "NEVER INVENT A CHANGE" in sr._RETURNING)
check("and forbids repeating the same drills",
      "SAME DRILLS" in sr._RETURNING.upper())

print()
if FAILED:
    print(f"FAILED ({len(FAILED)}): " + ", ".join(FAILED))
    sys.exit(1)
print("all good")
