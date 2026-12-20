#!/usr/bin/env python3
"""The clip has to stay up until the ball stops rolling.

#2164, swing 1002. Measured off the stills the owner sent: the ball
lands on the front of the green at 5-6s, the picture FREEZES at 7s,
and the ball keeps rolling for about four more seconds -- it would
come to rest around 12. Six of that shot's twelve seconds were the
part nobody got to see.

Two separate things were wrong, and they looked like one thing.

THE FREEZE WAS THE DISTANCE PANEL. `intro_overlay` appends
`DIST_TAIL_SEC` of held frame so the yardage can be read, and the
owner's reading of the clip -- "the video freezes at 7 seconds (when
the distance to the pin graphic comes down)" -- is exactly right: the
panel and the freeze are the same object. The panel is off for now, so
the freeze goes with it.

THE CUT WAS THE TAIL. A DESCENT CHAIN IS PLOTTED TO TOUCHDOWN, NOT TO
REST, and the green half ran `D3_LANDING_HOLD_SEC + D3_GREEN_TAIL_SEC`
= 1.4s past the last plotted dot. That is enough for a ball that lands
and holds and nothing like enough for one that lands and releases.
Nothing in the produce knows which it was, because every measurement
anybody plots stops before the rollout starts -- so the tail is now
blunt and generous instead of tight and wrong.

And the third thing, which nobody had asked yet: a longer tail is a
request to the GREEN RIG for footage. If the rig stopped first, no
produce-side number conjures those seconds back, and until now the
clip just came out short with ffmpeg exiting zero. That is this
project's own worst failure shape -- a failure that reads like a
result -- so the shortfall is named and attributed.

    python3 tools/rollout_tail_test.py
"""
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402
import app.services.intro_overlay as IO  # noqa: E402

ADMIN = ROOT / "backend" / "app" / "routers" / "admin.py"

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


# ── THE REAL DECISION BLOCK, NOT A RESTATEMENT OF IT ──────────────
#
# The green length is decided inside `_d3_produce`, a function far too
# large and far too stateful to call from a test, and a test that
# re-implements the arithmetic beside it proves only that I can add
# the same numbers twice. So the block is lifted out of the source and
# run. If somebody edits it, this test runs the edit.
def _decision_source():
    lines = ADMIN.read_text().splitlines()
    start = end = None
    for n, L in enumerate(lines):
        if start is None and L.strip() == "_green_sec = D3_GREEN_SEC":
            start = n
        elif start is not None and L.strip() == "_green_sec = D3_MAX_GREEN_SEC":
            end = n
            break
    if start is None or end is None:
        return None
    return textwrap.dedent("\n".join(lines[start:end + 1]))


SRC = _decision_source()
ok_("the green-length block is still findable in admin.py", SRC is not None,
    "anchors moved; this test is no longer testing anything")
if SRC is None:
    sys.exit(1)

LOGGED = []


class _Log:
    def info(self, msg, *a):
        LOGGED.append(("info", msg % a if a else msg))

    def warning(self, msg, *a):
        LOGGED.append(("warning", msg % a if a else msg))


def decide(comet_end=None, g_start=0.0, end_green_sec=None,
           green_dur=600.0, comet_start=None, slot=1002):
    """Run the real block over one swing's numbers.

    `green_dur` is how long the green recording actually is; the
    default is longer than anything asked for, so the footage-shortfall
    rule stays out of the way unless a case is about it.
    """
    del LOGGED[:]
    ns = {
        "D3_GREEN_SEC": A.D3_GREEN_SEC,
        "D3_MIN_GREEN_SEC": A.D3_MIN_GREEN_SEC,
        "D3_MAX_GREEN_SEC": A.D3_MAX_GREEN_SEC,
        "D3_LANDING_HOLD_SEC": A.D3_LANDING_HOLD_SEC,
        "D3_GREEN_TAIL_SEC": A.D3_GREEN_TAIL_SEC,
        "D3_COMET_MIN_TAIL_SEC": A.D3_COMET_MIN_TAIL_SEC,
        "end_green_sec": end_green_sec,
        "green_path": Path("g.mp4"),
        "_g_start": float(g_start),
        "_comet_span": (None if comet_end is None
                        else (comet_start if comet_start is not None
                              else comet_end - 0.2, comet_end)),
        "i": slot,
        "_slot": slot,
        "log": _Log(),
        "out": {},
        "probe_video_info": lambda *_a, **_k: {"duration": green_dur},
    }
    exec(SRC, ns)
    return ns["_green_sec"], ns["out"], list(LOGGED)


