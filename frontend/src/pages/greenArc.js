// THE FLIGHT, DRAWN FROM THE GREEN CAMERA.
//
// The tee view has had an arc tool for a while: plot what you can see,
// then drag a handle and the rest of the flight is drawn from the last
// plotted point. The green view had nothing, and the green view is
// where the shortage actually is -- the ball enters that frame small,
// fast and against the sky, so a descent chain is routinely three or
// four dots where the tee side has forty.
//
// WHAT THIS IS NOT. It is not an extender. Nothing here runs on its
// own, nothing fills a gap because a gap exists, and no produce calls
// it: an operator places two anchors and drags a third, and the curve
// is theirs the same way a plotted dot is theirs. That distinction is
// the whole reason the tee's arc tool is allowed to live beside "never
// extend a tracer past its last point" -- the rule is about the
// RENDERER inventing flight, not about the operator drawing it.
//
// THE TWO ANCHORS, and why they are the ones they are:
//
//   FROM  where the golfer is hitting from, in green-camera pixels.
//         A fact about the hole, not the swing -- the tee box does not
//         move between shots -- so it is marked once and kept, like
//         the flagstick beside it.
//
//   TO    the FIRST plotted descent point. Not the landing: the arc's
//         job is to arrive where the real measurement starts, so that
//         the drawn part ends exactly where the seen part begins and
//         the two read as one flight.
//
// Everything is in green-camera pixels and green-camera frames. The
// caller owns the frame numbers; this owns the shape.

// HOW THE BALL IS TRAVELLING WHERE THE DRAWING STOPS.
//
// Taken over several points rather than two, because consecutive
// descent dots are a few pixels apart and a single pair is mostly the
// operator's hand. Returns null when there is no chain to read -- one
// point is a position, not a direction, and guessing one would put a
// kink in the join and call it physics.
export function descentHeading(points, span = 4) {
  const pts = (points || [])
    .filter((p) => p && Number.isFinite(p.frame)
                   && Number.isFinite(p.x) && Number.isFinite(p.y))
    .sort((a, b) => a.frame - b.frame);
  if (pts.length < 2) return null;
  const a = pts[0];
  const b = pts[Math.min(span, pts.length - 1)];
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len = Math.hypot(dx, dy);
  if (!len) return null;
  return { x: dx / len, y: dy / len };
}

// HOW FAST THE BALL IS ACTUALLY MOVING WHERE THE DRAWING STOPS.
//
// Pixels per frame, read off the measured descent at the join. This
// is the number the drawn part has to match: a drawn ball that
// arrives slower than the measured one carries on at a different
// speed the instant the drawing hands over, and the eye reads that
// as the tracer stalling.
//
// Taken over several points for the same reason `descentHeading` is:
// consecutive dots are a few pixels apart and a single pair is mostly
// the operator's hand. Null when there is no chain to read.
export function descentSpeed(points, span = 4) {
  const pts = (points || [])
    .filter((p) => p && Number.isFinite(p.frame)
                   && Number.isFinite(p.x) && Number.isFinite(p.y))
    .sort((a, b) => a.frame - b.frame);
  if (pts.length < 2) return null;
  const a = pts[0];
  const b = pts[Math.min(span, pts.length - 1)];
  const df = b.frame - a.frame;
  if (!(df > 0)) return null;
  const d = Math.hypot(b.x - a.x, b.y - a.y);
  return d > 0 ? d / df : null;
}

