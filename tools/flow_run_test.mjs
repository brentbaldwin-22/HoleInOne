#!/usr/bin/env node
/*
 * The flow page reads the fields the server actually writes.
 *
 * THE BUG THIS EXISTS FOR, twice over in one week. The page read
 * `run.result` and the background runner stores its report under
 * `report`. Before that, the same page read localStorage["adminPassword"]
 * and the console writes "golfreelz.adminPassword". Both are the same
 * shape of mistake: a field nobody writes reads as absent, absence
 * renders as "nothing to show", and the screen looks like a run that
 * did nothing rather than like a page looking in the wrong place.
 * There is no error anywhere to find.
 *
 * Checked by reading both sides, because that is the only place the
 * two names appear together.
 *
 *   node tools/flow_run_test.mjs
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const failed = [];
const check = (label, got, want = true) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log(`  ${label.padEnd(62)} ${ok ? "ok" : `FAIL got ${JSON.stringify(got)}`}`);
  if (!ok) failed.push(label);
};

const page = readFileSync(
  join(ROOT, "frontend/src/pages/AdminProductionFlow.jsx"), "utf8");
const admin = readFileSync(
  join(ROOT, "backend/app/routers/admin.py"), "utf8");
const flow = readFileSync(
  join(ROOT, "backend/app/routers/production_flow.py"), "utf8");
const prod = readFileSync(
  join(ROOT, "frontend/src/pages/AdminProduction.jsx"), "utf8");

console.log("\n1. the run's status fields are the runner's own");
// The shape the background runner initialises and maintains.
const init = /_debugx_state\[\(kind, upload_id\)\] = \{([\s\S]{0,260}?)\}/
  .exec(admin);
check("the runner's state shape was found", !!init);
const fields = [...(init?.[1] || "").matchAll(/"([a-z_]+)":/g)].map((m) => m[1]);
for (const f of ["running", "stage", "done", "total", "report", "error"]) {
  check(`  it carries ${f}`, fields.includes(f));
}
// What the page reads off a run.
const read = new Set(
  [...page.matchAll(/\brun\??\.([a-zA-Z_]+)/g)].map((m) => m[1]));
// ── AND THE ONES THE ENDPOINT ADDS TO IT ────────────────────────
//
// The point of this check is the `run.result` / `run.report` bug: a
// field nobody writes reads as absent, absence renders as "nothing to
// show", and there is no error anywhere to find.
//
// `flow_status` decorates the runner's blob with facts the runner
// cannot know -- whether a WIZARD produce is going on the same
// recording, which is a different key in a different process. Those
// are written, just not there, so the set they must be in is both.
const statusAdds = [...flow.matchAll(/out\["([a-z_]+)"\]\s*=/g)]
  .map((m) => m[1]);
check("the status endpoint was found", statusAdds.length > 3);
check("the page reads only fields something writes",
      [...read].filter((f) => !fields.includes(f)
        && !statusAdds.includes(f)), []);
check("...and it does read the report", read.has("report"));
check("...and surfaces an error rather than swallowing it",
      read.has("error"));

console.log("\n2. the report's own fields are the ones the page prints");
const repKeys = new Set(
  [...page.matchAll(/run\.report\.([a-zA-Z_]+)/g)].map((m) => m[1]));
check("the page prints something off the report", repKeys.size > 0);
for (const k of repKeys) {
  // Every one must be assigned somewhere in the runner's rep.
  const written = new RegExp(`rep\\[["']${k}["']\\]|["']${k}["']:`)
    .test(flow);
  check(`  rep carries ${k}`, written);
}

console.log("\n3. the phase rows carry what the table renders");
for (const f of ["name", "title", "secs", "count", "units"]) {
  check(`  ${f}`, new RegExp(`"${f}":`).test(flow));
}
check("the page renders each of them",
      ["title", "secs", "count", "units", "detail"].every(
        (f) => new RegExp(`p\\.${f}`).test(page)));
// THE AUDIO PHASE'S DETAIL IS THE ANSWER TO "which gates cut this",
// and a field the server fills that the page drops is a question with
// no answer on the screen that raised it.
check("the run records the gates it actually used",
      /dbg\["gates_used"\]/.test(admin));
check("...whether audio1 is armed", /dbg\["audio1_armed"\]/.test(admin));
check("...and which audio1 gates are set", /dbg\["audio1_on"\]/.test(admin));
check("the flow turns them into words", /_gates_sentence\(dbg\)/.test(flow));
check("...and says plainly when they are only the defaults",
      /not a tee-box preset/.test(flow));
check("...and when they are set but not armed",
      /set but NOT armed/.test(flow));

console.log("\n3b. the produce's stages are read by the names it writes");
{
  // THE THIRD FIELD-NAME MISS ON THIS PAGE IN A WEEK. The produce
  // writes `seconds` and `counts`; this file's own phases use `secs`
  // and `units`. Reading the local names off a produce stage dropped
  // every one of them through an `is None` guard, so a four-minute
  // produce reported as a single unbroken row.
  // EVERY append, not the first. They do not all carry the same keys
  // -- one names its step `name` and the rest `title` -- and slicing
  // to the first reported `name` as a key the produce never writes.
  const written = [];
  for (const m of admin.matchAll(/rep\["stages"\]\.append\(\{/g)) {
    const blk = admin.slice(m.index, m.index + 600);
    const end = blk.indexOf("})");
    for (const k of (end > 0 ? blk.slice(0, end) : blk)
      .matchAll(/"([a-z_]+)":/g)) {
      if (!written.includes(k[1])) written.push(k[1]);
    }
  }
  check("the produce's stage shapes were found", written.length > 4);
  for (const f of ["n", "detail", "count", "counts", "seconds"]) {
    check(`  it writes ${f}`, written.includes(f));
  }
  // What this file reads off one.
  const read = [...flow.matchAll(/\bst\.get\("([a-z_]+)"\)/g)]
    .map((m) => m[1]);
  check("the flow reads something off a stage", read.length > 0);
  check("and reads only names the produce writes",
        read.filter((f) => !written.includes(f)), []);
  check("...including the clock", read.includes("seconds"));
  check("...and the unit", read.includes("counts"));
  check("it does NOT read this file's own spelling",
        /st\.get\("secs"\)|st\.get\("units"\)/.test(flow), false);
}

console.log("\n3c. every status line says which column it belongs to");
{
  // ONE STRING, FOUR COLUMNS. The background runner carries a single
  // `stage`, so the runner tags each line with its phase and the page
  // splits on it. If the two ever disagree about the separator or the
  // names, every line lands on the recording's card and the columns
  // narrate nothing -- which looks exactly like a run that is not
  // reporting progress.
  const tagged = [...flow.matchAll(/_phased\(progress, "([a-z]+)"\)/g)]
    .map((m) => m[1]);
  check("the run tags its phases", tagged.sort(), ["audio", "cut", "produce"]);
  check("the produce's own lines are tagged too",
        /_produce_run\(row, src_path, db, progress=_say\)/.test(flow));
  check("the tag is a prefix on the stage string",
        /progress\("%s\|%s" % \(phase, stage\)/.test(flow));
  // And the page splits on the same character.
  check("the page splits on it", /indexOf\("\|"\)/.test(page));
  const want = [...page.matchAll(/phase="([a-z]+)"/g)].map((m) => m[1]);
  check("and listens for exactly those phases",
        [...new Set(want)].sort(), ["audio", "cut", "produce"]);
  check("an untagged line keeps its whole text",
        /return \{ phase: null, text: stage \|\| "" \}/.test(page));
}

console.log("\n3d. the columns refresh while the run is still going");
{
  check("there is a light tick, not a full reload",
        /const loadLive = useCallback/.test(page));
  check("it refetches the cuts", /api\.flowCuts\(adminPassword[\s\S]{0,120}?\)/
    .test(page.slice(page.indexOf("const loadLive"),
                     page.indexOf("const loadLive") + 700)));
  // ON `busy`, NOT `running`: `running` is now the FLOW's alone, and
  // a poll that stopped at it would give up while a hand-made
  // produce was still writing and never claim the clip it made.
  check("...and runs on every poll while anything is going",
        /if \(st\?\.busy \?\? st\?\.running\) \{\s*\n\s*await loadLive\(uploadId\);/
          .test(page));
  check("...and is dropped when the run ends",
        /setLiveDrafts\(null\);/.test(page));
  // The drafts are asked for unfiltered BY UPLOAD during a run,
  // because the flow stamp is not applied until the run settles.
  check("live drafts are asked for by upload", /uploadId, flowOnly: false/
    .test(page));
  // AND ONLY SHOWN ONCE THE PRODUCE HAS STARTED. The unfiltered fetch
  // is safe only because a produce clears the upload's old clips --
  // which happens when the PRODUCE starts, not when the run does.
  // Shown during the cutting phase it would put another pipeline's
  // clips under a heading that says this run made them.
  check("...and only used once the produce has started",
        /phaseOf\(liveRun\?\.stage\)\.phase === "produce"/.test(page));
  check("...which is what gates the draft source",
        /producing && liveDrafts \? liveDrafts : drafts/.test(page));
  check("and the endpoint accepts that filter",
        /upload_id: int = 0/.test(flow));
  check("...and applies it",
        /VideoClip\.long_upload_id == upload_id/.test(flow));
}

console.log("\n3e. the measurement table says what the gates did to each row");
{
  const panel = readFileSync(
    join(ROOT, "frontend/src/components/Audio1Panel.jsx"), "utf8");
  const page2 = readFileSync(
    join(ROOT, "frontend/src/pages/AdminLongUpload.jsx"), "utf8");
  // "8 cut" over eight rows, beside four gates that are set and not
  // armed, says nothing about which rows arming would take. The gate
  // pass judged every one of them; the verdict is joined back on.
  check("the report reaches the panel",
        /gateReport=\{\s*testCutResults\[u\.id\]\.debug\.audio1_gates\}/
          .test(page2));
  check("the panel takes it", /gateReport \}\) \{|gateReport \}/.test(panel));
  check("it is keyed back onto the row by time",
        /by\[r\.peak_time_sec\.toFixed\(2\)\] = r/.test(panel));
  check("an unarmed run says what arming would leave",
        /would leave/.test(panel));
  check("...and an armed one says what it did",
        /these gates decided this run/.test(panel));
  check("a dropped row names the gate that dropped it",
        /verdicts\[key\]/.test(panel) && /f\.of/.test(panel));
  check("and the wording distinguishes did from would",
        /armed \? "dropped" : "would drop"/.test(panel));
}

console.log("\n3f. the lineage holds: one row per recording, four cells");
{
  // ── IT WENT COLUMNS → STAGES → COLUMNS ──────────────────────────
  //
  // The problem is the same throughout and is the point of the page:
  // four independent lists with no way to join them meant three cuts
  // and a draft from #1915 sat beside five cuts from #1916 with
  // nothing lining them up, and the lineage had to be rebuilt card by
  // card.
  //
  // Stages fixed the cramping and lost the lineage -- one stage of
  // everything, joined by reading headings. Columns keep the
  // lineage. So the columns are back, all four, all the same width,
  // and the stage strip marks where the work is instead of resizing
  // anything.
  //
  // SO THESE ASSERT THE INVARIANT, not the layout: every recording
  // gets a row, each cell holds that recording's own cards, an empty
  // cell says what is missing, and nothing is silently left out. Any
  // of the three layouts can satisfy that; only a broken one cannot.
  check("the rows are built from the recordings",
        /const bands = \(\(\) => \{/.test(page));
  check("...four cells wide", (page.match(/<Cell /g) || []).length, 4);
  check("...in one grid, so the cells line up",
        /gridTemplateColumns: GRID,/.test(page));
  check("each cell is filtered to its own recording",
        /x\.long_upload_id === uid/.test(page));
  // A RECORDING WITH NO CUTS STILL GETS A ROW, and the cell says so
  // rather than collapsing and pulling the row out of alignment.
  check("an empty cell says what is missing",
        /empty="no cuts"/.test(page) && /empty="no drafts"/.test(page));
  // THE RECORDING SITS AGAINST A CELL AS TALL AS ITS TALLEST
  // NEIGHBOUR, so it reads as the heading of the row.
  check("the recording is centred in its cell",
        /<Cell center\s/.test(page));
  check("...and only that column is",
        (page.match(/<Cell center/g) || []).length, 1);
  // AND A CLIP WHOSE RECORDING IS OFF THIS PAGE still gets a row --
  // otherwise it would vanish rather than be findable.
  check("uploads known only from their cuts get a row too",
        /\[cuts, drafts, finals\]\.forEach/.test(page));
  check("...with the cell saying why the recording is not shown",
        /not on this page of recordings/.test(page));
}

console.log("\n3f2. the stage strip marks a column, it does not resize one");
{
  // THE WHOLE POINT OF BRINGING THE COLUMNS BACK. If picking a stage
  // hid the other three, this would be the stage view with extra
  // steps and the lineage would be gone again.
  //
  // AND IT DOES NOT RESIZE ONE EITHER. Widening the picked column
  // and shrinking its neighbours reflowed every card on the page on
  // each click: the table never looked the same twice, which is
  // harder to read past than a quarter-width column is to read. So
  // there is ONE width -- four equal quarters, every row, always.
  check("there is one width, not a width per stage",
        /^const GRID = "minmax/m.test(page));
  check("...no emphasised track", /2\.2fr/.test(page), false);
  // `minmax(0, …)` ON EVERY TRACK: a grid column's default minimum
  // is its CONTENT, so one long filename would push its track past a
  // quarter and pull every row out of line with the headings.
  check("...with a zero minimum, so content cannot widen a track",
        (page.match(/minmax\(0, 1fr\)/g) || []).length, 4);
  // AND NOTHING ELSE SIGNALS THE PICK BY MAKING A COLUMN HARDER TO
  // READ: no fading the three that were not picked.
  check("...and no column is dimmed for not being picked",
        /opacity: dim/.test(page), false);
  // `bands.map` DIRECTLY, until a delete needed to take a row off
  // the page before the reload confirmed it. The point of this check
  // is that the STAGE PICKED narrows nothing, so it now allows the
  // one filter that is allowed and names it, rather than pinning a
  // literal that any later change would break without saying why.
  check("every column is rendered whatever is picked",
        /raw !== null && bands\b[\s\S]{0,140}?\.map\(\(uid\) =>/
          .test(page));
  check("...and the only thing narrowing the list is a deleted row",
        /bands\s*\n?\s*\.filter\(\(uid\) => !vanished\.raw\.has\(uid\)\)/
          .test(page));
  check("...and no column is hidden by the choice",
        /step === 1 && rows\.map\(cutCard\)/.test(page), false);
  check("the heading marks it", /onPick=\{\(\) => setStep\(i\)\}/
    .test(page));
  check("...and so does the strip above", /<Stepper step=\{step\}/
    .test(page));
  // ONE STATE BEHIND BOTH, or the strip and the headings could
  // disagree about where the work is.
  check("both drive the same state",
        (page.match(/setStep\(/g) || []).length >= 2);
  // AND NO CONTROL CLAIMS TO DO MORE THAN MARK. A footer button
  // labelled with the next stage, or one offering to "bring that
  // column forward", would look like navigation and move a mark.
  check("no button offers to bring a column forward",
        /bring that column forward/.test(page), false);
  check("...and no next-stage button at the foot of the table",
        /STEPS\[step \+ 1\]\.title/.test(page), false);
}

console.log("\n3g. the raw card says what the recording became");
{
  check("the fan-out is counted once per column",
        /const nCuts = tally\(/.test(page)
        && /const nDrafts = tally\(/.test(page)
        && /const nFinals = tally\(/.test(page));
  check("and printed on the recording it came from",
        /\{nCuts\[r\.id\] \|\| 0\} cut/.test(page));
  // ── AND IT IS A LINE, NOT A BUTTON ──────────────────────────────
  //
  // It used to narrow the page to that one recording. A page whose
  // whole point is the fan-out from a recording to its cuts and its
  // drafts reads worse one row at a time -- the comparison between
  // neighbouring swings is the thing being looked at -- and
  // narrowing is what the day and tee-box filters are for, which say
  // so in the header where a row-level toggle did not.
  check("the counts no longer narrow the page to one recording",
        /setFocus/.test(page), false);
  check("...and nothing else is left of it", /focus/.test(page), false);
  // ── AND NOTHING CALLS A SETTER THAT NO LONGER EXISTS ────────────
  //
  // THE BUG THIS CAUGHT. Removing the state left one `setFocus(...)`
  // behind in `start()`. An identifier that is used and never
  // declared is a ReferenceError at RENDER, and `vite build`
  // compiles it happily — the same failure this file's own modal
  // warns about in a comment that ends "That shipped once already."
  //
  // Declarations counted in every form the page uses: the array from
  // useState, including `[, setTick]`, a renamed destructure like
  // `setItems: setClips`, and a plain function or const.
  {
    const decl = new Set(["setTimeout", "setInterval"]);
    for (const re of [
      // ANY HOOK THAT HANDS BACK A TUPLE, not just useState and
      // useReducer: `const [params, setParams] = useSearchParams()`
      // is a declaration too, and reading it as an orphan is the
      // false positive that makes a guard like this get deleted.
      /\[\s*[\w\s,]*?(set[A-Z]\w*)\s*\]\s*=\s*use[A-Z]\w*/g,
      /(?:const|let|var|function)\s+(set[A-Z]\w*)/g,
      /[{,]\s*(set[A-Z]\w*)\s*[,}=]/g,
      /:\s*(set[A-Z]\w*)\s*[,}]/g,
    ]) for (const m of page.matchAll(re)) decl.add(m[1]);
    const used = [...page.matchAll(/(?<![\w.])(set[A-Z]\w*)\s*\(/g)]
      .map((m) => m[1]);
    const orphans = [...new Set(used.filter((u) => !decl.has(u)))].sort();
    check("every setter the page calls is one it declares", orphans, []);
  }
  check("a produced cut is marked as having spawned a draft",
        /→ draft/.test(page));
  check("...and one that produced nothing says so", /no clip/.test(page));
  check("the draft leads with the swing that made it",
        /swing \$\{c\.cut_idx \+ 1\}/.test(page));
}

