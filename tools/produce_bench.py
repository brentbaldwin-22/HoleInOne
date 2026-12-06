#!/usr/bin/env python3
"""What the produce costs, measured, on a given number of cores.

THE BASELINE THIS EXISTS TO MOVE. A six-second deliverable reported
91.4s: ffmpeg overlay 26.1, render tracer 24.5, ffmpeg composite
23.6, ffmpeg cut 15.2, thumbnail 0.4, everything else 1.6.

WHAT THE PIPELINE ACTUALLY DOES, read off the code rather than
guessed. A tee+green swing encodes the same six seconds FOUR times:

  1. render_tracer_video  decodes the tee recording, draws the line,
                          encodes the tee half   (FrameWriter -> ffmpeg)
  2. the green half       a comet layer written as PNGs, or a plain
                          cut_segment of the recording
  3. splice_impact_clip   decodes both halves, concatenates, encodes
  4. apply_intro_overlay  decodes that, draws the panels, encodes

plus a clean pre-overlay copy and a thumbnail. Every one of those is
`libx264 -preset veryfast`, intermediates at CRF 18 and the final at
CRF 20, and NOT ONE of them names a thread count -- so x264 starts a
thread per core the host reports (16 on the production box) inside a
one-core quota.

This measures the parts that can be measured without a database or
real footage: the encode, the thread settings, and the per-frame
tracer composite. Run it before and after a change.

    python3 tools/produce_bench.py            # 1 core, the usual case
    python3 tools/produce_bench.py --cores 4
"""
import argparse
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# The real shape of the work: 1080p60, six seconds, 360 frames.
W, H, FPS, SECONDS = 1920, 1080, 60, 6
FRAMES = FPS * SECONDS


def _pin(cores):
    """Run the next command on `cores` of them, as production is."""
    if cores and shutil.which("taskset"):
        return ["taskset", "-c", ",".join(str(i) for i in range(cores))]
    return []


