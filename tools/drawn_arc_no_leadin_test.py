#!/usr/bin/env python3
"""A drawn arc is on screen from the frame the green camera opens.

"when we cut to green view we should see the comet immediately -
that's the point of drawing the arc - we see the ball flight the whole
time... it takes almost a full second for the comet to appear."

D3_DESCENT_LEAD_SEC opens the green camera a second before the first
frame of the descent chain, so the viewer watches the ball ARRIVE
instead of finding it already there. That is right for a chain that
starts where the camera first picks the ball up: there is nothing to
show before it, and opening on the moment it appears reads as a jump
cut onto a ball already falling.

A DRAWN ARC HAS SOMETHING TO SHOW. Its first frame is the start of a
line the operator drew, so the lead-in is a second of empty sky with
the tracer waiting just off the bottom of it -- the one second the
drawing exists to fill.

    python3 tools/drawn_arc_no_leadin_test.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


SRC = (ROOT / "backend" / "app" / "routers" / "admin.py").read_text()

# ── THE DECISION, LIFTED OUT AND RUN ──────────────────────────────
#
# The cutover is decided inside `_d3_fast_produce`, which cannot be
# called from here, so the lines that decide it are run instead of
# restated: if somebody edits them, this runs the edit.
_a = SRC.index("            _cutover_green = None\n")
_b = SRC.index("            # HOW LONG TO HOLD THE TEE SHOT ON SCREEN.", _a)
import textwrap  # noqa: E402
BLOCK = textwrap.dedent(SRC[_a:_b])


class _Log:
    def __init__(self): self.lines = []
    def info(self, m, *a): self.lines.append(m % a if a else m)
    def warning(self, m, *a): self.lines.append(m % a if a else m)


def cutover(first_sec, starts_drawn):
    ns = {"_descent_first_sec": first_sec, "_starts_drawn": starts_drawn,
          "D3_DESCENT_LEAD_SEC": A.D3_DESCENT_LEAD_SEC,
          "i": 1003, "log": _Log()}
    exec(BLOCK, ns)
    return ns["_cutover_green"], ns["log"].lines


LEAD = A.D3_DESCENT_LEAD_SEC
ok_("the lead-in is still a second for a chain the camera found",
    LEAD == 1.0, str(LEAD))

_c, _ = cutover(10.0, False)
ok_("a found descent still gets its lead-in",
    abs(_c - (10.0 - LEAD)) < 1e-9,
    "got %r; the eye needs a moment to find a ball it has not seen" % (_c,))

_c, _log = cutover(10.0, True)
ok_("a DRAWN arc is cut to exactly where it starts",
    abs(_c - 10.0) < 1e-9,
    "got %r — a second of lead-in here is a second of empty sky with "
    "the tracer waiting just off the bottom of it" % (_c,))
ok_("...and the produce says so",
    any("no lead-in" in m for m in _log), _log)

ok_("a chain starting before the recording still cannot go negative",
    cutover(0.3, False)[0] == 0.0)
ok_("...and neither can a drawn one", cutover(0.0, True)[0] == 0.0)
ok_("no descent at all, no cutover", cutover(None, False)[0] is None)
ok_("rubbish does not raise", cutover("soon", True)[0] is None)

# ── WHERE THE FLAG COMES FROM ─────────────────────────────────────
#
# The earliest point in the saved chain, and whether IT is drawn --
# not whether the chain contains a drawn point anywhere. A plotted
# descent with a drawn arc appended after it (which nothing builds,
# but nothing forbids either) still begins with a point the camera
# found, and still wants its lead-in.
ok_("the flag reads the EARLIEST point, not any point",
    "_p0 = min(_gt_lead, key=lambda q: int(q[\"frame\"]))" in SRC
    and '_starts_drawn = bool(_p0.get("drawn"))' in SRC)
ok_("...off the same reader the rest of the produce uses",
    "_gt_lead = _saved_green_track(row, _slot, _gfps_l)" in SRC,
    "a second way to read the chain is how two answers appear")

# ── AND THE FLAG IS ONLY TRUE WHEN THE EDITOR SAID SO ─────────────
PAGE = (ROOT / "frontend" / "src" / "pages"
        / "AdminProduction.jsx").read_text()
ok_("the editor is what marks a point as drawn",
    "gArcOwned.has(p.frame)" in PAGE and "drawn: true" in PAGE,
    "nothing else writes that flag, so nothing else can turn the "
    "lead-in off by accident")

# ── AND THE SECOND SITE, WHICH IS THE ONE THAT WINS ───────────────
#
# The lead is subtracted TWICE. The block above decides the cutover
# from `_descent_first_sec`; a later block ("BRACKET THE COMET")
# re-decides it from `_c0` in this file's own frames and assigns
# `_cutover_green` again, so it overwrites the first answer whenever
# there is a plotted comet -- which is every swing a drawn arc exists
# on.
#
# A fix applied only upstream therefore changed nothing on screen, and
# the user reported the same second of empty sky after it shipped. One
# check per site, so dropping either one fails here.
_d = SRC.index("                    _cand = _c0\n")
_e = SRC.index("                    _cutover_green = _g_start", _d)
BRACKET = textwrap.dedent(SRC[_d:_e])


def bracket(c0, starts_drawn):
    ns = {"_c0": c0, "_starts_drawn": starts_drawn,
          "D3_DESCENT_LEAD_SEC": A.D3_DESCENT_LEAD_SEC}
    exec(BRACKET, ns)
    return ns["_g_start"]


ok_("the winning site gives a found descent its lead-in",
    abs(bracket(10.0, False) - (10.0 - LEAD)) < 1e-9,
    "got %r" % (bracket(10.0, False),))
ok_("the winning site cuts a DRAWN arc to exactly where it starts",
    abs(bracket(10.0, True) - 10.0) < 1e-9,
    "got %r -- this is the line that overwrites the first decision, so "
    "a lead here is the second of empty sky the viewer actually sees"
    % (bracket(10.0, True),))
ok_("...and it still cannot go negative", bracket(0.4, False) == 0.0)

# AND THE LOG REPORTS THE LEAD IT TOOK, not the constant. A line that
# says "a 1.0s lead-in" on a cut that took none is the whole shape of
# this bug written down: a log that reads like a result.
_lg = SRC.index('"-> %.2fs (green clock), a %.1fs lead-in before "')
ok_("the cutover log prints the lead actually used",
    "_g_lead," in SRC[_lg:_lg + 900]
    and "i, _g_was, _g_start, D3_DESCENT_LEAD_SEC," not in SRC,
    "it printed the constant, so the log claimed a second the cut "
    "never took")

# ── AND THE WIZARD AGREES, ON BOTH HALVES ─────────────────────────
#
# The page draws the preview the operator approves. If it kept the
# lead while the produce dropped it, the clip would not be the clip
# they signed off on -- and worse, the TEE arc is paced to arrive at
# the cut, so an arc still drawn to a cut that moved a second later
# finishes a second early and freezes there. That freeze is the other
# half of what was reported: "there is still the slight pause on the
# ascent tracer before we cut."
ok_("the wizard's cut takes the flag too",
    "greenCutFromDescent(firstDescentFrame, row.green_fps,\n"
    "                                          gStartsDrawn)" in PAGE,
    "the preview would cut a second earlier than the produce")
ok_("and so does the length the tee arc is drawn to",
    "gStartsDrawn ? 0 : GREEN_CUT_LEAD_SEC)" in PAGE,
    "an arc drawn to the old cut finishes a second early and sits "
    "there -- the pause before the cut")

# DECLARED BEFORE IT IS READ. `const` is not hoisted, so a flag
# declared beside the arc's own code and read by the flight panel
# above it throws on every render of a swing that has one -- a white
# screen, not a wrong number. The build does not catch it.
_decl = PAGE.index("  const gStartsDrawn = ")
ok_("the flag is declared before every read of it",
    all(PAGE.index(_u) > _decl for _u in
        ("                                          gStartsDrawn)",
         "gStartsDrawn ? 0 : GREEN_CUT_LEAD_SEC)")),
    "a const read above its declaration is a ReferenceError at "
    "render, and the wizard shows nothing at all")
ok_("...and so is the set it is built from",
    PAGE.index("  const gArcOwned = new Set(gArcFrames);") < _decl)

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
