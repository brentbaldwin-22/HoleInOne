"""One continuous video per channel, so a loop plays as a loop.

THE PROBLEM THIS EXISTS FOR. A broadcast channel played one file per
swing: the page set a new `src` on the video element every time a clip
ended. On a laptop that is invisible. ON AN iPHONE IT IS NOT -- iOS
raises its own player controls (pause, volume, scrubber) on EVERY new
media load, over the top of the picture, because as far as the player
is concerned playback has just started. So a viewer in full screen got
the controls thrown up in their face once per swing, and no amount of
asking iOS more politely helps: the controls are its response to the
load, not to anything the page did.

THE ONLY WAY OUT IS TO STOP LOADING A FILE PER SWING. The clips are
concatenated into one file, the player is handed that, and it never
loads anything again -- so the controls appear once at the start,
auto-hide, and stay gone. Looping is a seek back to zero, which is
silent for the same reason.

WHAT THIS COSTS, said plainly: a second copy on disk of every clip in
the reel. That is why `REEL_MAX_CLIPS` is small, why a reel is built
only when somebody actually watches a channel, why it is never
uploaded to the bucket, and why the retention sweep throws reels away
first. A reel is pure derived data: deleting one costs the few seconds
it takes to build again.

STREAM-COPIED, NEVER RE-ENCODED. `-c copy` is near-free and keeps the
tracer exactly as it was drawn; re-encoding five minutes of video on
the one core this box has would take minutes and soften every clip.
The price of copying is that the parts must agree on codec, size and
frame rate, so the parts that do not agree are left out rather than
risking a file that plays as garbage after the first join.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

log = logging.getLogger("golfreelz.reel")

# THE CLIPS DIRECTORY'S LOCAL-ONLY CORNER. Not in storage.MIRRORED_SUBDIRS
# on purpose: a reel is rebuilt from clips that ARE mirrored, so paying
# bucket storage for it would be paying twice for the same seconds.
REELS_SUBDIR = "_reels"

# HOW MANY SWINGS GO IN ONE. Every clip in here is a second copy on
# disk, so this is a disk budget before it is anything else. Two dozen
# short clips is four or five minutes -- long enough that a clubhouse
# screen is not visibly repeating, short enough to throw away.
REEL_MAX_CLIPS = 24

_FFPROBE_TIMEOUT = 20
_FFMPEG_TIMEOUT = 600


def _probe(path: Path) -> dict | None:
    """Duration and the three things concat insists on agreeing."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries",
             "stream=codec_name,width,height,r_frame_rate:format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=_FFPROBE_TIMEOUT,
        )
        if out.returncode != 0:
            return None
        data = json.loads(out.stdout or "{}")
        st = (data.get("streams") or [{}])[0]
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        if dur <= 0:
            return None
        return {
            "duration": dur,
            "codec": st.get("codec_name"),
            "width": st.get("width"),
            "height": st.get("height"),
            "fps": st.get("r_frame_rate"),
        }
    except (subprocess.SubprocessError, ValueError, KeyError, OSError):
        return None


def _shape(p: dict) -> tuple:
    return (p.get("codec"), p.get("width"), p.get("height"), p.get("fps"))


def reel_key(parts: list[tuple[str, int, int]]) -> str:
    """A name that changes when, and only when, the contents would.

    KEYED ON WHAT IS IN IT, not on the channel. Two viewers of the same
    channel share one file; a channel that gains a clip gets a new name
    and the old file is left for the sweep rather than rewritten under
    a URL a player may already be reading.
    """
    h = hashlib.sha1()
    for name, size, mtime in parts:
        h.update(("%s|%d|%d\n" % (name, int(size), int(mtime))).encode())
    return h.hexdigest()[:16]


