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
 * YOU PLACE THE BOOK ON THE GREEN. Move it, size it, rotate it, tilt
 * it, until its printed outline sits on the real surface. Those four
 * are every way a real camera can see a real page and they are the
 * only ways, which is the point: the printed proportions cannot be
 * lost, only placed. There is nothing to pick, pair, click or type.
 *
 * FOUR LOOSE CORNERS WERE TOO MUCH FREEDOM. They were the first
 * version of this, and they can be dragged into quadrilaterals no
 * camera could produce -- a page wider at one end than perspective
 * allows, a page squashed out of its printed shape -- and every one
 * of those is a way to be subtly, confidently wrong. The handles are
 * still there for the last bit of fit that five freedoms cannot
 * reach: a camera off to one side sees the page turned about its
 * upright as well as tilted. Moving one is a deliberate departure,
 * and the screen says so rather than letting the guarantee lapse
 * quietly.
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
export function homographyFrom(pairs) {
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

export function apply(H, p) {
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


// ── THE PAGE AS A RIGID THING, NOT FOUR LOOSE CORNERS ───────────────
//
// Four free corners can be dragged into any quadrilateral at all,
// including ones no camera could produce: a page stretched wider at
// one end than a perspective view allows, or squashed out of its
// printed proportions. That is more freedom than the job has, and
// every bit of it is a way to be subtly wrong.
//
// A real page seen by a real camera has five freedoms and no more:
// where it is (two), how big it looks (one), how it is spun in the
// picture (one), and how far it is tilted away from square-on (one).
// Those are exactly the controls -- move, size, rotate, tilt -- and
// parameterising the outline by them is what keeps the proportions:
// the printed shape can no longer be distorted, only placed.
//
// The page lies in its own plane with half-width 1 and half-height
// equal to its aspect, centred on the origin, y up.
//
// ── HOW FAR AWAY THE EYE IS, and why it is not a round number ──────
//
// The viewing distance sets how much perspective a given tilt buys.
// Fixed at three page-widths it was far too far away: at the slider's
// end the far edge was still half the length of the near one, which
// is nothing like a camera on a post looking across a green -- "i
// need to be able to tilt even more than this." Pinned instead to
// the page's own half-height, a touch beyond it, the whole range is
// usable and the far edge can reach about a ninth of the near. A
// touch BEYOND is what keeps it finite: at exactly the half-height
// the near edge would pass through the eye.
const TILT_D = 1.25;

// How small and how large the page may be drawn, as the half-width of
// its near edge in camera pixels. The upper end is deliberately far
// past the size of any frame: tilted hard, the page shows only a
// sliver of itself across the picture, so matching a green can want
// it several times wider than the picture is.
const SIZE_MIN = 20;
const SIZE_MAX = 200000;

function quadFrom(p, aspect) {
  const a = 1, b = aspect;
  const sf = Math.sin(p.tilt), cf = Math.cos(p.tilt);
  const D = TILT_D * b;
  const kAt = (v) => D / (D + v * sf);
  // NORMALISED ON THE NEAR EDGE, so tilting does not also resize.
  // Without this, winding the tilt up blows the page across the
  // screen and the operator chases it with the size control.
  const kn = Math.max(kAt(b), kAt(-b));
  const ct = Math.cos(p.rot), st = Math.sin(p.rot);
  // Display order: top-left, top-right, bottom-right, bottom-left.
  const pts = [[-a, b], [a, b], [a, -b], [-a, -b]];
  return pts.map(([u, v]) => {
    // TILT IS A REAL PERSPECTIVE, not a trapezoid drawn by eye: the
    // page is rotated about its own horizontal axis and projected, so
    // the far edge shortens by exactly as much as distance says it
    // should. A linear "squash the top" fake would put the middle
    // gridlines in the wrong place while the corners looked right.
    const k = kAt(v) / kn;
    const X = u * k, Y = v * cf * k;
    // Screen y runs down, so the rotated Y is subtracted.
    return { x: p.cx + p.s * (X * ct - Y * st),
             y: p.cy - p.s * (X * st + Y * ct) };
  });
}

// How short the far edge is against the near one, which is the thing
// the tilt control actually does and the only honest way to report
// it: the angle depends on a viewing distance nobody chose.
function foreshorten(tilt, aspect) {
  const q = quadFrom({ cx: 0, cy: 0, s: 1, rot: 0, tilt }, aspect);
  const e = (i, j) => Math.hypot(q[j].x - q[i].x, q[j].y - q[i].y);
  const top = e(0, 1), bot = e(3, 2);
  return top <= bot ? top / bot : bot / top;
}

// The controls that best reproduce an outline somebody dragged corner
// by corner -- for a calibration saved before the controls existed,
// and for going back to them after a hand nudge. It is an ESTIMATE and
// says so: the caller compares the quad it implies against the real
// one and only adopts it when they agree.
function paramsFromQuad(q, aspect) {
  if (!q || q.length !== 4) return null;
  const d = (i, j) => Math.hypot(q[j].x - q[i].x, q[j].y - q[i].y);
  const Lb = d(3, 2), Lt = d(0, 1);
  if (!(Lb > 1) || !(Lt > 0)) return null;
  // Spin comes off the bottom edge, which is the one the page's own
  // orientation is defined against.
  const rot = Math.atan2(-(q[2].y - q[3].y), q[2].x - q[3].x);
  // r = top/bottom = (D - b sinφ)/(D + b sinφ), with D = TILT_D·b, so
  // the half-height cancels and the tilt follows from the ratio alone.
  const r = Math.max(1e-4, Lt / Lb);
  let sf = (TILT_D * (1 - r)) / (1 + r);
  sf = Math.max(-0.9999, Math.min(0.9999, sf));
  const tilt = Math.asin(sf);
  // Size from the same outline at unit scale, rather than by
  // re-deriving the projection by hand -- one definition of the
  // placement, used forwards and backwards.
  const unit = quadFrom({ cx: 0, cy: 0, s: 1, rot, tilt }, aspect);
  const ub = Math.hypot(unit[2].x - unit[3].x, unit[2].y - unit[3].y);
  if (!(ub > 1e-9)) return null;
  const s = Lb / ub;
  // Translation last, as the shift that best lines the two outlines
  // up -- a least-squares fit once everything else is fixed.
  const base = quadFrom({ cx: 0, cy: 0, s, rot, tilt }, aspect);
  let dx = 0, dy = 0;
  for (let i = 0; i < 4; i++) { dx += q[i].x - base[i].x; dy += q[i].y - base[i].y; }
  return { cx: dx / 4, cy: dy / 4, s, rot, tilt };
}


// One control: a name, a nudge either way, and a slider for the rest.
// The nudges matter more than the slider -- the last of this job is
// moving something a pixel, and a slider cannot be trusted to.
function Ctl({ label, value, min, max, step, onChange, onLess, onMore,
               lessTip, moreTip, extra }) {
  return (
    <>
      <span className="tiny upper muted">{label}</span>
      <button type="button" className="ghost small" title={lessTip}
              style={{ width: 28, padding: "1px 0" }}
              onClick={onLess}>−</button>
      <input type="range" min={min} max={max} step={step} value={value}
             style={{ width: "100%" }}
             onChange={(e) => onChange(parseFloat(e.target.value))} />
      <button type="button" className="ghost small" title={moreTip}
              style={{ width: 28, padding: "1px 0" }}
              onClick={onMore}>+</button>
      {extra || <span />}
    </>
  );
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
  // MOVE, SIZE, ROTATE, TILT -- and nothing else, so the printed
  // proportions cannot be lost. The outline is computed from these.
  const [params, setParams] = useState(null);
  // A corner moved by hand. It buys the last bit of fit that five
  // freedoms cannot reach -- a camera off to one side sees the page
  // turned about its upright as well as tilted -- at the price of the
  // guarantee, so it is a deliberate departure and the screen says so.
  const [freeQuad, setFreeQuad] = useState(null);
  const [drag, setDrag] = useState(null);     // corner index, or "move"
  const [moveFrom, setMoveFrom] = useState(null);
  const [overlay, setOverlay] = useState(0.6);
  const [pin, setPin] = useState(null);       // frame px of the flag
  const [markPin, setMarkPin] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [result, setResult] = useState(null);
  // ── POINT-PAIR MODE ──────────────────────────────────────────────
  // Click a spot on the frame and the same spot on the book; the fit is
  // solved from the pairs (least squares from the fifth). `book` points
  // are in TRUE book pixels whichever way the page is shown.
  const [mode, setMode] = useState("fit");          // "fit" | "pairs"
  const [pairs, setPairs] = useState([]);           // [{frame, book}]
  const [pend, setPend] = useState({});             // half a pair
  const bookRef = useRef(null);

  // The TeeVision green map shipped with the app (grid = 1 yard, like
  // the printed book). Fetched into a File so it uploads like any page.
  async function useTeeVisionMap() {
    try {
      const r = await fetch(
        `${import.meta.env.BASE_URL}green-maps/teevision-green-map.png`);
      if (!r.ok) throw new Error(String(r.status));
      const f = new File([await r.blob()], "teevision-green-map.png",
                         { type: "image/png" });
      setBookFile(f);
      setGrid(null);
      setBookUrl(URL.createObjectURL(f));
    } catch (e) {
      setErr?.("could not load the TeeVision map: " + (e?.message || e));
    }
  }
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
        // THE CONTROLS ARE WHAT WAS SAVED, so they come back exactly.
        // A calibration stored before the controls existed has only
        // corners; those are restored as a hand-placed outline and the
        // screen offers to fit the controls to them.
        if (Array.isArray(b?.pairs) && b.pairs.length) {
          setPairs(b.pairs);
          setMode("pairs");
        }
        if (b?.params && Number.isFinite(b.params.s)) {
          setParams(b.params);
        } else if (Array.isArray(b?.corners) && b.corners.length === 4) {
          setFreeQuad(b.corners.map(([x, y]) => ({ x, y })));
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

  // The page's printed shape, which every control preserves.
  const aspect = bookDims ? bookDims.h / bookDims.w : 1;
  const quad = freeQuad
    || (params && bookDims ? quadFrom(params, aspect) : null);

  // Lay the book down in the middle of the frame to start with. Not a
  // guess at the answer -- somewhere to take hold of it.
  function resetParams() {
    const d = frameRef.current;
    if (!d?.naturalWidth) return;
    setFreeQuad(null);
    setParams({ cx: d.naturalWidth / 2, cy: d.naturalHeight / 2,
                s: d.naturalWidth * 0.3, rot: 0, tilt: 0 });
  }

  // Back to the controls from a hand-moved corner. The estimate is
  // adopted only when it REPRODUCES the outline on screen -- within a
  // few pixels -- because a quad no camera could have made is not
  // something five honest controls can represent, and quietly
  // replacing it with the nearest thing they can would move the
  // calibration without saying so.
  function backToControls() {
    if (!freeQuad || !bookDims) return false;
    const est = paramsFromQuad(freeQuad, aspect);
    if (!est) return false;
    const got = quadFrom(est, aspect);
    const off = Math.max(...freeQuad.map(
      (q, i) => Math.hypot(q.x - got[i].x, q.y - got[i].y)));
    if (off > Math.max(4, (frameDims?.w || 1000) * 0.006)) return false;
    setParams(est);
    setFreeQuad(null);
    return true;
  }

  const HFit = (quad && bookDims)
    ? homographyFrom(bookCorners().map((c, i) => ({ from: c, to: quad[i] })))
    : null;
  // The pairs' fit, book -> frame, and its inverse for feet errors.
  const pairH = pairs.length >= 4
    ? homographyFrom(pairs.map((q) => ({ from: q.book, to: q.frame })))
    : null;
  const pairHInv = pairs.length >= 4
    ? homographyFrom(pairs.map((q) => ({ from: q.frame, to: q.book })))
    : null;
  const H = mode === "pairs" ? pairH : HFit;
  // How far each pair sits from the fit, in feet on the green. With four
  // pairs the fit is exact, so there is nothing to judge by yet.
  // LEAVE ONE OUT: each pair is judged against a fit made from the OTHERS,
  // so one mis-click shows up on itself instead of bending every pair a
  // little. Needs five pairs, so the other four still make a fit.
  const pairErr = pairs.map((q, i) => {
    if (pairs.length < 5) return null;
    const Hi = homographyFrom(pairs.filter((_, j) => j !== i)
      .map((o) => ({ from: o.frame, to: o.book })));
    if (!Hi) return null;
    const b = apply(Hi, q.frame);
    const px = Math.hypot(b.x - q.book.x, b.y - q.book.y);
    return { px, ft: scaleReady ? px * feetPerPx : null };
  });
  const rmsFt = (() => {
    const v = pairErr.filter((e) => e && e.ft != null).map((e) => e.ft);
    return v.length ? Math.sqrt(v.reduce((a, c) => a + c * c, 0) / v.length)
                    : null;
  })();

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
    if (drag === "move") {
      // MOVE KEEPS EVERYTHING ELSE. Sliding the page across the frame
      // is the one adjustment that cannot change its shape, so it is
      // a change of anchor and not of outline.
      if (!moveFrom) return;
      setParams((v) => (v ? { ...v, cx: moveFrom.cx + (pt.x - moveFrom.x),
                              cy: moveFrom.cy + (pt.y - moveFrom.y) } : v));
      return;
    }
    const base = quad;
    if (!base) return;
    setFreeQuad(base.map((v, i) => (i === drag ? pt : v)));
  }

  function startMove(e) {
    if (mode !== "fit" || markPin || !params || freeQuad) return;
    const pt = frameXY(e);
    if (!pt) return;
    // Capture, so a quick drag that outruns the pointer and leaves
    // the picture keeps moving the page instead of stopping dead at
    // the edge.
    e.preventDefault();
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch { /* old browser */ }
    setMoveFrom({ x: pt.x, y: pt.y, cx: params.cx, cy: params.cy });
    setDrag("move");
  }

  const scaleBy = (f) => setParams((v) => (v ? {
    ...v, s: Math.max(SIZE_MIN, Math.min(SIZE_MAX, v.s * f)) } : v));
  const bump = (k, by, lo, hi) => setParams(
    (v) => (v ? { ...v, [k]: Math.max(lo, Math.min(hi, v[k] + by)) } : v));
  // Nudged in the same sine the slider runs in, so one press is the
  // same amount of tilt wherever the slider happens to be.
  const bumpTilt = (by) => setParams((v) => (v ? {
    ...v,
    tilt: Math.asin(Math.max(-0.9999, Math.min(0.9999, Math.sin(v.tilt) + by))),
  } : v));

  function onFrameClick(e) {
    const pt = frameXY(e);
    if (!pt) return;
    if (markPin) { setPin(pt); setMarkPin(false); return; }
    if (mode !== "pairs") return;
    if (pend.book) {
      setPairs((v) => [...v, { frame: pt, book: pend.book }]);
      setPend({});
    } else {
      setPend({ frame: pt });
    }
  }

  // A click on the book as shown, turned back into TRUE book pixels.
  function onBookClick(e) {
    if (mode !== "pairs" || !bookDims) return;
    const r = e.currentTarget.getBoundingClientRect();
    let nx = (e.clientX - r.left) / r.width;
    let ny = (e.clientY - r.top) / r.height;
    if (turned) { nx = 1 - nx; ny = 1 - ny; }
    const pt = { x: nx * bookDims.w, y: ny * bookDims.h };
    if (pend.frame) {
      setPairs((v) => [...v, { frame: pend.frame, book: pt }]);
      setPend({});
    } else {
      setPend({ book: pt });
    }
  }

  async function save() {
    setErr(null);
    setBusy(true);
    try {
      const corners = bookCorners();
      const usePairs = mode === "pairs";
      if (usePairs && !pairH) throw new Error("need at least four pairs");
      // In pairs mode the points sent are the clicked pairs themselves;
      // the outline corners are where that fit puts the page's corners,
      // stored so the page reopens in place.
      const outline = usePairs ? corners.map((c) => apply(pairH, c)) : quad;
      const world = (usePairs ? pairs.map((q) => q.book) : corners).map((c) => {
        const w = toFeet(c);
        return [w.X, w.Y];
      });
      const image = usePairs
        ? pairs.map((q) => [Math.round(q.frame.x), Math.round(q.frame.y)])
        : quad.map((p) => [Math.round(p.x), Math.round(p.y)]);
      const cornersOut = outline.map((p) => [Math.round(p.x), Math.round(p.y)]);
      // THE FLAG COMES BACK THROUGH THE SAME MATRIX. The operator
      // clicks it on the frame; where that lands on the green is the
      // fit's own answer, so the pin cannot disagree with the
      // calibration it is stored beside.
      let pinOut = null;
      if (pin) {
        const Hi = usePairs ? pairHInv : homographyFrom(corners.map((c, i) =>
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
          corners: cornersOut,
          pairs: usePairs ? pairs : null,
          // THE CONTROLS THEMSELVES, so reopening restores the page
          // exactly where it was placed rather than re-deriving it
          // from four rounded corners. Null when a corner was moved by
          // hand, because then the controls genuinely do not describe
          // what is on screen and storing a near-miss would reopen on
          // a different outline from the one that was saved.
          params: (freeQuad || usePairs) ? null : params,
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
               ? "This is where you left the page. Nudge it with the "
                 + "controls if a distance has been reading long or short, "
                 + "then save."
               : "Move, size, rotate and tilt the page until its outline "
                 + "lies on the real green. The printed shape never "
                 + "changes — you are placing it, not stretching it — so "
                 + "get the outline right and everything inside it is "
                 + "right too.")}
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
        {!bookUrl && !loadingStored && (
          <button type="button" className="ghost small"
                  style={{ width: "auto", marginTop: 6 }}
                  onClick={useTeeVisionMap}>use the TeeVision green map</button>
        )}
        {loadingStored && (
          <p className="small muted">Looking for this camera's page…</p>
        )}

        {bookUrl && (
          <div className="row" style={{ gap: 8, margin: "6px 0",
                                        alignItems: "center",
                                        flexWrap: "wrap" }}>
            <button type="button" style={{ width: "auto" }}
                    className={mode === "pairs" ? "small" : "ghost small"}
                    onClick={() => { setMode("pairs"); setMarkPin(false); }}>
              click matching points
            </button>
            <button type="button" style={{ width: "auto" }}
                    className={mode === "fit" ? "small" : "ghost small"}
                    onClick={() => setMode("fit")}>
              place the outline
            </button>
            {mode === "pairs" && (
              <span className="tiny muted">
                click a spot on the frame, then the same spot on the book
                (or the other way round). Four pairs make a fit; six or more
                let it check itself.
              </span>
            )}
          </div>
        )}

        {bookUrl && (
          <div className="row" style={{ gap: 14, alignItems: "flex-start",
                                        flexWrap: "wrap" }}>
            {/* THE FRAME IS THE WHOLE JOB NOW. The book beside it is a
                reference to glance at, not half the work. */}
            <div style={{ flex: "3 1 640px", minWidth: 380 }}>
              <div className="tiny upper muted">
                Camera frame — drag the page, or a corner to fine-tune
              </div>
              <div style={{ position: "relative", display: "inline-block",
                            maxWidth: "100%", padding: 46, margin: -46 }}
                   onPointerMove={onPaneMove}
                   onPointerUp={() => setDrag(null)}
                   onPointerLeave={() => setDrag(null)}>
                {/* draggable={false} IS THE WHOLE REASON DRAGGING
                    WORKS. An <img> starts a native HTML5 drag on
                    pointerdown -- the ghost-image kind, for dropping
                    pictures into other windows -- and the browser
                    cancels the pointer stream when it does, so
                    pointerdown arrived and not one pointermove ever
                    followed. Nothing in the handlers was wrong, which
                    is why it read as the controls being dead. */}
                <img ref={frameRef} src={frameSrc} alt="green camera frame"
                     draggable={false}
                     onClick={onFrameClick}
                     onPointerDown={startMove}
                     onLoad={(e) => {
                       setDisp({ w: e.currentTarget.clientWidth,
                                 h: e.currentTarget.clientHeight });
                       if (!params && !freeQuad) resetParams();
                     }}
                     style={{ maxWidth: "100%", display: "block",
                              touchAction: "none",
                              cursor: (markPin || mode === "pairs")
                                ? "crosshair"
                                : (freeQuad ? "default" : "grab") }} />
                {/* Clipped to the picture: the book may hang over the
                    edge mid-drag and the pane must not grow. */}
                <div style={{ position: "absolute", inset: 46,
                              overflow: "hidden", pointerEvents: "none" }}>
                  {H && overlay > 0 && bookDims && (
                    <img src={bookUrl} alt="" draggable={false}
                         style={{
                           position: "absolute", left: 0, top: 0,
                           width: `${bookDims.w}px`,
                           height: `${bookDims.h}px`,
                           maxWidth: "none",
                           transformOrigin: "0 0",
                           transform: `scale(${scale}) ${cssMatrix(H)}`,
                           opacity: overlay,
                           // PLAIN OPACITY, not a blend mode. "screen"
                           // over a 2000 px page under a 3D matrix
                           // left rectangular patches of the overlay
                           // unpainted -- the compositor tiling a
                           // layer it could not keep whole -- which
                           // reads as a hole in the green.
                           willChange: "transform",
                         }} />
                  )}
                </div>
                {/* Handles sit outside that clip so they can be taken
                    past the edge of the frame, which is where a green
                    seen from behind puts its far corners. */}
                <div style={{ position: "absolute", inset: 46,
                              pointerEvents: "none" }}>
                  {mode === "fit" && quad && frameDims && quad.map((pt, i) => {
                    // ── TETHERED TO THE PICTURE ───────────────────
                    //
                    // A strong tilt throws the far corners a long way
                    // out -- that is what perspective does -- and
                    // drawn where they really are they landed on top
                    // of the sliders halfway down the dialog. Held
                    // just outside the frame instead, and coloured
                    // differently so it is plain the real corner is
                    // further out than the chip.
                    const out = pt.x < -20 || pt.y < -20
                      || pt.x > frameDims.w + 20 || pt.y > frameDims.h + 20;
                    const cx = Math.max(-20, Math.min(frameDims.w + 20, pt.x));
                    const cy = Math.max(-20, Math.min(frameDims.h + 20, pt.y));
                    return (
                    <span key={i}
                          title={out ? "this corner is off the picture — "
                                     + "the chip is held at the edge" : undefined}
                          onPointerDown={(e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            setDrag(i);
                          }}
                          style={{
                            position: "absolute",
                            left: pct(cx, frameDims.w),
                            top: pct(cy, frameDims.h),
                            transform: "translate(-50%,-50%)",
                            padding: "2px 7px", borderRadius: 11,
                            background: drag === i ? "#2563eb"
                              : (out ? "rgba(100,116,139,0.85)"
                                     : "rgba(37,99,235,0.85)"),
                            color: "#fff", fontSize: 11, fontWeight: 700,
                            border: "2px solid #fff", cursor: "grab",
                            whiteSpace: "nowrap", touchAction: "none",
                            pointerEvents: "auto", userSelect: "none",
                            boxShadow: "0 0 6px rgba(0,0,0,0.6)",
                          }}>{CORNER[i]}</span>);
                  })}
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
                  {mode === "pairs" && frameDims && [
                    ...pairs.map((q, i) => ({ pt: q.frame, n: i + 1,
                      bad: pairErr[i] && pairErr[i].ft != null
                        && pairErr[i].ft > 1.5 })),
                    ...(pend.frame ? [{ pt: pend.frame, n: "?" }] : []),
                  ].map((m, i) => (
                    <span key={"pf" + i} style={{
                      position: "absolute",
                      left: pct(m.pt.x, frameDims.w),
                      top: pct(m.pt.y, frameDims.h),
                      transform: "translate(-50%,-50%)",
                      minWidth: 18, height: 18, borderRadius: 9,
                      textAlign: "center", lineHeight: "18px",
                      fontSize: 11, fontWeight: 700, color: "#fff",
                      background: m.bad ? "#dc2626"
                        : (m.n === "?" ? "#f59e0b" : "#0f766e"),
                      border: "2px solid #fff",
                      boxShadow: "0 0 6px rgba(0,0,0,0.6)",
                    }}>{m.n}</span>
                  ))}
                </div>
              </div>
            </div>

            <div style={{ flex: "1 1 230px", minWidth: 200 }}>
              <div className="tiny upper muted">The book</div>
              <div style={{ position: "relative" }}>
                <img ref={bookRef} src={bookUrl} alt="yardage book"
                     draggable={false}
                     onClick={onBookClick}
                     onLoad={(e) => {
                       try { setGrid(gridFeetPerPx(e.currentTarget)); }
                       catch { setGrid(null); }
                     }}
                     style={{ maxWidth: "100%", display: "block",
                              cursor: mode === "pairs" ? "crosshair" : "default",
                              transform: turned ? "rotate(180deg)" : "none" }} />
                {mode === "pairs" && bookDims && [
                  ...pairs.map((q, i) => ({ pt: q.book, n: i + 1 })),
                  ...(pend.book ? [{ pt: pend.book, n: "?" }] : []),
                ].map((m, i) => {
                  const fx = m.pt.x / bookDims.w, fy = m.pt.y / bookDims.h;
                  return (
                    <span key={"pb" + i} style={{
                      position: "absolute", pointerEvents: "none",
                      left: `${(turned ? 1 - fx : fx) * 100}%`,
                      top: `${(turned ? 1 - fy : fy) * 100}%`,
                      transform: "translate(-50%,-50%)",
                      minWidth: 18, height: 18, borderRadius: 9,
                      textAlign: "center", lineHeight: "18px",
                      fontSize: 11, fontWeight: 700, color: "#fff",
                      background: m.n === "?" ? "#f59e0b" : "#0f766e",
                      border: "2px solid #fff",
                      boxShadow: "0 0 6px rgba(0,0,0,0.6)",
                    }}>{m.n}</span>
                  );
                })}
              </div>
            </div>
          </div>
        )}

        {bookUrl && mode === "pairs" && (
          <div style={{ marginTop: 10, maxWidth: 640 }}>
            <div className="row" style={{ gap: 8, alignItems: "center",
                                          flexWrap: "wrap" }}>
              <b className="small">{pairs.length} pair{pairs.length === 1 ? "" : "s"}</b>
              {pend.frame && <span className="tiny" style={{ color: "#fbbf24" }}>
                now click the same spot on the book</span>}
              {pend.book && <span className="tiny" style={{ color: "#fbbf24" }}>
                now click the same spot on the frame</span>}
              {!pend.frame && !pend.book && pairs.length < 4 && (
                <span className="tiny muted">
                  {4 - pairs.length} more to get a fit</span>)}
              {pairH && rmsFt != null && (
                <span className="tiny" style={{
                  color: rmsFt > 1.5 ? "#f87171" : "#3ee37a" }}>
                  each point sits within {rmsFt.toFixed(1)} ft (rms) of where the others put it</span>)}
              {pairH && pairs.length === 4 && (
                <span className="tiny muted">
                  exactly fitted — add more pairs to check it</span>)}
              <button type="button" className="ghost small"
                      style={{ width: "auto" }}
                      disabled={!pairs.length && !pend.frame && !pend.book}
                      onClick={() => {
                        if (pend.frame || pend.book) setPend({});
                        else setPairs((v) => v.slice(0, -1));
                      }}>undo</button>
              <button type="button" className="ghost small"
                      style={{ width: "auto" }}
                      disabled={!pairs.length}
                      onClick={() => { setPairs([]); setPend({}); }}>
                clear all</button>
            </div>
            {pairs.map((q, i) => {
              const e = pairErr[i];
              const bad = e && e.ft != null && e.ft > 1.5;
              return (
                <div key={i} className="row tiny" style={{
                  gap: 10, alignItems: "center", padding: "2px 0",
                  color: bad ? "#f87171" : undefined }}>
                  <span style={{ width: 22 }}>#{i + 1}</span>
                  <span className="muted">
                    frame {Math.round(q.frame.x)},{Math.round(q.frame.y)}
                  </span>
                  <span>{e && e.ft != null
                    ? `off by ${e.ft.toFixed(1)} ft` : "—"}</span>
                  {bad && <span>check this one</span>}
                  <button type="button" className="ghost small"
                          style={{ width: "auto", padding: "0 6px" }}
                          onClick={() => setPairs((v) =>
                            v.filter((_, j) => j !== i))}>remove</button>
                </div>
              );
            })}
          </div>
        )}

        {/* ── THE FOUR CONTROLS ────────────────────────────────────
            Move, size, rotate, tilt. Between them they are every way a
            real camera can see a real page, and they are the only ways
            -- which is the point: the printed proportions cannot be
            lost, only placed. */}
        {bookUrl && mode === "fit" && params && !freeQuad && (
          <div style={{
            display: "grid", gap: "4px 10px", marginTop: 10,
            gridTemplateColumns: "auto auto 1fr auto auto",
            alignItems: "center", maxWidth: 640,
          }}>
            <Ctl label="across" onLess={() => bump("cx", -8, -1e5, 1e5)}
                 onMore={() => bump("cx", 8, -1e5, 1e5)}
                 lessTip="left" moreTip="right"
                 value={params.cx} min={-(frameDims?.w || 1920) * 1.5}
                 max={(frameDims?.w || 1920) * 2.5}
                 step={1} onChange={(v) => setParams((q) => ({ ...q, cx: v }))}
                 extra={
                   <span className="tiny muted">
                     or just drag the picture
                   </span>} />
            <Ctl label="up/down" onLess={() => bump("cy", -8, -1e5, 1e5)}
                 onMore={() => bump("cy", 8, -1e5, 1e5)}
                 lessTip="up" moreTip="down"
                 value={params.cy} min={-(frameDims?.h || 1080) * 1.5}
                 max={(frameDims?.h || 1080) * 2.5}
                 step={1} onChange={(v) => setParams((q) => ({ ...q, cy: v }))} />
            {/* ── SIZE RUNS IN RATIOS, NOT IN PIXELS ────────────
                Two reasons, and the second is why the slider ran out.
                A page tilted until its far edge is a tenth of its
                near one shows only a sliver of itself across the
                picture, so matching a green can want the page several
                times wider than the frame -- a bar that stopped at
                one and a half frame-widths simply could not get
                there. And a fixed step in pixels is a huge jump when
                the page is small and nothing at all when it is large;
                a fixed step in RATIO is the same visible change
                wherever you are on the bar. */}
            <Ctl label="size" onLess={() => scaleBy(1 / 1.03)}
                 onMore={() => scaleBy(1.03)}
                 lessTip="smaller" moreTip="bigger"
                 value={Math.log(Math.max(SIZE_MIN, params.s))}
                 min={Math.log(SIZE_MIN)}
                 max={Math.log((frameDims?.w || 1920) * 25)}
                 step={0.002}
                 onChange={(v) => setParams((q) => ({ ...q, s: Math.exp(v) }))}
                 extra={<span className="tiny muted">
                   near edge {(frameDims?.w
                     ? (2 * params.s / frameDims.w) : 0).toFixed(1)}× the
                   {" picture"}</span>} />
            <Ctl label="rotate" onLess={() => bump("rot", -0.0087, -3.2, 3.2)}
                 onMore={() => bump("rot", 0.0087, -3.2, 3.2)}
                 lessTip="anticlockwise" moreTip="clockwise"
                 value={params.rot} min={-3.14159} max={3.14159} step={0.002}
                 onChange={(v) => setParams((q) => ({ ...q, rot: v }))}
                 extra={<span className="tiny muted">
                   {(params.rot * 180 / Math.PI).toFixed(1)}°</span>} />
            {/* TILT IS A REAL PERSPECTIVE, not a trapezoid: the page is
                turned about its own horizontal axis and projected, so
                the gridlines bunch up toward the far edge the way the
                real ones do. Square-on is 0; the far edge shortens as
                it goes up. */}
            {/* ── THE SLIDER IS NOT THE ANGLE ───────────────────
                Angle is the wrong handle to give somebody. Most of
                the foreshortening arrives in the first thirty
                degrees and the rest of the sweep does almost
                nothing, so two thirds of the travel was wasted and
                the end of it still was not enough. Sliding in the
                SINE spreads the effect evenly across the bar, and
                the readout says the thing being adjusted: how short
                the far edge is against the near one. */}
            <Ctl label="tilt" onLess={() => bumpTilt(-0.01)}
                 onMore={() => bumpTilt(0.01)}
                 lessTip="lay it flatter" moreTip="tip it further away"
                 value={Math.sin(params.tilt)} min={-0.9999} max={0.9999}
                 step={0.001}
                 onChange={(v) => setParams((q) => ({ ...q, tilt: Math.asin(v) }))}
                 extra={<span className="tiny muted">
                   far edge {Math.round(foreshorten(params.tilt, aspect) * 100)}%
                   {" of near"}</span>} />
          </div>
        )}

        {/* A CORNER HAS BEEN MOVED BY HAND, so the outline is no longer
            something the four controls can describe. Said plainly, with
            the way back -- and the way back refuses itself rather than
            silently moving the calibration to the nearest shape it can
            represent. */}
        {bookUrl && mode === "fit" && freeQuad && (
          <div className="row" style={{ gap: 8, marginTop: 10,
                                        alignItems: "center",
                                        flexWrap: "wrap" }}>
            <span className="tiny" style={{ color: "#fbbf24" }}>
              ⚑ a corner has been moved by hand — the outline is free-form
              now, so the controls are off
            </span>
            <button className="ghost small" style={{ width: "auto" }}
                    onClick={() => {
                      if (!backToControls()) {
                        setErr("The controls cannot reproduce that outline "
                               + "— its corners are further out of shape "
                               + "than a camera could make them. Press "
                               + "'start again' to go back to a placed "
                               + "page, or keep the hand-moved corners.");
                      } else { setErr(null); }
                    }}>use the controls again</button>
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
                    onClick={resetParams}>start again</button>
            <button type="button" className="ghost small"
                    style={{ width: "auto" }}
                    onClick={useTeeVisionMap}>use the TeeVision map</button>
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
