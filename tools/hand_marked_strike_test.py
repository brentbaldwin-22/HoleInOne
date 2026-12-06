#!/usr/bin/env python3
"""A strike marked by hand is cut at the frame that was marked.

`audio_lag_sec` is how far a MICROPHONE's peak trails the strike: the
sound crosses the air to the mic, and the mic, the encoder and the
ring buffer each add their own delay, so a peak heard at 73.42s is a
ball hit a second earlier. Subtracting it from a heard peak corrects
a measurement error that really happened.

Nothing travelled on a hand cut. The operator stopped the video on
the frame the ball is struck and pressed a button about THAT frame.
The endpoint recorded the hole's lag all the same, `_cut_frames`
dutifully subtracted it, and "Produce Clip" hands the wizard
`impact_frame` -- so a mark on f4405 opened the wizard on f4345, a
full second and sixty frames before the swing, with the card saying
so in the same breath: "less 1.00s lag (60f) -> strike f4345".

So the hand cut records no lag, and the audio cut still records the
hole's. Both halves are checked: a lag that stopped being applied to
the microphone's peaks would be a far worse bug than the one being
fixed, and it would not show up on the screen this came from.

    python3 tools/hand_marked_strike_test.py
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "backend/app/routers/production_flow.py"
ROOM = (ROOT / "frontend/src/components/CutRoom.jsx").read_text()
PAGE = (ROOT / "frontend/src/pages/AdminProductionFlow.jsx").read_text()

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])

# ── THE ARITHMETIC, RUN ─────────────────────────────────────────────
#
# Not asserted about: `_cut_frames` is imported and asked. A test that
# only reads the source for `_lag = 0.0` would pass on a file where
# the subtraction had moved somewhere else.
sys.path.insert(0, str(ROOT / "backend"))
from app.routers.production_flow import _cut_frames  # noqa: E402


class _Cut:
    """What `record_cut` wrote, in the shape `_cut_frames` reads."""

    def __init__(self, lag):
        self.fps = 60.0
        self.peak_time_sec = 73.42        # the frame the operator marked
        self.lag_sec = lag
        self.start_sec = 69.42
        self.end_sec = 81.42


_hand = _cut_frames(_Cut(0.0))
_heard = _cut_frames(_Cut(1.0))

ok_("the marked frame is f4405", _hand["peak_frame"] == 4405,
    "f%s" % _hand["peak_frame"])
ok_("and the strike is that same frame",
    _hand["impact_frame"] == _hand["peak_frame"],
    "marked f%s, strike f%s" % (_hand["peak_frame"], _hand["impact_frame"]))
ok_("with no frames subtracted", _hand["lag_frames"] == 0,
    "%s frames" % _hand["lag_frames"])
# THE SAME HELPER STILL CORRECTS A HEARD PEAK. This is what the bug
# looked like, kept as a fixture so that the fix cannot be mistaken
# for "the lag stopped working".
ok_("a heard peak is still corrected by the hole's lag",
    _heard["impact_frame"] == 4345,
    "f%s" % _heard["impact_frame"])
ok_("...which is the 60 frames this used to lose",
    _hand["impact_frame"] - _heard["impact_frame"] == 60,
    "%s" % (_hand["impact_frame"] - _heard["impact_frame"]))

# ── AND THE ENDPOINT RECORDS NONE ───────────────────────────────────
#
# Scoped to the function with the AST rather than grepped over the
# file: `flow_run` reads the lag three lines from here and a
# whole-file search for `_audio_lag_sec` finds it whichever function
# it is in.
_tree = ast.parse(FLOW.read_text())
_fns = {n.name: n for n in ast.walk(_tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
ok_("flow_manual_cut is still a function here", "flow_manual_cut" in _fns)

if "flow_manual_cut" in _fns:
    _man = _fns["flow_manual_cut"]
    _names = {n.id for n in ast.walk(_man) if isinstance(n, ast.Name)}
    _attrs = {n.attr for n in ast.walk(_man) if isinstance(n, ast.Attribute)}
    ok_("the hand cut never asks for the hole's audio lag",
        "_audio_lag_sec" not in _names and "_audio_lag_sec" not in _attrs)
    # `_lag` is still passed to `record_cut` -- the column is written,
    # and written as zero -- so the row says it had none rather than
    # leaving the field null and ambiguous.
    #
    # IN THE FUNCTION'S OWN BODY, not inside a `try`. The code this
    # replaces ALSO said `_lag = 0.0`, in the handler under
    # `_audio_lag_sec` -- "zero if the lookup fails". Counting the
    # assignment anywhere in the function passed on both versions and
    # measured nothing; where it sits is the whole difference.
    def _zeros(body):
        return [n for n in body
                if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "_lag"
                        for t in n.targets)
                and isinstance(n.value, ast.Constant)
                and n.value.value == 0.0]

    _top = _zeros(_man.body)
    _all = _zeros(list(ast.walk(_man)))
    ok_("and sets its lag to zero unconditionally",
        len(_top) == 1 and len(_all) == 1,
        "%d at the top level of %d in all" % (len(_top), len(_all)))
    _kw = []
    for n in ast.walk(_man):
        if (isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "record_cut"):
            _kw = [k.arg for k in n.keywords]
    ok_("the cut still records a lag column", "lag_sec" in _kw,
        "record_cut keywords: %s" % (_kw or "no record_cut call found"))

if "flow_run" in _fns:
    _run = _fns["flow_run"]
    _rn = {n.id for n in ast.walk(_run) if isinstance(n, ast.Name)}
    ok_("the listener's cuts still resolve the hole's lag",
        "_audio_lag_sec" in _rn)
else:
    ok_("flow_run is still a function here", False)

# ── THE DIALOG ──────────────────────────────────────────────────────
#
# The cutting room's one job is a video of a tee box thirty yards
# away, and the operator is looking for a single frame in it. It was
# 1280px wide with the player capped at half the window height, under
# four lines of standing instructions.
# The sentence may still exist as the button's tooltip -- a shortcut
# belongs on the control it works -- but not as body text under it.
# So where it appears is the check, not whether.
_sent = "Stop on the frame the ball is struck and press "
ok_("the instruction sentence is a tooltip, not a paragraph",
    ROOM.count(_sent) == 1 and "title={" in ROOM[
        max(0, ROOM.index(_sent) - 200):ROOM.index(_sent)],
    "%d occurrence(s), not inside a title attribute"
    % ROOM.count(_sent) if _sent in ROOM else "the sentence is gone "
    "entirely -- the keyboard shortcut is now written nowhere")
ok_("...and nothing prints how much of the recording is left",
    "left to watch</>" not in ROOM and "const left =" not in ROOM)
ok_("the player is no longer capped at half the window",
    'maxHeight: "52vh"' not in ROOM)
ok_("the room is wider than it was", "maxWidth: 1280" not in PAGE)
# THE PER-FRAME RENDER WENT WITH THE SENTENCE. `now` existed to keep
# the sentence's seconds current and was set four times a second.
ok_("and the playhead is no longer state", "setNow" not in ROOM)
ok_("the duration still is, because the press needs it",
    "setDur" in ROOM)
# A HAND-MARKED CUT DOES NOT READ AS A MIC PEAK WITH AN UNSET LAG.
ok_("the card says a hand-marked strike was marked",
    'k.detector === "manual"' in PAGE and "marked by hand, so the" in PAGE)

# COUNTED, NOT TYPED. A literal here was 14 against 17 checks within
# an hour of being written, which is the exact failure this whole file
# is about: a number that reads as measured and is not.
print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
