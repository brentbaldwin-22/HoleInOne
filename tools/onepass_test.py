#!/usr/bin/env python3
"""One encode, a cache keyed on what shapes the picture, exact blending.

A tee+green swing encoded the same six seconds FOUR times: the tracer
render wrote a tee half, the green half was cut or drawn, the
composite concatenated them, the intro overlay stamped the panels.
Only the last one's bytes were ever served.

Measured on one core, six seconds of 1080p60, median of three, through
this module:

    one encode and nothing else                10.6s   <- the floor
    initial production, one pass               17.3s
    ...writing the clean composite as well     19.0s
    a tracer edit from the cache               13.6s

and what decides the overlay's cost, measured before building it:

    full frame 1920x1080, 3.0 GB of raw      +5.4s over a bare encode
    the tracer's own box 1100x760, 1.2 GB    +1.6s

so the layer is cropped to what is drawn and piped, never written as
PNGs -- a PNG sequence of the same frames cost 7.5s to 18.7s on its
own, before ffmpeg read any of it.

    python3 tools/onepass_test.py
"""
import os
import sys
import time
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAIL = []
RAN = []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
from app.services import onepass as OP  # noqa: E402

# ── 1. THE CACHE KEY IS EVERYTHING THAT SHAPES THE PICTURE ──────────
#
# A key that misses an input serves a stale composite, which is worse
# than no cache: the operator sees an edit that did not take.
BASE = dict(tee_src="/etc/hostname", green_src="/etc/hosts", t0=5.0,
            tee_dur=4.0, g0=8.0, green_dur=2.0, height=1080, fps=60.0)
k0 = OP.cache_key(**BASE)
ok_("the same inputs give the same key", k0 == OP.cache_key(**BASE))
for _what, _chg in (
    ("the clip's start", {"t0": 5.1}),
    ("how long the tee half runs", {"tee_dur": 4.5}),
    ("where the green half starts", {"g0": 8.2}),
    ("how long the green half runs", {"green_dur": 2.5}),
    ("the output height", {"height": 720}),
    ("the frame rate", {"fps": 30.0}),
    ("which green recording", {"green_src": "/etc/passwd"}),
    ("which tee recording", {"tee_src": "/etc/passwd"}),
):
    ok_("a change to %s is a different composite" % _what,
        OP.cache_key(**{**BASE, **_chg}) != k0)
# THE OPEN-ENDED HALF. Crop, sync delta, transition timing: a caller
# that learns a new setting puts it in `extra` rather than this
# module growing a parameter per caller -- and a caller that forgets
# gets a wrong hit, which is why the door is explicit.
ok_("and anything else the caller knows about counts too",
    OP.cache_key(**BASE, extra={"delta": 11.05})
    != OP.cache_key(**BASE, extra={"delta": 11.06}))
ok_("...while an empty one is the plain key",
    OP.cache_key(**BASE, extra={}) == k0)
# A FILE THAT CHANGED IS A DIFFERENT FILE. Size and mtime, not a
# content hash: hashing a three-minute recording to decide whether to
# reuse a six-second cut costs more than the cut.
with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as _f:
    _p = Path(_f.name)
    _f.write(b"x" * 100)
_k1 = OP.cache_key(**{**BASE, "tee_src": str(_p)})
_p.write_bytes(b"y" * 200)
os.utime(_p, (time.time() + 5, time.time() + 5))
ok_("a re-written recording invalidates the cache",
    OP.cache_key(**{**BASE, "tee_src": str(_p)}) != _k1)
_p.unlink(missing_ok=True)

