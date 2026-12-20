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

// ── READING THE SCALE OFF THE GRID ──────────────────────────────────
//
// THE GRID IS A RULER AND EVERY SQUARE IS A SQUARE YARD. So the page
// already carries its own scale AND its own axes, and asking an
// operator to type either was asking them to restate what is printed
// in front of them -- the one step where a slip becomes invisible.
//
// WHY NOT READ THE NUMBERS instead? Because that is OCR, and a digit
// misread is a scale wrong by a clean multiple: a confident fit, no
// residual to doubt it, every distance out by the same factor. The
// pitch of a periodic grid can be measured without recognising
// anything, and measured wrong it is wrong by a little rather than by
// a factor.
//
// Measured on this book at three working widths: 61.9 px per yard,
// steady to a tenth, against about 61 px measured by hand off its own
// printed depth marks.
// Grid-spacing detection, written standalone first so it can be run
// against the real book image before it goes near the component.
function profiles(gray, w, h) {
  // |d/dx| summed down each column, and |d/dy| across each row. A
  // gridline is a column (or row) where neighbouring pixels differ,
  // repeated at a fixed pitch -- which is what the autocorrelation
  // below is looking for.
  const col = new Float64Array(w), row = new Float64Array(h);
  for (let y = 0; y < h; y++) {
    for (let x = 1; x < w; x++) {
      const d = Math.abs(gray[y * w + x] - gray[y * w + x - 1]);
      col[x] += d;
    }
  }
  for (let y = 1; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const d = Math.abs(gray[y * w + x] - gray[(y - 1) * w + x]);
      row[y] += d;
    }
  }
  return { col, row };
}

function bestPitch(p, lo, hi) {
  // Mean-removed autocorrelation. THE FUNDAMENTAL, NOT THE LOUDEST:
  // a grid correlates just as well at twice its pitch and at three
  // times it, so taking the maximum returns a multiple about as often
  // as it returns the answer. The smallest lag that scores within a
  // whisker of the best is the pitch itself.
  const n = p.length;
  let mean = 0;
  for (let i = 0; i < n; i++) mean += p[i];
  mean /= n;
  const d = new Float64Array(n);
  for (let i = 0; i < n; i++) d[i] = p[i] - mean;
  let norm = 0;
  for (let i = 0; i < n; i++) norm += d[i] * d[i];
  if (norm <= 0) return null;
  const score = [];
  for (let lag = lo; lag <= hi && lag < n; lag++) {
    let s = 0;
    for (let i = 0; i + lag < n; i++) s += d[i] * d[i + lag];
    score.push([lag, s / norm]);
  }
  if (!score.length) return null;
  const best = Math.max(...score.map((s) => s[1]));
  if (best <= 0.02) return null;          // no periodicity worth the name
  // A LOCAL MAXIMUM, not the first lag to cross the line. Taking the
  // crossing put the answer on the rising slope of the peak, where a
  // parabola fit has nothing to work with and the sub-pixel refinement
  // silently did nothing at all.
  let i = -1;
  for (let j = 1; j < score.length - 1; j++) {
    if (score[j][1] >= best * 0.82
        && score[j][1] >= score[j - 1][1]
        && score[j][1] >= score[j + 1][1]) { i = j; break; }
  }
  if (i < 0) i = score.findIndex((s) => s[1] >= best * 0.82);
  const fund = score[i];
  // SUB-PIXEL, by fitting a parabola to the peak and its neighbours.
  // Whole-pixel lags quantise the answer: at a 48px pitch, one pixel
  // is 2%, and 2% of a forty-foot putt is most of a foot for nothing.
  let pitch = fund[0];
  if (i > 0 && i < score.length - 1) {
    const yl = score[i - 1][1], y0 = fund[1], yr = score[i + 1][1];
    const den = yl - 2 * y0 + yr;
    if (den !== 0) {
      const adj = 0.5 * (yl - yr) / den;
      if (Math.abs(adj) <= 1) pitch = fund[0] + adj;
    }
  }
  return { pitch: +pitch.toFixed(2), score: +fund[1].toFixed(3),
           peak: +best.toFixed(3) };
}


