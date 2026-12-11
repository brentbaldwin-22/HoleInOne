import { useEffect, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api, viewerId } from "../api.js";
import { Brand, Icon } from "../components/Brand.jsx";
import { fmtDateTime } from "../time.js";

/**
 * Near-live broadcast channel. Polls /api/broadcast/next, autoplays the
 * returned clip, then asks for the next one. During dead time the server
 * returns `kind: "slate"` and we render a leaderboard card for a few
 * seconds before re-polling.
 *
 * Query params:
 *   ?course_id=N  — restrict the channel to one course (clubhouse-TV mode).
 *   ?fullscreen=1 — hide all chrome for kiosk displays.
 */

export default function Watch() {
  const [params] = useSearchParams();
  // Share-link mode (/c/<token>): the token is signed server-side and
  // resolves to EXACTLY one channel — the only thing this URL can play.
  // Handed to club pros / GMs; no channel picker, no admin chrome.
  const { shareToken } = useParams();
  const courseId = shareToken ? null : params.get("course_id") || null;
  // Channel mode (?channel=course-2 | best): a continuous looping
  // playlist of Broadcast clips instead of the per-viewer near-live
  // picker. The playlist refetches on every wrap so freshly promoted
  // clips join the loop without a reload.
  const channel = shareToken || params.get("channel") || null;
  const kiosk = params.get("fullscreen") === "1";

  const [item, setItem] = useState(null);
  const [error, setError] = useState(null);
  const [contests, setContests] = useState(null);
  const [channelInfo, setChannelInfo] = useState(null);
  const [airplayAvailable, setAirplayAvailable] = useState(false);
  // ── FILLING THE SCREEN WHERE THERE IS NO FULLSCREEN ───────────────
  //
  // iPHONE SAFARI HAS NO ELEMENT FULLSCREEN. `requestFullscreen` does
  // not exist on an element there and `webkitRequestFullscreen` is
  // iPad-only, so the expand button called a method that wasn't there
  // and nothing happened at all -- no error, no change, the same press
  // that works on a laptop. The one native fullscreen an iPhone offers
  // is `video.webkitEnterFullscreen()`, which is NOT what this page
  // wants: it hands the clip to iOS's own player, which drops the
  // course/hole/distance overlay, and swapping `src` for the next clip
  // in the loop kicks straight back out of it -- so a channel would
  // leave fullscreen every clip.
  //
  // So where the real API is missing, the frame fills the viewport
  // itself: fixed to all four corners, black, over everything. It is
  // the browser's viewport rather than the whole display, so Safari's
  // own bars may stay, but the picture is as large as this page can
  // make it, the overlay survives, and the loop plays on without
  // interruption.
  const [filled, setFilled] = useState(false);
  const videoRef = useRef(null);
  const frameRef = useRef(null);
  const advanceTimer = useRef(null);
  const playlistRef = useRef({ clips: [], idx: -1 });

  // AirPlay (Safari/iOS/macOS): the video element announces when a
  // playback target (Apple TV / AirPlay-capable TV) is reachable.
  useEffect(() => {
    const v = videoRef.current;
    if (!v || !window.WebKitPlaybackTargetAvailabilityEvent) return;
    const onAvail = (e) =>
      setAirplayAvailable(e.availability === "available");
    v.addEventListener("webkitplaybacktargetavailabilitychanged", onAvail);
    return () =>
      v.removeEventListener(
        "webkitplaybacktargetavailabilitychanged", onAvail,
      );
  }, [item?.kind]);

  function showAirplayPicker() {
    try {
      videoRef.current?.webkitShowPlaybackTargetPicker?.();
    } catch {
      /* not supported — button only renders when it is */
    }
  }

  function toggleFullscreen() {
    const el = frameRef.current;
    if (!el) return;
    if (filled) { setFilled(false); return; }
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      (document.exitFullscreen || document.webkitExitFullscreen)?.call(
        document,
      );
      return;
    }
    // ASKED OF THE ELEMENT, NOT OF THE BROWSER'S NAME. Whether this
    // device can put a div on the whole screen is a question the div
    // answers; guessing from the user agent gets iPads and desktop
    // Safari wrong in opposite directions.
    const req = el.requestFullscreen || el.webkitRequestFullscreen;
    if (typeof req === "function") {
      try {
        const r = req.call(el);
        // A BROWSER MAY STILL SAY NO -- in a cross-origin iframe, or
        // without a user gesture it recognises. The promise rejecting
        // is the only notice of that, and without this the button
        // would once again do nothing visible.
        if (r && typeof r.catch === "function") r.catch(() => setFilled(true));
        return;
      } catch {
        /* older implementations throw instead; fill below */
      }
    }
    setFilled(true);
  }

  // ── THE WAY BACK OUT ──────────────────────────────────────────────
  //
  // There is no Esc on a phone, so the button that filled the screen
  // is the only way back and has to stay reachable -- it is inside the
  // frame, so it comes along. The back gesture leaves the page
  // entirely and React unmounts us, which is why the scroll lock is
  // undone on cleanup rather than on the press.
  useEffect(() => {
    if (!filled) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKey = (e) => { if (e.key === "Escape") setFilled(false); };
    window.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = prev;
      window.removeEventListener("keydown", onKey);
    };
  }, [filled]);

  async function next() {
    if (channel) {
      try {
        let pl = playlistRef.current;
        if (pl.idx + 1 >= pl.clips.length) {
          const data = shareToken
            ? await api.sharedChannelPlaylist(shareToken)
            : await api.broadcastChannelPlaylist(channel);
          setChannelInfo({ label: data.label, count: (data.clips || []).length });
          pl = { clips: data.clips || [], idx: -1 };
          playlistRef.current = pl;
        }
        if (!pl.clips.length) {
          // Empty channel — show a slate and re-check in a bit.
          setItem({ kind: "slate", duration_ms: 15000 });
          setError(null);
          return;
        }
        pl.idx += 1;
        setItem(pl.clips[pl.idx]);
        setError(null);
      } catch (e) {
        setError(e.message);
        advanceTimer.current = setTimeout(next, 6000);
      }
      return;
    }
    try {
      const data = await api.broadcastNext(viewerId(), courseId);
      setItem(data);
      setError(null);
    } catch (e) {
      setError(e.message);
      // Try again in a bit; don't tightloop on errors.
      advanceTimer.current = setTimeout(next, 6000);
    }
  }

  // Initial pull + grab leaderboard data for slate frames.
  useEffect(() => {
    playlistRef.current = { clips: [], idx: -1 };
    next();
    api.contests().then(setContests).catch(() => {});
    return () => clearTimeout(advanceTimer.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId, channel]);

  // Slate frames advance themselves on a timer.
  useEffect(() => {
    if (item?.kind === "slate") {
      clearTimeout(advanceTimer.current);
      advanceTimer.current = setTimeout(next, item.duration_ms || 8000);
    }
    return () => clearTimeout(advanceTimer.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item]);

  // Video advances on ended / errored.
  function onVideoEnded() { next(); }
  function onVideoError() {
    // Give it a beat in case it's a transient buffering thing.
    clearTimeout(advanceTimer.current);
    advanceTimer.current = setTimeout(next, 2500);
  }

  return (
    <div className={kiosk ? "watch-stage kiosk" : "watch-stage"}>
      {!kiosk && (
        <div className="wrap wide" style={{ paddingBottom: 0 }}>
          <Brand subtitle="Broadcast" />
          <div className="inline" style={{ justifyContent: "space-between", marginBottom: 8 }}>
            <p className="small muted" style={{ margin: 0 }}>
              <Icon name="play" size={14} />{" "}
              {channel
                ? `${channelInfo?.label || "Channel"} — continuous broadcast${
                    channelInfo ? ` · ${channelInfo.count} clips` : ""
                  }`
                : `Par-3 swings, near-live.${
                    courseId ? " Single-course feed." : " All courses."
                  }`}
            </p>
            {!shareToken && (
              <div className="inline" style={{ gap: 8 }}>
                <Link to="/contests" className="btn ghost small" style={{ width: "auto" }}>Contests</Link>
              </div>
            )}
          </div>
        </div>
      )}

      <div className={filled ? "watch-frame watch-frame-filled"
                             : "watch-frame"}
           ref={frameRef}>
        {error && (
          <div className="watch-error">
            <p>Couldn't load the channel: <code>{error}</code></p>
          </div>
        )}

        {item?.kind === "swing" && (
          <>
            <video
              ref={videoRef}
              src={item.video_url}
              poster={item.thumbnail_url || undefined}
              autoPlay
              playsInline
              muted /* required for autoplay on most browsers */
              x-webkit-airplay="allow"
              onEnded={onVideoEnded}
              onError={onVideoError}
              className="watch-video"
            />
            <ClipOverlay item={item} />
          </>
        )}

        {/* Player controls — bottom-left, out of the way of the clip
            info. AirPlay only appears when a target is reachable
            (Safari-family browsers). */}
        <div
          className="watch-controls"
          style={{
            position: "absolute", left: 10, bottom: 10, zIndex: 5,
            display: "flex", gap: 8,
          }}
        >
          <button
            type="button"
            onClick={toggleFullscreen}
            title={filled ? "Back to the page" : "Fill the screen"}
            style={{
              background: "rgba(0,0,0,0.45)", color: "#fff",
              border: "1px solid rgba(255,255,255,0.35)",
              borderRadius: 6, width: 34, height: 30,
              cursor: "pointer", fontSize: 15, lineHeight: 1, padding: 0,
            }}
          >
            {filled ? "\u2715" : "\u26f6"}
          </button>
          {airplayAvailable && (
            <button
              type="button"
              onClick={showAirplayPicker}
              title="Play on a TV via AirPlay"
              style={{
                background: "rgba(0,0,0,0.45)", color: "#fff",
                border: "1px solid rgba(255,255,255,0.35)",
                borderRadius: 6, width: 34, height: 30,
                cursor: "pointer", fontSize: 14, lineHeight: 1, padding: 0,
              }}
            >
              📺
            </button>
          )}
        </div>

        {item?.kind === "slate" && (
          <Slate contests={contests} courseId={courseId} />
        )}

        {!item && !error && <div className="watch-loading">Loading channel…</div>}
      </div>
    </div>
  );
}

function ClipOverlay({ item }) {
  // Deliberately minimal chrome: no course/hole/HIGHLIGHT box — just
  // the golfer (when known) and the clip's capture date + time in the
  // bottom-right corner.
  const when = item.captured_at
    ? fmtDateTime(item.captured_at, [], {
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
      })
    : null;
  if (!when && !item.golfer_name) return null;
  return (
    // ── NOT `br` ────────────────────────────────────────────────────
    // `.br` is `display: block; height: 0` -- a utility the sheet
    // describes as "a line break inside an overlay", and it was on the
    // overlay ITSELF. So the overlay was a zero-height block: its
    // `display: flex` and `justify-content: flex-end` were overridden,
    // its `inset: 0` collapsed, and the golfer's name and the distance
    // spilled DOWNWARD from the top of the frame instead of sitting at
    // the bottom -- white text straight over the picture with none of
    // the gradient that is there to make it readable. Filling the
    // screen made it unmissable; it was wrong on the page too. This is
    // the only use of `br` in the app, so the class simply goes.
    <div className="watch-overlay">
      {item.golfer_name && (
        <div className="watch-overlay-title">{item.golfer_name}</div>
      )}
      {item.ball_in_cup && (
        <div className="tiny upper" style={{ color: "var(--emerald-300)" }}>
          ball in cup
        </div>
      )}
      {!item.ball_in_cup && item.distance_from_pin_feet != null && (
        <div className="tiny upper muted-on-dark">
          {item.distance_from_pin_feet}ft from pin
        </div>
      )}
      {when && (
        <div className="tiny upper muted-on-dark">{when}</div>
      )}
    </div>
  );
}

function Slate({ contests, courseId }) {
  // Lift a few rows to show during dead time.
  if (!contests) {
    return <div className="watch-loading">…</div>;
  }
  // Monthly and yearly both resolved to SlateFallback: /contests only
  // ever returned a `daily` section after the Monthly Draw was removed
  // on 2026-11-10, and `yearly` was dropped before that. Rotating
  // through them showed the fallback two slates in three.
  return <SlateDaily contests={contests} courseId={courseId} />;
}

function SlateDaily({ contests, courseId }) {
  const list = contests?.daily?.contests || [];
  const c = (courseId
    ? list.find((x) => String(x.course_id) === String(courseId))
    : list[0]) || list[0];
  if (!c) return <SlateFallback />;
  return (
    <div className="watch-slate">
      <div className="tiny upper muted-on-dark">Today · Closest to the pin</div>
      <h1 className="watch-slate-title">{c.title}</h1>
      <ol className="watch-slate-list">
        {(c.entries || []).slice(0, 5).map((e, i) => (
          <li key={i}>
            <span className="rank">#{i + 1}</span>
            <span className="who">{e.name}</span>
            <span className="metric">{e.value}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function SlateFallback() {
  return (
    <div className="watch-slate">
      <div className="tiny upper muted-on-dark">GolfReelz</div>
      <h1 className="watch-slate-title">Every par-3 shot, tracked and delivered.</h1>
      <p className="muted-on-dark">Hole in one on any par 3 — win $10,000.</p>
    </div>
  );
}
