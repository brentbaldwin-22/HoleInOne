"""The produce's tail as one encode: tracers, comet, panels, cache.

WHAT IT REPLACES, step for step:

    render_tracer_video   decode the tee recording, composite the
                          line, encode a tee half
    green comet / cut     write the comet as PNGs, or cut the green
    splice_impact_clip    decode both halves, concatenate, encode
    intro overlay         decode that, draw the panels, encode

Four encodes of the same six seconds, of which only the last one's
bytes were ever served. This does the same work in one ffmpeg
invocation: the recordings are trimmed and concatenated in the
filtergraph, the tracers arrive as cropped layers down pipes, the
panels are stills overlaid at their own expressions, and the
pre-overlay picture is tapped to a cache that the next tracer edit
starts from.

NOTHING ABOUT THE PICTURE CHANGES. The layers are the same arrays
`_TracerLayers.draw` composites -- read out rather than applied --
and the graph performs the same two blends in the same order: the
glow screened, the core alphaed over. Measured against `draw()` on a
real flight: max difference 1, mean 0.0024, which is one eighth of
one 8-bit level and far below what the encode quantises away.

IT DECLINES RATHER THAN GUESSES. Every precondition is checked and
any one of them missing returns `ok=False` with a reason, so the
caller runs the path that was there before. `GR_ONE_PASS=0` declines
everything.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from . import onepass
from .intro_overlay import plan_overlays

log = logging.getLogger("teevision.produce_onepass")


def _zero(nbytes):
    return b"\x00" * nbytes


def build_clip(*, out_path, tee_src, tee_start, tee_dur,
               green_src=None, green_start=None, green_dur=None,
               fps=60.0, width=1920, height=1080,
               tracer=None, comet_points=None, comet_first_frame=0,
               panels_dir=None, panel_spec=None,
               audio_src=None, audio_start=0.0,
               clean_dir=None, upload_id=0, slot=0,
               cache_extra=None, timing=None, force=False,
               replay_start=None, replay_dur=None, replay_points=None,
               ball_lands=False) -> dict:
    """Produce one clip in a single ffmpeg invocation.

    `tracer` is what `render_tracer_video(..., layers_only=True)`
    returned: its `layers` and `visible_count`. `comet_points` are
    the green descent's plotted points in GREEN frame numbers.
    `panel_spec` is the keyword arguments for `plan_overlays`.

    Returns a report with `ok`, the stage timings, whether the clean
    composite was a hit or a miss, and how many ffmpeg invocations
    and encoder outputs it took -- which are not the same number and
    are reported separately, because one invocation writing both the
    final and the cache still runs two encoders.
    """
    t_all = time.perf_counter()
    rep = {"ok": False, "pipeline": "one-pass", "cache": "miss",
           "ffmpeg_invocations": 0, "encoder_outputs": 0}
    # `force` is for the comparison diagnostic, which has to be able
    # to run this path on a deployment where it is switched off --
    # that being the whole point of looking at its output before
    # switching it on.
    if not (force or onepass.enabled()):
        rep["why"] = "GR_ONE_PASS is off"
        return rep
    tee_src = Path(tee_src)
    if not tee_src.exists():
        rep["why"] = "the tee recording is not on disk"
        return rep

    _tee_frames = int(round(float(tee_dur) * float(fps)))
    # ── WHERE THE TEE HALF STARTS IN THE RECORDING ────────────────
    #
    # `visible_count` is the frame loop's own rule, and the frame
    # loop counts frames of the SOURCE: its points are source frame
    # numbers and its reveal schedule is bounded by them. The layer
    # closures below are called with the OUTPUT frame index, which
    # starts at zero. Asking "how much of the line is up on frame 3"
    # when frame 3 of the clip is frame 858 of the recording is a
    # different question with a plausible-looking answer.
    #
    # WHAT IT LOOKED LIKE. On #2081 the clip starts at f12, so the
    # tracer was twelve frames -- a fifth of a second -- late, and
    # looked right. On #2076 the clip starts at f855 and the points
    # run f990..f1196, so every output index fell below the first
    # point and the tee tracer never appeared at all, on a clip whose
    # green comet was perfectly placed: the comet's own closure does
    # the offset, this one did not.
    _tee_f0 = int(round(float(tee_start) * float(fps)))
    _green_frames = (int(round(float(green_dur) * float(fps)))
                     if green_dur else 0)
    # THE GREEN-VIEW REPLAY: the same recording again, from earlier,
    # after the original clip. Only with a green half and a comet.
    _replay_frames = (int(round(float(replay_dur) * float(fps)))
                      if (replay_dur and replay_start is not None
                          and green_src and _green_frames
                          and comet_points) else 0)
    _n_main = _tee_frames + _green_frames
    _n = _n_main + _replay_frames
    if _n <= 0:
        rep["why"] = "the clip has no frames"
        return rep

    # ── THE PANELS, WHICH ALSO SAY HOW MUCH LONGER THE CLIP RUNS ───
    t0 = time.perf_counter()
    _panels, _tail = [], 0.0
    if panel_spec is not None and panels_dir is not None:
        # THE FRAME'S HEIGHT, so the stake's pole is the same share of
        # the picture here as on the other produce path. Without it
        # this one fell back to a 1080p assumption and the sign sat at
        # a different height on anything else.
        # The plate is timed against the original clip; it stays up
        # through the replay because overlays run to the end.
        # With a replay the distance plate shows after the shot, is
        # wiped when the replay starts, and shows again when the ball
        # lands on the replay.
        _spec = dict(panel_spec)
        if _replay_frames:
            _land = max(int(p["frame"]) for p in (replay_points
                        or comet_points) if p.get("frame") is not None)
            _spec["plate_hide_at_sec"] = _n_main / float(fps)
            _spec["plate2_at_sec"] = (
                _n_main / float(fps)
                + (_land / float(fps) - float(replay_start)))
        _plan = plan_overlays(
            panels_dir,
            clip_seconds=(_n if _replay_frames else _n_main) / float(fps),
            frame_h=int(height), **_spec)
        if _plan.get("ok"):
            _panels = _plan["panels"]
            _tail = float(_plan.get("tail_sec") or 0.0)
            if _replay_frames:
                from .intro_overlay import (render_replay_banner,
                                            _x_expr_replay_banner,
                                            REPLAY_BANNER_LEAD_SEC)
                _bn = render_replay_banner()
                if _bn is not None:
                    _bp = Path(panels_dir) / "replay_banner.png"
                    _bn.save(_bp)
                    _t0 = max(0.0, _n_main / float(fps)
                              - REPLAY_BANNER_LEAD_SEC)
                    _panels = list(_panels) + [{
                        "path": _bp,
                        "xy": "x='%s':y=%d:eval=frame"
                              % (_x_expr_replay_banner(_t0, pad=24), 24)}]
        else:
            # A clip without its panels is still a clip; one that
            # never rendered is not. Said out loud rather than
            # silently shipping unbranded.
            rep["panels_why"] = _plan.get("why")
            log.warning("one-pass: no panels (%s)", _plan.get("why"))
    rep["panel_sec"] = round(time.perf_counter() - t0, 3)
    _total = (_n / float(fps)) + _tail
    _n_out = int(round(_total * float(fps)))

    # ── THE LAYERS ────────────────────────────────────────────────
    t0 = time.perf_counter()
    layers = []
    L = (tracer or {}).get("layers")
    vc = (tracer or {}).get("visible_count")
    if L is not None and vc is not None:
        _lw, _lh = L.x1 - L.x0, L.y1 - L.y0
        # ── NO GLOW MEANS NO SCREEN LAYER, NOT AN EMPTY ONE ───────
        #
        # A broadcast tracer is one filled ribbon with straight
        # alpha. Piping an all-zero glow beside it and screening it
        # would be a no-op on the picture and would still cost the
        # whole blend -- 12.90s of a 23.61s render, which is the
        # entire reason the style exists. So the layer is not made.
        _has_glow = bool(getattr(L, "has_glow", True))
        _zg = _zero(_lw * _lh * 3) if _has_glow else b""
        _zc = _zero(_lw * _lh * 4)
        _cbuf = {}

        def _glow(i, _L=L, _vc=vc, _z=_zg, _f0=_tee_f0):
            # AFTER THE CUTOVER THERE IS NO TEE TRACER. The stream
            # still has to carry a frame -- a pipe has no gaps -- so
            # it carries an empty one rather than ffmpeg repeating
            # the last, which would freeze the line over the green.
            if i >= _tee_frames:
                return _z
            return _L.glow_bytes(_vc(_f0 + i)) or _z

        def _core(i, _L=L, _vc=vc, _z=_zc, _f0=_tee_f0):
            if i >= _tee_frames:
                return _z
            _b = _cbuf.get("b")
            _a = _L.core_bytes(_vc(_f0 + i), out=_b)
            if _a is None:
                return _z
            _cbuf["b"] = _a
            return _a.tobytes()

        if _has_glow:
            layers.append(
                onepass.Layer("screen", L.x0, L.y0, _lw, _lh, _glow))
        layers.append(onepass.Layer("over", L.x0, L.y0, _lw, _lh, _core))
        rep["tracer_box"] = [int(L.x0), int(L.y0), int(_lw), int(_lh)]
        rep["tracer_glow"] = _has_glow
        rep["tee_first_frame"] = _tee_f0
    if comet_points and _green_frames:
        from .green_flight import comet_layer_frames

        # THE SAME STYLE THE TEE HALF IS DRAWN IN. It is one shot: a
        # blue halo falling onto the green after an orange ribbon
        # left the tee is two graphics for one ball, and the cut
        # between cameras is exactly where that gets noticed. The
        # tracer render reports which style it resolved, so the comet
        # does not resolve its own and risk disagreeing.
        _cm = comet_layer_frames(comet_points, int(comet_first_frame),
                                 (width, height), _green_frames,
                                 style=(tracer or {}).get("style"),
                                 allow_exit=not ball_lands)
        if _cm.get("ok"):
            _zz = _zero(_cm["w"] * _cm["h"] * 4)

            def _comet(i, _m=_cm["make"], _z=_zz):
                # The comet is on the GREEN half, which starts at the
                # cutover: output frame i is green frame i - tee.
                if i < _tee_frames:
                    return _z
                j = i - _tee_frames
                return _m(j) if j < _green_frames else _z

            layers.append(onepass.Layer("over", _cm["x"], _cm["y"],
                                        _cm["w"], _cm["h"], _comet))
            rep["comet_box"] = [_cm["x"], _cm["y"], _cm["w"], _cm["h"]]
        else:
            rep["comet_why"] = _cm.get("why")
        if _replay_frames and _cm.get("ok"):
            # Its own window: the comet's frame numbers are the
            # recording's, and the replay starts earlier in it.
            _rf0 = int(round(float(replay_start) * float(fps)))
            # Tail as long as the window: the comet trails all the way
            # back to the golfer instead of a 15-frame streak.
            _rc = comet_layer_frames(replay_points or comet_points, _rf0,
                                     (width, height), _replay_frames,
                                     tail_frames=_replay_frames,
                                     style=(tracer or {}).get("style"),
                                     allow_exit=not ball_lands)
            if _rc.get("ok"):
                _zr = _zero(_rc["w"] * _rc["h"] * 4)
                _r0 = _n_main

                def _replay_comet(i, _m=_rc["make"], _z=_zr, _s=_r0,
                                  _c=_replay_frames):
                    j = i - _s
                    return _m(j) if 0 <= j < _c else _z

                layers.append(onepass.Layer("over", _rc["x"], _rc["y"],
                                            _rc["w"], _rc["h"],
                                            _replay_comet))
                rep["replay_box"] = [_rc["x"], _rc["y"], _rc["w"], _rc["h"]]
            else:
                rep["replay_why"] = _rc.get("why")
    rep["replay_frames"] = _replay_frames
    rep["layers"] = len(layers)
    rep["layer_plan_sec"] = round(time.perf_counter() - t0, 3)

    # ── THE CACHE ─────────────────────────────────────────────────
    _key = onepass.cache_key(
        tee_src=tee_src, green_src=green_src, t0=tee_start,
        tee_dur=tee_dur, g0=green_start, green_dur=green_dur,
        height=height, fps=fps,
        extra={**(cache_extra or {}), "tail": round(_tail, 3),
               "replay_fx": 3 if _replay_frames else 0,
               "ball_lands": bool(ball_lands),
               "replay": ([round(float(replay_start), 3),
                           round(float(replay_dur), 3)]
                          if _replay_frames else None)})
    rep["cache_key"] = _key
    _clean = (onepass.clean_path(clean_dir, upload_id, slot, _key)
              if clean_dir else None)
    # A FILE THAT EXISTS IS NOT A FILE THAT FINISHED. A clean
    # composite from a run that was killed mid-encode is a truncated
    # mp4 that ffmpeg will happily read the readable part of, so the
    # clip comes out short with no error anywhere. Its duration is
    # the cheap check that it is whole.
    _hit = False
    if _clean is not None and _clean.exists():
        _hit = _usable(_clean, _total, fps)
        if not _hit:
            log.warning("one-pass: discarding an unusable clean composite "
                        "%s", _clean.name)
            _clean.unlink(missing_ok=True)
    rep["cache"] = "hit" if _hit else "miss"

    # ── AND THE ONE INVOCATION ────────────────────────────────────
    t0 = time.perf_counter()
    if _hit:
        res = onepass.run(
            out_path=out_path, sources=[{"path": _clean}], layers=layers,
            panels=_panels, duration=_total, height=height, fps=fps,
            from_cache=True)
        rep["encoder_outputs"] = 1
    else:
        if green_src and _green_frames:
            srcs = [{"path": tee_src, "args": ["-ss", "%.3f" % tee_start]},
                    {"path": Path(green_src),
                     "args": ["-ss", "%.3f" % float(green_start or 0.0)]}]
            if _replay_frames:
                srcs.append({"path": Path(green_src),
                             "args": ["-ss", "%.3f" % float(replay_start)]})
        else:
            srcs = [{"path": tee_src, "args": ["-ss", "%.3f" % tee_start]}]
        res = onepass.run(
            out_path=out_path, sources=srcs, layers=layers, panels=_panels,
            audio=({"path": Path(audio_src),
                    "args": ["-ss", "%.3f" % float(audio_start)]}
                   if audio_src else None),
            duration=_total, height=height, fps=fps, from_cache=False,
            tee_dur=tee_dur, green_dur=(green_dur if _green_frames else None),
            tail_sec=_tail, clean_out=_clean,
            replay_dur=(replay_dur if _replay_frames else None))
        rep["encoder_outputs"] = 2 if _clean is not None else 1
    rep["ffmpeg_invocations"] = 1
    rep["encode_sec"] = round(time.perf_counter() - t0, 3)
    rep.update({k: v for k, v in res.items()
                if k in ("draw_sec", "pipe_sec", "out_bytes",
                         "clean_bytes", "error", "frames",
                         # What the encode managed and what the box
                         # did to it: see `onepass.run`.
                         "speed_x", "throttle")})
    rep["ok"] = bool(res.get("ok"))
    # A CLEAN COMPOSITE THAT DID NOT FINISH IS NOT KEPT. The next
    # edit would read it, and a truncated one reads as a short clip.
    if _clean is not None and _clean.exists() and not _usable(
            _clean, _total, fps):
        log.warning("one-pass: the clean composite came out unusable — "
                    "removing %s", _clean.name)
        _clean.unlink(missing_ok=True)
        rep["clean_kept"] = False
    elif _clean is not None and _clean.exists():
        rep["clean_kept"] = True
    rep["seconds"] = round(time.perf_counter() - t_all, 3)
    if timing is not None:
        timing.update(rep)
    return rep


def _usable(path, want_seconds, fps, tol_frames=2.0) -> bool:
    """Is this cached composite whole. Never raises.

    A truncated mp4 is the dangerous kind of broken: ffmpeg reads the
    part that is there and the clip comes out short, with nothing
    anywhere saying why. Duration against what it should be, to
    within a couple of frames, is the cheap test.
    """
    try:
        if Path(path).stat().st_size <= 0:
            return False
        from .video import probe_video_info

        _d = (probe_video_info(Path(path), use_cache=False) or {}).get(
            "duration")
        if not _d:
            return False
        return abs(float(_d) - float(want_seconds)) <= tol_frames / float(fps)
    except Exception as exc:  # noqa: BLE001
        log.debug("clean composite check failed for %s: %s", path, exc)
        return False
