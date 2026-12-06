"""Where the time went, per swing, without the numbers lying.

A BREAKDOWN THAT SUMS PAST THE CLOCK IS NOT A BREAKDOWN. Two things
in this report are nested rather than additive, and both were easy
to get wrong:

  * `draw_sec` and `pipe_sec` are the feeder threads. They run
    INSIDE the encode window, concurrently with it. Adding them
    beside `encode_sec` would push the buckets past the wall clock,
    drive the unattributed remainder to zero, and make a slow
    produce look fully explained.

  * A swing that fell back reported the one-pass's `attempt_sec` as
    its cost -- 0.3s for a swing that then spent forty seconds on
    four encodes. The number was real and it answered a question
    nobody asked.

So a swing's `seconds` is now a gap between two clock readings
taken around its iteration, whichever pipeline produced it, and the
attempt is reported beside it under its own name.

`unattributed_sec` is the point of the whole report: it is the part
nothing is measuring, and it is the only honest answer to "what is
the rest of it doing".
"""
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
ADMIN = (ROOT / "backend/app/routers/admin.py").read_text()

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
import app.routers.admin as A  # noqa: E402

_tree = ast.parse(ADMIN)


def _src(name):
    f = next((n for n in ast.walk(_tree)
              if isinstance(n, ast.FunctionDef) and n.name == name), None)
    return ast.unparse(f) if f else ""


# ── 1. THE CONCURRENT WORK IS NOT ADDED TO THE CLOCK ────────────────
_op = _src("_d3_one_pass_at")
ok_("the one-pass folds its sequential stages into the produce clock",
    '_pt_add' in _op and "one-pass encode" in _op)
ok_("...and does NOT add the feeder threads beside them",
    "_pt_add('draw_sec'" not in _op and '"draw_sec", ' not in _op
    and "('draw_sec'" not in _op)
for _k in ("panel_sec", "layer_plan_sec", "encode_sec"):
    ok_("...%s is one of the three that are sequential" % _k, _k in _op)

# ── 2. THE REPORT'S ARITHMETIC ──────────────────────────────────────
A._pt_reset()
A._pt_add("one-pass encode", 12.5)
A._pt_add("one-pass encode", 11.0)
A._pt_add("legacy splice", 18.0)
A._pt_add("database", 0.1)
OUT = {"upload_id": 2076, "pipeline": {
    "0": {"used": "one-pass", "ok": True, "seconds": 12.9, "cache": "hit",
          "style": "broadcast-orange", "layers": 2,
          "ffmpeg_invocations": 1, "encoder_outputs": 1,
          "out_bytes": 4_210_000, "draw_sec": 1.9, "pipe_sec": 0.7,
          "comet_source": "searched", "comet_points": 31},
    "1": {"used": "legacy", "ok": False, "attempt_sec": 0.3,
          "why": "the tracer geometry declined"},
}}
B = A._produce_timing_report(OUT, 60.0,
                             marks=[(0, 0.0), (1, 13.0), (None, 58.0)])

ok_("the block lands on the produce result", OUT.get("timing") is B)
ok_("the phases never sum past the wall clock",
    sum(B["phases"].values()) <= B["total_sec"],
    "%.1f against %.1f" % (sum(B["phases"].values()), B["total_sec"]))
ok_("the unattributed time is exactly the rest",
    abs(B["unattributed_sec"]
        - (B["total_sec"] - sum(B["phases"].values()))) < 1e-6,
    str(B["unattributed_sec"]))
ok_("...and it is not quietly zero when things are unmeasured",
    B["unattributed_sec"] > 0, str(B["unattributed_sec"]))
ok_("a bucket entered twice is counted twice",
    B["phase_calls"]["one-pass encode"] == 2
    and B["phases"]["one-pass encode"] == 23.5,
    str(B["phases"].get("one-pass encode")))

