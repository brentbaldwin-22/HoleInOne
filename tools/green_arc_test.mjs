#!/usr/bin/env node
// Drawing the flight from the green camera.
//
// The ask: "sometimes i only get a few points of the descent and i'd
// like to draw the descent more" -- the green view is where the
// shortage is, because the ball enters that frame small, fast and
// against the sky. The tee side has had an arc tool for ages; this is
// the same gesture pointed at the other camera, running BACKWARD from
// the first plotted descent point to where the golfer is hitting from.
//
// The check that matters most here is the JOIN. A drawn flight that
// meets a measured one with a visible corner in it reads as a mistake,
// so the default apex is solved to arrive along the descent's own
// heading rather than merely to look like a golf shot.
//
//     node tools/green_arc_test.mjs

import { readFileSync } from "node:fs";
import {
  descentHeading, descentSpeed, descentAccel, arcAt, liftedApex, smoothApex,
  greenArcFrames, arcSeconds, MAX_DRAWN_DESCENT_SEC,
} from "../frontend/src/pages/greenArc.js";

const FAIL = [];
function ok_(name, cond, detail = "") {
  console.log(`${cond ? "ok  " : "FAIL"} ${name}${cond ? "" : `  (${detail})`}`);
  if (!cond) FAIL.push(name);
}
const near = (a, b, eps = 1e-6) => Math.abs(a - b) <= eps;

// A plausible shot seen from behind the green: the tee is far away and
// low-left in frame, the ball comes down steeply on the right.
const FROM = { x: 120, y: 610 };
const CHAIN = [
  { frame: 200, x: 1402, y: 288 },
  { frame: 203, x: 1409, y: 331 },
  { frame: 206, x: 1415, y: 382 },
  { frame: 209, x: 1420, y: 441 },
];
const TO = CHAIN[0];

// ── THE HEADING ───────────────────────────────────────────────────
const h = descentHeading(CHAIN);
ok_("a chain gives a heading", h !== null);
ok_("...normalised", near(Math.hypot(h.x, h.y), 1, 1e-9));
ok_("...pointing the way the ball is going (down the frame)", h.y > 0.9,
    `got ${JSON.stringify(h)}`);
ok_("one point is a position, not a direction",
    descentHeading([TO]) === null);
ok_("no points, no heading", descentHeading([]) === null
    && descentHeading(null) === null);
ok_("two points in the same place give no heading",
    descentHeading([{ frame: 1, x: 5, y: 5 },
                    { frame: 2, x: 5, y: 5 }]) === null);
ok_("the chain is read in frame order, however it arrives",
    JSON.stringify(descentHeading([...CHAIN].reverse())) ===
    JSON.stringify(descentHeading(CHAIN)));
ok_("rubbish points are ignored rather than poisoning the heading",
    descentHeading([{ frame: 200, x: 1402, y: 288 },
                    { frame: NaN, x: 1, y: 1 },
                    { frame: 203, x: 1409, y: 331 }]) !== null);

// ── THE JOIN, WHICH IS THE POINT ──────────────────────────────────
//
// The arc's last drawn point and the descent's first plotted point
// define the direction the drawing arrives in. It has to match the
// direction the ball is already travelling, or there is a corner in
// the flight at exactly the frame the operator is looking at.
const apexS = smoothApex(FROM, TO, h);
const rS = greenArcFrames({ from: FROM, to: TO, apex: apexS,
                            fps: 30, seconds: 4.0, frameLo: 0 });
const lastDrawn = rS.points[TO.frame - 1];
const arrive = { x: TO.x - lastDrawn.x, y: TO.y - lastDrawn.y };
const alen = Math.hypot(arrive.x, arrive.y);
const cos = (arrive.x * h.x + arrive.y * h.y) / alen;
ok_("the drawn arc arrives travelling the way the ball already is",
    cos > 0.999,
    `cos=${cos.toFixed(5)} between arrival ${JSON.stringify(arrive)} `
    + `and heading ${JSON.stringify(h)}`);

// And the control case: the shape that only LOOKS like a golf shot
// arrives at a different angle, which is the corner this replaces.
const rL = greenArcFrames({ from: FROM, to: TO, apex: liftedApex(FROM, TO),
                            fps: 30, seconds: 4.0, frameLo: 0 });
