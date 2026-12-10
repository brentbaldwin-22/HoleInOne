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
                                 keepSeconds = null, frameLo = 0 }) {
  const out = {
    points: {}, frames: [], apex: null,
    startFrame: null, keptFrom: null, drewFrom: null, shortBy: 0, why: null,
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
  const keep = Number(keepSeconds);
  const firstKept = keep > 0
    ? Math.max(startFrame, to.frame - Math.round(keep * f))
    : startFrame;
  out.keptFrom = firstKept;
  out.drewFrom = startFrame;
  for (let fr = firstKept; fr < to.frame; fr += 1) {
    const t = (fr - startFrame) / span;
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
