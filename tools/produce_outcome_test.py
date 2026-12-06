#!/usr/bin/env python3
"""A produce that fails must not look like one that worked.

IT STOPS THE SAME WAY. The job sets `running=False`, puts "failed" in
the stage and the reason in `error`, and none of that reached the
page: `flow_status` passed on the stage and the counter WHILE RUNNING
and nothing at all once it stopped. So the watch saw the work end,
claimed nothing -- there was nothing to claim -- reloaded a column
that had not changed, and printed "produced."

What the operator saw was the notice disappear and no clip anywhere,
with the reason sitting in a dict two functions away. That is the
worst shape a failure can take: it reads as a result.

AND "WHAT TAKES SO LONG?" HAD NO ANSWER EITHER. Every ffmpeg and
render helper is wrapped in a timer, and every other produce path
resets the clock and keeps the breakdown. This one -- the one an
operator runs by hand and waits five minutes on -- threw it away.

    python3 tools/produce_outcome_test.py
"""
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402
import app.routers.production_flow as F  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


def clear():
    with A._debugx_lock:
        A._debugx_state.clear()


print(__doc__.strip().splitlines()[0])

print("\n1. a failed produce says so")
clear()
A._debugx_set("produce", 1762, running=False, stage="failed",
              error="no swing with a flight to produce")
st = F.flow_status(1762)
check("the page is told it failed", st.get("produce_failed"))
check("...with the reason", st.get("produce_error"),
      "no swing with a flight to produce")
check("...and is not told it is running",
      bool(st.get("produce_running")), False)
check("...nor that the FLOW is", bool(st.get("running")), False)
check("...and nothing is busy, so the watch ends",
      bool(st.get("busy")), False)

print("\n2. a produce still going is not a failure")
clear()
A._debugx_set("produce", 1762, running=True, stage="Rendering the clip",
              error=None)
st = F.flow_status(1762)
check("not failed", bool(st.get("produce_failed")), False)
check("...and busy, so the watch keeps asking", st.get("busy"))
check("...with the stage to show", st.get("produce_stage"),
      "Rendering the clip")

print("\n3. a produce that finished cleanly is not a failure either")
clear()
A._debugx_set("produce", 1762, running=False, stage="done", error=None)
st = F.flow_status(1762)
check("not failed", bool(st.get("produce_failed")), False)
check("...and no error invented", st.get("produce_error"), None)
# THE LAST STAGE SURVIVES THE RUN. "done" and "failed" are the two
# things worth knowing after the fact, and the live stage field is
# deliberately blanked when nothing is running.
check("the last stage is still readable",
      st.get("produce_last_stage"), "done")
check("...while the live one is blank", st.get("produce_stage"), None)
clear()

print("\n4. and the page acts on it")
page = (ROOT / "frontend" / "src" / "pages"
        / "AdminProductionFlow.jsx").read_text()
check("the watch checks before it claims",
      "if (st?.produce_failed) {" in page)
check("...says what failed and why",
      "the produce failed — " in page and "st.produce_error" in page)
# AND DOES NOT LEAVE THE PAGE CLAIMING SOMETHING IS COMING.
check("...drops the producing tile", "setProducingCut(null);" in page)
check("...and takes the recording off the adoption list",
      "adopting.current.delete(uploadId);" in page)
check("...and says nothing was written",
      "Nothing was written" in page)
# A RUN THAT WROTE NOTHING AND FAILED NOTHING IS STILL NOT "produced."
check("an empty success is not reported as a clip",
      "No new clip arrived" in page)

print("\n5. where the time went is measured, not guessed")
job = inspect.getsource(A.run_wizard_produce_job)
check("the clock is reset for this run", "_pt_reset()" in job)
check("...and the breakdown kept on the row",
      "_keep_produce_report(db, upload_id, {" in job)