# ── 2. THE KEY IS IN THE NAME ───────────────────────────────────────
with tempfile.TemporaryDirectory() as _d:
    a = OP.clean_path(_d, 2081, 0, k0)
    b = OP.clean_path(_d, 2081, 0, "deadbeefdeadbeef")
    ok_("two keys are two files, not one overwritten", a != b)
    ok_("...and the swing is in the name too",
        OP.clean_path(_d, 2081, 1, k0) != a)
    ok_("the cache has a directory of its own",
        a.parent.name == OP.CLEAN_DIRNAME and a.parent.exists())

    # ── 3. IT DOES NOT GROW WITHOUT END ─────────────────────────────
    for i in range(6):
        p = OP.clean_path(_d, 9000 + i, 0, "%016x" % i)
        p.write_bytes(b"0" * 1_000_000)
    old = OP.clean_path(_d, 9100, 0, "f" * 16)
    old.write_bytes(b"0" * 1_000_000)
    os.utime(old, (time.time() - 40 * 86400, time.time() - 40 * 86400))
    out = OP.prune(_d, max_age_days=14, max_gb=100)
    ok_("a composite nobody has touched in a fortnight goes",
        not old.exists() and out["removed"] == 1, "%r" % out)
    out = OP.prune(_d, max_age_days=0, max_gb=0.003)   # 3 MB, i.e. 3 files
    ok_("...and the newest are kept when the cap bites",
        out["kept"] == 3 and out["removed"] == 3, "%r" % out)

# ── 3b. PRIORITY FIRST, THEN LEAST RECENTLY USED ────────────────────
#
# A draft somebody is editing is worth the disk. A clip that has been
# approved and broadcast is not being edited again tonight, and if it
# is, the composite rebuilds from the recordings -- which is the
# whole point of it being a cache.
with tempfile.TemporaryDirectory() as _d:
    for _uid in (10, 11, 20, 21):
        _p = OP.clean_path(_d, _uid, 0, "%016x" % _uid)
        _p.write_bytes(b"0" * 1_000_000)
        os.utime(_p, (time.time() - _uid, time.time() - _uid))
    _pri = (lambda u, s: 0 if u < 20 else 1)
    _out = OP.prune(_d, max_age_days=0, max_gb=0.002, priority=_pri)
    _kept = sorted(OP.parse_name(p)[0]
                   for p in (Path(_d) / OP.CLEAN_DIRNAME).glob("*.mp4"))
    ok_("the swings still being edited keep their composites",
        _kept == [10, 11], "kept %r" % _kept)
    ok_("...and the finished ones are evicted first", _out["removed"] == 2)
    # WITHIN a group it is the least recently used that goes, and
    # "used" means read, not written: a composite five edits have
    # read still has the mtime of the first one.
    ok_("the pairing comes off the filename, with no second table",
        OP.parse_name("/x/_clean/clean-2081-3-abcd.mp4") == (2081, 3))
    ok_("...and anything else is not a cache file",
        OP.parse_name("/x/_clean/final-2081.mp4") is None)

# ── 3c. AND IT CANNOT REACH ANYTHING IRREPLACEABLE ──────────────────
#
# The recordings, the plotted coordinates and the produced clips are
# not regenerable. A cache that can delete those is not a cache.
with tempfile.TemporaryDirectory() as _d:
    _keep = [Path(_d) / "d3prod-2081-x-0.mp4", Path(_d) / "recording.mp4"]
    for _k in _keep:
        _k.write_bytes(b"0" * 1_000_000)
    _c = OP.clean_path(_d, 1, 0, "f" * 16)
    _c.write_bytes(b"0" * 1_000_000)
    os.utime(_c, (time.time() - 99 * 86400,) * 2)
    OP.prune(_d, max_age_days=1, max_gb=0)
    ok_("pruning never touches anything outside its own directory",
        all(k.exists() for k in _keep))
    ok_("...and does remove the composite it was asked about",
        not _c.exists())
    ok_("pruning an absent cache is not an error",
        OP.prune(Path(_d) / "nope")["removed"] == 0)

# ── 4. THE GRAPH: ONE ENCODE, AND THE BLEND IS NOT CHANGED ──────────
_g = OP.Layer("screen", 400, 80, 1100, 760, lambda i: b"")
_c = OP.Layer("over", 400, 80, 1100, 760, lambda i: b"")
fc, order = OP.build_graph(layers=[_g, _c], panels=[{"xy": "40:40"}],
                           from_cache=True)
