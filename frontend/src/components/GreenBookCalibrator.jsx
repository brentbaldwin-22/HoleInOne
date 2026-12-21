/**
 * CALIBRATE A GREEN CAMERA AGAINST A YARDAGE BOOK.
 *
 * WHY THIS IS EXACT AND NOT A TRICK. A putting surface is a plane. The
 * book is an orthographic view of that plane with a printed scale; the
 * camera is an oblique view of the same plane. Two views of one plane
 * are related by a homography, and four corners are exactly what a
 * homography needs -- so laying the book's outline over the real green
 * is a correspondence in the strict sense, not an approximation of one.
 *
 * YOU DRAG THE BOOK ONTO THE GREEN. That is the whole interaction:
 * four handles, moved until the printed outline sits on the real
 * surface. Tilt, rotation, size and perspective are one thing to a
 * homography, so there is nothing else to pick, pair, click or type.
 *
 * WHAT IT REPLACES, TWICE OVER. First, "click a point, then type where
 * it is in feet" -- typing is where the error came from, and on a
 * four-point fit a mis-read yardage is invisible for ever, since the
 * residual is zero whatever the numbers were. Then, a version of this
 * file that asked for four clicked PAIRS and only drew the overlay
 * once it had them: the thing meant to make the job easy was something
 * you had to finish the job to see.
 *
 * AND IT IS ITS OWN CHECK. Four points is an exact fit, so there is no
 * residual to judge it by -- but the outline lying along the real
 * green is a judgement about every point on the surface at once, which
 * five agreeing clicks never were.
 *
 * THE PAGE IS KEPT, AND THAT IS A CHANGE. It used to be read in the
 * browser and never uploaded -- a ruler, not a record -- which was
 * right until the calibration had to stand for every swing until
 * changed. Standing means being able to come back, see the outline
 * where you left it and move one corner; that needs the page, so it is
 * stored against the camera along with where its corners were dropped.
 *
 * THE CALIBRATION ITSELF IS STILL THE SAME ONE. It goes to the same
 * endpoint the typed flow uses and lives in the same column, so
 * nothing here can disagree with that flow about what a calibration
 * is. The page and the corners are the WORKING beside the answer,
 * stamped with the fit they produced, so a camera re-done another way
 * keeps its page while the screen stops calling those corners live.
 *
 * WHAT IT CANNOT DO. It does not place the corners itself. Matching a
 * smooth green across a sixty-degree change of viewpoint is fragile,
 * and when it fails it fails the way a bad fit fails -- confidently. A
 * person dragging an outline until it looks right is slower and right.
 */
import { useEffect, useRef, useState } from "react";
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