// A homography from four or more point pairs, by DLT.
//
// FOUR IS EXACT AND MORE IS LEAST SQUARES, which is the same promise
// the backend's fit makes -- so the overlay an operator is looking at
// and the matrix that gets saved are the same transform, and the
// picture cannot agree with something the numbers do not.
function homographyFrom(pairs) {
  const n = pairs.length;
  if (n < 4) return null;
  // Each pair gives two rows of A h = b, with h the first eight
  // entries of the matrix and h33 pinned to 1.
  const A = [], b = [];
  for (const { from, to } of pairs) {
    const { x, y } = from, { x: u, y: v } = to;
    A.push([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.push(u);
    A.push([0, 0, 0, x, y, 1, -v * x, -v * y]); b.push(v);
  }
  // Normal equations: (AᵀA) h = Aᵀb. Eight unknowns either way, and
  // for n = 4 this is the exact solve.
  const M = Array.from({ length: 8 }, () => new Float64Array(9));
  for (let i = 0; i < 8; i++) {
    for (let j = 0; j < 8; j++) {
      let s = 0;
      for (let k = 0; k < A.length; k++) s += A[k][i] * A[k][j];
      M[i][j] = s;
    }
    let s = 0;
    for (let k = 0; k < A.length; k++) s += A[k][i] * b[k];
    M[i][8] = s;
  }
  // Gauss-Jordan with partial pivoting.
  for (let c = 0; c < 8; c++) {
    let p = c;
    for (let r = c + 1; r < 8; r++) {
      if (Math.abs(M[r][c]) > Math.abs(M[p][c])) p = r;
    }
    if (Math.abs(M[p][c]) < 1e-12) return null;   // degenerate: collinear
    [M[c], M[p]] = [M[p], M[c]];
    const d = M[c][c];
    for (let j = c; j <= 8; j++) M[c][j] /= d;
    for (let r = 0; r < 8; r++) {
      if (r === c) continue;
      const f = M[r][c];
      if (!f) continue;
      for (let j = c; j <= 8; j++) M[r][j] -= f * M[c][j];
    }
  }
  const h = Array.from({ length: 8 }, (_, i) => M[i][8]);
  return [h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7], 1];
}

function apply(H, p) {
  const w = H[6] * p.x + H[7] * p.y + H[8];
  return { x: (H[0] * p.x + H[1] * p.y + H[2]) / w,
           y: (H[3] * p.x + H[4] * p.y + H[5]) / w };
}


// A 2D homography as a CSS transform. `matrix3d` is column-major and
// takes the z row and column out of the way; what is left is exactly
// the 3x3, which is why a projective warp can be done by the browser
// at all rather than by redrawing the image into a canvas every frame.
function cssMatrix(H) {
  return `matrix3d(${H[0]},${H[3]},0,${H[6]},`
    + `${H[1]},${H[4]},0,${H[7]},`
    + `0,0,1,0,`
    + `${H[2]},${H[5]},0,${H[8]})`;
}

// How many feet one book pixel is, measured off the grid. Null when
// the picture has no periodic grid to measure -- a photograph of a
// paper page at an angle, a book without one -- and the operator is
// given the typed scale instead rather than a guess.
function gridFeetPerPx(img) {
  const W = Math.min(1600, img.naturalWidth);
  const H = Math.round(img.naturalHeight * (W / img.naturalWidth));
  const c = document.createElement("canvas");
  c.width = W; c.height = H;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(img, 0, 0, W, H);
  const d = ctx.getImageData(0, 0, W, H).data;
  const gray = new Float64Array(W * H);
  for (let i = 0, j = 0; i < d.length; i += 4, j++) {
    gray[j] = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
  }
  const { col, row } = profiles(gray, W, H);
  const px = bestPitch(col, 6, Math.floor(W / 8));
  const py = bestPitch(row, 6, Math.floor(H / 8));
  if (!px || !py) return null;
  // SQUARES ARE SQUARE, so the two axes measure the same thing twice
  // and disagreeing by much means one of them found something else.
  const ratio = px.pitch / py.pitch;
  if (ratio < 0.9 || ratio > 1.11) return null;
  const pitchAtW = (px.pitch + py.pitch) / 2;
  const pitchNative = pitchAtW * (img.naturalWidth / W);
  return {
    feetPerPx: 3 / pitchNative,          // one square = one yard
    pitchPx: +pitchNative.toFixed(1),
    confidence: Math.min(px.score, py.score),
  };
}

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
  // WHAT THE GRID SAID, and the typed way out when it says nothing.
  const [grid, setGrid] = useState(null);
  const [manualPitch, setManualPitch] = useState("");
  // ── THE TWO PICTURES DISAGREE ABOUT WHICH WAY IS UP ──────────────
  //
  // ALWAYS, AND BY CONSTRUCTION. The book is drawn overhead with the
  // FRONT of the green at the bottom. The green camera sits BEHIND the
  // green looking back down the hole, so the front of the green is at
  // the TOP of its frame — and left and right are swapped with it.
  // That is a 180° turn, every hole, every time.
  //
  // IT DOES NOT AFFECT THE FIT: a homography does not care how either
  // picture was oriented, only that the pairs are the same points. It
  // affects the OPERATOR, who has to find the same bunker lip in two
  // pictures that are upside down to each other, and who will one day
  // match the book's front edge to the frame's back edge and save a
  // fit that measures beautifully and is wrong end to end. So the book
  // is turned to agree with the camera by default, and the clicks are
  // mapped back.
  const [turned, setTurned] = useState(true);
  const [pairs, setPairs] = useState([]);      // {book:{x,y}, frame:{x,y}}
  const [pending, setPending] = useState(null); // a book click awaiting its frame click
  const [pinPair, setPinPair] = useState(null); // index of the pair that is the pin
  // ── THE OVERLAY IS THE CHECK ─────────────────────────────────────
  //
  // Five clicked points agreeing says nothing about the rest of the
  // green; the book's own outline lying along the real one says it
  // everywhere at once. So once there are four pairs the book is
  // warped onto the frame by the very matrix those pairs give, and
  // the operator drags either end of any pair until the two outlines
  // sit together.
  //
  // IT IS THE SAME TRANSFORM THAT GETS SAVED, not a preview of it.
  // The pairs go to the backend and the backend fits them, so a
  // picture that looks right cannot be a picture of a matrix nobody
  // keeps.
  const [overlay, setOverlay] = useState(0.55);
  const [drag, setDrag] = useState(null);     // {i, side}
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [result, setResult] = useState(null);
  const bookRef = useRef(null);
  const frameRef = useRef(null);

  const _mp = parseFloat(manualPitch);
  // Feet per book pixel: the grid's, or a pitch typed in yards-per-
  // square-side when there is no grid to read.
  const feetPerPx = grid ? grid.feetPerPx
    : (Number.isFinite(_mp) && _mp > 0 ? 3 / _mp : NaN);
  const scaleReady = Number.isFinite(feetPerPx) && feetPerPx > 0;

  // ── BOOK PIXELS TO FEET ──────────────────────────────────────────
  //
  // The grid is square with the page and the page is drawn overhead
  // with the front of the green at the bottom, so the book's own axes
  // ARE the green's: +X to the right across it, +Y up the page from
  // front to back. Nothing is clicked to establish that, because
  // nothing about it varies.
  //
  // THE ORIGIN IS THE MIDDLE OF THE PAGE and is arbitrary on purpose.
  // A homography needs the world points consistent with each other,
  // not referred to any particular datum, and inventing a ceremony to
  // choose one would be a click that changes no answer.
  function toFeet(p, dims) {
    if (!scaleReady || !dims) return null;
    return {
      X: +(((p.x - dims.w / 2) * feetPerPx)).toFixed(1),
      Y: +(((dims.h / 2 - p.y) * feetPerPx)).toFixed(1),
    };
  }

  // A CLICK ON A TURNED PICTURE IS A CLICK ON THE OTHER CORNER. The
  // image is turned with CSS, so the browser hands back display
  // coordinates; everything downstream works in true book pixels.
  function bookXY(e) {
    const p = nativeXY(e);
    const img = e.currentTarget;
    return turned
      ? { x: img.naturalWidth - p.x, y: img.naturalHeight - p.y }
      : p;
  }

  function onBookClick(e) {
    if (drag) return;
    setPending(bookXY(e));
  }

  // DRAGGING AN END MOVES THAT CORRESPONDENCE, and the overlay
  // re-warps under the hand — which is the whole point of showing it:
  // the operator is not aiming at a dot, they are sliding the printed
  // outline onto the real one.
  function onFrameDragMove(e) {
    if (!drag || drag.side !== "frame") return;
    e.preventDefault();
    const pt = nativeXY(e);
    setPairs((ps) => ps.map((q, j) => (j === drag.i ? { ...q, frame: pt } : q)));
  }

  function onBookDragMove(e) {
    if (!drag || drag.side !== "book") return;
    e.preventDefault();
    const pt = bookXY(e);
    setPairs((ps) => ps.map((q, j) => (j === drag.i ? { ...q, book: pt } : q)));
  }

  // Book pixels to frame pixels, from the pairs as they stand.
  const H = pairs.length >= 4
    ? homographyFrom(pairs.map((q) => ({ from: q.book, to: q.frame })))
    : null;

  // The book's own size, for the origin. Read off the element rather
  // than stored, because it is only ever needed once the image has
  // loaded and that is the moment the ref has it.
  const bookDims = bookRef.current
    ? { w: bookRef.current.naturalWidth, h: bookRef.current.naturalHeight }
    : null;

  // A MARK IS KEPT IN TRUE BOOK PIXELS AND DRAWN ON A TURNED PICTURE,
  // so it has to make the same journey the click made, backwards.
  // Without this every dot lands in the opposite corner from the
  // feature it marks -- which looks like the clicks being recorded
  // wrongly, when they are perfectly correct and merely being shown
  // upside down.
  const onPage = (pt) => (turned && bookDims
    ? { x: bookDims.w - pt.x, y: bookDims.h - pt.y }
    : pt);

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
        const w = toFeet(p.book, bookDims);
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
    : !scaleReady ? "scale"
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
          {step === "book" && "Load a screenshot of the green's page. It "
            + "is read here and never uploaded — only the feet it gives "
            + "are saved."}
          {step === "scale" && "No grid found in that picture, so the "
            + "scale has to be typed: how many pixels is one square?"}
          {step === "pairs" && "Click a feature on the BOOK, then the same "
            + "feature on the CAMERA frame. Five or more, spread to the "
            + "edges of the green."}
          {step === "frame" && "Now the same feature on the camera frame."}
          {step === "pairs" && pairs.length >= 4 && " The book is laid "
            + "over the frame from here on — drag either end of any "
            + "numbered pair until its outline sits on the real green."}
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
                     onPointerMove={onBookDragMove}
                     onPointerUp={() => setDrag(null)}
                     onLoad={(e) => {
                       try { setGrid(gridFeetPerPx(e.currentTarget)); }
                       catch { setGrid(null); }
                     }}
                     style={{ maxWidth: "100%", cursor: "crosshair",
                              display: "block",
                              transform: turned ? "rotate(180deg)" : "none" }} />
                {pairs.map((p, i) => {
                  const at = onPage(p.book);
                  return (
                    <span key={`bp${i}`}
                          onPointerDown={(e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            setDrag({ i, side: "book" });
                          }}
                          style={{
                            position: "absolute",
                            left: `${(at.x / (bookRef.current?.naturalWidth || 1)) * 100}%`,
                            top: `${(at.y / (bookRef.current?.naturalHeight || 1)) * 100}%`,
                            transform: "translate(-50%,-50%)",
                            minWidth: 18, height: 18, padding: "0 4px",
                            borderRadius: 9, cursor: "grab",
                            background: i === pinPair ? "rgba(239,68,68,0.9)"
                                                      : "rgba(34,197,94,0.9)",
                            color: "#fff", fontSize: 11, fontWeight: 700,
                            display: "flex", alignItems: "center",
                            justifyContent: "center",
                            border: "2px solid #fff", touchAction: "none",
                          }}>{i + 1}</span>
                  );
                })}
                {pending && (
                  <Dot at={onPage(pending)} img={bookRef.current}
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
                     onPointerMove={onFrameDragMove}
                     onPointerUp={() => setDrag(null)}
                     style={{ maxWidth: "100%", display: "block",
                              cursor: pending ? "crosshair" : "default" }} />
                {/* ── THE BOOK, LAID ON THE GREEN ──────────────────
                    Warped by the pairs' own matrix, clipped to the
                    frame, and under the handles so they stay
                    grabbable. `transform-origin` at the top left
                    because the matrix is in image pixels and any
                    other origin would add a translation nobody asked
                    for. Pointer events off: this is something to look
                    through, not at. */}
                {H && bookUrl && overlay > 0 && (
                  <div style={{
                    position: "absolute", inset: 0, overflow: "hidden",
                    pointerEvents: "none",
                  }}>
                    <img src={bookUrl} alt=""
                         style={{
                           position: "absolute", left: 0, top: 0,
                           width: `${bookDims?.w || 0}px`,
                           height: `${bookDims?.h || 0}px`,
                           transformOrigin: "0 0",
                           transform: `scale(${
                             (frameRef.current?.clientWidth || 1)
                             / (frameRef.current?.naturalWidth || 1)
                           }) ${cssMatrix(H)}`,
                           opacity: overlay,
                           mixBlendMode: "screen",
                         }} />
                  </div>
                )}
                {pairs.map((p, i) => (
                  <span key={`fp${i}`}
                        onPointerDown={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          setDrag({ i, side: "frame" });
                        }}
                        style={{
                          position: "absolute",
                          left: `${(p.frame.x / (frameRef.current?.naturalWidth || 1)) * 100}%`,
                          top: `${(p.frame.y / (frameRef.current?.naturalHeight || 1)) * 100}%`,
                          transform: "translate(-50%,-50%)",
                          minWidth: 18, height: 18, padding: "0 4px",
                          borderRadius: 9, cursor: "grab",
                          background: i === pinPair ? "rgba(239,68,68,0.9)"
                                                    : "rgba(34,197,94,0.9)",
                          color: "#fff", fontSize: 11, fontWeight: 700,
                          display: "flex", alignItems: "center",
                          justifyContent: "center", border: "2px solid #fff",
                          touchAction: "none",
                        }}>{i + 1}</span>
                ))}
              </div>
            </div>
          </div>
        )}

        {bookUrl && (
          <div className="row" style={{ gap: 10, marginTop: 8,
                                        alignItems: "baseline",
                                        flexWrap: "wrap" }}>
            {grid ? (
              <span className="small" style={{ color: "#3ee37a" }}>
                ⊞ grid found: {grid.pitchPx} px per square = 1 yard
                <span className="muted">
                  {" "}— so {(1 / grid.feetPerPx).toFixed(1)} px per foot
                </span>
              </span>
            ) : (
              <>
                <span className="small" style={{ color: "#fbbf24" }}>
                  no grid found in this picture
                </span>
                <span className="small">one square is</span>
                <input className="small" style={{ width: 80 }}
                       inputMode="decimal" placeholder="px"
                       value={manualPitch}
                       onChange={(e) => setManualPitch(e.target.value)} />
                <span className="small">px across</span>
              </>
            )}
            <label className="small" style={{ marginLeft: "auto" }}>
              <input type="checkbox" checked={turned}
                     onChange={(e) => setTurned(e.target.checked)} />
              {" "}turn the book to match the camera
            </label>
            {H && (
              <label className="small">
                overlay{" "}
                <input type="range" min="0" max="0.95" step="0.05"
                       value={overlay} style={{ verticalAlign: "middle" }}
                       onChange={(e) => setOverlay(parseFloat(e.target.value))} />
              </label>
            )}
          </div>
        )}
        {bookUrl && (
          <div className="tiny muted" style={{ marginTop: 2 }}>
            The book is drawn from above with the front of the green at
            the bottom; the camera is behind the green, so its front is
            at the top. Turned, the two agree — the same bunker is in
            the same corner of both pictures.
          </div>
        )}

        {pairs.length > 0 && (
          <table className="small" style={{ width: "100%", marginTop: 10 }}>
            <thead><tr>
              <th>#</th><th>book → feet</th><th>frame px</th>
              <th>pin</th><th /></tr></thead>
            <tbody>
              {pairs.map((p, i) => {
                const w = toFeet(p.book, bookDims);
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
