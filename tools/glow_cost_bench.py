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