export default function GreenBookCalibrator({
  adminPassword, cam, frameSrc, onClose, onSaved,
}) {
  const [bookUrl, setBookUrl] = useState(null);
  // The page the operator has just picked, not yet uploaded. Null when
  // the page on screen is the one already stored for this camera.
  const [bookFile, setBookFile] = useState(null);
  const [stored, setStored] = useState(null);
  const [loadingStored, setLoadingStored] = useState(true);
  const [grid, setGrid] = useState(null);
  const [manualPitch, setManualPitch] = useState("");
  // ── THE TWO PICTURES DISAGREE ABOUT WHICH WAY IS UP ──────────────
  //
  // ALWAYS, AND BY CONSTRUCTION. The book is drawn overhead with the
  // FRONT of the green at the bottom. The green camera sits BEHIND the
  // green looking back down the hole, so the front is at the TOP of
  // its frame and left and right go with it: a 180° turn, every hole.
  // Turned, the same bunker is in the same corner of both pictures.
  const [turned, setTurned] = useState(true);
  // ── WHERE THE BOOK'S FOUR CORNERS SIT ON THE FRAME ───────────────
  //
  // THIS IS THE WHOLE INTERACTION, and it is the only one. Four
  // handles, dragged until the printed outline lies on the real green.
  // Tilt, rotation, size and perspective are one thing to a
  // homography, and four corners are exactly what a homography needs,
  // so there is nothing else to pick, click, pair or type.
  //
  // IT REPLACES CLICKING PAIRS, which was the first version and had it
  // backwards: the overlay only appeared once four pairs had been
  // clicked, so the thing meant to make the job easy was something you
  // had to finish the job to see.
  const [quad, setQuad] = useState(null);     // 4 pts, frame pixels
  const [drag, setDrag] = useState(null);     // index being moved
  const [overlay, setOverlay] = useState(0.6);
  const [pin, setPin] = useState(null);       // frame px of the flag
  const [markPin, setMarkPin] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [result, setResult] = useState(null);
  const bookRef = useRef(null);
  const frameRef = useRef(null);
  // The frame's size ON SCREEN, which is not its size in pixels and
  // changes with the window. The overlay is warped in frame pixels and
  // then scaled by the ratio, so the ratio has to be live or the book
  // slides off the green when the pane is resized.
  const [disp, setDisp] = useState(null);

  // ── WHAT THIS CAMERA IS ALREADY SET UP WITH ──────────────────────
  //
  // THE CALIBRATION PERSISTS AND ALWAYS DID: it lives on the camera row
  // and every swing measures through it until somebody changes it. What
  // did not persist was the WORKING -- the page and where its corners
  // were dropped -- so checking a distance meant finding the screenshot
  // again and dragging an untouched rectangle onto the green from
  // scratch. Now it opens on the outline that was left.
  //
  // THE PAGE IS FETCHED AS A BLOB rather than pointed at by URL,
  // because the grid is measured by reading the pixels back off a
  // canvas and a cross-origin image taints the canvas. In a production
  // build it is the same origin and this costs nothing; in dev it is
  // the difference between the detector working and silently failing.
  useEffect(() => {
    let dead = false;
    (async () => {
      try {
        const r = await api.getGreenCalibration(adminPassword, cam.id);
        if (dead) return;
        setStored(r || null);
        const b = r?.book;
        if (b?.url) {
          const res = await fetch(api.mediaUrl(b.url));
          const blob = await res.blob();
          if (dead) return;
          setBookUrl(URL.createObjectURL(blob));
        }
        if (typeof b?.turned === "boolean") setTurned(b.turned);
        if (Array.isArray(b?.corners) && b.corners.length === 4) {
          setQuad(b.corners.map(([x, y]) => ({ x, y })));
        }
      } catch {
        if (!dead) setStored(null);
      } finally {
        if (!dead) setLoadingStored(false);
      }
    })();
    return () => { dead = true; };
  }, [adminPassword, cam.id]);

  useEffect(() => {
    function measure() {
      const img = frameRef.current;
      if (img?.clientWidth) setDisp({ w: img.clientWidth, h: img.clientHeight });
    }
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [frameSrc]);

  const _mp = parseFloat(manualPitch);
  // THE SCALE THAT WAS USED LAST TIME, when the detector finds no grid
  // in a page it measured before. Without this an operator who typed a
  // pitch once would be asked to type it again on every visit, and the
  // second typing is a second chance to type it wrong.
  const _storedFpp = Number(stored?.book?.feet_per_px);
  const feetPerPx = grid ? grid.feetPerPx
    : (Number.isFinite(_mp) && _mp > 0 ? 3 / _mp
       : (Number.isFinite(_storedFpp) && _storedFpp > 0 ? _storedFpp : NaN));
  const scaleReady = Number.isFinite(feetPerPx) && feetPerPx > 0;

  const bookDims = bookRef.current?.naturalWidth
    ? { w: bookRef.current.naturalWidth, h: bookRef.current.naturalHeight }
    : null;
  const frameDims = frameRef.current?.naturalWidth
    ? { w: frameRef.current.naturalWidth, h: frameRef.current.naturalHeight }
    : null;

  // ── BOOK PIXELS TO FEET ──────────────────────────────────────────
  //
  // The grid is square with the page and the page is drawn overhead
  // with the front of the green at the bottom, so the book's own axes
  // ARE the green's: +X right across it, +Y up the page from front to
  // back. The origin is the middle of the page and is arbitrary on
  // purpose -- a homography needs its world points consistent with one
  // another, not referred to any particular datum.
  function toFeet(p) {
    if (!scaleReady || !bookDims) return null;
    return {
      X: +((p.x - bookDims.w / 2) * feetPerPx).toFixed(1),
      Y: +((bookDims.h / 2 - p.y) * feetPerPx).toFixed(1),
    };
  }

  // The book's four corners in TRUE book pixels, in the order the
  // handles are drawn -- which is the order AFTER the turn, so handle
  // one is always the top left of what the operator is looking at.
  function bookCorners() {
    if (!bookDims) return [];
    const { w, h } = bookDims;
    const tl = { x: 0, y: 0 }, tr = { x: w, y: 0 };
    const br = { x: w, y: h }, bl = { x: 0, y: h };
    return turned ? [br, bl, tl, tr] : [tl, tr, br, bl];
  }

  // Lay the book down in the middle of the frame to start with. Not a
  // guess at the answer -- somewhere to take hold of it.
  function resetQuad() {
    const d = frameRef.current;
    if (!d?.naturalWidth) return;
    const w = d.naturalWidth, h = d.naturalHeight;
    const mx = w * 0.18, my = h * 0.22;
    setQuad([{ x: mx, y: my }, { x: w - mx, y: my },
             { x: w - mx, y: h - my }, { x: mx, y: h - my }]);
  }

  const H = (quad && bookDims)
    ? homographyFrom(bookCorners().map((c, i) => ({ from: c, to: quad[i] })))
    : null;

  // A pointer anywhere in the pane, in FRAME pixels. Measured off the
  // frame's own box, never off e.currentTarget, because a drag is
  // handled on the pane and a handle can be dragged past the edge --
  // off the frame is a real answer here, not a mistake.
  function frameXY(e) {
    const img = frameRef.current;
    if (!img?.naturalWidth) return null;
    const r = img.getBoundingClientRect();
    return {
      x: ((e.clientX - r.left) / r.width) * img.naturalWidth,
      y: ((e.clientY - r.top) / r.height) * img.naturalHeight,
    };
  }

  function onPaneMove(e) {
    if (drag == null) return;
    const pt = frameXY(e);
    if (!pt) return;
    e.preventDefault();
    setQuad((q) => q.map((v, i) => (i === drag ? pt : v)));
  }

  function onFrameClick(e) {
    if (!markPin) return;
    const pt = frameXY(e);
    if (pt) { setPin(pt); setMarkPin(false); }
  }

  async function save() {
    setErr(null);
    setBusy(true);
    try {
      const corners = bookCorners();
      const world = corners.map((c) => {
        const w = toFeet(c);
        return [w.X, w.Y];
      });
      const image = quad.map((p) => [Math.round(p.x), Math.round(p.y)]);
      // THE FLAG COMES BACK THROUGH THE SAME MATRIX. The operator
      // clicks it on the frame; where that lands on the green is the
      // fit's own answer, so the pin cannot disagree with the
      // calibration it is stored beside.
      let pinOut = null;
      if (pin) {
        const Hi = homographyFrom(corners.map((c, i) =>
          ({ from: quad[i], to: c })));
        if (Hi) {
          const w = toFeet(apply(Hi, pin));
          if (w) {
            pinOut = { image: [Math.round(pin.x), Math.round(pin.y)],
                       world: [w.X, w.Y] };
          }
        }
      }
      // THE PAGE GOES UP FIRST, because the corners about to be stored
      // are pixel positions IN IT: saving them against a page the
      // server does not have would reopen on an outline nobody can
      // check. A failed upload therefore stops the save rather than
      // half-finishing it.
      if (bookFile) {
        await api.uploadGreenBook(adminPassword, cam.id, bookFile);
        setBookFile(null);
      }
      const r = await api.calibrateGreenCamera(adminPassword, cam.id, {
        imagePoints: image, worldPoints: world, pin: pinOut,
        book: {
          corners: image,
          turned,
          feet_per_px: feetPerPx,
          pitch_px: grid ? grid.pitchPx : null,
          dims: bookDims ? [bookDims.w, bookDims.h] : null,
        },
      });
      setResult(r);
      setStored(await api.getGreenCalibration(adminPassword, cam.id)
        .catch(() => stored));
      onSaved?.(r);
    } catch (e) {
      setErr(e?.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  const restored = Array.isArray(stored?.book?.corners) && !bookFile;
  const CORNER = ["front L", "front R", "back R", "back L"];
  const pct = (v, n) => `${(v / n) * 100}%`;
  const scale = (disp && frameDims) ? disp.w / frameDims.w : 1;

  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.6)",
      display: "flex", alignItems: "flex-start", justifyContent: "center",
      padding: 20, overflow: "auto", zIndex: 90,
    }}>
      <div className="card" style={{ maxWidth: 1500, width: "100%" }}>
        <div className="row" style={{ alignItems: "baseline", gap: 10 }}>
          <b>⟐ Lay the yardage book on the green — camera #{cam.id}</b>
          <button className="small ghost" style={{ marginLeft: "auto" }}
                  onClick={onClose}>Close</button>
        </div>

        <p className="small muted" style={{ marginTop: 6 }}>
          {!bookUrl
            ? "Load a screenshot of the green's page. It is kept with this "
              + "camera, so you only pick it once."
            : (restored
               ? "This is where you left the outline. Nudge a corner if a "
                 + "distance has been reading long or short, then save."
               : "Drag the four corner handles until the book's outline lies "
                 + "on the real green. Tilt, turn and stretch are one "
                 + "movement to it: get the outline right and everything "
                 + "inside it is right too.")}
        </p>

        {/* ── WHAT IS STORED, SAID PLAINLY ──────────────────────────
            The operator's question was "have that persist for every
            swing until it's changed", and the honest answer is that
            the calibration always did -- it is a column on the camera
            and every swing measures through it. What was missing was
            any way to SEE that from here, so a stored fit looked
            exactly like no fit at all. */}
        {stored?.calibration && (
          <p className="tiny" style={{ margin: "0 0 6px",
                                       color: "#3ee37a" }}>
            ⟐ this camera is calibrated
            {stored.calibration.calibrated_at
              ? ` (${String(stored.calibration.calibrated_at).slice(0, 16)
                  .replace("T", " ")})`
              : ""}
            {" — it measures every swing on this hole until you change it."}
          </p>
        )}
        {/* CORNERS THAT NO LONGER DESCRIBE THE LIVE FIT. The camera was
            re-done by the typed flow since these were dropped, so the
            outline is a record of an older mapping. Drawn anyway --
            it is still the best place to start -- but never passed off
            as the one in force. */}
        {stored?.book?.corners && stored?.book?.fit_is_this_one === false && (
          <p className="tiny" style={{ margin: "0 0 6px",
                                       color: "#fbbf24" }}>
            ⚠ these corners are where you left them, but the camera has
            been calibrated another way since — saving here replaces that.
          </p>
        )}

        {!bookUrl && !loadingStored && (
          <input type="file" accept="image/*" className="small"
                 onChange={(e) => {
                   const f = e.target.files?.[0];
                   if (f) { setBookFile(f); setBookUrl(URL.createObjectURL(f)); }
                 }} />
        )}
        {loadingStored && (
          <p className="small muted">Looking for this camera's page…</p>
        )}

        {bookUrl && (
          <div className="row" style={{ gap: 14, alignItems: "flex-start",
                                        flexWrap: "wrap" }}>
            {/* THE FRAME IS THE WHOLE JOB NOW. The book beside it is a
                reference to glance at, not half the work. */}
            <div style={{ flex: "3 1 640px", minWidth: 380 }}>
              <div className="tiny upper muted">
                Camera frame — drag the corners
              </div>
              <div style={{ position: "relative", display: "inline-block",
                            maxWidth: "100%", padding: 46, margin: -46 }}
                   onPointerMove={onPaneMove}
                   onPointerUp={() => setDrag(null)}
                   onPointerLeave={() => setDrag(null)}>
                <img ref={frameRef} src={frameSrc} alt="green camera frame"
                     onClick={onFrameClick}
                     onLoad={(e) => {
                       setDisp({ w: e.currentTarget.clientWidth,
                                 h: e.currentTarget.clientHeight });
                       if (!quad) resetQuad();
                     }}
                     style={{ maxWidth: "100%", display: "block",
                              cursor: markPin ? "crosshair" : "default" }} />
                {/* Clipped to the picture: the book may hang over the
                    edge mid-drag and the pane must not grow. */}
                <div style={{ position: "absolute", inset: 46,
                              overflow: "hidden", pointerEvents: "none" }}>
                  {H && overlay > 0 && bookDims && (
                    <img src={bookUrl} alt=""
                         style={{
                           position: "absolute", left: 0, top: 0,
                           width: `${bookDims.w}px`,
                           height: `${bookDims.h}px`,
                           maxWidth: "none",
                           transformOrigin: "0 0",
                           transform: `scale(${scale}) ${cssMatrix(H)}`,
                           opacity: overlay,
                           mixBlendMode: "screen",
                         }} />
                  )}
                </div>
                {/* Handles sit outside that clip so they can be taken
                    past the edge of the frame, which is where a green
                    seen from behind puts its far corners. */}
                <div style={{ position: "absolute", inset: 46,
                              pointerEvents: "none" }}>
                  {quad && frameDims && quad.map((pt, i) => (
                    <span key={i}
                          onPointerDown={(e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            setDrag(i);
                          }}
                          style={{
                            position: "absolute",
                            left: pct(pt.x, frameDims.w),
                            top: pct(pt.y, frameDims.h),
                            transform: "translate(-50%,-50%)",
                            padding: "2px 7px", borderRadius: 11,
                            background: drag === i ? "#2563eb"
                                                   : "rgba(37,99,235,0.85)",
                            color: "#fff", fontSize: 11, fontWeight: 700,
                            border: "2px solid #fff", cursor: "grab",
                            whiteSpace: "nowrap", touchAction: "none",
                            pointerEvents: "auto", userSelect: "none",
                            boxShadow: "0 0 6px rgba(0,0,0,0.6)",
                          }}>{CORNER[i]}</span>
                  ))}
                  {pin && frameDims && (
                    <span style={{
                      position: "absolute",
                      left: pct(pin.x, frameDims.w),
                      top: pct(pin.y, frameDims.h),
                      transform: "translate(-50%,-50%)",
                      width: 14, height: 14, borderRadius: "50%",
                      background: "#ef4444", border: "2px solid #fff",
                    }} />
                  )}
                </div>
              </div>
            </div>

            <div style={{ flex: "1 1 230px", minWidth: 200 }}>
              <div className="tiny upper muted">The book</div>
              <img ref={bookRef} src={bookUrl} alt="yardage book"
                   onLoad={(e) => {
                     try { setGrid(gridFeetPerPx(e.currentTarget)); }
                     catch { setGrid(null); }
                   }}
                   style={{ maxWidth: "100%", display: "block",
                            transform: turned ? "rotate(180deg)" : "none" }} />
            </div>
          </div>
        )}

        {bookUrl && (
          <div className="row" style={{ gap: 12, marginTop: 10,
                                        alignItems: "center",
                                        flexWrap: "wrap" }}>
            {grid ? (
              <span className="small" style={{ color: "#3ee37a" }}>
                ⊞ grid found: {grid.pitchPx} px per square = 1 yard
              </span>
            ) : (
              <>
                <span className="small" style={{ color: "#fbbf24" }}>
                  no grid found
                </span>
                <span className="small">one square is</span>
                <input className="small" style={{ width: 80 }}
                       inputMode="decimal" placeholder="px"
                       value={manualPitch}
                       onChange={(e) => setManualPitch(e.target.value)} />
                <span className="small">px</span>
              </>
            )}
            <label className="small">
              overlay{" "}
              <input type="range" min="0" max="0.95" step="0.05"
                     value={overlay} style={{ verticalAlign: "middle" }}
                     onChange={(e) => setOverlay(parseFloat(e.target.value))} />
            </label>
            <label className="small">
              <input type="checkbox" checked={turned}
                     onChange={(e) => setTurned(e.target.checked)} />
              {" "}turned to match the camera
            </label>
            <button className="ghost small" style={{ width: "auto" }}
                    onClick={resetQuad}>start the corners again</button>
            {/* A NEW PAGE MEANS NEW PIXELS, so the server drops the
                stored corners when the dimensions change rather than
                leaving an outline pinned to features that have moved. */}
            <label className="tiny muted" style={{ cursor: "pointer" }}>
              replace the page{" "}
              <input type="file" accept="image/*" style={{ display: "none" }}
                     onChange={(e) => {
                       const f = e.target.files?.[0];
                       if (!f) return;
                       setBookFile(f);
                       setGrid(null);
                       setBookUrl(URL.createObjectURL(f));
                     }} />
            </label>
            <button type="button"
                    className={markPin ? "small" : "ghost small"}
                    style={{ width: "auto" }}
                    onClick={() => setMarkPin((v) => !v)}>
              {markPin ? "click the flag on the frame"
                       : (pin ? "⚑ move the flag" : "⚑ mark the flag")}
            </button>
          </div>
        )}

        {err && <div className="card err-text small"
                     style={{ marginTop: 8 }}>{err}</div>}
        {result && (
          <div className="card small" style={{ marginTop: 8 }}>
            Saved, and it stays saved: every swing on this hole measures
            through this fit until somebody changes it, and the page and
            these corners come back next time you open this. Four corners
            is an exact fit, so there is no residual to judge it by — the
            outline lying on the green is the check, and it checks the
            whole surface rather than four points.
          </div>
        )}

        <div className="row" style={{ gap: 8, marginTop: 10 }}>
          <button style={{ width: "auto" }}
                  disabled={!scaleReady || !H || busy}
                  onClick={save}>
            {busy ? "Saving…" : "Save this calibration"}
          </button>
          {bookUrl && !scaleReady && (
            <span className="tiny" style={{ color: "#fbbf24" }}>
              no scale yet — the grid was not found and none was typed
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
