/*
 * WHICH PHOTOGRAPH AND HEADLINE EACH CUSTOMER PAGE WEARS.
 *
 * The strips are crops of the home photograph (public/tv/band-*.webp,
 * plus a -960 phone size). To give a page its own photograph, drop
 * `band-<name>.webp` and `band-<name>-960.webp` into public/tv and name
 * it here. Staff pages (/admin, /operator) get none.
 */
const BANDS = [
  [/^\/login/,        { image: "sunrise", eyebrow: "Your account", title: "Welcome back" }],
  [/^\/signup/,       { image: "canopy",  eyebrow: "Join TeeVision", title: "Every shot, kept" }],
  [/^\/courses/,      { image: "green",   eyebrow: "Courses", title: "Find your course" }],
  [/^\/sample/,       { image: "water",   eyebrow: "Sample gallery", title: "See what you'll get" }],
  [/^\/legal/,        { image: "mist",    eyebrow: "TeeVision", title: "" }],
  [/^\/contests/,     { image: "fairway", eyebrow: "Compete", title: "Live contests" }],
  [/^\/(watch|c\/)/,  { image: "water",   eyebrow: "Broadcast", title: "" }],
  [/^\/(me|p\/)/,     { image: "mist",    eyebrow: "Your rounds", title: "" }],
  [/^\/r\//,          { image: "green",   eyebrow: "Register your round", title: "" }],
  [/^\/(g|review|claim|invite|confirm|pay)\//,
                      { image: "fairway", eyebrow: "Your TeeVision gallery", title: "" }],
];
const FALLBACK = { image: "canopy", eyebrow: "TeeVision", title: "" };

export function pageBand(pathname) {
  if (/^\/(admin|operator)/.test(pathname)) return null;
  if (pathname === "/") return null;
  for (const [re, band] of BANDS) if (re.test(pathname)) return band;
  return FALLBACK;
}
