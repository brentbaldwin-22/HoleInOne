/**
 * A saved swing and the cut it was opened from must be the same shot.
 *
 * #1910 SWING 1, WHICH COST SEVERAL DAYS. Pressing Produce Clip on
 * swing 1's cut opened the map at f6916 -- about 115s into the
 * recording, the THIRD swing -- with 295 plotted tracer points and 25
 * descent points already on it, under a header reading "swing 1". It
 * produced the third swing's clip. Nothing downstream was broken:
 * `link_produced_cut` refused to file it under swing 1 because the
 * seconds disagreed, the claim filed it under swing 3 where it
 * genuinely belonged, and swing 1 kept its NO CLIP card however many
 * times it was produced.
 *
 * THE CAUSE. A re-cut deletes the listener's cuts and writes the new
 * ones renumbered 0..n-1 (`for idx, hit in enumerate(hits)`), while
 * `_clear_previous` deliberately leaves the saved swings alone --
 * correctly, they are operator work. But the swings are keyed by that
 * same index and nothing reconciles the two. After a re-cut, slot 0
 * can describe a swing anywhere in the recording.
 *
 * Production Flow then matched cut to swing BY INDEX and passed
 * `seed: null`, so the wizard had the saved record and nothing to
 * check it against. The record won, as it is supposed to -- there was
 * simply no longer anything saying it was about a different shot.
 *
 * node tools/stale_slot_test.mjs
 */
import { readFileSync } from "node:fs";

let failed = [];
const check = (label, got, want = true) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log("  " + label.padEnd(58) + (ok ? "ok" : `FAIL got ${JSON.stringify(got)}`));
  if (!ok) failed.push(label);
};

const flow = readFileSync("frontend/src/pages/AdminProductionFlow.jsx", "utf8");
const wiz = readFileSync("frontend/src/pages/AdminProduction.jsx", "utf8");

console.log("A saved swing and the cut it was opened from must be the same shot.");

console.log("\n1. the cut's window reaches the wizard");
// THE ONE-LINE CAUSE. Matching by idx is right; discarding the cut
// was what left nothing to check the saved record against.
check("the matched branch no longer passes seed: null",
      /swingPos: _pos, addNew: false, seed \}\)/.test(flow));
// AS CODE, NOT AS PROSE. The first version of this matched the
// comment that quotes the old line and reported the bug still there.
check("...and no setEditing call passes seed: null any more",
      /setEditing\(\{[^}]*seed: null/.test(flow), false);
check("the cut still seeds its own frames",
      /start_frame: k\.start_frame/.test(flow)
      && /end_frame: k\.end_frame/.test(flow));
check("and the idx match is kept, so a save still patches the slot",
      /\(sw\?\.idx \?\? -1\) === seed\.idx/.test(flow));

console.log("\n2. the wizard compares them");
check("a mismatch is computed", /const cutMismatch = useMemo\(/.test(wiz));
check("...from the saved strike and the cut's window",
      /Number\(swing\.impact_frame\)/.test(wiz)
      && /Number\(seed\.start_frame\)/.test(wiz));
check("...with a margin, because they are measured differently",
      /_pad/.test(wiz) && /fps\) \|\| 60\) \* 1\.0/.test(wiz));
// Until the operator presses start-over, the saved record still wins
// outright: a caller's idea of the impact frame must not quietly move
// one somebody has already set.
check("the saved record still wins until start-over",
      /: _saved\);/.test(wiz)
      && /const _saved = swings\[swingPos\] \|\| \{\}/.test(wiz));

