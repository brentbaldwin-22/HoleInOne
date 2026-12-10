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
  descentHeading, arcAt, liftedApex, smoothApex, greenArcFrames, arcSeconds,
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
    rS.frames.length === TO.frame - rS.startFrame
    && rS.frames.every((f, i) => f === rS.startFrame + i));
ok_("...and every frame actually carries a point",
    rS.frames.every((f) => rS.points[f]
                    && Number.isFinite(rS.points[f].x)
                    && Number.isFinite(rS.points[f].y)));
ok_("4 seconds at 30fps is 120 frames", rS.frames.length === 120,
    `got ${rS.frames.length}`);
ok_("it starts AT the tee spot",
    rS.points[rS.startFrame].x === FROM.x
    && rS.points[rS.startFrame].y === FROM.y);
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
ok_("...and it is the TAIL of the whole flight, not a refitted stub",
    rK.frames.every((f) => rK.points[f].x === rS.points[f].x
                           && rK.points[f].y === rS.points[f].y),
    "a curve fitted to the last second alone is a guess about a fragment");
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
    PAGE.includes("keepSeconds: gArcKeep"),
    "emitting the whole arc moves the cut to green by its whole length");
ok_("...and changing that redraws, rather than leaving a stale curve",
    /\[gArcKeep\]/.test(PAGE));
ok_("...and the note says how far the cut moved",
    PAGE.includes("cuts to the green camera"),
    "the one consequence an operator cannot see from the picture");
ok_("moving the tee spot redraws the flight under it",
    PAGE.includes("if (gArcFrames.length) buildGreenArc(gArcApex);"));
ok_("the tee spot is saved against the hole, not the swing",
    PAGE.includes("api.saveTeeSpot(adminPassword, row.id"));

console.log();
console.log(FAIL.length ? `FAIL: ${FAIL.length}` : "all ok");
process.exit(FAIL.length ? 1 : 0);
