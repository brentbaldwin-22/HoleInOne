#!/usr/bin/env python3
"""Find ball on green: on the flow page, and over the whole clip.

TWO SMALL THINGS, both about the same question -- is there a ball on
that green at all? It is the question the whole produce turns on, and
answering it meant leaving the Production Flow page and finding the
same recording on the Production one.

AND THE PLATES OPENED TOO NARROW. Empty boxes meant "the finder's
defaults": a plate a short way in and another a few seconds later. On
a recording where the ball arrives late, that after plate is taken
BEFORE the ball lands -- and a run that then finds nothing reads as a
finder that cannot see, rather than a plate taken too early. The ball
is on the green from the moment it lands until somebody picks it up,
so the last usable frame is the surest place to look and the first is
the cleanest "before".

Both ends are clamped by the finder, which needs room either side of
a plate's centre to average one. Asking for 0 and the end is asking
for as much of the clip as it can use.

    python3 tools/green_rest_defaults_test.py
"""
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402
from app.services import greenrest as G  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])

print("\n1. the endpoint asks for the whole clip")
src = inspect.getsource(A.long_upload_green_rest)
check("nothing given means the first frame", "_b = 0.0" in src)
check("...and the last", "probe_video_info(path) or {}" in src
      and '.get("duration")' in src)
# A CLIP WHOSE LENGTH CANNOT BE READ IS NOT A FAILURE. The finder has
# its own default and it is better than refusing to look.
check("a length that cannot be read falls back, not over",
      "falling back to the finder's own default" in src)
check("...and leaves the finder to choose", "_a = None" in src)
# AND AN OPERATOR'S OWN NUMBERS STILL WIN. The boxes are there to be
# used when the default pair lands badly.
check("a number that was given is kept",
      '_b = _secs("before_sec")' in src and '_a = _secs("after_sec")' in src)
check("...and the defaults only fill the gaps",
      src.index('_b = _secs("before_sec")') < src.index("_b = 0.0"))

print("\n2. and the finder clamps both into what it can use")
# A PLATE IS AN AVERAGE OF FRAMES EITHER SIDE OF ITS CENTRE, so frame
# 0 and the last frame are not plate centres. Clamping rather than
# refusing is what lets a caller say "the whole clip" without knowing
# the span.
fsrc = inspect.getsource(G.find_rest_spot)
check("the before plate is pulled in from the start",
      "b = max(pad, min(b, total - 1 - pad))" in fsrc)
check("...and the after plate from the end",
      "a = max(pad, min(a, total - 1 - pad))" in fsrc)
check("...and the two cannot cross",
      "the after plate must come after the before one" in fsrc)
# AND IT REPORTS WHAT IT ACTUALLY USED, which is the only way to tell
# a clamp from a plate taken where it was asked for.
check("the result names the frames it took",
      '"before_sec": round(b / fps, 2),' in fsrc)

print("\n3. the dialog opens on those plates")
modal = (ROOT / "frontend/src/components/GreenRestModal.jsx").read_text()
# ZERO ON A RECORDING; LEFT TO THE SERVER ON A CUT, which knows the
# offset between the two cameras' clocks and this dialog does not.
check("before starts at zero", 'useState(cut ? "" : "0")' in modal)
check("...and after at the clip's length where it is known",
      "row?.green_duration_sec > 0" in modal)
# EMPTY IS NOT "AUTO" ANY MORE. It is the end of the clip, which the
# server resolves -- so the placeholder has to stop saying otherwise.
check("...or empty, which the server reads as the end",
      'placeholder="end"' in modal)
check("and the boxes say what they are",
      "the whole clip by default" in modal)

print("\n4. and the flow page can ask the question itself")
page = (ROOT / "frontend/src/pages/AdminProductionFlow.jsx").read_text()
check("the raw card has the button", "◎ find ball on green" in page)
check("...opening the same dialog, imported not copied",
      'import GreenRestModal from "../components/GreenRestModal.jsx";'
      in page)
check("...on the recording the button belongs to",
      "onClick={() => setRestFor(r)}" in page)
