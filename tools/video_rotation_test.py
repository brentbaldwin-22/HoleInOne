"""A phone video held upright is coded landscape with a rotation flag.

probe_video_info must report the size the frames come out at, or the edit
stage is sized to the wrong shape and every plotted point lands wrong.
"""
import subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
from app.services.video import probe_video_info  # noqa: E402

fails = 0
def check(name, ok):
    global fails
    print(f"  {name:<60} {'ok' if ok else 'FAIL'}")
    fails += 0 if ok else 1

with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    base, rot = d / "base.mp4", d / "rot.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=640x360:rate=10:duration=1", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", str(base)], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-display_rotation",
                    "90", "-i", str(base), "-c", "copy", str(rot)], check=True)
    b = probe_video_info(base, use_cache=False)
    r = probe_video_info(rot, use_cache=False)
    check("an unrotated clip keeps its coded size", (b["width"], b["height"]) == (640, 360))
    check("a rotated clip reports the size its frames come out at",
          (r["width"], r["height"]) == (360, 640))
print("all good" if not fails else f"FAIL: {fails}")
sys.exit(1 if fails else 0)
