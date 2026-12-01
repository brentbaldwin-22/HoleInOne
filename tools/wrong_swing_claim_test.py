#!/usr/bin/env python3
"""A guess does not get to overrule a refusal.

RECORDING 1910, SWING 1. The operator produced it over and over. Each
run reported "1 clip written by this run · swing 0", the clip existed,
it was a draft, on the right hole, on the right recording, and the
Draft produced column's own query returned it -- and swing 1's card
read NO CLIP every time, and the draft count never moved.

The clip was on swing 3's cut.

`link_produced_cut` knows the slot the produce ran and checks it
against the cut's peak. The two had drifted apart on 1910, so it
refused to link -- correctly, and by design: a clip labelled with
another swing's tee box and time reads exactly like a correct answer.
Then `_claim_clips` ran, matched the clip to whichever cut window its
start second fell inside, and named a swing anyway. After the one
function qualified to judge it had said no.

`_one_clip_per_cut` finished the job: two clips now shared cut 136, so
it removed the older one -- swing 3's real draft -- as superseded. The
column kept showing three cuts and two drafts, the tile labelled swing
3 was playing swing 1's shot, and nothing anywhere said so.

    python3 tools/wrong_swing_claim_test.py
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402
import app.routers.production_flow as F  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


BASE = datetime(2026, 11, 30, 15, 0, 0)


class Clip:
    def __init__(self, off, cut=None, stamped=False):
        self.id = 1765
        self.captured_at = BASE + timedelta(seconds=off)
        self.audio_cut_id = cut
        self.flow_run_at = BASE if stamped else None


class Row:
    id = 1910
    base_captured_at = BASE


class FakeDB:
    """Only what `_claim_clips` asks of it."""

    def __init__(self, clips):
        self.clips = clips
        self.committed = False

    def query(self, _model):
        return self

    def filter(self, *a, **k):
        return self

    def all(self):
        return self.clips

    def get(self, _model, _id):
        return None

    def commit(self):
        self.committed = True

    def rollback(self):
        pass


# Swing 1's window is 10..22; swing 3's is 95..107. The clip was
# produced for swing 1 but its start second lands in swing 3's window,
# which is the drift that made the guard refuse in the first place.
CUTS = [{"id": 134, "start_sec": 10.0, "end_sec": 22.0},
        {"id": 135, "start_sec": 50.0, "end_sec": 62.0},
        {"id": 136, "start_sec": 95.0, "end_sec": 107.0}]

print(__doc__.strip().splitlines()[0])

print("\n1. the time match still works as it always did")
# NOT CHANGED. Refusing to re-match a judged clip looked like the fix
# and broke `one_draft_per_swing`, which documents real behaviour: a
# re-produced swing's older draft is superseded through exactly this
# match. The story that justified the change -- a clip cut from swing
# 1's footage and filed under swing 3 -- is one of two that fit the
# evidence, and the other needs the opposite fix. So nothing is
# changed until a run says which.
c = Clip(off=96.0)
F._claim_clips(FakeDB([c]), Row(), CUTS)
check("a clip with no cut is matched by its time", c.audio_cut_id, 136)
check("and stamped into the flow", c.flow_run_at is not None)
c = Clip(off=96.0, cut=134)
F._claim_clips(FakeDB([c]), Row(), CUTS)
check("a clip already on a cut is never moved", c.audio_cut_id, 134)

print("\n2. a refusal is written where the operator looks")
src = __import__("inspect").getsource(F.link_produced_cut)
_refusal = src.split("NOT linking")[1]
check("the reason lands on the swing's own cut card",
      "k.produce_error" in _refusal)
check("...naming both seconds that disagree",
      "peak_time_sec" in _refusal and "start_sec" in _refusal)
check("...and not claiming the clip went unfiled",
      "left unlabelled" not in _refusal)
check("a later success clears it", "k.produce_error = None" in src)

print("\n3. the audit says WRONG SWING instead of listing fields")
check("slot 0 on swing 3's cut is named",
      (A._cut_mismatch(0, 3) or "").startswith("WRONG SWING"))
check("and says which swing goes empty", "swing 1 stays empty"
      in (A._cut_mismatch(0, 3) or ""))
# AND DOES NOT ASSERT THE WRONG CAUSE. The first version of this
# message said the clip "is attached to" the wrong cut as though the
# filing were the error. On #1910 the filing was correct and the
# FOOTAGE was wrong -- the wizard opened swing 1 on a saved plot from
# the third swing -- so the line points at the window comparison
# instead of naming a culprit.
check("...without blaming the filing",
      "USUALLY THE FILING IS RIGHT" in (A._cut_mismatch(0, 3) or ""))
check("and that the other swing's draft is destroyed",
      "superseded" in (A._cut_mismatch(0, 3) or ""))
check("slot 0 on swing 1's cut is silent", A._cut_mismatch(0, 1), None)
check("an unlinked clip is not accused", A._cut_mismatch(0, None), None)
check("neither is a run that recorded no slot",
      A._cut_mismatch(None, 3), None)

print("\n4. an unfiled clip is counted as STATE, not as this pass")
import inspect as _i  # noqa: E402
_cl = _i.getsource(F.claim_produced_clips) + _i.getsource(F.flow_claim) \
    if hasattr(F, "flow_claim") else _i.getsource(F.claim_produced_clips)
check("the claim reports it", '"unplaced"' in _cl)
_u = _i.getsource(F._unplaced_clips)
check("...counting stamped clips with no cut",
      "flow_run_at.isnot(None)" in _u and "audio_cut_id.is_(None)" in _u)
_pg = (ROOT / "frontend/src/pages/AdminProductionFlow.jsx").read_text()
check("the page reads the count as well as `claimed`",
      "_c.unplaced" in _pg and "_c.matched === 0 && _c.claimed" in _pg)
check("...and points at the cut card for the reason",
      "own cut card says why" in _pg)

print("\n5. the two seconds that say WHICH bug it is")
# A clip on the wrong swing's cut was either cut from the right
# footage and filed wrong, or cut from the wrong footage and filed
# right. Opposite fixes; identical from the column.
check("the run's own window reaches the row",
      "window=c.get(\"tee_window_sec\")" in
      (ROOT / "backend/app/routers/admin.py").read_text())
check("...and survives the re-read after the claim",
      'window=r.get("produced_from_sec")' in
      (ROOT / "backend/app/routers/admin.py").read_text())
check("the slot's own strike is looked up by (recording, slot)",
      "_K.idx == int(swing)" in _i.getsource(A._slot_cut_peak))
_panel = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
check("the panel prints both", "r.produced_from_sec" in _panel
      and "r.slot_cut_peak_sec" in _panel)
check("...and names the verdict rather than the numbers alone",
      "another swing's seconds" in _panel
      and "only the filing is wrong" in _panel)

print("\n5b. the panel prints the mismatch")
_jsx = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
check("the wrong-swing line is rendered", "r.cut_mismatch" in _jsx)
check("in the error colour", 'r.cut_mismatch && (\n                      <div '
      'className="err-text"' in _jsx)

print("\n6. the slot reaches the audit from both passes")
import inspect  # noqa: E402
check("the report's audit is given the run's slot",
      "swing=swing_idx" in inspect.getsource(A.produce_from_ascents)
      if hasattr(A, "produce_from_ascents") else
      "_clip_audit(db, out, swing=swing_idx)" in
      (ROOT / "backend/app/routers/admin.py").read_text())
check("and so is the re-read after the claim",
      "swing=_sw" in inspect.getsource(A._reaudit_clips))

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