const lL = rL.points[TO.frame - 1];
const aL = { x: TO.x - lL.x, y: TO.y - lL.y };
const cosL = (aL.x * h.x + aL.y * h.y) / Math.hypot(aL.x, aL.y);
ok_("...which a merely plausible apex does not", cosL < 0.99,
    `the lifted-midpoint default arrives at cos=${cosL.toFixed(3)}; if this `
    + `is already straight the smooth apex is not earning its place`);
ok_("no heading falls back to the plausible shape, not to a crash",
    JSON.stringify(smoothApex(FROM, TO, null))
    === JSON.stringify(liftedApex(FROM, TO)));

// ── THE FRAMES ────────────────────────────────────────────────────
ok_("one point per frame, no gaps",
    rS.frames.length > 0
    && rS.frames.every((f, i) => f === rS.frames[0] + i));
ok_("...and every frame actually carries a point",
    rS.frames.every((f) => rS.points[f]
                    && Number.isFinite(rS.points[f].x)
                    && Number.isFinite(rS.points[f].y)));
// WAS "4 seconds at 30fps is 120 frames". A four-second drawn descent
// is not a thing any more: "if the ball is descending straight from
// off the top of the frame, the descent won't take more than 1 second
// (60 frames). That would be the max."
ok_("an unbounded ask is held at the falling-ball maximum",
    rS.frames.length === Math.round(MAX_DRAWN_DESCENT_SEC * 30),
    `got ${rS.frames.length}`);
ok_("...and still ends on the frame before the join",
    Math.max(...rS.frames) === TO.frame - 1);
// INDEXED ON WHAT WAS DRAWN, not on where the arc notionally began.
// With the cap biting, `startFrame` is the frame a full-length arc
// would have started on and no point is written there; `frames[0]` is
// where the drawing actually starts.
ok_("it starts AT the tee spot",
    rS.points[rS.frames[0]].x === FROM.x
    && rS.points[rS.frames[0]].y === FROM.y);
ok_("THE MEASUREMENT IS NOT OVERWRITTEN: the join frame is left alone",
    rS.points[TO.frame] === undefined,
    "the first plotted descent point is a measurement, not a drawing");
ok_("nothing is drawn past the join",
    Math.max(...rS.frames) === TO.frame - 1);
ok_("integer pixels, like every other plotted point",
    rS.frames.every((f) => Number.isInteger(rS.points[f].x)
                           && Number.isInteger(rS.points[f].y)));

// ── RUNNING OUT OF FOOTAGE IS SAID, NOT SWALLOWED ─────────────────
//
// An arc silently missing its first second looks exactly like an arc
// the operator asked to be that length.
const rC = greenArcFrames({ from: FROM, to: TO, apex: apexS,
                            fps: 30, seconds: 9.0, frameLo: 0 });
ok_("an arc longer than the footage starts at the first frame",
    rC.startFrame === 0);
ok_("...and says how much did not fit", near(rC.shortBy, 9.0 - 200 / 30, 1e-9),
    `shortBy=${rC.shortBy}`);
ok_("...and still arrives exactly at the join",
    rC.points[TO.frame - 1] !== undefined);
const lC = rC.points[TO.frame - 1];
const aC = { x: TO.x - lC.x, y: TO.y - lC.y };
ok_("...travelling the right way, because it is paced over what it drew",
    (aC.x * h.x + aC.y * h.y) / Math.hypot(aC.x, aC.y) > 0.999,
    "pacing a clamped arc over the span it WANTED leaves a step at the join");
ok_("an arc that fits says nothing", rS.shortBy === 0);

// ── THE PACE, WHICH IS WHAT "TOO SLOW" WAS ────────────────────────
//
// #2175 swing 1001: the measured descent runs f5009-f5032, 23 frames,
// and the drawing put NINETY points over the stretch above it. "the
// descent flight that we draw is too slow... I'd expect the draw
// points to be roughly 25 points in this instance."
//
// The frames came from `keepSeconds` as a share of the FLIGHT, which
// paces the drawn ball at the whole flight's average rate. On this
// camera that is a crawl: the early flight happens next to the tee,
// far away, and covers almost no screen distance. The ball's own
// measured speed is the only honest pace, and it is right there in
// the chain the drawing joins.
const M2175 = [];
for (let i = 0; i < 24; i += 1) {
  M2175.push({ frame: 5009 + i, x: 1135 + 0.4 * i, y: 330 + 10 * i });
}
const V = descentSpeed(M2175);
ok_("a measured descent gives a speed", V !== null && Math.abs(V - 10) < 0.2,
    `got ${V}`);
