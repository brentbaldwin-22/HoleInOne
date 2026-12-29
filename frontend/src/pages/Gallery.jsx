import { useEffect, useState, useRef } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api.js";
import { Brand, Icon } from "../components/Brand.jsx";
import ClipPlayer from "../components/ClipPlayer.jsx";
import PickYourShots from "../components/PickYourShots.jsx";

import { liveLink } from "../components/VideoHost.jsx";
function SwingReview({ data, busy, onRun }) {
  if (!data) {
    return (
      <div className="card" style={{ textAlign: "center", padding: 22 }}>
        <h3 style={{ margin: "0 0 4px" }}>How you swung it today</h3>
        <p className="small muted" style={{ margin: "0 0 14px" }}>
          A read on your round from all your par 3s together — what
          repeated, and what to work on.
        </p>
        <button type="button" onClick={() => onRun(false)} disabled={busy}>
          {busy ? "Reading your swings…" : "Analyse my swing"}
        </button>
        {busy && (
          <p className="small muted" style={{ margin: "10px 0 0" }}>
            This takes a moment. It only runs once.
          </p>
        )}
      </div>
    );
  }
  if (!data.ok) {
    return (
      <div className="card" style={{ padding: 22 }}>
        <h3 style={{ margin: "0 0 6px" }}>How you swung it today</h3>
        <p className="small muted" style={{ margin: 0 }}>
          We couldn't read your swing this time{data.error ? ` — ${data.error}` : ""}.
        </p>
        {data.skipped?.length ? (
          <ul className="small muted" style={{ margin: "8px 0 0", paddingLeft: 20 }}>
            {data.skipped.map((s, i) => <li key={i}>{s.why}</li>)}
          </ul>
        ) : null}
      </div>
    );
  }
  const t = data.tempo || {};
  const list = (title, items) =>
    items && items.length ? (
      <div style={{ marginTop: 14 }}>
        <h4 style={{ margin: "0 0 5px" }}>{title}</h4>
        <ul style={{ margin: 0, paddingLeft: 20 }}>
          {items.map((x, i) => <li key={i} style={{ marginBottom: 4 }}>{x}</li>)}
        </ul>
      </div>
    ) : null;
  return (
    <div className="card" style={{ padding: 22 }}>
      <h3 style={{ margin: "0 0 2px" }}>How you swung it today</h3>
      {t.mean ? (
        <p className="small muted" style={{ margin: "0 0 12px" }}>
          Tempo {t.mean}:1 across {t.n} swing{t.n === 1 ? "" : "s"}
          {t.spread > 0 && <> · {t.low}:1 to {t.high}:1</>}
          {" "}· tour average is about 3:1
        </p>
      ) : null}
      {String(data.summary || "").split(/\n\n+/).map((p, i) => (
        <p key={i} style={{ margin: i ? "9px 0 0" : 0 }}>{p}</p>
      ))}
      {list("What's working", data.good)}
      {list("What's costing you", data.costing)}
      {list("What to work on", data.improve)}
      {/* The backend already records why a clip was skipped. Not
          showing it meant an analysis could say "only one swing" with
          no way to find out what happened to the other three. */}
      {data.skipped?.length ? (
        <p className="small muted" style={{ margin: "14px 0 0" }}>
          {data.skipped.length} clip{data.skipped.length === 1 ? "" : "s"}{" "}
          couldn't be read: {data.skipped.map((s) => s.why).join("; ")}.
        </p>
      ) : null}
      {/* Always offered, not only when a clip was skipped: gating it
          on `skipped` meant the button vanished the moment the
          skipped clips started working, which is exactly when you
          want to re-read the round. Also wanted after late clips
          land, or once the analysis itself improves. */}
      <button
        className="ghost small"
        onClick={() => onRun(true)}
        disabled={busy}
        style={{ marginTop: 10 }}
      >
        {busy
          ? "Reading your swings…"
          : data.skipped?.length
            ? "Try those clips again"
            : "Read my swings again"}
      </button>
      <p className="small muted" style={{ margin: "14px 0 0" }}>
        Read from the tee camera behind you. Tempo is measured off the
        video; the rest is what a coach can see from that angle.
        {data.swings_used ? ` ${data.swings_used} swing${data.swings_used === 1 ? "" : "s"} used.` : ""}
      </p>
    </div>
  );
}

