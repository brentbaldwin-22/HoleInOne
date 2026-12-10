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

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
