/**
 * The expand button on a broadcast channel fills an iPhone's screen.
 *
 * THE DEVICE THIS REPRODUCES, AND WHY EMULATING ITS SIZE IS NOT ENOUGH.
 * iPhone Safari has no element fullscreen: `requestFullscreen` is not on
 * Element there, and `webkitRequestFullscreen` is iPad-only. So the
 * button called a method that did not exist and the press did nothing
 * whatsoever -- no error, no change, the same press that fills the
 * screen on a laptop. Chromium HAS both methods at every window size,
 * so a phone viewport alone would have passed on the bug. The capability
 * is removed as well, which is the part that makes this a phone.
 *
 * AND THE OTHER DIRECTION, because a fallback that fires everywhere is
 * its own bug: on a browser that CAN do it, the real fullscreen must
 * still be what happens.
 *
 * Needs a built frontend (`cd frontend && npm run build`) and ffmpeg.
 *
 *     node tools/watch_fills_phone_test.mjs
 */
import pw from '/opt/node-tools/node_modules/playwright/index.js';
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const { chromium, devices } = pw;
const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..');
const DIST = path.join(ROOT, 'frontend', 'dist');
if (!fs.existsSync(path.join(DIST, 'index.html'))) {
  console.log('SKIP: no frontend/dist — run `cd frontend && npm run build`');
  process.exit(0);
}

const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'watchfs-'));
const CLIP = path.join(TMP, 'clip.mp4');
execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'lavfi', '-i',
  'testsrc=size=640x360:rate=15:duration=6', '-pix_fmt', 'yuv420p', CLIP]);
// A joined channel: two swings in one file, the second starting at 3s.
const REEL = path.join(TMP, 'reel.mp4');
execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'lavfi', '-i',
  'testsrc=size=640x360:rate=15:duration=6', '-pix_fmt', 'yuv420p', REEL]);

const TYPES = { '.html': 'text/html', '.js': 'text/javascript',
                '.css': 'text/css', '.mp4': 'video/mp4',
                '.svg': 'image/svg+xml', '.png': 'image/png' };
const srv = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://x');
  if (u.pathname === '/reel.mp4') {
    const b = fs.readFileSync(REEL);
    res.writeHead(200, { 'content-type': 'video/mp4',
                         'content-length': b.length,
                         'accept-ranges': 'bytes' });
    return res.end(b);
  }
  if (u.pathname === '/clip.mp4') {
    const b = fs.readFileSync(CLIP);
    res.writeHead(200, { 'content-type': 'video/mp4',
                         'content-length': b.length,
                         'accept-ranges': 'bytes' });
    return res.end(b);
  }
  let f = path.join(DIST, u.pathname);
  if (!f.startsWith(DIST) || !fs.existsSync(f) || fs.statSync(f).isDirectory())
    f = path.join(DIST, 'index.html');          // SPA routes
  const b = fs.readFileSync(f);
  res.writeHead(200, { 'content-type': TYPES[path.extname(f)] || 'text/plain' });
  res.end(b);
});
await new Promise(r => srv.listen(8099, r));

const FAILED = [];
function check(label, got, want = true) {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  console.log('  %s %s', label.padEnd(58),
              ok ? 'ok' : `FAIL got ${JSON.stringify(got)}`);
  if (!ok) FAILED.push(label);
}

const browser = await chromium.launch();

