"""What each tracer style costs, through the real single pass.

NOT A MICRO-BENCHMARK. `glow_cost_bench` prices the ffmpeg side with
pre-made buffers; this runs the actual layer objects -- the blur, the
fills, the pipes and the overlays -- so the number includes drawing
the line as well as compositing it.

Threads are pinned to one before `encode` is imported: production
has one core and this box has four.

THE SOURCE IS SYNTHETIC and the absolute times are not what a
fairway costs. The comparison between the rows is the point, and
every row sees the same source, the same geometry, the same reveal
and the same cache state.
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
from app.services import tracer_style as T  # noqa: E402
from app.services.ai_tracer import make_tracer_layers  # noqa: E402

W, H, FPS, SECONDS = 1920, 1080, 60.0, 11.5
N = int(round(SECONDS * FPS))
TEE_FRAMES = int(round(5.1 * FPS))        # the cutover, as on #2076
REPS = int(os.environ.get("REPS", "3"))
# A flight of the shape the rigs actually see.
PTS = [(300 + int(i * 11), 980 - int(9.0 * i) + int(i * i * 0.045))
       for i in range(130)]
FR = list(range(120, 120 + 130))


def _layers_for(name):
    """The real layer object, wired the way the produce wires it."""
    L = make_tracer_layers(H, W, PTS, FR, len(PTS), 8.0, name)
    if not L.ok:
        raise RuntimeError("%s: layers declined" % name)
    _lw, _lh = L.x1 - L.x0, L.y1 - L.y0
    _has = bool(getattr(L, "has_glow", True))
    _zg, _zc = b"\x00" * (_lw * _lh * 3), b"\x00" * (_lw * _lh * 4)
    _buf = {}

    def _vc(i):
        # A plain reveal: the tip advances evenly across the tee half.
        return max(0, min(len(PTS), (i * len(PTS)) // TEE_FRAMES))

    def _glow(i):
        return (L.glow_bytes(_vc(i)) or _zg) if i < TEE_FRAMES else _zg

    def _core(i):
        if i >= TEE_FRAMES:
            return _zc
        a = L.core_bytes(_vc(i), out=_buf.get("b"))
        if a is None:
            return _zc
        _buf["b"] = a
        return a.tobytes()

    out = []
    if _has:
        out.append(OP.Layer("screen", L.x0, L.y0, _lw, _lh, _glow))
    out.append(OP.Layer("over", L.x0, L.y0, _lw, _lh, _core))
    return out, (_lw, _lh), _has


print(__doc__.strip().splitlines()[0])
print("threads=1  %dx%d@%g  %.1fs (%d frames)  reps=%d\n"
      % (W, H, FPS, SECONDS, N, REPS))

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    src = td / "src.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc2=s=%dx%d:r=%s:d=%s" % (W, H, FPS, SECONDS + 1),
         "-f", "lavfi", "-i", "sine=f=440:d=%s" % (SECONDS + 1),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)], check=True)

    meds = {}
    for name in T.names():
        runs, box, has = [], None, None
        for i in range(REPS):
            layers, box, has = _layers_for(name)
            t = time.perf_counter()
            rep = OP.run(out_path=td / ("o-%s-%d.mp4" % (name, i)),
                         sources=[{"path": str(src), "args": ["-ss", "0"]}],
                         layers=layers, panels=[],
                         audio={"path": str(src), "args": ["-ss", "0"]},
                         duration=SECONDS, height=H, fps=FPS,
                         from_cache=True, timeout=900)
            if not rep.get("ok"):
                print("%-18s FAILED: %s" % (name, str(rep.get("error"))[:200]))
                runs = []
                break
            runs.append(time.perf_counter() - t)
        if runs:
            meds[name] = statistics.median(runs)
            print("%-18s %6.2fs   box %dx%d  %d layer(s)   (%s)"
                  % (name, meds[name], box[0], box[1], 2 if has else 1,
                     ", ".join("%.2f" % r for r in runs)))

    if "glow" in meds:
        print()
        for name, m in meds.items():
            if name == "glow":
                continue
            print("%-30s %+6.2fs   %.1f%% faster than the glow"
                  % (name, m - meds["glow"],
                     100.0 * (meds["glow"] - m) / meds["glow"]))
