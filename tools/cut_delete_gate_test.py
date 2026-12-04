"""A cut whose draft was deleted has to be removable.

`AudioCut.produced` is a plain boolean set when a produce ran. It is
not a reference to anything, and nothing ever takes it back. Delete
the draft it made and the cut goes on claiming one forever: the card
shows a "→ draft" pill with no draft under it, and "← back to Raw
clips" stays disabled behind a tooltip telling the operator to send
back a draft that does not exist. There is no way out of that from
the page.

The endpoint never minded. `delete_flow_cut` unpoints clips rather
than deleting them -- deliberately, since a produced clip may be
accepted or already out -- so the block was the button alone.

So the row now also reports whether a clip still POINTS at the cut,
and the button reads that instead. The flag keeps its own meaning:
"a produce ran", which is what the pill is about.

python3 tools/cut_delete_gate_test.py
"""
import sys

sys.path.insert(0, "backend")

from app.routers.production_flow import _cut_row  # noqa: E402

failed = []


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        failed.append(label)


class Cut:
    """An AudioCut with everything the serializer touches."""
    def __init__(self, cid, produced):
        self.id = cid
        self.produced = produced
        self.long_upload_id = 1
        self.idx = 0

    def __getattr__(self, _name):
        return None        # every other column reads as unset


print(__doc__.strip().splitlines()[0])

BASE = "https://x"

print("\n1. the row answers 'is the draft still there', from the clips")
# A produce ran AND a clip still points at the cut.
r = _cut_row(Cut(7, True), BASE, None, None, None, {7})
check("a cut with a live clip says so", r["has_live_clip"], True)
check("...and still records that a produce ran", r["produced"], True)

# THE DEAD END: a produce ran, the draft was deleted since.
r = _cut_row(Cut(7, True), BASE, None, None, None, set())
check("a cut whose draft is gone no longer claims one",
      r["has_live_clip"], False)
check("...but does not forget that a produce ran", r["produced"], True)
# Those two disagreeing IS the state the page could not express.
check("the two fields are free to disagree",
      r["produced"] != r["has_live_clip"], True)

print("\n2. a cut nothing was ever produced from")
r = _cut_row(Cut(9, False), BASE, None, None, None, set())
check("has no clip", r["has_live_clip"], False)
check("...and never claimed one", r["produced"], False)

print("\n3. without the batched set, it falls back to the flag")
# Every other caller gets what it always got, rather than being told
# every cut is free to delete.
check("a produced cut still reads as having one",
      _cut_row(Cut(7, True), BASE, None, None, None)["has_live_clip"], True)
check("...and an unproduced one does not",
      _cut_row(Cut(7, False), BASE, None, None, None)["has_live_clip"], False)

print("\n4. and the page reads the right one")
from pathlib import Path  # noqa: E402

page = (Path(__file__).resolve().parents[1]
        / "frontend/src/pages/AdminProductionFlow.jsx").read_text()
check("the delete button is gated on the live clip",
      "disabled={making || !!k.has_live_clip" in page)
# THE EXACT REGRESSION. Gating on the flag is what made the dead end.
check("...and not on the flag that is never unset",
      "!!k.produced || acting === `cutdel-" in page, False)
check("the tooltip that names a draft is on the live clip too",
      "title={k.has_live_clip" in page)
check("the pill tells the third state apart from the other two",
      "draft deleted" in page and "k.has_live_clip" in page)

print("\n%d FAILED" % len(failed) if failed else "\nall ok")
sys.exit(1 if failed else 0)