// HOW FAST THAT SPEED IS CHANGING, in pixels per frame per frame.
//
// A BALL FALLING IS GETTING FASTER, and the walk back up the arc has
// to know it. Stepping back from the join at the join's own speed
// uses the quickest the ball ever moves for every frame of the
// drawing, so the reach overshoots badly: on #2159 a one-second
// drawing ran all the way back to the tee and the comet "originated
// from the tee and landed in less than 2 seconds".
//
// Measured off the chain's own two halves rather than assumed. A
// descent is short, so this is a coarse number -- but it is the
// difference between a reach that is roughly right and one that is
// three times too long, and it is real data either way.
//
// Positive means speeding up (the normal case). Null when there is
// not enough chain to see it.
export function descentAccel(points, minPoints = 6) {
  const pts = (points || [])
    .filter((p) => p && Number.isFinite(p.frame)
                   && Number.isFinite(p.x) && Number.isFinite(p.y))
    .sort((a, b) => a.frame - b.frame);
  if (pts.length < minPoints) return null;
  const mid = Math.floor(pts.length / 2);
  const leg = (a, b) => {
    const df = b.frame - a.frame;
    return df > 0 ? Math.hypot(b.x - a.x, b.y - a.y) / df : null;
  };
  const v1 = leg(pts[0], pts[mid]);
  const v2 = leg(pts[mid], pts[pts.length - 1]);
  if (v1 === null || v2 === null) return null;
  // The two legs' speeds sit at their own midpoints in time, so the
  // gap between those is what the change is spread over.
  const t1 = (pts[0].frame + pts[mid].frame) / 2;
  const t2 = (pts[mid].frame + pts[pts.length - 1].frame) / 2;
  const dt = t2 - t1;
  return dt > 0 ? (v2 - v1) / dt : null;
}

// HOW LONG A DRAWN DESCENT MAY LAST, in seconds.
//
// "If the ball is descending straight from off the top of the frame,
// the descent won't take more than 1 second (60 frames). That would
// be the max."
//
// A backstop under the speed above, not a substitute for it: where
// the chain is too short to read a speed from, this is all there is.
export const MAX_DRAWN_DESCENT_SEC = 1.0;

// HOW MUCH OF A DRAWN ARC HAS TO BE DESCENT before the comet is held
// back to it.
//
// Measured against the ARC and not against the ball, which is the
// whole point: a faster measured descent reaches further back, so a
// threshold in ball-frames would raise itself exactly when the
// overrun is worst and switch the cap off on the shots that need it.
// The question "does this arc have a descent of its own" is a
// question about the arc.
//
// #2175's is a 287px near-straight run up to a join the ball was
// first seen close to the top of its flight at: 29px of it is below
// the crest, 10%, and there is no descent there to hold anything
// back to. #2223's is a 816px arc with 507px below the crest, 62% --
// it climbs, crests and falls, and drawing all of it is the entire
// ball flight in under a second.
export const APEX_CAP_MIN_SHARE = 0.15;

// THE CURVE: a quadratic through the apex handle.
//
// Lifted from the tee side unchanged, deliberately. A quadratic
// Bezier passes NEAR its control point and not through it, so an apex
// handle used as the control point is one the curve never reaches --
// the operator drags it to the treeline and the ball tops out half
// way there. Solving the control point backwards from the midpoint
// puts the curve ON the handle at t=0.5, so "apex" means what it
// says, and it means the same thing on both cameras.
export function arcAt(from, to, apex, t) {
  const cx = 2 * apex.x - (from.x + to.x) / 2;
  const cy = 2 * apex.y - (from.y + to.y) / 2;
  const u = 1 - t;
  return {
    x: u * u * from.x + 2 * u * t * cx + t * t * to.x,
    y: u * u * from.y + 2 * u * t * cy + t * t * to.y,
  };
}

// THE FALLBACK SHAPE: half way along, a quarter of the way up. Not a
// measurement -- nothing here measured anything -- but it is the shape
// of a struck golf ball rather than a straight line. Used when there
// is no heading to match.
export function liftedApex(from, to) {
  if (!from || !to) return null;
  const chord = Math.hypot(to.x - from.x, to.y - from.y) || 1;
  return { x: Math.round((from.x + to.x) / 2),
           y: Math.round((from.y + to.y) / 2 - chord * 0.28) };
}

// THE SHAPE THAT ARRIVES THE WAY THE BALL IS ALREADY FALLING.
//
// A default apex that merely looks like a golf shot still meets the
// plotted descent at whatever angle it happens to -- and a drawn flight
// that joins a measured one with a visible corner in it reads as a
// mistake, because it is one. The tangent of this curve at `to` runs
// along (to - control), so putting the control point back up the
// descent's own heading makes the join straight.
//
// The operator can still drag the apex anywhere afterwards. This is
// where the handle STARTS, chosen so that most of the time it does not
// need dragging at all.
export function smoothApex(from, to, heading) {
  if (!from || !to) return null;
  if (!heading) return liftedApex(from, to);
  const chord = Math.hypot(to.x - from.x, to.y - from.y);
  if (!chord) return liftedApex(from, to);
  // Half a chord back along the heading. Shorter and the curve
  // straightens into the join; longer and it loops past it.
  const k = chord / 2;
  const cx = to.x - k * heading.x;
  const cy = to.y - k * heading.y;
  return { x: Math.round((cx + (from.x + to.x) / 2) / 2),
           y: Math.round((cy + (from.y + to.y) / 2) / 2) };
}