async function open(ctxOpts, strip, withReel, slowReel) {
  const ctx = await browser.newContext(ctxOpts);
  if (strip) {
    // EXACTLY WHAT AN iPHONE IS MISSING, and nothing else.
    await ctx.addInitScript(() => {
      delete Element.prototype.requestFullscreen;
      delete Element.prototype.webkitRequestFullscreen;
      // AND GIVE IT THE ONE AN iPHONE HAS. Chromium has no native
      // video fullscreen, so without a stub the phone path could only
      // ever be half-tested: the fill would be checked and the thing
      // the viewer actually asked for would not. The stub records the
      // calls and fires `webkitendfullscreen` on demand, which is how
      // iOS reports both Done and a clip swapping underneath it.
      window.__fs = { entered: 0, exited: 0, displaying: false };
      HTMLVideoElement.prototype.webkitEnterFullscreen = function () {
        window.__fs.entered += 1;
        window.__fs.displaying = true;
        window.__fsVideo = this;
      };
      HTMLVideoElement.prototype.webkitExitFullscreen = function () {
        window.__fs.exited += 1;
        window.__fs.displaying = false;
      };
      // iOS'S OWN ANSWER TO "IS MY PLAYER UP", which is what the page
      // reads to decide whether to ask for it again.
      Object.defineProperty(HTMLVideoElement.prototype,
                            'webkitDisplayingFullscreen',
                            { get: () => window.__fs.displaying });
      window.__endFullscreen = () => {
        window.__fs.displaying = false;
        window.__fsVideo?.dispatchEvent(new Event('webkitendfullscreen'));
      };
    });
  }
  const page = await ctx.newPage();
  page.on('pageerror', e => {
    console.log('  PAGE ERROR:', e.message);
    FAILED.push('page error: ' + e.message);
  });
  const clipRow = (id, name) => ({
    kind: 'swing', clip_id: id, video_url: `/clip.mp4?v=${id}`, tracer: true,
    thumbnail_url: null, course_name: 'Rivertowne', hole_number: 4,
    yardage: 165, camera_type: 'tee', golfer_name: name,
    captured_at: '2026-12-11T09:00:00', ball_in_cup: false,
    distance_from_pin_feet: 12.5, is_highlight: true, highlight_tag: null,
  });

  // ORDER MATTERS, AND IT IS BACKWARDS. Playwright tries the most
  // recently registered route first, so the catch-all goes in FIRST or
  // it answers everything and the playlist never arrives -- which
  // presents as an empty player, not as a routing mistake.
  await page.route('**/api/**', r => r.fulfill({ json: {} }));
  await page.route('**/js.stripe.com/**', r => r.abort());
  await page.route('**/api/public/contests*', r => r.fulfill({ json: [] }));
  await page.route('**/api/broadcast/channels/**/reel', async (r) => {
    // A COLD CHANNEL OF A HUNDRED SWINGS TAKES A WHILE TO JOIN, and
    // the viewer presses the expand button while it is still being
    // built. That is the sequence this delay reproduces.
    if (slowReel) await new Promise((res) => setTimeout(res, 1500));
    return r.fulfill({ json: withReel
      ? { key: 'course-2', label: 'Rivertowne', reel: '/reel.mp4',
          total_sec: 6,
          clips: [{ ...clipRow(1, 'B. Baldwin'), start_sec: 0,
                    duration_sec: 3 },
                  { ...clipRow(2, 'A. Partner'), start_sec: 3,
                    duration_sec: 3 }] }
      : { key: 'course-2', label: 'Rivertowne', reel: null, clips: [] } });
  });
  await page.route('**/api/broadcast/channels/**/playlist*', r =>
    r.fulfill({ json: { key: 'course-2', label: 'Rivertowne',
                        clips: [clipRow(1, 'B. Baldwin'),
                                clipRow(2, 'A. Partner')] } }));
  await page.goto('http://localhost:8099/watch?channel=course-2');
  await page.waitForSelector('.watch-frame video', { timeout: 20000 });
  return { ctx, page };
}

