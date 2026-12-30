import { useEffect, useState, useRef } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api.js";
import { Brand, Icon } from "../components/Brand.jsx";
import ClipPlayer from "../components/ClipPlayer.jsx";
import PickYourShots from "../components/PickYourShots.jsx";

import { liveLink } from "../components/VideoHost.jsx";
export default function Gallery() {
  const { galleryToken } = useParams();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [toast, setToast] = useState(null);
  // How many shots are still going begging on this hole. Kept here so the
  // "Still processing" empty state cannot sit under a grid of clips
  // waiting to be claimed.
  const [unclaimed, setUnclaimed] = useState(null);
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

      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}