export default function Gallery() {
  const { galleryToken } = useParams();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [toast, setToast] = useState(null);
  // How many shots are still going begging on this hole. Kept here so the
  // "Still processing" empty state cannot sit under a grid of clips
  // waiting to be claimed.
  const [unclaimed, setUnclaimed] = useState(null);
  // One analysis for the round. Null until asked for -- it is a paid
  // vision call, so it runs when the golfer wants it, not on load.
  const [swing, setSwing] = useState(null);
  const [swingBusy, setSwingBusy] = useState(false);

  async function loadSwing(force = false) {
    setSwingBusy(true);
    try {
      setSwing(await api.gallerySwingReview(galleryToken, force));
    } catch (e) {
      setSwing({ ok: false, error: e.message });
    } finally {
      setSwingBusy(false);
    }
  }

  async function load() {
    try {
      setData(await api.gallery(galleryToken));
    } catch (e) {
      setError(e.message);
    }
  }

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [galleryToken]);

  async function flag(clipId) {
    const note = window.prompt("What's wrong with this clip?");
    if (!note) return;
    showToast("Sending…");
    try {
      await api.flagClip(galleryToken, clipId, note);
      showToast("Flagged for review. Thanks.");
      load();
    } catch (e) {
      showToast(`Error: ${e.message}`);
    }
  }

  function share(clip) {
    // The traced render, same as the player shows. Sharing the raw
    // segment would send someone the shot without the tracer on it.
    const url = clip.tracer_url || clip.source_url;
    if (navigator.share) {
      navigator.share({ title: "My TeeVision shot", url }).catch(() => {});
    } else {
      navigator.clipboard?.writeText(url);
      showToast("Link copied to clipboard");
    }
  }

  const toastTimer = useRef(null);
  function showToast(msg) {
    setToast(msg);
    if (toastTimer.current) clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(null), 2200);
  }

  if (error) {
    return (
      <div className="wrap">
        <Brand />
        <div className="card"><h2>Gallery not found</h2><p className="small muted">{error}</p></div>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="wrap">
        <Brand />
        <div className="card"><div className="shimmer" style={{ height: 120 }} /></div>
        <div className="card"><div className="shimmer" style={{ height: 120 }} /></div>
      </div>
    );
  }

  const byHole = data.clips.reduce((acc, c) => {
    acc[c.hole_number] ??= [];
    acc[c.hole_number].push(c);
    return acc;
  }, {});
  const holes = Object.keys(byHole).sort((a, b) => Number(a) - Number(b));
  const hasHIO = data.clips.some((c) => c.ball_in_cup);

  return (
    <div className="wrap">
      <Brand />

      <div className="hero" style={{ padding: "28px 24px" }}>
        <span className="eyebrow"><Icon name="flag" size={14} /> {data.course_name}</span>
        <h1 style={{ fontSize: "clamp(1.6rem, 3.2vw, 2.2rem)" }}>
          {data.participant.name}'s par-3s
        </h1>
        <p>{data.clips.length} clip{data.clips.length === 1 ? "" : "s"} · {holes.length} hole{holes.length === 1 ? "" : "s"}{hasHIO && " · possible ace under review"}</p>
      </div>

      {data.livestream_url && (
        <a href={data.livestream_url} target="_blank" rel="noreferrer" onClick={liveLink(data.livestream_url, "Live now")} className="live-banner" style={{ textDecoration: "none" }}>
          <span className="dot" />
          <div>
            <div className="label">Live now</div>
            <div className="small">Watch the course livestream.</div>
          </div>
          <span>Watch →</span>
        </a>
      )}

      <PickYourShots
        galleryToken={galleryToken}
        onAvailable={setUnclaimed}
        onClaimed={(n) => {
          if (n) showToast(`Added ${n} clip${n === 1 ? "" : "s"} to your gallery`);
          load();
        }}
      />

      {holes.length === 0 && unclaimed === 0 && (
        <div className="card center" style={{ padding: 28 }}>
          <div className="muted inline" style={{ margin: "0 auto 8px" }}>
            <Icon name="clock" size={18} /> Still processing
          </div>
          <p className="muted small">We'll email the moment your clips are ready.</p>
        </div>
      )}

      {holes.map((h) => (
        <div key={h} className="gallery-hole">
          <h3>
            <span className="hole-badge">{h}</span>
            Hole {h}
          </h3>
          <div className="clip-grid">
            {byHole[h].map((c) => (
              <figure key={c.id}>
                <ClipPlayer clip={c} overlays={false} />
                <figcaption>
                  {/* What the golfer actually wants to know. Only the
                      green camera measures it, so a tee-only clip has
                      nothing to say here and says nothing rather than
                      filling the space with the camera's name. */}
                  <span className="small muted clip-dist">
                    {c.distance_from_pin_feet != null
                      ? `${c.distance_from_pin_feet} ft from the pin`
                      : ""}
                  </span>
                  <span className="clip-actions">
                    <a
                      className="btn secondary small"
                      href={c.tracer_url || c.source_url}
                      download
                      title="Save"
                      aria-label="Save this clip"
                    >
                      <Icon name="download" size={14} />
                    </a>
                    <button
                      className="secondary small"
                      onClick={() => share(c)}
                      title="Share"
                      aria-label="Share this clip"
                    >
                      <Icon name="share" size={14} />
                    </button>
                    <button
                      className="ghost small"
                      onClick={() => flag(c.id)}
                      title="Report a problem"
                      aria-label="Report a problem with this clip"
                    >
                      <Icon name="flag" size={14} />
                    </button>
                  </span>
                </figcaption>
              </figure>
            ))}
          </div>
        </div>
      ))}

      {holes.length > 0 && (
        <SwingReview data={swing} busy={swingBusy} onRun={loadSwing} />
      )}

      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}
