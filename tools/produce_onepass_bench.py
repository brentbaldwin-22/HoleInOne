#!/usr/bin/env python3
"""build_clip end to end: real tracer geometry, comet, panels, cache."""
import os, statistics, sys, time
from pathlib import Path
sys.path.insert(0, "/home/user/HoleInOne/backend")
import cv2; cv2.setNumThreads(1)
from app.services.ai_tracer import render_tracer_video
from app.services.produce_onepass import build_clip

B = Path(os.environ.get("BENCH_DIR")
         or (Path(os.environ.get("TMPDIR", "/tmp")) / "produce_bench"))
TEE, GRN = B/"tee_src.mp4", B/"green_src.mp4"
TEE_V, GRN_V, FPS, W, H = 4.0, 2.0, 60.0, 1920, 1080

TRACK = [{"frame": 300+i, "found": True,
          "x": 900+i*7.0, "y": 900-i*11.0+0.04*i*i} for i in range(40)]
COMET = [{"frame": 20+i, "x": 800+i*9.0, "y": 400+i*7.0} for i in range(14)]
PANEL = dict(player_name="A Player", course_name="Test GC", hole_number=8,
             par=4, yardage=150, target_xy=(900, 500), plate_text="12 ft",
             plate_rest_at_sec=4.0)

def tracer():
    return render_tracer_video(
        input_path=None, output_path=None,
        ball_rest_xy_native=(900.0, 900.0), impact_frame_idx=300,
        track_frames=TRACK, layers_only=True, size_hint=(W, H, FPS))

def go(out, **kw):
    return build_clip(out_path=B/out, tee_src=TEE, tee_start=5.0,
                      tee_dur=TEE_V, green_src=GRN, green_start=8.0,
                      green_dur=GRN_V, fps=FPS, width=W, height=H,
                      tracer=tracer(), comet_points=COMET,
                      comet_first_frame=18, panels_dir=B/"ipan",
                      panel_spec=PANEL, audio_src=TEE, audio_start=5.0,
                      clean_dir=B, upload_id=2081, slot=3, **kw)

REPS = int(os.environ.get("REPS", "1"))
print("%-34s %8s %6s %7s %7s %s" % ("", "wall", "cache", "ffmpeg", "encoders", "out"))
rs = [go("int_initial.mp4") for _ in range(REPS)]
r = rs[-1]
if not r["ok"]:
    print("initial FAILED:", r.get("error", r.get("why"))[:400]); sys.exit(1)
print("%-34s %7.2fs %6s %7d %8d  %.2f MB (cache %.1f MB)"
      % ("initial production", statistics.median(x["seconds"] for x in rs),
         r["cache"], r["ffmpeg_invocations"], r["encoder_outputs"],
         r["out_bytes"]/1e6, r.get("clean_bytes", 0)/1e6))
print("   layers %d  tracer box %s  comet box %s  draw %.2fs  panels %.2fs"
      % (r["layers"], r.get("tracer_box"), r.get("comet_box"),
         r.get("draw_sec", 0), r.get("panel_sec", 0)))
rs = [go("int_edit.mp4") for _ in range(REPS)]
r2 = rs[-1]
print("%-34s %7.2fs %6s %7d %8d  %.2f MB"
      % ("tracer edit (cache)", statistics.median(x["seconds"] for x in rs),
         r2["cache"], r2["ffmpeg_invocations"], r2["encoder_outputs"],
         r2["out_bytes"]/1e6))
# boundaries change -> the cache must miss
r3 = go("int_bound.mp4", cache_extra={"boundary": "moved"})
print("%-34s %7.2fs %6s %7d %8d"
      % ("after a boundary change", r3["seconds"], r3["cache"],
         r3["ffmpeg_invocations"], r3["encoder_outputs"]))
