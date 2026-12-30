/*
 * WHICH PHOTOGRAPH AND HEADLINE EACH PAGE WEARS.
 *
 * Photographs live in public/tv as photo-<name>.webp plus a -960 phone
 * size: marsh, cliffs, pines, mountain, links, pond, desert, meadow.
 * To add one, drop the pair of files in and name it here.
 *
 * Customer pages get the full header band (customerBand); the staff
 * console gets a title band beside its sidebar (adminBand).
 */
const CUSTOMER = [
  [/^\/login/,        { image: "pond",     eyebrow: "Your account", title: "Welcome back" }],
  [/^\/signup/,       { image: "meadow",   eyebrow: "Join TeeVision", title: "Every shot, kept" }],
  [/^\/courses/,      { image: "mountain", eyebrow: "Courses", title: "Find your course" }],
  [/^\/sample/,       { image: "cliffs",   eyebrow: "Sample gallery", title: "See what you'll get" }],
  [/^\/legal/,        { image: "pines",    eyebrow: "TeeVision", title: "" }],
  [/^\/contests/,     { image: "desert",   eyebrow: "Compete", title: "Live contests" }],
  [/^\/(watch|c\/)/,  { image: "links",    eyebrow: "Broadcast", title: "" }],
  [/^\/(me|p\/)/,     { image: "marsh",    eyebrow: "Your rounds", title: "" }],
  [/^\/r\//,          { image: "cliffs",   eyebrow: "Register your round", title: "" }],
  [/^\/(g|review|claim|invite|confirm|pay)\//,
                      { image: "meadow",   eyebrow: "Your TeeVision gallery", title: "" }],
];
const FALLBACK = { image: "marsh", eyebrow: "TeeVision", title: "" };

export function pageBand(pathname) {
  if (/^\/(admin|operator)/.test(pathname)) return null;
  if (pathname === "/") return null;
  for (const [re, band] of CUSTOMER) if (re.test(pathname)) return band;
  return FALLBACK;
}

const ADMIN = [
  ["/admin/participants",     "marsh",    "Players", "Everyone who has signed up."],
  ["/admin/identify",         "mountain", "Player ID", "Put a name on every swing."],
  ["/admin/claims",           "desert",   "Claims", "Hole-in-one prize claims."],
  ["/admin/reviews",          "pond",     "Reviews", "Footage waiting on a human eye."],
  ["/admin/courses",          "mountain", "Courses", "Where TeeVision runs."],
  ["/admin/upload-videos",    "links",    "Upload", "Bring footage in."],
  ["/admin/long-upload",      "links",    "Long upload", "One recording, every swing."],
  ["/admin/production-flow",  "marsh",    "Production flow", "One stage at a time."],
  ["/admin/production",       "pines",    "Production", "Shape every shot."],
  ["/admin/produced-clips",   "cliffs",   "Produced clips", "What golfers receive."],
  ["/admin/broadcast-clips",  "links",    "Broadcast", "Clips on air."],
  ["/admin/cameras",          "pines",    "Cameras", "The rigs, live."],
  ["/admin/capture-lab",      "pines",    "Capture lab", "Which engine each camera runs."],
  ["/admin/swing-audit",      "pond",     "Swing audit", "Check what the detector heard."],
  ["/admin/showcase",         "meadow",   "Home videos", "What the front page shows."],
  ["/admin",                  "marsh",    "Dashboard", "Everything at a glance."],
];

/** The staff console's title band, or null outside /admin. */
export function adminBand(pathname) {
  if (!/^\/admin(\/|$)/.test(pathname)) return null;
  for (const [prefix, image, title, sub] of ADMIN) {
    if (pathname === prefix || pathname.startsWith(prefix + "/")) {
      return { image, title, sub };
    }
  }
  const last = pathname.split("/").filter(Boolean).pop() || "Console";
  return { image: "pines",
           title: last.replace(/[-_]/g, " ").replace(/^./, (c) => c.toUpperCase()),
           sub: "Operator console." };
}