ok_("the glow is screened, as the renderer screens it",
    "blend=all_mode=screen" in fc)
# ...AND SCREENED INSIDE THE BOX. A screen needs both pictures the
# same size; making the glow full-frame to satisfy that costs more
# than cropping saves, so the base is cropped to the glow instead.
ok_("...inside the crop, not over the whole frame",
    "crop=1100:760:400:80" in fc and fc.index("crop=") < fc.index("blend="))
ok_("the core alphas over, as the renderer alphas it",
    "overlay=400:80:format=yuv420" in fc)
ok_("the panels go on last", fc.index("40:40") > fc.index("blend="))
ok_("the layers are fed in the order the graph names them",
    [l.kind for l in order] == ["screen", "over"])
# THE CHEAPER SHAPE WAS REJECTED ON PURPOSE, and the price has since
# been measured properly: the glow is +12.90s on a 23.61s render, not
# the 1.5s this note used to claim. A screen blend still cannot be
# expressed as alpha-over -- it depends on what is underneath, and
# these lines are drawn against sky -- so the choice is the glow or
# no glow, and that is a decision about how the clips look rather
# than one to make inside a filtergraph. See tools/glow_cost_bench.py
# for the numbers and for the two rearrangements that did NOT help.
ok_("a screened layer is 3 channels and an alpha one is 4",
    _g.channels == 3 and _c.channels == 4)
# AND IN OPENCV'S CHANNEL ORDER. Everything in these pipes was drawn
# by cv2, from constants called `TRACER_CORE_BGR`; saying `rgb24` sent
# the bytes unchanged and had ffmpeg read blue as red, so the tracer
# came out orange. The colour itself is checked by running the graph
# in onepass_colour_test.
ok_("...and they are piped in OpenCV's order, which is BGR",
    _g.pix_fmt == "bgr24" and _c.pix_fmt == "bgra")
# THE SCREEN RUNS IN PLANAR RGB. `blend` works on the planes it is
# handed; in yuv420p black is Y=16 U=128 V=128, and screen on that
# drove the chroma of the whole empty layer towards white -- a magenta
# rectangle over the tracer's bounding box on every frame.
ok_("the screen blend is done in planar RGB, where black is zero",
    "format=gbrp" in fc
    and fc.index("format=gbrp") < fc.index("blend="))

fc2, _ = OP.build_graph(layers=[_g, _c], panels=[], from_cache=False,
                        tee_dur=4.0, green_dur=2.0, want_clean=True)
ok_("from the recordings it trims, scales and concatenates first",
    "trim=end=4.000" in fc2 and "concat=n=2" in fc2)
ok_("the clean composite is a tap on the same graph",
    "split=2[base][clean]" in fc2)
ok_("...taken before anything editable is drawn",
    fc2.index("[clean]") < fc2.index("blend="))
ok_("and from the cache none of that work happens again",
    "trim=" not in fc and "concat=" not in fc)

# ── 4b. THE PLATE'S TAIL ────────────────────────────────────────────
#
# The distance plate drops in after the ball comes to rest, which on
# a short clip is past its last frame, so the picture is held. That
# has to happen BEFORE the overlays, which are timed in output
# seconds, and before the clean tap, or a cached composite is a
# different length from the clip it was taken from and every later
# edit is a frame out.
fc3, _ = OP.build_graph(layers=[_g, _c], panels=[{"xy": "x=0:y=0"}],
                        from_cache=False, tee_dur=4.0, green_dur=2.0,
                        want_clean=True, tail_sec=2.5)
ok_("the clip is held for the plate's tail",
    "tpad=stop_mode=clone:stop_duration=2.500" in fc3)
ok_("...before anything is drawn on it",
    fc3.index("tpad=") < fc3.index("blend="))
