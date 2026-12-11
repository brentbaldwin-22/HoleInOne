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

# HOW MANY SWINGS GO IN ONE. High enough that a channel of a hundred
# clips plays as a channel of a hundred clips; the real brake is the
# disk budget below, which is the honest one.
REEL_MAX_CLIPS = 200

# ── THE DISK BUDGET, WHICH IS THE REAL LIMIT ────────────────────────
#
# Every clip in a reel is a second copy of itself. Without a bound
# that is a loop which cannot settle: a big reel pushes the disk under
# the retention floor, the headroom sweep deletes reels first and so
# deletes this one, the next viewer builds it again, and the box
# spends its day writing and deleting the same gigabyte.
#
# So a reel may use the smaller of a fixed ceiling and a share of what
# is free RIGHT NOW, and clips are taken in play order until that runs
# out. A shorter loop is a visible, explainable outcome; thrashing the
# disk is not.
REEL_MAX_BYTES = 2_000_000_000
REEL_FREE_SHARE = 0.25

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
    """What two clips must share for `-c copy` to join them safely.

    FRAME RATE IS NOT IN HERE, and used to be. The concat demuxer
    rebuilds timestamps across a join, so parts at 29.97 and 30 play
    through it perfectly well -- but ffprobe reports those as the
    strings "30000/1001" and "30/1", so including the rate meant two
    clips of IDENTICAL video were counted as different shapes. A
    library recorded across any settings change then split into a
    dozen tiny shape-groups, the biggest of which might be four or
    five clips, and the reel silently became that group. The loop was
    short, nothing errored, and the log said it had left the rest out
    for a reason that was not real.

    Codec, width and height genuinely cannot be copied across: a
    resolution change mid-file plays as garbage from the join on.
    """
    return (p.get("codec"), p.get("width"), p.get("height"))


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
         max_clips: int = REEL_MAX_CLIPS,
         max_bytes: int | None = None) -> dict | None:
    """Decide what goes in and where each part lands, without building.

    ALWAYS SAYS WHY IT STOPPED. A reel that quietly holds five of a
    hundred swings looks like a working feature -- it plays, it loops,
    nothing errors -- so `why` is filled in whether or not anything
    was left out, and the endpoint hands it straight to the caller.
    That is the difference between "the loop is short" and "the loop
    is short BECAUSE ninety of these are not on this disk".

    Returns None when there is nothing worth joining: fewer than two
    usable parts is not a loop and not worth a second copy.
    """
    import shutil

    asked = len(names)
    names = names[:max(0, int(max_clips))]
    missing, unreadable = [], []
    cands = []
    for name in names:
        path = clips_dir / name
        if not path.exists():
            missing.append(name)
            continue
        p = _probe(path)
        if p is None:
            unreadable.append(name)
            continue
        cands.append((name, path, p))

    why: dict = {
        "asked": asked,
        "considered": len(names),
        "capped_by_count": asked > len(names),
        "not_on_disk": len(missing),
        "unreadable": len(unreadable),
    }
    if len(cands) < 2:
        why["stopped"] = (
            "only %d of %d clip(s) could be read on this disk, which is not "
            "a loop" % (len(cands), asked))
        log.warning("reel: %s (%d not on disk, %d unreadable)",
                    why["stopped"], len(missing), len(unreadable))
        return None

    # ── THE SHAPE THE MOST OF THEM AGREE ON ─────────────────────────
    #
    # NOT THE FIRST ONE'S. Taking the newest clip's shape as the rule
    # meant one clip produced after a settings change could throw out
    # every older clip in the channel and leave a reel of one. The
    # majority shape keeps the most seconds; the odd ones out are
    # counted in `why` and named in the log, so a real encoding drift
    # is visible rather than silently shortening the loop.
    want = Counter(_shape(p) for _, _, p in cands).most_common(1)[0][0]
    keep, dropped = [], []
    for name, path, p in cands:
        (keep if _shape(p) == want else dropped).append((name, path, p))
    # SLICED, so what `_shape` compares can change without this
    # raising a TypeError from inside a request handler.
    why["shape"] = "%s %sx%s" % want[:3]
    why["wrong_shape"] = len(dropped)
    if dropped:
        log.info("reel: leaving out %d clip(s) whose video is not %s: %s",
                 len(dropped), why["shape"],
                 ", ".join(n for n, _, _ in dropped))
    if len(keep) < 2:
        log.warning("reel: only %d clip(s) share the commonest shape %s; "
                    "not joining", len(keep), why["shape"])
        return None

    # ── AND ONLY AS MUCH AS THE DISK CAN HOLD ───────────────────────
    if max_bytes is None:
        try:
            free = shutil.disk_usage(clips_dir).free
        except OSError:
            free = 0
        max_bytes = min(REEL_MAX_BYTES, int(free * REEL_FREE_SHARE))
    why["budget_bytes"] = int(max_bytes)

    entries, paths, stat, t, used = [], [], [], 0.0, 0
    for name, path, p in keep:
        n = path.stat().st_size
        if entries and used + n > max_bytes:
            why["capped_by_disk"] = True
            break
        entries.append({"name": name, "start_sec": round(t, 3),
                        "duration_sec": round(p["duration"], 3)})
        paths.append(path)
        stat.append((name, n, int(path.stat().st_mtime)))
        t += p["duration"]
        used += n
    why.setdefault("capped_by_disk", False)
    why["joined"] = len(entries)
    why["bytes"] = used
    if len(entries) < 2:
        log.warning("reel: the disk budget (%.2f GB) does not fit two clips",
                    max_bytes / 1e9)
        return None
    if why["joined"] < asked:
        log.info("reel: joining %d of %d clip(s) -- %d not on disk, %d "
                 "unreadable, %d a different shape, capped by disk: %s",
                 why["joined"], asked, why["not_on_disk"], why["unreadable"],
                 why["wrong_shape"], why["capped_by_disk"])

    return {"entries": entries, "total_sec": round(t, 3),
            "key": reel_key(stat), "paths": paths, "why": why}


def build(clips_dir: Path, names: list[str],
          max_clips: int = REEL_MAX_CLIPS,
          max_bytes: int | None = None) -> dict | None:
    """The reel for these clips, built only if it is not already there.

    Returns {"name": "_reels/reel-<key>.mp4", "entries": [...],
    "total_sec": N} or None when one cannot be made.
    """
    pl = plan(clips_dir, names, max_clips, max_bytes)
    if pl is None:
        return None
    out_dir = clips_dir / REELS_SUBDIR
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / ("reel-%s.mp4" % pl["key"])
    result = {"name": "%s/%s" % (REELS_SUBDIR, out.name),
              "entries": pl["entries"], "total_sec": pl["total_sec"],
              "why": pl["why"]}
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
