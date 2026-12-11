#!/usr/bin/env python3
"""A channel plays as ONE video, so iOS never reloads mid-loop.

WHAT THIS IS GUARDING. Playing a channel clip by clip sets a new `src`
per swing, and iOS raises its own player controls -- pause, volume,
scrubber -- on EVERY media load. Full screen on a phone, that is the
controls thrown over the picture once per swing, and nothing the page
does prevents it: they answer the load, not the page. One joined file
is one load.

So the question here is not "did ffmpeg exit 0" but "does the joined
file actually run as long as its parts, and does the page know where
each swing starts in it" -- because a reel whose offsets are wrong
captions every swing with the previous one's name, which is the kind
of wrong that looks fine until somebody reads it.

Real ffmpeg, real files, no mocks.

    python3 tools/reel_joins_test.py
"""
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import reel  # noqa: E402

FAILED = []


def check(label, got, want=True):
    ok = got == want
    print("  %-62s %s" % (label, "ok" if ok else "FAIL got %r" % (got,)))
    if not ok:
        FAILED.append(label)


def near(label, got, want, tol):
    ok = got is not None and abs(got - want) <= tol
    print("  %-62s %s" % (label, "ok" if ok else
                          "FAIL got %r (want %r +-%r)" % (got, want, tol)))
    if not ok:
        FAILED.append(label)


def make(path: Path, seconds: float, size="320x180", rate=15):
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
         "testsrc=size=%s:rate=%d:duration=%s" % (size, rate, seconds),
         "-pix_fmt", "yuv420p", "-c:v", "libx264", str(path)],
        check=True, capture_output=True,
    )


def duration(path: Path) -> float | None:
    p = reel._probe(path)
    return p["duration"] if p else None


with TemporaryDirectory() as td:
    clips = Path(td)
    for n, secs in (("a.mp4", 2.0), ("b.mp4", 3.0), ("c.mp4", 1.0)):
        make(clips / n, secs)

    print("three clips become one video")
    built = reel.build(clips, ["a.mp4", "b.mp4", "c.mp4"])
    check("a reel was built", built is not None)
    if built:
        out = clips / built["name"]
        check("the file is where the page is told it is", out.exists())
        # THE REAL QUESTION. A concat that silently dropped a part
        # exits 0 and leaves a shorter file; only the clock catches it.
        near("it runs as long as its three parts", duration(out), 6.0, 0.5)
        near("the reel reports that length too", built["total_sec"], 6.0, 0.2)
        starts = [e["start_sec"] for e in built["entries"]]
        check("...and each swing's start is where it lands",
              [round(s) for s in starts], [0, 2, 5])
        check("every part is accounted for",
              [e["name"] for e in built["entries"]],
              ["a.mp4", "b.mp4", "c.mp4"])

    print("asked again, it is not rebuilt")
    before = (clips / built["name"]).stat().st_mtime_ns
    again = reel.build(clips, ["a.mp4", "b.mp4", "c.mp4"])
    check("the same name comes back", again["name"], built["name"])
    check("...and the file was left alone",
          (clips / built["name"]).stat().st_mtime_ns, before)

    print("a channel that changes gets a different reel")
    make(clips / "d.mp4", 2.0)
    other = reel.build(clips, ["a.mp4", "b.mp4", "c.mp4", "d.mp4"])
    check("a new name, so no player is reading a file being rewritten",
          other["name"] != built["name"])
    near("and it is longer", duration(clips / other["name"]), 8.0, 0.6)

    print("a clip of another shape is left out, not allowed to break it")
    make(clips / "odd.mp4", 2.0, size="640x360")
    mixed = reel.build(clips, ["a.mp4", "b.mp4", "odd.mp4"])
    check("a reel was still made", mixed is not None)
    check("...of only the parts that agree",
          [e["name"] for e in mixed["entries"]], ["a.mp4", "b.mp4"])
    # IF IT HAD BEEN LET IN, concat copies it anyway and the join plays
    # as garbage from that point -- which still exits 0.
    near("...and it runs as long as THOSE", duration(clips / mixed["name"]),
         5.0, 0.5)

    print("THE SAME VIDEO AT A DIFFERENT FRAME RATE IS THE SAME SHAPE")
    # WHAT THIS CAUGHT IN THE FIELD. ffprobe reports 29.97 as
    # "30000/1001" and 30 as "30/1", so a rate in the shape key split a
    # library recorded across any settings change into a dozen tiny
    # groups -- and the reel silently became the biggest of them, four
    # or five clips out of a hundred. It played, it looped, nothing
    # errored. The concat demuxer rebuilds timestamps across a join, so
    # these were always safe to put together.
    make(clips / "r15.mp4", 2.0, rate=15)
    make(clips / "r30.mp4", 2.0, rate=30)
    rates = reel.build(clips, ["r15.mp4", "r30.mp4"])
    check("both went in", rates is not None
          and [e["name"] for e in rates["entries"]] == ["r15.mp4", "r30.mp4"])
    near("...and it runs as long as both", duration(clips / rates["name"]),
         4.0, 0.5)
    check("nothing was called the wrong shape", rates["why"]["wrong_shape"], 0)

    print("the disk budget shortens the loop, and says so")
    big = [p.name for p in sorted(clips.glob("*.mp4"))]
    one = (clips / "a.mp4").stat().st_size
    tight = reel.build(clips, big, max_bytes=int(one * 2.5))
    check("it still made a reel", tight is not None)
    check("...of only what fits", len(tight["entries"]), 2)
    check("...and says the disk is why", tight["why"]["capped_by_disk"])
    check("...while an ample budget takes the lot",
          reel.build(clips, big, max_bytes=10**12)["why"]["capped_by_disk"],
          False)

    print("it reports what it left out, so a short loop is not a mystery")
    rep = reel.build(clips, ["a.mp4", "b.mp4", "ghost.mp4", "gone.mp4"],
                     max_bytes=10**12)
    check("it counted what it was asked for", rep["why"]["asked"], 4)
    check("...how many are not on this disk", rep["why"]["not_on_disk"], 2)
    check("...and how many it actually joined", rep["why"]["joined"], 2)

    print("nothing to join is said plainly, not crashed on")
    check("one clip is not a loop", reel.build(clips, ["a.mp4"]), None)
    check("no clips at all", reel.build(clips, []), None)
    check("a name that is not there", reel.build(clips, ["ghost.mp4"]), None)

    print("reels are swept, because they are only ever derived")
    n_before = len(list((clips / reel.REELS_SUBDIR).glob("reel-*.mp4")))
    check("there are reels to sweep", n_before >= 3)
    rep = reel.sweep_reels(clips)
    check("they went", len(rep["removed"]), n_before)
    check("...and freed something", rep["freed_bytes"] > 0)
    check("the clips themselves are untouched",
          sorted(p.name for p in clips.glob("*.mp4")),
          ["a.mp4", "b.mp4", "c.mp4", "d.mp4", "odd.mp4",
           "r15.mp4", "r30.mp4"])
    rebuilt = reel.build(clips, ["a.mp4", "b.mp4", "c.mp4"])
    check("and a swept reel just builds again", rebuilt["name"], built["name"])

