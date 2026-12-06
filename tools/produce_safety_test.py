"""The four guarantees a background produce has to keep.

Each of these was asked for, checked against the code, and was NOT
there. They are not refinements of the queue; they are the
difference between "it runs in the background" and "it is safe to
run in the background".

  2. NEWEST WINS AT THE PUBLISH. Dropping superseded work before it
     starts saves the core. It does not stop a render that was
     already running from publishing a clip the operator has since
     corrected -- and for as long as the next render takes, anyone
     looking sees the old line and believes their edit did nothing.

  3. ONE HEAVY JOB AT A TIME. The two comparison screens ran two and
     three whole productions each, outside the gate, on the one core,
     beside whatever the queue was producing. On a screen whose entire
     output is a pair of timings that is not merely wasteful: it is a
     measurement of the wrong thing.

  4. THE OLD CLIP SURVIVES A FAILED RENDER. Prior clips were deleted
     before a frame was rendered, so a full disk or a truncated
     recording left the operator with no clip at all, having had a
     good one a minute earlier.

  6. NO CHANGE, NO RENDER. Save after changing nothing cost half a
     minute of the one core to produce a clip identical to the one on
     the record, while a save that did change something waited.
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
from app.services import produce_queue as Q  # noqa: E402

_tree = ast.parse(ADMIN)


def _src(name):
    f = next((n for n in ast.walk(_tree)
              if isinstance(n, ast.FunctionDef) and n.name == name), None)
    return ast.unparse(f) if f else ""


# ── 2. NEWEST WINS AT THE PUBLISH ───────────────────────────────────
_fp = _src("_d3_fast_produce")
ok_("the produce can be told to check before it publishes",
    "should_publish" in _src("_d3_fast_produce"))
ok_("...and the queue worker supplies that check",
    "should_publish=lambda" in _src("_pq_run_one")
    and "superseded" in _src("_pq_run_one"))
ok_("...asked at the last moment before the swing record is written",
    _fp.index("should_publish()") < _fp.index("_d3_save_swing(db, row.id"))
# THE DELETION IS NOW CHECKED BY RUNNING IT, in
# produce_end_to_end_test: a real produce with the guard refusing,
# then the database and the directory inspected. That test found
# what this one could not -- the clean copy was being left behind,
# and `_KEEP_MARKERS` protects `_clean` names from every retention
# sweep, so it would have sat there forever. All this pin needs to
# say is that the guard still removes both.
ok_("a superseded clip is deleted, not left on disk",
    "db.delete(clip)" in _fp and "unlink(missing_ok=True)" in _fp)
ok_("...and so is its clean copy, which no sweep would reclaim",
    "clean_copy_path(Path(final))" in _fp)
ok_("...and reported as superseded rather than as a success",
    "'superseded': True" in _fp or '"superseded": True' in _fp)
ok_("the job forwards the check to the produce",
    "should_publish=should_publish" in _src("run_wizard_produce_job"))

# ── 3. ONE HEAVY JOB AT A TIME ──────────────────────────────────────
for _ep in ("compare_pipelines", "compare_tracer_styles"):
    ok_("%s takes the heavy gate" % _ep,
        "workload.heavy" in _src(_ep), "it runs ungated")
ok_("the queue worker takes the same gate",
    "workload.heavy" in _src("_pq_loop"))
ok_("...and so does every other background media job",
    "workload.heavy" in _src("_heavy_thread"))

# ── 4. THE OLD CLIP SURVIVES A FAILED RENDER ────────────────────────
ok_("the prior clips are not deleted before rendering",
    "_replace_after = list(_old)" in _fp)
ok_("...they are deleted after, and only if something was produced",
    "if _replace_after and out['ok']" in _fp
    or 'if _replace_after and out["ok"]' in _fp)
ok_("...and a produce that wrote nothing keeps them",
    "kept_prior_clips" in _fp)
# THE ORDER IS THE WHOLE GUARANTEE: the delete must come after the
# swing loop, not before it.
ok_("the delete happens after the swings are rendered",
    _fp.rindex("_replace_after") > _fp.index("for i, sw in enumerate"))

# ── 6. NO CHANGE, NO RENDER ─────────────────────────────────────────
_wp = _src("wizard_produce")
ok_("Save fingerprints what the clip is drawn from",
    "_pq.fingerprint" in _wp)
ok_("...and returns without queueing when nothing moved",
    "'unchanged': True" in _wp or '"unchanged": True' in _wp)
ok_("...only when the clip is still on disk",
    ".exists()" in _wp and "produced_fingerprint" in _wp)
ok_("the fingerprint is recorded only after a produce succeeds",
    "if produced_fingerprint and bool(out.get('ok'))" in
    _src("run_wizard_produce_job").replace('"', "'"))

# THE FINGERPRINT ITSELF, RUN. A pin on the call says nothing about
# what it is sensitive to.
_base = {"ball_xy": [100.0, 200.0], "impact_frame": 975,
         "launch_frame": 980, "landing_frame": 1200,
         "landing_spot": [50.0, 60.0], "descent_first_frame": 1100,
         "flight_sec": 5.1, "hole_number": 7, "solo": True,
         "points": [{"frame": 990 + i, "x": 1.0 * i, "y": 2.0 * i}
                    for i in range(8)]}
_f0 = Q.fingerprint(_base, "broadcast-orange")
ok_("the same save twice is the same fingerprint",
    Q.fingerprint(dict(_base), "broadcast-orange") == _f0)
for _k, _v in (("impact_frame", 976), ("ball_xy", [101.0, 200.0]),
               ("landing_frame", 1201), ("flight_sec", 5.2),
               ("hole_number", 8), ("descent_first_frame", 1101),
               ("launch_frame", 981), ("solo", False)):
    ok_("...and moving %s is not" % _k,
        Q.fingerprint(dict(_base, **{_k: _v}), "broadcast-orange") != _f0)
_moved = [dict(p) for p in _base["points"]]
_moved[3]["y"] += 0.5
ok_("...nor is moving one plotted point half a pixel",
    Q.fingerprint(dict(_base, points=_moved), "broadcast-orange") != _f0)
ok_("...nor is dropping a point",
    Q.fingerprint(dict(_base, points=_base["points"][:-1]),
                  "broadcast-orange") != _f0)
ok_("...nor is changing the tracer style",
    Q.fingerprint(_base, "glow") != _f0)
# AND WHAT MUST NOT FORCE A RENDER.
ok_("a field the renderer never reads does not force a render",
    Q.fingerprint(dict(_base, claim_for_flow=True, upload_id=99),
                  "broadcast-orange") == _f0)

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
