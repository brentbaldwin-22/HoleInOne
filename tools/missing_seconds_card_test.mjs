/**
 * A recording with holes in it has to SAY so on the card.
 *
 * The ring records one-second segments and the extract concatenates
 * them, so a segment it never wrote leaves no trace: the file closes
 * over the hole and runs contiguously. Two things follow, and the
 * card used to show neither.
 *
 * It is the choppiness. "The video is still choppy on occasion" was
 * diagnosable only by reading the Pi's logs, because the count the
 * ring already computed went to the heartbeat and nowhere else.
 *
 * And it is half of why green cuts go wrong. The other half is the
 * tee->green offset, which the row already showed. A cut placed by
 * `green = tee - delta` is right only while both files' clocks run
 * with wall time, so the same offset could look right on one shot
 * and five seconds out on the next depending on what the ring
 * dropped. With only the offset on screen there was no way to tell
 * the two apart.
 *
 * node tools/missing_seconds_card_test.mjs
 */
import { readFileSync } from "node:fs";

let failed = [];
const check = (label, got, want = true) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log("  " + label.padEnd(62) + (ok ? "ok" : `FAIL got ${JSON.stringify(got)}`));
  if (!ok) failed.push(label);
};

const prod = readFileSync("frontend/src/pages/AdminProduction.jsx", "utf8");
const flow = readFileSync("frontend/src/pages/AdminProductionFlow.jsx", "utf8");
const back = readFileSync("backend/app/routers/production_flow.py", "utf8");
const admin = readFileSync("backend/app/routers/admin.py", "utf8");

console.log("A recording with holes in it has to say so on the card.");

console.log("\n1. the tile totals the holes, and runs the real expressions");
const mH = prod.match(/const holes = (.+);/);
const mS = prod.match(/const holeSec = ([\s\S]+?);\n/);
check("the tile derives `holes`", !!mH);
check("...and a total", !!mS);
const tally = (mH && mS)
  ? new Function("gaps", `const holes = ${mH[1]}; const holeSec = ${mS[1]};
                          return { holes, holeSec };`)
  : () => ({ holes: null, holeSec: null });

check("two holes are totalled", tally([[10, 5], [40, 2]]).holeSec, 7);
// Guarded: when the derivation is missing entirely this is null,
// and a crash here would hide every check below it.
check("...and counted", (tally([[10, 5], [40, 2]]).holes || []).length, 2);
// NULL AND [] ARE DIFFERENT CLAIMS, and neither earns a row: a
// "Missing 0s" under every healthy clip buries the one that matters.
check("a measured-clean recording totals zero", tally([]).holeSec, 0);
check("an unmeasured one totals zero too", tally(null).holeSec, 0);
check("...but is not mistaken for measured", tally(null).holes, null);
check("a measured-clean one IS known to be measured",
      Array.isArray(tally([]).holes));
// Junk from the wire must not render NaN into the card.
check("a malformed entry does not poison the total",
      tally([[10, null], [20, 3]]).holeSec, 3);

console.log("\n2. the row appears only when there is something to say");
check("the Missing row is gated on a non-zero total",
      /\{holeSec > 0 && \(/.test(prod));
check("...and sits with Length, which it contradicts",
      prod.indexOf('k="Missing"') > prod.indexOf('k="Length"')
      && prod.indexOf('k="Missing"') < prod.indexOf('k="Frames"'));

console.log("\n3. each tile is given its OWN camera's holes");
// THE MISTAKE THIS FILE ALREADY MADE ONCE. Both tiles were handed
// `row.base_captured_at` for "Starts", so the field could not
// disagree between them however far apart the recordings began.
// Handing both tiles the same gap map would repeat it exactly.
check("the tee tile gets the tee map", /gaps=\{row\.tee_gaps\}/.test(prod));
check("the green tile gets the green map",
      /gaps=\{row\.dual_camera \? row\.green_gaps : null\}/.test(prod));
check("the event panel's tiles too",
      /gaps=\{ev\.tee_gaps\}/.test(prod) && /gaps=\{ev\.green_gaps\}/.test(prod));
check("...and the two are never the same expression",
      /gaps=\{row\.tee_gaps\}[\s\S]*gaps=\{row\.tee_gaps\}/.test(prod), false);

console.log("\n4. the backend sends them");
// THROUGH THE PARSER, not off the column. These pinned the exact
// expression -- `"tee_gaps": (` and `"tee_gaps": r.tee_gaps` -- so
// wrapping them in `parse_gaps`, which is MORE of what this section
// is checking, read as the fields having been dropped. What matters
// is that both rows carry both maps and that a map the backend
// refuses cannot reach the browser, which now does this arithmetic
// too for the flight time.
check("upload rows carry both maps",
      /"tee_gaps": parse_gaps\(/.test(admin)
      && /"green_gaps": parse_gaps\(/.test(admin));
check("camera-event rows carry both maps",
      /"tee_gaps": parse_gaps\(r\.tee_gaps\)/.test(admin)
      && /"green_gaps": parse_gaps\(r\.green_gaps\)/.test(admin));
check("...so a map the produce threw away cannot reach the page",
      (admin.match(/"(tee|green)_gaps": parse_gaps\(/g) || []).length === 4);
check("the flow row summarises them", /def _gap_fields\(db, row\)/.test(back));
check("...and spreads them onto the row", /\*\*_gap_fields\(db, row\),/.test(back));
check("...reporting seconds and how many stretches",
      /"tee_missing_sec"/.test(back) && /"tee_gap_count"/.test(back)
      && /"green_missing_sec"/.test(back) && /"green_gap_count"/.test(back));

console.log("\n5. the flow row shows them next to the offset they break");
const _o = flow.indexOf("tee→green offset");
const _m = flow.indexOf("r.tee_missing_sec > 0 || r.green_missing_sec > 0");
check("the holes are rendered", _m > 0);
check("...directly after the offset, which they explain", _m > _o);
check("...and only when there are some", /\{\(r\.tee_missing_sec > 0 \|\| r\.green_missing_sec > 0\) && \(/.test(flow));

console.log(failed.length ? `\n${failed.length} FAILED` : "\nall ok");
process.exit(failed.length ? 1 : 0);
