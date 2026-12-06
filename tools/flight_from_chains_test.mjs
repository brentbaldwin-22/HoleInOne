/**
 * With both chains plotted, the flight time is counted, not guessed.
 *
 * An ascent chain on the tee and a descent chain on the green leave
 * exactly one unwatched stretch: the gap between the last frame the
 * tee still has the ball and the first the green picks it up again.
 * Everything else was seen.
 *
 *   ascent  = (last plotted tee frame  − impact frame) / tee fps
 *   between = (first green frame / green fps + delta)
 *               − last tee frame / tee fps
 *   descent = (last plotted green frame − first) / green fps
 *   total   = ascent + between + descent
 *
 * `between` crosses the two cameras' clocks, which is the whole job
 * of the delta -- the frames either side of it are counted on
 * different cameras, so subtracting them directly means nothing.
 *
 * THE DRAWN ARC IS NOT AN INPUT. It is a picture of the gap, paced to
 * fill it. Letting it feed the duration it is paced by would make the
 * measurement follow the drawing, so the function cannot see it: the
 * signature is pinned below.
 *
 * node tools/flight_from_chains_test.mjs
 */
import { readFileSync } from "node:fs";

let failed = [];
const near = (label, got, want, tol = 1e-6) => {
  const ok = got != null && Math.abs(got - want) <= tol;
  console.log("  " + label.padEnd(58)
              + (ok ? "ok" : `FAIL got ${JSON.stringify(got)} want ${want}`));
  if (!ok) failed.push(label);
};
const check = (label, got, want = true) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log("  " + label.padEnd(58) + (ok ? "ok" : `FAIL got ${JSON.stringify(got)}`));
  if (!ok) failed.push(label);
};

const src = readFileSync("frontend/src/pages/AdminProduction.jsx", "utf8");

// Pull the real functions out and run them, rather than restating the
// arithmetic here -- a test that re-implements the thing it checks
// passes against the bug it was written to catch.
function grab(name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) return null;
  const j = src.indexOf("\n}\n", i);
  return j < 0 ? null : src.slice(i, j + 2);
}
const fSrc = grab("flightFromChains");
const gSrc = grab("greenCutFromDescent");
// `flightFromChains` calls this now: a frame's position in its file
// is the moment it happened only while nothing has been dropped.
const wSrc = grab("wallAt");
const lead = (src.match(/const GREEN_CUT_LEAD_SEC = ([\d.]+);/) || [])[1];

console.log("With both chains plotted, the flight time is counted, not guessed.");

console.log("\n0. the functions are there to run");
check("flightFromChains is defined", !!fSrc);
check("greenCutFromDescent is defined", !!gSrc);
check("the green cut lead is a named constant", !!lead);

check("wallAt is defined", !!wSrc);

const scope = new Function(
  `${wSrc}\n${fSrc}\n${gSrc}\nconst GREEN_CUT_LEAD_SEC = ${lead};\n`
  + "return { flightFromChains, greenCutFromDescent, wallAt,"
  + " GREEN_CUT_LEAD_SEC };")();
const { flightFromChains: flight, greenCutFromDescent: cut,
        wallAt: wall } = scope;

console.log("\n1. a worked shot");
// impact f654; tee loses it at f714; green picks it up at f200 and
// holds it to f240; both cameras 60fps; green rolled 11.08s later.
const W = {
  impactFrame: 654, lastAscentFrame: 714,
  firstDescentFrame: 200, lastDescentFrame: 240,
  teeFps: 60, greenFps: 60, delta: 11.08,
};
const r = flight(W);
near("ascent is 60 tee frames", r.ascent, 1.0);
near("descent is 40 green frames", r.descent, 40 / 60);
// (200/60 + 11.08) - 714/60 = 14.41333 - 11.9
near("between crosses the two clocks", r.between, (200 / 60 + 11.08) - 714 / 60);
near("and the total is their sum",
     r.total, 1.0 + ((200 / 60 + 11.08) - 714 / 60) + 40 / 60);
near("which is 4.18s on these numbers", r.total, 4.18, 5e-3);

