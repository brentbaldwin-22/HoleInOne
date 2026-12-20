#!/usr/bin/env python3
"""The operator can say where the ball finished, and nothing overwrites it.

WHY THIS EXISTS. The rollout is not mapped. The automatic descent chain
stops at TOUCHDOWN -- the pitch mark -- and a ball bounces and releases
from there, sometimes for several feet. `_green_rest_for_swing` has
always been honest about it, labelling that answer "descent" rather
than calling it a resting place, but honest and wrong is still wrong
when it is the number a closest-to-the-pin prize is settled on.

So the wizard lets the operator scrub to where the ball has stopped and
click it. What is pinned here is that their mark WINS, and that it
survives.

THE TRAP THIS NEARLY SHIPPED INTO. `rest_spot` already existed, written
by the automatic plate/zone detector, and it is rewritten from scratch
on every produce -- `c["rest_spot"] = [...]` with no check for a human
having been there. A hand mark stored under that key would have worked
until the next run and then silently vanished: the operator corrects a
prize-deciding number, the clip re-produces, and their correction is
gone with nothing said. Hence `rest_manual`, a key the detector does
not touch, and the precedence below.

    python3 tools/rest_mark_test.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-64s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


ADMIN = (ROOT / "backend/app/routers/admin.py").read_text()
WIZ = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()

_fn_at = ADMIN.index("def _green_rest_for_swing(")
FN = ADMIN[_fn_at:ADMIN.index("\ndef ", _fn_at + 10)]

print(__doc__.strip().splitlines()[0])
print()

print("the operator's mark outranks every automatic answer")
check("the hand mark is read", '_s.get("rest_manual")' in FN)
check("...and reported as its own source", '"operator_rest"' in FN)
# ORDER IS THE WHOLE RULE. Reading the key is no use below the thing it
# is supposed to beat.
_i_manual = FN.index('_s.get("rest_manual")')
_i_plates = FN.index('_s.get("rest_spot")')
_i_track = FN.index('if _src == "operator":')
check("...before the automatic detector's spot", _i_manual < _i_plates)
check("...and before the plotted track", _i_manual < _i_track)

print("THE KEY IS NOT THE ONE THE DETECTOR REWRITES")
# The detector assigns rest_spot unconditionally on every produce.
check("the detector still owns rest_spot",
      bool(re.search(r'c\["rest_spot"\] = \[int\(', ADMIN)))
check("...and writes it with no regard for a human mark",
      "if c.get(\"rest_manual\")" not in
      ADMIN[ADMIN.index('c["rest_spot"] = [int(') - 400:
            ADMIN.index('c["rest_spot"] = [int(')])
check("...so the hand mark lives somewhere else entirely",
      'c["rest_manual"]' not in ADMIN)

print("the wizard writes that key, and both halves of the answer")
check("the mark is saved as rest_manual", "rest_manual:" in WIZ)
check("...with the frame it was seen on",
      "rest_manual_frame:" in WIZ)
check("...and is read back on re-open",
      "s.rest_manual || null" in WIZ)
check("...and can be cleared back to the automatic point",
      "rest_manual: null, rest_manual_frame: null" in WIZ)

print("marking it is a frame choice as well as a spot")
# Nothing else in the wizard knows which frame the ball stopped on --
# that is precisely what is no longer mapped -- so the mode has to let
# the operator scrub, and one click has to record both.
_fp = re.search(r"FRAME_PICK_MODES = new Set\(\s*(\[[^\]]*\])", WIZ)
check("rest_spot is a frame-picking mode", bool(_fp)
      and "rest_spot" in _fp.group(1))
check("...on the green camera", 'mode === "rest_spot"' in WIZ)
check("...and one click records the frame with the point",
      "restSpot: pt, restFrame: navFrame" in WIZ)

print("the number moves with the mark, and is the server's own")
# WHY NOT COMPUTE IT HERE. The pixels-to-feet conversion is the green
# homography's and the rounding is green_calibration._feet_display's --
# "a measurement decision that green_calibration owns". A copy in the
# browser would be free to drift, and the drift would surface as a
# readout disagreeing with the number burned onto the clip, which is
# worse than showing nothing. /distance/preview runs the same
# measure_pair the save runs and writes nothing.
check("the readout asks the server", "api.previewDistance(" in WIZ)
# A CHECK THAT READS THE PROSE IS NOT A CHECK, and this one was
# written twice before it was one. The first version searched the file
# for "_feet_display"; the second for "homography". Both failed on the
# COMMENTS explaining why the page does not do those things -- passing
# or failing on whether a word appeared anywhere, never on what the
# code did. A grep over a file with a lot of prose in it will find the
# prose.
#
# THE REAL INVARIANT is where the displayed number can come from:
# `restFt` holds the server's reply and nothing else, so no arithmetic
# in this page can reach the screen as a distance.
_sets = re.findall(r"setRestFt\(([^;]*?)\);", WIZ, re.S)
check("the readout state is only ever set a few ways", len(_sets) >= 3)
check("...and none of them computes a distance",
      not any(re.search(r"[*/]|Math\.(hypot|sqrt|round)", v) for v in _sets),
      True)
check("...the successful one is the server's reply verbatim",
      any(v.strip() in ("r || null", "r") for v in _sets))

check("...it only renders what came back",
      "restFt.distance_from_pin_display" in WIZ)
check("the ask is debounced", "setTimeout(async () =>" in WIZ
      and "clearTimeout(t)" in WIZ)
# OUT-OF-ORDER REPLIES read as the measurement being wrong rather than
# late, which is the kind of bug that gets a correct feature removed.
#
# EVERY path out of the await, not just one. The first version of this
# asked whether the guarded form appeared ANYWHERE, and passed with
# the success path's guard deleted, because the error path still had
# one. A check a backout cannot fail is not pinning the thing it
# names.
check("...and no reply can win after the mark has moved",
      WIZ.count("if (!dead) setRestFt(") == WIZ.count("setRestFt(r")
      + WIZ.count("setRestFt({ ok: false, reason: e.message })"),
      True)
check("...on both the answer and the error", 
      WIZ.count("if (!dead) setRestFt(") >= 2)
check("it re-asks when the mark moves",
      "draft?.restSpot?.x, draft?.restSpot?.y" in WIZ)
check("an unmarked flagstick is explained, not left blank",
      "no flagstick marked for this hole" in WIZ)

print("the server's preview writes nothing")
PREVIEW = ADMIN[ADMIN.index("def preview_distance("):]
PREVIEW = PREVIEW[:PREVIEW.index("\n@router.")]
check("it measures with the same function the save uses",
      "_ctp.measure_pair(" in PREVIEW)
check("...and commits nothing", "db.commit()" not in PREVIEW
      and "db.add(" not in PREVIEW)

print("it is on the map the operator actually works the green from")
# WHERE IT WAS PUT FIRST WAS WRONG. The wizard's step-1 list is a real
# screen, but the green view the operator scrubs and marks the flag on
# is the Click-to-plot map -- and the flag is a panel there already, so
# the other half of the measurement belongs beside it. Offered in both.
check("Click-to-plot has a placing mode for it",
      'placeOnGreen === "rest"' in WIZ)
check("...reached from its own panel", 'label="Ball at rest"' in WIZ)
check("...which sits with the flag it is measured against",
      WIZ.index('label="Flag stick"') < WIZ.index('label="Ball at rest"'))
check("...and the click lands on the rest setter",
      'else if (placeOnGreen === "rest") { setRestFromGreen(pt); }' in WIZ)
check("...recording the frame the ball was stopped on",
      "setRestGreenFrame(greenViewFrame" in WIZ)
check("...and Save & close writes the same key the wizard does",
      "rest_manual: restGreen ? [restGreen.x, restGreen.y] : null" in WIZ)
# AN ABSENT KEY READS AS "UNCHANGED" in that merge, so clearing has to
# send a null rather than nothing.
check("...with an explicit null when it is cleared",
      "rest_manual: restGreen ?" in WIZ and ": null," in WIZ)

print("the mark is ON THE GREEN, not only in the rail")
# RECORDED AND INVISIBLE is the worst of both: the rail said "marked"
# while the green showed nothing, so the one thing the operator needed
# to check -- is the dot on the ball -- was the one thing they could
# not see.
check("it is drawn as a handle on the green view",
      'id: "rest", x: restGreen.x, y: restGreen.y' in WIZ)
check("...and can be dragged to correct it",
      'if (id === "rest") {' in WIZ)
# THE FRAME DOES NOT MOVE WITH IT. Nudging the dot is a correction to
# where, not a statement about when.
_drag = WIZ[WIZ.index('if (id === "rest") {'):][:260]
check("...without rewriting which frame it was seen stopped on",
      "setRestGreenFrame" not in _drag)

print("the rail explains on request, not always")
# FIVE FIELDS OF PROSE, always on, with the buttons buried in it: the
# operator scrolled past what each control is FOR to reach the
# control, every time, including the thousandth time.
check("PlotField can hold an explanation", "function PlotField({ label, "
      "value, hint, info, children, accent, icon }" in WIZ)
check("...shown only when asked", "info && showInfo &&" in WIZ)
check("...behind a control that says so", 'aria-expanded={showInfo}' in WIZ)
# AND THE STATUS LINE STAYS. `hint` is about THIS swing -- "seen
# stopped on f5174" -- not an explanation of the feature, so hiding it
# would cost the operator something they cannot get back by knowing
# how the page works.
check("the per-swing status is not hidden with it",
      "{hint && <div className=\"tiny muted\"" in WIZ)
check("the green rail's prose moved behind it",
      WIZ.count("info={") >= 3)

print("the calibration behind the number is findable from here")
# A DISTANCE IS A HOMOGRAPHY AND TWO CLICKS, and only the clicks are
# visible. A stale fit answers confidently and wrongly -- a ball a few
# paces from the flag reading three hundred feet -- and nothing about
# the number says so.
check("the rail says whether the camera can measure at all",
      'label="Green calibration"' in WIZ)
check("...reading the same endpoint the measurement refuses on",
      "api.getDistanceState(adminPassword, row.id)" in WIZ)
check("...and shows the blocker when there is one",
      "calInfo?.blocker" in WIZ)
check("the calibrator opens from here", "<GreenCalibrationModal" in WIZ)
# ONE CALIBRATOR, NOT TWO. A second implementation could disagree with
# the Cameras page about what a good fit is.
check("...and it is the one the Cameras page uses",
      'import { GreenCalibrationModal } from "./AdminCamerasOld.jsx"' in WIZ)
check("...with the state re-read on close, which is why it was opened",
      "setCalOpen(false); loadCalInfo();" in WIZ)

print("the calibrator does not need the camera to be awake")
CAMS = (ROOT / "frontend/src/pages/AdminCamerasOld.jsx").read_text()
# The one expression that decides which picture is calibrated on.
_FS_RE = re.compile(r"frameSrc=\{([^}]*)\}")
# "IT HAS TO BE ONLINE AND DELIVERING VIDEO" is a true sentence and a
# dead end: the times you most want to calibrate are the times it is
# not -- a camera off for the winter, a course nobody is at.
check("the modal takes a frame instead of grabbing one",
      "frameSrc = null," in CAMS)
check("...and skips the live grab when it has one",
      "if (frameSrc) {" in CAMS)
# WAKING A CAMERA FOR A PICTURE NOBODY LOOKS AT is the bug the early
# return avoids; the watch is also what has to be stopped afterwards.
_supplied = CAMS[CAMS.index("if (frameSrc) {"):][:400]
check("...without starting a watch it would have to stop",
      "startWatchingCamera" not in _supplied)
check("the plot view hands it a recorded frame",
      bool(_FS_RE.search(WIZ))
      and "image_url" in _FS_RE.search(WIZ).group(1))
# AND IT IS THE RIGHT FRAME, not merely an available one: the
# homography is applied to pixels from the recording, so fitting it on
# the recording fits it in the coordinates it gets used in.
check("...and says which frame it is fitting on",
      "Calibrating on recorded frame f" in WIZ)

print("a four-point fit is called what it is")
# Eight equations, eight unknowns: the residual is zero whatever the
# points were, so a mis-clicked corner passes silently and shows up
# only as a distance nobody believes -- 343 ft for a ball a few paces
# from the flag.
check("the modal asks for five or more", "<b>5 or more</b>" in CAMS)
check("...and says why four cannot be checked",
      "cannot be checked" in CAMS and "passes through them exactly" in CAMS)

print("the long derivation folds away")
check("the flight breakdown is a disclosure now",
      "how this was counted" in WIZ)
check("...and the reassurance on a good clock is gone",
      "Accurate enough to leave this empty" not in WIZ)
check("the tee-side fields explain on request too",
      WIZ.count("info={") >= 6)

print("a calibrated camera can actually be re-calibrated")
# THE DEAD END. The handler was
# `calibrated && marks.length === 0 ? probeAt : addMark`, so on a
# calibrated camera every click PROBED -- and probing never adds a
# mark, so `marks.length` could not leave 0, so no click could ever
# reach `addMark`. "Start clicking to re-do it" described something
# the page would not let you do: the only way to re-calibrate was to
# not be calibrated.
# AND THIS CHECK, WRITTEN FOUR TIMES THE SAME WRONG WAY. Searching the
# file for the old condition matched the COMMENT above quoting it. The
# question is what the handler is wired to, so read the handler.
_onclick = re.search(r"onClick=\{([^}]*probeAt[^}]*)\}", CAMS)
check("the click handler exists to be read", bool(_onclick))
check("...and no longer decides by a count that cannot change",
      bool(_onclick) and "marks.length" not in _onclick.group(1))
check("...replaced by a mode that can be chosen",
      'calibrated && mode === "check" ? probeAt : addMark' in CAMS)
check("...with a control that sets it", 'setMode("place")' in CAMS)
# AND THE MODE MUST BE REACHABLE FROM BOTH SIDES, or it is the same
# trap wearing a different condition.
check("...and one that sets it back", 'setMode("check")' in CAMS)

print("the fit shows its own points, so a bad one can be found")
# `image_points`/`world_points` are stored with every point-based fit
# and were never drawn: "already calibrated" was a sentence with
# nothing behind it, and no way to see WHICH points the camera was
# taught -- which is the only way to find the mis-clicked one that is
# making every distance wrong.
check("the stored points are drawn",
      "existing?.image_points || []" in CAMS)
check("...labelled with what they were told they were",
      "${w[0]}, ${w[1]} ft" in CAMS)
check("...and hidden once new points go down, so the two are not "
      "confused", 'mode === "check" && marks.length === 0' in CAMS)
check("a probe shows WHERE it was taken, not just a number",
      "probe?.at &&" in CAMS and "at: [x, y]" in CAMS)

print("the calibrator opens from either view, not just the green one")
# THE CRASH. `green` is null until a green frame has been loaded, and
# on the tee view it never has been -- so `green.image_url` threw
# "Cannot read properties of null" the moment the button was pressed
# from there. Reported from the field on the first day it shipped.
# FIFTH TIME, SAME MISTAKE: the first version of this grepped the file
# for "green.image_url" and matched the comment above quoting the
# crash. Read the expression that is actually passed instead. (The one
# other unguarded-looking read, `bgUrl={green.image_url}`, sits inside
# `green?.image_url ? (...)` and is fine.)
_fs = re.search(r"frameSrc=\{([^}]*)\}", WIZ)
check("the frame passed to the calibrator is read safely",
      bool(_fs) and "green?.image_url" in _fs.group(1)
      and "green.image_url" not in _fs.group(1).replace("green?.image_url", ""))
# AND NOT CRASHING IS NOT THE SAME AS WORKING. The camera being
# calibrated is the green camera from either view, so a frame is
# fetched rather than the button quietly doing nothing.
check("...and one is fetched when the view has none",
      "if (!green?.image_url) {" in WIZ and "await loadGreenFrame(f)" in WIZ)
check("...preferring the frame the ball was seen stopped on",
      "restGreenFrame ?? landing?.frame ?? 0" in WIZ)
check("...and saying so rather than failing silently",
      "could not read a green frame" in WIZ)

print("the operator is told to click the ground, not the ball's middle")
# A systematic error, not a slip: the homography maps the ground plane,
# so a pixel up the side of the ball reads as a point further away.
check("the instruction is there", "MEETS THE GREEN" in WIZ)

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
