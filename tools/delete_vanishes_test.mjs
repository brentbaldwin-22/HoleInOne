/**
 * A deleted card goes on the click, not when the reload says so.
 *
 * WHAT IT WAS. Press delete on a recording in Production Flow, press
 * yes, and the card sat there for about five seconds before
 * vanishing. Nothing was broken: the handler awaited the delete, then
 * awaited `load()` — five requests, one of which probes a video file
 * per row for its duration — and only then did the row leave the
 * page. The recording was gone on the server the whole time; the page
 * was waiting to be told something it already knew. Long enough to
 * press delete again, and long enough to doubt the button.
 *
 * WHAT IS PINNED HERE.
 *
 *   The row is hidden the moment the delete starts, and the hide
 *   covers the whole band: a recording's cuts and drafts cannot stay
 *   on the page after the recording itself has gone.
 *
 *   IT COMES BACK IF THE SERVER REFUSES. A recording whose clip has
 *   been broadcast is not deletable — a retraction is a decision made
 *   about that clip, not a side effect of tidying up. An optimistic
 *   hide with no way back would read as a row that vanished and
 *   returned on the next reload, with the error attached to nothing.
 *
 *   THE SUMMARY AGREES WITH THE COLUMN. "2 cuts" over one cut card is
 *   the same confusion as the card that would not go away.
 *
 *   PRUNED, NOT CLEARED, on reload: `load` runs whenever anybody's
 *   job finishes, and a blanket clear would flash back a row whose
 *   delete was still in flight.
 *
 *   node tools/delete_vanishes_test.mjs
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import {
  emptyVanished, isVanished, markVanished, pruneVanished, restoreVanished,
} from "../frontend/src/pages/vanishing.js";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const FAILED = [];
let RAN = 0;
const ok_ = (label, cond, detail = "") => {
  RAN += 1;
  console.log("%s %s%s", cond ? "ok  " : "FAIL", label,
              cond ? "" : `  (${detail})`);
  if (!cond) FAILED.push(label);
};

// The page's own predicate, as it is written in the component.
const visible = (v, kind) => (x) => (
  !v[kind].has(x.id) && !v.raw.has(x.long_upload_id));

const RAW = [{ id: 2094 }, { id: 2093 }];
const CUTS = [{ id: 11, long_upload_id: 2094 },
              { id: 12, long_upload_id: 2094 },
              { id: 13, long_upload_id: 2093 }];
const CLIPS = [{ id: 71, long_upload_id: 2094 },
               { id: 72, long_upload_id: 2093 }];

// ── 1. deleting a recording takes its whole band ─────────────────
{
  const v = markVanished(emptyVanished(), "raw", 2094);
  ok_("the recording goes", !RAW.filter((r) => !v.raw.has(r.id))
      .some((r) => r.id === 2094));
  ok_("...and the other one stays",
      RAW.filter((r) => !v.raw.has(r.id)).length === 1);
  ok_("...its cuts go with it",
      CUTS.filter(visible(v, "cut")).every((k) => k.long_upload_id !== 2094),
      JSON.stringify(CUTS.filter(visible(v, "cut"))));
  ok_("...its clips go with it",
      CLIPS.filter(visible(v, "clip")).every((c) => c.long_upload_id !== 2094));
  ok_("...and the other recording's rows are untouched",
      CUTS.filter(visible(v, "cut")).length === 1
      && CLIPS.filter(visible(v, "clip")).length === 1);
}

// ── 2. deleting one cut leaves the recording ─────────────────────
{
  const v = markVanished(emptyVanished(), "cut", 11);
  const left = CUTS.filter(visible(v, "cut"));
  ok_("the cut goes", !left.some((k) => k.id === 11));
  ok_("...and its recording's other cut stays",
      left.some((k) => k.id === 12));
  ok_("...and the recording itself stays",
      RAW.filter((r) => !v.raw.has(r.id)).length === 2);
  ok_("...and its clips stay", CLIPS.filter(visible(v, "clip")).length === 2);
}

// ── 3. the summary counts what the column shows ──────────────────
{
  const v = markVanished(emptyVanished(), "cut", 11);
  const shown = CUTS.filter(visible(v, "cut"))
    .filter((k) => k.long_upload_id === 2094).length;
  const tallied = CUTS.filter(visible(v, "cut"))
    .reduce((m, k) => (k.long_upload_id === 2094 ? m + 1 : m), 0);
  ok_("the band's cut count matches its cut cards", shown === tallied,
      `${tallied} counted, ${shown} shown`);
  ok_("...and it is one, not two", shown === 1, shown);
}

// ── 4. a refusal puts it back ────────────────────────────────────
{
  let v = markVanished(emptyVanished(), "raw", 2094);
  ok_("hidden while the delete is out", isVanished(v, "raw", 2094));
  v = restoreVanished(v, "raw", 2094);
  ok_("restored when the server refuses", !isVanished(v, "raw", 2094));
  ok_("...and the band is on the page again",
      RAW.filter((r) => !v.raw.has(r.id)).length === 2);
  ok_("...with its cuts", CUTS.filter(visible(v, "cut")).length === 3);
}

// ── 5. pruned against the server, not cleared ────────────────────
{
  // A delete that landed: the reload no longer carries the row.
  const v = markVanished(emptyVanished(), "raw", 2094);
  const after = pruneVanished(v, { raw: [2093], cut: [13], clip: [72] });
  ok_("an id the reload no longer carries is dropped",
      !isVanished(after, "raw", 2094));
}
{
  // A delete still in flight, and a reload that fired for some other
  // reason — the active-work tick calls `load` whenever anybody's job
  // finishes. The row must stay hidden.
  const v = markVanished(emptyVanished(), "raw", 2094);
  const after = pruneVanished(v, {
    raw: [2094, 2093], cut: [11, 12, 13], clip: [71, 72] });
  ok_("test_an_unrelated_reload_does_not_flash_the_row_back",
      isVanished(after, "raw", 2094),
      "a blanket clear would un-hide a delete that is still out");
}
{
  const v = emptyVanished();
  ok_("a prune that changes nothing returns the same object",
      pruneVanished(v, { raw: [1], cut: [], clip: [] }) === v,
      "a new object every reload re-renders every column for nothing");
}
{
  const v = markVanished(emptyVanished(), "cut", 11);
  ok_("...and one that does returns a new one",
      pruneVanished(v, { raw: [], cut: [], clip: [] }) !== v);
}

// ── 6. the helpers do not mutate what they are given ─────────────
{
  const v = emptyVanished();
  const after = markVanished(v, "raw", 2094);
  ok_("mark leaves the previous state alone",
      v.raw.size === 0 && after.raw.size === 1,
      `${v.raw.size} / ${after.raw.size}`);
  const back = restoreVanished(after, "raw", 2094);
  ok_("...and so does restore",
      after.raw.size === 1 && back.raw.size === 0);
}
{
  const v = emptyVanished();
  ok_("an unknown kind is ignored rather than crashing",
      markVanished(v, "nonsense", 1) === v);
  ok_("...and so is a missing id", markVanished(v, "raw", null) === v);
}

// ── 7. the page actually uses it ─────────────────────────────────
const src = readFileSync(
  join(ROOT, "frontend/src/pages/AdminProductionFlow.jsx"), "utf8");

ok_("the page imports the helpers", /from "\.\/vanishing\.js"/.test(src));
const rm = src.slice(src.indexOf("async function removeRaw"),
                     src.indexOf("async function openWork"));
ok_("deleting a recording hides it", /markVanished\(v, "raw"/.test(rm));
ok_("...before the request goes out",
    rm.indexOf("markVanished") < rm.indexOf("api.flowDeleteRaw"),
    "hiding it after the await is the five seconds all over again");
ok_("...and restores it if the delete is refused",
    /restoreVanished\(v, "raw"/.test(rm));

const rem = src.slice(src.indexOf("async function remove("),
                      src.indexOf("async function startOver"));
ok_("the shared row-removing helper hides first",
    rem.indexOf("markVanished") < rem.indexOf("await fn("), rem.slice(0, 80));
ok_("...and restores on failure", /restoreVanished\(/.test(rem));

for (const [what, call] of [
  ["a cut", 'remove(`cutdel-${k.id}`, api.flowDeleteCut'],
  ["a draft", "remove(`del-${c.id}`"],
  ["a clip", "remove(`cdel-${c.id}`, api.flowDeleteClip"],
]) {
  ok_(`deleting ${what} goes through it`, src.includes(call), call);
}
ok_("no delete still routes through plain act()",
    !/act\(`(cutdel|del|cdel)-/.test(src),
    "act() reloads before the row leaves, which is the bug");
ok_("the band list drops hidden recordings",
    /bands\s*\n?\s*\.filter\(\(uid\) => !vanished\.raw\.has\(uid\)\)/
      .test(src));
ok_("the reload prunes rather than clears",
    /pruneVanished\(v, \{/.test(src) && !/setVanished\(emptyVanished\(\)\)/
      .test(src));
ok_("one predicate feeds both the counts and the columns",
    (src.match(/visible\("cut"\)/g) || []).length >= 2
    && (src.match(/visible\("clip"\)/g) || []).length >= 2,
    "the summary and the column have to be filtered the same way");

console.log("\n%s  %d check(s)%s",
            FAILED.length ? "FAILED" : "all good", RAN,
            FAILED.length ? `  ${FAILED.join(", ")}` : "");
process.exit(FAILED.length ? 1 : 0);