def _time(cmd, cores):
    t0 = time.perf_counter()
    subprocess.run([*_pin(cores), *cmd], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return time.perf_counter() - t0


def fixture(tmp: Path, cores: int) -> Path:
    """A stand-in recording. Not the real footage -- nobody's clips are
    in a test container -- so absolute numbers differ from production.
    RATIOS between settings are what this is for, and they hold."""
    src = tmp / "src_1080p60.mp4"
    if src.exists():
        return src
    subprocess.run([
        *_pin(cores), "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=%dx%d:rate=%d:duration=20"
                             % (W, H, FPS),
        "-f", "lavfi", "-i", "sine=frequency=300:duration=20",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-ac", "2",
        "-g", "120", str(src)], check=True)
    return src


def encodes(src: Path, tmp: Path, cores: int, reps: int) -> None:
    """One encode of the six seconds, every way it could be asked for.

    The produce runs four of these. Whatever a single one costs,
    multiply by four for the floor the current shape cannot go below.
    """
    print("\n── one 6s encode, %d core(s) ─────────────────────────" % cores)
    print("%-28s %8s  %8s" % ("", "median", "MB"))
    rows = []
    for preset in ("veryfast", "superfast", "ultrafast"):
        for crf in (18, 20, 23):
            out = tmp / f"enc_{preset}_{crf}.mp4"
            ts = [_time(["ffmpeg", "-y", "-loglevel", "error", "-threads",
                         "1", "-ss", "5", "-i", str(src), "-t",
                         str(SECONDS), "-c:v", "libx264", "-preset", preset,
                         "-crf", str(crf), "-pix_fmt", "yuv420p", "-an",
                         str(out)], cores) for _ in range(reps)]
            mb = out.stat().st_size / 1e6 if out.exists() else 0.0
            rows.append((preset, crf, statistics.median(ts), mb))
            print("%-28s %7.2fs  %7.2f" % ("%s crf %d" % (preset, crf),
                                           statistics.median(ts), mb))
    _vf = [r for r in rows if r[0] == "veryfast" and r[1] == 20][0]
    print("\n  veryfast crf20 is what every stage uses today.")
    for p in ("superfast", "ultrafast"):
        r = [x for x in rows if x[0] == p and x[1] == 20][0]
        print("  %-10s crf20: %.0f%% of the time, %.1fx the bytes"
              % (p, 100.0 * r[2] / _vf[2], r[3] / max(_vf[3], 1e-9)))
    print("  An INTERMEDIATE is deleted, so its bytes do not matter and "
          "its\n  seconds do. The final is served, so its bytes do.")


def threads(src: Path, tmp: Path, cores: int, reps: int) -> None:
    """What x264 does when nobody tells it how many cores there are.

    The production box reports 16 and allows one. Every ffmpeg call in
    the pipeline is silent on threads, so x264 starts 16 of them to
    share a single core's quota.
    """
    print("\n── thread settings, %d core(s) ───────────────────────" % cores)
    for label, extra in (
        ("as the pipeline runs today", []),
        ("-threads 1", ["-threads", "1"]),
        ("-threads 1 + filter threads 1",
         ["-threads", "1", "-filter_threads", "1",
          "-filter_complex_threads", "1"]),
    ):
        ts = [_time(["ffmpeg", "-y", "-loglevel", "error", *extra,
                     "-ss", "5", "-i", str(src), "-t", str(SECONDS),
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                     "-pix_fmt", "yuv420p", "-an",
                     str(tmp / "thr.mp4")], cores) for _ in range(reps)]
        print("%-32s %7.2fs" % (label, statistics.median(ts)))


def composite(reps: int) -> None:
    """The tracer's per-frame cost, and what it is spent on.

    `_TracerLayers` already draws incrementally into a region of
    interest -- the line is extended, not redrawn. What is left per
    frame is the composite onto the live frame, and it converts the
    whole region to float32 and back to do it.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        print("\n(opencv/numpy unavailable — skipping the composite)")
        return
    cv2.setNumThreads(1)
    print("\n── the tracer composite, per frame ───────────────────")
    # A late frame, when the line spans most of the picture and most
    # of the frames are.
    rh, rw = 760, 1500
    frame = np.random.randint(0, 255, (H, W, 3), np.uint8)
    glow = np.zeros((rh, rw, 3), np.uint8)
    cv2.line(glow, (10, rh - 10), (rw - 10, 10), (255, 220, 120), 25)
    inv_f = np.ones((rh, rw, 3), np.float32)
    pre_f = np.zeros((rh, rw, 3), np.float32)
    cv2.line(inv_f, (10, rh - 10), (rw - 10, 10), (0.0, 0.0, 0.0), 9)
    cv2.line(pre_f, (10, rh - 10), (rw - 10, 10), (255.0,) * 3, 9)
    inv_u = np.clip(inv_f * 255.0, 0, 255).astype(np.uint8)
    pre_u = np.clip(pre_f, 0, 255).astype(np.uint8)
    ginv = cv2.bitwise_not(glow)
    s1 = np.empty((rh, rw, 3), np.uint8)
    s2 = np.empty((rh, rw, 3), np.uint8)

    def old():
        roi = frame[0:rh, 0:rw]
        cv2.bitwise_not(cv2.multiply(cv2.bitwise_not(roi),
                                     cv2.bitwise_not(glow),
                                     scale=1.0 / 255.0), dst=roi)
        roi[:] = (roi.astype(np.float32) * inv_f + pre_f).astype(np.uint8)

    def new():
        roi = frame[0:rh, 0:rw]
        cv2.bitwise_not(roi, dst=s1)
        cv2.multiply(s1, ginv, dst=s1, scale=1.0 / 255.0)
        cv2.bitwise_not(s1, dst=roi)
        cv2.multiply(roi, inv_u, dst=s2, scale=1.0 / 255.0)
        cv2.add(s2, pre_u, dst=roi)

    def run(fn):
        fn()
        t0 = time.perf_counter()
        for _ in range(reps * 40):
            fn()
        return (time.perf_counter() - t0) / (reps * 40)

    a, b = run(old), run(new)
    for label, dt in (("float32 round trip", a), ("8-bit, no alloc", b)):
        print("%-32s %7.2f ms  -> %5.2fs over %d frames"
              % (label, dt * 1e3, dt * FRAMES, FRAMES))
    print("%-32s %7.2fx" % ("speedup", a / b))
    # SAME PICTURE OR IT IS NOT A SPEEDUP. The tracer's appearance is
    # not up for negotiation, so the two are compared pixel for pixel.
    g = frame.copy()
    frame[:] = g; old(); o1 = frame[0:rh, 0:rw].copy()
    frame[:] = g; new(); o2 = frame[0:rh, 0:rw].copy()
    d = cv2.absdiff(o1, o2)
    print("%-32s max %d, mean %.4f"
          % ("difference between the two", int(d.max()), float(d.mean())))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cores", type=int, default=1)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--only", default="", help="encodes|threads|composite")
    a = ap.parse_args()
    if not shutil.which("ffmpeg"):
        print("ffmpeg not on PATH — nothing to measure")
        return 2
    tmp = Path(os.environ.get("BENCH_DIR")
               or (Path(os.environ.get("TMPDIR", "/tmp")) / "produce_bench"))
    tmp.mkdir(parents=True, exist_ok=True)
    print(__doc__.strip().splitlines()[0])
    print("fixtures in %s" % tmp)
    src = fixture(tmp, a.cores)
    want = a.only or "encodes,threads,composite"
    if "composite" in want:
        composite(a.reps)
    if "threads" in want:
        threads(src, tmp, a.cores, a.reps)
    if "encodes" in want:
        encodes(src, tmp, a.cores, a.reps)
    return 0


if __name__ == "__main__":
    sys.exit(main())
