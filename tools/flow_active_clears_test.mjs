/**
 * The flow strip stops saying RUNNING when the run stops.
 *
 * WHAT THE OPERATOR SAW. Cut a recording by hand in the cutting
 * room, finish, close it — and the Production Flow page goes on
 * showing "WORKING · Listening for strikes" over the strip and
 * RUNNING on the raw card, for as long as the page stays open. The
 * listener had stopped minutes earlier. Nothing downstream was
 * wrong, which is exactly why it lasted: it cost confidence in the
 * page rather than costing a clip.
 *
 * THE CAUSE, and it is one React 18 hands you with a straight face.
 * The tick that folds `/flow/active` into the page's `runs` map
 * cleared the flags of anything that had stopped, in a loop inside
 * the `setRuns` updater:
 *
 *     setRuns((s) => {
 *       ...
 *       for (const id of activeIds.current) {       // read LATE
 *         if (now.has(id) || polling.current.has(id)) continue;
 *         next[id] = { ...cleared };
 *       }
 *       return next;
 *     });
 *     activeIds.current = now;                      // ran FIRST
 *
 * `createRoot` batches, so the updater is queued and invoked at
 * render time — after the two lines below it have run. By then
 * `activeIds.current` WAS `now`, so the loop walked the recordings
 * that are running right now, `now.has(id)` was true for every one,
 * and it cleared nothing. The code reads in an order it does not
 * execute in.
 *
 * WHAT IS PINNED HERE. That the fold clears a stopped recording;
 * that it survives the updater being called late, which is the only
 * way it is ever called; and that the component no longer reads
 * either ref from inside the updater, because moving the assignment
 * would fix it today and break the next time somebody adds a line
 * between the two.
 *
 *   node tools/flow_active_clears_test.mjs
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import { mergeActiveRuns } from
  "../frontend/src/pages/flowActiveRuns.js";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const FAILED = [];
let RAN = 0;
const ok_ = (label, cond, detail = "") => {
  RAN += 1;
  console.log("%s %s%s", cond ? "ok  " : "FAIL", label,
              cond ? "" : `  (${detail})`);
  if (!cond) FAILED.push(label);
};

const RUNNING_ROW = {
  upload_id: 2094, flow_running: true, produce_running: false,
  stage: "Listening for strikes", done: 0, total: 0,
  produce_queued: 0, known_here: true,
};

// ── 1. the fold itself ───────────────────────────────────────────
{
  const { next, nowActive, stopped } = mergeActiveRuns({
    prev: {}, rows: [RUNNING_ROW], wasActive: [], polling: [],
  });
  ok_("a running recording is marked running", next[2094].running === true);
  ok_("...and busy, which is what the poller reads",
      next[2094].busy === true);
  ok_("...with its stage carried for the strip",
      next[2094].stage === "Listening for strikes", next[2094].stage);
  ok_("...and nothing is reported stopped", stopped.length === 0);
  ok_("...and it is the new active set", nowActive.has(2094));
}

{
  const prev = { 2094: { running: true, busy: true, flow_running: true,
                         stage: "Listening for strikes" } };
  const { next, stopped } = mergeActiveRuns({
    prev, rows: [], wasActive: [2094], polling: [],
  });
  ok_("a recording that stopped is cleared", next[2094].running === false,
      JSON.stringify(next[2094]));
  ok_("...busy with it", next[2094].busy === false);
  ok_("...flow_running with it", next[2094].flow_running === false);
  ok_("...and it is reported stopped, so the columns reload",
      stopped.length === 1 && stopped[0] === 2094, JSON.stringify(stopped));
}

// ── 2. the page's own watch still wins ───────────────────────────
{
  const prev = { 2094: { running: true, busy: true, stage: "mine" } };
  const { next, stopped } = mergeActiveRuns({
    prev, rows: [], wasActive: [2094], polling: [2094],
  });
  ok_("a recording this page is watching itself is left alone",
      next[2094].stage === "mine" && next[2094].running === true);
  ok_("...and is not reported stopped", stopped.length === 0);
}
{
  const prev = { 2094: { stage: "mine", running: true } };
  const { next } = mergeActiveRuns({
    prev, rows: [RUNNING_ROW], wasActive: [], polling: [2094],
  });
  ok_("...nor overwritten by the shared answer",
      next[2094].stage === "mine", next[2094].stage);
}

// ── 3. still active is not stopped ───────────────────────────────
{
  const { next, stopped } = mergeActiveRuns({
    prev: { 2094: { running: true } }, rows: [RUNNING_ROW],
    wasActive: [2094], polling: [],
  });
  ok_("a recording still working is not cleared",
      next[2094].running === true);
  ok_("...and not reported stopped", stopped.length === 0);
}

// ── 4. THE REPRODUCTION: the updater is called LATE ──────────────
//
// This is the whole bug. React queues the updater and runs it after
// the tick, by which time `activeIds.current` has been reassigned.
// Modelled exactly, against both shapes, so the model is shown to
// have teeth before it is used to pass the new one.
const reactTick = (fold) => {
  let queued = null;
  const setRuns = (fn) => { queued = fn; };          // React: batched
  const activeIds = { current: new Set([2094]) };
  const polling = { current: new Set() };
  const rows = [];                                   // nothing running
  const now = fold({ setRuns, activeIds, polling, rows });
  activeIds.current = now;                           // the reassignment
  // ...React renders, some milliseconds later:
  return queued({ 2094: { running: true, busy: true,
                          stage: "Listening for strikes" } });
};

// The shape that shipped, written out faithfully.
const oldShape = ({ setRuns, activeIds, polling, rows }) => {
  const now = new Set(rows.map((a) => a.upload_id));
  setRuns((s) => {
    const next = { ...s };
    for (const a of rows) {
      if (polling.current.has(a.upload_id)) continue;
      next[a.upload_id] = { ...(next[a.upload_id] || {}),
                            running: !!a.flow_running };
    }
    for (const id of activeIds.current) {            // <- read late
      if (now.has(id) || polling.current.has(id)) continue;
      next[id] = { ...(next[id] || {}), running: false, busy: false };
    }
    return next;
  });
  return now;
};

// The shape in the page now: the sets are snapshotted, the map is
// still a functional update so a fresher answer is not clobbered.
const newShape = ({ setRuns, activeIds, polling, rows }) => {
  const wasActive = activeIds.current;
  const held = new Set(polling.current);
  const { nowActive } = mergeActiveRuns({ rows, wasActive, polling: held });
  setRuns((s) => mergeActiveRuns({ prev: s, rows, wasActive,
                                   polling: held }).next);
  return nowActive;
};

ok_("test_the_reproduction_reproduces",
    reactTick(oldShape)[2094].running === true,
    "the model no longer shows the bug, so it pins nothing");
ok_("the fold survives the updater running late",
    reactTick(newShape)[2094].running === false,
    JSON.stringify(reactTick(newShape)[2094]));
ok_("...and clears busy with it",
    reactTick(newShape)[2094].busy === false);

// ── 5. the component does not read the refs inside the updater ───
const src = readFileSync(
  join(ROOT, "frontend/src/pages/AdminProductionFlow.jsx"), "utf8");
const at = src.indexOf("api.flowActive(");
ok_("the active tick is still in the page", at > 0);
// TO THE END OF THE TICK, NOT A FIXED NUMBER OF CHARACTERS. A window
// of 1800 was the first thing written here, and it stopped short of
// the clearing loop -- so the one check that names the bug passed
// against the broken code. Anchored on the handler's own closing
// instead, and the call matched by balancing its parens.
const tickEnd = src.indexOf("setInterval(ask", at);
const tick = src.slice(at, tickEnd > at ? tickEnd : at + 4000);
const callAt = tick.indexOf("setRuns(");
const updater = (() => {
  if (callAt < 0) return "";
  let depth = 0;
  for (let i = callAt + "setRuns".length; i < tick.length; i += 1) {
    if (tick[i] === "(") depth += 1;
    else if (tick[i] === ")") {
      depth -= 1;
      if (depth === 0) return tick.slice(callAt, i + 1);
    }
  }
  return tick.slice(callAt);
})();
ok_("the updater was located", callAt >= 0 && updater.length > 10,
    `${updater.length} chars`);
ok_("the tick snapshots the previous active set first",
    /const wasActive = activeIds\.current;/.test(tick), "no snapshot taken");
ok_("...and the polling set with it",
    /const held = new Set\(polling\.current\)/.test(tick));
ok_("the setRuns updater does not read activeIds.current",
    !/activeIds\.current/.test(updater),
    "reading the ref inside the updater is the bug itself");
ok_("...nor polling.current",
    !/polling\.current/.test(updater));
ok_("the fold is the shared one, not inlined again",
    /mergeActiveRuns\(/.test(tick));
ok_("stopped is computed outside the updater",
    /stopped\s*}\s*=\s*mergeActiveRuns\(/.test(tick)
    || /{\s*nowActive:[^}]*stopped\s*}/.test(tick),
    "it has to be a value this tick can act on, not one set at render");

console.log("\n%s  %d check(s)%s",
            FAILED.length ? "FAILED" : "all good", RAN,
            FAILED.length ? `  ${FAILED.join(", ")}` : "");
process.exit(FAILED.length ? 1 : 0);
