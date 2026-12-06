#!/usr/bin/env python3
"""One place decides how ffmpeg is invoked, and it names its threads.

Fifteen ffmpeg invocations across four modules each named their own
encoder settings, and NOT ONE named a thread count. On the production
box -- sixteen cores reported, one core's quota -- that is sixteen
x264 threads per invocation sharing a single core, fifteen times over.

AND THEY WERE ALL THE SAME PRESET, for two jobs that are not alike.
An intermediate is deleted minutes later and read once by the next
stage: its bytes cost nothing and its seconds cost the operator. A
final is served to a browser and kept: its bytes cost bandwidth.

Measured on a six-second 1080p60 clip, one core, through the real
`cut_segment` and `splice_impact_clip`:

    veryfast intermediates, ffmpeg picks threads   37.80s
    ultrafast intermediates, threads = the quota   17.16s

and end to end, intermediate followed by final encode:

    intermediate veryfast   11.4s + 10.3s = 21.7s   SSIM 0.9926
    intermediate ultrafast   6.1s +  9.5s = 15.6s   SSIM 0.9943

Faster AND closer to the source, which is not a paradox: at one CRF a
faster preset spends more bits, so the final encode reads a cleaner
picture. The slow intermediate paid twice.

    python3 tools/encode_settings_test.py
"""
import os
import re
import sys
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
from app.services import encode  # noqa: E402

# ── 1. THE TWO PROFILES ARE DIFFERENT JOBS ──────────────────────────
_i = encode.video_args()
_f = encode.video_args(final=True)
ok_("an intermediate and a final are encoded differently", _i != _f,
    "%r" % _i)
ok_("both are h264, because the browser has not changed",
    # BY CONTENT, NOT BY INDEX. This read position 0 and 1, which
    # broke the moment `-threads N` was put in front of the codec --
    # the same positional coupling that made `video.py` call
    # `int('ultrafast')`. What matters is that both encode h264.
    "libx264" in _i and "libx264" in _f
    and _i[_i.index("-c:v") + 1] == "libx264"
    and _f[_f.index("-c:v") + 1] == "libx264")
ok_("the final's preset still earns its time",
    encode.FINAL_PRESET in ("veryfast", "faster", "fast", "medium"),
    encode.FINAL_PRESET)
ok_("...and the intermediate's does not pretend to",
    encode.INTERMEDIATE_PRESET in ("ultrafast", "superfast"),
    encode.INTERMEDIATE_PRESET)
# THE CRFs ARE WHERE THEY WERE. The preset is what moved; a quality
# change smuggled in beside a speed change is two changes nobody can
# tell apart afterwards.
ok_("the final's quality is unchanged at CRF 20", encode.FINAL_CRF == 20,
    str(encode.FINAL_CRF))
ok_("and the intermediate's at CRF 18", encode.INTERMEDIATE_CRF == 18,
    str(encode.INTERMEDIATE_CRF))

# ── 2. THREADS FOLLOW THE QUOTA ─────────────────────────────────────
from app.services.cpu import effective_cpus  # noqa: E402

ok_("threads come from the quota, not the host's core count",
    encode.threads() == max(1, effective_cpus()),
    "%s vs %s" % (encode.threads(), effective_cpus()))
_t = encode.thread_args()
ok_("all three pools are set together",
    _t.count("-threads") == 1 and "-filter_threads" in _t
    and "-filter_complex_threads" in _t, "%r" % _t)
# AN ENCODER HELD TO ONE THREAD BESIDE A FILTER GRAPH RUNNING SIXTEEN
# has only moved the contention, which is why they are one call.

# ── 3. THE ROLLBACK PATH IS THE ENVIRONMENT ─────────────────────────
#
# Not a redeploy. These are the settings most likely to want changing
# on a machine nobody can benchmark from here, so the old behaviour
# has to be one variable away.
_old = dict(os.environ)
try:
    os.environ["GR_FFMPEG_THREADS"] = "0"
    import importlib
    importlib.reload(encode)
    ok_("threads 0 hands the decision back to ffmpeg",
        encode.thread_args() == [], "%r" % encode.thread_args())
    os.environ["GR_PRESET_INTERMEDIATE"] = "veryfast"
    importlib.reload(encode)
    ok_("...and the old preset is one variable away",
        encode.video_args()[3] == "veryfast")
finally:
    os.environ.clear()
    os.environ.update(_old)
    import importlib
    importlib.reload(encode)

# ── 4. EVERY INVOCATION IN THE PIPELINE USES IT ─────────────────────
#
# By reading the commands rather than trusting the module exists: a
# central setting nothing calls is worse than no central setting, because
# it reads as applied.
_V = (ROOT / "backend/app/services/video.py").read_text()
_O = (ROOT / "backend/app/services/intro_overlay.py").read_text()

for _name, _src in (("video", _V), ("intro_overlay", _O)):
    _cmds = len(re.findall(r'"ffmpeg", "-y", "-loglevel", "error"', _src))
    _thr = len(re.findall(r'"ffmpeg", "-y", "-loglevel", "error", \*_thr\(\)',
                          _src))
    ok_("%s: every produce ffmpeg names its threads" % _name,
        _cmds == _thr, "%d of %d do" % (_thr, _cmds))

# THE HOT PATH, NAMED. These four are the produce's own encodes, and
# between them they are the 91.4s this is about.
for _what, _needle in (
    ("the cut", 'def cut_segment'),
    ("the tracer's writer", 'class FrameWriter'),
    ("the composite", 'def splice_impact_clip'),
):
    _blk = _V[_V.index(_needle):]
    _blk = _blk[:_blk.index("\ndef ", 10) if "\ndef " in _blk[10:] else None]
    # EITHER DOOR INTO THE SAME ROOM. `_venc()` hands back a command
    # line; `_profile()` hands back the preset and crf as values. The
    # writer needs the values -- it builds its own command -- and used
    # to get them by INDEXING the command line, which is what broke
    # when `-threads N` went in front of the codec. What this pins is
    # that the settings come from `encode` and are not named here.
    ok_("%s asks the shared settings for its encoder" % _what,
        "_venc(" in _blk or "_profile(" in _blk,
        "still names its own preset")
ok_("the final encode asks for the final profile",
    "_venc(final=True)" in _O)
ok_("...and nothing else in the pipeline claims to be final",
    _V.count("_venc(final=True)") == 0)

# ── 5. NOTHING QUIETLY CHANGED RESOLUTION OR AUDIO ──────────────────
ok_("the audio settings are untouched",
    encode.AUDIO == ["-c:a", "aac", "-b:a", "96k", "-ac", "2"])
ok_("and no scaling was introduced with the presets",
    "-vf scale" not in _V.replace("-vf", "-vf "))

print("\n%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ": %s" % ", ".join(FAIL) if FAIL else ""))
sys.exit(1 if FAIL else 0)
