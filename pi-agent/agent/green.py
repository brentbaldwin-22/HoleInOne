"""Green-side capture agent. Continuously buffers frames in RAM and
long-polls the backend for triggers. When a trigger arrives (sent by
the paired tee's event-trigger call), commits the pre-roll buffer and
keeps recording until the tee's /event-stop hits the backend (polled
once per second via /event-status), then uploads.

The duration of one session is therefore variable — it matches what
the tee Pi recorded, which itself ends when the tee box has been
empty for no_person_timeout_seconds.

TWO CAPS, AND ONLY ONE OF THEM IS A LENGTH. `max_clip_seconds` is the
point at which the green starts ASKING whether it can still hear the
tee; while the /event-status poll is answering, the stop signal is on
its way and the recording carries on. `green_hard_cap_seconds`
(default 10 min) is the real bound, and it applies whatever the link
is doing.

This used to be one number that ended the clip outright, which made it
a length cap wearing a runaway guard's name: it had to be held above
the tee's own cap by hand, in two config files, enforced by nothing.
#2236 is what that costs — tee 3m07s, green 2m35s, and a golfer who
hit near the end with no green half to produce him from.

No person detection here — the trigger comes from the tee Pi, so the
green just has to be recording when the ball lands."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Optional

import cv2

from .common import (
    clock_offset,
    agent_build_id,
    ClipWriter,
    DeliveryMeter,
    link_info_fields,
    read_throttled,
    reclock_fps,
    write_fps_for,
    stream_info_fields,
    BackendClient,
    BackgroundUploader,
    FrameBuffer,
    HeartbeatThread,
    build_audio_recorder,
    drain_camera_settings,
    handle_camera_command,
    mux_audio_into_video,
    open_camera,
)
from .focus_meter import FocusMeter
from .livestream import LiveStreamer
from .copyengine import CopyEngine, preroll_seconds

log = logging.getLogger("golfreelz_agent.green")
# The build id is a hash of the installed agent source, so this
# changes on every update and is identical on two Pis running the
# same code — which is the whole question when one camera's clips
# look wrong and the other's do not. See agent_build_id().
FIRMWARE = f"green-0.1.0+{agent_build_id()}"


class GreenAgent:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.client = BackendClient(cfg["backend_url"], cfg["auth_token"])
        self.cam_cfg = cfg.get("camera", {})
        self.buffer_seconds = float(cfg.get("buffer_seconds", 5))
        # ── NO LONGER HONOURED HERE EITHER ──────────────────────────
        #
        # It was the SAME HOLD AS THE TEE and right for the same
        # reason: the trigger says a golfer has walked onto the tee
        # box, not that anyone is about to hit, and nothing reaches
        # the green for twenty seconds at least. It worked because
        # BOTH halves held — they started together and the pair lined
        # up.
        #
        # The tee stopped holding, because a group already standing on
        # it can be over the ball when the dwell completes. That left
        # this one alone: the tee opens at trigger-5s and the green at
        # trigger+5s, fifteen seconds apart, which reads on the cards
        # as a green short of footage it never lost — and leaves a
        # fast swing landing about three seconds inside this window.
        #
        # STILL READ, so a rig that sets it is told it is ignored
        # rather than left wondering why its green clips grew.
        self.record_delay = float(cfg.get("record_delay_seconds", 10))
        if self.record_delay > 0:
            log.info(
                "record_delay_seconds=%.0f is set but is no longer "
                "honoured on a green — the clip starts when the trigger "
                "reaches it, pre-roll and all, so a group that hits "
                "straight away is not landing before the camera rolls. "
                "The setting can be removed from config.yaml.",
                self.record_delay,
            )
        # Runaway-safety cap — recording normally ends on the tee's
        # /event-stop signal, this only kicks in if the signal never
        # arrives. 10 min handles a slow foursome.
        # A BACKSTOP, not the clip length — the green stops when the tee
        # signals it. Kept above the tee's own cap so the tee's stop is
        # always what ends a normal clip, with enough headroom that a
        # slow stop-poll doesn't truncate the green half; if the signal
        # never arrives, this bounds the damage. Moves with the tee's cap:
        # at 120s there, 45s here would have the GREEN cutting every long
        # clip short, which is the one thing this must never do.
        self.max_clip_seconds = float(cfg.get("max_clip_seconds", 150))
        # ── AND WHAT IT IS ACTUALLY FOR ────────────────────────────
        #
        # #2236: the tee recorded 3m07s and the green 2m35s, which is
        # 150s + the 5s pre-roll to the frame. The last golfer hit near
        # the end and there was no green half to produce him from.
        #
        # The cap did exactly what it was set to do and nothing it is
        # FOR. Every line about it says the same thing -- "only kicks
        # in if the signal never arrives", "a backstop for a lost
        # signal", "in case the stop signal never arrives (tee crash,
        # network split)" -- and then it fires on a clip whose stop
        # signal was coming along fine, merely later than 150s.
        #
        # Keeping it right needed the green's number to be held above
        # the tee's by hand, in two config files, with nothing to
        # enforce it and one example file carrying a single
        # `max_clip_seconds` key for both rigs. That is a trap, and it
        # springs silently: the green half is simply shorter and the
        # swings at the end of it cannot be produced.
        #
        # So the cap now guards the thing it is named for. While the
        # /event-status poll is ANSWERING, the green can hear the tee
        # and there is nothing to be safe from, so it keeps recording.
        # The cap bites when the channel has gone quiet, which is the
        # tee crash and the network split it was written for.
        #
        # This one bounds the damage when that happens. The module
        # docstring has said "default 10 min" since it was written;
        # the code has said 150s. 600 is what the words say.
        self.hard_cap_seconds = float(
            cfg.get("green_hard_cap_seconds", 600))
        # How often to ask the backend whether the tee has signalled
        # end-of-session. 1 s keeps the green's clip within ~1 s of
        # the tee's clip without spamming the endpoint.
        self.stop_poll_interval = float(cfg.get("stop_poll_interval_seconds", 1.0))
        # HOW MUCH RING TO CUT around a tee-side impact. Generous after,
        # because the flight time is not known at the moment the club
        # meets the ball -- it is the thing the producer measures
        # afterwards -- and a window that ends before the ball lands
        # cannot be recovered. Short before, because nothing worth
        # showing on the green happens while the ball is still on
        # the tee.
        _ai = (cfg.get("audio_trigger") or {})
        self.impact_before_sec = float(_ai.get("green_before_sec", 2.0))
        self.impact_after_sec = float(_ai.get("green_after_sec", 10.0))
        self.poll_timeout = int(cfg.get("poll_timeout_seconds", 25))
        self.heartbeat_seconds = int(cfg.get("heartbeat_seconds", 60))
        # Compress each clip to H.264 before upload. Green runs on a
        # cellular SIM where raw clips are slow to send and eat the data
        # plan. Green is only the wide/landing angle AND the dual-camera
        # composite already downscales everything to 720p, so uploading
        # green at full 1080p / high bitrate was wasted bandwidth: default
        # to 720p @ 1.5 Mbps — a much smaller file, uploads far faster, and
        # no quality loss the composite would have kept anyway. Override in
        # config; set bitrate 0 to disable compression (fast wired/WiFi).
        self.upload_bitrate_kbps = int(cfg.get("upload_bitrate_kbps", 1500))
        # 720 WHEN THE KEY IS ABSENT, unlike the tee, which defaults to
        # None. So "unset" does not mean "off" here -- it means 720, and
        # a config that omits the line gets downscaling it never asked
        # for. Turning it off on a green takes an explicit
        # `upload_scale_height: 0`; 0 is falsy, so the uploader passes
        # scale_height=None.
        self.upload_scale_height = cfg.get("upload_scale_height", 720)
        # NOT /tmp. The spool (work_dir/pending) holds clips part-way
        # through an upload, sometimes for tens of minutes across
        # link outages -- and /tmp does not survive a reboot. The
        # unit's StateDirectory= creates this owned by the service
        # user, so a config that never mentions work_dir still gets
        # somewhere durable.
        self.work_dir = Path(
            cfg.get("work_dir", "/var/lib/golfreelz-agent"))
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.stopping = threading.Event()
        self.buffer: Optional[FrameBuffer] = None
        self.frame_shape: Optional[tuple[int, int]] = None
        self.fps = float(self.cam_cfg.get("fps", 30))
        # What this camera is really sending, for the admin card — the
        # config's fps is a belief on an RTSP camera, never a request.
        self._delivery = DeliveryMeter()
        self._open_size = None
        self._open_fps = None
        self._stream_profile = None

    def stop(self) -> None:
        self.stopping.set()

    def run(self) -> None:
        cap = open_camera(self.cam_cfg)
        # Asked of the capture, not taken from the config: the point of
        # the readout is to show where the two disagree.
        try:
            import cv2 as _cv2
            _w = int(cap.get(_cv2.CAP_PROP_FRAME_WIDTH) or 0)
            _h = int(cap.get(_cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            self._open_fps = float(cap.get(_cv2.CAP_PROP_FPS) or 0) or None
            if _w and _h:
                self._open_size = (_w, _h)
        except Exception as exc:  # noqa: BLE001
            log.debug("could not read the stream geometry: %s", exc)
        # NOT buffer_seconds OUTRIGHT. With the copy engine running,
        # the pre-roll is the segment ring on disk and this one is read
        # only by the decode fallback -- 1.9GB of frames at 1080p60 for
        # a ring nothing looks at, on a Pi already holding the segments.
        # Same rule the tee has used since the copy engine landed.
        self.buffer = FrameBuffer(preroll_seconds(self.cfg), self.fps)
        self._cap_frames = 0
        self._cap_gaps = 0
        self._cap_worst = 0.0
        self._cap_last = None
        # NB: do NOT cap cv2.setNumThreads here. Capping it to 2
        # starved the mp4v ENCODER — measured 9.9 fps of throughput
        # versus 31 fps with the full pool — and the encoder, not the
        # camera, is the pipeline's bottleneck.

        # Start the livestream helper before the capture thread so the
        # very first frame can be forwarded if an admin happens to be
        # watching.
        self.streamer = LiveStreamer(
            self.client, on_focus_mode=self._on_focus_mode,
            on_lens_command=self._on_lens_command,
        )
        self.streamer.start()

        # Background thread continuously drains the camera into the
        # ring buffer; the main thread does long-polling + recording
        # commits.
        capture_thread = threading.Thread(
            target=self._capture_loop, args=(cap,),
            daemon=True, name="capture",
        )
        capture_thread.start()

        from .battery import BatteryMonitor

        _batt = BatteryMonitor(self.cfg.get("battery"))
        # No ROI on the green: it has no tee box, so the meter falls
        # back to the middle-lower half of the frame -- the green and
        # its surrounds rather than the sky.
        _focus = FocusMeter()
        self._focus = _focus

        def _hb_extra():
            out = {}
            if (r := _batt.read_averaged()):
                out["battery_voltage"] = r["voltage"]
                out["battery_current_a"] = r["current_a"]
            # Needs no sensor, unlike the above — which is the point, on
            # a rig with no INA226 fitted. See read_throttled().
            if (t := read_throttled()):
                out["throttled"] = json.dumps(t)[:500]
            if (f := _focus.read()):
                out.update(f)
            out.update(drain_camera_settings(self))
            out.update(stream_info_fields(self))
            # WHAT THE UPLINK LOOKS LIKE FROM HERE. Read over USB and
            # /proc, so it costs the cellular link nothing and arrives
            # even when that link is too starved to hold an SSH session
            # -- which is the only time anyone wants it.
            out.update(link_info_fields())
            return out or None

        hb = HeartbeatThread(
            self.client, self.heartbeat_seconds, FIRMWARE,
            extra_fn=_hb_extra,
        )
        self._hb = hb
        hb.start()

        # Uploads run on a background worker so a slow (cellular) upload
        # never blocks us from listening for the next trigger — that
        # blocking was making the green miss the start of an event and
        # record a short clip out of sync with the tee.
        self.uploader = BackgroundUploader(
            self.client,
            compress_kbps=self.upload_bitrate_kbps,
            scale_height=self.upload_scale_height,
            # Under work_dir on purpose: the spool move must stay on one
            # filesystem or the rename fails across devices.
            spool_dir=self.work_dir / "pending",
            spool_max_mb=int(self.cfg.get("upload_spool_max_mb", 2048)),
            spool_max_age_hours=float(
                self.cfg.get("upload_spool_max_age_hours", 24)),
            fresh_timeout=int(self.cfg.get("upload_fresh_timeout", 60)),
            idle_timeout=int(self.cfg.get("upload_idle_timeout", 90)),
            patient_timeout=int(self.cfg.get("upload_patient_timeout", 120)),
            # DELIBERATELY LONGER THAN THE TEE'S. Both Pis record the same
            # event and stop within a second of each other, so an equal
            # settle would have them wake into the SAME window and upload
            # simultaneously — turning a fix for contention into a
            # metronome for it. The tee goes first because its clip is
            # the one the tracer needs.
            settle_seconds=float(self.cfg.get("upload_settle_seconds", 240)),
            backoff_base=float(self.cfg.get("upload_backoff_base", 20)),
            backoff_max=float(self.cfg.get("upload_backoff_max", 600)),
            chunked=bool(self.cfg.get("upload_chunked", True)),
            chunk_kb=int(self.cfg.get("upload_chunk_kb", 512)),
        )
        self.uploader.start()
        # The stream-copy engine, when config asks for it. None leaves
        # the green exactly as it was. A green is the right place to try
        # it: its clip window is decided by the tee, so the only thing
        # under test here is the recording itself.
        self._copy = CopyEngine.from_config(self.cfg, self.work_dir)
        if self._copy is not None:
            self._copy.start()

        log.info(
            "green agent running: buffer=%.1fs max=%.0fs poll=%ds",
            self.buffer_seconds, self.max_clip_seconds, self.poll_timeout,
        )
        try:
            while not self.stopping.is_set():
                try:
                    response = self.client.poll_trigger(self.poll_timeout)
                except Exception as exc:
                    log.warning("poll_trigger failed: %s — retry in 5s", exc)
                    time.sleep(5)
                    continue
                trigger = response.get("trigger") if response else None
                if trigger is None:
                    continue
                session_id = trigger.get("session_id")
                if not session_id:
                    log.warning("poll_trigger response missing session_id: %s", response)
                    continue
                log.info(
                    "trigger received: session=%s event=%s hole=%s",
                    session_id, trigger.get("event_id"), trigger.get("hole_number"),
                )
                # AN IMPACT THAT HAS ALREADY HAPPENED. A dwell trigger
                # says "start recording"; this says "the club met the
                # ball at T", and there is no recording that can be
                # started in time for that. Cut backwards out of the
                # ring instead, which holds minutes of footage and has
                # had the flight in it since before the message
                # arrived.
                if trigger.get("impact_at") is not None:
                    try:
                        if self._cut_at_impact(session_id, trigger):
                            continue
                    except Exception as exc:  # noqa: BLE001
                        log.warning("could not cut at the impact (%s) — "
                                    "falling back to recording", exc)
                # ── NO HOLD. THE GREEN ROLLS FROM THE TRIGGER ────────
                #
                # It used to sleep `record_delay_seconds` on the
                # reasoning that "the ball is not coming this way yet"
                # -- true, and it was the right call while the TEE
                # held for the same ten seconds. The two cancelled:
                # both halves started together and the pair lined up.
                #
                # The tee stopped holding, because a group already
                # standing on it can be over the ball when the dwell
                # completes and the hold was being spent on the shot.
                # That left this one alone on its side of the pair,
                # and the asymmetry is the whole of it: the tee clip
                # now opens at trigger-5s and the green at trigger+5s,
                # fifteen seconds apart, which reads on the cards as
                # the green being short of footage it never lost.
                #
                # Worse than cosmetic. The same group that made the
                # tee's hold wrong hits within a second or two of the
                # trigger, and a seven-second flight then lands about
                # three seconds inside this window. It works today. It
                # is three seconds from not working, for a saving of
                # ten seconds of green footage per clip.
                #
                # The runaway cap and the tee's stop signal still end
                # the recording; only the wait at the front is gone.
                # `record_delay_seconds` is read at startup to say it
                # is ignored, as on the tee.
                _not_before = None
                self._record_and_upload(session_id, not_before=_not_before)
        finally:
            self.stopping.set()
            capture_thread.join(timeout=2)
            cap.release()
            hb.stop()
            # Give any in-flight upload a moment to finish before exit.
            self.uploader.stop(drain_timeout=10.0)
            self.streamer.stop()

            if getattr(self, '_copy', None) is not None:
                self._copy.stop()
    # -----------------------------------------------------------------

    def _cut_at_impact(self, session_id: str, trigger: dict) -> bool:
        """Cut this green's ring around a tee-side impact. True if sent.

        THE CLOCKS HAVE TO BE RECONCILED FIRST. `impact_at` is on the
        TEE's clock and this ring's segments are named on THIS Pi's,
        and the two were measured 0.69s apart on 26 Oct -- most of a
        ball flight's worth of error, and all of it in the part of the
        clip that matters. Each Pi measures its own offset from real
        time, so the instant is carried back to real time with the
        tee's and forward again with this one:

            true  = impact_at - tee_offset
            local = true + my_offset

        Either offset missing means that side could not reach an NTP
        server, and the honest thing is to use the stamp as given
        rather than correct by half the difference -- which would be
        wrong by that side's whole error.

        False on anything that does not work, and the caller falls
        back to recording. A green that cannot cut must not also stop
        producing clips.
        """
        if self._copy is None:
            return False
        try:
            impact = float(trigger["impact_at"])
        except (KeyError, TypeError, ValueError):
            return False
        tee_off = trigger.get("tee_clock_offset_sec")
        my_off, _ = clock_offset()
        adj = ""
        if tee_off is not None and my_off is not None:
            impact = impact - float(tee_off) + float(my_off)
            adj = (" (clocks: tee %+.3fs, mine %+.3fs)"
                   % (float(tee_off), float(my_off)))
        elif tee_off is not None or my_off is not None:
            adj = " (only one clock measured — using the stamp as given)"

        before = float(self.impact_before_sec)
        after = float(self.impact_after_sec)
        t0, t1 = impact - before, impact + after
        first, last = self._copy.ring.span()
        if first is None or t0 < first or t1 > last:
            log.warning(
                "impact at %.3f needs %.1f..%.1f and the ring holds %s..%s "
                "— cannot cut this one%s", impact, t0, t1, first, last, adj)
            return False

        clip_path = self._copy.clips_dir / f"{session_id}.mp4"
        res = self._copy.ring.extract(t0, t1, clip_path)
        if not res.get("ok"):
            log.warning("could not cut the green ring (%s)", res.get("why"))
            return False
        self.uploader.enqueue(session_id, clip_path, res["start"],
                              real_fps=None, precompressed=True,
                              gaps=res.get("gaps"))
        # IMPACT, NOT AUDIO. This green has no microphone and its
        # clips are silent; what was heard was the TEE's audio, and
        # this is the video cut around that instant. "AUDIO CUT" in a
        # green journal reads as "cut with audio" and invites somebody
        # to go looking for a mic that was never there.
        log.info(
            "IMPACT CUT: session=%s — %.1fs (%.1f MB) spanning %.1f..%.1f "
            "around the tee's impact%s",
            session_id, res["seconds"], res["bytes"] / 1e6,
            -before, after, adj,
        )
        return True

    def _on_lens_command(self, op: str, amount: int,
                         params: dict | None = None,
                         repeat: int = 1) -> None:
        """Zoom/focus nudge or an exposure change. See
        common.handle_camera_command — shared with the tee runner so the
        two cannot drift. A green camera watches the ball come DOWN, so
        it wants the same short shutter the tee does."""
        handle_camera_command(self, op, amount, params, repeat)

    def _on_focus_mode(self, seconds: float) -> None:
        """Backend says focus mode is armed for `seconds` (0 = off).

        Called on every watch-status poll while armed, so the deadline
        keeps sliding forward and the mode ends a beat after the backend
        stops asking -- no explicit "off" message to lose.

        Guarded on both attributes because this arrives from the
        livestream thread, which starts before the meter and the
        heartbeat exist on the green runner.
        """
        deadline = time.monotonic() + float(seconds or 0)
        meter = getattr(self, "_focus", None)
        if meter is not None:
            meter.set_fast_until(deadline)
        hb = getattr(self, "_hb", None)
        if hb is not None:
            hb.set_fast_until(deadline)

    def _capture_loop(self, cap) -> None:
        """Drain the camera into the ring buffer as fast as it'll
        deliver frames. Runs until self.stopping is set."""
        while not self.stopping.is_set():
            ok, frame = cap.read()
            if ok and frame is not None:
                self._focus.sample(frame)
            if not ok or frame is None:
                time.sleep(0.02)
                continue
            # Camera-side delivery stats — see tee.py. Separates "the
            # camera stalled" from "we lost frames" in the log.
            _cnow = time.time()
            if self._cap_last is not None:
                _cgap = _cnow - self._cap_last
                # AGAINST WHAT THE CAMERA IS DELIVERING, not what the
                # config believes. This counter is the one that says
                # "the camera stalled" as opposed to "our pipeline fell
                # behind" — and on a camera configured for 50 while
                # delivering 30, it called every ordinary 33 ms interval
                # a stall, because the threshold it was using was 36 ms.
                # A diagnostic that cries camera fault on a healthy
                # camera is worse than no diagnostic.
                _dfps, _ = self._delivery.read()
                if _cgap > 1.8 / max(1.0, _dfps or self.fps):
                    self._cap_gaps += 1
                    self._cap_worst = max(self._cap_worst, _cgap)
            self._cap_last = _cnow
            self._cap_frames += 1
            self._delivery.tick()
            if self.frame_shape is None:
                self.frame_shape = (frame.shape[0], frame.shape[1])
            self.buffer.push(time.time(), frame.copy())
            self.streamer.update_frame(frame)

    def _copy_stop_policy(self, session_id: str):
        """A green stops when the tee tells it to. Same poll interval
        and the same forgiving failure handling as the decode loop: a
        flaky link should make us over-record by a second, never stop
        a clip early."""
        # COUNTED, because the failure mode is silent. A poll that
        # throws every time and a poll that answers "not yet" every
        # time produce exactly the same thing -- a clip that runs to
        # its length cap -- and at debug level neither leaves a trace.
        # A green that records 150s instead of 15s is 200MB on a
        # cellular link, so which of the two it was has to be
        # answerable afterwards.
        state = {"next_check": 0.0, "polls": 0, "failures": 0,
                 "last_error": None, "warned": False,
                 # WHEN THE CLIP STARTED and WHEN THE TEE WAS LAST
                 # AUDIBLE. The cap is allowed to pass only while the
                 # second of these is recent: see `hard_cap_seconds`.
                 "t0": None, "last_ok": None, "extended": 0}

        def _stop(now: float):
            if state["t0"] is None:
                state["t0"] = now
            if now < state["next_check"]:
                return None
            state["next_check"] = now + self.stop_poll_interval
            state["polls"] += 1
            try:
                status = self.client.event_status(session_id)
            except Exception as exc:  # noqa: BLE001
                state["failures"] += 1
                state["last_error"] = str(exc)[:200]
                log.debug("event_status poll failed: %s", exc)
                # Say it ONCE, out loud, when it is clearly not a blip.
                if state["failures"] >= 10 and not state["warned"]:
                    state["warned"] = True
                    log.warning(
                        "event_status has failed %d times for session=%s "
                        "(%s) — this green cannot hear the tee's stop "
                        "signal and will record until its length cap",
                        state["failures"], session_id, state["last_error"],
                    )
                return None
            state["last_ok"] = now
            return "stop_signal" if status.get("stop_signal") else None

        def _extend(now: float):
            """Seconds the recording may run past its cap, or None.

            Asked by the capture engine at the deadline and nowhere
            else, so a green whose stop signal is arriving normally is
            never cut short by a backstop meant for one that is not.
            """
            _t0 = state["t0"]
            if _t0 is not None and now - _t0 >= self.hard_cap_seconds:
                log.warning(
                    "green: session=%s has run %.0fs and reached the HARD "
                    "cap (green_hard_cap_seconds=%.0f) — ending it. %d "
                    "stop-polls, %d of them failed.",
                    session_id, now - _t0, self.hard_cap_seconds,
                    state["polls"], state["failures"],
                )
                return None
            # CAN WE STILL HEAR THE TEE? A poll that answered within
            # the last few intervals means the channel is up and the
            # stop signal is on its way, so there is nothing for a
            # runaway guard to guard.
            _ok = state["last_ok"]
            if _ok is None or now - _ok > self.stop_poll_interval * 5:
                log.warning(
                    "green: session=%s hit max_clip_seconds=%.0f and the "
                    "tee has not been heard from (%d polls, %d failed, "
                    "last error %s) — ending the clip. THIS is what the "
                    "cap is for.",
                    session_id, self.max_clip_seconds, state["polls"],
                    state["failures"], state["last_error"],
                )
                return None
            if not state["extended"]:
                log.info(
                    "green: session=%s has reached max_clip_seconds=%.0f "
                    "but the tee is still answering (%d polls, %d failed) "
                    "— carrying on rather than truncating the green half. "
                    "The cap is a backstop for a lost signal, not a clip "
                    "length; the hard stop is %.0fs.",
                    session_id, self.max_clip_seconds, state["polls"],
                    state["failures"], self.hard_cap_seconds,
                )
            state["extended"] += 1
            return max(1.0, self.stop_poll_interval * 5)

        _stop.stats = state
        _stop.extend = _extend
        return _stop

    def _record_and_upload(
        self, session_id: str, not_before: float | None = None,
    ) -> None:
        # WHICH ENGINE RECORDS THIS CLIP. Asked before anything is
        # committed, so an unhealthy ring falls through to the code
        # below rather than losing the clip. The stop rule is the
        # green's own: keep going until the tee says stop, or the
        # runaway cap fires.
        _copy = getattr(self, "_copy", None)
        if _copy is not None and _copy.ready():
            _copy.record_and_upload(
                self, session_id, self._copy_stop_policy(session_id),
                not_before=not_before,
            )
            return
        if _copy is not None:
            log.warning("copy engine is not ready (%s) — recording "
                        "session=%s the old way", _copy.status(), session_id)
        """Commit the current ring buffer to an MP4 and keep writing
        new frames from the buffer until the tee Pi signals stop
        (via /event-stop, observed by polling /event-status) or the
        runaway-safety cap is hit. Then upload."""
        snapshot = self.buffer.snapshot()
        if not snapshot:
            log.warning("buffer empty at trigger; skipping session=%s", session_id)
            return
        # The buffer kept filling through the hold, so committing it
        # would put back the seconds we just decided not to record.
        # Never drop it all: the writer sizes itself from a frame.
        if not_before is not None:
            _kept = [f for f in snapshot if f[0] >= not_before]
            _dropped = len(snapshot) - len(_kept)
            snapshot = _kept if len(_kept) >= 2 else snapshot[-2:]
            log.info(
                "record: held %.0fs, dropped %d pre-roll frames",
                self.record_delay, _dropped,
            )
        height, width = snapshot[0][1].shape[:2]
        # First-frame wall-clock time (start of the committed pre-roll).
        # Reported on upload for dual-camera cut alignment.
        first_frame_ts = snapshot[0][0]
        # SAME RULE AS THE TEE, from the same place. This camera's
        # config has always matched what it delivers, which is why its
        # clips look right — but that was luck, and a green stamped at
        # the wrong rate would be spliced against a tee stamped at the
        # right one.
        # The delivery meter is handed in as the second opinion — see
        # write_fps_for. Without it, a bursty RTSP stream can defeat the
        # pre-roll median and silently fall back to the config.
        write_fps, _measured, _why = write_fps_for(
            snapshot, self.fps, delivered=self._delivery.read()[0],
        )
        # Kept for the heartbeat: the card should report the rate clips
        # are REALLY stamped at, not the one the config hoped for.
        self._last_write_fps = write_fps
        # One line per recording, as the tee logs — this is the number
        # that decides whether a clip is smooth, and it should not take
        # a disagreement to make it visible.
        log.info(
            "record: nominal_fps=%.1f measured_fps=%s write_fps=%.2f "
            "preroll_frames=%d (%s)",
            self.fps, f"{_measured:.2f}" if _measured else "—",
            write_fps, len(snapshot), _why,
        )
        clip_path = self.work_dir / f"{session_id}.mp4"
        clip_writer = ClipWriter(clip_path, write_fps, (width, height))
        if not clip_writer.ok:
            log.error("VideoWriter failed for %s", clip_path)
            return

        # Parallel audio capture; folded into the MP4 at release().
        # Best-effort — see tee.py for the error-handling shape.
        audio_recorder = build_audio_recorder(self.cfg, self.work_dir)
        audio_recorder.start(session_id)
        # One thing at a time — see BackgroundUploader.capture_started.
        self.uploader.capture_started()

        # Hand the pre-roll to the encoder thread. Encoding runs off
        # this loop (see ClipWriter) so a hitch can't stall the drain
        # and wrap the ring buffer — that overflow is how frames get
        # destroyed and clips come out choppy.
        _cap_at_start = self._cap_frames
        _cap_t_start = time.time()
        for _ts, f in snapshot:
            clip_writer.submit(_ts, f)
        last_written_ts = snapshot[-1][0]
        preroll_span = snapshot[-1][0] - snapshot[0][0]
        start = time.time()
        deadline = start + self.max_clip_seconds
        next_stop_check = start + self.stop_poll_interval
        stop_reason = "unknown"

        while not self.stopping.is_set():
            current = self.buffer.snapshot()
            new_frames = [(ts, f) for ts, f in current if ts > last_written_ts]
            for ts, f in new_frames:
                clip_writer.submit(ts, f)
                last_written_ts = ts
            now = time.time()
            if now > deadline:
                stop_reason = "max_clip_seconds"
                log.warning(
                    "max_clip_seconds (%.0fs) hit before stop signal; stopping",
                    self.max_clip_seconds,
                )
                break
            if now >= next_stop_check:
                next_stop_check = now + self.stop_poll_interval
                try:
                    status = self.client.event_status(session_id)
                except Exception as exc:
                    # Transient network error — log at debug and try
                    # again next interval; we'd rather over-record by
                    # a second than stop early on a flaky link.
                    log.debug("event_status poll failed: %s", exc)
                else:
                    if status.get("stop_signal"):
                        stop_reason = "stop_signal"
                        log.info(
                            "stop signal received for %s after %.1fs",
                            session_id, now - start,
                        )
                        break
            time.sleep(0.05)
        clip_writer.close()

        # Stop the parallel audio capture and fold the WAV into the MP4.
        wav_done = audio_recorder.stop()
        if wav_done is not None:
            # Delay audio by the silent pre-roll's playback length so it
            # lines up with the trigger moment, not the start of the
            # pre-roll (arecord only starts once recording begins).
            preroll_seconds = preroll_span
            muxed = mux_audio_into_video(
                clip_path, wav_done,
                # The pre-roll is silent (those frames were buffered
                # before recording began), and an RTSP mic needs its
                # session negotiated on top of that. lead_seconds is
                # zero for an ALSA mic, so this is the same number as
                # before wherever the mic hangs off the Pi.
                audio_delay_seconds=(
                    preroll_seconds + audio_recorder.lead_seconds
                ),
            )
            if muxed:
                # LOG THE DELAY THAT WAS ACTUALLY APPLIED, and both of
                # its parts. Logging preroll_seconds alone understated
                # it by the RTSP connect time, which is the one number
                # you need when a clap is heard off its frame.
                log.info(
                    "audio: muxed into %s (delay=%.2fs = preroll %.2fs "
                    "+ connect %.2fs)",
                    clip_path.name,
                    preroll_seconds + audio_recorder.lead_seconds,
                    preroll_seconds, audio_recorder.lead_seconds,
                )

        size = clip_path.stat().st_size if clip_path.exists() else 0
        real_span = last_written_ts - first_frame_ts
        frames_written = clip_writer.n_written
        # NO AVERAGE RE-TIMING — that re-clocked every clip to its mean
        # rate, and one stall inside an otherwise healthy recording then
        # played the healthy parts slow. reclock_fps asks the narrower
        # question instead: are there fewer frames in this file than its
        # own header needs for the time it covers? When gap filling did
        # its job there are not, and this is None.
        # Checked against what the clip was actually STAMPED at, which
        # is write_fps and not the config — those were the same number
        # here for as long as the config happened to be right, and the
        # day it is not, checking against the config would compare a
        # file to a header it does not have.
        real_fps = reclock_fps(frames_written, real_span, write_fps)
        if real_fps:
            log.warning(
                "clip is short for its length: %d frames over %.2fs is "
                "%.2f fps, but it is stamped %.2f — re-clocking on upload "
                "so it plays in real time and stays length-matched to the "
                "tee (%.2fs instead of %.2fs)",
                frames_written, real_span, real_fps, write_fps,
                real_span, frames_written / write_fps,
            )
        _captured = frames_written - clip_writer.n_filled
        log.info(
            "recorded %s: %d frames, %.1f MB (reason=%s) | timing: "
            "%d captured @ %.1f fps eff, %d gap-filled, %d gap(s), "
            "worst %.0f ms | camera delivered %d frames (%.1f fps, "
            "%d gap(s), worst %.0f ms), queue drops %d, fills skipped %d",
            clip_path.name, frames_written, size / (1024 * 1024),
            stop_reason, _captured,
            (_captured / real_span) if real_span > 0.5 else 0.0,
            clip_writer.n_filled, clip_writer.n_gaps,
            clip_writer.worst_gap * 1000.0,
            self._cap_frames - _cap_at_start,
            (self._cap_frames - _cap_at_start)
            / max(0.001, time.time() - _cap_t_start),
            self._cap_gaps, self._cap_worst * 1000.0,
            clip_writer.n_dropped, clip_writer.n_fills_skipped,
        )
        self._cap_frames = 0
        self._cap_gaps = 0
        self._cap_worst = 0.0

        # Hand the clip to the background uploader and return AT ONCE, so
        # we're back listening for the next trigger immediately. The
        # worker does the (slow, cellular) compress + upload + cleanup off
        # the capture path, so we never miss the start of the next event.
        self.uploader.capture_ended()
        self.uploader.enqueue(session_id, clip_path, first_frame_ts, real_fps=real_fps)
