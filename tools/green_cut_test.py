#!/usr/bin/env python3
"""The cut to the green comes before the ball does.

THE OPERATOR, on a produced clip: "we stick with the tee view way too
long. we go to green view when the ball hits the green. we should cut
to it a little before we pick up the descent chain/comet."

The rule was "the landing wins when there is one", on the argument
that the comet's first frame is merely where the ball became VISIBLE
and cutting there costs the tee tracer its descent. That is true, and
it buys the wrong thing: the cut then lands at the touchdown, the
first second or more of a plotted comet is never on screen, and the
green half opens with the ball already down.

So the green half now opens a lead before whichever comes FIRST. On a
shot seen well before it lands that is the comet, and the viewer
watches the ball arrive instead of finding that it has.

    python3 tools/green_cut_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_fails = []


def ok(label, got, want):
    _ok = got == want
    print("%-4s %s: got %r, want %r" % ("ok" if _ok else "FAIL",
                                        label, got, want))
    if not _ok:
        _fails.append(label)


def green_start(comet_sec, landing_sec, lead):
    """The rule, as admin.py now applies it.

    THE DESCENT CHAIN ALONE. `landing_sec` is kept in the signature
    because the callers below still describe shots in terms of it,
    but it no longer votes: the landing is the LAST point of the same
    chain whose FIRST point is `comet_sec`, so it can never be the
    earlier of the two, and the min() that used to take it was
    decoration. What it did do was apply the LANDING lead-in -- a
    number meant for swings with no descent plotted at all -- to
    swings that had one.
    """
    del landing_sec        # not an input any more; see above
    return max(0.0, comet_sec - lead)


def main():
    src = (ROOT / "backend/app/routers/admin.py").read_text()

    # ── THE CONSTANT, AND THAT IT IS STILL THE LEAD ─────────────────
    #
    # THE RULE IS THE TEST, NOT THE NUMBER. This pinned 0.75, so
    # tuning how early the clip cuts to the green -- a judgement
    # about how the clip reads, made by whoever is watching them --
    # failed here as though the rule had been broken. The value is
    # read out of the source and everything below is checked against
    # whatever it says.
    import re as _re
    _m = _re.search(r"^D3_DESCENT_LEAD_SEC = ([0-9.]+)", src, _re.M)
    ok("the descent lead is a named constant of its own", _m is not None, True)
    LEAD = float(_m.group(1)) if _m else 1.0
    # ...AND SEPARATE FROM THE LANDING'S. A swing with no descent
    # plotted still opens a lead-in before its touchdown, and that is
    # a guess at how a clip reads; this one is anchored on a frame an
    # operator actually marked. One number serving both meant tuning
    # either moved the other.
    _ml = _re.search(r"^D3_LANDING_LEAD_SEC = ([0-9.]+)", src, _re.M)
    ok("the landing lead still exists for swings with no descent",
       _ml is not None, True)
    print("     lead %.2fs" % LEAD)

    # ── THE REPORTED CLIP ───────────────────────────────────────────
    #
    # Swing 2 of #1666: the comet runs f2036-f2177 at 60fps, so the
    # ball is first seen at 33.9s on the green clock, and it is still
    # coming down for another two seconds after that.
    comet, landing = 33.93, 36.28
    ok("the cut leads the comet, not the landing",
       round(green_start(comet, landing, LEAD), 2), round(comet - LEAD, 2))
    ok("  which is earlier than it used to be",
       green_start(comet, landing, LEAD) < landing - LEAD, True)
    print("     comet %.2fs, landing %.2fs -> cut at %.2fs (was %.2fs)"
          % (comet, landing, green_start(comet, landing, LEAD),
             landing - LEAD))

    # ── AND THE CASES THAT MUST NOT CHANGE ──────────────────────────
    #
    # A COMET CANNOT START AFTER ITS OWN LANDING. The landing is the
    # last point of the descent chain and the comet's first frame is
    # the first point of it, so `comet <= landing` holds by
    # construction -- which is why dropping the min() changes nothing
    # that can actually happen. The case is kept as a statement of
    # that, not as a behaviour to preserve.
    ok("the descent's first frame is never after its own landing",
       33.93 <= 36.28, True)
    ok("no landing marked still cuts on the comet",
       round(green_start(33.93, None, LEAD), 2), round(33.93 - LEAD, 2))
    ok("and the cut never goes negative",
       green_start(0.2, 0.3, LEAD), 0.0)

    # IT CAN ONLY EVER MOVE THE CUT EARLIER. That is the whole claim,
    # and the one thing that would make this a regression if it were
    # false -- a clip cut LATER than before shows less of the arrival,
    # which is what was being complained about.
    import random
    rng = random.Random(4)
    worse = 0
    for _ in range(2000):
        # c <= l, BECAUSE THAT IS THE ONLY SHAPE A CHAIN HAS. Drawing
        # the two independently tested states the plot cannot be in,
        # and would now "fail" on them -- a descent that began after
        # its own landing.
        c = round(rng.uniform(0.0, 60.0), 2)
        l = round(c + rng.uniform(0.0, 6.0), 2)
        if green_start(c, l, LEAD) > max(0.0, l - LEAD) + 1e-9:
            worse += 1
    ok("over 2000 random chains it never cuts later than the landing did",
       worse, 0)

    # ── THE CODE SAYS SO ────────────────────────────────────────────
    ok("the descent chain alone decides it",
       "_cand = _c0\n" in src, True)
    # WHICH LEAD, which is what this check is for -- the DESCENT one
    # and never the LANDING one. The subtraction now goes through
    # `_g_lead` so a drawn arc can zero it (the tracer is already on
    # screen at the frame the camera opens), and spelling the old line
    # out to its closing bracket failed on that without the rule this
    # check guards having changed at all.
    _blk = src[src.index("        _cand = _c0\n"):
               src.index("        _cutover_green = _g_start")]
    ok("  with the DESCENT lead applied to it",
       "_g_start = max(0.0, _cand - _g_lead)" in _blk
       and "_g_lead = 0.0 if _starts_drawn else D3_DESCENT_LEAD_SEC" in _blk,
       True)
    ok("  and never the LANDING lead, which is for swings with no chain",
       "D3_LANDING_LEAD_SEC" in _blk, False)
    ok("  and the old rule's comment is gone, not just overruled",
       "THE LANDING WINS WHEN THERE IS ONE" in src, False)
    # The branch that could print "landing" here is unreachable now
    # that the landing does not compete, and a log naming a source it
    # cannot have used is worse than one naming none.
    ok("  while the log names what it anchored on",
       '"first plotted descent frame"' in src, True)

    # ── AND AN UNTIMED ARC SAYS SO ──────────────────────────────────
    #
    # The sharp apex reported on this same clip came with no log line
    # at all: every branch that REACHES a timing target logs it, and
    # the branches that do not, did not. "This tracer was never timed"
    # was signalled only by the ABSENCE of a line -- unreadable in a
    # log full of heartbeats, and indistinguishable from a produce
    # that failed earlier.
    #
    # It is not a neutral outcome. Untimed, the tail derives its own
    # duration and extrapolates a quadratic fitted to whatever was
    # measured; on a hand-plotted swing that is eight points spanning
    # a third of a second, run for three.
    ok("an arc with no timing target is logged",
       "has NO timing target" in src, True)
    ok("  naming the three numbers it would have used",
       ("descent-first=%s landing=%s delta=%s" in src), True)
    ok("  and the reason already recorded for the report",
       '_timing.get("why")' in src, True)
    ok("the timed case still logs too",
       "bridges the last ascent frame" in src, True)

    print()
    if _fails:
        print("%d FAILED: %s" % (len(_fails), ", ".join(_fails)))
        return 1
    print("all good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