# ── #2164 ITSELF ──────────────────────────────────────────────────
#
# The green cut in at 1.4s of the produced clip and the last plotted
# dot was at 5.5s, which is what makes the old arithmetic come out at
# the 6.9s the owner measured: 5.5 + 0.4 + 1.0.
G0, TOUCH = 1.4, 5.5
ROLLS_UNTIL = 12.0

_sec, _out, _log = decide(comet_end=TOUCH, g_start=G0)
_live_end = G0 + _sec
ok_("#2164 no longer ends a beat after touchdown",
    _live_end > TOUCH + 2.0,
    "live picture still ends at %.2fs, touchdown %.2fs" % (_live_end, TOUCH))
ok_("#2164 covers the whole rollout",
    _live_end >= ROLLS_UNTIL,
    "ends %.2fs, ball still moving until %.2fs" % (_live_end, ROLLS_UNTIL))
ok_("#2164 holds a beat after the ball stops",
    _live_end >= ROLLS_UNTIL + 0.5,
    "ends %.2fs, only %.2fs after rest" % (_live_end, _live_end - ROLLS_UNTIL))
ok_("#2164 is not left absurdly long either",
    _live_end <= ROLLS_UNTIL + 4.0,
    "ends %.2fs for a ball at rest by %.2fs" % (_live_end, ROLLS_UNTIL))
ok_("the old 1.4s-past-touchdown length is gone",
    abs(_sec - ((TOUCH + 0.4 + 1.0) - G0)) > 1.0,
    "still %.2fs" % _sec)
ok_("the lengthening is logged with the tail it used",
    any("rollout buffer" in m for _k, m in _log),
    "log was %r" % (_log,))

# ── THE OPERATOR STILL DECIDES ────────────────────────────────────
#
# This is the half that makes the generous default safe. An end frame
# set PAST touchdown is somebody who watched the clip; the buffer must
# not overrule it, or the control on the screen does nothing.
_sec_op, _, _log_op = decide(comet_end=TOUCH, g_start=G0, end_green_sec=8.0)
ok_("an end frame past touchdown is honoured exactly",
    abs((G0 + _sec_op) - 8.0) < 0.01,
    "asked to end at 8.00s, ends at %.2fs" % (G0 + _sec_op))
ok_("...and is not quietly lengthened by the buffer",
    not any("rollout buffer" in m for _k, m in _log_op),
    "log was %r" % (_log_op,))
ok_("an end frame right on touchdown still keeps the descent whole",
    (G0 + decide(comet_end=TOUCH, g_start=G0,
                 end_green_sec=TOUCH + A.D3_LANDING_HOLD_SEC)[0])
    >= TOUCH + A.D3_LANDING_HOLD_SEC - 0.01)

# An end frame set BEFORE the ball lands is not a judgement about the
# rollout -- it is an older answer, from before the descent was
# plotted -- so it gets the full buffer like anyone who set nothing.
_sec_early, _, _log_early = decide(comet_end=TOUCH, g_start=G0,
                                   end_green_sec=3.0)
ok_("an end frame before touchdown does not hide the landing",
    G0 + _sec_early > TOUCH,
    "ends %.2fs, ball lands %.2fs" % (G0 + _sec_early, TOUCH))
ok_("an end frame before touchdown gets the full rollout buffer",
    abs(_sec_early - _sec) < 0.01,
    "%.2fs vs the no-end-frame %.2fs" % (_sec_early, _sec))
ok_("...and says which tail it used and why",
    any("rollout buffer" in m for _k, m in _log_early))