_s0, _s1 = B["swings"]
# ── 3. EACH SWING'S OWN WALL TIME ───────────────────────────────────
ok_("the fast swing's seconds is the gap around its iteration",
    _s0["seconds"] == 13.0, str(_s0["seconds"]))
ok_("the fallback's seconds is what the fallback actually cost",
    _s1["seconds"] == 45.0, str(_s1["seconds"]))
ok_("...and NOT the one-pass's attempt, which is 0.3",
    _s1["seconds"] != 0.3)
ok_("...which is reported beside it under its own name",
    _s1["one_pass_attempt_sec"] == 0.3, str(_s1["one_pass_attempt_sec"]))
ok_("a swing that did not fall back has no attempt time",
    _s0["one_pass_attempt_sec"] is None)
ok_("every fallback says why", bool(_s1["fell_back_because"]),
    str(_s1["fell_back_because"]))
ok_("...and a success does not pretend to have a reason",
    _s0["fell_back_because"] is None)
ok_("the swings' own seconds do not exceed the run",
    sum(r["seconds"] or 0 for r in B["swings"]) <= B["total_sec"])

# ── 4. THE NESTED BLOCK SAYS IT IS NESTED ───────────────────────────
_ins = _s0["inside_encode"]
ok_("the feeder threads are reported", _ins is not None)
ok_("...as nested within the encode, in words",
    "concurrent" in (_ins or {}).get("_note", ""),
    str((_ins or {}).get("_note")))
ok_("...and a swing with no encode of its own has none",
    _s1["inside_encode"] is None)
ok_("the block says what sums and what does not",
    "sequential" in B["_note"] and "nested" in B["_note"])

# ── 5. WHICH LINE WAS DRAWN ─────────────────────────────────────────
#
# The styles do not cost the same, so a timing report that does not
# name the style cannot be compared against another day's.
ok_("the style is on the record beside the seconds",
    _s0["style"] == "broadcast-orange")
ok_("the single pass records the style it drew",
    'rep["style"]' in _src("_d3_one_pass")
    or "rep['style']" in _src("_d3_one_pass"))

# ── 6. AND THE PRODUCE ACTUALLY CALLS IT ────────────────────────────
_fp = _src("_d3_fast_produce")
ok_("every produce writes the report, not just a Debug3 run",
    "_produce_timing_report" in _fp)
ok_("...and marks each swing as it starts",
    "_swing_marks.append" in _fp)
ok_("...with a final mark so the last swing has an end",
    _fp.count("_swing_marks.append") >= 2)
ok_("a broken report never costs the produce",
    "produce timing report failed" in _fp)

# ── 7. THE FIVE A BASELINE NEEDS ────────────────────────────────────
#
# "26.9 seconds" is not a baseline. The same clip on a cache hit, on
# a miss, and on a box that held us off the CPU for a third of it are
# three different numbers, and until these reached the screen they
# were indistinguishable. Four of the five were already being
# computed and read by nobody, which is the version of this mistake
# that is hardest to notice.
for _k in ("cache", "encoder_outputs", "out_duration_sec", "speed_x",
           "throttle"):
    ok_("the report carries %s" % _k, _k in _s0, str(sorted(_s0)))
ok_("the duration is the one PROBED off the file",
    "out_duration_sec" in _src("_d3_one_pass_sane"))
ok_("the encode's speed is measured, not scraped from a log",
    "speed_x" in (ROOT / "backend/app/services/onepass.py").read_text())
ok_("...and CPU throttling is read from the cgroup counters",
    "throttle_stat" in (ROOT / "backend/app/services/cpu.py").read_text())
# A MISSING MEASUREMENT IS NOT A MEASURED ZERO.
from app.services import cpu as _cpu_t  # noqa: E402

ok_("a throttle delta with nothing to compare against is None",
    _cpu_t.throttled_since(None, 10.0) is None)