check("...with seconds", '"phases": _secs,' in job)
# SECONDS AND COUNTS ANSWER DIFFERENT QUESTIONS. 62s of overlay is a
# mystery; 62s over six calls on three clips names an encode that is
# happening twice per clip.
check("...and call counts", '"phase_calls"' in job)
check("...and what was not a timed helper", '"untimed_sec"' in job)
# WAITING IS NOT WORKING. One clip is built at a time site-wide, so a
# produce behind another can sit for minutes doing nothing -- a
# different problem from a slow encode, wanting a different fix.
# IT MOVED, AND IT IS MEASURED FROM A BETTER PLACE. Save used to
# start a thread and time the wait from the moment the thread was
# created; it now writes a durable queue record and a drain worker
# picks it up, so the wait is measured from `enqueued_at` -- the
# instant the operator pressed Save -- and survives a restart along
# with the record. Checked where it happens rather than by the line
# it used to be written on.
_runner = inspect.getsource(A._pq_run_one)
check("the queue wait is still measured",
      "_produce_clock.queued_sec" in _runner)
check("...from when the operator pressed Save, not when a thread started",
      "_q_mono(rec)" in _runner)
check("...and `enqueued_at` is what that reads",
      "enqueued_at" in inspect.getsource(A._q_mono))
check("...and reported", '"queued_sec": getattr(_produce_clock' in job)
# `n_clips`, NOT `clips`: the panel reads `rep.clips` as a LIST and
# maps over it, so a count under that name is a TypeError in the one
# place an operator goes to find out what went wrong.
check("the count does not collide with the panel's clip list",
      '"n_clips": _n_ok,' in job and '"clips": _n_ok,' not in job)

print("\n6. and the panel shows it")
prod = (ROOT / "frontend" / "src" / "pages"
        / "AdminProduction.jsx").read_text()
check("there is a breakdown block", "Where the time went" in prod)
check("...only when there is something to show",
      "rep?.phases && Object.keys(rep.phases).length > 0" in prod)
check("...with the call count beside the seconds",
      "rep.phase_calls?.[k] ?? 1" in prod)
check("...and the waiting called what it is",
      "waiting its turn" in prod)
check("Fragment is imported for it", "Component, Fragment," in prod)

print("\n7. the preview overlay cannot cancel the clip")
prodsrc = prod
# THE LOG FROM 1762, TWICE OVER:
#   [POST] 499 .../1762/render-tracer-fast responseTimeMS=300013
# 300,013ms is the CLIENT's own five-minute abort. `saveAndClose`
# awaited that call bare, so when it did not come back the save threw
# and `wizardProduce` -- the call that actually writes the clip -- was
# never made. Five minutes of waiting, no clip, and no error anywhere
# the operator was looking.
check("the render is not awaited bare any more",
      "const fast = teeChanged\n        ? await api.renderWizardTracerFast"
      in prodsrc, False)
check("...it is caught", "fast = fallbackFast;" in prodsrc
      and "} catch (e) {" in prodsrc)
check("...and says so on the line being watched",
      "the preview overlay could not be rendered" in prodsrc)
check("...then produces anyway",
      prodsrc.index("producing the clip anyway")
      < prodsrc.index("await api.wizardProduce("))
# AND THE WORK JUST PLOTTED SURVIVES IT. The produce builds its
# flight from the MERGED track the preview hands back, so falling
# back to the saved one would quietly produce the old line.
check("the fallback merges the overrides in",
      "const mergedTrack = (() => {" in prodsrc)
check("...dropping what was cleared",
      "for (const f of cleared) byFrame.delete(Number(f));" in prodsrc)
check("...and the fallback uses it, not the saved track",
      "ball_track_frames: mergedTrack," in prodsrc)
# NINETY SECONDS, NOT FIVE MINUTES: this is a preview, and the
# produce draws its own tracer from the same points.
api_js = (ROOT / "frontend" / "src" / "api.js").read_text()
check("the wait is bounded to something a person will sit through",
      "timeoutMs: 90_000," in api_js)
check("...and not the five minutes that timed out",
      "timeoutMs: 5 * 60_000,\n    }),\n  finalizeWizardVideo" in api_js,
      False)

