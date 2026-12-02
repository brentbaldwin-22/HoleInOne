#!/usr/bin/env python3
"""Is this file's motion even, or does it stutter? Reads frame times.

WHAT "CHOPPY" LOOKS LIKE IN A FILE. Three different faults all read as
stutter on screen and none of them is visible in a duration or a frame
count:

  HOLES   a run of frames missing where time keeps going. On the copy
          engine a clip is 1-second MPEG-TS segments concatenated with
          `-c copy`; if the ring dropped any, the span is stitched
          seamlessly and the picture jumps. `copycap` counts this as
          `missing_seconds` and warns in the Pi's log.

  VFR     frames arriving unevenly, timestamps honest about it. The
          copy engine keeps the camera's own timestamps -- there is no
          gap filler on that path, unlike the decode engine -- so an
          uneven camera or link stays uneven in the file. The produce
          then flattens it to a constant rate by AVERAGING, which
          spreads one visible hiccup across the whole clip.

  DUPES   repeated frames at an even rate: the decode engine's gap
          filler holds the previous frame through a gap, so motion
          freezes for a beat while the clock keeps moving.

Run it on the RAW recording and on the produced clip. Where the
numbers first go wrong is where the fault is.

    python3 tools/frame_timing.py RAW.mp4 [PRODUCED.mp4 ...]
"""
import json
import subprocess
import sys
from pathlib import Path


def probe(path):
    """Per-frame presentation times, plus what the header claims."""
    _s = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=r_frame_rate,avg_frame_rate,nb_frames,"
         "duration,width,height,codec_name",
         "-show_entries", "format=duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=120)
    meta = json.loads(_s.stdout or "{}")
    _f = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "frame=pts_time,pkt_dts_time",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=600)
    times = []
    for ln in (_f.stdout or "").splitlines():
        for tok in ln.split(","):
            tok = tok.strip()
            if not tok or tok == "N/A":
                continue
            try:
                times.append(float(tok))
            except ValueError:
                pass
            break
    return meta, sorted(times)


def ratio(s):
    try:
        a, b = s.split("/")
        return float(a) / float(b) if float(b) else None
    except Exception:  # noqa: BLE001
        return None


def report(path):
    p = Path(path)
    if not p.exists():
        print("  %s — NOT FOUND" % path)
        return
    meta, t = probe(p)
    st = (meta.get("streams") or [{}])[0]
    nominal = ratio(st.get("r_frame_rate") or "0/0")
    avg = ratio(st.get("avg_frame_rate") or "0/0")
    print("\n%s" % p.name)
    print("  %s %sx%s · header says %.3f fps (avg %.3f) · %s frames"
          % (st.get("codec_name"), st.get("width"), st.get("height"),
             nominal or 0.0, avg or 0.0, st.get("nb_frames") or "?"))
    if len(t) < 3:
        print("  only %d frame times — nothing to measure" % len(t))
        return
    d = [b - a for a, b in zip(t, t[1:]) if b > a]
    if not d:
        print("  every frame carries the same timestamp — unreadable")
        return
    span0 = t[-1] - t[0]
    # A ROBUST CADENCE. The plain median breaks on a file carrying a
    # cluster of near-zero deltas -- it lands inside the cluster and
    # reports thousands of fps, then calls every real interval a gap.
    # Anything under a tenth of the average interval is not a frame
    # period, so it is left out of the estimate (and counted below).
    _avg = span0 / max(1, len(t) - 1)
    _real = [x for x in d if x >= _avg * 0.1] or d
    d_sorted = sorted(_real)
    med = d_sorted[len(d_sorted) // 2]
    # GAPS, against this file's OWN cadence rather than the header's:
    # a file whose header is wrong is one of the faults being looked
    # for, so it cannot be the yardstick.
    big = [x for x in d if x > med * 1.5]
    huge = [x for x in d if x > med * 3.0]
    dupes = len(t) - len(d) - 1
    tiny = len([x for x in d if x < med * 0.1])
    span = span0
    print("  measured cadence  %.3f fps (median gap %.2f ms)"
          % (1.0 / med if med else 0.0, med * 1000.0))
    print("  frames            %d over %.2fs" % (len(t), span))
    if nominal and med:
        _off = abs((1.0 / med) - nominal) / nominal
        if _off > 0.02:
            print("  ** the header says %.2f fps and the frames arrive at "
                  "%.2f — %.0f%% out. Anything that trusts the header "
                  "plays this at the wrong speed."
                  % (nominal, 1.0 / med, _off * 100))
    if big:
        print("  ** %d gap(s) over 1.5x the cadence, %d over 3x, worst "
              "%.0f ms (%.1f frames' worth)"
              % (len(big), len(huge), max(big) * 1000.0, max(big) / med))
        _w = [i for i, x in enumerate(d) if x > med * 3.0][:8]
        if _w:
            print("     at %s"
                  % ", ".join("%.2fs" % t[i] for i in _w))
        print("     A gap is motion that is missing while the clock "
              "keeps going — this is what a hole looks like.")
    if dupes > 0:
        print("  ** %d frame(s) share a timestamp with the one before — "
              "held frames, the shape the gap filler leaves." % dupes)
    _spread = (d_sorted[int(len(d_sorted) * 0.99)] - d_sorted[0]) / med
    if not big and _spread > 0.5:
        print("  ** the gaps vary by %.0f%% without any single big one: "
              "variable frame rate. Even on its own; uneven once "
              "something flattens it to a constant rate." % (_spread * 100))
    if tiny:
        print("  ** %d interval(s) far shorter than the cadence — frames "
              "stacked at nearly the same instant." % tiny)
    if not big and dupes == 0 and not tiny and _spread <= 0.5:
        print("  even — the TIMESTAMPS are. See the note below for what "
              "that does not rule out.")


NOTE = """
WHAT THIS CANNOT SEE, so that "even" is not read as "fine":

  A CONCATENATED HOLE. On the copy engine a clip is 1-second segments
  joined with the concat demuxer, and concat re-stamps each part to
  follow the last. A segment the ring never wrote leaves NO gap in
  the timestamps -- they come out perfectly even -- and only the
  PICTURE jumps. Verified against a file built that way: this script
  calls it even, because by every measure here it is.

  That one is caught on the Pi instead, which knows how many seconds
  it asked for and how many it got:

      copy: session=... cut 11.0s of video ... , 1s MISSING from the span
      copycap: 1 of 12 second(s) are missing from this clip

  The same number rides every heartbeat as
  `stream_info.ring.last.missing_seconds`, where nothing currently
  displays it."""


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__.strip())
        raise SystemExit(2)
    if not subprocess.run(["which", "ffprobe"],
                          capture_output=True).returncode == 0:
        print("ffprobe is not installed")
        raise SystemExit(2)
    print(__doc__.strip().splitlines()[0])
    for a in sys.argv[1:]:
        report(a)
    print(NOTE)
