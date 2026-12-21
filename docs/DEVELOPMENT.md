# GolfReelz — development reference

Concise on purpose. Keep it current; a fresh session should be productive from this
plus `CLAUDE.md`. Deeper design notes: `docs/` (shot-detection-architecture.md,
continuous-capture-design.md, field-deployment.md, green-parity.md).

## Product and stack

GolfReelz turns par-3 shots into produced clips (tracer, green view, distance plate)
and a per-golfer gallery plus broadcast channels. Repo `HoleInOne`, product GolfReelz.

- **Backend**: FastAPI + SQLAlchemy (`backend/app`), PostgreSQL on Render, SQLite locally
  (`golfreelz.db`). ffmpeg shells out for every clip. Python 3.12 in the image.
- **Frontend**: React 18 + Vite SPA (`frontend/src`), built into the same image and
  served by FastAPI. No test framework; `tools/*_test.mjs` are plain Node scripts.
- **Pi agent**: `pi-agent/`, Python on two Raspberry Pis at the course (tee rig, green rig).
- **Cameras**: Hanwha IP cameras (RTSP, SUNAPI), paired tee/green per hole.

## Deploy

`main` only, no feature branches. Render deploys `origin/main` (Dockerfile; disk at
`/var/data`; health `/health`). A push is the deploy for `backend/` and `frontend/`.
**`pi-agent/` is not deployed by a push**: run `sudo /opt/golfreelz-agent/update.sh`
on each rig. Say so whenever handing over a `pi-agent/` change. Tailscale is up on the
tee rig, so remote update may be possible.

## Key files

| Area | File | Role |
|---|---|---|
| API | `backend/app/routers/admin.py` (45k lines) | Admin API, wizard, produce orchestration, distance, calibration |
| | `routers/production_flow.py` | "Production Flow" cutting room; clip broadcast/approve/delete |
| | `routers/broadcast.py`, `public.py`, `cameras.py` | Broadcast channels + reels; public site; camera heartbeat/uploads |
| Model | `backend/app/models.py`, `main.py` | Tables, startup migrations (generic ADD COLUMN backstop), static mounts |
| Detection | `services/audio1.py`, `pose_swing.py`, `swingfind`/`pi_swingfind.py` | Find swings in a long recording |
| | `services/greencrawl.py`, `greendescent.py`, `greenrest.py`, `ball_vanish.py` | Green-camera ball landing / rest |
| Tracer | `services/ai_tracer.py` (16k lines), `tracer.py`, `tracer_style.py` | Flight geometry + line rendering |
| Produce | `services/onepass.py`, `produce_onepass.py`, `intro_overlay.py`, `encode.py`, `produce_queue.py` | Single-encode clip build, panels, distance plate, TO HOLE stake |
| Measure | `services/green_calibration.py`, `ctp.py`, `geom_calibration.py` | Green homography, pixels to feet, distance to pin |
| Media | `services/reel.py`, `retention.py`, `storage.py` | Channel reels (concat -c copy), disk sweeps |
| Pi | `pi-agent/agent/copycap.py`, `tee.py`, `green.py`, `copyengine.py`, `cutqueue.py` | Segment ring, trigger, extract, upload |
| UI | `frontend/src/pages/AdminProduction.jsx` (24k lines) | The edit wizard / Click-to-plot / calibration rail |
| | `components/GreenBookCalibrator.jsx`, `pages/Watch.jsx` | Book-overlay calibration; broadcast viewer (iOS fullscreen) |

## Camera and Pi architecture

Per hole: tee camera + green camera, each on its own Pi. Each agent runs a continuous
ffmpeg **segment ring** (1 s MPEGTS segments, ~155 s window; `copycap.SegmentRing`) that
records by stream-copying the camera's own H.264. Triggers (tee motion + audio) decide
which span to extract; extraction concatenates segments, no re-encode. Clips upload to
the backend, which finds and cuts the individual swings. Pis are 4-core but the model
treats rendering as one-core work. A loss watch restarts the ring on dropped frames
(see Known issues).

## Detection and rendering pipelines

1. Pi uploads a recording (tee, optionally green). Backend `swing_select` cuts swings
   using audio + motion, then ascent search finds the ball flight in the tee view.
2. Green view: descent window, landing and rest detection; operator can hand-mark
   (`rest_manual` wins over the detector).
