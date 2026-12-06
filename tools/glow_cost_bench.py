"""What the glow costs, against a solid line and against nothing.

THE QUESTION. The tracer is drawn as two layers: a blurred glow
screened on, and a solid core alphaed over. That is two pipes, two
overlays and an extra blend in the graph, plus a Gaussian blur per
frame in Python. A plain line would be one pipe and one overlay.

MEASURED, NOT REASONED ABOUT. Four shapes of the same clip, through
the real `onepass.run`:

    bare        no layers at all -- the decode and encode floor
    core        one alpha layer, which is what a solid line is
    glow+core   what ships
    full-frame  glow+core uncropped, for what the crop is worth

Each one several times; the median is reported, because a single
run on a shared machine measures the machine.

THREADS ARE PINNED TO ONE. Production runs on one core and this
box has four, so an unpinned run would report a number nobody will
ever see. `GR_FFMPEG_THREADS=1` is set before `encode` is imported.

THE SOURCE IS SYNTHETIC, and that is a real limitation: the encode
cost of a noise field is not the encode cost of a fairway. It is
the right instrument for this question anyway, because the thing
being measured is the DIFFERENCE between runs over an identical
source -- the layer work -- not the absolute time.
"""
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("GR_FFMPEG_THREADS", "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import onepass as OP  # noqa: E402

W, H, FPS = 1920, 1080, 60.0
SECONDS = 11.5
N = int(round(SECONDS * FPS))
# The tracer's box on a real swing, from the comparison's own report.
BW, BH = 1100, 760
BX, BY = 400, 80
REPS = int(os.environ.get("REPS", "3"))


def _src(td):
    p = td / "src.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "testsrc2=s=%dx%d:r=%s:d=%s" % (W, H, FPS, SECONDS + 1),
         "-f", "lavfi", "-i", "sine=f=440:d=%s" % (SECONDS + 1),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(p)], check=True)
    return p


def _layers(kind):
    """The layer set for one shape, with buffers made once."""
    if kind == "bare":
        return []
    _g = bytes(BW * BH * 3)
    _c = bytes(BW * BH * 4)
    _gf = bytes(W * H * 3)
    _cf = bytes(W * H * 4)
    if kind == "core":
        return [OP.Layer("over", BX, BY, BW, BH, lambda i: _c)]
    if kind == "glow+core":
        return [OP.Layer("screen", BX, BY, BW, BH, lambda i: _g),
                OP.Layer("over", BX, BY, BW, BH, lambda i: _c)]
    if kind == "full-frame":
        return [OP.Layer("screen", 0, 0, W, H, lambda i: _gf),
                OP.Layer("over", 0, 0, W, H, lambda i: _cf)]
    raise ValueError(kind)


def _run(src, td, kind, n):
    t = time.perf_counter()
    rep = OP.run(out_path=td / ("out-%s-%d.mp4" % (kind, n)),
                 sources=[{"path": str(src), "args": ["-ss", "0"]}],
                 layers=_layers(kind), panels=[],
                 audio={"path": str(src), "args": ["-ss", "0"]},
                 duration=SECONDS, height=H, fps=FPS, from_cache=True,
                 timeout=600)
    if not rep.get("ok"):
        raise RuntimeError("%s: %s" % (kind, rep.get("error"))[:400])
    return time.perf_counter() - t


