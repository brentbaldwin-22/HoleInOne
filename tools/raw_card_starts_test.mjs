/**
 * The two raw tiles must not print the same "Starts" by construction.
 *
 * #2058, WHICH LOOKED LIKE PROOF AND WAS NOT. The tee tile read
 * "Starts 1:20:36 PM" and the green tile read "Starts 1:20:36 PM",
 * identical to the second and identical to the card's own "Captured"
 * stamp. Read naturally that says the two cameras rolled together and
 * the tee->green delta is zero -- which is the single most important
 * fact on the card, because every green cut is placed by
 * `green_time = tee_time - delta`.
 *
 * It said no such thing. BOTH tiles were handed
 * `startsAt={row.base_captured_at}` -- one field printed twice. The
 * value could not disagree between the tiles however far apart the
 * recordings actually began, so the field an operator reads to
 * sanity-check sync was structurally incapable of showing a sync
 * problem. Worse than a blank row: a blank row prompts a question.
 *
 * The real per-camera stamps were already in hand. `VideoTile` took
 * `recordingStartedAt` and both call sites passed it
 * (`tee_recording_started_at` / `green_recording_started_at`, served
 * by admin.py) -- it was used for the viewer's clock overlay and
 * ignored by the meta rows directly beneath it. The camera-event
 * panel in the same file had the rule written down already: prefer
 * each camera's own stamp, fall back to the shared time MARKED
 * approximate "rather than passing off as measured".
 *
 * This test evaluates the tile's own derivation rather than matching
 * its spelling, so it fails if the precedence is reversed or dropped.
 *
 * node tools/raw_card_starts_test.mjs
 */
import { readFileSync } from "node:fs";

let failed = [];
const check = (label, got, want = true) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log("  " + label.padEnd(60) + (ok ? "ok" : `FAIL got ${JSON.stringify(got)}`));
  if (!ok) failed.push(label);
};

const wiz = readFileSync("frontend/src/pages/AdminProduction.jsx", "utf8");

console.log('The two raw tiles must not print the same "Starts" by construction.');

console.log("\n1. the tile derives a start from the per-camera stamp");
const mAt = wiz.match(/const startedAt = (.+);/);
const mApx = wiz.match(/const startedApprox = (.+);/);
check("VideoTile derives `startedAt`", !!mAt);
check("...and whether it had to approximate", !!mApx);

// BEHAVIOUR, NOT SPELLING. Run the tile's own expressions.
const derive = (mAt && mApx)
  ? new Function("recordingStartedAt", "startsAt",
                 `return { at: ${mAt[1]}, approx: ${mApx[1]} };`)
  : () => ({ at: null, approx: null });

const BASE = "2026-12-04T13:20:36Z";   // the upload's shared capture time
const TEE  = "2026-12-04T13:20:36Z";   // tee Pi's own first frame
const GRN  = "2026-12-04T13:20:31Z";   // green rolled 5s EARLIER

check("the camera's own stamp wins over the shared one",
      derive(GRN, BASE).at, GRN);
check("...and is not flagged approximate", derive(GRN, BASE).approx, false);
check("with no camera stamp it falls back to the shared one",
      derive(null, BASE).at, BASE);
check("...and says so", derive(null, BASE).approx, true);
check("with neither, nothing is invented", !!derive(null, null).at, false);

console.log("\n2. #2058: one base time, two cameras, two different starts");
// THE REGRESSION ITSELF. Same base_captured_at under both tiles; the
// tiles must still disagree, because the recordings do.
check("the tee and green tiles no longer agree by construction",
      derive(TEE, BASE).at !== derive(GRN, BASE).at);
check("...and the gap between them is the delta the cut is placed by",
      (Date.parse(derive(GRN, BASE).at) - Date.parse(derive(TEE, BASE).at)) / 1000,
      -5);

console.log("\n3. the meta rows read that, not the shared field");
const _a = wiz.indexOf('<MetaRow\n          k="Starts"');
const _b = wiz.indexOf('</div>', wiz.indexOf('k="Ends"'));
// NOT VACUOUSLY. A slice that failed to anchor is empty, and every
// /.../.test(rows) below then reports what the reader wants to hear --
// the negative check especially, which is the regression itself.
check("the Starts/Ends rows were located", _a > 0 && _b > _a);
const rows = (_a > 0 && _b > _a) ? wiz.slice(_a, _b) : "\u0000unanchored";
check("Starts renders the derived stamp", /fmtDateTime\(startedAt\)/.test(rows));
check("Ends is measured from it too",
      /addSeconds\(startedAt, durationSec\)/.test(rows));
// The exact bug: either row reaching for the shared field again.
check("neither row reads `startsAt` directly any more",
      /fmtDateTime\(startsAt\)|addSeconds\(startsAt,/.test(rows), false);
check("an approximated time is labelled in the row itself",
      /startedApprox \? " \(approx\)"/.test(rows));

console.log("\n4. the call sites still hand each tile its own camera's stamp");
check("the tee tile gets the tee Pi's stamp",
      /recordingStartedAt=\{row\.tee_recording_started_at\}/.test(wiz));
check("the green tile gets the green Pi's stamp",
      /recordingStartedAt=\{row\.dual_camera \? row\.green_recording_started_at : null\}/
        .test(wiz));

console.log(failed.length ? `\n${failed.length} FAILED` : "\nall ok");
process.exit(failed.length ? 1 : 0);
