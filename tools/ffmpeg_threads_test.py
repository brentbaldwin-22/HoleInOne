"""Every ffmpeg thread pool is bounded, and where the flag goes.

THE BUG. `-threads` is not a global option. It is a codec option,
and it reaches exactly the codec it sits in front of. Every flag was
emitted once, before the first `-i`, with a comment claiming "all
three pools are set together". They were not: in that position
`-threads` reached the FIRST INPUT'S DECODER and nothing else --
not the second input, not the final encoder, not the clean
composite's.

So libx264 auto-detected. `av_cpu_count()` reads the affinity mask,
not the cgroup quota, so on a container showing 32 cores with one
core of quota it started roughly 48 encoder threads. Measured on a
4-core box: 13 threads with the old placement, 4 with `-threads` on
the output as well, and 28 against 6 through the real pipeline with
the limit off and on.

`-filter_threads` and `-filter_complex_threads` ARE global and were
always right. Those two were never the problem, which is why the
total looked plausible.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

FAIL, RAN = [], []


def ok_(name, cond, detail=""):
    print("%-4s %s%s" % ("ok" if cond else "FAIL", name,
                         "" if cond else "  (%s)" % detail))
    RAN.append(name)
    if not cond:
        FAIL.append(name)


print(__doc__.strip().splitlines()[0])
os.environ["GR_FFMPEG_THREADS"] = "1"
import importlib  # noqa: E402

from app.services import encode  # noqa: E402

importlib.reload(encode)
from app.services import onepass as OP  # noqa: E402

importlib.reload(OP)

# ── 1. THE FLAGS THEMSELVES ─────────────────────────────────────────
ok_("the global flags are the two that are actually global",
    encode.thread_args() == ["-threads", "1", "-filter_threads", "1",
                             "-filter_complex_threads", "1"],
    str(encode.thread_args()))
ok_("a codec gets its own -threads",
    encode.codec_threads() == ["-threads", "1"],
    str(encode.codec_threads()))
ok_("...and it travels with the encoder settings",
    encode.video_args(final=True)[:2] == ["-threads", "1"],
    str(encode.video_args(final=True)))
os.environ["GR_FFMPEG_THREADS"] = "0"
importlib.reload(encode)
ok_("0 still hands every decision back to ffmpeg",
    encode.thread_args() == [] and encode.codec_threads() == []
    and "-threads" not in encode.video_args(),
    "the escape hatch is gone")
os.environ["GR_FFMPEG_THREADS"] = "1"
importlib.reload(encode)
importlib.reload(OP)

# ── 2. WHERE THEY LAND IN A REAL COMMAND ────────────────────────────
_cap = {}


class _Fake:
    def __init__(self, cmd, **kw):
        _cap["cmd"] = cmd
        raise RuntimeError("captured")


_real, OP.subprocess.Popen = OP.subprocess.Popen, _Fake
try:
    with tempfile.TemporaryDirectory() as _td:
        _td = Path(_td)
        try:
            OP.run(out_path=_td / "o.mp4",
                   sources=[{"path": "/t/tee.mp4", "args": ["-ss", "1"]},
                            {"path": "/t/green.mp4", "args": ["-ss", "9"]}],
                   layers=[OP.Layer("over", 10, 10, 100, 80, lambda i: b"")],
                   panels=[{"path": "/t/p.png", "xy": "40:40"}],
                   audio={"path": "/t/tee.mp4", "args": ["-ss", "1"]},
                   duration=10.6, height=1080, fps=60.0, from_cache=True,
                   clean_out=_td / "c.mp4")
        except Exception:  # noqa: BLE001
            pass
finally:
    OP.subprocess.Popen = _real

_cmd = _cap.get("cmd") or []
ok_("a command was captured", bool(_cmd))
_s = " ".join(_cmd)
# EVERY -i THAT NAMES A FILE gets a decoder bound. The raw pipes do
# not need one: rawvideo has no threaded decoder to size.
_files = [i for i, a in enumerate(_cmd)
          if a == "-i" and str(_cmd[i + 1]).endswith((".mp4", ".mov"))]
_recordings = [i for i in _files if "tee.mp4" in _cmd[i + 1]
               or "green.mp4" in _cmd[i + 1]]
ok_("there are recordings to decode", len(_recordings) >= 2,
    str(len(_recordings)))
ok_("each recording's decoder is bounded",
    all(_cmd[i - 2] == "-threads" for i in _recordings[:2]),
    str([_cmd[i - 3:i + 2] for i in _recordings[:2]]))

# AND EVERY ENCODER. This is the one that was missing.
_enc = [i for i, a in enumerate(_cmd) if a == "libx264"]
ok_("both outputs encode with libx264", len(_enc) == 2, str(len(_enc)))
ok_("every encoder is bounded, which is the bug this pins",
    all(_cmd[i - 3] == "-threads" for i in _enc),
    str([_cmd[i - 4:i + 1] for i in _enc]))
ok_("the filter pools are still set once, globally",
    _s.count("-filter_threads") == 1
    and _s.count("-filter_complex_threads") == 1)

# ── 3. AND IT IS TRUE OF THE RUNNING PROCESS, NOT JUST THE ARGV ─────
#
# The flag being present and the process running one thread are
# different claims, and the first one was true all along.
with tempfile.TemporaryDirectory() as _td:
    _td = Path(_td)
    _src = _td / "s.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc2=s=1280x720:r=30:d=6", "-f", "lavfi", "-i",
         "sine=f=440:d=6", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(_src)], check=True)

    def _peak(n):
        os.environ["GR_FFMPEG_THREADS"] = str(n)
        importlib.reload(encode)
        importlib.reload(OP)
        r = OP.run(out_path=_td / ("o%s.mp4" % n),
                   sources=[{"path": str(_src), "args": ["-ss", "0"]}],
                   layers=[], panels=[],
                   audio={"path": str(_src), "args": ["-ss", "0"]},
                   duration=4.0, height=720, fps=30.0, from_cache=True)
        return r

    _r1 = _peak(1)
    _r0 = _peak(0)
    ok_("the encode runs", _r1.get("ok") and _r0.get("ok"))
    ok_("the thread count asked for is on the record",
        _r1.get("ffmpeg_threads_asked") == 1)
    ok_("...and what ffmpeg actually started is measured",
        _r1.get("ffmpeg_peak_threads") is not None,
        str(_r1.get("ffmpeg_peak_threads")))
    # NOT EQUAL TO ONE, and that is correct: ffmpeg runs its own
    # demux, mux and filter threads on top of the codec pool.
    ok_("bounding the codecs really does bound the process",
        _r1["ffmpeg_peak_threads"] < _r0["ffmpeg_peak_threads"],
        "limited %s against auto %s" % (_r1.get("ffmpeg_peak_threads"),
                                        _r0.get("ffmpeg_peak_threads")))
os.environ["GR_FFMPEG_THREADS"] = "1"
importlib.reload(encode)
importlib.reload(OP)

# ── 4. THE POOLS THAT ARE NOT ffmpeg's ──────────────────────────────
_MAIN = (ROOT / "backend/app/main.py").read_text()
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
           "NUMEXPR_NUM_THREADS"):
    ok_("%s is bounded before numpy is imported" % _v, _v in _MAIN)
ok_("...from the quota, not from the host's core count",
    "effective_cpus" in _MAIN)
ok_("...and set early, before the app's own imports",
    _MAIN.index("OMP_NUM_THREADS") < _MAIN.index("from fastapi import"))
ok_("OpenCV's pool is still tuned at startup",
    "tune_opencv" in _MAIN)

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