print("\n8. and the clip is not drawn twice")
# MEASURED, FROM THE PANEL THIS ADDED: 114.1s and 162.0s for one
# clip, against a wall clock of about 210s from Save & close. The
# gap, and most of the rest, was work that did not need doing.
#
# THE TRACER WAS RENDERED TWICE. The preview render draws the overlay
# across the clip (39-51s of those runs), and the produce then draws
# its own from the SAME points and overwrites the preview's
# `tracer_url` when it lands. It used to matter -- this path was
# render-tracer-fast, then finalize, then commit-clip, and finalize
# composited what the preview made. It has been one call to the
# produce for a while, and nothing composites it now.
check("the preview render is off", "const PRODUCE_PREVIEW_RENDER = false;"
      in prod)
check("...and the call is behind that switch",
      "if (PRODUCE_PREVIEW_RENDER && teeChanged) {" in prod)
# THE MERGE IT WAS FETCHED FOR IS DONE HERE INSTEAD. Same base track,
# same frames cleared, same last-write-per-frame.
check("...so the produce still gets the plotted track",
      "ball_track_frames: mergedTrack," in prod)

# AND THE CUT STOPS COSTING WHAT THE SWING'S POSITION COSTS. `-ss`
# after `-i` decodes from the start of the file: 91.1s in one of
# those runs for ONE call, 32.9s in the other, the difference being
# how far into the round the swing was. `cut_segment` has had the
# two-stage seek that fixes it for a while and the produce never
# passed it.
admin_src = inspect.getsource(A)
# BY THE CALL, NOT BY A COUNT. This asserted the string appeared
# exactly twice, so the comparison diagnostic cutting its legacy
# side the same way the produce does -- which is the whole point of
# it being a comparison -- read as the pad having been lost. What
# this section is about is that no accurate cut in the produce
# decodes from the start of the recording.
import ast as _ast  # noqa: E402

_t = _ast.parse(admin_src)


def _unpadded(fname):
    _f = next((n for n in _ast.walk(_t)
               if isinstance(n, _ast.FunctionDef) and n.name == fname), None)
    if _f is None:
        return "no such function"
    out = []
    for n in _ast.walk(_f):
        if (isinstance(n, _ast.Call) and isinstance(n.func, _ast.Name)
                and n.func.id == "cut_segment"):
            kw = {k.arg for k in n.keywords}
            # A `fast=True` cut is a preview that copies bytes; it
            # seeks cheaply already and has nothing to pad.
            if "seek_pad_sec" not in kw and "fast" not in kw:
                out.append(n.lineno)
    return out


for _fn in ("_d3_fast_produce", "_render_green_comet", "_compare_legacy"):
    check("every accurate cut in %s pads its seek" % _fn,
          _unpadded(_fn), [])
from app.services.video import SEEK_PAD_SEC  # noqa: E402
check("the pad is long enough to clear a GOP", SEEK_PAD_SEC >= 2.0)
# ONE CONSTANT. The manual cutter had its own copy with its own
# comment; two numbers for one decision drift in opposite directions.
import app.routers.production_flow as _F  # noqa: E402
check("...and the hand cutter uses the same one",
      _F.MANUAL_SEEK_PAD_SEC, SEEK_PAD_SEC)

print("\n9. a throw in the wizard does not take the page")
# "THE ADD/EDIT WIZARD JUST WENT AWAY." React unmounts the whole tree
# when a render throws and nothing catches it. The Production page
# has caught this around the same modal for a while; the Production
# Flow page rendered it bare, so a single bad value inside took the
# route with it and left nothing to report.
check("the flow page wraps it", '<Boundary name="Click-to-plot"' in page)
check("...in the same boundary, not a second one",
      "export class Boundary extends Component {" in prod)
check("...and closes it", "</Boundary>" in page)
check("...with a way out that clears the edit",
      "onClose={() => { setEditing(null); setProducingCut(null); }}" in page)

