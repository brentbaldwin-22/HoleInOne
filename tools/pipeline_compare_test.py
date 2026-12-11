#!/usr/bin/env python3
"""The comparison writes nothing and does not pass inputs off as proof.

`GR_ONE_PASS` is off because the four-encode path has produced every
clip this course has and the single pass has produced none. This is
how somebody looks at both clips before deciding, so the two things
it must not do are overwrite production state and flatter itself.

    python3 tools/pipeline_compare_test.py
"""
import ast
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
ADMIN = (ROOT / "backend/app/routers/admin.py").read_text()
PAGE = (ROOT / "frontend/src/pages/AdminProductionFlow.jsx").read_text()

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
from app.services import pipeline_compare as C  # noqa: E402

# ── 1. IT WRITES NOTHING ────────────────────────────────────────────
#
# The endpoint's own body, by the AST: no row created, no commit, no
# participant matched, no status moved. A diagnostic that quietly
# changed production state would be worse than no diagnostic.
_tree = ast.parse(ADMIN)
_fn = next(n for n in ast.walk(_tree)
           if isinstance(n, ast.FunctionDef) and n.name == "compare_pipelines")
_calls = {n.func.id for n in ast.walk(_fn)
          if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
_attrs = {n.func.attr for n in ast.walk(_fn)
          if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
for _bad in ("VideoClip", "match_clip", "link_produced_cut"):
    ok_("it never calls %s" % _bad, _bad not in _calls)
for _bad in ("commit", "add", "flush", "delete"):
    ok_("it never calls db.%s" % _bad, _bad not in _attrs,
        "found %s" % _bad)
# BY THE AST, NOT BY SLICING THE TEXT. The first version of this cut
# from "def _compare_inputs" to "def compare_pipelines", which are at
# opposite ends of the module with half of admin.py between them --
# so it reported 52 commits in a function that has none.
def _writes_in(fname):
    _f = next((n for n in ast.walk(_tree)
               if isinstance(n, ast.FunctionDef) and n.name == fname), None)
    if _f is None:
        return None
    return {n.func.attr for n in ast.walk(_f)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and isinstance(n.func.value, ast.Name)
            and n.func.value.id == "db"} & {"add", "commit", "flush",
                                            "delete", "merge"}


for _f in ("_compare_inputs", "_compare_legacy"):
    ok_("%s writes nothing to the database" % _f, _writes_in(_f) == set(),
        str(_writes_in(_f)))

# ── 2. AND IT CANNOT TOUCH THE DRAFT ────────────────────────────────
ok_("both clips go to a directory of their own",
    'COMPARE_DIRNAME = "_compare"' in
    (ROOT / "backend/app/services/pipeline_compare.py").read_text())
ok_("...which is swept", "def sweep(" in
    (ROOT / "backend/app/services/pipeline_compare.py").read_text())
with tempfile.TemporaryDirectory() as _d:
    _c = C.compare_dir(_d)
    _old = _c / "cmp-old.mp4"
    _old.write_bytes(b"0")
    import os
    os.utime(_old, (time.time() - 99 * 3600,) * 2)
    _new = _c / "cmp-new.mp4"
    _new.write_bytes(b"0")
    _keep = Path(_d) / "d3prod-2081-x-0.mp4"
    _keep.write_bytes(b"0")
    _n = C.sweep(_d, max_age_hours=24)
    ok_("a day-old comparison is swept", _n == 1 and not _old.exists())
    ok_("...and a fresh one is not", _new.exists())
    ok_("...and a produced clip is never in reach", _keep.exists())

# ── 2b. IT READS THE SWING THE PRODUCE READS ────────────────────────
#
# THE BUG THIS PINS, AND THE WORSE ONE IT PINNED BEFORE. A saved
# swing record keeps `ball_track_frames`: every detected point, plus
# every point the operator plotted or moved, minus the cleared ones.
# There is no saved `flight` -- that key lives on the swing dicts of
# a Debug3 report, built per run on the way to the renderer. The
# wizard turns the track into the produce's points as it posts them:
# drop the misses, sort, keep what sits near the strike.
#
# This test used to assert that `_compare_inputs` and
# `_d3_fast_produce` both read "flight", and it passed, and the
# endpoint refused every swing on the course. Two different objects
# are both called `sw`; matching the KEY NAMES across them proves
# nothing. So the pins below are on the field that exists, and on
# the window matching the frontend's, which is where the produce's
# points are actually shaped.
def _fields_read(fname, *, prefix="sw.get("):
    _f = next((n for n in ast.walk(_tree)
               if isinstance(n, ast.FunctionDef) and n.name == fname), None)
    if _f is None:
        return set()
    out = set()
    for n in ast.walk(_f):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get" and n.args
                and isinstance(n.args[0], ast.Constant)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "sw"):
            out.add(n.args[0].value)
    return out


_cmp_fields = _fields_read("_compare_inputs")
ok_("the comparison reads the track the record actually carries",
    "ball_track_frames" in _cmp_fields, str(sorted(_cmp_fields)))
ok_("...and not `flight`, which no saved swing has",
    "flight" not in _cmp_fields)
ok_("and the impact frame comes off the record too",
    "impact_frame" in _cmp_fields)

# AND IT WINDOWS THEM THE WAY THE WIZARD DOES. The frontend drops
# points more than 2s before or 22s after the strike before it posts
# them, because a point thirty seconds out belongs to another swing
# and two clusters that far apart fit into one curve that passes
# through neither. If those numbers move, this comparison starts
# drawing a tracer the produce would not.
_JSX = (ROOT / "frontend/src/pages/AdminProduction.jsx").read_text()
ok_("the wizard still windows the track 2s before the strike",
    "_impF - 2 * _fps2" in _JSX)
ok_("...and 22s after it",
    "_impF + 22 * _fps2" in _JSX)
ok_("...and the comparison's window carries the same two numbers",
    "WIZ_TRACK_PRE_SEC = 2.0" in ADMIN and "WIZ_TRACK_POST_SEC = 22.0" in ADMIN)
ok_("...and the gatherer goes through that one filter",
    "_wizard_track_points(sw.get(\"ball_track_frames\")" in ADMIN)

# THE FILTER ITSELF, RUN. A pin on the constants is not a pin on the
# behaviour: this calls it.
import app.routers.admin as _A  # noqa: E402
_wtp = _A._wizard_track_points
_track = [
    {"frame": 300, "x": 1.0, "y": 2.0},                  # kept
    {"frame": 290, "x": 1.0, "y": 2.0, "found": False},  # a miss
    {"frame": 295, "x": None, "y": 2.0},                 # no coords
    {"frame": 60, "x": 1.0, "y": 2.0},                   # before f180
    {"frame": 2000, "x": 1.0, "y": 2.0},                 # another swing
    {"frame": 298, "x": 3.0, "y": 4.0},                  # kept, earlier
]
_got = _wtp(_track, 300, 60.0)
ok_("the misses, the blanks and the far points go",
    [q["frame"] for q in _got] == [298, 300],
    str([q["frame"] for q in _got]))
ok_("...and what is left is sorted and shaped for the renderer",
    _got[0] == {"frame": 298, "found": True, "x": 3.0, "y": 4.0},
    str(_got[0]))
ok_("no impact frame means no window rather than no points",
    [q["frame"] for q in _wtp(_track, None, 60.0)] == [60, 298, 300, 2000])

# ── 2b2. BOTH SIDES DRAW THE SAME THINGS ────────────────────────────
#
# The legacy side rendered the tee tracer and spliced the green, and
# never drew the green comet. On a swing with a plotted descent the
# two clips then differed in the one thing a viewer would notice --
# #2076 showed a comet on the single pass and none on legacy -- which
# invites the reader to blame the new pipeline for a step the old one
# was not asked to take, and understates legacy by an encode, which is
# the number this whole screen is about.
_lg = next((n for n in ast.walk(_tree)
            if isinstance(n, ast.FunctionDef) and n.name == "_compare_legacy"),
           None)
_lg_src = ast.unparse(_lg) if _lg else ""
ok_("the legacy side renders the comet layer",
    "render_comet_layer" in _lg_src)
ok_("...and hands it to the splice that lays it on",
    "comet_pattern=" in _lg_src and "comet_offset_sec=" in _lg_src)
ok_("...the same two arguments the produce passes",
    ADMIN.count("comet_pattern=") >= 2, ADMIN.count("comet_pattern="))

# ── 2c. AND THE FILES IT WRITES CAN BE FETCHED ──────────────────────
#
# They were written, probed and reported, and the route that serves a
# clip in a subfolder refused anything outside `MIRRORED_SUBDIRS` --
# so every comparison came back as an empty player and three broken
# images while the server was perfectly happy.
_MAIN = (ROOT / "backend/app/main.py").read_text()
# THE FOLDER IS IN THE LIST, NOT THE LIST IS THAT FOLDER. This
# asserted the tuple's exact text, so adding a SECOND local-only
# subfolder beside it -- `_reels`, the joined channels -- failed a
# check about `_compare`, which was still served perfectly well.
_LOCAL_ONLY = re.search(r"_local_only = \(([^)]*)\)", _MAIN)
ok_("the comparison's own subfolder is served",
    bool(_LOCAL_ONLY) and '"_compare"' in _LOCAL_ONLY.group(1))
ok_("...without being uploaded to the bucket for a day's life",
    "sub not in _local_only" in _MAIN)

# ── 3. MEASURED AND PLANNED ARE NOT THE SAME COLUMN ─────────────────
#
# THE POINT THE WHOLE DIAGNOSTIC TURNS ON. Both pipelines were handed
# the same inputs, so of course they agree about them; a table that
# let those sit unlabelled beside the measured rows would be inviting
# exactly the reading it exists to prevent.
_rows = C.rows(
    {"seconds": 30.0, "probe": {"duration_sec": 8.5, "frames": 510,
                                "width": 1920, "height": 1080, "fps": 60.0,
                                "audio_duration_sec": 8.5, "bytes": 4_000_000,
                                "audio_codec": "aac", "audio_channels": 2,
                                "pix_fmt": "yuv420p"},
     "cut": {"sec": 4.0}, "invocations": 4, "encoders": 4},
    {"seconds": 14.0, "probe": {"duration_sec": 8.5, "frames": 510,
                                "width": 1920, "height": 1080, "fps": 60.0,
                                "audio_duration_sec": 8.5, "bytes": 4_300_000,
                                "audio_codec": "aac", "audio_channels": 2,
                                "pix_fmt": "yuv420p"},
     "cut": {"sec": 4.0}, "invocations": 1, "encoders": 2, "cache": "miss"},
    {"Strike frame (planned, tee clock)": 8020})
_by = {r["what"]: r for r in _rows}
ok_("the inputs are marked as inputs",
    _by["Strike frame (planned, tee clock)"]["measured"] is False)
ok_("...and say so in words too",
    "not a measurement" in
    (_by["Strike frame (planned, tee clock)"]["note"] or ""))
ok_("what was probed is marked measured",
    _by["Frame count"]["measured"] is True)
ok_("the transition is found, not read off the inputs",
    "FOUND in the picture" in
    " ".join(k for k in _by) and
    any("hard cut" in (r.get("note") or "") for r in _rows))

# ── 4. DIFFERENCES THAT MATTER ARE FLAGGED ──────────────────────────
ok_("two identical clips raise nothing",
    not any(r["flag"] for r in _rows if r["measured"]),
    str([r["what"] for r in _rows if r["flag"]]))
_bad = C.rows(
    {"seconds": 30.0, "probe": {"duration_sec": 8.5, "frames": 510},
     "cut": {"sec": 4.0}, "invocations": 4, "encoders": 4},
    {"seconds": 14.0, "probe": {"duration_sec": 7.2, "frames": 432},
     "cut": {"sec": 3.1}, "invocations": 1, "encoders": 2}, {})
_bb = {r["what"]: r for r in _bad}
ok_("a short clip is flagged", _bb["Output duration (s)"]["flag"])
ok_("...and a lost frame count", _bb["Frame count"]["flag"])
ok_("...and a transition in the wrong place",
    _bb["Camera transition (s) — FOUND in the picture"]["flag"])
# AND SPEED IS NOT A DIFFERENCE. It is the point.
ok_("being faster is not flagged as a fault",
    not _bb["Processing time (s)"]["flag"])

# ── 5. A DECLINE IS NOT A COMPARISON ────────────────────────────────
ok_("the endpoint labels an unsupported swing",
    '"supported": False' in ADMIN and "unsupported_why" in ADMIN)
ok_("...and the page refuses to call it a comparison",
    "Not comparable on this swing" in PAGE)
ok_("...rather than showing two legacy clips as a success",
    "cmp.supported" in PAGE)

# ── 6. THE BUTTON IS WHERE THE SWING IS ─────────────────────────────
ok_("there is a compare button on the cut", "compare pipelines" in PAGE)
ok_("...and it says what it costs",
    "couple of minutes" in PAGE and "Nothing is overwritten" in PAGE)
ok_("the two clips are shown side by side",
    "One-pass production" in PAGE and "Legacy production" in PAGE)
ok_("...with frames across the camera change",
    "Across the camera change" in PAGE)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
