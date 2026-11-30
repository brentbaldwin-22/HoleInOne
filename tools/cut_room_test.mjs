// The cutting room: the machine's pass and the operator's, on one screen.
//
// THERE WERE TWO BUTTONS ON THE RAW CARD. One ran the whole automatic
// flow — listen, cut, produce a draft from every swing — and one ran
// the listener and stopped. The first was the long way round on any
// recording the ascent search was going to fail on, which is most of
// the ones an operator opens that page for: four produces failing in
// turn before the swings could be plotted by hand. The second left
// them to go and find another screen to fix what it did.
//
// AND THEY WERE TWO HALVES OF ONE JOB. The listener is right most of
// the time and wrong in two ways that each cost a clip — a swing it
// never heard, and a noise it mistook for one — and both are
// answered by somebody watching the recording. So: one button, one
// room. The pass runs on opening, every cut it makes is listed
// beside the video with the frame it heard, and the operator marks
// what it missed and deletes what it imagined.
//
//   node tools/cut_room_test.mjs
import { readFileSync } from "node:fs";

const read = (p) => readFileSync(new URL(`../${p}`, import.meta.url), "utf8");
const room = read("frontend/src/components/CutRoom.jsx");
const page = read("frontend/src/pages/AdminProductionFlow.jsx");
const route = read("frontend/src/pages/AdminFlowManual.jsx");
const apijs = read("frontend/src/api.js");
const flow = read("backend/app/routers/production_flow.py");

let failed = [];
function check(label, got, want = true) {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log(`  ${label.padEnd(58)} ${ok ? "ok" : `FAIL got ${
    JSON.stringify(got)}`}`);
  if (!ok) failed.push(label);
}

console.log("one button, one room");

console.log("\n1. the raw card has one button and it opens the room");
check("it is called Start cutting", /Start cutting/.test(page));
check("...and opens the dialog", /onClick=\{\(\) => setCutRoom\(r\)\}/
  .test(page));
check("...which mounts the room", /<CutRoom/.test(page));
check("neither old button survives",
      /Audio cuts only/.test(page) || /Start production flow/.test(page),
      false);