3. Tracer geometry from measured points; **never extended past the last measured point**.
4. Produce (`onepass`): one encode builds tee half + green half + tracer layer + panels +
   distance plate from the two recordings, optionally caching a clean composite.
5. Distance: `ctp.measure_pair` through the camera's `green_homography`; plate on
   (`D3_DISTANCE_PLATE=True`), stake via `intro_overlay.place_target_sign`.
6. Broadcast: `is_highlight` is what channels read; `broadcast_at` is also set.

## Calibration

Green homography (feet on the green plane) is stored on `Camera.green_homography`; every
swing measures through it until changed. Four points fit exactly (no residual; honest
accuracy is about 1-3 ft). Calibrate with `GreenBookCalibrator`: the yardage-book page
(overhead, grid squares = 1 yard) is placed on the camera frame with move/size/rotate/tilt;
page, control positions and scale persist in `Camera.green_book` and
`uploads/green_books/cam_<id>.jpg`. The book is turned 180 degrees to match the camera
(green camera sits behind the green).

## Important design decisions

- Pi decides presence; backend decides swings. Backend tuning never needs a Pi update.
- Do not change detection algorithms, camera settings, resolution or frame rate unasked.
- Production rendering is single-core; benchmarks run alone on one core.
- Stream-copy capture, MPEGTS for the ring (survives power loss); frame rate is not part
  of the reel "same shape" key (ffprobe reports 30000/1001 vs 30/1 for identical video).
- Keep legacy fallbacks and comparison tools (`pipeline_compare`, side-by-side mode).
- "A failure that reads like a result" is the recurring bug class: prefer checks that read
  the database / run the code over matching source text.
- No "extender": never invent flight past the measured end.

## Testing

Policy and the change-to-check table are in `CLAUDE.md`. Commands:

```
python3 tools/run_tests.py changed [--build] [--since REF]   # default after a change
python3 tools/run_tests.py targeted green_rest ball_at       # by name substring
python3 tools/run_tests.py fast | slow | full                # batches / checkpoints
python3 tools/run_tests.py list <mode>                       # show, don't run
cd frontend && npm run build
```

~350 tests (336 fast + 17 slow). Measured at 4 wide: `fast` ~2.5 min, `full` ~8 min (one test,
`ball_vanish`, is the critical path at ~7 min); the old sequential sweep was ~24 min. Unknown
failures are retried once: pass-on-retry is reported FLAKY (output in `tools/.flaky/`), never green.
Serial set (writes real `uploads/`) is hard-coded in the runner. Timings are cached in
`tools/.test_timings.json` (ignored). Known failures: `tools/known_failures.json`
(dwell_yield, ears_state, flowcut_mirror, swing_select, trigger_queue; expire 2027-02-04).

## Known issues and technical debt

- One unreproduced load-dependent failure in a `produce_queue`/`app_settings` sqlite test
  (seen once in 5 parallel runs, 0/36 serial). The runner's FLAKY report will name it.
- 5 known failing tests (above): dwell_yield (zone in `replaces_dwell` doesn't stand
  down), ears_state, flowcut_mirror, swing_select (session cut sends 0 clips),
  trigger_queue (orphaned-upload recovery).
- `admin.py` (45k lines) and `AdminProduction.jsx` (24k) are too big; reads work by grep,
  edits need unique anchors. Not being refactored.
- Tee frame loss ("missing tee 25s in 6") is intermittent; rig is healthy (no throttling,
  no NIC errors). Cause not proven; the loss-watch fix addresses detection of it.
- Repo hygiene: `golfreelz.db`, `p.b64` at root and `attached_assets/` (12 files) are tracked.
- `pi-agent/requirements.txt` still lists mediapipe; backend treats it as optional.
- Task "benchmark eight scenarios vs 91.4 s" was declined; never done.

## Current unfinished work

- **Pi loss-watch fix (commit 149e826) is not on the rigs.** Needs `update.sh` on both;
  nobody is in Charleston for weeks, try Tailscale.
- Hole-8 green camera is mis-calibrated (343 ft / y -1158 ft). Redo it with the book
  overlay, then confirm distances against a paced shot.
- Check the TO HOLE stake height (12% of frame) on a re-produced clip; adjust
  `TARGET_POLE_FRAC` in `intro_overlay.py` if needed.
- Offered, unanswered: an app-side alert when a recording loses more than a few percent
  of its frames.
- Calibrator tilt/size ranges were widened last; not yet confirmed by the owner on a real frame.