console.log("\n2. the two cameras may not share a frame rate");
// The delta is in SECONDS for exactly this reason.
const r2 = flight({ ...W, teeFps: 60, greenFps: 30, lastDescentFrame: 220 });
near("descent counts green frames at the green's rate",
     r2.descent, (220 - 200) / 30);
near("...and between uses the green rate too",
     r2.between, (200 / 30 + 11.08) - 714 / 60);

console.log("\n3. the arc is not an input");
// THE REGRESSION GUARD. Any flight/arc argument creeping into this
// signature is the drawing reaching the measurement.
// THE PARAMETER LIST, not the signature line: the function's own
// NAME contains "flight", so matching the whole line reported the
// guard as tripped by the thing it was guarding.
const _p0 = fSrc.indexOf("(") + 1;
const params = fSrc.slice(_p0, fSrc.indexOf(") {", _p0));
check("the parameter list was found", params.includes("impactFrame"));
check("no flight or arc argument", /flight|arc/i.test(params), false);
check("...and it names the seven it does take",
      ["impactFrame", "lastAscentFrame", "firstDescentFrame",
       "lastDescentFrame", "teeFps", "greenFps", "delta"]
        .every((k) => fSrc.includes(k)));

console.log("\n4. it refuses rather than inventing");
check("no ascent chain", flight({ ...W, lastAscentFrame: null }), null);
check("no descent chain", flight({ ...W, firstDescentFrame: null }), null);
check("no impact frame", flight({ ...W, impactFrame: null }), null);
check("no delta to cross the gap with", flight({ ...W, delta: null }), null);
check("a delta that is not a number", flight({ ...W, delta: NaN }), null);
check("no frame rate", flight({ ...W, greenFps: 0 }), null);
// AN IMPACT AFTER THE ASCENT is inputs disagreeing, not a ball flying
// backwards. A total built on a negative stretch still looks like a
// measurement, which is the one thing it must not do.
check("an impact frame past the ascent chain",
      flight({ ...W, impactFrame: 800 }), null);
check("a descent chain running backwards",
      flight({ ...W, lastDescentFrame: 150 }), null);

console.log("\n5. the cut to green comes off the descent, not the flight");
near("one second before the first plotted green frame",
     cut(200, 60), 200 / 60 - 1.0);
near("...at the green's own frame rate", cut(200, 30), 200 / 30 - 1.0);
check("a descent that starts inside the first second clamps to zero",
      cut(30, 60), 0);
check("nothing plotted on the green, nothing to anchor on",
      cut(null, 60), null);
check("the lead is one second", Number(lead), 1);

console.log("\n6. the tee tracer stops where the camera changes");
// #2087: the tee tracer drew the WHOLE flight and the ball landed on
// the tee view, then the green half opened with it descending again.
// The ball landed twice. The tee half ends at the cutover and the
// ball is simply still in the air there.
const dSrc = grab("tracerDrawSeconds");
check("tracerDrawSeconds is defined", !!dSrc);
// Guarded: without the function every check below would throw a
// ReferenceError and hide the rest of the file.
const draw = dSrc
  ? new Function(`${dSrc}\nreturn tracerDrawSeconds;`)()
  : () => null;
const LEAD = Number(lead);

near("it draws ascent + between, less the lead-in",
     draw(r, 99, LEAD), r.ascent + r.between - LEAD);
// On the worked shot that is 2.51s of a 4.18s flight: the ball is
// past the apex and coming down when the camera changes, which is
// where the operator put the mark.
near("which on the worked shot is 2.51s", draw(r, 99, LEAD), 2.513333, 1e-5);
const frac = draw(r, 99, LEAD) / r.total;
// `frac > 0` matters: without the function `draw` returns null and
// null/total is 0, which would slip past a bare "< 1".
check("...so the tee half stops short of the landing",
      frac > 0 && frac < 1);
check("...and past the apex, with the ball coming down", frac > 0.5);

console.log("\n7. and it refuses to overreach or vanish");
// NEVER PAST THE LANDING: a descent plotted late would otherwise ask
// for more flight than there is.
near("clamped to the landing",
     draw({ ascent: 4, between: 9, total: 5 }, 99, LEAD), 5);