# ── THE NAME A STORED URL REDUCES TO ────────────────────────────────
#
# A clip in a mirrored subfolder reduced to its bare filename names a
# file that is not there, and that does not fail loudly: it counts as
# one more "not on disk" and the loop quietly becomes however many of
# the channel happen to live at the top level.
print("a clip's file is found whether or not it is in a subfolder")
from app.routers.broadcast import _clip_filename  # noqa: E402

check("a plain clip", _clip_filename("https://x.co/uploads/clips/a.mp4"),
      "a.mp4")
check("one in a mirrored subfolder",
      _clip_filename("https://x.co/uploads/clips/_flowcuts/b.mp4"),
      "_flowcuts/b.mp4")
check("a query string is not part of the name",
      _clip_filename("https://x.co/uploads/clips/c.mp4?v=2"), "c.mp4")
check("...and only an underscore folder is kept, not the whole path",
      _clip_filename("https://x.co/uploads/clips/d.mp4"), "d.mp4")
check("nothing at all", _clip_filename(None), None)

# ── AND THE URL THE PAGE IS HANDED MUST ACTUALLY SERVE ──────────────
#
# The reel lives in a subdirectory of the clips folder, and the route
# that serves those refuses any subdirectory not on its list -- so a
# reel built perfectly and named correctly would still have come back
# as a 404 on the one URL the page was told to play. Nothing about the
# building catches that; only asking the server does.
print("the subdirectory a reel lives in is one the server will serve")
_main = (ROOT / "backend" / "app" / "main.py").read_text()
_route = _main[_main.index("def serve_clip_in_subdir"):
               _main.index("def serve_clip_in_subdir") + 2600]
check("the reels folder is served", '"%s"' % reel.REELS_SUBDIR in _route)
check("...and it is NOT mirrored to the bucket, being derived",
      reel.REELS_SUBDIR not in
      (ROOT / "backend" / "app" / "services" / "storage.py").read_text()
      .split("MIRRORED_SUBDIRS")[1][:200])

print()
if FAILED:
    print("FAIL: %d check(s)" % len(FAILED))
    for f in FAILED:
        print("  - %s" % f)
else:
    print("ok")
sys.exit(1 if FAILED else 0)