print("\n10. and where the clip went, read back from the database")
# "1 CLIP WRITTEN BY THIS RUN" AND NO CLIP ON EITHER PAGE. That
# sentence is read off a list the run builds as it goes: it says a
# row was created, not that the row survived, not what stage it
# carries, not whether anything stamped it into the flow. Three
# different bugs — deleted after the fact, hidden by a filter, never
# claimed — and from the two columns they look identical.
check("the run reads its clips back",
      '"clip_rows": _clip_audit(db, out, swing=swing_idx),' in job)
check("...from the database, one row at a time",
      "def _clip_row_now(db, _id, swing=None, window=None)" in admin_src)
# WITH THE SLOT IT PRODUCED, which is the only thing that can catch a
# clip filed under another swing: every field on such a row reads
# correct, and the contradiction is between two of them.
check("...knowing which swing the run was for",
      "def _cut_mismatch(swing, cut_swing)" in admin_src)
check("...saying plainly when the row is gone",
      "GONE — the clip was written" in admin_src)
check("...and the fields that decide whether it shows",
      all(f in admin_src for f in ('"stage": _v.stage,',
                                   '"flow_run_at": (_v.flow_run_at',
                                   '"audio_cut_id": _v.audio_cut_id,',
                                   '"hole_number": _v.hole_number,')))
# AFTER THE CLAIM, because the claim is what stamps `flow_run_at` and
# it runs once the job has written its report. Read before it, every
# healthy run would show as unclaimed — a diagnostic that cries wolf
# is worse than none.
check("...and again once the claim has run",
      "_reaudit_clips(int(upload_id))" in admin_src)
check("...overwriting the rows, not appending a second set",
      'rep["clip_rows"] = [' in admin_src)
check("...and never costing the clip it describes",
      "could not re-read the clips for" in admin_src)
# ── THE VERDICT, NOT THE EVIDENCE ──────────────────────────────
# Every field read correct on #1761 and the column still did not
# show it. A field list asks the reader to hold the query in their
# head and spot which predicate it fails; the machine can run them.
# ── THE COLUMN'S OWN QUERY, NOT A COPY OF ITS PREDICATES ───────
#
# It WAS a copy, twice, and twice it said "the column has no reason
# to hide it" about a clip the column was not showing — because a
# copy only tests the filters whoever wrote the copy remembered.
# `flow_clips` IS the column.
check("the column's own query is called",
      "from .production_flow import flow_clips" in admin_src
      and "_scoped = flow_clips(upload_id=" in admin_src)
check("...and not a hand-copy of its filters",
      "VideoClip.flow_run_at.isnot(None))\n              .filter("
      in admin_src, False)
# TWO WAYS, because they fail differently: scoped to the recording
# says whether the ROW is wrong; as the page asks says whether a
# day, a tee box or the page size is excluding it.
check("...scoped to the recording", '_scoped.get("clips")' in admin_src)
check("...and as the page asks it",
      "_page = flow_clips(stage=\"draft\", limit=60, db=db)" in admin_src)
check("...naming the fields the query turns on when the row is wrong",
      "scoped to this recording — stage %r, flow stamp %s, " in admin_src)
check("...and saying which of the two it is otherwise",
      "it is NOT on the page the" in admin_src)
check("...or that nothing hides it",
      "shown: the column's own query returns it" in admin_src)
# AND WHICH SWING THE CUT IS. "cut 136" cannot be checked against a
# column that lists swings, and the two disagreeing — a clip matched
# to a cut whose card still reads NO CLIP — is itself a finding.
check("the cut is named by its swing", "def _cut_swing_of(db, cut_id)"
      in admin_src)
check("...and printed beside its id",
      "(swing ${r.cut_swing})" in prod)
check("the panel prints it", "Where the clip went" in prod)
check("...and the verdict in red when it is hidden",
      'r.column.startsWith("hidden")' in prod)
check("...and which recording the row says it belongs to",
      "recording {r.long_upload_id ?? \"—\"}" in prod)