def plan(clips_dir: Path, names: list[str],
         max_clips: int = REEL_MAX_CLIPS) -> dict | None:
    """Decide what goes in and where each part lands, without building.

    Returns None when there is nothing worth joining -- fewer than two
    usable parts, which is not a loop and not worth a second copy.
    """
    cands = []
    for name in names[:max(0, int(max_clips))]:
        path = clips_dir / name
        if not path.exists():
            continue
        p = _probe(path)
        if p is None:
            continue
        cands.append((name, path, p))
    if len(cands) < 2:
        return None

    # ── THE SHAPE THE MOST OF THEM AGREE ON ─────────────────────────
    #
    # NOT THE FIRST ONE'S. Taking the newest clip's shape as the rule
    # meant one clip produced after a settings change could throw out
    # every older clip in the channel and leave a reel of one. The
    # majority shape keeps the most seconds; the odd ones out are
    # named in the log so a real encoding drift is visible rather than
    # silently shortening the loop.
    want = Counter(_shape(p) for _, _, p in cands).most_common(1)[0][0]
    keep, dropped = [], []
    for name, path, p in cands:
        (keep if _shape(p) == want else dropped).append((name, path, p))
    if dropped:
        log.info("reel: leaving out %d clip(s) whose video does not match "
                 "the rest (%s): %s", len(dropped), want,
                 ", ".join(n for n, _, _ in dropped))
    if len(keep) < 2:
        return None

    entries, t = [], 0.0
    for name, path, p in keep:
        entries.append({"name": name, "start_sec": round(t, 3),
                        "duration_sec": round(p["duration"], 3)})
        t += p["duration"]
    stat = [(n, pth.stat().st_size, int(pth.stat().st_mtime))
            for n, pth, _ in keep]
    return {"entries": entries, "total_sec": round(t, 3),
            "key": reel_key(stat),
            "paths": [pth for _, pth, _ in keep]}


def build(clips_dir: Path, names: list[str],
          max_clips: int = REEL_MAX_CLIPS) -> dict | None:
    """The reel for these clips, built only if it is not already there.

    Returns {"name": "_reels/reel-<key>.mp4", "entries": [...],
    "total_sec": N} or None when one cannot be made.
    """
    pl = plan(clips_dir, names, max_clips)
    if pl is None:
        return None
    out_dir = clips_dir / REELS_SUBDIR
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / ("reel-%s.mp4" % pl["key"])
    result = {"name": "%s/%s" % (REELS_SUBDIR, out.name),
              "entries": pl["entries"], "total_sec": pl["total_sec"]}
    if out.exists() and out.stat().st_size > 0:
        return result

    # ── WRITTEN ASIDE, THEN MOVED ───────────────────────────────────
    #
    # A reel takes seconds to write and its URL is public the moment
    # the name is known. Building in place would let a player fetch a
    # half-written file and show a few seconds of video followed by a
    # stall. The rename is atomic, so the name either serves a whole
    # reel or 404s and the page falls back to playing clip by clip.
    tmp = None
    try:
        with tempfile.TemporaryDirectory() as td:
            listing = Path(td) / "parts.txt"
            listing.write_text("".join(
                "file '%s'\n" % str(p).replace("'", r"'\''")
                for p in pl["paths"]))
            tmp = Path(td) / "reel.mp4"
            proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-y",
                 "-f", "concat", "-safe", "0", "-i", str(listing),
                 "-c", "copy", "-movflags", "+faststart", str(tmp)],
                capture_output=True, text=True, timeout=_FFMPEG_TIMEOUT,
            )
            if proc.returncode != 0 or not tmp.exists() or not tmp.stat().st_size:
                log.warning("reel: ffmpeg refused to join %d clip(s): %s",
                            len(pl["paths"]),
                            (proc.stderr or "").strip()[:400] or "no output")
                return None
            shutil.move(str(tmp), str(out))
    except (subprocess.SubprocessError, OSError) as exc:
        log.warning("reel: could not build: %s", exc)
        return None
    log.info("reel: joined %d clip(s) into %s (%.1fs, %.1f MB)",
             len(pl["paths"]), out.name, pl["total_sec"],
             out.stat().st_size / 1e6)
    return result


def sweep_reels(clips_dir: Path, keep: set[str] | None = None) -> dict:
    """Throw reels away. They are derived; rebuilding costs seconds.

    FIRST IN LINE UNDER DISK PRESSURE, because every other thing the
    sweep looks at is either somebody's footage or the only copy of
    something. A reel is neither.
    """
    out_dir = clips_dir / REELS_SUBDIR
    removed, freed = [], 0
    if not out_dir.is_dir():
        return {"removed": [], "freed_bytes": 0}
    for f in sorted(out_dir.glob("reel-*.mp4")):
        if keep and f.name in keep:
            continue
        try:
            n = f.stat().st_size
            f.unlink()
            removed.append(f.name)
            freed += n
        except OSError:
            continue
    if removed:
        log.info("reel: swept %d reel(s), %.1f MB", len(removed), freed / 1e6)
    return {"removed": removed, "freed_bytes": freed}
