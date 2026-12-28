/*
 * One in-page video viewer for the whole app. Anything that used to open a
 * video in a new tab calls playVideo(url, title) instead; the viewer opens
 * over the current page and the user never leaves it.
 */
import { useEffect, useState } from "react";
import { VideoLightbox } from "./VideoLightbox.jsx";

const EVT = "teevision:play-video";

export function playVideo(url, title) {
  if (url) window.dispatchEvent(new CustomEvent(EVT, { detail: { url, title } }));
}

/** onClick for an <a href={video}> : plays in the viewer, no navigation. */
export function playLink(url, title) {
  return (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey) { e.preventDefault(); }
    e.preventDefault();
    e.stopPropagation();
    playVideo(url, title);
  };
}

const IMG_EXT = /\.(png|jpe?g|webp|gif|bmp|avif)(\?|#|$)/i;

/** The embeddable form of a livestream address, or null when we cannot
 *  be sure it will frame (then the link keeps behaving as a normal link). */
export function embedUrl(raw) {
  let u;
  try { u = new URL(raw); } catch { return null; }
  const h = u.hostname.replace(/^www\.|^m\./, "");
  const yt = (id) => id && /^[\w-]{6,}$/.test(id)
    ? `https://www.youtube.com/embed/${id}?autoplay=1` : null;
  if (h === "youtube.com") {
    if (u.pathname === "/watch") return yt(u.searchParams.get("v"));
    const m = u.pathname.match(/^\/(live|embed|shorts)\/([\w-]+)/);
    if (m) return yt(m[2]);
    const c = u.pathname.match(/^\/channel\/([\w-]+)\/live/);
    if (c) return `https://www.youtube.com/embed/live_stream?channel=${c[1]}&autoplay=1`;
    return null;
  }
  if (h === "youtu.be") return yt(u.pathname.slice(1));
  if (h === "vimeo.com") {
    const m = u.pathname.match(/^\/(?:event\/)?(\d+)/);
    return m ? `https://player.vimeo.com/video/${m[1]}?autoplay=1` : null;
  }
  if (h === "twitch.tv") {
    const m = u.pathname.match(/^\/(\w+)\/?$/);
    return m ? `https://player.twitch.tv/?channel=${m[1]}&parent=${window.location.hostname}&autoplay=true` : null;
  }
  if (/\.(mp4|webm|mov)(\?|#|$)/i.test(raw)) return raw;
  return null;
}

/** onClick for a livestream link: plays in the viewer when embeddable. */
export function liveLink(raw, title) {
  return (e) => {
    const emb = embedUrl(raw);
    if (!emb) return;                      // not embeddable: normal link
    e.preventDefault();
    e.stopPropagation();
    window.dispatchEvent(new CustomEvent(EVT, { detail: { url: emb, title, embed: !/\.(mp4|webm|mov)(\?|#|$)/i.test(emb) } }));
  };
}

export default function VideoHost() {
  const [v, setV] = useState(null);
  const [img, setImg] = useState(null);

  // Any link that would open a picture in a new tab opens it here instead.
  // Caught once, at the document, so no page needs to opt in.
  useEffect(() => {
    const on = (e) => {
      if (e.defaultPrevented || e.button !== 0) return;
      const a = e.target.closest && e.target.closest("a[target=_blank]");
      if (!a || !a.href) return;
      const pic = a.querySelector("img");
      if (!pic && !IMG_EXT.test(a.href)) return;
      e.preventDefault();
      setImg({ url: a.href, alt: (pic && pic.alt) || a.textContent.trim() });
    };
    document.addEventListener("click", on);
    return () => document.removeEventListener("click", on);
  }, []);
  useEffect(() => {
    if (!img) return undefined;
    const k = (e) => { if (e.key === "Escape") setImg(null); };
    document.addEventListener("keydown", k);
    return () => document.removeEventListener("keydown", k);
  }, [img]);
  useEffect(() => {
    const on = (e) => setV(e.detail);
    window.addEventListener(EVT, on);
    return () => window.removeEventListener(EVT, on);
  }, []);
  return (
    <>
      {v && !v.embed && <VideoLightbox url={v.url} title={v.title} onClose={() => setV(null)} />}
      {v && v.embed && (
        <div role="dialog" aria-modal="true" aria-label={v.title || "Livestream"}
             onClick={() => setV(null)}
             style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.88)",
                      display: "flex", alignItems: "center", justifyContent: "center",
                      zIndex: 1000, padding: 24, cursor: "zoom-out" }}>
          <div onClick={(e) => e.stopPropagation()}
               style={{ width: "min(1100px, 100%)", display: "flex",
                        flexDirection: "column", gap: 8, cursor: "default" }}>
            <div style={{ display: "flex", justifyContent: "space-between",
                          alignItems: "center", color: "#fff" }}>
              <span style={{ fontWeight: 600 }}>{v.title}</span>
              <button type="button" className="ghost small"
                      onClick={() => setV(null)}>Close ✕</button>
            </div>
            <iframe src={v.url} title={v.title || "Livestream"}
                    allow="autoplay; fullscreen; picture-in-picture"
                    allowFullScreen
                    style={{ width: "100%", aspectRatio: "16 / 9", border: 0,
                             background: "#000", borderRadius: 4 }} />
          </div>
        </div>
      )}
      {img && (
        <div role="dialog" aria-modal="true" aria-label={img.alt || "Image viewer"}
             onClick={() => setImg(null)}
             style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.88)",
                      display: "flex", alignItems: "center", justifyContent: "center",
                      zIndex: 1000, padding: 24, cursor: "zoom-out" }}>
          <div onClick={(e) => e.stopPropagation()}
               style={{ maxWidth: "100%", maxHeight: "100%", display: "flex",
                        flexDirection: "column", gap: 8, cursor: "default" }}>
            <div style={{ display: "flex", justifyContent: "space-between",
                          alignItems: "center", gap: 12, color: "#fff" }}>
              <span style={{ fontWeight: 600 }}>{img.alt}</span>
              <button type="button" className="ghost small"
                      onClick={() => setImg(null)}>Close ✕</button>
            </div>
            <img src={img.url} alt={img.alt}
                 style={{ maxWidth: "100%", maxHeight: "calc(100vh - 110px)",
                          objectFit: "contain", background: "#111", borderRadius: 4 }} />
          </div>
        </div>
      )}
    </>
  );
}
