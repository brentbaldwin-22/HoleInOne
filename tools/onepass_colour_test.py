"""The single pass puts the right colours in the right places.

TWO BUGS THIS EXISTS FOR, both of which looked like a working clip
until somebody watched one.

A MAGENTA RECTANGLE OVER THE TRACER'S BOX. The glow goes on with
`blend=all_mode=screen`, and blend works on whatever planes it is
given -- yuv420p, where black is Y=16 U=128 V=128. Screen is
1-(1-a)(1-b), so the empty part of the glow layer, which is most of
it, drove the chroma towards white instead of leaving the picture
alone. Cropping the layer to its bounding box is what made it a
rectangle rather than a whole ruined frame.

AN ORANGE TRACER. Every buffer in these pipes is drawn by OpenCV, so
the bytes are BGR; the pipes said `rgb24` and `rgba`. The broadcast
blue the legacy path draws, RGB 40,110,255, arrived as RGB
255,110,40.

Neither is pinned by a string: the graph is run, and the pixels that
come out are read back.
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
from app.services import onepass  # noqa: E402

W, H = 160, 120
FPS, N = 10.0, 5
# A base the blend cannot be mistaken for: no channel at 0 or 255.
BASE_RGB = (51, 102, 170)
# The tracer's real core, as OpenCV holds it and as it should appear.
CORE_BGR = (255, 110, 40)
CORE_RGB = (40, 110, 255)
# The box the layers are cropped to -- even sides, off the origin, so
# a layer pasted back at 0,0 would be caught.
BX, BY, BW, BH = 40, 30, 60, 40


def _pixel(path, t, x, y):
    """One pixel of one frame, as RGB, through ffmpeg itself."""
    out = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", "%.3f" % t, "-i", str(path),
         "-frames:v", "1", "-filter_complex",
         "crop=1:1:%d:%d,format=rgb24" % (x, y),
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True)
    b = out.stdout[:3]
    return tuple(b) if len(b) == 3 else None


def _near(got, want, tol=12):
    return got is not None and all(
        abs(int(a) - int(b)) <= tol for a, b in zip(got, want))


with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    src = td / "src.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=c=0x%02x%02x%02x:s=%dx%d:r=%s:d=2"
         % (*BASE_RGB, W, H, FPS), "-c:v", "libx264", "-preset",
         "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", str(src)],
        check=True)

    # ── THE LAYERS: EMPTY GLOW, ONE OPAQUE CORE STRIPE ────────────
    #
    # The glow is empty on every frame. That is the case that went
    # wrong: an empty screen layer must change nothing at all.
    _zero_glow = bytes(BW * BH * 3)
    _core = bytearray(BW * BH * 4)
    # A stripe down the middle of the box, opaque, in OpenCV's order.
    for _r in range(BH):
        for _c in range(20, 40):
            _o = (_r * BW + _c) * 4
            _core[_o:_o + 4] = bytes((*CORE_BGR, 255))
    _core = bytes(_core)

    layers = [
        onepass.Layer("screen", BX, BY, BW, BH, lambda i: _zero_glow),
        onepass.Layer("over", BX, BY, BW, BH, lambda i: _core),
    ]
    ok_("a screened layer is piped as BGR, not RGB",
        layers[0].pix_fmt == "bgr24", layers[0].pix_fmt)
    ok_("...and one with alpha as BGRA",
        layers[1].pix_fmt == "bgra", layers[1].pix_fmt)

    out = td / "out.mp4"
    rep = onepass.run(
        out_path=out, sources=[{"path": str(src), "args": ["-ss", "0"]}],
        layers=layers, panels=[], audio=None, duration=N / FPS,
        height=H, fps=FPS, from_cache=False, tee_dur=N / FPS,
        green_dur=None, clean_out=None, tail_sec=0.0, timeout=120)
    ok_("the single pass runs at all", rep.get("ok"),
        str(rep.get("error"))[:300])

    if rep.get("ok"):
        _t = 2.0 / FPS
        # ── OUTSIDE THE BOX: UNTOUCHED ────────────────────────────
        ok_("the picture outside the layer box is the picture",
            _near(_pixel(out, _t, 8, 8), BASE_RGB),
            str(_pixel(out, _t, 8, 8)))
        # ── INSIDE THE BOX, OFF THE STRIPE: ALSO UNTOUCHED ────────
        #
        # THE MAGENTA. This read 0xba1e-ish before the blend was moved
        # into gbrp -- the whole rectangle, every frame.
        _in_box = _pixel(out, _t, BX + 5, BY + 20)
        ok_("an empty glow layer leaves the box alone",
            _near(_in_box, BASE_RGB), str(_in_box))
        # ── THE STRIPE: THE TRACER'S OWN BLUE, NOT ITS MIRROR ─────
        _on = _pixel(out, _t, BX + 30, BY + 20)
        ok_("the core lands inside the box",
            _on is not None and not _near(_on, BASE_RGB, 20), str(_on))
        ok_("...in broadcast blue, the colour the legacy path draws",
            _near(_on, CORE_RGB, 36), "%s wanted ~%s" % (_on, CORE_RGB))
        ok_("...and not red and blue swapped",
            not _near(_on, CORE_BGR, 36), str(_on))

print("%s  %d check(s)%s"
      % ("FAILED" if FAIL else "all good", len(RAN),
         ("  " + ", ".join(FAIL)) if FAIL else ""))
sys.exit(1 if FAIL else 0)
