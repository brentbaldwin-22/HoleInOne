import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { apply, homographyFrom, TV_MAP_URL } from "./GreenBookCalibrator.jsx";

/**
 * WHERE THE CALIBRATION PUTS THE BALL, ON THE GREEN MAP.
 *
 * The resting ball's frame pixel goes through the camera's stored fit
 * to feet, and the feet are drawn on the camera's book page. If the dot
 * is not where the ball really lies, drag it: that (frame pixel, true
 * spot) pair is added to the pairs the fit is made from and the camera
 * is re-fitted, so every correction tightens the calibration.
 *
 * ONLY A BALL AT REST belongs here. A flying ball is not on the green's
 * plane, so a pair made from one would teach the fit something false.
 */
export default function GreenMapModal({
  adminPassword, cameraId, rest, pin, onClose, onSaved,
}) {
  const [cal, setCal] = useState(null);
  const bookUrl = TV_MAP_URL;
  const [err, setErr] = useState(null);
  const [moved, setMoved] = useState(null);     // true book px
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(null);
  const boxRef = useRef(null);

  useEffect(() => {
    let dead = false;
    (async () => {
      try {
        const r = await api.getGreenCalibration(adminPassword, cameraId);
        if (dead) return;
        setCal(r);
      } catch (e) {
        if (!dead) setErr(e?.message || String(e));
      }
    })();
    return () => { dead = true; };
  }, [adminPassword, cameraId]);

  const book = cal?.book;
  const Hn3 = cal?.calibration?.homography;
  // stored as a nested 3x3; the helpers take it flat
  const H = Array.isArray(Hn3) ? Hn3.flat() : null;
  const dims = book?.dims;
  const fpp = Number(book?.feet_per_px);
  const onTv = book?.map === "teevision";
  const ready = !!(H && dims && fpp > 0 && rest && onTv);
  const turned = book?.turned !== false;
  const [bw, bh] = dims || [1, 1];
  const toFeet = (p) => ({ X: (p.x - bw / 2) * fpp, Y: (bh / 2 - p.y) * fpp });
  const toBook = (X, Y) => ({ x: X / fpp + bw / 2, y: bh / 2 - Y / fpp });

  let calcAt = null, pinAt = null, pinWorld = null;
  if (ready) {
    const w = apply(H, rest);            // the fit's own answer, in feet
    calcAt = toBook(w.x, w.y);
    // The hole, from the point marked on the frame, through the same fit.
    if (pin) {
      const pw = apply(H, pin);
      pinWorld = [pw.x, pw.y];
      pinAt = toBook(pw.x, pw.y);
    }
  }
  const ballAt = moved || calcAt;
  const feetTo = (p) => (p && pinWorld) ? (() => {
    const f = toFeet(p);
    return Math.hypot(f.X - pinWorld[0], f.Y - pinWorld[1]);
  })() : null;
  const shiftFt = (moved && calcAt)
    ? Math.hypot(moved.x - calcAt.x, moved.y - calcAt.y) * fpp : 0;

  const pct = (p) => ({
    left: `${(turned ? 1 - p.x / bw : p.x / bw) * 100}%`,
    top: `${(turned ? 1 - p.y / bh : p.y / bh) * 100}%`,
  });
  function pointer(e) {
    const r = boxRef.current.getBoundingClientRect();
    let nx = (e.clientX - r.left) / r.width;
    let ny = (e.clientY - r.top) / r.height;
    nx = Math.max(0, Math.min(1, nx)); ny = Math.max(0, Math.min(1, ny));
    if (turned) { nx = 1 - nx; ny = 1 - ny; }
    return { x: nx * bw, y: ny * bh };
  }

  // The pairs the fit is made from: the saved ones, or, for a fit made by
  // placing the outline, the four corners it was made from.
  function seedPairs() {
    if (Array.isArray(book.pairs) && book.pairs.length >= 4) return book.pairs;
    const c = book.corners;
    if (!Array.isArray(c) || c.length !== 4) return null;
    const tl = { x: 0, y: 0 }, tr = { x: bw, y: 0 };
    const br = { x: bw, y: bh }, bl = { x: 0, y: bh };
    const bc = turned ? [br, bl, tl, tr] : [tl, tr, br, bl];
    return bc.map((b, i) => ({ book: b, frame: { x: c[i][0], y: c[i][1] } }));
  }

  async function save() {
    setErr(null); setBusy(true);
    try {
      const seed = seedPairs();
      if (!seed) throw new Error("this camera's fit has no stored points to add to");
      const all = [...seed, {
        book: moved, frame: { x: rest.x, y: rest.y }, kind: "ball",
        at: new Date().toISOString(),
      }];
      const Hn = homographyFrom(all.map((q) => ({ from: q.book, to: q.frame })));
      if (!Hn) throw new Error("those points do not make a fit");
      const tl = { x: 0, y: 0 }, tr = { x: bw, y: 0 };
      const br = { x: bw, y: bh }, bl = { x: 0, y: bh };
      const bc = turned ? [br, bl, tl, tr] : [tl, tr, br, bl];
      const corners = bc.map((c) => {
        const p = apply(Hn, c);
        return [Math.round(p.x), Math.round(p.y)];
      });
      const r = await api.calibrateGreenCamera(adminPassword, cameraId, {
        imagePoints: all.map((q) => [Math.round(q.frame.x), Math.round(q.frame.y)]),
        worldPoints: all.map((q) => {
          const f = toFeet(q.book);
          return [+f.X.toFixed(1), +f.Y.toFixed(1)];
        }),
        pin: pinWorld
          ? { image: [Math.round(pin.x), Math.round(pin.y)],
              world: [+pinWorld[0].toFixed(1), +pinWorld[1].toFixed(1)] }
          : (cal.calibration?.pin || null),
        book: {
          corners, pairs: all, params: null, turned,
          feet_per_px: fpp, pitch_px: book.pitch_px ?? null, dims,
        },
      });
      setDone(r);
      onSaved?.(r);
    } catch (e) {
      setErr(e?.message || String(e));
    } finally { setBusy(false); }
  }

  const d0 = feetTo(calcAt), d1 = feetTo(moved);
  return (
    <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.6)",
                  display: "flex", justifyContent: "center", alignItems: "flex-start",
                  padding: 20, overflow: "auto", zIndex: 95 }}>
      <div className="card" style={{ maxWidth: 760, width: "100%" }}>
        <div className="row" style={{ alignItems: "baseline", gap: 10 }}>
          <b>⟐ Ball on the green map</b>
          <button className="small ghost" style={{ marginLeft: "auto" }}
                  onClick={onClose}>Close</button>
        </div>
        {!cal && !err && <p className="small muted">Loading…</p>}
        {cal && !ready && (
          <p className="small" style={{ color: "#fbbf24" }}>
            {!rest ? "Mark the ball at rest first."
              : "This camera was not calibrated on the TeeVision green map, "
                + "so there is nothing to draw it on yet. Calibrate it from "
                + "the TeeVision map first."}
          </p>
        )}
        {ready && (
          <>
            <p className="small muted" style={{ marginTop: 6 }}>
              The dot is where the calibration puts the ball. If that is not
              where it lies, drag it to the right spot, then add it as a
              calibration point.
            </p>
            <div ref={boxRef}
                 style={{ position: "relative", touchAction: "none",
                          userSelect: "none", maxWidth: 640 }}
                 onPointerMove={(e) => { if (drag) setMoved(pointer(e)); }}
                 onPointerUp={() => setDrag(false)}
                 onPointerLeave={() => setDrag(false)}>
              <img src={bookUrl} alt="green map" draggable={false}
                   style={{ width: "100%", display: "block",
                            transform: turned ? "rotate(180deg)" : "none" }} />
              {pinAt && (
                <span style={{ position: "absolute", ...pct(pinAt),
                               width: 0, height: 0 }}
                      title="the hole">
                  <span style={{ position: "absolute", left: -7, top: -7,
                                 width: 14, height: 14, borderRadius: "50%",
                                 background: "#111", border: "2px solid #fff",
                                 boxShadow: "0 0 6px rgba(0,0,0,0.7)" }} />
                  <span style={{ position: "absolute", left: -1, top: -34,
                                 width: 2, height: 28, background: "#fff",
                                 boxShadow: "0 0 2px rgba(0,0,0,0.9)" }} />
                  <span style={{ position: "absolute", left: 1, top: -34,
                                 width: 0, height: 0,
                                 borderTop: "6px solid transparent",
                                 borderBottom: "6px solid transparent",
                                 borderLeft: "11px solid #ef4444" }} />
                </span>
              )}
              {moved && calcAt && (
                <span style={{ position: "absolute", ...pct(calcAt),
                               transform: "translate(-50%,-50%)", width: 12,
                               height: 12, borderRadius: "50%",
                               border: "2px dashed #fff",
                               background: "rgba(255,255,255,0.25)" }}
                      title="where the calibration put it" />
              )}
              <span onPointerDown={(e) => {
                      e.preventDefault();
                      try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* old browser */ }
                      setDrag(true); setMoved((m) => m || calcAt);
                    }}
                    style={{ position: "absolute", ...pct(ballAt),
                             transform: "translate(-50%,-50%)", width: 20,
                             height: 20, borderRadius: "50%",
                             background: moved ? "#f59e0b" : "#ef4444",
                             border: "3px solid #fff", cursor: "grab",
                             boxShadow: "0 0 8px rgba(0,0,0,0.7)" }}
                    title="drag to where the ball really is" />
            </div>
            <div className="small" style={{ marginTop: 8 }}>
              {d0 != null && <span>calibration says <b>{d0.toFixed(1)} ft</b> from the hole</span>}
              {moved && d1 != null && (
                <span> · you placed it <b>{d1.toFixed(1)} ft</b> from the hole
                  ({shiftFt.toFixed(1)} ft from the calibration's spot)</span>
              )}
            </div>
            {moved && (
              <p className="tiny muted" style={{ marginTop: 6 }}>
                Adding it re-fits this camera for every swing on this green,
                so only add a ball you are sure about, and only a ball at rest.
                It joins the other points; <i>Calibrate from the yardage
                book → click matching points</i> lists them and can remove one.
              </p>
            )}
            <div className="row" style={{ gap: 8, marginTop: 8 }}>
              <button style={{ width: "auto" }} disabled={!moved || busy || !!done}
                      onClick={save}>
                {busy ? "Refitting…" : "Add as a calibration point"}
              </button>
              <button className="ghost small" style={{ width: "auto" }}
                      disabled={!moved || busy || !!done}
                      onClick={() => setMoved(null)}>put it back</button>
            </div>
            {done && (
              <p className="small" style={{ color: "#3ee37a", marginTop: 8 }}>
                Added. The camera is re-fitted
                {done.rms_error_ft != null
                  ? ` (the points agree to within ${Number(done.rms_error_ft).toFixed(1)} ft)` : ""}
                . The distance shown beside the ball updates when you close this.
              </p>
            )}
          </>
        )}
        {err && <div className="card err-text small" style={{ marginTop: 8 }}>{err}</div>}
      </div>
    </div>
  );
}
