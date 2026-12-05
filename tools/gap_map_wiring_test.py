#!/usr/bin/env python3
"""The hole map has to survive the whole trip, or it fixes nothing.

WHY THIS CHAIN EXISTS. The stream-copy ring records one-second
segments and the extract concatenates them, so a segment the ring
never wrote leaves NO trace: the file closes over the hole and runs
contiguously. From there on "t seconds into this file" is not "t
seconds after it started", and every dual-camera cut is placed by
exactly that conversion (`green = tee - delta`). Five seconds dropped
from the tee before the strike put the golfer's shot 9 seconds into a
12-second green clip on #2057, while the tee cut had it at 4.

The Pi has always KNOWN. `copycap` counted the missing seconds, warned
about them in its log, and put the count on the heartbeat -- and the
upload never carried it, so the backend could not tell a holed file
from a clean one. A count alone could not have fixed it either: the
arithmetic needs to know WHERE the holes are.

So the map is built at extraction, re-based onto each swing sub-cut,
carried through the uploader (including the spool, which retries hours
later from its own json), posted with the clip, and applied when the
green cut is placed. This test walks that chain. A break anywhere in
it is silent -- a holed clip simply looks clean again -- which is why
each hop is pinned rather than the ends alone.

    python3 tools/gap_map_wiring_test.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pi-agent"))
sys.path.insert(0, str(ROOT / "backend"))

from agent import common                                      # noqa: E402
from agent.copycap import (gap_map, segment_unit, slice_gaps,
                           wall_offset)    # noqa: E402

FAIL: list[str] = []


def check(name, got, want):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'}  {name}: got {got!r}, want {want!r}")
    if not ok:
        FAIL.append(name)


class RecordingClient:
    """A backend that accepts everything and remembers how it was called."""
    def __init__(self):
        self.calls: list[dict] = []

    def upload_event(self, session_id, video_path, **k):
        self.calls.append({"session": session_id, "gaps": k.get("gaps")})
        return {"ok": True}

    def upload_event_chunked(self, session_id, video_path, **k):
        self.calls.append({"session": session_id, "gaps": k.get("gaps")})
        return {"ok": True}


class DeadClient:
    """A backend that is always unreachable, so every clip spools."""
    def upload_event(self, *a, **k):
        raise RuntimeError("link down")

    def upload_event_chunked(self, *a, **k):
        raise RuntimeError("link down")


def main() -> int:
    print("\n1. the ring measures where the holes are")
    # Segment starts a second apart, with five seconds gone after the
    # tenth -- what a ring restart leaves behind.
    starts = [100.0 + i for i in range(10)] + [115.0 + i for i in range(10)]
    check("a clean run reports no holes", gap_map([100.0, 101.0, 102.0], 1.0), [])
    check("five dropped seconds are found, at the file offset they land",
          gap_map(starts, 1.0), [[10.0, 5.0]])
    # SUB-SECOND JITTER IS NOT A HOLE. Rounding the ring's own write
    # jitter up into one would shift every later frame by that much.
    check("write jitter is not mistaken for a hole",
          gap_map([100.0, 101.02, 102.05, 103.01], 1.0), [])

    print("\n1b. a camera whose GOV is longer than the setting")
    # `-segment_time` IS A LOWER BOUND under `-c:v copy`: ffmpeg cannot
    # cut mid-GOP, so a 2s GOV gives 2s segments whatever
    # `copy_segment_seconds` says -- and the config file says as much,
    # "match the camera's GOV", which makes it a thing kept in step by
    # hand and silently wrong when it is not.
    #
    # Measuring spacing against the SETTING made every boundary look
    # like a one-second hole. #2074's green card read "77s in 77" --
    # 77 gaps of exactly 1.000s -- for a recording that had lost
    # nothing at all, and those phantom gaps feed the tee->green
    # conversion, so they would have walked every green cut on that
    # camera. Real loss is uneven: the same card's tee read "7s in 5".
    _gov2 = [100.0 + 2.0 * i for i in range(78)]
    check("the real segment length is measured, not assumed",
          segment_unit(_gov2, 1.0), 2.0)
    check("...so a clean 2s-GOV recording reports no holes at all",
          gap_map(_gov2, 1.0), [])
    # ...AND REAL LOSS IS STILL CAUGHT on such a camera.
    _drop = ([100.0 + 2.0 * i for i in range(10)]
             + [124.0 + 2.0 * i for i in range(10)])
    check("a genuine drop on a 2s camera is still found",
          gap_map(_drop, 1.0), [[20.0, 4.0]])
    check("...with the offset counted in REAL segments",
          gap_map(_drop, 1.0)[0][0], 20.0)

    print("\n2. ...and what that does to the file's own clock")
    G = [[10.0, 5.0]]
    check("before the hole, file-time is still wall-time",
          wall_offset(9.0, G), 9.0)
    check("the first frame after it is five seconds later than it looks",
          wall_offset(10.0, G), 15.0)
    check("and so is everything beyond", wall_offset(30.0, G), 35.0)
    check("with no map at all, nothing is shifted", wall_offset(30.0, None), 30.0)

    print("\n3. a swing sub-cut inherits the holes that are inside it")
    # THE SECOND COPY OF THE SAME BUG. `w["start_sec"]` is an offset
    # into the PARENT file, so the Pi stamped each swing clip at
    # `clip_start + start_sec` -- earlier than its real first frame by
    # everything missing before it. That stamp is what the backend
    # differences to get the tee->green delta, so the error did not
    # stay in the clip: it landed in the dual-camera cut.
    check("a cut starting after the hole is stamped five seconds later",
          wall_offset(20.0, G), 25.0)
    check("a cut starting before it is stamped where it always was",
          wall_offset(5.0, G), 5.0)
    check("a hole inside the window is re-based onto the cut's own clock",
          slice_gaps(G, 8.0, 20.0), [[2.0, 5.0]])
    check("a hole before the window belongs to the stamp, not the map",
          slice_gaps(G, 10.0, 20.0), [])
    check("a hole after the window is not this cut's problem",
          slice_gaps(G, 0.0, 10.0), [])

    print("\n4. the uploader carries it to the backend")
    tmp = Path(tempfile.mkdtemp())
    clip = tmp / "sess-a.mp4"
    clip.write_bytes(b"\0" * 2048)
    client = RecordingClient()
    (tmp / "spool1").mkdir(exist_ok=True)
    up = common.BackgroundUploader(
        client, compress_kbps=2500, spool_dir=tmp / "spool1",
        settle_seconds=0.0, backoff_base=0.1,
        fresh_timeout=1, idle_timeout=1, patient_timeout=1,
    )
    up.start()
    up.enqueue("sess-a", clip, time.time(), real_fps=None,
               precompressed=True, gaps=[[10.0, 5.0]])
    deadline = time.time() + 10
    while time.time() < deadline and not client.calls:
        time.sleep(0.1)
    up.stop() if hasattr(up, "stop") else None
    check("the map reaches the client that posts it",
          [c["gaps"] for c in client.calls], [[[10.0, 5.0]]])

    print("\n5. ...and survives the spool, which retries hours later")
    # A spooled clip is re-sent from its json alone. Dropping the map
    # here would land a holed clip looking perfectly clean.
    tmp2 = Path(tempfile.mkdtemp())
    spool = tmp2 / "spool"
    spool.mkdir()
    clip2 = tmp2 / "sess-b.mp4"
    clip2.write_bytes(b"\0" * 2048)
    up2 = common.BackgroundUploader(
        DeadClient(), compress_kbps=2500, spool_dir=spool,
        settle_seconds=0.0, backoff_base=0.1,
        fresh_timeout=1, idle_timeout=1, patient_timeout=1,
    )
    up2.start()
    up2.enqueue("sess-b", clip2, time.time(), real_fps=None,
                precompressed=True, gaps=[[3.0, 2.0]])
    deadline = time.time() + 15
    while time.time() < deadline and not list(spool.glob("*.json")):
        time.sleep(0.1)
    metas = list(spool.glob("*.json"))
    check("the clip reached the spool", len(metas), 1)
    meta = json.loads(metas[0].read_text()) if metas else {}
    check("...with its hole map intact", meta.get("gaps"), [[3.0, 2.0]])

    print("\n6. the backend applies it when it places the green cut")
    from app.services.timeline import map_across, parse_gaps
    check("a posted map parses back to what was sent",
          parse_gaps(json.dumps([[10.0, 5.0]])), [[10.0, 5.0]])
    # #2057: strike at tee file second 30, cameras rolled together,
    # five seconds missing from the tee before it.
    check("without the map the green cut is five seconds early",
          30.0 - 0.0, 30.0)
    check("with it, the cut lands on the strike",
          map_across(30.0, 0.0, [[10.0, 5.0]], [])[0], 35.0)
    # THE NON-REGRESSION, which matters more than the fix: every shot
    # on a healthy rig goes through this line.
    check("a clean pair of recordings gets the old arithmetic exactly",
          map_across(30.0, 11.0, [], [])[0], 19.0)
    check("...and so does a pair nobody measured",
          map_across(30.0, 11.0, None, None)[0], 19.0)

    print("\n%d FAILED" % len(FAIL) if FAIL else "\nall ok")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