# ── #2177: THE WIZARD'S OWN END FRAME ─────────────────────────────
#
# The path the #2164 fix missed, and missed BECAUSE of the fix. The
# wizard is the only caller that passes `end_green_sec`, and what it
# passes is derived, not chosen: landing + LANDING_TAIL_SEC. The
# rollout rule steps aside for an end frame, so a default in an
# operator's clothes vetoed the buffer on every wizard produce, and
# #2177 swing 1001 came out ending less than a second after the ball
# landed -- the exact symptom #2164 was about.
_LAND = TOUCH          # a marked landing frame sits at touchdown
_wiz = G0 + decide(comet_end=TOUCH, g_start=G0,
                   end_green_sec=_LAND + A.LANDING_TAIL_SEC)[0]
ok_("#2177 does not end a beat after the ball lands",
    _wiz > _LAND + 2.0,
    "ends %.2fs for a landing at %.2fs" % (_wiz, _LAND))
ok_("#2177 covers the rollout", _wiz >= ROLLS_UNTIL,
    "ends %.2fs, ball still moving until %.2fs" % (_wiz, ROLLS_UNTIL))
# THEY AGREE TO WITHIN THE LANDING HOLD, and that gap is real rather
# than sloppy: the no-end-frame path measures its tail from
# touchdown, which is the comet's last frame plus D3_LANDING_HOLD_SEC,
# while the wizard measures from the landing frame itself. Marking a
# landing therefore shortens the clip by the hold -- 0.4s, invisible
# on screen, but pinned here so it stays that size instead of
# quietly becoming the next version of this bug.
ok_("the wizard's end frame and the no-end-frame default agree",
    abs(_wiz - _live_end) <= A.D3_LANDING_HOLD_SEC + 0.01,
    "wizard %.2fs vs default %.2fs -- a derived default must not "
    "produce a materially different clip from no default at all"
    % (_wiz, _live_end))

# THE TWO CONSTANTS ARE ONE QUESTION. Kept as a definition, not a
# copied value: two numbers answering "how long after the ball lands"
# drift apart silently, and only a clip shows the difference.
ok_("the wizard's tail IS the rollout buffer",
    A.LANDING_TAIL_SEC == A.D3_GREEN_TAIL_SEC,
    "%.1f vs %.1f" % (A.LANDING_TAIL_SEC, A.D3_GREEN_TAIL_SEC))
_asrc = ADMIN.read_text()
ok_("...by definition, so it cannot drift",
    "LANDING_TAIL_SEC = D3_GREEN_TAIL_SEC" in _asrc,
    "a copied literal would drift the next time one is retuned")
# ONE CALLER, AND A SIGNATURE DEFAULT. If a second ever appears, the
# comet rule's deference to an end frame stops being safe to reason
# about from here, and this is the line that will say so.
ok_("the wizard is still the only caller passing an end frame",
    _asrc.count("end_green_sec=_end_sec") == 1
    and _asrc.count("end_green_sec=") == 2,
    "found %d uses of end_green_sec= (want 2: the wizard and the "
    "signature default)" % _asrc.count("end_green_sec="))

# ── NO DESCENT PLOTTED: NOTHING CHANGES ───────────────────────────
#
# The tail is a rule ABOUT the comet. A swing with no chain plotted
# has no touchdown to measure from, so it must come out exactly as it
# did before any of this.
ok_("a swing with no descent keeps the plain default",
    abs(decide(comet_end=None)[0] - A.D3_GREEN_SEC) < 0.01,
    "got %.2fs, want %.2fs" % (decide(comet_end=None)[0], A.D3_GREEN_SEC))
ok_("a swing with no descent still obeys its end frame",
    abs(decide(comet_end=None, g_start=2.0, end_green_sec=7.0)[0] - 5.0)
    < 0.01)
ok_("the end-frame floor still holds with no descent",
    abs(decide(comet_end=None, g_start=2.0, end_green_sec=2.2)[0]
        - A.D3_MIN_GREEN_SEC) < 0.01)

