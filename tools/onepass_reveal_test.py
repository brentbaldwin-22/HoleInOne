"""The single pass asks for the line at the frame it is drawing.

THE BUG. `visible_count` is the frame loop's own rule for how much
of the tracer is up on a given frame, and the frame loop counts
frames of the RECORDING: its points carry source frame numbers and
its reveal schedule is bounded by them. The single pass's layer
closures are called with the OUTPUT frame index, which starts at
zero, and they passed it straight through.

So the question asked was "how much of the line is up on frame 3"
while frame 3 of the clip was frame 858 of the recording. That is a
different question, and it has a plausible-looking answer, which is
why it survived.

WHAT IT LOOKED LIKE, and why one swing hid it. On #2081 the clip
starts at f12, so the line came up twelve frames late -- a fifth of
a second -- and looked fine. On #2076 the clip starts at f855 and
the plotted points run f990..f1196: every output index fell below
the first point, `visible_count` returned 0 for all 306 tee frames,
and the tee tracer never appeared. On the same clip the green comet
was perfectly placed, because the comet's closure does the offset
and this one did not.

WHY THE EXISTING TEST MISSED IT. tracer_layers_only_test checks that
the layers match `draw()` GIVEN the same visible count. It never
checked that the single pass asks for the right one. Pinning that
the two agree about an answer says nothing about the question.
"""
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
from app.services import produce_onepass as P  # noqa: E402

W, H, FPS = 64, 48, 10.0
BW, BH = 20, 16
# The clip starts here in the recording. Chosen big enough that the
# output indices (0..19) cannot be mistaken for source frames.
TEE_START, TEE_DUR = 10.0, 2.0
GREEN_DUR = 1.0


class _Stub:
    """Stands in for `_TracerLayers`: records nothing, draws nothing."""
    ok = True
    x0, y0, x1, y1 = 8, 6, 8 + BW, 6 + BH

    def glow_bytes(self, n):
        return bytes(BW * BH * 3)

    def core_bytes(self, n, out=None):
        import numpy as np
        return np.zeros((BH, BW, 4), np.uint8)


asked = []

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    src = td / "tee.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=c=gray:s=%dx%d:r=%s:d=20" % (W, H, FPS),
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         str(src)], check=True)

    rep = P.build_clip(
        out_path=td / "out.mp4", tee_src=src, tee_start=TEE_START,
        tee_dur=TEE_DUR, green_src=src, green_start=0.0,
        green_dur=GREEN_DUR, fps=FPS, width=W, height=H,
        tracer={"layers": _Stub(), "visible_count": asked.append},
        comet_points=None, panels_dir=None, panel_spec=None,
        audio_src=None, clean_dir=None, upload_id=1, slot=0, force=True)

    ok_("the single pass ran", rep.get("ok"), str(rep.get("why"))[:200])

_want0 = int(round(TEE_START * FPS))          # 100
_n_tee = int(round(TEE_DUR * FPS))            # 20

ok_("it reports where the tee half starts in the recording",
    rep.get("tee_first_frame") == _want0, str(rep.get("tee_first_frame")))
ok_("the reveal is asked for at all", bool(asked))
if asked:
    ok_("...from the recording's own frame numbers, not the clip's",
        min(asked) == _want0, "lowest asked: %d, wanted %d"
        % (min(asked), _want0))
    ok_("...and it never asks past the cutover",
        max(asked) == _want0 + _n_tee - 1,
        "highest asked: %d, wanted %d" % (max(asked), _want0 + _n_tee - 1))
    # THE SHAPE OF THE OLD BUG, NAMED. Output indices start at zero;
    # a recording this clip starts 100 frames into never has one.
    ok_("...so no output index is ever handed over as a frame number",
        0 not in asked and all(f >= _want0 for f in asked),
        str(sorted(set(asked))[:6]))
    ok_("it asks once per layer per tee frame and not for the green",
        len(asked) == 2 * _n_tee, len(asked))

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