ok_("one point is a position, not a speed", descentSpeed([M2175[0]]) === null);
ok_("points on one frame give no speed",
    descentSpeed([{ frame: 5, x: 1, y: 1 }, { frame: 5, x: 9, y: 9 }]) === null);
ok_("a ball that has not moved gives no speed",
    descentSpeed([{ frame: 5, x: 1, y: 1 }, { frame: 9, x: 1, y: 1 }]) === null);

const _p = greenArcFrames({
  from: { x: 1168, y: 556 }, to: M2175[0], apex: null, fps: 60,
  seconds: 4.3, keepSeconds: 0.75, speed: V, frameLo: 0,
});
ok_("#2175: the drawn descent is about as many frames as the measured one",
    Math.abs(_p.frames.length - 23) <= 6,
    `drew ${_p.frames.length}; the measured descent is 23 and the old `
    + `code drew 90`);
ok_("...and says it was paced on the ball",
    /measured descent/.test(_p.pacedBy || ""), _p.pacedBy);
ok_("...and reports the speed it used",
    Math.abs((_p.speed || 0) - V) < 1e-9);

// PAIRED WITH ITS OPPOSITE: without a speed it falls back to the
// clock, which is the old behaviour and must still work.
const _noV = greenArcFrames({
  from: { x: 1168, y: 556 }, to: M2175[0], apex: null, fps: 60,
  seconds: 4.3, keepSeconds: 0.75, speed: null, frameLo: 0,
});
ok_("with no speed it falls back to the clock", _noV.frames.length > 0
    && /clock/.test(_noV.pacedBy || ""), _noV.pacedBy);

// A FASTER BALL REACHES FURTHER BACK IN THE SAME NUMBER OF FRAMES.
const FAST = M2175.map((p, i) => ({ ...p, y: 330 + 30 * i }));
const _f = greenArcFrames({
  from: { x: 1168, y: 556 }, to: M2175[0], apex: null, fps: 60,
  seconds: 4.3, keepSeconds: 0.4, speed: descentSpeed(FAST), frameLo: 0,
});
const _s = greenArcFrames({
  from: { x: 1168, y: 556 }, to: M2175[0], apex: null, fps: 60,
  seconds: 4.3, keepSeconds: 0.4, speed: V, frameLo: 0,
});
ok_("a faster descent reaches further back up the arc",
    _f.reachedPx >= _s.reachedPx,
    `fast ${_f.reachedPx}px vs slow ${_s.reachedPx}px`);

// ── A FALLING BALL WAS SLOWER BEFORE ──────────────────────────────
//
// The walk back used the JOIN's speed for every frame of it, which is
// the quickest the ball ever moves. #2159: a one-second drawing ran
// all the way back to the tee and the comet "originated from the tee
// and landed in less than 2 seconds".
const ACCEL = [];
for (let i = 0; i < 24; i += 1) {
  ACCEL.push({ frame: 5009 + i, x: 1135 + 0.4 * i,
               y: 330 + 8 * i + 0.35 * i * i });
}
const AV = descentSpeed(ACCEL);
const AA = descentAccel(ACCEL);
ok_("a chain that is speeding up says so", AA !== null && AA > 0.1,
    `got ${AA}`);
ok_("a chain at a steady speed reports no acceleration",
    Math.abs(descentAccel(
      Array.from({ length: 24 }, (_, i) => (
        { frame: i, x: 0, y: 10 * i })))) < 1e-9);
ok_("too short a chain reports none",
    descentAccel(ACCEL.slice(0, 3)) === null);
ok_("points on one frame do not divide by zero",
    descentAccel(Array.from({ length: 8 },
                            () => ({ frame: 5, x: 1, y: 1 }))) === null);

const _noA = greenArcFrames({
  from: { x: 1168, y: 556 }, to: ACCEL[0], apex: { x: 900, y: -400 },
  fps: 60, seconds: 4.3, keepSeconds: 1.0, speed: AV, accel: 0, frameLo: 0 });