console.log('an iPhone: no element fullscreen, so the page fills itself');
{
  const { ctx, page } = await open({ ...devices['iPhone 13'], hasTouch: true },
                                   true, false);
  const vp = page.viewportSize();
  const before = await page.locator('.watch-frame').boundingBox();
  check('before the press, the frame is a band on the page',
        before.height < vp.height * 0.6);
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT + '-before.png' });

  await page.locator('button[title="Fill the screen"]').click();
  await page.waitForTimeout(400);

  const after = await page.locator('.watch-frame').boundingBox();
  check('after the press, the frame is as WIDE as the screen',
        Math.round(after.width), vp.width);
  check('...and as TALL as the screen', Math.round(after.height), vp.height);
  check('...and starts at the very top', Math.round(after.y), 0);

  // THE PICTURE, not just its box. A frame that filled while the video
  // stayed a 16/9 band inside it is the same failure one level down,
  // and it is the one the operator would actually see.
  const v = await page.locator('.watch-frame video').boundingBox();
  check('the video fills the frame it is in',
        [Math.round(v.width), Math.round(v.height)], [vp.width, vp.height]);

  // THE WAY BACK OUT. There is no Esc on a phone, so if this button
  // goes under the home indicator the viewer is stuck.
  const btn = await page.locator('.watch-controls button').first().boundingBox();
  check('the way out is on screen',
        btn.y + btn.height <= vp.height && btn.x >= 0 && btn.y >= 0);
  // ── THE PICTURE IS THE WHOLE PICTURE ────────────────────────────
  //
  // SIZE CHECKS ALONE PASSED ON TWO REAL FAULTS, both of which a
  // screenshot showed at a glance. The page's global menu button sits
  // in a stacking context at z-index 1200 and was painted on top of
  // the filled video. And the overlay carried `.br` -- "a line break
  // inside an overlay", `display: block; height: 0` -- on the overlay
  // itself, so it collapsed to nothing and its text spilled from the
  // TOP of the frame over the picture instead of sitting in the
  // gradient at the bottom. The frame was the right size through both.
  check('the overlay survived', await page.locator('.watch-overlay').count(), 1);
  const ov = await page.locator('.watch-overlay').boundingBox();
  check('the overlay covers the frame, not a sliver of it',
        Math.round(ov.height), Math.round(after.height));
  const title = await page.locator('.watch-overlay-title').boundingBox();
  check('the golfer\'s name sits in the BOTTOM half, in the gradient',
        title.y > vp.height / 2);
  // WHAT IS ACTUALLY PAINTED over the middle of the video.
  const onTop = await page.evaluate(() => {
    const e = document.elementFromPoint(window.innerWidth / 2,
                                        window.innerHeight / 2);
    return e ? e.tagName : 'none';
  });
  check('nothing of the page is painted over the video', onTop, 'VIDEO');
  const corner = await page.evaluate(() => {
    const e = document.elementFromPoint(35, 45);
    return e ? `${e.tagName}.${(e.className || '').toString().split(' ')[0]}`
             : 'none';
  });
  check('...not the global menu button either',
        corner.includes('gmenu'), false);
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT + '-after.png' });

  await page.locator('.watch-controls button').first().click();
  await page.waitForTimeout(400);
  const back = await page.locator('.watch-frame').boundingBox();
  check('pressing it again gives the page back',
        Math.round(back.height), Math.round(before.height));
  await ctx.close();
}

