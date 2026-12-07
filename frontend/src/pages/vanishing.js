/* A DELETED ROW GOES THE MOMENT IT IS DELETED.
 *
 * WHAT IT WAS. Press delete, press yes, and the card sat there for
 * about five seconds before vanishing. Nothing was wrong: the handler
 * awaited the delete and then awaited `load()`, and `load()` is five
 * requests, one of which probes a video file per row for its
 * duration. The row was gone on the server the whole time; the page
 * was waiting to be told something it already knew.
 *
 * Five seconds of a card you have just deleted still sitting there is
 * long enough to press it again, and long enough to wonder whether
 * the button worked.
 *
 * SO HIDE IT ON THE CLICK, and let the reload confirm it. The row is
 * put in this set before the request goes out and filtered out of
 * every column while it is there.
 *
 * AND PUT IT BACK IF THE DELETE IS REFUSED. The server does refuse —
 * a recording whose clip has been broadcast is not deletable, because
 * a retraction is a decision somebody makes about that clip and not a
 * side effect of tidying up the recording. An optimistic hide that
 * could not be taken back would show that refusal as a row that
 * vanished and came back on the next reload, with the error attached
 * to nothing.
 *
 * PRUNED AGAINST THE SERVER, NOT CLEARED. `load()` runs for its own
 * reasons too — the active-work tick calls it whenever anybody's job
 * finishes — so a blanket clear would un-hide a row whose delete was
 * still in flight and flash it back. An id is dropped from the set
 * only once the fresh data no longer carries it, which is the server
 * agreeing the row is gone.
 */

const KINDS = ["raw", "cut", "clip"];

export function emptyVanished() {
  return { raw: new Set(), cut: new Set(), clip: new Set() };
}

function withKind(v, kind, fn) {
  const next = { ...emptyVanished(), ...(v || {}) };
  next[kind] = new Set(next[kind] || []);
  fn(next[kind]);
  return next;
}

/** Hide this row from now until the server confirms it is gone. */
export function markVanished(v, kind, id) {
  if (!KINDS.includes(kind) || id == null) return v;
  return withKind(v, kind, (s) => s.add(id));
}

/** Put it back — the delete was refused, or never happened. */
export function restoreVanished(v, kind, id) {
  if (!KINDS.includes(kind) || id == null) return v;
  return withKind(v, kind, (s) => s.delete(id));
}

/**
 * Drop the ids the fresh data no longer carries.
 *
 * `present` is `{ raw: [...ids], cut: [...ids], clip: [...ids] }` as
 * the reload found them. An id still in the data stays hidden: either
 * its delete has not landed yet, or it was refused and `restore` has
 * already taken it out of the set.
 */
export function pruneVanished(v, present = {}) {
  const next = { ...emptyVanished(), ...(v || {}) };
  let changed = false;
  for (const kind of KINDS) {
    const have = new Set(present[kind] || []);
    const kept = new Set();
    for (const id of next[kind] || []) {
      if (have.has(id)) kept.add(id);
      else changed = true;
    }
    next[kind] = kept;
  }
  // The same object back when nothing moved, so a reload that found
  // no deletions does not re-render every column for nothing.
  return changed ? next : v;
}

/** Is this row currently hidden? */
export function isVanished(v, kind, id) {
  return !!(v && v[kind] && v[kind].has(id));
}

export default { emptyVanished, markVanished, restoreVanished,
                 pruneVanished, isVanished };
