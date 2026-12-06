"""Both pipelines work the green comet out the same way.

THE DECLINE THIS REMOVES. The single pass drew only the chain an
operator had plotted by hand. Whenever the comet would have to be
SEARCHED for it declined and the whole clip fell back to four
encodes -- which was the right call while the search lived inside
the legacy path's drawing step and there was no other way to get
the same chain. Producing without a comet the other path would have
drawn is a silent difference between two clips.

So the chain-building half was lifted out whole, and both ask it.

WHAT MUST NOT HAVE CHANGED is the search. `gf.find_path` and
`gf.lead_in` are the detection, and this project does not touch
detection: same functions, same arguments, same order, called
before the encode instead of during it. Moving code is not the same
as changing it, and the way to keep that true is to check it.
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
from app.services import green_flight as gf  # noqa: E402

_tree = ast.parse(ADMIN)


def _src(name):
    f = next((n for n in ast.walk(_tree)
              if isinstance(n, ast.FunctionDef) and n.name == name), None)
    return ast.unparse(f) if f else ""


# ── 1. ONE PLACE SEARCHES ───────────────────────────────────────────
_chain = _src("_green_comet_chain")
ok_("there is a shared chain builder", bool(_chain))
ok_("it is what runs the green search",
    "find_path" in _chain and "lead_in" in _chain)
# WITHIN THE PRODUCE, ONE PLACE SEARCHES. Not "in the whole file":
# `_finalize_green_comet` and `find_green_flight` call `find_path`
# too, for the finalize flow and for the wizard's own search button,
# and neither is this pipeline. The invariant that matters is that
# the two PRODUCE pipelines delegate rather than each searching, so
# that is what is checked -- by real call nodes, because every one
# of those functions also says "find_path" in its prose.
def _calls_search(name):
    f = next((n for n in ast.walk(_tree)
              if isinstance(n, ast.FunctionDef) and n.name == name), None)
    return bool(f) and any(
        ast.unparse(c.func).endswith("find_path")
        for c in ast.walk(f) if isinstance(c, ast.Call))


ok_("the shared builder is the one that searches",
    _calls_search("_green_comet_chain"))
ok_("the legacy drawer does not search for itself",
    not _calls_search("_render_green_comet"))
ok_("...and neither does the single pass",
    not _calls_search("_d3_one_pass_at"))

# THE ARGUMENTS ARE THE ONES THE SEARCH ALWAYS GOT. A move that
# reorders these is a change to detection wearing a refactor's coat.
ok_("find_path still takes the recording, the landing frame, the "
    "landing point and the frame rate",
    "gf.find_path(green_path, _lf, land_xy, _gfps)" in _chain,
    _chain[_chain.find("find_path") - 40:][:120] if "find_path" in _chain
    else "")
ok_("lead_in still takes the chain, the first frame, the rate and the size",
    "gf.lead_in(pts, _first, _gfps, _w, _h, landing_frame=_lf_for_fit"
    in _chain)

# ── 2. BOTH PIPELINES ASK IT ────────────────────────────────────────
_leg, _op = _src("_render_green_comet"), _src("_d3_one_pass_at")
ok_("the legacy drawer asks the shared builder",
    "_green_comet_chain" in _leg)
ok_("the single pass asks the same one", "_green_comet_chain" in _op)
ok_("...and no longer declines a searched descent",
    "would have to be searched for" not in _op, "the decline is still there")
ok_("the single pass passes what it got to the encode, not the saved track",
    "comet_points=_comet" in _op and "comet_points=_saved" not in _op)
ok_("...and records where the comet came from",
    "comet_source" in _op)

# ── 3. AND IT BEHAVES ───────────────────────────────────────────────
#
# Pinning the call shape is not pinning the behaviour. These drive
# the real function with the search stubbed, which is the only way
# to see WHICH branch it took.
_calls = {"find": [], "lead": []}
_orig = (A.probe_fps, gf.find_path, gf.lead_in)
try:
    A.probe_fps = lambda *_a, **_k: 60.0
    gf.find_path = lambda *a, **k: (_calls["find"].append(a)
                                    or ([{"frame": 500 + i, "x": 10.0 + i,
                                          "y": 20.0 + i}
                                         for i in range(5)], None))
    gf.lead_in = lambda *a, **k: (_calls["lead"].append(a) or [])

    _saved = [{"frame": 600 + i, "x": 1.0 * i, "y": 2.0 * i}
              for i in range(6)]
    _got = A._green_comet_chain("/nope/green.mp4", 9.0, 10.0, (5.0, 6.0),
                                0, saved_track=_saved)
    ok_("a plotted chain comes back as it was plotted",
        [p["frame"] for p in (_got or [])] == [p["frame"] for p in _saved],
        str(_got and [p["frame"] for p in _got]))
    ok_("...and is never re-searched", not _calls["find"])

    _calls["find"].clear()
    _got = A._green_comet_chain("/nope/green.mp4", 9.0, 10.0, (5.0, 6.0),
                                0, saved_track=None)
    ok_("with nothing plotted and a landing, it searches",
        len(_calls["find"]) == 1 and bool(_got))
    if _calls["find"]:
        _a = _calls["find"][0]
        ok_("...from the landing frame the landing second implies",
            _a[1] == int(round(10.0 * 60.0)), str(_a[1]))
        ok_("...at the landing point and the green's own frame rate",
            _a[2] == (5.0, 6.0) and _a[3] == 60.0, str(_a[2:]))

    _calls["find"].clear()
    _got = A._green_comet_chain("/nope/green.mp4", 9.0, None, None, 0,
                                saved_track=None)
    ok_("with nothing plotted and nothing to search from, there is no comet",
        _got is None and not _calls["find"])

    # A FAILURE HERE COSTS THE FLOURISH, NOT THE CLIP.
    def _boom(*_a, **_k):
        raise RuntimeError("the sky search fell over")

    gf.find_path = _boom
    _got = A._green_comet_chain("/nope/green.mp4", 9.0, 10.0, (5.0, 6.0), 0)
    ok_("a search that raises gives no comet rather than no clip",
        _got is None)
finally:
    A.probe_fps, gf.find_path, gf.lead_in = _orig

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
