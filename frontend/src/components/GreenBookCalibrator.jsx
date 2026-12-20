/**
 * CALIBRATE A GREEN CAMERA AGAINST A YARDAGE BOOK.
 *
 * WHY THIS IS EXACT AND NOT A TRICK. A putting surface is a plane. The
 * book is an orthographic view of that plane with a printed scale; the
 * camera is an oblique view of the same plane. Two views of one plane
 * are related by a homography, so clicking the same feature in both
 * pictures is a correspondence in the strict sense -- the same thing
 * the old flow asked for, with the yardages read off a drawing instead
 * of remembered or paced.
 *
 * WHAT IT REPLACES. "Click a point, then type where it is in feet."
 * Typing is where the error came from: a mis-read yardage is invisible
 * afterwards, and on a four-point fit it is invisible for ever, since
 * the residual is zero whatever the numbers were. Clicking the book
 * puts the number and the picture in the same gesture.
 *
 * THE BOOK IS A RULER, NOT A RECORD. It is read in the browser and
 * never uploaded: only the derived feet are saved, by the same
 * endpoint the typed flow uses. Nothing here can disagree with that
 * flow about what a calibration is, because it does not have its own.
 *
 * WHAT IT CANNOT DO. It does not find the correspondences itself.
 * Matching a smooth green across a sixty-degree change of viewpoint is
 * fragile, and when it fails it fails the way a bad fit fails --
 * confidently. A person deciding which bunker lip is which is slower
 * and right.
 */
import { useRef, useState } from "react";
import { api } from "../api.js";

// Where a click landed, in the NATIVE pixels of the image it landed
// on. The homography is fitted in the camera's own coordinate space,
// so a browser-scaled click would bake the display scale into the
// matrix -- the same reason the typed flow does this.
function nativeXY(e) {
  const img = e.currentTarget;
  const r = img.getBoundingClientRect();
  return {
    x: ((e.clientX - r.left) / r.width) * img.naturalWidth,
    y: ((e.clientY - r.top) / r.height) * img.naturalHeight,
  };
}

const Dot = ({ at, img, colour, label }) => (
  <span style={{
    position: "absolute",
    left: `${(at.x / (img?.naturalWidth || 1)) * 100}%`,
    top: `${(at.y / (img?.naturalHeight || 1)) * 100}%`,
    transform: "translate(-50%,-50%)",
    minWidth: 18, height: 18, padding: "0 4px", borderRadius: 9,
    background: colour, color: "#fff", fontSize: 11, fontWeight: 700,
    display: "flex", alignItems: "center", justifyContent: "center",
    border: "2px solid #fff", pointerEvents: "none", whiteSpace: "nowrap",
  }}>{label}</span>
);

