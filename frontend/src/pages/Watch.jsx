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
  // ── FILLING THE SCREEN ON A PHONE: TWO THINGS, LAYERED ───────────
  //
  // iPHONE SAFARI HAS NO ELEMENT FULLSCREEN. `requestFullscreen` is
  // not on an element there and `webkitRequestFullscreen` is iPad-only,
  // so the expand button called a method that wasn't there and nothing
  // happened at all -- the same press that works on a laptop.
  //
  // THE ONE TRUE FULLSCREEN AN iPHONE HAS is
  // `video.webkitEnterFullscreen()`: iOS's own player, edge to edge,
  // the status bar and Safari's bars gone, and it follows the phone
  // when it is turned sideways. It is what every other video site on
  // iOS uses and it is what this page should do.
  //
  // ITS ONE FLAW, and the reason it is not used alone: iOS leaves that
  // player when the element's `src` changes. A single long video never
  // notices. A CHANNEL IS A LOOP, so at the end of every clip the next
  // one would drop the viewer back to the page.
  //
  // SO BOTH, ONE UNDER THE OTHER. The frame fills the viewport (fixed
  // to all four corners, black, over the page chrome) AND the video
  // asks for iOS's player on top of it. While the player is up the
  // viewer gets the whole display. When a clip change closes it, what
  // is underneath is already full-bleed rather than a band on a page,
  // and the next clip asks for the player again as soon as it has
  // loaded. Done on iOS's player, or the button, ends both.
  const [filled, setFilled] = useState(false);
  // WANTED, NOT IN IT. iOS can refuse -- `webkitEnterFullscreen` wants
  // a loaded video and generally a user gesture -- so this records the
  // viewer's intent and the re-entry below keeps trying to honour it.
  const wantNativeRef = useRef(false);
  // WHOSE EXIT WAS IT. iOS fires one `webkitendfullscreen` whether the
  // viewer pressed Done or the loop swapped the clip underneath, and
  // the two mean opposite things: one is "I'm finished", the other is
  // "keep going". Without telling them apart, either every clip change
  // drops the viewer out of full screen for good, or Done cannot get
  // them out at all.
  const advancingRef = useRef(false);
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

  // ASKED OF THE ELEMENT, NOT OF THE BROWSER'S NAME. Whether a device
  // can put a div on the whole screen, or a video on it, are questions
  // the element answers; guessing from the user agent gets iPads and
  // desktop Safari wrong in opposite directions.
  function canFullscreenFrame(el) {
    return typeof (el?.requestFullscreen || el?.webkitRequestFullscreen)
           === "function";
  }
  function canFullscreenVideo(v) {
    // `webkitSupportsFullscreen` is false until the video has loaded
    // enough to know, so the method's presence is the real question
    // and readiness is handled by the caller.
    return typeof v?.webkitEnterFullscreen === "function";
  }

  function enterNative() {
    const v = videoRef.current;
    if (!canFullscreenVideo(v)) return false;
    // ── ALREADY IN IT: DO NOT ASK AGAIN ─────────────────────────────
    //
    // Whether iOS keeps its player across a `src` change varies by
    // version, and the loop has to work either way: ask when it has
    // closed, say nothing when it has not. Asking again while the
    // player is still up re-presents it -- the pause button, the
    // volume slider and the scrubber all come back over a clip that
    // was already playing, once per swing, which is exactly the
    // interruption a channel is supposed to not have.
    //
    // `webkitDisplayingFullscreen` is iOS's own answer to "is my
    // player up", which is the only reliable way to tell: the page
    // cannot see the player otherwise, and guessing from whether a
    // clip changed gets the other iOS version wrong.
    if (v.webkitDisplayingFullscreen) return true;
    // BEFORE METADATA IT THROWS. The caller has already filled the
    // screen, and `onLoadedMetadata` asks again a moment later.
    if (v.readyState < 1) return false;
    try { v.webkitEnterFullscreen(); return true; } catch { return false; }
  }

  function toggleFullscreen() {
    const el = frameRef.current;
    if (!el) return;
    if (filled) { leaveFullscreen(); return; }
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      (document.exitFullscreen || document.webkitExitFullscreen)?.call(
        document,
      );
      return;
    }
    if (canFullscreenFrame(el)) {
      try {
        const r = (el.requestFullscreen || el.webkitRequestFullscreen).call(el);
        // A BROWSER MAY STILL SAY NO -- in a cross-origin iframe, or
        // without a gesture it recognises. The promise rejecting is the
        // only notice of that, and without this the button would once
        // again do nothing visible.
        if (r && typeof r.catch === "function") r.catch(() => setFilled(true));
        return;
      } catch {
        /* older implementations throw instead; fall through */
      }
    }
    // THE PHONE PATH: fill the page, then ask iOS for its player on
    // top. The fill is not conditional on the player being granted --
    // it is what the viewer is left with if iOS says no, and what
    // they drop back to between clips.
    setFilled(true);
    wantNativeRef.current = true;
    enterNative();
  }

  function leaveFullscreen() {
    wantNativeRef.current = false;
    setFilled(false);
    const v = videoRef.current;
    try { v?.webkitExitFullscreen?.(); } catch { /* not in it */ }
  }

  // ── iOS CLOSED ITS PLAYER: WHICH OF THE TWO REASONS WAS IT ────────
  //
  // `advancingRef` is set by the clip that just ended, so an exit that
  // arrives with it set is the loop moving on and the viewer stays
  // full-bleed; anything else is Done, and ends the whole thing.
  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    const onEnd = () => {
      if (advancingRef.current) return;      // a clip change; keep going
      wantNativeRef.current = false;
      setFilled(false);
    };
    v.addEventListener("webkitendfullscreen", onEnd);
    return () => v.removeEventListener("webkitendfullscreen", onEnd);
  }, [item?.kind]);

  // THE NEXT CLIP ASKS AGAIN, once it has loaded enough for iOS to
  // accept. Without this the loop would come back to the page after
  // the first clip and stay there.
  function onLoadedMetadata() {
    advancingRef.current = false;
    if (wantNativeRef.current) enterNative();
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
    const onKey = (e) => { if (e.key === "Escape") leaveFullscreen(); };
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
  function onVideoEnded() {
    // BEFORE THE SRC CHANGES, because iOS closes its player the moment
    // it does and the listener above has to know why.
    advancingRef.current = true;
    next();
  }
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
              onLoadedMetadata={onLoadedMetadata}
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