check("...and names the two it tells apart",
      "was made and not claimed" in prod and "removed after it was written"
      in prod)

print("\n11. a producing tile cannot hide a clip for ever")
# ── WHAT STRANDED #1763 ─────────────────────────────────────────
#
# While `producingCut` is set, the drafts column HIDES that swing's
# tile — deliberately, so a stale draft does not sit beside the bar
# replacing it. Clearing it was the dedicated watch's job, and the
# watch only runs if `poll()` was called: a Save & close whose
# `onDone` never fired, a reload mid-produce, a sleeping tab. The
# flag stayed and the column went on hiding the one swing the
# operator was waiting for, which reads exactly like a clip that was
# never produced — and survived a refresh, because the next produce
# re-armed it.
#
# #1763 passed every filter the column applies ("shown: the column
# has no reason to hide it") and was still not on screen. The server
# was right and the page was hiding it.
check("the producing state is stamped when it is set",
      "const _v = v ? { at: Date.now(), ...v } : v;" in page)
# THE TICK THAT RUNS WHATEVER STARTED THE WORK. `/flow/active` polls
# every recording the site is working on; it knows this one stopped
# even when nothing on this page started it.
check("the active tick clears it when the recording stops",
      "if (_p && !now.has(_p.uploadId)) {" in page)
check("...and claims what the watch would have",
      "api.flowClaimClips(adminPassword, _p.uploadId)" in page)
# AND A FLOOR UNDER BOTH. Past the longest a produce plausibly runs,
# a hidden tile is a lost tile.
check("...and it expires on its own either way",
      "Date.now() - (producingCut.at || 0)) < PRODUCING_MAX_MS" in page)
check("...at a stated limit", "const PRODUCING_MAX_MS = 6 * 60_000;"
      in page)

print("\n12. and the resting glow lets the ball show")
# IT USED TO STAY FOR EVER: the glow came up on the last plotted
# point and sat there for the rest of the clip, covering the thing
# worth seeing — the actual white ball on the actual green — with a
# blue dot a few pixels wide.
gf = (ROOT / "backend/app/services/green_flight.py").read_text()
check("there is a life, not just a fade-in",
      "_REST_LIFE_FRAMES = 10" in gf and "_REST_HOLD_FRAMES = 4" in gf)
check("...it holds before it goes",
      "_out = 1.0 if _age <= _REST_HOLD_FRAMES else max(" in gf)
# LEFT ALONE IS NOW "THE PATCH IS NONE". The drawing moved into
# `_comet_patch` so the layer renderer and the video renderer share
# one definition of the comet; a frame with nothing on it returns None
# and the caller writes it untouched, where it used to `continue`.
check("...and the frames after it are left alone",
      "if _in <= 0.0:" in gf and "            return None" in gf)
check("...which is the same answer the layer gets",
      "_comet_patch(first_frame + i" in gf
      or "_comet_patch(f, by_frame" in gf)
# THE ARITHMETIC, not the constants: up by the fade, full at the
# hold, nothing by the life.
import importlib  # noqa: E402
_gfm = importlib.import_module("app.services.green_flight")


def _alpha(age):
    _in = min(1.0, age / max(1.0, _gfm._REST_FADE_FRAMES))
    _out = (1.0 if age <= _gfm._REST_HOLD_FRAMES else max(
        0.0, 1.0 - (age - _gfm._REST_HOLD_FRAMES)
        / max(1.0, _gfm._REST_LIFE_FRAMES - _gfm._REST_HOLD_FRAMES)))
    return round(_in * _out, 3)


check("it starts from nothing", _alpha(0), 0.0)
check("...is full at the hold", _alpha(_gfm._REST_HOLD_FRAMES), 1.0)
check("...and is gone by ten frames", _alpha(10), 0.0)
check("...and stays gone", _alpha(40), 0.0)

print("\n" + ("all ok" if not FAILED
               else "%d FAILED:\n  %s" % (len(FAILED), "\n  ".join(FAILED))))
sys.exit(1 if FAILED else 0)
