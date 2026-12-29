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
     "improve": ["Smooth the transition.", "Hold the finish.", "c", "d"],
     "costing": ["Tempo swung about.", "Rushed from the top.", "third"]},
    {"when": "2026-10-05", "course": "RiverTowne", "tempo": {}, "improve": []},
])
blob = "\n".join(hist)
check("the measured numbers are carried over", "2.1:1" in blob and "spread 1.1" in blob)
check("so is what they were told to work on", "Smooth the transition." in blob)
check("at most three of those per round", blob.count("you told them:") == 3)
check("the faults it already named are carried too, not just the drills",
      "you called out:" in blob)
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
check("and forbids opening on the same measurement twice running",
      "SAME MEASUREMENT TWO ROUNDS RUNNING" in sr._RETURNING)
check("at most two named faults carried per round",
      blob.count("you called out:") == 2)

print("\n14. tempo is no longer the only measured thing")
# Tempo dominated every analysis because it was the only figure with
# a number on it. These two come off the signal already computed, so
# they cost nothing and cannot contradict the tempo taken from it.
w, l = synth(takeaway=70, top=150, impact=190, n=520)
keys = {"takeaway": 70, "top": 150, "impact": 190}
fin = sr._finish_hold(w, keys, FPS)
check("a held finish is measured", bool(fin) and fin.get("settle_sec") is not None,
      str(fin))
check("settling is reported after contact, not before",
      fin.get("settle_sec", -1) >= 0)
# Motion that never dies down is someone falling out of the shot.
busy = w.copy(); busy[190:] = 2.0
nofin = sr._finish_hold(busy, keys, FPS)
check("a finish that never settles says so",
      nofin.get("settle_sec") is None and nofin.get("held_sec") == 0.0,
      str(nofin))
# THE CLIP ENDING IS NOT THE GOLFER MOVING.
short = sr._finish_hold(w[:230], keys, FPS)
check("too little footage after impact returns nothing at all", short == {},
      str(short))
held_to_end = sr._finish_hold(w[:int(190 + FPS * 1.4)], keys, FPS)
check("a finish cut off by the clip is flagged, not reported short",
      held_to_end.get("cut_short") is True, str(held_to_end))

print("\n15. swing-to-swing likeness is a different question from tempo")
sh = lambda p, k: sr._swing_shape(p, k, FPS)
k1 = {"takeaway": 70, "top": 150, "impact": 190}      # 80 back, 40 down
same_a, _ = synth(takeaway=70, top=150, impact=190)
same_b, _ = synth(takeaway=70, top=150, impact=190)
twin = sr._repeatability([sh(same_a, k1), sh(same_b, k1)])
check("two identical swings score ~1.0", twin.get("mean", 0) > 0.98, str(twin))
# The same swing starting later is still the same swing. Resampling
# is meant to normalise that away -- an earlier version of this test
# shifted the start, called it a different shape and proved nothing.
k_late = {"takeaway": 20, "top": 100, "impact": 140}
late, _ = synth(takeaway=20, top=100, impact=140)
shifted = sr._repeatability([sh(same_a, k1), sh(late, k_late)])
check("the same swing made later still scores ~1.0",
      shifted.get("mean", 0) > 0.98, str(shifted))
# A genuinely different shape: the top sits in a different place
# within the swing, so the motion curve differs.
k_even = {"takeaway": 70, "top": 130, "impact": 190}  # 60 back, 60 down
even, _ = synth(takeaway=70, top=130, impact=190)
mixed = sr._repeatability([sh(same_a, k1), sh(even, k_even)])
check("a differently shaped swing scores lower",
      mixed.get("mean", 1) < 0.9, str(mixed))
check("one swing alone cannot be compared with itself",
      sr._repeatability([sh(same_a, k1)]) == {})
check("unreadable swings are dropped, not scored as zero",
      sr._repeatability([sh(same_a, k1), None, sh(same_b, k1)]).get("n") == 2)

print("\n16. the prompt no longer leans on tempo")
check("the round prompt says not to default to tempo",
      "DO NOT DEFAULT TO TEMPO" in sr._ROUND_SYSTEM)
check("it knows what a low likeness score means",
      "likeness" in sr._ROUND_SYSTEM and "0.6" in sr._ROUND_SYSTEM)
for name, prompt in (("round", sr._ROUND_SYSTEM), ("single", sr._SYSTEM)):
    check(f"the {name} prompt offers more than a handful of topics",
          prompt.count(",") > 20 and "early extension" in prompt)
    check(f"the {name} prompt still forbids what the camera cannot see",
          "club path" in prompt and "smash factor" in prompt)

print()
if FAILED:
    print(f"FAILED ({len(FAILED)}): " + ", ".join(FAILED))
    sys.exit(1)
print("all good")