# THE "NOW" READ HAS TO BE FAKED TOO. A delta against the real
# counters on a machine with none is zero, which is a test that
# passes on an empty measurement -- the shape this file exists to
# catch elsewhere.
_before = {"nr_periods": 0, "nr_throttled": 0, "throttled_sec": 0.0,
           "cpu_sec": 0.0}
_after = {"nr_periods": 100, "nr_throttled": 4, "throttled_sec": 2.0,
          "cpu_sec": 9.0}
_real_stat, _real_quota = _cpu_t.throttle_stat, _cpu_t.cgroup_quota
try:
    _cpu_t.throttle_stat = lambda: _after
    _cpu_t.cgroup_quota = lambda: 1.0
    _d = _cpu_t.throttled_since(_before, 10.0)
finally:
    _cpu_t.throttle_stat, _cpu_t.cgroup_quota = _real_stat, _real_quota
# WHAT IT REPORTS NOW, after 299.4% proved the old shape wrong:
# throttling as a share of PERIODS (how often the ceiling was hit),
# the cumulative seconds named as cumulative, and utilisation as the
# share of the quota that became work.
ok_("...and a real one reports how often the ceiling was hit",
    _d is not None and _d["throttled_pct_of_periods"] == 4.0, str(_d))
ok_("...the cumulative seconds, labelled as cumulative",
    _d is not None and _d["throttled_sec_cumulative"] == 2.0, str(_d))
ok_("...and never a percentage that can exceed 100 of the wall clock",
    "throttled_pct" not in (_d or {}), str(_d))
# THE EFFICIENCY NUMBER, which is the one that answers "is the quota
# hurting us". 9 CPU-seconds out of 10 available on a 1-core quota.
ok_("...and what share of the quota became work",
    _d is not None and _d["utilisation_pct"] == 90.0, str(_d))

# ── 8. AND THE PANEL SHOWS THEM ─────────────────────────────────────
_PAGE = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
for _needle, _what in (("clean composite ", "the cache state"),
                       ("encoder output", "the encoder outputs"),
                       ("of video", "the output duration"),
                       ("real time", "the encode speed"),
                       ("throttled, cumulative across", "the throttling"),
                       # Contiguous in the source: the quota phrase
                       # is split across JSX lines and greps as absent.
                       ("converted into work", "the utilisation"),
                       ("CPU period", "the period count"),
                       ("ffmpeg threads: asked for", "the thread count"),
                       ("· {sw.style}", "the tracer style")):
    ok_("the report shows %s" % _what, _needle in _PAGE, _needle)
ok_("...and says when throttling could not be measured at all",
    "not measurable on this host" in _PAGE)
# ONE NUMBERING. The header printed the raw slot while every card on
# the flow page prints `idx + 1`, so one produce was swing 1000 in
# the header and swing 1001 on the clip it made.
# ONE HELPER, NOT THREE `+ 1`s. I fixed one of the three places
# this happens, pinned the literal I had just written, and shipped
# it as fixed -- the header was a different line in a different
# component and went on reading "swing 1000" next to a clip that
# read 1001. Pinning the text I wrote proves only that I wrote it.
ok_("there is one definition of the display swing number",
    "const swingNo = " in _PAGE)
# WORD BOUNDARIES, because `rep.swings` and `rep.swing_steps` are
# collections rather than numbers and matched a bare substring.
import re as _re  # noqa: E402

_pat = _re.compile(r"\b(?:rep\.swing|row\.swing|sw\.slot|"
                   r"r\.produced_for_swing)\b(?![\w_])")
# A REACT KEY IS IDENTITY, NOT DISPLAY, and belongs on the raw
# slot: it is never read by a person and must not change because
# the numbering convention did.
_raw = [ln.strip() for ln in _PAGE.splitlines()
        if _pat.search(ln) and "swingNo(" not in ln
        and "key={" not in ln
        and not ln.strip().startswith(("*", "//"))]
ok_("...and every swing a produce report prints goes through it",
    not _raw, str(_raw[:3]))

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