console.log("an iPhone: iOS's own player goes on top, and survives the loop");
{
  const { ctx, page } = await open({ ...devices['iPhone 13'], hasTouch: true },
                                   true, false);
  await page.locator('button[title="Fill the screen"]').click();
  await page.waitForTimeout(400);

  // THE THING THE VIEWER ASKED FOR. Edge to edge with the status bar
  // gone is iOS's player and nothing else; a filled div cannot do it.
  check("iOS's player was asked for",
        await page.evaluate(() => window.__fs.entered) >= 1);
  check('...and the page under it is filled too, not a band',
        await page.locator('.watch-frame.watch-frame-filled').count(), 1);

  // A CLIP CHANGE CLOSES THE PLAYER ON iOS. The loop must come back,
  // and must not be mistaken for the viewer leaving.
  const was = await page.evaluate(() => window.__fs.entered);
  await page.evaluate(() => {
    const v = document.querySelector('.watch-frame video');
    v.dispatchEvent(new Event('ended'));           // the clip finishes
    window.__endFullscreen();                      // iOS closes its player
  });
  await page.waitForTimeout(1200);
  check('after a clip change the page is STILL filled',
        await page.locator('.watch-frame.watch-frame-filled').count(), 1);
  check("...and the next clip asked for iOS's player again",
        await page.evaluate(() => window.__fs.entered) > was);

  // ── THE OTHER iOS, WHICH KEEPS ITS PLAYER ACROSS THE SWAP ───────
  //
  // Then nothing must be asked for at all. Asking again re-presents
  // the player -- pause button, volume, scrubber, over a clip already
  // playing -- once per swing, which is the interruption a channel is
  // meant not to have. Both behaviours are real, so both are driven.
  const held = await page.evaluate(() => window.__fs.entered);
  await page.evaluate(() => {
    const v = document.querySelector('.watch-frame video');
    v.dispatchEvent(new Event('ended'));      // the clip finishes...
  });                                          // ...and iOS keeps the player
  await page.waitForTimeout(1200);
  check("iOS's player was NOT re-presented over the next clip",
        await page.evaluate(() => window.__fs.entered), held);
  check('...and the viewer is still full screen',
        await page.evaluate(() => window.__fs.displaying));

  // AND DONE STILL MEANS DONE.
  await page.waitForTimeout(300);
  await page.evaluate(() => window.__endFullscreen());
  await page.waitForTimeout(400);
  check('pressing Done on iOS\'s player gives the page back',
        await page.locator('.watch-frame.watch-frame-filled').count(), 0);
  await ctx.close();
}

console.log('a joined channel: one load, so iOS shows its controls once');
{
  const { ctx, page } = await open({ ...devices['iPhone 13'], hasTouch: true },
                                   true, true);
  const srcOf = () => page.evaluate(() =>
    document.querySelector('.watch-frame video').getAttribute('src'));
  check('the page is playing the joined file, not a clip',
        await srcOf(), '/reel.mp4');
  check('...and it loops, so the wrap is a seek and not a load',
        await page.evaluate(() =>
          document.querySelector('.watch-frame video').loop));
  check('the first swing is captioned',
        (await page.locator('.watch-overlay-title').textContent()).trim(),
        'B. Baldwin');

  await page.locator('button[title="Fill the screen"]').click();
  await page.waitForTimeout(400);
  const entered = await page.evaluate(() => window.__fs.entered);
  check("iOS's player was asked for once", entered, 1);

  // ── ACROSS A SWING BOUNDARY ─────────────────────────────────────
  //
  // THE WHOLE POINT, in one check: the `src` must not change. A new
  // `src` is a media load, and a media load is what makes iOS throw
  // its controls over the picture -- which is what was reported, once
  // per swing, and what no amount of guarding could stop.
  await page.evaluate(() => {
    const v = document.querySelector('.watch-frame video');
    Object.defineProperty(v, 'currentTime', { value: 4, configurable: true });
    v.dispatchEvent(new Event('timeupdate'));
  });
  await page.waitForTimeout(600);
  check('the caption moved to the next swing',
        (await page.locator('.watch-overlay-title').textContent()).trim(),
        'A. Partner');
  check('THE FILE DID NOT CHANGE', await srcOf(), '/reel.mp4');
  check("...so iOS was never asked for its player again",
        await page.evaluate(() => window.__fs.entered), entered);
  check('...and the viewer is still in it',
        await page.evaluate(() => window.__fs.displaying));
  await ctx.close();
}