// NEVER NOTHING: a descent almost on top of the ascent would draw an
// empty tracer, which reads as a broken render rather than a short one.
check("never shorter than a visible tracer",
      draw({ ascent: 0.1, between: 0.1, total: 6 }, 99, LEAD) > 0);
// NO CHAINS, NO CHANGE. A swing with nothing plotted keeps exactly
// the behaviour it had.
check("without chains it hands back the fallback untouched",
      draw(null, 5.5, LEAD), 5.5);

console.log("\n8. the curve is paced by the clock, not the frame count");
// Dividing by (f1 - f0) made the flight finish on the last frame
// DRAWN -- so clamping to the clip's final frame squeezed the whole
// flight into whatever frames were left.
check("t comes from elapsed time over the total flight",
      /\(\(f - f0\) \/ arcFps\) \/ Math\.max\(0\.01, totalSec\)/.test(src));
check("...and not from the span it happens to be drawn over",
      /const t = \(f - f0\) \/ \(f1 - f0\);/.test(src), false);
check("the drawn span is the tee half, not the whole flight",
      /Math\.round\(drawSec \* arcFps\)/.test(src));

console.log("\n9. nothing in the render path is read before it exists");
// "Cannot access 'Yt' before initialization" -- click-to-plot would
// not open at all. A function body MAY reference a const declared
// later, because it runs afterwards; an expression evaluated during
// render may not, and a useEffect dependency array is evaluated
// during render, at its own line. `flightParts?.total` was listed in
// one about 500 lines above the const, and the whole dialog died.
//
// esbuild cannot see this -- the temporal dead zone is a runtime
// rule -- so it is checked here.
const bare = src
  .replace(/\/\*[\s\S]*?\*\//g, " ")     // block comments
  .replace(/^\s*\/\/.*$/gm, " ")           // whole-line comments
  .replace(/\/\/[^\n]*/g, " ");            // trailing comments
// FROM THE COMPONENT BODY ONLY. Several of these names are also
// PARAMETERS of the module-level helpers above -- a different scope
// entirely -- and counting those as early reads flagged three
// declarations that were in the right place. The component starts at
// its first piece of state.
const bodyAt = bare.indexOf("const [impactFrame, setImpactFrame]");
check("the component body was located", bodyAt > 0);
const body = bare.slice(bodyAt);
for (const name of ["flightParts", "greenCutSec", "measuredDelta",
                    "lastAscentFrame", "firstDescentFrame",
                    "lastDescentFrame", "flightDelta"]) {
  const decl = body.indexOf(`const ${name} =`);
  const first = body.indexOf(name);
  check(`${name} is declared before anything reads it`,
        decl >= 0 && first >= decl);
}
// And the dependency array that caused it, specifically.
const depLine = bare.indexOf("}, [arcSec, flightParts");
check("the arc's rebuild deps are below the const they name",
      depLine > bare.indexOf("const flightParts ="));
check("...and buildArc is too",
      bare.indexOf("function buildArc") > bare.indexOf("const flightParts ="));

console.log("\n6. #2074, where the arc got into the ascent");
// THE PANEL, REPRODUCED FROM ITS OWN NUMBERS. Impact f8020, eight
// plotted tee points ending at f8060, an arc drawn over 633 frames
// to f8693, a descent plotted f8050->f8065 on the green, both
// cameras at 60fps, +11.05s between their clocks.
const N = {
  impactFrame: 8020, firstDescentFrame: 8050, lastDescentFrame: 8065,
  teeFps: 60, greenFps: 60, delta: 11.05,
};
const withArc = flight({ ...N, lastAscentFrame: 8693 });
const plotted = flight({ ...N, lastAscentFrame: 8060 });
near("the arc's end reports an 11.22s ascent", withArc.ascent, 11.22, 5e-3);
near("...off a plotted ascent of 0.67s", plotted.ascent, 0.667, 5e-3);
near("the screen's 11.80s is reproduced", withArc.total, 11.80, 5e-3);

// THE PART THAT IS EASY TO GET WRONG. The ascent cancels out of the
// total -- it is added in `ascent` and taken straight back out in
// `between` -- so excluding the arc fixes the BREAKDOWN and moves
// the total by nothing. Worth stating, because "the ascent is
// wrong" and "the total is wrong" look like one bug and are two.
near("...and excluding the arc does not change it",
     plotted.total, withArc.total, 1e-9);
near("it only moves which part the gap is counted in",
     plotted.between - withArc.between,
     withArc.ascent - plotted.ascent, 1e-9);
// What actually decides the total: the descent's first frame, the
// impact frame and the delta.
near("the total is the green's first sight plus the descent",
     withArc.total,
     (8050 / 60 + 11.05 - 8020 / 60) + 15 / 60, 1e-9);

console.log("\n7. the arc's frames are kept out, and 11.80s says so");
const lastAsc = bare.slice(bare.indexOf("const lastAscentFrame ="),
                           bare.indexOf("const firstDescentFrame ="));
check("the last ascent frame skips the arc's own frames",
      /new Set\(arcFrames\)/.test(lastAsc) && /!_arc\.has\(n\)/.test(lastAsc));
check("a flight nothing can hang for is a named bound",
      /const FLIGHT_IMPOSSIBLE_SEC = ([\d.]+);/.test(src));
const imp = Number((src.match(/const FLIGHT_IMPOSSIBLE_SEC = ([\d.]+);/)
                    || [])[1]);
check("...past the longest the backend will search for", imp > 8.0);
check("...and 11.80s trips it", withArc.total > imp);
check("...while a real shot does not", r.total < imp);
check("the panel says the ascent is not the culprit",
      /it cancels out/.test(src) && /That is not a golf shot/.test(src));

console.log("\n8. the gap between them is between two REAL instants");
// THE RING LEAVES NO TRACE OF WHAT IT DROPPED. It concatenates
// one-second segments with `-c copy`, so the file runs contiguously
// over a hole and every frame after one is later in real time than
// its position says. #2074's 11.80s was that: a tee file with holes
// before the strike, so the gap to the green read seconds too long.
near("with no holes a frame is where it sits", wall(100.0, null), 100.0);
near("...and [] is the same answer", wall(100.0, []), 100.0);
near("a hole before it pushes it later",
     wall(100.0, [[40.0, 6.5]]), 106.5);
near("...and one after it does not",
     wall(100.0, [[140.0, 6.5]]), 100.0);

// #2074 again, now with 6.5s the tee ring never wrote before the
// strike. Nothing about the plotted frames changes; what changes is
// when those frames actually happened.
const holed = flight({
  ...N, lastAscentFrame: 8060, teeGaps: [[40.0, 6.5]], greenGaps: [],
});
const clean = flight({ ...N, lastAscentFrame: 8060 });
near("the clean read is the impossible 11.80s", clean.total, 11.80, 5e-3);
near("the same swing off real instants is a golf shot",
     holed.total, 11.80 - 6.5, 5e-3);
near("...and the whole correction lands in the gap",
     clean.between - holed.between, 6.5, 1e-9);
near("the ascent is untouched by a hole before both ends of it",
     holed.ascent, clean.ascent, 1e-9);
check("and the panel can say how much was missed",
      Math.abs(holed.missedTee - 6.5) < 1e-9 && holed.missedGreen === 0);

console.log("\n9. the browser and the produce read one map");
// A map the backend refuses must never reach this arithmetic, or the
// page and the produced clip disagree about which holes are real.
// The refusal lives in `parse_gaps`, so the rows are served through
// it rather than straight off the column.
const admin = readFileSync("backend/app/routers/admin.py", "utf8");
check("the upload rows serve a parsed map",
      /"tee_gaps": parse_gaps\(/.test(admin)
      && /"green_gaps": parse_gaps\(/.test(admin));
check("...on both serializers",
      (admin.match(/"tee_gaps": parse_gaps\(/g) || []).length === 2);
check("the wizard is handed them",
      /teeGaps: row\.tee_gaps, greenGaps: row\.green_gaps/.test(src));
check("and prints the two clock times it measured between",
      /tee last has it at/.test(src) && /green first sees it/.test(src));

console.log(failed.length ? `\n${failed.length} FAILED` : "\nall ok");
process.exit(failed.length ? 1 : 0);