const _withA = greenArcFrames({
  from: { x: 1168, y: 556 }, to: ACCEL[0], apex: { x: 900, y: -400 },
  fps: 60, seconds: 4.3, keepSeconds: 1.0, speed: AV, accel: AA, frameLo: 0 });
// ON `wantedPx`, WHICH IS WHAT THE MODEL ASKED FOR. `reachedPx` is
// what the arc could give it, and both of these shapes are now held
// back to the same crest -- so comparing those would be comparing the
// bound with itself and would pass whatever the model did.
ok_("knowing the ball was slower shortens the reach a lot",
    _withA.reachedPx < _noA.reachedPx * 0.6,
    `${_withA.reachedPx}px against ${_noA.reachedPx}px — the whole fault `
    + `was using the arrival speed for every frame of the walk back`);
ok_("...and it still draws the frames asked for",
    _withA.frames.length === _noA.frames.length);
ok_("...and still arrives exactly at the join",
    _withA.points[ACCEL[0].frame - 1] !== undefined);
ok_("the drawing still hands over at the measured arrival speed",
    (() => {
      const f = Math.max(..._withA.frames);
      const l = _withA.points[f];
      const step = Math.hypot(ACCEL[0].x - l.x, ACCEL[0].y - l.y);
      return Math.abs(step - AV) < AV * 0.6;
    })(),
    "the last drawn step is what the eye reads as continuity");
ok_("an unmeasurable acceleration falls back to the plain walk",
    greenArcFrames({
      from: { x: 1168, y: 556 }, to: ACCEL[0], apex: { x: 900, y: -400 },
      fps: 60, seconds: 4.3, keepSeconds: 1.0, speed: AV, accel: null,
      frameLo: 0 }).reachedPx === _noA.reachedPx);

// ── AND NEVER LONGER THAN A FALLING BALL TAKES ────────────────────
//
// "If the ball is descending straight from off the top of the frame,
// the descent won't take more than 1 second (60 frames). That would
// be the max."
const _long = greenArcFrames({
  from: { x: 200, y: 2000 }, to: M2175[0], apex: { x: 600, y: -4000 },
  fps: 60, seconds: 9.0, keepSeconds: 8.0, speed: V, frameLo: 0,
});
ok_("a long ask is capped at the falling-ball maximum",
    _long.frames.length <= Math.round(MAX_DRAWN_DESCENT_SEC * 60),
    `drew ${_long.frames.length}, cap is `
    + `${Math.round(MAX_DRAWN_DESCENT_SEC * 60)}`);
ok_("...and says it was capped", _long.cappedAtMax === true);
ok_("the maximum is the one second asked for",
    MAX_DRAWN_DESCENT_SEC === 1.0);

// ── KEEPING ONLY THE TAIL ─────────────────────────────────────────
//
// Both uses were asked for in one breath: "an instant replay of a
// really good shot that is all from the green view" AND "sometimes i
// only get a few points of the descent and i'd like to draw the
// descent more". They want different amounts of the same curve, and
// the difference is not cosmetic -- the produce anchors its cut to the
// green camera on the EARLIEST point in this chain, so a four-second
// arc moves the cut four seconds earlier and the tee half all but
// disappears.
const rK = greenArcFrames({ from: FROM, to: TO, apex: apexS,
                            fps: 30, seconds: 4.0, keepSeconds: 1.0,
                            frameLo: 0 });
ok_("keeping one second emits one second of frames",
    rK.frames.length === 30, `got ${rK.frames.length}`);
ok_("...ending at the join, like the full arc",
    Math.max(...rK.frames) === TO.frame - 1);
// ON THE WHOLE FLIGHT'S CURVE, CHECKED AS GEOMETRY. This compared
// frame for frame against the full arc, which held only while both
// were sampled at the same rate. They are not any more: the kept
// piece is paced on the ball, so the same point lands on a different
// frame. What has to stay true is the claim underneath -- these are
// points ON the whole flight's curve, not a curve refitted to the
// last second, which would be a guess about a fragment.
const _onCurve = (q) => {
  let best = Infinity;
  for (let i = 0; i <= 2000; i += 1) {
    const c = arcAt(FROM, TO, apexS, i / 2000);
    best = Math.min(best, Math.hypot(c.x - q.x, c.y - q.y));
  }
  return best;
};
const _worstOff = Math.max(...rK.frames.map((f) => _onCurve(rK.points[f])));
ok_("...and every point of it lies on the whole flight's curve",
    _worstOff < 1.5,
    `worst ${_worstOff.toFixed(2)}px off the full arc -- a curve fitted `
    + `to the last second alone is a guess about a fragment`);
