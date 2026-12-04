#!/usr/bin/env python3
"""The tee is rendered as far as it is SHOWN, and the sound is real.

39% OF THE MOST EXPENSIVE STEP WAS THROWN AWAY BY THE NEXT ONE. The
produce rendered the tee past the cutover on purpose:

    # The tee file must also carry the audio bed under the green
    # half, so render past the cutover even though that footage
    # is never shown.
    t_render_end = t1 + (_green_sec if green_path else 0.0)

and it could not carry any audio bed. `render_tracer_video` writes
frames through `FrameWriter`, which runs ffmpeg with `-an`; its output
has no audio stream at all. `splice_impact_clip` mapped `0:a?` against
it, matched nothing, and the clip shipped SILENT -- so every traced
clip paid for six extra seconds of 1080p60 decode, draw and encode in
service of a purpose that could never have been served.

On swing 1001 of #2031: rendered 52.981s-68.344s, shown 52.981s-
62.344s. 360 of 922 frames, out of an 84.6s render.

The audio comes from the raw recording now, handed to the splice as
its own input, so the renderer stops at the last frame anybody sees
AND the clip has sound.

    python3 tools/render_span_test.py
"""
import inspect
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402
from app.services import video  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


def streams(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True)
    return sorted(x.strip() for x in r.stdout.split() if x.strip())


print(__doc__.strip().splitlines()[0])
_adm = (ROOT / "backend/app/routers/admin.py").read_text()

print("\n1. the renderer stops where the clip does")
check("the shown span is named", "t_tee_end = t0 + tee_video_dur" in _adm)
check("the tracer writes to it, not to the audio-bed end",
      "write_end=int(round(t_tee_end * fps))" in _adm)
check("...and so does the tracerless cut",
      "cut_segment(src_path, _tee, t0, t_tee_end," in _adm)
check("nothing renders to t_render_end any more",
      "round(t_render_end * fps)" in _adm, False)

print("\n2. the sound comes from somewhere that has some")
check("the raw recording is handed over",
      "audio_path=_audio_from, audio_start_sec=_audio_at" in _adm)
_sp = inspect.getsource(video.splice_impact_clip)
check("the splice takes it as its own input",
      'audio_path: "Path | None" = None' in _sp)
check("...bounded on the input, so it cannot outrun the picture",
      '"-t", "%.3f" % _total' in _sp)
check("...and falls back to the old mapping when not given",
      '_ain, _amap = [], "0:a?"' in _sp)

if not video.have_ffmpeg():
    print("\n(ffmpeg missing — the composite itself is not checked)")
else:
    print("\n3. and it actually lands, measured on real files")
    with tempfile.TemporaryDirectory() as _d:
        d = Path(_d)
        raw = d / "raw.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", "testsrc2=s=320x240:r=30:d=20", "-f", "lavfi",
             "-i", "sine=f=500:d=20", "-c:v", "libx264", "-preset",
             "ultrafast", "-c:a", "aac", "-pix_fmt", "yuv420p", str(raw)],
            check=True, timeout=300)
        # A tracer render, exactly as the produce makes one: silent.
        tee, green = d / "tee.mp4", d / "green.mp4"
        for _p, _ss in ((tee, "5"), (green, "11")):
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-ss", _ss,
                 "-i", str(raw), "-t", "6", "-an", "-c:v", "libx264",
                 "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(_p)],
                check=True, timeout=300)
        check("a tracer render carries no audio", streams(tee), ["video"])
        _old = d / "old.mp4"
        video.splice_impact_clip(tee, 6.0, green, 6.0, _old)
        check("...so the composite was silent without a source",
              streams(_old), ["video"])
        _new = d / "new.mp4"
        check("the composite still builds",
              bool(video.splice_impact_clip(tee, 6.0, green, 6.0, _new,
                                            audio_path=raw,
                                            audio_start_sec=5.0)))
        check("...and now has sound", streams(_new), ["audio", "video"])
        _d_old = float((video.probe_video_info(_old) or {}).get("duration") or 0)
        _d_new = float((video.probe_video_info(_new) or {}).get("duration") or 0)
        # THE AUDIO MUST NOT STRETCH THE CLIP. Bounded on the input
        # rather than with `-shortest`, which would have cut the
        # picture instead whenever the sound ran out first.
        check("...at the same length", round(_d_new, 1), round(_d_old, 1))

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
