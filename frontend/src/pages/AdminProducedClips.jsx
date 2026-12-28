/**
 * Produced clips — finished output of the production pipeline.
 *
 * Filters /admin/clips to clips that have actually been produced
 * (tracer URL is rendered OR the source is a dual-cam composite).
 * Raw, mid-pipeline, and un-processed clips stay on the legacy
 * /admin/clips iteration page (still reachable by URL).
 */
import { useCallback, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import { Brand } from "../components/Brand.jsx";
import { useInfiniteList } from "../hooks/useInfiniteList.js";
import { fmtDateTime } from "../time.js";
import AdminNav from "../components/AdminNav.jsx";

import { playLink, playVideo } from "../components/VideoHost.jsx";
const ADMIN_PW_STORAGE = "golfreelz.adminPassword";
const LEGACY_ADMIN_PW_STORAGE = "parone.adminPassword";

function isProduced(c) {
  if (!c) return false;
  if (c.tracer_url) return true;
  if ((c.source_url || "").includes("_composite")) return true;
  return false;
}

const swingStyle = {
  fontSize: "0.82rem",
  lineHeight: 1.45,
  marginTop: "0.55rem",
  padding: "0.6rem 0.7rem",
  borderRadius: 6,
  border: "1px solid var(--line, rgba(128,128,128,0.3))",
  background: "rgba(128,128,128,0.06)",
};

const diagStyle = {
  fontSize: "0.72rem",
  opacity: 0.75,
  marginTop: "0.35rem",
  fontFamily: "ui-monospace, SFMono-Regular, monospace",
};

function SwingPanel({ data }) {
  if (!data) return null;
  if (!data.ok) {
    return (
      <div style={swingStyle}>
        <b>No analysis.</b> {data.error || "unknown error"}
      </div>
    );
  }
  const { tempo } = data;
  const list = (title, items) =>
    items && items.length ? (
      <div style={{ marginTop: 10 }}>
        <div style={{ fontWeight: 600, marginBottom: 3 }}>{title}</div>
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          {items.map((t, i) => <li key={i} style={{ marginBottom: 2 }}>{t}</li>)}
        </ul>
      </div>
    ) : null;
  return (
    <div style={swingStyle}>
      {tempo && tempo.ratio ? (
        <div className="tiny muted" style={{ marginBottom: 8 }}>
          backswing <code>{tempo.backswing_sec}s</code> · downswing{" "}
          <code>{tempo.downswing_sec}s</code> · tempo{" "}
          <code>{tempo.ratio}:1</code>
        </div>
      ) : null}
      {String(data.summary || "").split(/\n\n+/).map((p, i) => (
        <p key={i} style={{ margin: i ? "7px 0 0" : 0 }}>{p}</p>
      ))}
      {list("What's working", data.good)}
      {list("What's costing you", data.costing)}
      {list("What to work on", data.improve)}
    </div>
  );
}

export default function AdminProducedClips() {
  const adminPassword =
    localStorage.getItem(ADMIN_PW_STORAGE) ||
    localStorage.getItem(LEGACY_ADMIN_PW_STORAGE) ||
    "";

  // The "produced" filter runs client-side after fetch — the backend
  // /clips endpoint includes mid-pipeline rows too. That means a given
  // page of 25 raw clips might yield anywhere from 0–25 "produced"
  // ones, so the list density is a bit variable. Good enough; switching
  // to a server-side filter would mean a new endpoint.
  const fetchClips = useCallback(
    async (limit, offset) => {
      const list = await api.listAllClips(adminPassword, limit, offset);
      return (list || []).filter(isProduced);
    },
    [adminPassword],
  );
  const {
    items: clips,
    setItems: setClips,
    sentinelRef,
    hasMore,
    loadingMore,
    error: listError,
  } = useInfiniteList(fetchClips, { pageSize: 25, deps: [adminPassword] });
  const [actionError, setActionError] = useState(null);
  const error = actionError || listError;
  const setError = setActionError;
  const [busyId, setBusyId] = useState(null);
  // What the last 9:16 re-render actually did, per clip. A wrong
  // framing looks the same whether the pan never ran, the cut was
  // never found, or the flag was never located — this says which.
  const [vertInfo, setVertInfo] = useState(null);
  // Swing analysis per clip: { [clipId]: result }. Kept here rather
  // than on the row so an open panel survives the list re-rendering
  // around it.
  const [swing, setSwing] = useState({});
  const [swingBusy, setSwingBusy] = useState(null);

  async function openSwing(clip) {
    if (swing[clip.id]) {                 // open -> close, no refetch
      setSwing((m) => ({ ...m, [clip.id]: null }));
      return;
    }
    setSwingBusy(clip.id);
    try {
      const out = await api.clipSwingReview(adminPassword, clip.id);
      setSwing((m) => ({ ...m, [clip.id]: out }));
    } catch (e) {
      setSwing((m) => ({ ...m, [clip.id]: { ok: false, error: e.message } }));
    } finally {
      setSwingBusy(null);
    }
  }

  async function toggleBroadcast(clip) {
    setBusyId(clip.id);
    try {
      const next = !clip.is_highlight;
      await api.setClipBroadcast(adminPassword, clip.id, next);
      setClips((cs) => (cs || []).map(
        (c) => (c.id === clip.id ? { ...c, is_highlight: next } : c)
      ));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusyId(null);
    }
  }

  async function openVertical(clip, ev) {
    // Open the 9:16 variant, generating it first if this clip predates
    // the feature. Alt/Option-click forces a re-render (picks up crop
    // style changes). Generation is one ffmpeg pass (~clip length).
    const force = !!(ev && ev.altKey);
    if (clip.vertical_url && !force) {
      playVideo(clip.vertical_url, "Vertical clip");
      return;
    }
    setBusyId(clip.id);
    try {
      const out = await api.makeClipVertical(adminPassword, clip.id, force);
      setVertInfo(out);
      // Only overwrite the url when one came back. Writing undefined
      // from a response that did not carry one blanked vertical_url
      // in local state, which hid the ⟳ button until a reload.
      if (out.vertical_url) {
        setClips((cs) => (cs || []).map(
          (c) => (c.id === clip.id
            ? { ...c, vertical_url: out.vertical_url } : c)
        ));
      }
      if (out.vertical_url) playVideo(out.vertical_url, "Vertical clip");
    } catch (e) {
      setError(e.message);
    } finally {
      setBusyId(null);
    }
  }

  async function deleteClip(clip) {
    const label = `#${clip.id}${
      clip.hole_number != null ? ` (hole ${clip.hole_number})` : ""
    }`;
    if (!window.confirm(
      `Delete produced clip ${label}? The video and its files are ` +
      `removed${clip.is_highlight ? " and it comes off Broadcast" : ""}. ` +
      `The raw upload stays on Production, so Re-Produce can recreate it.`
    )) {
      return;
    }
    setBusyId(clip.id);
    try {
      await api.deleteClip(adminPassword, clip.id);
      setClips((cs) => (cs || []).filter((c) => c.id !== clip.id));
    } catch (e) {
      setError(e.message);
    } finally {
      setBusyId(null);
    }
  }

  if (!adminPassword) {
    return (
      <div className="wrap">
        <Brand subtitle="Operator Console" />
        <div className="card center">
          <h2>Admin password required</h2>
          <Link to="/admin"><button style={{ marginTop: 10 }}>Sign in</button></Link>
        </div>
      </div>
    );
  }

  return (
    <div className="wrap wide">
      <Brand subtitle="Operator Console" />
      <AdminNav />

      <div className="card">
        <h3 style={{ marginBottom: 4 }}>Produced clips</h3>
        <p className="small muted" style={{ marginBottom: 0 }}>
          Every clip that's finished the production pipeline — tracer
          rendered or dual-cam composite cut. Newest first. The full
          raw catalog (including in-progress clips) lives on{" "}
          <Link to="/admin/clips">/admin/clips</Link>.
        </p>
      </div>

      {error && <div className="card err-text small">{error}</div>}

      {clips === null && (
        <div className="card"><div className="shimmer" style={{ height: 200 }} /></div>
      )}

      {clips?.length === 0 && (
        <div className="card muted center" style={{ padding: 40 }}>
          No produced clips yet. Once a round finishes processing on{" "}
          <Link to="/admin/production">Production</Link>, finished clips show up here.
        </div>
      )}

      <div
        className="grid"
        style={{
          gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))",
          gap: 12,
        }}
      >
        {clips?.map((c) => {
          const playUrl = c.tracer_url || c.source_url;
          const isAce = !!c.ball_in_cup;
          return (
            <div key={c.id} className="card" style={{ margin: 0 }}>
              <div
                className="row"
                style={{
                  gap: 6, alignItems: "baseline", flexWrap: "wrap",
                  marginBottom: 6,
                }}
              >
                <b>#{c.id}</b>
                <span className="small muted">
                  {c.course_name || `course ${c.course_id}`} · hole {c.hole_number}
                </span>
                <div style={{ flex: 1 }} />
                {isAce && <span className="pill ok small">ace</span>}
                {c.participant_name ? (
                  <span className="pill ok small">{c.participant_name}</span>
                ) : (
                  <span className="pill warn small">unassigned</span>
                )}
              </div>
              <video
                src={playUrl}
                poster={c.thumbnail_url || undefined}
                controls
                style={{ width: "100%", borderRadius: 6, background: "#000" }}
              />
              <div className="tiny muted" style={{ marginTop: 6 }}>
                {fmtDateTime(c.captured_at)}
                {c.fps != null && <> · <code>{c.fps}</code> fps</>}
              </div>
              <div className="row" style={{ gap: 6, marginTop: 8 }}>
                <button
                  type="button"
                  className={c.is_highlight ? "" : "ghost"}
                  style={{ flex: 1 }}
                  onClick={() => toggleBroadcast(c)}
                  disabled={busyId === c.id}
                  title={c.is_highlight
                    ? "Remove from the Broadcast channel"
                    : "Send this clip to the Broadcast channel"}
                >
                  {busyId === c.id
                    ? "…"
                    : c.is_highlight ? "On Broadcast" : "Broadcast"}
                </button>
                <button
                  type="button"
                  className="ghost"
                  style={{ width: "auto" }}
                  onClick={() => openSwing(c)}
                  disabled={swingBusy === c.id}
                  title="Read this golfer's swing — tempo measured off the video, then a written analysis. Generated once, then stored."
                >
                  {swingBusy === c.id
                    ? "…"
                    : swing[c.id] ? "Hide swing" : "Swing analysis"}
                </button>
                <button
                  type="button"
                  className="ghost"
                  style={{ width: "auto" }}
                  onClick={(e) => openVertical(c, e)}
                  disabled={busyId === c.id}
                  title={c.vertical_url
                    ? "Open the full-screen 9:16 vertical (social / phone). Alt/Option-click to re-render."
                    : "Generate a full-screen 9:16 vertical of this clip (cropped to the action) for social / phone"}
                >
                  {busyId === c.id ? "…" : c.vertical_url ? "📱" : "📱＋"}
                </button>
                {c.vertical_url ? (
                  <button
                    type="button"
                    className="ghost"
                    style={{ width: "auto" }}
                    onClick={() => openVertical(c, { altKey: true })}
                    disabled={busyId === c.id}
                    title="Re-render the 9:16 vertical with the current code and open it. Same as Alt/Option-clicking 📱, but without the modifier — Safari gives Option-click its own meaning, so a plain button removes the doubt about whether the force registered."
                  >
                    {busyId === c.id ? "…" : "⟳"}
                  </button>
                ) : null}
                <button
                  type="button"
                  className="ghost"
                  style={{ width: "auto", color: "var(--danger)" }}
                  onClick={() => deleteClip(c)}
                  disabled={busyId === c.id}
                  title="Delete this produced clip and its files. The raw upload stays on Production; Re-Produce can recreate it."
                >
                  🗑
                </button>
              </div>
              {swing[c.id] ? <SwingPanel data={swing[c.id]} /> : null}
              {(() => {
                // THE FOUR ANCHORS, ON EVERY CARD. This used to render
                // only for whichever clip was rendered last, so the
                // numbers vanished on reload and two clips could never
                // be compared. The live response wins for the clip just
                // rendered (it is fresher than the row); every other
                // card reads what its last render stored.
                const live =
                  vertInfo && vertInfo.clip_id === c.id ? vertInfo : null;
                const d = c.vertical_diag || null;
                if (!live && !d) {
                  return (
                    <div style={diagStyle} title="No 9:16 render yet — press ⟳ to build one.">
                      9:16 not rendered
                    </div>
                  );
                }
                const pick = (a, b) => (live ? a : b);
                const mode = pick(live && live.mode, d && d.mode);
                const tracer = pick(live && live.tracer_x, d && d.tracer);
                const tracerWhy = pick(live && live.tracer_why, d && d.tracer_why);
                // The tracer's own confidence, and the two anchors it
                // outranks. A tracer that reads steadily (spread ~0,
                // n 5) but sits far from BOTH launch and golfer is a
                // confident read of the wrong object, which is not
                // visible from the number alone.
                const spread = pick(live && live.tracer_spread, d && d.tracer_spread);
                const tn = pick(live && live.tracer_n, d && d.tracer_n);
                // How high the stroke's foot sat. We are looking for
                // the blue line leaving the GROUND, so on a tee view
                // this belongs around 0.65-0.75. Reported high, the
                // thing measured never touched the ground and its x is
                // not a launch point however steady it reads.
                const footY = pick(live && live.tracer_y, d && d.tracer_y);
                const launch = pick(live && live.launch_x, d && d.launch);
                const golfer = pick(live && live.golfer_x, d && d.golfer);
                const cut = pick(live && live.cut, d && d.cut);
                const cutSrc = pick(live && live.cut_src, d && d.cut_src);
                // Where the green half OPENS, and how many waypoints
                // it got. Just the first point after the cut: the
                // comet's far end was shown here for a while and read
                // as a second position to judge, when the one number
                // that matters is whether the crop arrives on the
                // tracer. pts 0 means the green half got no waypoints
                // at all and the crop simply held the tee.
                const gWhy = pick(live && live.green_ball_why, d && d.gball_why);
                const gOpen = pick(live && live.green_open, d && d.green_open);
                const gPts = pick(live && live.green_pts, d && d.green_pts);
                const pin = pick(live && live.pin_x, d && d.pin);
                const pinSrc = pick(live && live.pin_src, d && d.pin_src);
                const swing = pick(live && live.swing_match, d && d.swing_match);
                const clean = pick(live && live.clean_src, d && d.clean_src);
                const srcKind = pick(live && live.src_kind, d && d.src_kind);
                const dist = pick(live && live.dist_plate, d && d.dist_plate);
                const dur = pick(live && live.dur, d && d.dur);
                const durSrc = pick(live && live.dur_src, d && d.dur_src);
                // Same length as the landscape, or say so. A 9:16 that
                // is 2.5s short looks perfectly fine on its own and is
                // only wrong next to the clip it came from, so the
                // comparison has to be on the card rather than in
                // somebody's memory. A frame of slack at 30fps is not a
                // mismatch.
                const durStr =
                  dur == null
                    ? null
                    : durSrc != null && Math.abs(dur - durSrc) > 0.05
                      ? `${dur}s \u2260 ${durSrc}s`
                      : `${dur}s`;
                const num = (v, why) =>
                  v != null ? String(v) : why ? String(why) : "none";
                const cutStr =
                  cut == null
                    ? "none"
                    : cutSrc
                      ? cut + "s(" + cutSrc + ")"
                      : cut + "s";
                return (
                  <div
                    style={diagStyle}
                    title="What the 9:16 render read off this clip's own frames. tracer = where the stroke starts (fraction of frame width); (n5 ±0.004) is how many frames agreed and how far apart they were, so a small spread means a steady read — of the right object or the wrong one. foot y = how high up the frame the stroke's foot sat: we are looking for the line LEAVING THE GROUND, so on a tee view this should be about 0.65-0.75, and a high value means the thing measured never touched the ground. launch = the same point from the ball track, golfer = from pose; the tracer outranks both, so a tracer far from BOTH is the one to distrust. cut = the tee->green scene change. open@cut is where the green half opens -- the first waypoint after the cut, read off the path the crop was actually given -- and how many waypoints it got. It should sit on the tracer; if it does not, the green half is following something that is not the comet. The crop then rides the drawn chain down, holds where it ends, and pans to the flag. 0pt means the green half was skipped whole and the crop just held the tee, and a word in place of the number is the reason the green tracer was not found. pin = the flagstick, and (swing) (hole) or (calib) says whether that came from your click on this swing, the hole's carried-forward flag, or the camera calibration from the day the rig was fitted -- the last two are historical and pins move daily. Any of them reading 'none' means that anchor was not found, and the pan falls back."
                  >
                    {`9:16 ${mode || "—"}`}
                    {srcKind === "stamped"
                      ? " · STAMPED SRC"
                      : srcKind === "delogo"
                        ? " · logo removed"
                        : clean === false
                          ? " · STAMPED SRC"
                          : ""}
                    {swing ? ` · swing ${swing}` : ""}
                    {` · tracer ${num(tracer, tracerWhy)}`}
                    {tracer != null && (spread != null || tn != null)
                      ? `(${tn != null ? `n${tn}` : ""}${
                          tn != null && spread != null ? " " : ""
                        }${spread != null ? `\u00b1${spread}` : ""})`
                      : ""}
                    {footY != null ? ` · foot y ${footY}` : ""}
                    {launch != null ? ` · launch ${launch}` : ""}
                    {golfer != null ? ` · golfer ${golfer}` : ""}
                    {` · cut ${cutStr}`}
                    {gPts != null
                      ? ` · open@cut ${
                          gOpen == null ? gWhy || "none" : gOpen
                        }(${gPts}pt)`
                      : ""}
                    {` · pin ${num(pin)}${pin != null && pinSrc ? `(${pinSrc})` : ""}`}
                    {dist ? ` · dist ${dist}` : ""}
                    {durStr ? ` · dur ${durStr}` : ""}
                  </div>
                );
              })()}
            </div>
          );
        })}
      </div>

      {clips && clips.length > 0 && (
        <div
          ref={sentinelRef}
          className="muted center small"
          style={{ padding: 20 }}
        >
          {loadingMore
            ? "Loading more…"
            : hasMore
              ? "Scroll for more"
              : "End of produced clips"}
        </div>
      )}
    </div>
  );
}