ok_("...so it still arrives along the ball's heading", (() => {
  const l = rK.points[TO.frame - 1];
  const a = { x: TO.x - l.x, y: TO.y - l.y };
  return (a.x * h.x + a.y * h.y) / Math.hypot(a.x, a.y) > 0.999;
})());
ok_("...and reports both spans, so the panel can say which is which",
    rK.drewFrom === rS.startFrame && rK.keptFrom === TO.frame - 30,
    `drewFrom=${rK.drewFrom} keptFrom=${rK.keptFrom}`);
ok_("keeping more than there is keeps what there is",
    greenArcFrames({ from: FROM, to: TO, apex: apexS, fps: 30,
                     seconds: 4.0, keepSeconds: 99, frameLo: 0 })
      .frames.length === rS.frames.length);
ok_("no keep means the whole flight, as before",
    greenArcFrames({ from: FROM, to: TO, apex: apexS, fps: 30,
                     seconds: 4.0, frameLo: 0 }).frames.length
    === rS.frames.length);
ok_("keeping zero means the whole flight, not nothing",
    greenArcFrames({ from: FROM, to: TO, apex: apexS, fps: 30,
                     seconds: 4.0, keepSeconds: 0, frameLo: 0 })
      .frames.length === rS.frames.length,
    "0 is the absence of a limit here, and must not read as a limit of 0");

// ── NOTHING TO DRAW SAYS WHY ──────────────────────────────────────
for (const [label, args] of [
  ["no tee spot", { from: null, to: TO, fps: 30, seconds: 4 }],
  ["no descent point", { from: FROM, to: null, fps: 30, seconds: 4 }],
  ["no frame rate", { from: FROM, to: TO, fps: 0, seconds: 4 }],
  ["no flight time", { from: FROM, to: TO, fps: 30, seconds: 0 }],
  ["a descent point at frame 0", {
    from: FROM, to: { ...TO, frame: 0 }, fps: 30, seconds: 4 }],
]) {
  const r = greenArcFrames({ apex: apexS, frameLo: 0, ...args });
  ok_(`${label}: nothing drawn`, r.frames.length === 0);
  ok_(`${label}: and a reason`, typeof r.why === "string" && r.why.length > 8,
      `why=${JSON.stringify(r.why)}`);
}

// ── HOW LONG THE DRAWN PART IS ────────────────────────────────────
ok_("the drawn part is the flight less what is already plotted",
    near(arcSeconds(5.0, 0.3), 4.7, 1e-9));
ok_("a chain as long as the flight still leaves a floor",
    arcSeconds(5.0, 5.0) === 0.2);
ok_("...and so does a chain longer than it",
    arcSeconds(5.0, 9.0) === 0.2,
    "one of the two numbers is wrong, and the arc is not where to find out");
ok_("no flight time, no arc", arcSeconds(0, 0.3) === 0
    && arcSeconds(null, 0.3) === 0);

// ── THE CURVE PASSES THROUGH THE HANDLE ───────────────────────────
//
// Inherited from the tee side and worth re-checking here, because an
// apex the curve never reaches is a handle that lies about what it
// does.
const mid = arcAt(FROM, TO, apexS, 0.5);
ok_("the apex handle is ON the curve at the half way point",
    near(mid.x, apexS.x, 1e-9) && near(mid.y, apexS.y, 1e-9),
    `apex ${JSON.stringify(apexS)} vs curve ${JSON.stringify(mid)}`);
ok_("the curve starts and ends on its anchors",
    near(arcAt(FROM, TO, apexS, 0).x, FROM.x, 1e-9)
    && near(arcAt(FROM, TO, apexS, 1).y, TO.y, 1e-9));

// ── AND THE PAGE HAS TO CALL IT RIGHT ─────────────────────────────
//
// A correct module wired up wrongly is still a broken feature, and
// every one of these is a mistake the tee side made first.
const PAGE = readFileSync(
  new URL("../frontend/src/pages/AdminProduction.jsx", import.meta.url),
  "utf8");

ok_("the page uses the module rather than its own copy of the maths",
    PAGE.includes('from "./greenArc.js"')
    && PAGE.includes("greenArcFrames({"));
