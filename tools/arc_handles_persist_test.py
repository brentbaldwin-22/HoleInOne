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
    and "greenArcAt(teeSpotGreen, gArcJoin, gArcPeak, i / 160)" in PAGE,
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

# ── THE HANDLE IS THERE WHENEVER THE CURVE IS ─────────────────────
#
# "I don't see the blue circle on the green view to adjust the arc
# height?" The faint preview appears as soon as there is a tee spot
# and a descent to join; the handle waited for the arc to have been
# DRAWN. So the operator was shown a curve with no handle on it and
# nothing on screen saying why.
ok_("one apex value feeds the preview and the handle",
    "const gArcPeak = (teeSpotGreen && gArcJoin)" in PAGE,
    "two of them is how a handle comes to sit off the curve it shapes")
ok_("the preview is drawn through it",
    "greenArcAt(teeSpotGreen, gArcJoin, gArcPeak, i / 160)" in PAGE)
ok_("the handle shows whenever there is a curve, not only after a draw",
    "...(gArcPeak ? [{" in PAGE and "x: gArcPeak.x, y: gArcPeak.y" in PAGE,
    "gating it on gArcFrames.length is what hid it")
ok_("...and it is the solved default until somebody drags it",
    "gArcApex || smoothApex(teeSpotGreen, gArcJoin," in PAGE)
# SUPERSEDED. This asked that dragging move the apex and redraw only
# when there were already points -- which is precisely what made the
# preview indistinguishable from a committed arc. The drag draws
# unconditionally now; see the section below.
ok_("dragging it moves the apex", "setGArcApex(pt);" in PAGE)

# ── THE CONTROLS DRAW, THEY DO NOT MERELY PREVIEW ─────────────────
#
# "when i adjust the height of the arc on the green view, or adjust
# the seconds to keep, it doesn't save anything. it just shows the
# comet on what was mapped from the scan."
#
# Both of those moved the preview and drew nothing, because both were
# gated on an arc already existing. With the preview appearing by
# itself that is indistinguishable from a committed arc: the handle
# moves, the curve follows, the save records nothing.
ok_("dragging the apex draws, with no gate on an arc already existing",
    "setGArcApex(pt);\n                    buildGreenArc(pt);" in PAGE,
    "the tee's handles have always drawn on the drag")
ok_("the keep buttons draw too",
    "buildGreenArc(gArcApex, v);" in PAGE)
ok_("...with the NEW keep, not the one still in state",
    "function buildGreenArc(apex = gArcApex, keep = gArcKeep)" in PAGE
    and "keepSeconds: keep," in PAGE,
    "setGArcKeep has not landed when the click handler runs, so reading "
    "state would draw the previous value and look like nothing happened")
ok_("no effect redraws the arc on mount",
    "}, [gArcKeep]);" not in PAGE,
    "it fired on mount and redrew a saved arc before anybody touched it")
ok_("an undrawn preview says it is not on the clip",
    "Nothing is\n                on the clip yet" in PAGE,
    "a preview that looks like a decision is how adjusting one and "
    "saving looks like it worked")

# ── AND AN OFF-FRAME HANDLE CAN STILL BE GRABBED ──────────────────
ok_("a handle past the top edge rides the edge rather than vanishing",
    "Math.max(h.unclamped ? frameH * 0.02 : 0, h.y)" in PAGE,
    "the stage clips, so a handle at a negative percentage is one "
    "that cannot be grabbed back")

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