export default function GreenBookCalibrator({
  adminPassword, cam, frameSrc, onClose, onSaved,
}) {
  const [bookUrl, setBookUrl] = useState(null);
  // THE SCALE, AS TWO CLICKS AND ONE NUMBER. Asking for feet-per-pixel
  // would be asking the operator to do arithmetic on a drawing; asking
  // which two marks they are pointing at, and how far apart those are,
  // is reading a label off the page.
  const [axis, setAxis] = useState([]);        // up to 2 book points
  const [axisFeet, setAxisFeet] = useState("");
  const [pairs, setPairs] = useState([]);      // {book:{x,y}, frame:{x,y}}
  const [pending, setPending] = useState(null); // a book click awaiting its frame click
  const [pinPair, setPinPair] = useState(null); // index of the pair that is the pin
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [result, setResult] = useState(null);
  const bookRef = useRef(null);
  const frameRef = useRef(null);

  const feet = parseFloat(axisFeet);
  const scaleReady = axis.length === 2 && Number.isFinite(feet) && feet > 0;

  // ── BOOK PIXELS TO FEET ──────────────────────────────────────────
  //
  // The two axis clicks are the front of the green and the back of it,
  // so they give the origin, the direction of +Y, and the scale all at
  // once. +X is that direction turned ninety degrees, which makes the
  // frame right-handed and, more to the point, means nothing here has
  // to assume which way up the book was photographed.
  function toFeet(p) {
    const [a, b] = axis;
    const ux = b.x - a.x, uy = b.y - a.y;
    const len = Math.hypot(ux, uy);
    if (!len) return null;
    const k = feet / len;                 // feet per book pixel
    const nx = ux / len, ny = uy / len;   // +Y
    const dx = p.x - a.x, dy = p.y - a.y;
    // +X IS TO THE RIGHT AS THE BOOK IS BEING LOOKED AT, which is the
    // one of the two perpendiculars that matches how anybody reads a
    // yardage page. The other sign is a MIRROR, and a mirror preserves
    // distances -- so it would have measured correctly and recorded
    // every point, the pin included, flipped across the green. Wrong
    // in a way no distance could reveal.
    return {
      X: +(((dy * nx) - (dx * ny)) * k).toFixed(1),
      Y: +(((dx * nx) + (dy * ny)) * k).toFixed(1),
    };
  }

  function onBookClick(e) {
    const p = nativeXY(e);
    if (axis.length < 2) { setAxis((a) => [...a, p]); return; }
    setPending(p);
  }

  function onFrameClick(e) {
    if (!pending) return;                 // the book is always clicked first
    setPairs((ps) => [...ps, { book: pending, frame: nativeXY(e) }]);
    setPending(null);
  }

  async function save() {
    setErr(null);
    setBusy(true);
    try {
      const world = pairs.map((p) => {
        const w = toFeet(p.book);
        return [w.X, w.Y];
      });
      const image = pairs.map((p) => [Math.round(p.frame.x),
                                      Math.round(p.frame.y)]);
      const pin = pinPair != null
        ? { image: image[pinPair], world: world[pinPair] }
        : null;
      const r = await api.calibrateGreenCamera(adminPassword, cam.id, {
        imagePoints: image, worldPoints: world, pin,
      });
      setResult(r);
      onSaved?.(r);
    } catch (e) {
      setErr(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  const step = !bookUrl ? "book"
    : axis.length < 2 ? "axis"
      : !scaleReady ? "feet"
        : pending ? "frame" : "pairs";

  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.6)",
      display: "flex", alignItems: "flex-start", justifyContent: "center",
      padding: 20, overflow: "auto", zIndex: 90,
    }}>
      <div className="card" style={{ maxWidth: 1400, width: "100%" }}>
        <div className="row" style={{ alignItems: "baseline", gap: 10 }}>
          <b>⟐ Calibrate from the yardage book — green camera #{cam.id}</b>
          <button className="small ghost" style={{ marginLeft: "auto" }}
                  onClick={onClose}>Close</button>
        </div>

        <p className="small muted" style={{ marginTop: 6 }}>
          {step === "book" && "Load a screenshot of the green's page. It is "
            + "read here and never uploaded — only the feet it gives are saved."}
          {step === "axis" && "On the book, click the FRONT of the green, then "
            + "the BACK. Those two set the origin, the direction and the scale."}
          {step === "feet" && "How far apart are those two clicks, in feet? "
            + "Read it off the book's own depth marks."}
          {step === "pairs" && "Click a feature on the BOOK, then the same "
            + "feature on the CAMERA frame. Five or more, spread to the edges."}
          {step === "frame" && "Now click that same feature on the camera "
            + "frame on the right."}
        </p>

        {!bookUrl && (
          <input type="file" accept="image/*" className="small"
                 onChange={(e) => {
                   const f = e.target.files?.[0];
                   if (f) setBookUrl(URL.createObjectURL(f));
                 }} />
        )}

        {bookUrl && (
          <div className="row" style={{ gap: 12, alignItems: "flex-start",
                                        flexWrap: "wrap" }}>
            <div style={{ flex: "1 1 420px", minWidth: 300 }}>
              <div className="tiny upper muted">Yardage book</div>
              <div style={{ position: "relative", display: "inline-block",
                            maxWidth: "100%" }}>
                <img ref={bookRef} src={bookUrl} alt="yardage book"
                     onClick={onBookClick}
                     style={{ maxWidth: "100%", cursor: "crosshair",
                              display: "block" }} />
                {axis.map((a, i) => (
                  <Dot key={`ax${i}`} at={a} img={bookRef.current}
                       colour="rgba(14,165,233,0.9)"
                       label={i === 0 ? "front" : "back"} />
                ))}
                {pairs.map((p, i) => (
                  <Dot key={`bp${i}`} at={p.book} img={bookRef.current}
                       colour={i === pinPair ? "rgba(239,68,68,0.9)"
                                             : "rgba(34,197,94,0.9)"}
                       label={i + 1} />
                ))}
                {pending && (
                  <Dot at={pending} img={bookRef.current}
                       colour="rgba(250,204,21,0.95)" label="?" />
                )}
              </div>
            </div>

            <div style={{ flex: "1 1 420px", minWidth: 300 }}>
              <div className="tiny upper muted">Camera frame</div>
              <div style={{ position: "relative", display: "inline-block",
                            maxWidth: "100%" }}>
                <img ref={frameRef} src={frameSrc} alt="green camera frame"
                     onClick={onFrameClick}
                     style={{ maxWidth: "100%", display: "block",
                              cursor: pending ? "crosshair" : "default",
                              opacity: pending ? 1 : 0.85 }} />
                {pairs.map((p, i) => (
                  <Dot key={`fp${i}`} at={p.frame} img={frameRef.current}
                       colour={i === pinPair ? "rgba(239,68,68,0.9)"
                                             : "rgba(34,197,94,0.9)"}
                       label={i + 1} />
                ))}
              </div>
            </div>
          </div>
        )}

        {axis.length === 2 && (
          <div className="row" style={{ gap: 8, marginTop: 8,
                                        alignItems: "baseline" }}>
            <span className="small">Front to back is</span>
            <input className="small" style={{ width: 90 }} value={axisFeet}
                   inputMode="decimal" placeholder="feet"
                   onChange={(e) => setAxisFeet(e.target.value)} />
            <span className="small">feet</span>
            <button className="ghost small" style={{ width: "auto" }}
                    onClick={() => { setAxis([]); setAxisFeet(""); }}>
              re-set the axis
            </button>
          </div>
        )}

        {pairs.length > 0 && (
          <table className="small" style={{ width: "100%", marginTop: 10 }}>
            <thead><tr>
              <th>#</th><th>book → feet</th><th>frame px</th>
              <th>pin</th><th /></tr></thead>
            <tbody>
              {pairs.map((p, i) => {
                const w = scaleReady ? toFeet(p.book) : null;
                return (
                  <tr key={i}>
                    <td>{i + 1}</td>
                    <td>{w ? `x ${w.X} · y ${w.Y}` : "—"}</td>
                    <td>{Math.round(p.frame.x)}, {Math.round(p.frame.y)}</td>
                    <td>
                      <input type="radio" name="pinpair"
                             checked={pinPair === i}
                             onChange={() => setPinPair(i)} />
                    </td>
                    <td>
                      <button className="ghost small" style={{ width: "auto" }}
                              onClick={() => {
                                setPairs((ps) => ps.filter((_, j) => j !== i));
                                setPinPair((v) => (v === i ? null
                                  : (v != null && v > i ? v - 1 : v)));
                              }}>✕</button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}

        {err && <div className="card err-text small"
                     style={{ marginTop: 8 }}>{err}</div>}
        {result && (
          <div className="card small" style={{ marginTop: 8 }}>
            Saved.{" "}
            {result?.calibration?.rms_error_ft != null
              ? `Fit residual ${result.calibration.rms_error_ft} ft — `
                + "under about 3 ft is what a green-side mount gives."
              : "Four points: exact fit, so there is no residual to "
                + "judge it by. Add a fifth and save again."}
          </div>
        )}

        <div className="row" style={{ gap: 8, marginTop: 10 }}>
          <button style={{ width: "auto" }}
                  disabled={!scaleReady || pairs.length < 4 || busy}
                  onClick={save}>
            {busy ? "Saving…" : `Save calibration (${pairs.length} points)`}
          </button>
          {/* FIVE IS WHERE THE FIT GETS AN OPINION OF ITSELF. Four is
              eight equations and eight unknowns: it passes through the
              points exactly however wrong they are. */}
          {pairs.length === 4 && (
            <span className="tiny" style={{ color: "#fbbf24" }}>
              four points fit exactly and cannot be checked — one more
              and the fit reports its own error
            </span>
          )}
          {pairs.length > 0 && (
            <button className="ghost small" style={{ width: "auto" }}
                    onClick={() => { setPairs([]); setPinPair(null);
                                     setPending(null); }}>
              clear points
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
