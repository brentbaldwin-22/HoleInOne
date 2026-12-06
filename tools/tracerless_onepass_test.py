"""A clip with no tracer is a clip, and the single pass makes it.

THE DECLINE THIS REMOVES. `_d3_one_pass` returned "no flight points
— nothing to draw" and handed the whole clip back to four encodes.
But a tracerless draft is a real product, not a failure: the ascent
search found no ball in the sky, the cutter heard a strike anyway,
and the legacy path cuts the frames either side of it with nothing
drawn on top. Falling back for the sake of a line nobody was going
to draw cost four encodes for no picture at all.

The clip never depended on the flight. The cutover, the comet and
the panels all happen without it, and the tracer is a LAYER -- so
with no tracer the layer is simply absent and the graph is shorter.

THE DISTINCTION THAT HAD TO SURVIVE. "No points" is a decision made
upstream. "I was given points and could not draw them" is something
going wrong, and producing a bare clip for that would silently drop
a tracer the legacy path would have managed. The first is now
produced; the second still declines.
"""
import ast
import subprocess
import sys
import tempfile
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
from app.services.produce_onepass import build_clip  # noqa: E402
from app.services.video import probe_video_info  # noqa: E402

# ── 1. THE DECLINE IS GONE, AND THE OTHER ONE IS NOT ────────────────
_f = next((n for n in ast.walk(ast.parse(ADMIN))
           if isinstance(n, ast.FunctionDef) and n.name == "_d3_one_pass"),
          None)
_src = ast.unparse(_f) if _f else ""
ok_("there is still a single-pass entry point", bool(_src))
ok_("an empty flight is no longer a reason to fall back",
    "nothing to draw" not in _src)
ok_("...and it says so on the report instead",
    "tracerless" in _src)
ok_("points it cannot draw IS still a reason to fall back",
    "the tracer geometry declined" in _src)
# The guard must be on the points, not on the render's own verdict:
# `_tr` is None when there was nothing to draw, and asking a None
# whether it is ok is the bug this shape avoids.
ok_("the geometry is only asked for when there are points to draw",
    "if pts:" in _src and _src.index("if pts:") < _src.index(
        "the tracer geometry declined"))

# ── 2. AND IT ACTUALLY PRODUCES ONE ─────────────────────────────────
W, H, FPS = 320, 240, 10.0
TEE, GREEN = 1.5, 1.0

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    src = td / "src.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc2=s=%dx%d:r=%s:d=6" % (W, H, FPS),
         "-f", "lavfi", "-i", "sine=f=440:d=6",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", str(src)], check=True)

    _rep = build_clip(
        out_path=td / "out.mp4", tee_src=src, tee_start=0.5, tee_dur=TEE,
        green_src=src, green_start=0.0, green_dur=GREEN,
        fps=FPS, width=W, height=H,
        tracer=None, comet_points=None,
        panels_dir=None, panel_spec=None,
        audio_src=src, audio_start=0.5,
        clean_dir=td, upload_id=1, slot=0, force=True)
    ok_("a clip with no tracer at all is produced", _rep.get("ok"),
        str(_rep.get("why") or _rep.get("error"))[:200])
    ok_("...with no layers in the graph", _rep.get("layers") == 0,
        str(_rep.get("layers")))
    ok_("...and still one ffmpeg invocation",
        _rep.get("ffmpeg_invocations") == 1, str(_rep.get("ffmpeg_invocations")))
    if _rep.get("ok"):
        _i = probe_video_info(td / "out.mp4", use_cache=False) or {}
        _want = TEE + GREEN
        ok_("...of the length it was asked for",
            abs(float(_i.get("duration") or 0) - _want) <= 0.25,
            "%.3fs against %.3fs" % (float(_i.get("duration") or 0), _want))
        ok_("...at the right size", int(_i.get("height") or 0) == H,
            str(_i.get("height")))

    # A TRACERLESS CLIP STILL GETS ITS COMET. The two are separate
    # flourishes on separate halves, and a swing whose ball was never
    # found in the tee sky may still have been plotted on the green.
    _cm = [{"frame": 2 + i, "x": 100.0 + i * 6, "y": 60.0 + i * 4}
           for i in range(6)]
    _rep2 = build_clip(
        out_path=td / "out2.mp4", tee_src=src, tee_start=0.5, tee_dur=TEE,
        green_src=src, green_start=0.0, green_dur=GREEN,
        fps=FPS, width=W, height=H,
        tracer=None, comet_points=_cm, comet_first_frame=0,
        panels_dir=None, panel_spec=None,
        audio_src=src, audio_start=0.5,
        clean_dir=td, upload_id=1, slot=1, force=True)
    ok_("a tracerless clip can still carry a green comet",
        _rep2.get("ok") and _rep2.get("layers") == 1,
        "%s layers=%s" % (_rep2.get("why"), _rep2.get("layers")))

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
