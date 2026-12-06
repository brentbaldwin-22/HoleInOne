#!/usr/bin/env python3
"""A produced clip keeps the camera's resolution and frame rate.

THE RIGS SHOOT 1920x1080 AT 60 and said so on the stream card:
"Opened as 1920x1080 @ 60.0 — recorded by copy, the camera's own
H.264, no re-encode." The tracer render carries all of it, full
resolution and every frame, in the most expensive stage of the whole
produce. Then `splice_impact_clip` scaled to 720 and ran the output
through `fps=30`, and the clip that shipped held 22% of what the
camera recorded: 124M pixels per second down to 28M.

IT WAS NEVER A DELIVERY DECISION. `concat` requires its inputs to
agree on size and rate; those two filters make that true, and 720/30
were the signature's defaults. Nothing passed anything else. The
proof is the TEE-ONLY branch, which has no scale and no fps filter
and therefore always shipped 1080p60 -- whether a clip kept its
quality depended on whether the green camera was in the shot.

AND NO ENCODE NAMED A QUALITY, so all four generations ran at x264's
default CRF 23, each re-compressing the last one's artifacts.
Intermediates are near-transparent now and only the last encode
decides what the clip looks like.

    python3 tools/clip_quality_test.py
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import video  # noqa: E402
from app.services import intro_overlay  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-58s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


def capture(fn, *a, **kw):
    """Run something that shells out to ffmpeg, and return the argv."""
    seen = {}
    real = subprocess.run

    def fake(cmd, **k):
        if cmd and str(cmd[0]) == "ffmpeg":
            seen.setdefault("cmds", []).append([str(x) for x in cmd])
            Path(cmd[-1]).write_bytes(b"x" * 64)
            class R:  # noqa: E301
                returncode = 0
                stderr = b""
            return R()
        return real(cmd, **k)

    subprocess.run = fake
    try:
        fn(*a, **kw)
    finally:
        subprocess.run = real
    return seen.get("cmds") or []


print(__doc__.strip().splitlines()[0])

HAVE_FFMPEG = video.have_ffmpeg()

print("\n1. the quality policy is two numbers, not an accident")
check("intermediates are near-transparent",
      video.H264_CRF_INTERMEDIATE, 18)
check("the last encode is the delivery number", video.H264_CRF_FINAL, 20)
check("intermediates are the tighter of the two",
      video.H264_CRF_INTERMEDIATE < video.H264_CRF_FINAL)

print("\n2. the splice conforms to the tee instead of to 720p30")
import inspect  # noqa: E402
_sig = inspect.signature(video.splice_impact_clip)
check("no fixed height is baked into the signature",
      _sig.parameters["target_height"].default, None)
check("...nor a fixed frame rate",
      _sig.parameters["target_fps"].default, None)
_src = inspect.getsource(video.splice_impact_clip)
check("the tee source is probed for both", "probe_video_info" in _src)
check("...and an unreadable header still makes a clip",
      "or 720" in _src and "or 30.0" in _src)
check("the height is forced even for H.264", "% 2)" in _src)

print("\n2b. and so does the wizard's concat, which ships clips too")
# `splice_impact_clip` is the ascents produce. `concat_two_clips` is
# what "save and close" on the edit wizard builds its clip with, and
# it carried the identical 720/30 defaults -- so fixing only the
# first would have left the path the operator uses most at 720p30.
_sig2 = inspect.signature(video.concat_two_clips)
check("no fixed height in the wizard's path either",
      _sig2.parameters["target_height"].default, None)
check("...nor a fixed frame rate", _sig2.parameters["target_fps"].default,
      None)
check("it conforms to the first input",
      "probe_video_info" in inspect.getsource(video.concat_two_clips))

print("\n3. every encode in the chain names its quality")
# BY THE CONSTANT'S NAME, NOT ITS VALUE. Searching the source for
# "18" fails on `str(H264_CRF_INTERMEDIATE)` — and searching it for
# "20" PASSED on two functions that never mentioned a CRF at all,
# because some unrelated number in them happened to contain it. A
# check that reports success without looking at the thing it names is
# the one kind of test worse than no test.
#
# ...AND NOT BY THE CONSTANT'S NAME EITHER, NOW. The settings moved
# into `encode`, which names the CRF and the preset together, because
# an intermediate and a final are not the same job and were being
# encoded as though they were. This pinned the literal
# `str(H264_CRF_INTERMEDIATE)` and so reported four encodes as having
# stopped naming a quality on the commit that gave all of them one
# from a single place. What this section is for is that NO encode
# runs at x264's unstated default, and that is what it asks now.
_PROFILE = {"intermediate": "_venc()", "final": "_venc(final=True)"}
for _name, _fn, _want in (
        ("the accurate cut", video.cut_segment, "intermediate"),
        ("the composite", video.splice_impact_clip, "intermediate"),
        ("the wizard's concat", video.concat_two_clips, "intermediate"),
        ("the distance plate", intro_overlay.apply_distance_plate,
         "intermediate"),
        ("the intro overlay", intro_overlay.apply_intro_overlay, "final"),
        ("the web transcode", video.transcode_for_web, "final")):
    _s = inspect.getsource(_fn)
    _named = ('"-crf"' in _s and ("str(H264_CRF_%s)" % _want.upper()) in _s)
    _shared = _PROFILE[_want] in _s
    check("%s is encoded as %s, with a stated quality"
          % (_name, "an intermediate" if _want == "intermediate"
             else "the final"), _named or _shared)

# AND THE TWO PROFILES REALLY DIFFER, which is the point of splitting
# them: an intermediate is deleted and a final is served.
from app.services import encode as _enc  # noqa: E402
check("an intermediate and a final are not encoded alike",
      _enc.video_args() != _enc.video_args(final=True))
check("...and every one of them still names a CRF",
      "-crf" in _enc.video_args() and "-crf" in _enc.video_args(final=True))

print("\n4. and it holds when ffmpeg actually runs")
if not HAVE_FFMPEG:
    print("  (ffmpeg not installed — the real encode is not checked)")
else:
    import tempfile
    with tempfile.TemporaryDirectory() as _d:
        _d = Path(_d)
        _tee, _green = _d / "tee.mp4", _d / "green.mp4"
        for _p, _col in ((_tee, "green"), (_green, "blue")):
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                 "-i", "color=c=%s:s=1920x1080:r=60:d=6" % _col,
                 "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                 "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
                 "-c:a", "aac", "-pix_fmt", "yuv420p", str(_p)],
                check=True, timeout=180)
        _in = video.probe_video_info(_tee) or {}
        check("the fixture really is 1080p60",
              (_in.get("height"), round(float(_in.get("fps") or 0))),
              (1080, 60))
        _out = _d / "out.mp4"
        check("the splice succeeds",
              bool(video.splice_impact_clip(_tee, 3.0, _green, 2.0, _out)))
        _oi = video.probe_video_info(_out) or {}
        # THE WHOLE POINT, measured on the file rather than on argv.
        check("the clip keeps the camera's height", _oi.get("height"), 1080)
        check("...and its width", _oi.get("width"), 1920)
        check("...and every frame", round(float(_oi.get("fps") or 0)), 60)
        # AND THE TEE-ONLY BRANCH AGREES WITH IT NOW.
        _out2 = _d / "teeonly.mp4"
        check("a tee-only clip splices too",
              bool(video.splice_impact_clip(_tee, 3.0, None, 2.0, _out2)))
        _o2 = video.probe_video_info(_out2) or {}
        check("...at the same height as the dual-cam clip",
              _o2.get("height"), _oi.get("height"))
        check("...and the same rate",
              round(float(_o2.get("fps") or 0)),
              round(float(_oi.get("fps") or 0)))

    # AND THE WIZARD'S OWN COMPOSITE, measured the same way.
    if HAVE_FFMPEG:
        import tempfile as _tf
        with _tf.TemporaryDirectory() as _d2:
            _d2 = Path(_d2)
            _a, _b = _d2 / "a.mp4", _d2 / "b.mp4"
            for _p, _col in ((_a, "green"), (_b, "blue")):
                subprocess.run(
                    ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                     "-i", "color=c=%s:s=1920x1080:r=60:d=6" % _col,
                     "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                     "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
                     "-c:a", "aac", "-pix_fmt", "yuv420p", str(_p)],
                    check=True, timeout=180)
            _o3 = _d2 / "wiz.mp4"
            check("the wizard's concat succeeds",
                  bool(video.concat_two_clips(_a, 0.0, 3.0, _b, 0.0, 2.0,
                                              _o3)))
            _i3 = video.probe_video_info(_o3) or {}
            check("the wizard's clip keeps 1080", _i3.get("height"), 1080)
            check("...and 60fps", round(float(_i3.get("fps") or 0)), 60)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