# ── THE CAP MOVED UP WITH THE TAIL ────────────────────────────────
#
# Every other rule lengthens, so a longer tail walks straight into the
# cap. If the cap had stayed at 12 it would have become the thing that
# cuts the rollout off -- the same bug with a different owner.
ok_("the cap clears a plotted descent plus the full tail",
    A.D3_LANDING_HOLD_SEC + A.D3_GREEN_TAIL_SEC + 4.0 <= A.D3_MAX_GREEN_SEC,
    "cap %.1fs vs tail %.1fs" % (A.D3_MAX_GREEN_SEC, A.D3_GREEN_TAIL_SEC))
ok_("a late touchdown is not clipped by the cap",
    abs(decide(comet_end=6.0, g_start=0.5)[0]
        - ((6.0 + A.D3_LANDING_HOLD_SEC + A.D3_GREEN_TAIL_SEC) - 0.5)) < 0.01)
_sec_cap, _, _log_cap = decide(comet_end=40.0, g_start=0.0)
ok_("the cap still catches a nonsense frame number",
    abs(_sec_cap - A.D3_MAX_GREEN_SEC) < 0.01,
    "got %.2fs" % _sec_cap)
ok_("...and still warns when it does",
    any(k == "warning" and "capped" in m for k, m in _log_cap))

# ── AND IS THE FOOTAGE ACTUALLY THERE? ────────────────────────────
#
# The new rule. Asking for seven seconds past touchdown asks the green
# rig for them; it has to be told when the rig did not have them,
# because the fix for that is on the Pi and not here.
# DERIVED, NOT HARD-CODED. A green file two seconds shorter than
# whatever this swing asks for -- so this case keeps testing the clamp
# if the tail is ever retuned, instead of quietly becoming a swing
# whose footage happens to fit.
_SHORT_BY = 2.0
_GREEN_HAVE = G0 + _sec - _SHORT_BY
_sec_sh, _out_sh, _log_sh = decide(comet_end=TOUCH, g_start=G0,
                                   green_dur=_GREEN_HAVE)
ok_("the green half never runs past the end of the recording",
    abs(_sec_sh - (_GREEN_HAVE - G0)) < 0.01,
    "asked %.2fs of a file holding %.2fs" % (_sec_sh, _GREEN_HAVE - G0))
ok_("a shortfall is warned about, not absorbed",
    any(k == "warning" and "short" in m for k, m in _log_sh),
    "log was %r" % (_log_sh,))
ok_("the warning blames the rig, not the produce",
    any("green rig stopping too early" in m for _k, m in _log_sh))
ok_("the shortfall is reported to the caller too",
    len(_out_sh.get("green_short") or []) == 1,
    "out was %r" % (_out_sh,))
_gs = (_out_sh.get("green_short") or [{}])[0]
ok_("...with the swing and both lengths on it",
    _gs.get("swing") == 1002
    and abs(float(_gs.get("wanted_sec", 0)) - _sec) < 0.01
    and abs(float(_gs.get("available_sec", 0)) - (_GREEN_HAVE - G0)) < 0.01,
    "got %r, wanted %.2fs of %.2fs" % (_gs, _sec, _GREEN_HAVE - G0))
ok_("footage that IS there is left alone",
    not (decide(comet_end=TOUCH, g_start=G0, green_dur=600.0)[1]
         .get("green_short")))
ok_("an unprobeable green file is not treated as a zero-length one",
    abs(decide(comet_end=TOUCH, g_start=G0, green_dur=0.0)[0] - _sec) < 0.01,
    "a failed probe must not shorten the clip")