console.log("\n3g2. the timings belong to a recording, and start hidden");
{
  // A dozen rows of seconds under every recording is detail you want
  // twice and read past the rest of the time.
  check("Phases takes a show flag", /function Phases\(\{ phases, total, show \}\)/
    .test(page));
  check("...and renders nothing without it",
        /if \(!show \|\| !phases\?\.length\) return null/.test(page));
  // PER RECORDING, NOT PER PAGE. One switch at the top turned on a
  // dozen rows of seconds under every row at once, which is not how
  // the question arrives: it is asked of the one run that was slow.
  check("the state is keyed by recording",
        /const \[timingsFor, setTimingsFor\] = useState\(\{\}\)/.test(page));
  check("the button toggles only its own recording",
        /\[r\.id\]: !t\[r\.id\]/.test(page));
  check("...and is labelled both ways",
        /timingsFor\[r\.id\] \? "hide timings" : "show timings"/.test(page));
  // ONLY A FINISHED RUN HAS TIMINGS, so only those rows get a button.
  // The BUTTON, not the state declaration, which naturally comes
  // first. Only a finished run has timings, so only those rows
  // should carry one.
  check("the button lives inside the finished-run block",
        page.indexOf("run?.report && (")
        < page.indexOf("setTimingsFor((t) =>"));
  check("and there is no page-wide switch left",
        /setShowTimings/.test(page), false);
}