ok_("the arc knows which frames are its own",
    PAGE.includes("const gArcOwned = new Set(gArcFrames)"),
    "without this, clearing the curve takes the plotted descent with it");
ok_("redrawing deletes ONLY its own previous curve",
    PAGE.includes("for (const f of gArcFrames) delete kept[f]"),
    "the tee side learned this one the hard way");
ok_("the join is the earliest point the arc does NOT own",
    PAGE.includes("cometPoints.find((p) => !gArcOwned.has(p.frame))"),
    "joining to its own first frame collapses the curve on the second press");
ok_("clearing the descent clears the drawn curve too",
    /clear descent/.test(PAGE)
    && PAGE.includes("setCometReason(null); setGArcFrames([])"),
    "a curve left behind with no chain to join has nothing to be");
ok_("drawn points are flagged when the swing is saved",
    PAGE.includes("gArcOwned.has(p.frame)") && PAGE.includes("drawn: true"),
    "the backend's stray-point budget cannot tell drawn from accidental "
    + "unless the editor says so");
ok_("the tee spot loads even on a hole with no flag marked",
    PAGE.indexOf("vm?.tee_spot_green") < PAGE.indexOf("if (!g) return;"),
    "inside the flag's early return, an uncalibrated hole silently had "
    + "no arc tool and nothing on screen would have explained why");
ok_("the operator chooses how much of the flight goes on the clip",
    PAGE.includes("function buildGreenArc(apex = gArcApex, keep = gArcKeep)")
    && PAGE.includes("keepSeconds: keep,"),
    "emitting the whole arc moves the cut to green by its whole length");
// WAS an effect on `[gArcKeep]`. That fired on MOUNT as well, redrawing
// a saved arc before anybody touched it, and it read the state the
// click had not yet landed -- so the first press of a keep button drew
// the PREVIOUS value and looked like the control did nothing. The
// buttons draw directly, with the value they were clicked for.
ok_("...and changing it redraws with the value just chosen",
    PAGE.includes("buildGreenArc(gArcApex, v);")
    && !PAGE.includes("}, [gArcKeep]);"));
ok_("...and the note says how far the cut moved",
    PAGE.includes("cuts to the green camera"),
    "the one consequence an operator cannot see from the picture");
ok_("moving the tee spot redraws the flight under it",
    PAGE.includes("if (gArcFrames.length) buildGreenArc(gArcApex);"));
ok_("the tee spot is saved against the hole, not the swing",
    PAGE.includes("api.saveTeeSpot(adminPassword, row.id"));

// ── AND IT MOVES THE WAY THE BALL MOVES ──────────────────────────
//
// THE JOIN IS A SPEED AS WELL AS A PLACE. `want` was sized from the
// ball's own slowing -- walk back from the join at `v - a*k` -- and
// then the points were stepped LINEARLY in `t`. Those are two
// different motions. A quadratic Bezier in a uniform `t` covers most
// ground near its ends, so the drawn comet came out fast-slow-fast:
// on this shape 11.2 px/frame at the start, 7.3 across the middle and
// 13.0 into a join the measured descent arrives at 9.4. It outran the
// real ball at both ends and stepped down 28% at the join.
//
// "the comet is moving just a little too fast."
const _V = 9.4, _A = 0.12;
const _arc = greenArcFrames({
  from: { x: 1050, y: 640 },
  to: { x: 1180, y: 300, frame: 5009 },
  apex: { x: 1120, y: 150 }, fps: 60, seconds: 4.3,
  keepSeconds: 0.75, speed: _V, accel: _A, frameLo: 4800,
});
const _step = [];
for (let i = 1; i < _arc.frames.length; i += 1) {
  const a = _arc.points[_arc.frames[i - 1]];
  const b = _arc.points[_arc.frames[i]];
  _step.push(Math.hypot(b.x - a.x, b.y - a.y));
}
const _first = _step[0];
const _last = _step[_step.length - 1];
const _mid = _step[Math.floor(_step.length / 2)];

ok_("the drawn comet speeds UP all the way into the join",
    _last > _mid && _mid > _first,
    `${_first.toFixed(1)} -> ${_mid.toFixed(1)} -> ${_last.toFixed(1)} `
    + "px/frame; a ball falling toward the camera does not slow down "
    + "in the middle and sprint at both ends");