print(__doc__.strip().splitlines()[0])
print("threads=%s  %dx%d@%g  %.1fs (%d frames)  box %dx%d  reps=%d\n"
      % (OP.threads() if hasattr(OP, "threads") else
         os.environ["GR_FFMPEG_THREADS"], W, H, FPS, SECONDS, N,
         BW, BH, REPS))

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    src = _src(td)
    meds = {}
    for kind in ("bare", "core", "glow+core", "full-frame"):
        runs = [_run(src, td, kind, i) for i in range(REPS)]
        meds[kind] = statistics.median(runs)
        print("%-12s %6.2fs   (%s)"
              % (kind, meds[kind], ", ".join("%.2f" % r for r in runs)))

    print("\n%-34s %+6.2fs" % ("a solid line over the bare encode",
                               meds["core"] - meds["bare"]))
    print("%-34s %+6.2fs" % ("the glow on top of that",
                             meds["glow+core"] - meds["core"]))
    print("%-34s %+6.2fs" % ("...which is this much of the clip",
                             meds["glow+core"] - meds["bare"]))
    print("%-34s %+6.2fs" % ("not cropping the layers",
                             meds["full-frame"] - meds["glow+core"]))
    _pct = 100.0 * (meds["glow+core"] - meds["core"]) / meds["glow+core"]
    print("\nDropping the glow would save %.1f%% of a produce." % _pct)

    # ── AND WHERE THAT GOES, which is the question that decides
    # whether there is anything to do about it ────────────────────
    #
    # Three graphs over the same source and the same buffers:
    #
    #   yuv-blend   the OLD, WRONG screen -- no format conversion at
    #               all. A COST PROBE ONLY: it is the magenta
    #               rectangle. Here to price the correctness fix,
    #               never to propose it.
    #   gbrp        what ships: crop->gbrp, layer->gbrp, screen,
    #               overlay back to yuv. Two conversions of the box.
    #   fused       both layers inside ONE crop and ONE conversion
    #               pair. They already share identical geometry, so
    #               this looked like a free win.
    #
    # IT IS NOT A FREE WIN AND THE MEASUREMENT IS WHY. Fused came
    # out 1.96s SLOWER: the core's alpha overlay then runs on gbrp,
    # three full-resolution planes, instead of yuv420's one full and
    # two quarter-sized ones. Saving a conversion cost twice what it
    # saved. Kept here so the next person does not re-derive it from
    # the same plausible reasoning.
    _box = "%d:%d:%d:%d" % (BW, BH, BX, BY)
    _g3 = {
        "yuv-blend":
            "[0:v]split=2[a][b];[a]crop=%s[c];"
            "[c][1:v]blend=all_mode=screen[d];[b][d]overlay=%d:%d[e];"
            "[e][2:v]overlay=%d:%d:format=yuv420[out]"
            % (_box, BX, BY, BX, BY),
        "gbrp":
            "[0:v]split=2[a][b];[a]crop=%s,format=gbrp[c];"
            "[1:v]format=gbrp[g];[c][g]blend=all_mode=screen[d];"
            "[b][d]overlay=%d:%d:format=yuv420[e];"
            "[e][2:v]overlay=%d:%d:format=yuv420[out]"
            % (_box, BX, BY, BX, BY),
        "fused":
            "[0:v]split=2[a][b];[a]crop=%s,format=gbrp[c];"
            "[1:v]format=gbrp[g];[c][g]blend=all_mode=screen[d];"
            "[d][2:v]overlay=0:0[f];"
            "[b][f]overlay=%d:%d:format=yuv420[out]"
            % (_box, BX, BY),
    }
    _graw, _craw = td / "g.raw", td / "c.raw"
    _graw.write_bytes(bytes(BW * BH * 3) * N)
    _craw.write_bytes(bytes(BW * BH * 4) * N)
    from app.services.encode import AUDIO, thread_args, video_args
    print("\nWhere the glow's time goes:")
    _m3 = {}
    for _name, _fc in _g3.items():
        _runs = []
        for _i in range(REPS):
            _cmd = ["ffmpeg", "-y", "-loglevel", "error", *thread_args(),
                    "-ss", "0", "-i", str(src),
                    "-f", "rawvideo", "-pix_fmt", "bgr24",
                    "-s", "%dx%d" % (BW, BH), "-r", "%.6f" % FPS,
                    "-i", str(_graw),
                    "-f", "rawvideo", "-pix_fmt", "bgra",
                    "-s", "%dx%d" % (BW, BH), "-r", "%.6f" % FPS,
                    "-i", str(_craw),
                    "-filter_complex", _fc, "-map", "[out]", "-map", "0:a?",
                    "-t", "%.3f" % SECONDS, *video_args(final=True), *AUDIO,
                    "-pix_fmt", "yuv420p", str(td / ("d-%s-%d.mp4"
                                                     % (_name, _i)))]
            _t = time.perf_counter()
            _r = subprocess.run(_cmd, capture_output=True)
            if _r.returncode:
                print("  %-11s FAILED: %s"
                      % (_name, _r.stderr.decode()[-200:]))
                break
            _runs.append(time.perf_counter() - _t)
        if _runs:
            _m3[_name] = statistics.median(_runs)
            print("  %-11s %6.2fs   (%s)"
                  % (_name, _m3[_name], ", ".join("%.2f" % x for x in _runs)))
    if "yuv-blend" in _m3 and "gbrp" in _m3:
        print("  %-36s %+6.2fs"
              % ("the RGB round trip correctness needs",
                 _m3["gbrp"] - _m3["yuv-blend"]))
    if "fused" in _m3 and "gbrp" in _m3:
        print("  %-36s %+6.2fs"
              % ("fusing the layers into one crop",
                 _m3["fused"] - _m3["gbrp"]))

# ── AND WHAT IT COSTS TO MAKE, which is the other half ────────────
#
# The bytes above were pre-made, so the numbers are ffmpeg's alone.
# This is the Python side: the blur that makes the glow, against the
# copy that makes the core.
print("\nGenerating the layers (Python, per %d frames):" % N)
try:
    import numpy as np
    from app.services.ai_tracer import _TracerLayers
    _pts = [(int(300 + i * 4), int(900 - i * 6 + (i * i) // 40))
            for i in range(200)]
    _L = _TracerLayers(H, W, _pts, list(range(990, 1190)), len(_pts), 8.0)
    if _L.ok:
        for name, fn in (("glow_bytes", lambda n: _L.glow_bytes(n)),
                         ("core_bytes", lambda n: _L.core_bytes(n))):
            t = time.perf_counter()
            for i in range(N):
                fn(min(len(_pts), 2 + (i * len(_pts)) // N))
            print("  %-12s %6.2fs" % (name, time.perf_counter() - t))
    else:
        print("  (the layer object declined to build)")
except Exception as exc:  # noqa: BLE001
    print("  (skipped: %s: %s)" % (type(exc).__name__, exc))
