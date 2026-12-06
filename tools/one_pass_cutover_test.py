#!/usr/bin/env python3
"""The produce takes the single pass, and can be put back.

It was wired in switched off, because the four-encode path had
produced every clip this course had and a benchmark cannot tell you
whether a clip's two halves land on the same instant of golf. Two
swings were then produced both ways on the real recordings, three
bugs came out of that, and it is on.

`GR_ONE_PASS=0` puts a deployment back on four encodes, and nothing
else has to change for that to work. That is what this file is
mostly about.

WHAT THIS CHECKS is the wiring, which is the part that cannot be
benchmarked: that the legacy path is still reachable and complete,
that the two cannot both create a clip row, that every stage the
single pass replaces is guarded rather than deleted, and that a
decline falls through rather than raising.

WHAT IT CANNOT CHECK is a produced clip, which needs a database and
real footage. That is what the comparison mode is for.

    python3 tools/one_pass_cutover_test.py
"""
import ast
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
ADMIN = ROOT / "backend/app/routers/admin.py"

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
SRC = ADMIN.read_text()
import app.routers.admin as A  # noqa: E402
from app.services import onepass as OP  # noqa: E402

# ── 1. ON, WITH A WAY BACK ──────────────────────────────────────────
#
# THE WAY BACK IS THE PART THAT MATTERS NOW. Being on is one line;
# being able to go back without a deploy is the thing that makes
# being on reasonable, so every spelling of off is checked and the
# unset case is checked as being ON rather than as being absent.
_old = os.environ.pop("GR_ONE_PASS", None)
try:
    import importlib
    importlib.reload(OP)
    ok_("the single pass runs unless a deployment says otherwise",
        OP.enabled())
    for _v in ("1", "true", "yes", "on"):
        os.environ["GR_ONE_PASS"] = _v
        importlib.reload(OP)
        ok_("...and GR_ONE_PASS=%s asks for it too" % _v, OP.enabled())
    for _v in ("0", "off", "false", "no", ""):
        os.environ["GR_ONE_PASS"] = _v
        importlib.reload(OP)
        ok_("...while GR_ONE_PASS=%r puts it back on four encodes" % _v,
            not OP.enabled())
finally:
    os.environ.pop("GR_ONE_PASS", None)
    if _old is not None:
        os.environ["GR_ONE_PASS"] = _old
    import importlib
    importlib.reload(OP)

# ── 2. THE HELPERS EXIST AND DECLINE SAFELY ─────────────────────────
for _n in ("_d3_one_pass", "_d3_one_pass_at", "_d3_one_pass_sane"):
    ok_("%s is wired in" % _n, callable(getattr(A, _n, None)))
# A PATH THAT RAISES CANNOT BE FALLEN BACK FROM, so neither does.
_r = A._d3_one_pass(db=None, row=None, slot=0, src_path="/nope", 
                    green_path=None, t0=0, tee_video_dur=1, g0=0,
                    green_sec=0, fps=60, src_w=1920, src_h=1080, pts=[],
                    ball=None, rest_f=0, target_xy=None, target_frame=None,
                    apex_lift=0, apex_at=0.5, comet_points=None,
                    comet_first_frame=0, final="/tmp/x.mp4", audio_at=0,
                    hole=1, course_name="x", par=4, yardage=100,
                    player_name="x", plate_text=None, plate_rest_at=None,
                    tail_dir="/tmp")
ok_("a swing with no flight declines rather than raising",
    _r.get("ok") is not True and bool(_r.get("why")), str(_r)[:120])
ok_("...and says how long it spent finding that out",
    "attempt_sec" in _r)
ok_("a clip that cannot be probed is not called sane",
    A._d3_one_pass_sane("/nope/none.mp4", {}, 60.0) is False)

# ── 3. EVERY STAGE IT REPLACES IS GUARDED, NOT DELETED ──────────────
#
# The legacy path is what runs today and what runs on any decline, so
# it has to still be all there.
for _what, _needle in (
    ("the tracer render", "_rv = render_tracer_video("),
    ("the green cut", "if not cut_segment("),
    ("the composite", "if not splice_impact_clip("),
    ("the intro overlay", "apply_intro_overlay_inplace("),
    ("the distance plate", "_apply_distance_plate("),
):
    ok_("%s is still in the produce" % _what, _needle in SRC)
for _what, _needle in (
    ("the tracer render", "            elif pts:"),
    ("the green half", "if green_path is not None and not _op_ok:"),
    ("the plate and the overlay", "            if not _op_ok:"),
):
    ok_("%s only runs when the single pass did not" % _what, _needle in SRC)

# ── 4. ONE CLIP ROW PER SWING, WHICHEVER PATH RAN ───────────────────
#
# The single pass needs the row BEFORE it encodes, because the left
# intro panel carries the player's name and the panels are overlays
# in the same filtergraph. A second row here would be a duplicate
# clip for one swing, which is the failure the cuts column exists to
# make visible.
ok_("the legacy path adopts a row the single pass already made",
    "if clip is None:" in SRC)
# COUNTED INSIDE THE TWO FUNCTIONS INVOLVED, not over the file: other
# produce paths in this module build their own rows and are none of
# this cutover's business. A file-wide count said five and proved
# nothing about either of them.
_tree0 = ast.parse(SRC)


def _rows_in(fname):
    _f = next((n for n in ast.walk(_tree0)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
               and n.name == fname), None)
    if _f is None:
        return None
    return len([n for n in ast.walk(_f)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "VideoClip"])


ok_("the single pass builds the row it needs for the name",
    _rows_in("_d3_one_pass_at") == 1, str(_rows_in("_d3_one_pass_at")))
ok_("...and the legacy path builds at most the one it is missing",
    _rows_in("_d3_fast_produce") == 1, str(_rows_in("_d3_fast_produce")))

# ── 5. THE OUTPUT PATH IS SETTLED BEFORE EITHER PIPELINE ────────────
#
# THE BUG THIS CAUGHT. `final` was worked out after the tracer
# render, which is fine for a path that writes it last and a
# NameError for one that writes it first.
_tree = ast.parse(SRC)
_fn = next(n for n in ast.walk(_tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
           and n.name == "_d3_fast_produce")
_final_at = [n.lineno for n in ast.walk(_fn)
             if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "final"
                     for t in n.targets)]
_call_at = [n.lineno for n in ast.walk(_fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id == "_d3_one_pass_at"]
ok_("the produce calls the single pass once", len(_call_at) == 1,
    str(_call_at))
ok_("...after the output path is known",
    bool(_final_at) and min(_final_at) < min(_call_at),
    "final at %s, call at %s" % (_final_at, _call_at))

# ── 6. WHICH PIPELINE RAN IS ON THE RECORD ──────────────────────────
#
# A fallback nobody can see is a performance change nobody can
# measure and a regression nobody can attribute.
ok_("the report says which pipeline produced each swing",
    'out.setdefault("pipeline", {})' in SRC)
ok_("...and a fallback is logged with its reason",
    "falling back to the legacy" in SRC)
ok_("...and with what the failed attempt cost",
    'get("attempt_sec"' in SRC)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