console.log("\n3h. a re-run starts over rather than adding to the pile");
{
  check("the run clears what an earlier one left",
        /rep\["cleared"\] = _clear_previous\(db, row\)/.test(flow));
  check("rows and files both", /out\["files"\] \+= 1/.test(flow)
        && /out\["cuts"\] \+= 1/.test(flow));
  check("and nothing is left pointing at a deleted cut",
        /c\.audio_cut_id = None/.test(flow));
}

console.log("\n3i. the edit wizard opens ON this page, with no navigation");
{
  // The operator came to change one clip on the flow page and should
  // still be on it afterwards. Sending them to Production and back
  // was a round trip through a page they were not working on.
  check("the wizard is mounted here", /<ClickToPlotModal/.test(page));
  // MATCHED LOOSELY ON THE BRACES. The intent is "imported from
  // Production, not copied into this file", and pinning the exact
  // import line meant adding a second panel to the same statement --
  // which is the behaviour this wants -- broke the check.
  check("...the same one Production opens, imported not copied",
        /import \{[^}]*\bClickToPlotModal\b[^}]*\}\s*from "\.\/AdminProduction\.jsx"/
          .test(page));
  check("...which means it is exported there",
        /export function ClickToPlotModal\(\{/.test(prod));
  check("edit is a button, not a link to another page",
        /onClick=\{\(\) => openEditor\(c\)\}/.test(page));
  check("nothing links to Production any more",
        /\/admin\/production\?edit=/.test(page), false);
  check("and Production's back-to-flow redirect is gone with it",
        /back=flow/.test(prod), false);
  // THE ROW THE WIZARD NEEDS is the one Production hands it, from the
  // same builder -- a slimmer row built here would be a second thing
  // to keep in step with what the wizard reads.
  check("the upload row is fetched by id", /uploadId: clip\.long_upload_id/
    .test(page));
  check("...through the existing list endpoint",
        /upload_id: int = 0/.test(admin));
  // EVERY EXIT RELOADS. Counted by handler rather than by matching
  // one exact line: two of the three now also wait for the render
  // before reloading (the wizard's produce returns when the job is
  // QUEUED, not when the clip exists), so the bodies are no longer
  // one-liners and a text match on the old shape only found the
  // handler that had not been fixed.
  // The window is generous because these bodies carry their reasons:
  // `onBackground` names the swing, says it is queued and says what
  // may be done while it builds, all before it reloads.
  for (const h of ["onClose", "onBackground", "onDone"]) {
    const m = new RegExp(`${h}=\\{\\([^)]*\\) => \\{?[\\s\\S]{0,2400}?load\\(\\)`);
    check(`${h} reloads the columns`, m.test(page));
  }
  // FOUR, NOT THREE. The fourth is the error boundary's own way out:
  // a throw inside the wizard used to unmount the whole route, which
  // is what "the wizard just went away" looks like from the outside,
  // and closing the panel it leaves behind has to clear the edit too
  // or the modal comes straight back.
  check("...and setEditing is cleared on every exit",
        (page.match(/setEditing\(null\)/g) || []).length, 4);
}

// SERVED EITHER WAY. A field can be a key of the row's dict literal
// or set on it afterwards -- `out["tee_missing_sec"] = ...`, which is
// how a field that is only there when something was measured gets
// there. This matched the literal form alone and called four served
// fields missing: the page printed them, the endpoint served them,
// and the test said they were not there, which is the one kind of
// failure worse than the bug it was looking for.
const serves = (k) => new RegExp(`"${k}":|\\["${k}"\\]`).test(flow);

console.log("\n4. the cuts column prints fields the cut row serves");
const cutKeys = new Set(
  [...page.matchAll(/\bk\.([a-z_]+)/g)].map((m) => m[1]));
for (const k of cutKeys) {
  check(`  ${k}`, serves(k));
}

console.log("\n5. the raw column prints fields the raw row serves");
const rawKeys = new Set(
  [...page.matchAll(/\br\.([a-z_]+)/g)].map((m) => m[1]));
for (const k of rawKeys) {
  check(`  ${k}`, serves(k));
}

console.log("\n6. Production's own deep link still works on its own");
// THE FLOW NO LONGER USES IT -- it mounts the wizard itself, which is
// section 3i -- but a pasted ?edit=&clip= URL should still open the
// right swing on Production, so the handler stays and stays tested.
check("Production reads edit=", /q\.get\("edit"\)/.test(prod));
check("...and clip=", /q\.get\("clip"\)/.test(prod));
check("...and opens the same plot map an Edit button does",
      /setPlotModal\(\{ row, swingPos/.test(prod));
check("...and clears the query so a refresh does not reopen it",
      /replaceState/.test(prod));

console.log(`\n${failed.length
  ? `${failed.length} FAILED:\n  ${failed.join("\n  ")}` : "all ok"}`);
process.exit(failed.length ? 1 : 0);
