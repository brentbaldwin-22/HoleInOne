#!/usr/bin/env python3
"""The handles that shape a drawn arc come back with the clip.

"when i go back into an already produced clip, I want the blue handle
on the drawn arc to still be there so I can adjust (along with landing
area). same on green view, I want to be able to easily adjust the arc
if i go in and edit an already produced video."

The arc's POINTS always came back -- they are in the saved ball track
and the saved descent like any other point -- so the line was there
and the two things that shape it were not. Re-opening a produced clip
to nudge an apex meant drawing the whole arc again from nothing, and
the second drawing is never quite the first.

Only the handles are stored. The points are not: they are derived
from the handles, and a record carrying both can disagree with itself.

    python3 tools/arc_handles_persist_test.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "frontend" / "src" / "pages" / "AdminProduction.jsx").read_text()
ADMIN = (ROOT / "backend" / "app" / "routers" / "admin.py").read_text()

FAIL = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    if not cond:
        FAIL.append(name)


# ── WRITTEN ON SAVE ───────────────────────────────────────────────
ok_("the tee arc's handles are saved", "tracer_arc: (arcEnd && arcApex" in PAGE)
ok_("...with both of them and the range they own",
    re.search(r"end: \[arcEnd\.x, arcEnd\.y\]", PAGE) is not None
    and re.search(r"apex: \[arcApex\.x, arcApex\.y\]", PAGE) is not None
    and "frames: [arcFrames[0], arcFrames[arcFrames.length - 1]]" in PAGE)
ok_("the green arc's apex is saved",
    "green_arc: (gArcApex && gArcFrames.length" in PAGE)

# CLEARING IS A VALUE, NOT AN ABSENCE. The save endpoint merges key by
# key and keeps whatever it is not told about, so an arc that was
# cleared has to say so or the old handles outlive it.
_tr = PAGE[PAGE.index("tracer_arc: (arcEnd"):]
ok_("a cleared tee arc writes an explicit null",
    ": null)" in _tr[:_tr.index("green_arc")],
    "an absent key means 'unchanged', not 'cleared'")
_gr = PAGE[PAGE.index("green_arc: (gArcApex"):]
ok_("a cleared green arc writes an explicit null",
    ": null)" in _gr[:400])

# ── READ BACK ON OPEN ─────────────────────────────────────────────
ok_("the tee arc's handles are restored", "swing.tracer_arc" in PAGE)
ok_("...into the handles the operator drags",
    "const [arcEnd, setArcEnd] = useState(" in PAGE
    and "_savedArc?.end" in PAGE
    and "_savedArc?.apex" in PAGE)
ok_("the green arc's apex is restored", "swing.green_arc?.apex" in PAGE)

# ── AND WHICH FRAMES THE ARC OWNS ─────────────────────────────────
#
# Without this the restored handles are inert: a redraw would add a
# second curve beside the first instead of replacing it, and clearing
# would take nothing.
ok_("the tee arc's frames are restored from the saved range",
    "_savedArc?.frames" in PAGE)
ok_("...intersected with the points that actually came back",
    "if (baked[f] !== undefined) out.push(f)" in PAGE,
    "a track trimmed since the save must not leave the arc claiming "
    "frames nobody has")
ok_("the green arc's frames come from the saved descent's own flags",
    "(swing.green_track || [])" in PAGE and "q.drawn" in PAGE,
    "the backend already needs that flag for its stray-point budget; "
    "storing a second copy is how two records come to disagree")

# ── NOTHING ON THE WAY THROUGH DROPS THEM ─────────────────────────
#
# The save endpoint merges top-level keys with no allowlist, and the
# swings ride inside that. The one place that REBUILDS swing records
# is detect-swings, and it is seeded from what is already there --
# which is the only reason a plotted descent survives a re-detect
# today, and the same reason these will.
ok_("the edit-metrics save has no key allowlist",
    "for k, v in payload.items():" in ADMIN and "existing[k] = v" in ADMIN)
_det = ADMIN[ADMIN.index("existing_swings = saved_em.get"):]
ok_("re-detecting swings keeps the records that exist",
    "by_idx = {" in _det[:400] and "if i in by_idx:" in _det[:1200]
    and "continue" in _det[:1200],
    "rebuilding a swing record from scratch would wipe the handles, "
    "the descent and the landing with them")

# ── THE WIZARD SHOWS THE WHOLE CURVE ──────────────────────────────
ok_("the canvas takes a preview path", "arcPreview," in PAGE)
ok_("...the tee passes one", "arcPreview={arcPreview}" in PAGE)
ok_("...and so does the green", "arcPreview={gArcPreview}" in PAGE)
ok_("the preview is sampled off the SAME curve the arc uses",
    "arcAt(arcStart, arcEnd, arcApex, i / 160)" in PAGE
    and "greenArcAt(teeSpotGreen, gArcJoin, peak, i / 160)" in PAGE,
    "a preview drawn from its own maths is a second opinion, not a "
    "preview")
ok_("it is display only and never saved",
    "arcPreview" not in PAGE[PAGE.index("tracer_arc: (arcEnd"):
                             PAGE.index("tracer_arc: (arcEnd") + 2000],
    "the clip still gets exactly what marks and greenMarks hold")
ok_("the preview is not clipped at the frame edge",
    'overflow: "visible"' in PAGE,
    "a real shot leaves the top of the picture; an arc cut off there "
    "is the shape of a shot that did not")

# ── THE TWO APEX HANDLES ARE ONE CONTROL ──────────────────────────
_n_blue = PAGE.count('colour: "#67e8f9", unclamped: true')
ok_("both apex handles are the same blue circle", _n_blue == 2,
    "found %d; the tee's and the green's" % _n_blue)
ok_("...and both can be dragged above the top of the frame",
    PAGE.count("unclamped: true") >= 3,
    "the apex of a high shot is off the top of the picture, and the "
    "tee spot can be off the side")
ok_("neither is a ball icon any more",
    'id: "garcapex"' in PAGE
    and 'icon: "ball"' not in PAGE[PAGE.index('id: "garcapex"'):
                                   PAGE.index('id: "garcapex"') + 300])

print()
print("FAIL: %d" % len(FAIL) if FAIL else "all ok")
sys.exit(1 if FAIL else 0)