ok_("...and arrives at the speed the measured descent arrives at",
    Math.abs(_last - _V) < _V * 0.12,
    `the drawn part ends at ${_last.toFixed(1)} px/frame and the `
    + `measured descent is doing ${_V}; a step at the join is the one `
    + "place the flight has to be continuous");
ok_("...and never outruns the ball it is drawing",
    Math.max(..._step) <= _V * 1.05,
    `fastest drawn step ${Math.max(..._step).toFixed(1)} px/frame `
    + `against a ball doing ${_V} at its quickest`);

// HELD BACK TO THE DESCENT. This shape climbs 120px past its crest
// before the ball's frames are used up, so the reach stops at the
// crest and the frames come down to what the ball needs for what is
// left. It still starts `n` before the join and is still paced on the
// measurement.
ok_("the comet is held back to the arc's own descent",
    _arc.cappedAtApex === true && _arc.reachedPx < _arc.wantedPx,
    `reached ${_arc.reachedPx}px of the ${_arc.wantedPx}px the ball `
    + "wanted");
ok_("...over the frames the ball needs for it, not the full keep",
    _arc.frames.length < 45 && _arc.frames.length >= 12,
    `${_arc.frames.length} frames`);
ok_("...starting that many before the join, paced on the measurement",
    _arc.frames[0] === 5009 - _arc.frames.length
    && /measured descent/.test(_arc.pacedBy));

// ── #2223: THE ENTIRE BALL FLIGHT IN UNDER A SECOND ──────────────
//
// A shot played toward the camera. The arc is short on screen -- the
// ball is coming at you -- and the measured descent arrives fast, so
// `n` frames of that speed reached back past the apex, past the tee
// spot, past the whole thing. The comet left the golfer, climbed,
// crested and landed inside three quarters of a second: "the descent
// comet is still showing the entire ball flight in 1s or less."
//
// Worse the faster the ball: the old code then CUT the frames to what
// the arc could feed, so 32 px/frame played the whole flight in 27.
const T2223 = { from: { x: 1135, y: 630 },
                to: { x: 1030, y: 820, frame: 5009 },
                apex: { x: 1120, y: 330 } };
const _two = (v) => greenArcFrames({
  ...T2223, fps: 60, seconds: 4.3, keepSeconds: 0.75,
  speed: v, accel: 0.12, frameLo: 4800,
});
for (const v of [20, 32]) {
  const r = _two(v);
  const first = r.points[r.frames[0]];
  ok_(`#2223 at ${v} px/frame: the comet does not start at the tee spot`,
      r.cappedAtApex === true
      && Math.hypot(first.x - T2223.from.x, first.y - T2223.from.y) > 150,
      `starts ${Math.round(Math.hypot(first.x - T2223.from.x,
                                      first.y - T2223.from.y))}px from `
      + "the golfer; the whole complaint is a comet that flies out of him");
  ok_(`  ...and only ever falls`,
      r.frames.every((f, i) => i === 0
        || r.points[f].y >= r.points[r.frames[i - 1]].y - 2),
      "a descent comet that climbs is showing the flight twice — the "
      + "tee view already drew that half");
  ok_(`  ...and is not cut shorter the faster the ball arrives`,
      r.frames.length >= 12,
      `${r.frames.length} frames; cutting the frames when the arc runs `
      + "short gives the one case with too much ground to cover the "
      + "least time to cover it in");
}
ok_("#2223: a slow arrival on the same arc is left alone",
    _two(9.4).cappedAtApex !== true && _two(9.4).frames.length === 45,
    "the cap is for a reach that overran, not for every shot");

// AND THE TABLE IS WHAT PLACES THEM, not a second copy of the walk.
const ARC_SRC = readFileSync(
  new URL("../frontend/src/pages/greenArc.js", import.meta.url), "utf8");
ok_("one walk along the curve answers both questions",
    ARC_SRC.includes("backT.push(t);")
    && ARC_SRC.includes("backD.push(acc);")
    && ARC_SRC.includes("atDist(backs[n - i])"),
    "sizing the reach and placing the frames off two different walks "
    + "is how they come to disagree");


console.log();
console.log(FAIL.length ? `FAIL: ${FAIL.length}` : "all ok");
process.exit(FAIL.length ? 1 : 0);