console.log('a reel that arrives AFTER the viewer is already full screen');
{
  // THE REGRESSION THIS GUARDS. Skipping the swap because iOS's
  // player was already up threw the reel away and left the whole
  // session on one-file-per-swing -- which IS the controls coming
  // back between every swing, caused by the code meant to fix it.
  const { ctx, page } = await open({ ...devices['iPhone 13'], hasTouch: true },
                                   true, true, true);
  const srcOf = () => page.evaluate(() => {
    const v = document.querySelector('.watch-frame video');
    return v ? v.getAttribute('src') : 'NO VIDEO';
  });
  check('it starts clip by clip while the reel is being built',
        (await srcOf()).startsWith('/clip.mp4'));
  await page.locator('button[title="Fill the screen"]').click();
  await page.waitForTimeout(400);
  check("the viewer is in iOS's player",
        await page.evaluate(() => window.__fs.displaying));
  // ...and only now does the reel turn up.
  await page.waitForTimeout(2000);
  check('the reel is NOT swapped in under the player',
        (await srcOf()).startsWith('/clip.mp4'));

  // THE NEXT CLIP BOUNDARY IS A LOAD ALREADY. Spending it on the reel
  // costs nothing extra and is the last load the viewer gets.
  await page.evaluate(() => {
    document.querySelector('.watch-frame video')
      .dispatchEvent(new Event('ended'));
  });
  await page.waitForTimeout(800);
  check('THE CLIP BOUNDARY JOINED THE CHANNEL', await srcOf(), '/reel.mp4');
  check('...and it loops from here on', await page.evaluate(() =>
    document.querySelector('.watch-frame video').loop));
  await ctx.close();
}

console.log('a reel deleted under a playing screen falls back, not black');
{
  const { ctx, page } = await open({ ...devices['iPhone 13'], hasTouch: true },
                                   true, true);
  check('it starts on the joined file',
        await page.evaluate(() =>
          document.querySelector('.watch-frame video').getAttribute('src')),
        '/reel.mp4');
  // WHAT THE SWEEP DOES TO IT. Reels are thrown out first under disk
  // pressure because they rebuild in seconds -- so a screen looping
  // overnight can have its file deleted mid-playback.
  await page.evaluate(() => {
    document.querySelector('.watch-frame video')
      .dispatchEvent(new Event('error'));
  });
  await page.waitForTimeout(1500);
  const src = await page.evaluate(() => {
    const v = document.querySelector('.watch-frame video');
    return v ? v.getAttribute('src') : 'NO VIDEO';
  });
  check('it went back to playing clip by clip', src.startsWith('/clip.mp4'));
  check('...and a swing is on screen, not a black box',
        await page.locator('.watch-overlay-title').count(), 1);
  await ctx.close();
}

console.log('a channel that cannot be joined still plays, clip by clip');
{
  const { ctx, page } = await open({ ...devices['iPhone 13'], hasTouch: true },
                                   true, false);
  check('it fell back to the playlist',
        (await page.evaluate(() =>
          document.querySelector('.watch-frame video').getAttribute('src')))
          .startsWith('/clip.mp4'));
  check('...and still has a swing on screen',
        await page.locator('.watch-overlay-title').count(), 1);
  await ctx.close();
}

console.log('a laptop: the real fullscreen, not the fallback');
{
  const { ctx, page } = await open({ viewport: { width: 1280, height: 800 } },
                                   false, false);
  check('the element can do it here',
        await page.evaluate(() =>
          typeof document.querySelector('.watch-frame').requestFullscreen
          === 'function'));
  await page.locator('button[title="Fill the screen"]').click();
  await page.waitForTimeout(400);
  check('THE FALLBACK STAYS OUT OF THE WAY',
        await page.locator('.watch-frame.watch-frame-filled').count(), 0);
  check("...and iOS's player is not dragged in either",
        await page.evaluate(() => window.__fs ? window.__fs.entered : 0), 0);
  await ctx.close();
}

await browser.close();
srv.close();
fs.rmSync(TMP, { recursive: true, force: true });
console.log();
if (FAILED.length) {
  console.log('FAIL: %d check(s)', FAILED.length);
  FAILED.forEach(f => console.log('  - ' + f));
} else console.log('all ok');
process.exit(FAILED.length ? 1 : 0);
