#!/usr/bin/env python3
"""The listener is not heavy work and does not queue behind produces.

"WHY DOES LISTENING FOR STRIKES NEED TO WAIT FOR THE PRODUCE QUEUE?"
It did not. The cutting room starts the listener the moment it opens
and the operator sits watching it, and it went through the same
site-wide gate as everything else -- so a 44-second recording read
"Listening for strikes... Waiting for the produce queue" while
somebody else's sky search ran for minutes.

IT WAS NEVER HEAVY. `detect_swings_from_audio` runs `ffmpeg -vn`: no
video is decoded at all, only the mono audio track, scanned with
numpy. The cuts that follow are stream copies. Measured on a
three-minute 1080p60 recording: 0.51s for the audio, 0.10s per cut --
about 1.3s for four swings, against the minutes the gate is there to
serialise.

BUT IT STILL CANNOT OVERLAP A PRODUCE ON THE SAME RECORDING. The
listener calls `_clear_previous`, which deletes that recording's cuts
and renumbers the new ones 0..n-1, and a produce links its clips to
those cuts BY INDEX. Running them together on one recording would
manufacture, live, the stale-index corruption that put swing 1 of
#1910 onto swing 3's cut.

So the exclusion is narrowed, not removed: per recording instead of
site-wide.

    python3 tools/listener_queue_test.py
"""
import inspect
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app.routers.admin as A  # noqa: E402
import app.routers.production_flow as F  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-60s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


print(__doc__.strip().splitlines()[0])

print("\n1. the listener asks not to be queued")
_src = inspect.getsource(F.flow_cuts_only) if hasattr(F, "flow_cuts_only") \
    else (ROOT / "backend/app/routers/production_flow.py").read_text()
check("the cuts-only run is started as not-heavy",
      "_flow_runner_cuts, heavy=False" in _src)
check("...and the full flow still is",
      '_debugx_start("flow", upload_id, _flow_runner)' in
      (ROOT / "backend/app/routers/production_flow.py").read_text())

print("\n2. not-heavy means this recording's lock, not the queue")
_start = inspect.getsource(A._debugx_start)
check("the launcher takes the flag", "heavy: bool = True" in _start)
check("a light job never touches the produce gate",
      "if not heavy:" in _start
      and "_upload_gate(upload_id)" in _start)
check("...and says what it is actually waiting for",
      "Waiting for this recording to be free" in _start)
check("a heavy job takes both", "with _produce_gate, _upload_gate(upload_id)"
      in _start)

print("\n3. EVERY produce path takes the recording's lock")
# The one that was missed first time: the automatic queue worker held
# only the site-wide gate, which would have left exactly one produce
# path the listener could still overlap.
_adm = (ROOT / "backend/app/routers/admin.py").read_text()
_takers = [ln.strip() for ln in _adm.splitlines()
           if "with _produce_gate" in ln]
check("both gate takers pair it with the upload lock",
      all("_upload_gate(" in ln for ln in _takers) and len(_takers) == 2,
      True)

print("\n4. the lock itself")
check("one lock per recording",
      A._upload_gate(1901) is A._upload_gate(1901))
check("...and different recordings do not share one",
      A._upload_gate(1901) is not A._upload_gate(1910))
check("it is re-entrant, like the gate it sits beside",
      isinstance(A._upload_gate(1901), type(threading.RLock())))

print("\n5. it actually excludes, and only per recording")
# RUN IT. A lock that is held in the wrong order, or not held at all,
# reads identically in the source.
_order = []


def _hold(gate, upload, tag, hold=0.25):
    def _go():
        if gate:
            with A._produce_gate, A._upload_gate(upload):
                _order.append("%s-in" % tag)
                time.sleep(hold)
                _order.append("%s-out" % tag)
        else:
            with A._upload_gate(upload):
                _order.append("%s-in" % tag)
                time.sleep(hold)
                _order.append("%s-out" % tag)
    return threading.Thread(target=_go)


# A produce and a listener on the SAME recording must not interleave.
_order.clear()
_a = _hold(True, 1901, "produce")
_b = _hold(False, 1901, "listen", hold=0.01)
_a.start(); time.sleep(0.05); _b.start()
_a.join(); _b.join()
check("same recording: the two never interleave",
      _order, ["produce-in", "produce-out", "listen-in", "listen-out"])

# A listener on ANOTHER recording must not wait for it at all.
_order.clear()
_a = _hold(True, 1901, "produce")
_b = _hold(False, 1910, "listen", hold=0.01)
_a.start(); time.sleep(0.05); _b.start()
_a.join(); _b.join()
check("another recording: the listener goes straight through",
      _order[:2], ["produce-in", "listen-in"])

print("\n6. and the order is always the same, so nothing deadlocks")
# The listener never asks for the heavy gate, so there is no path that
# takes them the other way round; this pins that.
check("no site taking the upload lock then the produce gate",
      "_upload_gate" in _adm
      and "with _upload_gate(upload_id), _produce_gate" not in _adm)

print()
if FAILED:
    print("FAILED (%d): %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1)
print("all ok")
