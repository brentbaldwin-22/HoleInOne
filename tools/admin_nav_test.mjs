#!/usr/bin/env node
/*
 * Every admin page is reachable FROM every other one, and offers a way
 * to sign in.
 *
 * THE ONE-WAY DOOR. The Production Flow link was added to fifteen
 * admin pages and the Production Flow page itself was built without
 * any nav at all -- so an operator could get in and not out, and a
 * signed-out one landing on its URL got a sentence telling them to
 * "sign in on an admin page first" with no link to one.
 *
 * THIS TEST THEN WENT BLIND, AND A DOOR SHUT BEHIND IT. The nav used
 * to be copy-pasted into nineteen pages, so the test found a console
 * page by looking for an inline `className="nav"` in it. The nav was
 * later lifted into `components/AdminNav.jsx` -- rightly; the copies
 * had drifted and Claims, Reviews and Swing Audit were reachable from
 * one page each -- and from that commit on, no page contained the
 * string this test looked for. Every list it built came back empty,
 * every loop over those lists ran zero times, and the handful of
 * checks that remained failed with `got false`.
 *
 * While it was blind, Cameras and Swing Audit sat in the nav with no
 * nav of their own: in from anywhere, out by the Back button. The
 * class of bug the file was written for, under a test that could no
 * longer see it.
 *
 * So the checks below are phrased against the nav as it IS -- one
 * component, one list -- and the central one is derived from the
 * router rather than listed here, because a page added later is
 * exactly the page nobody remembers to add.
 *
 *   node tools/admin_nav_test.mjs
 */
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const PAGES = join(ROOT, "frontend/src/pages");
const failed = [];
const check = (label, got, want = true) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log(`  ${label.padEnd(62)} ${ok ? "ok" : `FAIL got ${JSON.stringify(got)}`}`);
  if (!ok) failed.push(label);
};

const files = readdirSync(PAGES).filter((f) => /^Admin.*\.jsx$/.test(f));
const src = Object.fromEntries(
  files.map((f) => [f, readFileSync(join(PAGES, f), "utf8")]));
const NAV = readFileSync(
  join(ROOT, "frontend/src/components/AdminNav.jsx"), "utf8");
const APP = readFileSync(join(ROOT, "frontend/src/App.jsx"), "utf8");

// The nav's own list, read out of the component.
const ITEMS = [...NAV.matchAll(/\["(\/admin[^"]*)",\s*"([^"]+)"\]/g)]
  .map((m) => m[1]);
// Which page component serves which admin route, read out of the
// router. This is the join that makes the check below derived rather
// than a list somebody has to remember to extend.
const ROUTES = Object.fromEntries(
  [...APP.matchAll(/path="(\/admin[^"]*)"\s*\n?\s*element=\{<(\w+)\s*\/>\}/g)]
    .map((m) => [m[1], m[2]]));

console.log("\n1. the nav is in ONE place");
check("the component has a list of links", ITEMS.length >= 10);
// THE DRIFT THAT CAUSED THE REFACTOR. Nineteen copies, and the
// Dashboard's had twelve links where everyone else's had nine.
//
// THE ELEMENT, NOT THE STRING. Searching for `className="nav"` anywhere
// in the file matched a COMMENT in AdminCameras explaining why the old
// test failed -- the third check written this way in one sitting, each
// passing or failing on whether a word appeared rather than on what
// the code did. A nav is a div that opens with that class.
const inline = files.filter((f) => /<div\s+className="nav"/.test(src[f]));
check("and no page builds its own alongside it", inline, []);

console.log("\n2. every page the nav links to carries the nav");
// THE ONE-WAY DOOR, stated as the rule it always was. A page good
// enough to link to from everywhere is a page an operator has to be
// able to leave.
for (const to of ITEMS) {
  const page = ROUTES[to];
  if (!page) { check(`  ${to} is a real route`, false); continue; }
  const f = `${page}.jsx`;
  if (!src[f]) { check(`  ${to} → ${f} exists`, false); continue; }
  check(`  ${to}`, src[f].includes("<AdminNav"));
}

console.log("\n3. the pages that drifted out of reach are in it");
// Named in the refactor's own account of what went wrong: they
// existed, worked, and were reachable from exactly one page.
for (const to of ["/admin/claims", "/admin/reviews", "/admin/swing-audit",
                  "/admin/production-flow"]) {
  check(`  ${to}`, ITEMS.includes(to));
}

console.log("\n4. the active item is derived, not hand-marked");
// A page that marks its own link is a page that can be added without
// being added to anyone else, which is precisely what drifted.
check("the component reads the URL", NAV.includes("useLocation()"));
check("...and decides from it", /pathname === to \? "active"/.test(NAV));
// A LINK marking itself, which is the thing that drifted -- not any
// element with that class. AdminFlowManual passes `<span
// className="active">Cutting</span>` as the nav's `children`, which is
// the component's own documented way for one page to show where it
// sits inside a flow, and is not a page deciding which nav item is
// current.
check("and no page marks a nav link itself",
      files.filter((f) => /<Link[^>]*className="active"/s.test(src[f])), []);

console.log("\n5. a signed-out operator is given a way in, not prose");
let guarded = 0;
for (const f of files) {
  // THE RENDER GUARD, not the first mention. Every one of these pages
  // also has `if (!adminPassword) return;` inside a loader, and a
  // window anchored on that finds no sign-in and reports a page that
  // is perfectly fine as broken.
  const m = /if\s*\(!adminPassword\)\s*\{\s*\n?\s*return\s*\(/.exec(src[f]);
  if (!m) continue;
  guarded += 1;
  const block = src[f].slice(m.index, m.index + 900);
  // Either answer is a way in: a link to the sign-in page, or the
  // password field itself rendered in place.
  check(`  ${f}`,
        block.includes('to="/admin"') || /type="password"/.test(block));
}
// AND THE LOOP RAN. This section checked nothing at all for however
// long the list feeding it was empty; a count is what tells the
// difference between "all of them pass" and "there were none".
check("...and there were pages to check", guarded >= 5, true);

console.log("\n6. and every page reads the password from the same place");
{
  // THE BUG THIS CAUGHT. Production Flow read
  // localStorage["adminPassword"] -- a key nothing writes -- so it was
  // signed out forever while every page beside it was signed in, and
  // its Sign in button led to the Dashboard the operator was already
  // signed into. A loop with no error in it anywhere.
  const KNOWN = ["golfreelz.adminPassword", "parone.adminPassword"];
  const re = /localStorage\.getItem\(\s*(?:"([^"]*)"|'([^']*)')\s*\)/g;
  for (const f of files) {
    let m;
    const bad = [];
    while ((m = re.exec(src[f])) !== null) {
      const k = m[1] ?? m[2];
      if (/admin|password|pw/i.test(k) && !KNOWN.includes(k)) bad.push(k);
    }
    if (!/admin/i.test(src[f])) continue;
    check(`  ${f} invents no key of its own`, bad, []);
  }
  const helper = readFileSync(
    join(ROOT, "frontend/src/adminAuth.js"), "utf8");
  check("the shared reader knows both spellings",
        KNOWN.every((k) => helper.includes(k)));
  check("...and survives storage that throws", /catch/.test(helper));
}

console.log(`\n${failed.length
  ? `${failed.length} FAILED:\n  ${failed.join("\n  ")}` : "all ok"}`);
process.exit(failed.length ? 1 : 0);
