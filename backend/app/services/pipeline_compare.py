"""Produce one swing both ways and say how the two differ.

WHY THIS EXISTS. `GR_ONE_PASS` is off because the four-encode path
has produced every clip this course has and the single pass has
produced none. Being faster on a benchmark is not evidence that a
clip's two halves line up on the right frame. This is how somebody
looks at both clips before deciding.

IT WRITES NOTHING. No clip row, no swing record, no participant, no
production status, nothing in Draft Produced. Two files under
`_compare/`, both labelled, both swept.

AND BOTH SIDES GET THE SAME INPUTS. The geometry is gathered once
and handed to both pipelines, so a difference in the output is a
difference between the pipelines rather than between two readings of
the swing. That also means these are not byte-for-byte the clips a
real produce would make -- the produce derives its own boundaries
from the recording, and this reads them off the saved swing. Said
out loud on the report, because "the comparison matched" about two
clips neither of which is the production one would be worthless.

WHAT IS MEASURED AND WHAT IS MERELY PLANNED is kept apart, which is
the point the whole diagnostic turns on. Duration, frame count,
resolution, rate, audio and size come from probing the finished
files. The camera transition is FOUND in the picture, by looking for
the hard cut. Everything else -- the strike frame, where the tracer
starts and stops, the panel timing -- is the plan that went IN, and
two pipelines agreeing about their inputs is not evidence that their
outputs are synchronised.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from pathlib import Path

log = logging.getLogger("golfreelz.compare")

COMPARE_DIRNAME = "_compare"
# How long a comparison's files are worth keeping. They exist to be
# looked at once, next to each other, by somebody deciding.
COMPARE_MAX_AGE_HOURS = 24.0


def compare_dir(clips_dir) -> Path:
    d = Path(clips_dir) / COMPARE_DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def sweep(clips_dir, max_age_hours=None) -> int:
    """Drop comparison files nobody is looking at. Never raises."""
    d = Path(clips_dir) / COMPARE_DIRNAME
    if not d.exists():
        return 0
    _age = (COMPARE_MAX_AGE_HOURS if max_age_hours is None else max_age_hours)
    n, now = 0, time.time()
    for p in list(d.iterdir()):
        try:
            if now - p.stat().st_mtime > _age * 3600.0:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink()
                n += 1
        except OSError:
            pass
    return n


def probe(path) -> dict:
    """What the finished file actually is. Never raises.

    MEASURED, not planned. Every field here comes from the file that
    was written; nothing in it is an input echoed back.
    """
    out = {"ok": False}
    try:
        p = Path(path)
        if not p.exists() or p.stat().st_size == 0:
            out["why"] = "no file"
            return out
        _j = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", str(p)],
            capture_output=True, timeout=120)
        import json as _json

        _d = _json.loads(_j.stdout or b"{}")
        _v = next((s for s in _d.get("streams", [])
                   if s.get("codec_type") == "video"), None)
        _a = next((s for s in _d.get("streams", [])
                   if s.get("codec_type") == "audio"), None)
        out["bytes"] = p.stat().st_size
        out["duration_sec"] = round(float(
            _d.get("format", {}).get("duration") or 0.0), 3)
        if _v:
            out["width"] = int(_v.get("width") or 0)
            out["height"] = int(_v.get("height") or 0)
            _r = (_v.get("r_frame_rate") or "0/1").split("/")
            out["fps"] = (round(float(_r[0]) / float(_r[1]), 3)
                          if len(_r) == 2 and float(_r[1]) else None)
            out["frames"] = int(_v.get("nb_frames") or 0) or None
            out["pix_fmt"] = _v.get("pix_fmt")
            out["vcodec"] = _v.get("codec_name")
        if _a:
            out["audio_codec"] = _a.get("codec_name")
            out["audio_channels"] = int(_a.get("channels") or 0)
            out["audio_duration_sec"] = round(
                float(_a.get("duration") or 0.0), 3)
        # FRAMES COUNTED, where the container did not say. `nb_frames`
        # is absent often enough that trusting it is how a comparison
        # comes back with one side blank.
        if not out.get("frames"):
            _c = subprocess.run(
                ["ffprobe", "-v", "error", "-count_frames",
                 "-select_streams", "v:0", "-show_entries",
                 "stream=nb_read_frames", "-of", "csv=p=0", str(p)],
                capture_output=True, timeout=300)
            try:
                out["frames"] = int((_c.stdout or b"0").strip() or 0) or None
            except ValueError:
                pass
        out["ok"] = True
        return out
    except Exception as exc:  # noqa: BLE001
        out["why"] = "%s: %s" % (type(exc).__name__, exc)
        return out


def find_cut(path, near_sec=None, window_sec=3.0) -> dict:
    """Where the picture actually changes camera. Never raises.

    FOUND, NOT ASSUMED. The tee-to-green cut is a hard cut: one frame
    is a tee box and the next is a green, so the difference between
    consecutive frames spikes there and nowhere near it. ffmpeg's
    scene score is exactly that number, so this asks for it rather
    than decoding the clip in Python.

    `near_sec` narrows the search to a window around where the cut
    was PLANNED, which keeps a bright intro panel sliding in from
    being mistaken for it. The result is still measured; the plan
    only says where to look.

    Returns {"sec", "frame", "score"} or {"why"}.
    """
    out = {}
    try:
        _ss = []
        if near_sec is not None and window_sec:
            _lo = max(0.0, float(near_sec) - float(window_sec))
            _ss = ["-ss", "%.3f" % _lo, "-t", "%.3f" % (2 * float(window_sec))]
            out["searched_from_sec"] = round(_lo, 3)
        _r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", *_ss, "-i", str(path),
             "-vf", "select='gt(scene,0.2)',metadata=print:file=-",
             "-an", "-f", "null", "-"],
            capture_output=True, timeout=300)
        _best, _at = 0.0, None
        _t = None
        for line in (_r.stdout or b"").decode("utf-8", "replace").splitlines():
            line = line.strip()
            if line.startswith("frame:"):
                _p = line.split("pts_time:")
                _t = float(_p[1].strip()) if len(_p) > 1 else None
            elif "scene_score=" in line and _t is not None:
                try:
                    _s = float(line.split("scene_score=")[1])
                except ValueError:
                    continue
                if _s > _best:
                    _best, _at = _s, _t
        if _at is None:
            out["why"] = "no hard cut found in the window"
            return out
        out["sec"] = round(_at + (float(out.get("searched_from_sec") or 0.0)
                                  if _ss else 0.0), 3)
        out["score"] = round(_best, 4)
        return out
    except Exception as exc:  # noqa: BLE001
        out["why"] = "%s: %s" % (type(exc).__name__, exc)
        return out


def stills(path, out_dir, at_secs, tag) -> list:
    """One frame at each instant, for looking at the transition.

    THREE FRAMES AROUND A CUT tell an operator in a second what no
    number does: the last tee frame, the first green frame, and one
    either side. Written as jpgs beside the clips.
    """
    outs = []
    for n, t in enumerate(at_secs):
        _p = Path(out_dir) / ("%s-f%d.jpg" % (tag, n))
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", "%.3f" % float(t),
                 "-i", str(path), "-frames:v", "1", "-q:v", "3", str(_p)],
                check=False, timeout=120)
            if _p.exists() and _p.stat().st_size:
                outs.append({"sec": round(float(t), 3), "name": _p.name})
        except Exception as exc:  # noqa: BLE001
            log.debug("compare: still at %.2fs failed: %s", t, exc)
    return outs


# ── WHAT TO FLAG ───────────────────────────────────────────────────
#
# A comparison that lists forty numbers and leaves the reader to spot
# the one that matters has not done the job. These are the
# differences that mean something is wrong rather than merely
# different, with the tolerance each one is allowed.
def rows(legacy, onepass, planned) -> list:
    """The table, with the differences that matter marked."""
    def _r(what, a, b, *, same=True, note=None, measured=True):
        _f = False
        if same and a is not None and b is not None:
            _f = (a != b) if not isinstance(a, float) else abs(a - b) > 1e-9
        return {"what": what, "legacy": a, "onepass": b, "flag": _f,
                "note": note, "measured": measured}

    L, O = legacy.get("probe", {}), onepass.get("probe", {})

    def _near(what, a, b, tol, note=None):
        _f = (a is not None and b is not None and abs(float(a) - float(b))
              > tol)
        return {"what": what, "legacy": a, "onepass": b, "flag": _f,
                "note": note, "measured": True}

    out = [
        _r("Processing time (s)", legacy.get("seconds"),
           onepass.get("seconds"), same=False,
           note="lower is better; this is the whole point"),
        _near("Output duration (s)", L.get("duration_sec"),
              O.get("duration_sec"), 0.05),
        _r("Frame count", L.get("frames"), O.get("frames")),
        _r("Resolution", "%sx%s" % (L.get("width"), L.get("height")),
           "%sx%s" % (O.get("width"), O.get("height"))),
        _r("Frame rate", L.get("fps"), O.get("fps")),
        _r("Pixel format", L.get("pix_fmt"), O.get("pix_fmt")),
        _near("Audio duration (s)", L.get("audio_duration_sec"),
              O.get("audio_duration_sec"), 0.10,
              note="drifting here is a sync problem, not a size one"),
        _r("Audio", "%s %sch" % (L.get("audio_codec"),
                                 L.get("audio_channels")),
           "%s %sch" % (O.get("audio_codec"), O.get("audio_channels"))),
        _near("Camera transition (s) — FOUND in the picture",
              (legacy.get("cut") or {}).get("sec"),
              (onepass.get("cut") or {}).get("sec"), 0.05,
              note="measured by looking for the hard cut, not read off "
                   "the inputs"),
        _r("File size (MB)",
           round((L.get("bytes") or 0) / 1e6, 2),
           round((O.get("bytes") or 0) / 1e6, 2), same=False,
           note="the one-pass clip is a generation younger, so a small "
                "difference here is expected"),
        _r("ffmpeg invocations", legacy.get("invocations"),
           onepass.get("invocations"), same=False),
        _r("Encoder outputs", legacy.get("encoders"),
           onepass.get("encoders"), same=False,
           note="one invocation writing the clip and the cache is two"),
        _r("Clean composite cache", "n/a", onepass.get("cache"), same=False),
    ]
    # ── AND THE PLAN, MARKED AS THE PLAN ───────────────────────────
    #
    # Both pipelines were handed these, so of course they match. That
    # is not evidence of anything about the rendered videos, and a
    # table that let them sit unlabelled next to the measured rows
    # would be inviting exactly that reading.
    for _what, _v in (planned or {}).items():
        out.append({"what": _what, "legacy": _v, "onepass": _v,
                    "flag": False, "measured": False,
                    "note": "an INPUT to both — not a measurement of "
                            "either output"})
    return out
