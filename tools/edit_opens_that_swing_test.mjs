/**
 * Pressing Edit on a draft opens THAT swing, or none.
 *
 * #2099, 8 Dec. Two hand-made cuts, swing 1001 and swing 1002, each
 * with a draft. Pressing Edit on swing 1002's draft opened swing
 * 1001: the header read swing 1001, 1001's plotted tracer was on the
 * map, and a save would have written 1002's work over 1001's record.
 *
 * THE LINE.
 *
 *     const pos = arr.findIndex((sw) => sw?.clip_id != null
 *                               && sw.clip_id === clip.id);
 *     setEditing({ row, swingPos: pos >= 0 ? pos : 0, addNew: false });
 *
 * `pos >= 0 ? pos : 0`. A lookup that could not find its row opened
 * row zero, and row zero is a real swing with a real plot on it. The
 * operator is shown a map; nothing on it says it is the wrong swing.
 *
 * The sibling path has been right for a while: Produce Clip matches
 * by swing NUMBER and, finding nothing, opens a new swing that knows
 * its own number so the save appends under it. Edit matched on one
 * key only, and guessed when it missed.
 *
 * WHAT IS PINNED. That an unmatched draft returns -1 rather than 0;
 * that the swing number is tried when the stamp is missing; that the
 * cut travels alongside so the wizard's own mismatch check has
 * something to check against; and that a new record is given the
 * number it belongs to rather than one past the highest, which on a
 * hand-cut recording invents a swing 1003 beside the 1002 being
 * edited.
 *
 *   node tools/edit_opens_that_swing_test.mjs
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import { cutForClip, seedFromCut, swingForClip } from
  "../frontend/src/pages/swingForClip.js";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const FAILED = [];
let RAN = 0;
const ok_ = (label, cond, detail = "") => {
  RAN += 1;
  console.log("%s %s%s", cond ? "ok  " : "FAIL", label,
              cond ? "" : `  (${detail})`);
  if (!cond) FAILED.push(label);
};

// ── #2099 as it was ──────────────────────────────────────────────
// Hand-made cuts number from MANUAL_IDX_BASE = 1000 and display as
// idx + 1, so "swing 1001" is idx 1000 and "swing 1002" is idx 1001.
const CUTS = [
  { id: 501, long_upload_id: 2099, idx: 1000, impact_frame: 1135,
    start_frame: 981, end_frame: 1592 },
  { id: 502, long_upload_id: 2099, idx: 1001, impact_frame: 2487,
    start_frame: 2333, end_frame: 2944 },
];
const DRAFT_1001 = { id: 9001, long_upload_id: 2099, cut_idx: 1000,
                     audio_cut_id: 501 };
const DRAFT_1002 = { id: 9002, long_upload_id: 2099, cut_idx: 1001,
                     audio_cut_id: 502 };

// ── 1. the exact key ─────────────────────────────────────────────
{
  const swings = [{ idx: 1000, clip_id: 9001 }, { idx: 1001, clip_id: 9002 }];
  const a = swingForClip(swings, DRAFT_1001, CUTS);
  const b = swingForClip(swings, DRAFT_1002, CUTS);
  ok_("swing 1001's draft opens swing 1001",
      a.pos === 0 && a.how === "clip id", JSON.stringify(a));
  ok_("swing 1002's draft opens swing 1002",
      b.pos === 1 && b.how === "clip id", JSON.stringify(b));
}

// ── 2. THE BUG: 1002 has no record, and must not open 1001 ───────
{
  // Exactly the shape #2099 was in: one saved swing, two drafts.
  const swings = [{ idx: 1000, clip_id: 9001, impact_frame: 1101 }];
  const got = swingForClip(swings, DRAFT_1002, CUTS);
  ok_("test_an_unmatched_draft_is_not_swing_one",
      got.pos === -1,
      `opened position ${got.pos} — row zero is a real swing with a `
      + "real plot on it");
  ok_("...and says it matched nothing", got.how === "none", got.how);
  ok_("...while swing 1001's own draft still opens 1001",
      swingForClip(swings, DRAFT_1001, CUTS).pos === 0);
}

// ── 3. the swing number, when the stamp is missing ───────────────
{
  // An older record, or one whose produce never stamped `clip_id`.
  const swings = [{ idx: 1000 }, { idx: 1001 }];
  const got = swingForClip(swings, DRAFT_1002, CUTS);
  ok_("a record with no clip_id is found by its swing number",
      got.pos === 1 && got.how === "swing number", JSON.stringify(got));
}
{
  // AND THE STAMP STILL WINS. A re-cut renumbers the cuts while the
  // saved swings keep the indices they were plotted under, so the
  // number can point somewhere else entirely; the stamp cannot.
  const swings = [{ idx: 1001, clip_id: 9001 }, { idx: 1000, clip_id: 9002 }];
  const got = swingForClip(swings, DRAFT_1002, CUTS);
  ok_("the stamp beats the number when they disagree",
      got.pos === 1 && got.how === "clip id", JSON.stringify(got));
}
{
  const swings = [{ idx: 1000, clip_id: 7777 }];
  ok_("a stamp pointing at another clip is not a match",
      swingForClip(swings, DRAFT_1002, CUTS).pos === -1);
}

// ── 4. the cut travels with it ───────────────────────────────────
{
  const got = swingForClip([{ idx: 1000, clip_id: 9001 }], DRAFT_1002, CUTS);
  ok_("the draft's own cut is passed along",
      got.seed && got.seed.idx === 1001 && got.seed.impact_frame === 2487,
      JSON.stringify(got.seed));
  ok_("...with the window the wizard bounds its stepper by",
      got.seed.start_frame === 2333 && got.seed.end_frame === 2944);
}
{
  // `_clear_previous` nulls `audio_cut_id` rather than deleting the
  // clip, so a re-cut leaves drafts whose link is gone.
  const orphan = { ...DRAFT_1002, audio_cut_id: null };
  ok_("an unpointed draft still finds its cut by swing number",
      cutForClip(CUTS, orphan)?.id === 502,
      JSON.stringify(cutForClip(CUTS, orphan)));
}
{
  ok_("no cut row still yields the swing number",
      seedFromCut(null, DRAFT_1002)?.idx === 1001);
  ok_("...and nothing at all yields null",
      seedFromCut(null, { id: 1 }) === null);
}

// ── 5. the number is what stops a swing 1003 ─────────────────────
//
// The wizard appends `swing.idx ?? max(idx) + 1`. Opening a new
// record with no seed on this recording would file swing 1002's work
// under 1002 — one past the highest of 1000 and 1001 — which is a
// swing nobody asked for sitting beside the one being edited.
{
  const swings = [{ idx: 1000 }, { idx: 1001 }];
  const seed = swingForClip(swings, DRAFT_1002, CUTS).seed;
  const newIdx = seed?.idx != null
    ? seed.idx : Math.max(...swings.map((s) => s.idx ?? 0)) + 1;
  ok_("a new record is filed under the swing being edited",
      newIdx === 1001, `${newIdx} — the wizard would have invented one`);
}

// ── 6. nothing to go on ──────────────────────────────────────────
{
  ok_("an empty recording matches nothing",
      swingForClip([], DRAFT_1002, CUTS).pos === -1);
  ok_("...and so does a missing swings array",
      swingForClip(undefined, DRAFT_1002, CUTS).pos === -1);
  ok_("a draft with no cut_idx and no stamp matches nothing",
      swingForClip([{ idx: 1000 }], { id: 9003, long_upload_id: 2099 },
                   CUTS).pos === -1);
  ok_("no clip at all is handled", swingForClip([], null, CUTS).pos === -1);
  ok_("junk entries are skipped rather than thrown on",
      swingForClip([null, undefined, { idx: 1001 }], DRAFT_1002, CUTS)
        .pos === 2);
}

// ── 7. the page uses it, and no longer guesses ───────────────────
const src = readFileSync(
  join(ROOT, "frontend/src/pages/AdminProductionFlow.jsx"), "utf8");
const fn = src.slice(src.indexOf("async function openEditor"),
                     src.indexOf("async function act("));
ok_("openEditor is still there", fn.length > 200);
// ONE OF IT. A second `async function openEditor` is legal JavaScript
// -- the later declaration simply wins -- so a botched edit that
// duplicated the function built clean and ran the OLD body, with the
// new module imported and never called. Nothing else here would have
// noticed.
ok_("...exactly once",
    (src.match(/async function openEditor\(/g) || []).length === 1,
    `${(src.match(/async function openEditor\(/g) || []).length} `
    + "definitions — the last one wins and the rest are dead");
ok_("...and resolves through the shared lookup",
    /swingForClip\(\s*\n?\s*row\.edit_metrics\?\.swings, clip, cuts\)/
      .test(fn), "it has to see the cuts to pass one along");
ok_("test_the_fallback_to_row_zero_is_gone",
    !/pos >= 0 \? pos : 0/.test(src),
    "this is the bug, verbatim");
ok_("...and an unmatched draft opens a new swing instead",
    /swingPos: null, addNew: true, seed/.test(fn));
ok_("...and says so rather than opening blank with no explanation",
    /not filed under any saved swing/.test(fn));
ok_("a matched draft still patches its own record",
    /swingPos: pos, addNew: false, seed/.test(fn));

console.log("\n%s  %d check(s)%s",
            FAILED.length ? "FAILED" : "all good", RAN,
            FAILED.length ? `  ${FAILED.join(", ")}` : "");
process.exit(FAILED.length ? 1 : 0);