# ── THE PANEL, AND THEREFORE THE FREEZE ───────────────────────────
#
# THE PANEL IS BACK ON, and this section no longer pins that it is
# off: the owner asked for it again on 20 Dec. What it pins instead is
# the thing that made the panel worth switching off, because that is
# the part that must not return with it.
#
# The freeze was never the panel. It was `DIST_TAIL_SEC`: 2.5s of the
# last frame CLONED on unconditionally so the number could be read,
# which on #2164 replaced the back half of a rollout with a photograph
# of it. The hold is now the SHORTFALL after the live footage has been
# counted, so a shot with footage after the ball rests holds nothing
# at all -- see tools/distance_plate_test.py, which drives that
# arithmetic over #2164's own numbers.
#
# WHAT STAYS TRUE EITHER WAY is everything below: the switch sits in
# front of all three stamping branches, and the yardage is measured,
# stored and reported whatever the switch says.
ok_("the panel is drawn again", A.D3_DISTANCE_PLATE is True)
ok_("...and the hold it needs cannot exceed the fixed one it replaced",
    IO.DIST_MIN_ONSCREEN_SEC <= IO.DIST_TAIL_SEC,
    "%.2f > %.2f" % (IO.DIST_MIN_ONSCREEN_SEC, IO.DIST_TAIL_SEC))
ok_("...and the hold is worked out per clip, not fixed",
    "DIST_MIN_ONSCREEN_SEC - (_dur - _start_t)"
    in (ROOT / "backend/app/services/intro_overlay.py").read_text())

_src_fn = ADMIN.read_text()
_fn_at = _src_fn.index("def _apply_distance_plate(")
_fn = _src_fn[_fn_at:_src_fn.index("\ndef ", _fn_at + 10)]
ok_("the switch is in front of every stamping branch",
    _fn.index("if not D3_DISTANCE_PLATE") < min(
        _fn.index(s) for s in ("_stamp(\n", "if _text_h and _stamp(")
        if s in _fn),
    "a branch can still stamp past the switch")
ok_("the switch is read, not hard-coded off",
    "if not D3_DISTANCE_PLATE" in _fn)

# THE MEASUREMENT IS NOT THE GRAPHIC. Turning the panel off must not
# stop the yardage being measured, stored or reported -- that is a
# different feature, and losing it silently is how a database quietly
# stops being able to answer a question.
ok_("the number is written to the clip whatever the switch says",
    _fn.count("clip.distance_from_pin_feet = int(round(") == 3,
    "expected all three branches to still record it")
ok_("the number is reported whatever the switch says",
    _fn.count('rep.setdefault("distances"') == 3)
ok_("the gated stamp returns True so the branches keep recording",
    "def _stamp(_path, _text, rest_at_sec=None):\n            return True"
    in _fn,
    "a False here would abandon the measurement as 'would not render'")
ok_("the gate does not fill the caller's collector",
    "_plate[" not in _fn.split("if not D3_DISTANCE_PLATE")[1].split(
        "try:")[0],
    "a gated stamp that still collects text would keep the panel")

# ── NO PANEL MEANS NO HELD FRAME ──────────────────────────────────
#
# This is the link the owner spotted from the outside: "the video
# freezes at 7 seconds (when the distance to the pin graphic comes
# down)". The freeze IS the panel's reading time. It is appended only
# where the panel image exists, so dropping the panel drops it.
_ov = Path(ROOT / "backend" / "app" / "services" / "intro_overlay.py")
_ov_src = _ov.read_text()
_pf_at = _ov_src.index("def plan_overlays(")
_pf_nx = _ov_src.find("\ndef ", _pf_at + 10)
_pf = _ov_src[_pf_at:(_pf_nx if _pf_nx > 0 else len(_ov_src))]
_tail_at = _pf.index('out["tail_sec"] = ')
_gate_at = _pf.index("if plate_text:")
ok_("the held frame is inside the panel's own branch",
    _gate_at < _tail_at and "if _img is not None:" in _pf[_gate_at:_tail_at],
    "a tail outside the branch would freeze every clip panel or not")
ok_("the one-pass is handed no plate text, so it plans no tail",
    "plate_text=_plate.get(\"text\")" in _src_fn
    and "_plate = {}" in _src_fn,
    "the collector must stay empty for this to hold")
ok_("DIST_TAIL_SEC is still what the freeze was",
    IO.DIST_TAIL_SEC > 0,
    "the 2.5s the owner measured as a freeze")

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