ok_("...and before the clean composite is tapped",
    fc3.index("tpad=") < fc3.index("[clean]"))
ok_("no tail asked for is no tpad at all",
    "tpad=" not in OP.build_graph(layers=[], panels=[], from_cache=True)[0])

# ── 4c. THE PANELS COME FROM THE SAME PLACE THE OLD PASS USED ───────
#
# `apply_intro_overlay` renders the panels AND runs an encode of its
# own -- the last of the four. The panels are stills with an x
# expression; they do not need a pass, they need to be in the pass
# that is already happening. So the rendering and the placement come
# out into `plan_overlays`, which both paths use, rather than the
# single pass growing a second copy of where a panel goes.
import tempfile as _tf  # noqa: E402
from app.services import intro_overlay as IO  # noqa: E402

if IO.HAS_PIL:
    with _tf.TemporaryDirectory() as _pd:
        _plan = IO.plan_overlays(_pd, "A Player", "Test GC", 8, 4, 150,
                                 target_xy=(900, 500), plate_text="12 ft",
                                 plate_rest_at_sec=4.0, clip_seconds=6.0)
        ok_("the panels plan without encoding anything", _plan["ok"])
        ok_("...all four of them", len(_plan["panels"]) == 4,
            str(len(_plan["panels"])))
        ok_("...with the moving ones evaluated per frame",
            sum("eval=frame" in p["xy"] for p in _plan["panels"]) >= 3)
        ok_("...and the files are real, outside any temporary directory",
            all(Path(p["path"]).exists() for p in _plan["panels"]))
        ok_("the plate asks for its tail rather than applying it",
            _plan["tail_sec"] > 0)
        ok_("the plate is drawn last so nothing paints over it",
            "distance_plate" in str(_plan["panels"][-1]["path"]))
        # THE OLD PASS IS UNTOUCHED. It still has its own ffmpeg, for
        # the path that has a video in hand and only wants it stamped.
        ok_("...and the old overlay pass still exists for its own callers",
            callable(getattr(IO, "apply_intro_overlay", None)))
else:
    print("ok   (PIL unavailable — panel plan not exercised)")

# ── 5. THE ROLLBACK PATH ────────────────────────────────────────────
# OFF UNTIL SOMEBODY HAS LOOKED AT A CLIP FROM EACH. This asserted
# the opposite while the module was being built and benchmarked, and
# the default flipped when it was wired into the produce: the
# four-encode path has produced every clip this course has and this
# one has produced none. Being faster on a benchmark is not evidence
# that a clip's two halves line up on the right frame.
_old = os.environ.pop("GR_ONE_PASS", None)
try:
    import importlib
    importlib.reload(OP)
    ok_("the single pass is off until it is asked for", not OP.enabled())
    os.environ["GR_ONE_PASS"] = "1"
    importlib.reload(OP)
    ok_("...and one variable turns it on for a deployment", OP.enabled())
    os.environ["GR_ONE_PASS"] = "0"
    importlib.reload(OP)
    ok_("...and another puts every produce back on four encodes",
        not OP.enabled())
finally:
    os.environ.pop("GR_ONE_PASS", None)
    if _old is not None:
        os.environ["GR_ONE_PASS"] = _old
    import importlib
    importlib.reload(OP)

# ── 6. THE CLEAN COMPOSITE IS NOT ENCODED LIKE AN INTERMEDIATE ──────
#
# An intermediate is read once and deleted. This is read by every
# later edit, so what it loses is lost in every version of the clip.
from app.services import encode as ENC  # noqa: E402
ok_("the cache is kept at a higher quality than an intermediate",
    OP.CLEAN_CRF < ENC.INTERMEDIATE_CRF,
    "crf %d vs %d" % (OP.CLEAN_CRF, ENC.INTERMEDIATE_CRF))
ok_("...and still written at a speed the first produce can afford",
    OP.CLEAN_PRESET in ("ultrafast", "superfast"), OP.CLEAN_PRESET)

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
