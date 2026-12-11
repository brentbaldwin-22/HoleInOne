#!/usr/bin/env python3
"""Three buttons that delete, and say so.

The flow's row had "← back to Raw clips" on a cut, "← back to Audio
cuts" on a draft and "← back to Draft produced" on an approved clip.
Two of the three deleted something -- a cut with both its angle
files, a draft with its file -- and the third deleted nothing at
all, it un-signed an approval.

So the one word an operator could read on all three was the one
word none of them meant, and the only way to tell which was which
was to hover each in turn. "can we just have delete buttons. and
have the delete buttons actually delete the produced clip or the
draft or the cut up swing."

They say delete now, each names what goes, and the third one does
it instead of taking back a signature.

    python3 tools/delete_not_back_test.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "frontend/src/pages/AdminProductionFlow.jsx").read_text()
API = (ROOT / "frontend/src/api.js").read_text()
BACK = (ROOT / "backend/app/routers/production_flow.py").read_text()

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])

# ── 1. NO BUTTON SAYS "BACK" ────────────────────────────────────────
#
# In the rendered labels, not in the prose: the comments explain what
# the buttons used to say, and a plain search over the file finds
# those and reports the change undone.
_labels = re.findall(r'\?\s*"[^"]*"\s*:\s*"((?:✕|←)[^"]*)"', PAGE)
_labels += re.findall(r'^\s*"((?:✕|←)[^"]*)"\s*$', PAGE, re.M)
ok_("the row's buttons were found", len(_labels) >= 3,
    "%d: %r" % (len(_labels), _labels))
ok_("none of them sends anything back",
    not [x for x in _labels if x.startswith("←")],
    "%r" % [x for x in _labels if x.startswith("←")])

for _what in ("delete this cut", "delete this draft", "delete this clip"):
    ok_("there is a button saying “%s”" % _what, '"✕ %s"' % _what in PAGE)

# ── 2. EACH ONE CALLS A DELETE ──────────────────────────────────────
#
# THE PAIRING IS THE POINT. A label can be changed without the action
# behind it, which is the failure in the other direction and reads
# worse: a button saying delete that does not.
_cut = PAGE[PAGE.index('"✕ delete this cut"') - 1200:
            PAGE.index('"✕ delete this cut"')]
_draft = PAGE[PAGE.index('"✕ delete this draft"') - 900:
              PAGE.index('"✕ delete this draft"')]
_clip = PAGE[PAGE.index('"✕ delete this clip"') - 900:
             PAGE.index('"✕ delete this clip"')]
ok_("the cut's button deletes the cut", "api.flowDeleteCut" in _cut)
ok_("the draft's button deletes the clip", "api.flowDeleteClip" in _draft)
ok_("the approved clip's button deletes it too",
    "api.flowDeleteClip" in _clip)
# ...AND NOT THE THING IT USED TO DO.
ok_("the approved clip is no longer merely un-approved",
    "api.flowUnaccept" not in PAGE)

# ── 3. THE DESTRUCTIVE NEW ONE IS ARMED ─────────────────────────────
ok_("the approved clip's delete takes two presses",
    "armedDel" in _clip and "press again to delete" in PAGE)
ok_("...and only that one does",
    "armedDel" not in _cut and "armedDel" not in _draft)

# ── 4. THE GUARDS THAT WERE THERE STAY ──────────────────────────────
# THE FACT, NOT THE TIME. "Broadcast" is two columns: `is_highlight`
# is the channel a viewer sees, `broadcast_at` is the flow page's note
# of when it went out, and a clip promoted from the Production page
# has only the first. Disabling on the timestamp alone let the delete
# through for something playing in a clubhouse, so the card reads the
# server's answer to "is it out", asked of both.
ok_("a broadcast clip still cannot be deleted from the row",
    "!!c.broadcast" in _clip and "!!c.broadcast_at" not in _clip)
ok_("...and the server refuses it anyway",
    "has been broadcast — un-broadcast it first" in BACK)
ok_("a cut under a draft still cannot be deleted",
    "!!k.has_live_clip" in _cut)
ok_("...and the tooltip now names the right button",
    "delete that first, then this" in PAGE
    and "send that back to Audio" not in PAGE)

# ── 5. WHAT EACH DELETE ACTUALLY TAKES ──────────────────────────────
#
# Read off the endpoints rather than asserted here: the swing has to
# survive a deleted draft, or a bad produce could only be fixed by
# re-running the whole flow.
ok_("deleting a draft keeps the swing", "keep_swing" in BACK)
ok_("...and hands the cut back unproduced",
    "goes back to unproduced" in BACK)
ok_("the un-approve endpoint is still there if it is wanted back",
    "flowUnaccept" in API)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