// A STARTER LEFT BEHIND FOR NOTHING is the next person's twenty
// minutes working out which button used it.
check("...nor the starter they called",
      /async function start\(uploadId, cutsOnly/.test(page), false);
check("...nor the navigation they needed",
      /const navigate = useNavigate\(\)/.test(page), false);
check("...and the import went with it",
      /useNavigate/.test(page), false);

console.log("\n2. the same size as the plot map, and dismissable");
// It holds a video watched end to end and a list that grows while it
// plays. Neither fits beside four columns.
check("full screen", /position: "fixed", inset: 0, zIndex: 80/.test(page));
check("...with a close that reloads the columns behind it",
      /setCutRoom\(null\); load\(\);/.test(page));
// A THROW IN HERE MUST NOT TAKE THE PAGE. Same bargain as the plot
// map, which this sits beside.
check("...and a boundary around it",
      /<Boundary name="Cutting room"/.test(page));

console.log("\n3. the listener runs on opening");
check("the room starts it", /api\.flowStartCuts\(adminPassword, uploadId\)/
  .test(room));
check("...without being asked twice",
      /if \(started\.current \|\| cuts === null\) return;/.test(room));
// NOT OVER WORK THAT IS ALREADY THERE. A re-cut deletes the
// machine's earlier cuts, and an operator who opened the room to add
// one swing by hand would lose the other four to a pass they never
// asked for.
check("...and never over cuts that already exist",
      /if \(cuts\.length > 0\) \{/.test(room));
check("...which it says rather than doing nothing visible",
      /already\s*\n?\s*\+? ?"on this recording, so the listener was not run/
        .test(room) || /was not run again/.test(room));
check("there is a way to run it anyway", /↻ listen again/.test(room));
// `flowStartCuts` RETURNS WHEN THE JOB IS QUEUED, so the only way to
// know what it found is to keep asking.
check("the pass is watched to the end",
      /api\.flowStatus\(adminPassword, uploadId\)/.test(room)
        && /setTimeout\(tick, POLL_MS\)/.test(room));
check("...and the cuts re-read when it stops",
      /setRunning\(false\);[\s\S]{0,80}?await loadCuts\(\);/.test(room));

console.log("\n4. every cut is listed, with what it is");
check("the room asks for this recording's cuts",
      /api\.flowCuts\(adminPassword, \{ uploadId, limit: 200 \}\)/.test(room));
// OLDEST FIRST: the list reads down the recording, which is the
// order the operator is watching it in. The endpoint serves
// newest-first because every other page shows a mix of recordings.
check("...in the order the recording plays",
      /\(a, b\) => \(a\.start_sec \?\? 0\) - \(b\.start_sec \?\? 0\)/.test(room));
// THE FRAME, NOT ONLY THE SECOND. Every number downstream is a
// frame, and "33.48s" cannot be checked against any of them without
// doing arithmetic by hand.
check("each says which frame the strike is on",
      /f\{cut\.impact_frame\}/.test(room));
check("...and the seconds it covers",
      /fmtClock\(cut\.start_sec\)\} → \{fmtClock\(cut\.end_sec\)/.test(room));
check("...and both angles to open",
      /tee angle/.test(room) && /green angle/.test(room));
// THE CUTTER'S OWN AND THE OPERATOR'S IN ONE LIST. A cut is "a
// swing-sized piece of the recording"; how the piece was chosen is
// what `detector` says, and two lists would invite the question of
// which one a swing is in.
check("heard and hand-made are the same list, marked apart",
      /cut\.detector === "manual"/.test(room)
        && /\{made \? "by hand" : "heard"\}/.test(room));

console.log("\n5. the operator can add one the listener missed");
// ── THE MARK IS THE STRIKE ──────────────────────────────────────
//
// It used to be "Start clip here": thirteen seconds forward from the
// press, with the strike inside it ASSUMED at four seconds in
// because that is where the cutter puts one — and the produce
// anchors on that assumption. A mark on the ball being hit is a
// measurement; a mark on a clip boundary was a guess about where
// the strike was meant to fall inside it.
check("there is a button on the video",
      /Mark impact frame/.test(room));
check("...and it no longer marks a clip boundary",
      /Start clip here/.test(room), false);
check("the server cuts the listener's own window around it",
      /impact - FLOW_CUT_PRE_SEC/.test(flow)
        && /impact \+ FLOW_CUT_POST_SEC/.test(flow));
// AND THE PEAK IS THE MARK, not four seconds into the clip. That
// number is what `impact_frame` comes from and what the produce
// starts at.
check("...and records the mark as the strike", /_peak = impact/.test(flow));
check("the api sends the strike", /impact_sec: impactSec/.test(apijs));
check("...and the endpoint prefers it over the old field",
      /_imp_in = payload\.get\("impact_sec"\)/.test(flow)
        && /payload\.get\("start_sec"\)/.test(flow));
check("...and the space bar", /e\.code !== "Space"/.test(room));
check("...which cuts from where the video sits",
      /api\.flowManualCut\(adminPassword, uploadId, at\)/.test(room));
// THE CUT DOES NOT BLOCK THE WATCHING: a frame-accurate cut
// re-encodes and the swings in a three-minute recording do not wait.
check("the press is recorded before the cut is made",
      room.indexOf("setMarks((m) => [...m, {")
        < room.indexOf("api.flowManualCut(adminPassword, uploadId, at)"));
// AND THE MARK GOES WHEN ITS CUT ARRIVES, not before: a mark that
// vanished first would be a swing that flickered out of existence.
check("...and cleared only once its cut is in the list",
      /await loadCuts\(\);[\s\S]{0,140}?setMarks\(\(m\) => m\.filter/
        .test(room));
check("a failed cut can be tried again", /onRetry/.test(room));

console.log("\n5b. and it says so while it is working");
// A CUT RE-ENCODES BOTH ANGLES and takes a few seconds. A card that
// only said "marked" for that long was indistinguishable from a
// press that had not registered — the same silence the drafts
// column was fixed for.
check("the pending card names the swing and counts",
      /Swing \$\{mark\.n\} is being cut…/.test(room));
check("...and shows the strike it was marked on",
      /strike at \{fmtClock\(mark\.impact \?\? mark\.start\)\}/.test(room));
check("...and the window it will become",
      /fmtClock\(mark\.start\)\} → \{fmtClock\(mark\.end\)/.test(room));
check("...and is working, not still", /shimmer/.test(room));
check("...and says plainly when it failed",
      /That cut failed/.test(room));

console.log("\n6. and delete one it imagined");
check("every cut has a delete", /delete this cut/.test(room));
check("...which is red, like every other delete",
      /className="btn ghost danger small"/.test(room));
check("...and calls the one that removes a cut",
      /api\.flowDeleteCut\(adminPassword, cut\.id\)/.test(room));
// REFUSED ONCE A DRAFT EXISTS: that draft would be left pointing at
// a swing that no longer exists, which reads as provenance and is
// not. The same rule the cuts column already enforces.
check("...but not under a draft", /disabled=\{busy \|\| !!cut\.produced\}/
  .test(room));
check("...and says which one to send back first",
      /send that\s*\n?\s*\+ "back first"/.test(room)
        || /send that/.test(room));

console.log("\n6b. the columns behind the dialog keep up");
// An operator closes this expecting to see what they just made.
// Refreshing only on close would leave the page and the dialog
// disagreeing about what exists for as long as it is open.
check("the room tells its caller after every reload",
      /if \(changed\.current\) changed\.current\(\);/.test(room));
check("...and the flow page reloads on it",
      /onChanged=\{load\}/.test(page));
check("...and again when it closes",
      /setCutRoom\(null\); load\(\);/.test(page));
// IN A REF, because a caller passing an inline arrow would get a new
// identity every render, a new `loadCuts`, a re-run of the effect
// that calls it, a fetch, a render — the dialog spinning the network
// for as long as it is open with nothing on screen to say why.
check("the callback cannot spin the room",
      /const changed = useRef\(onChanged\);/.test(room)
        && /\}, \[adminPassword, uploadId\]\);/.test(room));

console.log("\n7. one implementation, two ways in");
// The page at /admin/production-flow/manual/:id is a deep link
// somebody can bookmark or send to the other operator. Two copies of
// this screen would agree until they did not.
check("the route renders the same component",
      /import CutRoom from "\.\.\/components\/CutRoom\.jsx";/.test(route)
        && /<CutRoom/.test(route));
check("...and holds no cutting logic of its own",
      /flowManualCut|flowStartCuts|flowDeleteCut/.test(route), false);
check("the api has everything the room needs",
      /flowStartCuts:/.test(apijs) && /flowManualCut:/.test(apijs)
        && /flowDeleteCut:/.test(apijs) && /flowRawOne:/.test(apijs));

console.log("\n" + (failed.length
  ? `${failed.length} FAILED:\n  ${failed.join("\n  ")}` : "all ok"));
process.exit(failed.length ? 1 : 0);