check("...and it is mounted", "<GreenRestModal" in page)
# A TEE-ONLY PAIR HAS NO GREEN TO LOOK AT, and a button that runs and
# fails is worse than one that says so before it is pressed.
check("...disabled where there is no green half",
      "disabled={!r.has_green}" in page)
check("...which the raw row actually reports",
      '"has_green"' in (ROOT / "backend/app/routers/production_flow.py")
      .read_text())

print("\n5. and a cut asks it about ITS swing, not the whole round")
# WHY A SECOND BUTTON IS WORTH IT. A recording of four tee shots has
# four balls on it by the last frame, and the whole-clip pair cannot
# say which swing put each one there. A cut is four seconds before
# the strike and eight after: a green that has not been hit onto,
# and the same green a moment after the ball arrives.
check("the endpoint takes a cut", 'payload.get("cut_id")' in src)
check("...and uses its window", "float(_k.start_sec)" in src)
check("...both ends of it", "float(_k.end_sec)" in src)
# THE CUT'S WINDOW IS ON THE TEE CLOCK and the plates are read off
# the GREEN file. The same conversion the impact ladder below it
# does, for the same reason.
#
# PINNED TO THE CONVERSION, NOT TO ITS SPELLING. This used to match
# the literal `float(_k.start_sec) - _d3` and the inline read of
# `green_recording_started_at`. Both were real -- and both were a
# second copy of the sync, which is how the cutter came to be ten
# seconds out while the produce was right. They are now one call to
# the helper that owns it, which also carries the file's hole map:
# subtracting the offset alone is correct only while both files'
# clocks run with wall time, and a stream-copied clip with a dropped
# segment runs contiguously over the hole. Matching the old text
# would now fail on code that is strictly more correct.
check("...converted to the green clock",
      src.count("_d3_tee_to_green(db, row, float(_k.start_sec)") == 1
      and src.count("_d3_tee_to_green(db, row, float(_k.end_sec)") == 1)
# ...and that the raw subtraction has not crept back in beside it.
check("...with no second copy of the sync left in the endpoint",
      "- _d3" not in src and "green_recording_started_at" not in src)
check("...and only a cut of THIS recording",
      "that cut does not belong to this recording" in src)
# A TYPED NUMBER STILL WINS. The boxes are what an operator uses when
# the window lands badly, and a scope that overrode them would make
# them look broken.
check("typed plates are not overridden",
      "if _cut_id and _b is None and _a is None:" in src)
# AND IT IS NOT FATAL. Without the window this is the ordinary
# whole-clip run, which still answers the question.
check("a cut that cannot be scoped still runs",
      "could not scope to cut" in src)

print("\n6. the cut card offers it, and the column is just Cuts")
check("the cut card has the button",
      page.count("◎ find ball on green"), 2)
check("...passing the cut, not just the recording",
      "setRestFor({ id: k.long_upload_id, cut: k })" in page)
modal2 = (ROOT / "frontend/src/components/GreenRestModal.jsx").read_text()
check("...which the dialog sends on",
      "...(cut ? { cut_id: cut.id } : {})," in modal2)
check("...and names in its title", "`· swing ${(cut.idx ?? 0) + 1}`"
      in modal2 or "· swing ${(cut.idx ?? 0) + 1}" in modal2)
# THE RECORDING'S GREEN, NOT THE CUT'S OWN FILES. The finder reads
# the recording's green clip; a cut whose angle files were swept can
# still be asked the question.
check("it is gated on the recording having a green half",
      "disabled={!k.has_green}" in page)
check("...which the cut row now reports",
      '"has_green": (bool(has_green) if has_green is not None'
      in (ROOT / "backend/app/routers/production_flow.py").read_text())
# THE COLUMN HOLDS HAND-MADE CUTS TOO, so naming it after the
# detector described where only half of them come from.
check("the column is called Cuts", '{ key: "cuts", title: "Cuts",' in page)

print("\n" + ("all ok" if not FAILED
               else "%d FAILED:\n  %s" % (len(FAILED), "\n  ".join(FAILED))))
sys.exit(1 if FAILED else 0)
