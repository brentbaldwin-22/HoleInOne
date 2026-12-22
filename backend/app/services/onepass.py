"""One encode instead of four, and a clean composite worth keeping.

WHAT THIS REPLACES. A tee+green swing encoded the same six seconds
four times: the tracer render wrote a tee half, the green half was
cut or drawn, the composite concatenated them, and the intro overlay
stamped the panels. Each of those decoded a file and encoded another,
and only the last one's bytes were ever served.

MEASURED, one core, six seconds of 1080p60, median of three:

    one encode and nothing else                      10.6s   <- the floor
    one pass from the two recordings                 14.9s
    ...writing the clean composite as well           16.2s
    one pass from the cached clean composite         12.3s

The floor is the floor: a six-second 1080p60 h264 encode costs about
ten and a half seconds on one core and nothing here changes that.
What this removes is the other three encodes and the decodes that
fed them.

THE LAYER IS CROPPED, WHICH IS MOST OF THE WIN. The tracer is piped
in as raw frames rather than written as a video, and how many pixels
go down that pipe decides the cost:

    full frame 1920x1080, 3.0 GB of raw        +5.4s over the floor
    the tracer's own box 1100x760, 1.2 GB      +1.6s

So the layer is the bounding box of what is actually drawn, overlaid
at its offset. Nothing is written to disk and no PNG sequence exists.

THE GLOW SCREENS AND THE CORE DOES NOT, which is why there are two
layers rather than one. `_TracerLayers` composites a screen blend for
the glow and an alpha blend for the core, and a screen cannot be
expressed as alpha-over because it depends on the background. Folding
them into one straight-alpha layer would have been one pipe and 1.5s
cheaper, and would have changed how the tracer looks. So the graph
crops the base to the box, screens the glow into it, pastes it back,
and alphas the core over that -- the same arithmetic the renderer
does per pixel, done by ffmpeg while it is encoding anyway.

THE CLEAN COMPOSITE IS A SECOND OUTPUT, not a second pass. ffmpeg
maps the pre-overlay stream to another file in the same invocation,
so the cache costs the 1.2s of encoding it and nothing of the decode
or the filtering, which have already happened. An edit then skips
straight to the last line of the graph.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import cpu as _cpu
from .encode import AUDIO, codec_threads, thread_args, video_args
# ALIASED. `run` has a local called `threads` (the feeder threads),
# and the shadow turned a config read into a TypeError.
from .encode import threads as _enc_threads

log = logging.getLogger("golfreelz.onepass")

# ── THE CLEAN COMPOSITE'S OWN ENCODE ───────────────────────────────
#
# Higher quality than an intermediate, because unlike one it is read
# again and again -- every later tracer edit encodes the final from
# it, so whatever it loses is lost in every version of the clip. CRF
# 16 at ultrafast: 18.5 MB for six seconds, which is the price of not
# re-reading the recordings.
CLEAN_CRF = int(os.environ.get("GR_CLEAN_CRF", "16"))
CLEAN_PRESET = os.environ.get("GR_CLEAN_PRESET", "ultrafast")
# How long a clean composite is worth keeping, and how much of them.
# A swing nobody has edited in a fortnight is a swing whose next edit
# can afford to read the recordings again.
CLEAN_MAX_AGE_DAYS = float(os.environ.get("GR_CLEAN_MAX_AGE_DAYS", "14"))
CLEAN_MAX_GB = float(os.environ.get("GR_CLEAN_MAX_GB", "8"))
CLEAN_DIRNAME = "_clean"


def enabled() -> bool:
    """Whether the single pass is used. ON, with a way back.

    IT DEFAULTED TO OFF AND THAT WAS RIGHT AT THE TIME. The
    four-encode path had produced every clip this course had and
    this one had produced none; a benchmark cannot tell you whether
    a clip's two halves land on the same instant of golf. So it
    stayed off until somebody had watched both.

    Somebody has. The comparison screen produced #2081 and #2076
    both ways on the real recordings, and the three bugs that came
    out of it -- the reveal asked for at the clip's frame number
    instead of the recording's, the screen blend run in yuv, and a
    diagnostic that was not drawing the comet on the legacy side at
    all -- are fixed and pinned. On a cache hit the single pass was
    32.8% and 38.7% faster than the path it replaces, on the same
    swings, with the clips side by side.

    `GR_ONE_PASS=0` turns it off again, for one deployment at a
    time, and nothing else has to change for that to work: the
    legacy path is not deleted, not deprecated, and not conditional
    on this. It is what runs when this returns False, and it is
    still what runs for any swing the single pass declines.

    EVERY DECLINE IS ON THE RECORD. `_d3_one_pass_at` writes which
    pipeline produced each swing and why into the produce report, and
    `_d3_one_pass_sane` throws the result away and falls back if the
    clip that comes out is the wrong length or the wrong shape. A
    fallback nobody can see is a regression nobody can attribute.
    """
    return os.environ.get("GR_ONE_PASS", "1") in ("1", "true", "yes", "on")


# ── WHAT THE CLEAN COMPOSITE IS OF ─────────────────────────────────
def _stat_key(path) -> str:
    """A file's identity for cache purposes: path, size, mtime.

    Not a content hash. Hashing a three-minute recording to decide
    whether to reuse a six-second cut costs more than the cut did,
    and the recordings are written once by a Pi and never edited --
    size and mtime move when the bytes do.
    """
    try:
        st = Path(path).stat()
        return "%s:%d:%d" % (Path(path).name, st.st_size, int(st.st_mtime))
    except OSError:
        return "%s:missing" % Path(path).name


def cache_key(*, tee_src, green_src, t0, tee_dur, g0, green_dur,
              height, fps, extra=None) -> str:
    """The identity of a clean composite: everything that shapes it.

    EVERY INPUT TO THE PICTURE, and nothing else. The clip's
    boundaries, both recordings' identities, the cutover, the green
    window, the output geometry -- change any of them and this is a
    different composite and gets a different name, so a stale one
    cannot be served. Change only the tracer and it is the same
    composite, which is the entire point.

    `extra` carries whatever else a caller knows shapes the picture:
    the crop, the sync delta, a transition's timing. It is part of
    the key rather than a special case so that a new one cannot be
    forgotten -- a caller that adds a setting and does not add it
    here gets a wrong cache hit, which is why this takes a dict and
    not a fixed list.
    """
    _p = {
        "tee": _stat_key(tee_src),
        "green": _stat_key(green_src) if green_src else None,
        "t0": round(float(t0), 4),
        "tee_dur": round(float(tee_dur), 4),
        "g0": None if g0 is None else round(float(g0), 4),
        "green_dur": None if green_dur is None else round(float(green_dur), 4),
        "height": int(height),
        "fps": round(float(fps), 4),
        "clean": "%s/%s" % (CLEAN_PRESET, CLEAN_CRF),
        "extra": extra or {},
    }
    _s = json.dumps(_p, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(_s.encode()).hexdigest()[:16]


def clean_path(clips_dir, upload_id, slot, key) -> Path:
    """Where this swing's clean composite lives.

    The key is IN THE NAME, so a changed input writes a new file
    rather than overwriting one that something else may be reading,
    and a stale file is visibly stale rather than silently wrong.
    """
    d = Path(clips_dir) / CLEAN_DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    return d / ("clean-%s-%s-%s.mp4" % (int(upload_id), int(slot), key))


def parse_name(path) -> "tuple[int, int] | None":
    """(upload_id, slot) off a cache filename, or None.

    The name is the only place that pairing lives -- the cache has no
    database of its own, on purpose: a table that has to be kept in
    step with a directory is two things to go wrong instead of one.
    """
    try:
        _p = Path(path).stem.split("-")
        if len(_p) >= 4 and _p[0] == "clean":
            return int(_p[1]), int(_p[2])
    except (ValueError, IndexError):
        pass
    return None


def prune(clips_dir, *, max_age_days=None, max_gb=None,
          priority=None) -> dict:
    """Keep the cache from growing without end. Never raises.

    WHAT IT MUST NEVER TOUCH. Only `clean-*.mp4` under the cache's
    own directory, which holds nothing but regenerable composites.
    The recordings, the plotted coordinates and the produced clips
    live elsewhere and are not regenerable -- a cache that can delete
    those is not a cache, it is a bug with a retention policy.

    PRIORITY FIRST, THEN LEAST RECENTLY USED. `priority(upload_id,
    slot)` returns a group: 0 for a swing still being worked on, 1
    for one that has moved on. A draft somebody is editing is worth
    the disk; a clip that has been approved and broadcast is not
    being edited again tonight, and if it is, the composite rebuilds
    from the recordings. Within a group the oldest goes first, by
    access time where the filesystem keeps it and modification time
    otherwise -- "least recently used" means used, not written, and a
    composite read by five edits has an mtime from the first.

    Age is applied before either, because a fortnight-old composite
    is not worth keeping whatever group it is in.
    """
    d = Path(clips_dir) / CLEAN_DIRNAME
    out = {"removed": 0, "freed_bytes": 0, "kept": 0, "kept_bytes": 0}
    if not d.exists():
        return out
    _age = (CLEAN_MAX_AGE_DAYS if max_age_days is None else max_age_days)
    _cap = (CLEAN_MAX_GB if max_gb is None else max_gb) * (1 << 30)
    try:
        now = time.time()
        files = []
        for p in d.glob("clean-*.mp4"):
            try:
                st = p.stat()
            except OSError:
                continue
            _used = max(getattr(st, "st_atime", 0) or 0, st.st_mtime)
            _grp = 0
            if priority is not None:
                _ids = parse_name(p)
                try:
                    _grp = int(priority(*_ids)) if _ids else 0
                except Exception:  # noqa: BLE001
                    _grp = 0
            files.append({"path": p, "size": st.st_size, "used": _used,
                          "group": _grp, "age": now - st.st_mtime})

        def _drop(f, why):
            try:
                f["path"].unlink()
                out["removed"] += 1
                out["freed_bytes"] += f["size"]
                log.debug("clean cache: dropped %s (%s)", f["path"].name, why)
                return True
            except OSError:
                return False

        _left = []
        for f in files:
            if _age > 0 and f["age"] > _age * 86400.0:
                _drop(f, "older than %.0f days" % _age)
            else:
                _left.append(f)
        # Keep the most valuable first: lowest group, then most
        # recently used. Everything past the cap goes.
        _left.sort(key=lambda f: (f["group"], -f["used"]))
        total = 0
        for f in _left:
            if _cap > 0 and (total + f["size"]) > _cap:
                _drop(f, "over the %.1f GB cap" % (_cap / (1 << 30)))
                continue
            total += f["size"]
            out["kept"] += 1
        out["kept_bytes"] = total
    except Exception as exc:  # noqa: BLE001
        log.debug("clean cache prune failed: %s", exc)
    return out



# ── THE LAYERS, AS THEY GO DOWN THE PIPE ───────────────────────────
class Layer:
    """One cropped overlay stream: where it sits and how it blends.

    `kind` is "screen" for the glow and "over" for the core, which is
    the difference between the two halves of how a tracer is drawn
    and the reason this is two streams rather than one.

    `frames(n)` yields exactly `n` buffers of `w*h*channels` bytes --
    3 for a screened layer, 4 for one with alpha. A frame the tracer
    is not on yet is a buffer of zeros, which screens to nothing and
    alphas to nothing: ffmpeg's image demuxer stops at a gap, and a
    pipe has no gaps, so every frame is written whether or not
    anything is on it.
    """

    __slots__ = ("kind", "x", "y", "w", "h", "make")

    def __init__(self, kind, x, y, w, h, make):
        self.kind = kind
        self.x, self.y, self.w, self.h = int(x), int(y), int(w), int(h)
        self.make = make          # make(i) -> bytes for output frame i

    @property
    def channels(self) -> int:
        return 3 if self.kind == "screen" else 4

    @property
    def pix_fmt(self) -> str:
        # BGR, NOT RGB. Every buffer that reaches this class was drawn
        # by OpenCV, whose channel order is BGR, from constants named
        # `TRACER_CORE_BGR` and friends. Labelling the pipe `rgb24`
        # swapped red and blue: the broadcast blue the legacy path
        # draws (RGB 40,110,255) came out of the single pass as RGB
        # 255,110,40 -- orange. Nothing converts; the two bytes are
        # simply read in the order they were written.
        return "bgr24" if self.kind == "screen" else "bgra"


def _feed(fobj, layer, n_frames, stats):
    """Write a layer's frames into `fobj`, counting what it cost.

    BOUNDED MEMORY BY CONSTRUCTION: one buffer, reused, generated on
    demand. Nothing holds a clip's worth of frames, which at 1080p60
    RGBA would be three gigabytes.
    """
    t_draw = t_write = 0.0
    try:
        for i in range(n_frames):
            a = time.perf_counter()
            buf = layer.make(i)
            b = time.perf_counter()
            t_draw += b - a
            fobj.write(buf)
            t_write += time.perf_counter() - b
    except BrokenPipeError:
        # ffmpeg stopped reading -- it has either finished or failed,
        # and either way its own exit code is the answer.
        pass
    finally:
        try:
            fobj.close()
        except (BrokenPipeError, OSError):
            pass
    stats["draw_sec"] = round(stats.get("draw_sec", 0.0) + t_draw, 3)
    stats["pipe_sec"] = round(stats.get("pipe_sec", 0.0) + t_write, 3)


def build_graph(*, layers, panels, from_cache, tee_dur=None, green_dur=None,
                height=1080, fps=60.0, want_clean=False, tail_sec=0.0,
                replay_dur=None):
    """The filtergraph, and which input index each thing is.

    Returns (filter_complex, order) where `order` lists the inputs in
    the order they must be given to ffmpeg after the sources.

    TWO SHAPES. From the recordings the graph trims, scales and
    concatenates first; from a cached clean composite that work is
    already in the file and the graph starts at the overlays. Both
    end in the same chain, so a clip produced either way is composed
    the same.
    """
    parts = []
    if from_cache:
        base = "0:v"
        idx = 1
    else:
        parts.append(
            "[0:v]trim=end=%.3f,setpts=PTS-STARTPTS,scale=-2:%d,fps=%s,"
            "setsar=1[v0]" % (float(tee_dur), int(height), fps))
        if green_dur:
            # Dip to black either side of the cut into the replay.
            _fo = (",fade=t=out:st=%.3f:d=0.3"
                   % max(0.0, float(green_dur) - 0.3)) if replay_dur else ""
            parts.append(
                "[1:v]trim=end=%.3f,setpts=PTS-STARTPTS,scale=-2:%d,fps=%s,"
                "setsar=1%s[v1]" % (float(green_dur), int(height), fps, _fo))
            if replay_dur:
                # The green view again, from its own input so it can
                # start earlier in the same recording.
                parts.append(
                    "[2:v]trim=end=%.3f,setpts=PTS-STARTPTS,scale=-2:%d,"
                    "fps=%s,setsar=1,fade=t=in:st=0:d=0.3[v2]"
                    % (float(replay_dur), int(height), fps))
                parts.append("[v0][v1][v2]concat=n=3:v=1:a=0[cat]")
                base, idx = "cat", 3
            else:
                parts.append("[v0][v1]concat=n=2:v=1:a=0[cat]")
                base, idx = "cat", 2
        else:
            base, idx = "v0", 1
    # ── THE PLATE'S TAIL, HELD BEFORE ANYTHING IS DRAWN ───────────
    #
    # The distance plate drops in after the ball comes to rest, which
    # on a short clip is past its last frame, so the picture is held
    # on its final frame for a moment. `tpad` has to come before the
    # overlays are scheduled against it -- they are timed in output
    # seconds -- and before the clean tap, so a cached composite is
    # the same length as the clip it was taken from.
    if tail_sec and float(tail_sec) > 0:
        parts.append("[%s]tpad=stop_mode=clone:stop_duration=%.3f[tp]"
                     % (base, float(tail_sec)))
        base = "tp"
    # THE CLEAN COMPOSITE IS TAPPED HERE, before anything editable is
    # drawn on it. That is what makes it reusable: it is the picture
    # minus exactly the things an edit changes.
    if want_clean:
        parts.append("[%s]split=2[base][clean]" % base)
        base = "base"
    order = []
    cur = base
    for n, lay in enumerate(layers):
        order.append(lay)
        _in = "%d:v" % (idx + n)
        _o = "s%d" % n
        if lay.kind == "screen":
            # Crop, screen, paste back: a screen blend needs both
            # pictures the same size, and making the glow full-frame
            # to satisfy that would cost more than the crop saves.
            #
            # ── AND IT SCREENS IN RGB, WHICH IS NOT A DETAIL ──────
            #
            # `blend` works on whatever planes it is handed, and here
            # that was yuv420p, where black is Y=16 U=128 V=128 and
            # not zero. Screen is 1-(1-a)(1-b), so a glow layer that
            # is empty everywhere -- the whole layer outside the
            # stroke -- drove U and V towards 255 instead of leaving
            # the picture alone. Measured on a plain 0x3366aa field
            # with an all-zero layer: out came 0xba1eff. That is the
            # magenta rectangle over the tracer's bounding box, and
            # it is the box because the layer is cropped to it.
            #
            # `gbrp` is planar RGB: black is 0 on all three, so an
            # empty layer screens to nothing. Same field, same layer,
            # through gbrp: 0x3366a9, which is the yuv round trip and
            # not the blend.
            parts.append("[%s]split=2[c%da][c%db]" % (cur, n, n))
            parts.append("[c%da]crop=%d:%d:%d:%d,format=gbrp[c%dc]"
                         % (n, lay.w, lay.h, lay.x, lay.y, n))
            parts.append("[%s]format=gbrp[c%dg]" % (_in, n))
            parts.append("[c%dc][c%dg]blend=all_mode=screen[c%dd]"
                         % (n, n, n))
            parts.append("[c%db][c%dd]overlay=%d:%d:format=yuv420[%s]"
                         % (n, n, lay.x, lay.y, _o))
        else:
            parts.append("[%s][%s]overlay=%d:%d:format=yuv420[%s]"
                         % (cur, _in, lay.x, lay.y, _o))
        cur = _o
    for n, _p in enumerate(panels or []):
        _in = "%d:v" % (idx + len(layers) + n)
        _o = "p%d" % n
        parts.append("[%s][%s]overlay=%s:format=yuv420[%s]"
                     % (cur, _in, _p["xy"], _o))
        cur = _o
    if cur == base and not want_clean:
        # Nothing drawn at all: give the chain a name anyway so the
        # caller's -map does not have to know that.
        parts.append("[%s]null[out]" % cur)
    else:
        parts.append("[%s]null[out]" % cur)
    return ";".join(parts), order


def run(*, out_path, sources, layers, panels, audio=None, duration=None,
        height=1080, fps=60.0, from_cache=False, tee_dur=None,
        green_dur=None, clean_out=None, tail_sec=0.0, timeout=900,
        replay_dur=None) -> dict:
    """One ffmpeg: everything on, one encode, optionally a clean tap.

    `sources` are the video inputs in graph order -- a cached clean
    composite, or the tee and green recordings each with their own
    `-ss`. `layers` are the piped tracer streams, `panels` the still
    overlays. `clean_out` writes the pre-overlay picture to a second
    file from the same decode and the same filters.

    ONE PIPE IS STDIN AND THE REST ARE FIFOS, because a process has
    one standard input and the glow and the core are two streams. The
    writers are threads: ffmpeg reads them in lockstep with its own
    encoding, so a writer that ran to completion first would need a
    clip's worth of frames buffered somewhere, and there is nowhere
    for three gigabytes to go.

    Returns a report: what it cost, how many passes it was (one), and
    what came out. Never raises for an ffmpeg failure -- `ok` says.
    """
    t_all = time.perf_counter()
    out_path = Path(out_path)
    rep = {"ok": False, "encode_passes": 1, "frames": 0,
           "from_cache": bool(from_cache), "wrote_clean": False}
    n_frames = int(round(float(duration) * float(fps))) if duration else 0
    rep["frames"] = n_frames

    fc, order = build_graph(
        layers=layers, panels=panels, from_cache=from_cache,
        tee_dur=tee_dur, green_dur=green_dur, height=height, fps=fps,
        want_clean=bool(clean_out), tail_sec=tail_sec, replay_dur=replay_dur)
    # THE LAYERS COVER THE PICTURE, NOT THE TAIL. The tracer has
    # finished by the time the plate drops; the held frame carries no
    # new tracer, so the pipes stop at the clip's own length and
    # `eof_action` is not reached because the overlays above it have
    # already ended.

    cmd = ["ffmpeg", "-y", "-loglevel", "error", *thread_args()]
    for s in sources:
        cmd += list(s.get("args") or [])
        # The DECODER's threads, for this input. The flags at the
        # front of the command reach the first input only.
        cmd += [*codec_threads(), "-i", str(s["path"])]
    # The piped layers: the first on stdin, any others on a fifo.
    _tmp = Path(out_path).parent / ("_fifo-%d" % os.getpid())
    _fifos = []
    for n, lay in enumerate(order):
        cmd += ["-f", "rawvideo", "-pix_fmt", lay.pix_fmt,
                "-s", "%dx%d" % (lay.w, lay.h), "-r", "%.6f" % float(fps)]
        if n == 0:
            cmd += ["-i", "-"]
        else:
            f = Path(str(_tmp) + "-%d" % n)
            f.unlink(missing_ok=True)
            os.mkfifo(f)
            _fifos.append((f, lay))
            cmd += ["-i", str(f)]
    for p in (panels or []):
        cmd += ["-i", str(p["path"])]
    if audio:
        cmd += list(audio.get("args") or []) + ["-i", str(audio["path"])]
    cmd += ["-filter_complex", fc, "-map", "[out]"]
    cmd += ["-map", ("%d:a?" % (len(sources) + len(order) + len(panels or []))
                     if audio else "0:a?")]
    if duration:
        cmd += ["-t", "%.3f" % float(duration)]
    cmd += [*video_args(final=True), *AUDIO, "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(out_path)]
    if clean_out:
        cmd += ["-map", "[clean]",
                "-map", ("%d:a?" % (len(sources) + len(order)
                                    + len(panels or []))
                         if audio else "0:a?")]
        if duration:
            cmd += ["-t", "%.3f" % float(duration)]
        cmd += [*codec_threads(),
                "-c:v", "libx264", "-preset", CLEAN_PRESET,
                "-crf", str(CLEAN_CRF), *AUDIO, "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(clean_out)]

    stats: dict = {}
    proc = None
    threads: list = []
    # ── WHAT THE BOX DID TO US WHILE WE ENCODED ───────────────────
    #
    # A container over its CPU quota is not slowed down evenly -- it
    # is stopped until the next period. ffmpeg then reports a normal
    # frame rate for the time it was allowed to run while the wall
    # clock says something else, and no breakdown of OUR work can
    # tell that apart from work that simply took longer. Two reads
    # and a subtraction answer it.
    _thr0 = _cpu.throttle_stat()
    _peak = {"threads": None}
    _watch_stop = threading.Event()

    def _watch(pid):
        """Peak thread count of the encode, sampled from /proc.

        ASKED BECAUSE THE ANSWER WAS A GUESS. `-threads` is a codec
        option and reaches only the codec it sits in front of, so
        "we set it to one" and "it ran one thread" are different
        claims. This measures the second one.
        """
        while not _watch_stop.wait(0.25):
            try:
                with open("/proc/%d/status" % pid, "r") as fh:
                    for line in fh:
                        if line.startswith("Threads:"):
                            _n = int(line.split()[1])
                            if (_peak["threads"] or 0) < _n:
                                _peak["threads"] = _n
                            break
            except (OSError, ValueError, IndexError):
                return

    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        threading.Thread(target=_watch, args=(proc.pid,),
                         daemon=True).start()
        for f, lay in _fifos:
            th = threading.Thread(
                target=lambda f=f, lay=lay: _feed(open(f, "wb"), lay,
                                                  n_frames, stats),
                daemon=True)
            th.start()
            threads.append(th)
        if order:
            _feed(proc.stdin, order[0], n_frames, stats)
        else:
            proc.stdin.close()
        err = proc.stderr.read()
        proc.wait(timeout=timeout)
        for th in threads:
            th.join(timeout=10)
        if proc.returncode != 0:
            rep["error"] = (err or b"").decode("utf-8", "replace")[-800:]
            log.warning("one-pass produce failed: %s", rep["error"][:300])
            return rep
    except subprocess.TimeoutExpired:
        rep["error"] = "ffmpeg did not finish in %ds" % timeout
        if proc:
            proc.kill()
        return rep
    except Exception as exc:  # noqa: BLE001
        rep["error"] = "%s: %s" % (type(exc).__name__, exc)
        log.warning("one-pass produce raised: %s", exc)
        return rep
    finally:
        _watch_stop.set()
        for f, _ in _fifos:
            f.unlink(missing_ok=True)

    if not out_path.exists() or out_path.stat().st_size == 0:
        rep["error"] = "ffmpeg reported success but wrote no file"
        return rep
    rep.update(stats)
    rep["ok"] = True
    rep["out_bytes"] = out_path.stat().st_size
    # ── HOW FAST, AND AGAINST WHAT ────────────────────────────────
    #
    # `speed_x` is ffmpeg's own units: seconds of finished video per
    # second of wall clock. Below 1.0 means the encode is slower than
    # the clip plays, which on one core at 1080p60 is expected and is
    # the number to watch move. Derived from the duration asked for
    # and the time it took rather than scraped from ffmpeg's stderr,
    # which `-loglevel error` suppresses.
    _wall = time.perf_counter() - t_all
    if duration and _wall > 0:
        rep["speed_x"] = round(float(duration) / _wall, 3)
    rep["throttle"] = _cpu.throttled_since(_thr0, _wall)
    rep["ffmpeg_peak_threads"] = _peak["threads"]
    rep["ffmpeg_threads_asked"] = _enc_threads()
    if clean_out and Path(clean_out).exists():
        rep["wrote_clean"] = True
        rep["clean_bytes"] = Path(clean_out).stat().st_size
    rep["seconds"] = round(time.perf_counter() - t_all, 3)
    return rep