console.log("\n3. it is said across the top, not tucked in a panel");
// Everything else on that screen reads correct while this is true.
check("the banner renders", /\{cutMismatch && \(/.test(wiz));
check("...in the error colour", /className="card err-text"/.test(wiz));
check("...naming the saved frame and the cut's range",
      /cutMismatch\.saved/.test(wiz) && /cutMismatch\.from/.test(wiz)
      && /cutMismatch\.to/.test(wiz));
check("...and why a slot ends up holding another shot's work",
      /renumbers the cuts from scratch/.test(wiz));

console.log("\n4. and there is a way out of it");
check("start-over is offered", /reseedFromCut\(\)/.test(wiz));
check("it clears the tee points", /function reseedFromCut[\s\S]{0,400}setMarks\(\{\}\)/.test(wiz));
check("...the arc", /function reseedFromCut[\s\S]{0,400}setArcFrames\(\[\]\)/.test(wiz));
check("...the descent and the landing",
      /function reseedFromCut[\s\S]{0,500}setGreenMarks\(\{\}\)/.test(wiz)
      && /function reseedFromCut[\s\S]{0,500}setLandingFrameState\(null\)/.test(wiz));
check("...and takes the strike from the cut",
      /function reseedFromCut[\s\S]{0,700}Number\(seed\.impact_frame\)/.test(wiz));
check("nothing is saved until the operator saves",
      /NOT SAVED HERE/.test(wiz));

console.log("\n4b. start-over moves the FRAMES, not just the points");
// THE FIRST VERSION DID NOT. It cleared the marks and set the impact
// frame, and left the operator looking at the right warning and the
// wrong frames: the stepper is bounded by the swing record's own
// start/end, and the dots come from its track, both still the stale
// record's. "It removed all plot points but it didn't allow me to
// work off of the correct frames."
check("the whole record is re-pointed at the cut",
      /reseeded && seed/.test(wiz));
check("...so the stepper's bounds come from the cut",
      /start_frame: seed\.start_frame/.test(wiz)
      && /end_frame: seed\.end_frame/.test(wiz));
check("...and the stale track is gone with it",
      /ball_track_frames/.test(wiz)
      && !/reseeded && seed[\s\S]{0,400}ball_track_frames/.test(wiz));
check("the slot is still this swing, so labels and the save agree",
      /idx: _saved\.idx \?\? seed\.idx/.test(wiz));
check("...and it replaces this swing's draft, not adds one",
      /clip_id: _saved\.clip_id/.test(wiz));
check("the handler raises the flag", /setReseeded\(true\)/.test(wiz));
check("the stepper reads the record, which is why this was the fix",
      /frameLo=\{swing\.start_frame/.test(wiz));
// AND THE BANNER GOES, because the record it was complaining about is
// no longer the one in play. It clears through `swing`, not through a
// second flag that could disagree with it.
check("the banner is driven by the record in play",
      /Number\(swing\.impact_frame\)/.test(wiz));

console.log("\n4c. and the view actually goes to the frame");
// "It clears everything but is still showing the wrong initial frame."
// `startFrame` could not do this: the canvas honours it only while its
// own frame is still null, deliberately, because re-reading it would
// yank the view while the operator is stepping -- and the canvas
// reports its frame back up INTO `startFrame`, so a change can never
// be told from the echo.
check("the canvas takes a jump signal", /^  seek,$/m.test(wiz));
check("...applied once per token", /seekDone\.current/.test(wiz));
check("...and start-over bumps it",
      /setTeeSeek\(\{ frame: _to, n: \(teeSeek\?\.n \|\| 0\) \+ 1 \}\)/
        .test(wiz));
check("the tee canvas is given it", /seek=\{teeSeek\}/.test(wiz));
check("the open-on-a-frame guard is left alone",
      /setViewFrame\(\(f\) => \(f == null/.test(wiz));

// THE ORDERING THAT BIT TWICE ALREADY. The jump and the new window
// arrive together; clamping into the window being replaced lands on
// the old swing's edge, which is the bug. Run the predicate.
const seekStep = (tok, done, frame, lo, hi) => {
  if (!tok || tok.n == null) return { done, view: null };
  if (tok.n === done) return { done, view: null };
  if (!Number.isFinite(frame)) return { done: tok.n, view: null };
  if (frame < lo || frame > hi) return { done, view: null };   // not consumed
  return { done: tok.n, view: frame };
};
const tok = { frame: 2227, n: 1 };
// Arriving while the bounds are still the stale record's.
check("a jump into a window that has not caught up is held",
      seekStep(tok, null, 2227, 6796, 7243), { done: null, view: null });
// The same token, once they have.
check("...and lands as soon as it has",
      seekStep(tok, null, 2227, 2047, 2767), { done: 1, view: 2227 });
check("a consumed token does not fire again",
      seekStep(tok, 1, 2227, 2047, 2767), { done: 1, view: null });
check("no token, no jump", seekStep(null, null, 2227, 2047, 2767),
      { done: null, view: null });

console.log("\n5. the rule itself, on #1910's real numbers");
// Reproduced rather than described: the predicate is small enough to
// run, and a margin that silently swallowed a 6000-frame gap would
// leave the bug in place while the test passed.
const judge = (savedImpact, a, b, fps = 60) => {
  const pad = Math.max(30, Math.round((fps || 60) * 1.0));
  if (![savedImpact, a, b].every(Number.isFinite)) return null;
  return (savedImpact >= a - pad && savedImpact <= b + pad) ? null : "mismatch";
};
// Swing 1's cut on #1910: a 12s cut at the start of the recording.
check("f6916 against swing 1's cut f2047-f2767 is caught",
      judge(6916, 2047, 2767), "mismatch");
// The same record against the cut it IS of.
check("f6916 against f6796-f7243 is fine", judge(6916, 6796, 7243), null);
check("a frame just outside is still fine, within the margin",
      judge(6810, 6850, 7243), null);
check("a frame well outside is not", judge(5000, 6850, 7243), "mismatch");
check("an unplotted slot is never accused", judge(NaN, 2047, 2767), null);
// AND AFTER START-OVER the record's strike IS the cut's, so the same
// predicate clears without needing a second flag to remember it.
check("the cut's own strike clears it", judge(2227, 2047, 2767), null);

if (failed.length) {
  console.log(`\nFAILED (${failed.length}): ${failed.join("; ")}`);
  process.exit(1);
}
console.log("\nall ok");
