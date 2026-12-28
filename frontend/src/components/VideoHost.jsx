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

export default function VideoHost() {
  const [v, setV] = useState(null);
  useEffect(() => {
    const on = (e) => setV(e.detail);
    window.addEventListener(EVT, on);
    return () => window.removeEventListener(EVT, on);
  }, []);
  if (!v) return null;
  return <VideoLightbox url={v.url} title={v.title} onClose={() => setV(null)} />;
}