// ONE POINT PER FRAME, BACKWARDS FROM THE JOIN.
//
// The tee's arc runs forward from the last thing seen; this runs
// BACKWARD from the first thing seen, because that is the direction
// the missing footage is in. `to.frame` is the first plotted descent
// point and is left alone -- it is a measurement, and the drawing must
// not overwrite it.
//
// Time, not frame count, drives the curve. A quadratic Bezier in a
// uniform parameter IS a parabola, which is what a ball in flight
// does, so stepping t by real seconds puts the ball where it would
// have been rather than spreading it evenly along the line.
//
// `frameLo` is the first frame the green recording holds. An arc that
// wants to start before it is TOLD so, through `shortBy`, rather than
// quietly beginning in the middle of the flight -- the caller shows
// that, because an arc silently missing its first second looks exactly
// like an arc the operator asked to be that length.
export function greenArcFrames({ from, to, apex, fps, seconds,
                                 keepSeconds = null, speed = null,
                                 accel = null,
                                 maxSeconds = MAX_DRAWN_DESCENT_SEC,
                                 frameLo = 0 }) {
  const out = {
    points: {}, frames: [], apex: null,
    startFrame: null, keptFrom: null, drewFrom: null, shortBy: 0,
    speed: null, pacedBy: null, cappedAtMax: false,
    reachedPx: 0, ranOutOfCurve: false, tFrom: 0, why: null,
  };
  if (!from || !to) { out.why = "needs both a tee spot and a descent point"; return out; }
  if (!Number.isFinite(to.frame)) { out.why = "the descent point has no frame"; return out; }
  const f = Number(fps);
  if (!(f > 0)) { out.why = "the green camera's frame rate is not known"; return out; }
  const secs = Number(seconds);
  if (!(secs > 0)) { out.why = "no flight time to draw over"; return out; }
  const peak = apex || smoothApex(from, to, null);
  if (!peak) { out.why = "no apex"; return out; }

  const want = Math.round(secs * f);
  const wantStart = to.frame - want;
  const startFrame = Math.max(frameLo, wantStart);
  if (startFrame >= to.frame) {
    out.why = "there is no green footage before the descent begins";
    return out;
  }
  out.shortBy = Math.max(0, (startFrame - wantStart)) / f;
  out.startFrame = startFrame;
  out.apex = peak;
  // The span actually drawn, so t still reaches 1 exactly at the join
  // when the start has been clamped. Pacing it over the span it WANTED
  // would hand the join to t<1 and leave a step at the one place the
  // curve has to be continuous.
  const span = to.frame - startFrame;
  // ── HOW MUCH OF IT TO KEEP, WHICH IS NOT THE SAME QUESTION ──────
  //
  // The whole curve is the whole flight and that is the only shape
  // worth drawing: an arc fitted to the last second alone is a guess
  // about a fragment. But emitting all of it has a consequence the
  // operator did not ask for -- the produce anchors its cut to the
  // green camera on the EARLIEST point in this chain, so drawing four
  // seconds of flight moves the cut four seconds earlier and the tee
  // half all but disappears.
  //
  // That is exactly right for "an instant replay of a really good
  // shot that is all from the green view", and exactly wrong for "I
  // only got a few points of the descent and I want to draw it more".
  // Both were asked for in the same breath, so the shape comes from
  // the whole flight and the KEPT part is the operator's choice.
  //
  // `t` is still measured over the full span, so what is kept is the
  // real tail of the real flight rather than the same curve squeezed
  // into fewer frames.
  // ── HOW LONG IT RUNS, AND HOW FAR THAT REACHES ─────────────────
  //
  // These were one number and they are not one question.
  //
  // `keepSeconds` is how long the drawn part lasts ON THE CLIP, which
  // is what the panel has always said it is -- "the clip now cuts to
  // the green camera 1.5s before the ball comes into view". How far
  // back along the curve that reaches used to follow from the FLIGHT:
  // 1.5s of a 4.3s flight is 35% of the curve, drawn over 90 frames.
  //
  // That paces the drawn ball at the whole flight's average rate, and
  // on the GREEN camera that is badly wrong. The early flight happens
  // next to the tee, far away, and covers almost no screen distance,
  // so those frames crawl down the picture at a fraction of the speed
  // the measured descent arrives at. #2175 swing 1001: 90 drawn
  // points where the measured descent crosses the same sort of
  // distance in 23. "the descent flight that we draw is too slow."
  //
  // So the frames come from `keepSeconds` and the REACH comes from
  // the ball: walk back from the join at the speed the descent is
  // actually moving, and draw the piece of curve that covers.
  const keep = Number(keepSeconds);
  const v = Number(speed);
  const maxN = Math.max(2, Math.round(Number(maxSeconds) * f));
  let n = Math.round(keep > 0 ? keep * f : span);
  n = Math.max(2, Math.min(n, maxN, to.frame - frameLo));
  out.cappedAtMax = n >= maxN;
  out.speed = v > 0 ? v : null;

  let tFrom = 0;
  // The distance->t table and the slowing model, filled in by the
  // paced branch and read by the emit loop below. Null when there is
  // no measured speed to pace against.
  let backT = null, backD = null, speedBack = null, wantPx = 0;
  // ── A DESCENT COMET DOES NOT CLIMB ─────────────────────────────
  //
  // The walk back had ONE bound, the ball's speed, and nothing in it
  // said how much DESCENT there is to walk back through. On a shot
  // played toward the camera the arc is short on screen -- the ball
  // is coming at you, so it covers little picture -- while the
  // measured descent arrives fast, and `n` frames of that speed reach
  // back past the apex, past the tee spot, past the whole thing.
  // #2223: the comet left the tee, climbed, crested and landed inside
  // three quarters of a second. "the descent comet is still showing
  // the entire ball flight in 1s or less."
  //
  // So the reach stops at the arc's own highest point. Above it the
  // ball is CLIMBING, which is not a descent and is not this camera's
  // to show -- the tee view already drew that half, and a green comet
  // that flies up out of the golfer and over is showing the same
  // flight twice.
  //
  // Found rather than assumed: the apex HANDLE sits on the curve at
  // t = 0.5, but the curve's topmost point only lands there when the
  // two ends are level, and a tee spot well above or below the join
  // moves it. So the walk below watches `y` and stops where it turns.
  const tClock = (keep > 0 && secs > 0)
    ? Math.max(0, Math.min(1, 1 - keep / secs)) : 0;
  if (v > 0) {
    // HOW FAR BACK `n` FRAMES OF BALL REACHES. Walked rather than
    // solved: a quadratic's arc length has no closed form worth
    // having here, and stepping it finely is exact enough that the
    // answer lands on a pixel.
    // HOW FAR `n` FRAMES OF BALL REACHES, WITH THE BALL SLOWING AS
    // IT GOES BACK. `a` is how fast the descent is speeding up, so
    // k frames before the join the ball was moving `v - a*k`. Summed
    // rather than taken as a rectangle, which is what made the reach
    // overshoot to the tee.
    //
    // Floored at a third of the join speed: extrapolating a short
    // chain's acceleration far enough back gives zero and then
    // negative, and a ball that has stopped in mid-air is a worse
    // answer than a slow one.
    const a = Number(accel) > 0 ? Number(accel) : 0;
    speedBack = (k) => Math.max(v * 0.35, v - a * k);
    for (let k = 1; k <= n; k += 1) wantPx += speedBack(k);
    // THE WHOLE WALK IS KEPT, not just the frame it ended on.
    //
    // `wantPx` sized the reach from the ball's own slowing; the points
    // were then stepped LINEARLY in `t`, which is a different motion
    // altogether. A quadratic Bezier covers ground fastest near its
    // ends in a uniform `t`, so the drawn comet came out fast-slow-
    // fast: measured on #2175's shape, 11.2 px/frame at the start,
    // 7.3 across the middle and 13.0 into the join -- against a
    // measured descent arriving at 9.4. It outran the real ball at
    // both ends and stepped down 28% at the join.
    //
    // So the curve is sampled once into a distance->t table and each
    // frame is placed at the distance the BALL had reached by then.
    const STEPS = 512;
    let acc = 0;
    let prev = arcAt(from, to, peak, 1);
    tFrom = 0;
    backT = [1];
    backD = [0];
    // The highest the curve has got so far, walking back from the
    // join. A couple of pixels of slack so the turn is the curve's
    // and not a rounding step in the sampling.
    let minY = prev.y, tApex = null, dApex = 0;
    for (let i = 1; i <= STEPS; i += 1) {
      const t = 1 - i / STEPS;
      const q = arcAt(from, to, peak, t);
      acc += Math.hypot(q.x - prev.x, q.y - prev.y);
      prev = q;
      backT.push(t);
      backD.push(acc);
      // NOTED, NOT STOPPED ON. The table has to keep going past the
      // turn: the cap only applies when the descent below it is worth
      // showing, and where it is not the walk still needs the rest of
      // the curve to measure against.
      // NOTED, NOT STOPPED ON -- and the walk runs the WHOLE curve
      // rather than stopping at the reach, because the cap below is
      // judged against the arc's total length and a table that ended
      // early could not measure it.
      if (q.y < minY) minY = q.y;
      else if (q.y > minY + 2 && tApex === null) { tApex = t; dApex = acc; }
      if (acc >= wantPx && tFrom === 0) tFrom = t;
    }
    if (acc < wantPx) tFrom = 0;
    const totalPx = acc;
    out.pacedBy = "the measured descent";
    // ONLY WHERE THE CAP LEAVES A DESCENT WORTH SHOWING.
    //
    // Some drawn arcs barely turn over at all. #2175's is a 287px
    // near-straight run from the tee spot up to a join the ball was
    // first seen at, close to the top of its flight: the curve does
    // crest, 29px before the join, and capping there would trade a
    // picture with too much flight in it for a two-frame flicker --
    // worse, and for the sake of a hook nobody can see.
    //
    // The cap is for the arc that visibly climbs, crests and falls,
    // which is the one the complaint was about. Below a tenth of a
    // second of descent there is no such shape and the arc is drawn
    // as it was.
    if (tApex !== null && totalPx > 0
        && dApex >= totalPx * APEX_CAP_MIN_SHARE
        // ONLY EVER SHORTENS IT. A larger `t` is nearer the join, so
        // the cap applies exactly when the ball reached back PAST the
        // crest; on a ball that stopped short of it this would have
        // pulled the start further back and drawn MORE flight, which
        // is the fault, not the fix.
        && tApex > tFrom) {
      // THE BALL WANTED MORE DESCENT THAN THERE IS. Everything past
      // here is the climb, and it is not this camera's to draw.
      tFrom = tApex;
      out.cappedAtApex = true;
      out.pacedBy = "the measured descent, back to the arc's apex — "
        + "past that the ball is climbing, which the tee view drew";
    } else if (tFrom === 0) {
      // RAN OUT OF CURVE: the whole arc is shorter than `n` frames of
      // ball, and it never turned over -- a drawn flight that only
      // ever falls. This used to CUT `n` to the frames the arc could
      // feed at that speed, which is the wrong direction: it took the
      // one case where the drawing already covers too much ground and
      // gave it LESS time to do it in. #2223 at 32 px/frame came out
      // as the entire flight in 27 frames, 0.45s. The frames the
      // operator asked for are kept and the arc is paced to fill them.
      tFrom = 0;
      out.ranOutOfCurve = true;
    }

  } else {
    // NOTHING TO PACE AGAINST. One plotted point is a position, not a
    // speed, so this keeps the old reading -- a share of the flight --
    // now bounded, which it never was.
    tFrom = tClock;
    out.pacedBy = "the clock (no measured descent to read a speed from)";
  }
  out.tFrom = tFrom;

  const distAt = (t) => {
    if (!backT || backT.length < 2) return 0;
    for (let j = 1; j < backT.length; j += 1) {
      if (backT[j] <= t) {
        const t0 = backT[j - 1], t1 = backT[j];
        const w = t0 > t1 ? (t0 - t) / (t0 - t1) : 0;
        return backD[j - 1] + w * (backD[j] - backD[j - 1]);
      }
    }
    return backD[backD.length - 1];
  };
  const availPx = speedBack ? distAt(tFrom) : 0;
  // ── WHERE THE ARC LIMITS THE REACH, THE BALL SETS THE FRAMES ───
  //
  // Two ways the arc can stop the walk back short of `n` frames of
  // ball: the cap at the apex, and simply running out of curve. Both
  // mean the same thing -- there is less to draw than the operator
  // asked to see -- and `keep` is an upper bound on how much descent
  // to show, not an instruction to stretch whatever there is across
  // it. Spreading a short arc over the full three quarters of a
  // second draws it slower than the measurement it joins, which is
  // the crawl-then-jump that pacing by the ball removed.
  //
  // So the frames come back down to what the ball needs for the reach
  // that exists. Never UP: the operator's keep is still the ceiling.
  if ((out.cappedAtApex || out.ranOutOfCurve)
      && speedBack && availPx > 0) {
    let _k = 0, _run = 0;
    while (_k < n && _run < availPx) { _k += 1; _run += speedBack(_k); }
    n = Math.max(2, Math.min(n, _k || 2));
  }
  const firstKept = to.frame - n;
  out.keptFrom = firstKept;
  out.drewFrom = startFrame;
  // HOW FAR BACK FROM THE JOIN EACH FRAME SITS, by the same slowing
  // model that sized the reach. Frame i is `n - i` frames before the
  // join, so it sits the sum of those frames' travel back along the
  // curve. i = 0 lands on the arc's start and i = n would land on the
  // join itself, which is a measured point and is not ours to write.
  const atDist = (d) => {
    if (d <= 0) return 1;
    for (let j = 1; j < backD.length; j += 1) {
      if (backD[j] >= d) {
        const d0 = backD[j - 1], d1 = backD[j];
        const w = d1 > d0 ? (d - d0) / (d1 - d0) : 0;
        return backT[j - 1] + w * (backT[j] - backT[j - 1]);
      }
    }
    return backT[backT.length - 1];
  };
  // DOES THE BALL STILL FIT THE ARC, over the frames there now are?
  //
  // Re-asked against the CURRENT `n`, which the apex cap above may
  // have brought down -- sizing this against the `n` that was asked
  // for would shrink the frames and then shrink the distance again,
  // and the comet comes out short at both ends.
  //
  // It only ever bites on an arc that never turned over: there the
  // reach is the whole curve and the ball would have run off the end
  // of it. Scaled rather than re-shaped, so the ball still
  // accelerates into the join, across the ground there is.
  let needPx = 0;
  for (let k = 1; k <= n; k += 1) needPx += speedBack ? speedBack(k) : 0;
  const fit = (speedBack && needPx > 0)
    ? Math.min(1, availPx / needPx) : 1;
  // WHAT THE BALL ASKED FOR, beside what the arc could give it. They
  // were one number while nothing could cap the reach; now the arc
  // can, and a single field would have hidden the model that sized
  // the walk back behind the bound that trimmed it.
  out.wantedPx = Math.round(wantPx);
  out.reachedPx = Math.round(availPx);
  out.fitToCurve = Math.round(fit * 1000) / 1000;
  let back = 0;
  const backs = [0];
  for (let k = 1; k <= n; k += 1) {
    back += speedBack ? speedBack(k) * fit : 0;
    backs.push(back);
  }
  for (let i = 0; i < n; i += 1) {
    const fr = firstKept + i;
    // PACED BY THE BALL where there is a ball to pace against, and by
    // the clock where there is not -- the same split the reach makes.
    const t = (speedBack && backD && backD.length > 1)
      ? atDist(backs[n - i])
      : tFrom + (1 - tFrom) * (i / n);
    const q = arcAt(from, to, peak, t);
    out.points[fr] = { x: Math.round(q.x), y: Math.round(q.y) };
    out.frames.push(fr);
  }
  return out;
}

// HOW LONG THE DRAWN PART LASTS.
//
// The whole flight, less the part already plotted. `total` is the
// flight time the panel works out for this swing and `chain` is the
// span of the descent points themselves, so what is left is the time
// between the strike and the ball coming into the green camera's
// reach -- which is exactly the stretch with no measurement in it.
//
// Floored rather than allowed to go negative: a chain longer than the
// flight time means one of the two numbers is wrong, and the arc is
// not the place to find out which.
export function arcSeconds(total, chainSec, floor = 0.2) {
  const t = Number(total);
  const c = Number(chainSec) || 0;
  if (!(t > 0)) return 0;
  return Math.max(floor, t - c);
}
