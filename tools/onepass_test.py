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
import tempfile
import time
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
# THE CHEAPER SHAPE WAS REJECTED ON PURPOSE. Folding the glow into
# the core as one straight-alpha layer is one pipe and 1.5s faster,
# and a screen blend cannot be expressed as alpha-over because it
# depends on what is underneath. The tracer's appearance is not a
# thing to spend 1.5s of.
ok_("a screened layer is 3 channels and an alpha one is 4",
    _g.channels == 3 and _c.channels == 4)
ok_("...and they are piped as such",
    _g.pix_fmt == "rgb24" and _c.pix_fmt == "rgba")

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

# ── 5. THE ROLLBACK PATH ────────────────────────────────────────────
ok_("the single pass is on by default", OP.enabled())
_old = os.environ.get("GR_ONE_PASS")
try:
    os.environ["GR_ONE_PASS"] = "0"
    ok_("...and one variable puts every produce back on four encodes",
        not OP.enabled())
finally:
    if _old is None:
        os.environ.pop("GR_ONE_PASS", None)
    else:
        os.environ["GR_ONE_PASS"] = _old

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
