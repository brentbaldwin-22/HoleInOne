/* WHO IS WORKING, MERGED INTO WHAT THE PAGE ALREADY BELIEVED.
 *
 * THE BUG THIS EXISTS TO END. This was written inline, and the loop
 * that clears a finished recording's flags read `activeIds.current`
 * from inside the `setRuns` updater:
 *
 *     setRuns((s) => {
 *       ...
 *       for (const id of activeIds.current) {        // <- read late
 *         if (now.has(id) || polling.current.has(id)) continue;
 *         next[id] = { ...cleared };
 *       }
 *       return next;
 *     });
 *     activeIds.current = now;                       // <- ran FIRST
 *
 * React 18 does not call that updater where it is written. It queues
 * it and runs it at render time, which is after the rest of the tick
 * has finished -- so by then `activeIds.current` had already been
 * reassigned to `now`, the loop walked the recordings that are
 * running RIGHT NOW, `now.has(id)` was true for every one of them,
 * and it cleared nothing. Ever.
 *
 * What the operator saw: finish cutting a recording by hand, and the
 * raw card goes on saying RUNNING and the flow strip goes on saying
 * "Listening for strikes" until the page is reloaded. The listener
 * had stopped; only the page had not heard. Nothing downstream was
 * wrong, which is why it survived -- it cost confidence rather than
 * clips.
 *
 * THE FIX IS THE SHAPE, NOT A REORDER. Moving the assignment above
 * the call would work today and break again the moment somebody adds
 * a line between them, because the hazard is invisible: the code
 * reads as if it runs in the order it is written. A function that
 * takes the previous set AS AN ARGUMENT cannot read it at the wrong
 * time, so the ordering stops being something to remember.
 */

/** One active row as `/flow/active` serves it, flattened for the page. */
function fromRow(prev, a) {
  return {
    ...(prev || {}),
    running: !!a.flow_running,
    flow_running: !!a.flow_running,
    produce_running: !!a.produce_running,
    produce_stage: a.produce_running ? a.stage : null,
    produce_queued: a.produce_queued || 0,
    produce_swing: a.produce_swing ?? null,
    busy: !!(a.flow_running || a.produce_running),
    stage: a.stage,
    done: a.done,
    total: a.total,
    elsewhere: !a.known_here,
  };
}

/** The flags a recording gets when whoever was working on it stopped. */
function cleared(prev) {
  return {
    ...(prev || {}),
    running: false,
    flow_running: false,
    produce_running: false,
    produce_stage: null,
    busy: false,
    produce_queued: 0,
  };
}

/**
 * Fold one `/flow/active` answer into the page's `runs` map.
 *
 * `prev`      what the page believes now (the `runs` state).
 * `rows`      the endpoint's `active` array.
 * `wasActive` the ids the PREVIOUS tick found active. Passed by value
 *             on purpose -- see the note at the top of this file.
 * `polling`   ids this page is watching itself, whose own status wins:
 *             it is asked for more often and carries the report the
 *             page prints when the run ends.
 *
 * Returns `{ next, nowActive, stopped }`. `stopped` is the ids that
 * were working and are not any more, which is when the columns have
 * something new in them and are worth reloading.
 */
export function mergeActiveRuns({ prev = {}, rows = [], wasActive = [],
                                  polling = [] } = {}) {
  const now = new Set((rows || []).map((a) => a.upload_id));
  const held = polling instanceof Set ? polling : new Set(polling || []);
  const before = wasActive instanceof Set
    ? wasActive : new Set(wasActive || []);

  const next = { ...(prev || {}) };
  for (const a of rows || []) {
    if (held.has(a.upload_id)) continue;
    next[a.upload_id] = fromRow(next[a.upload_id], a);
  }
  // AND WHEN SOMEBODY ELSE'S WORK STOPS, the row it wrote is new on
  // this page. Clear the flags and reload, or the card goes on saying
  // "producing" until something else happens to reload the columns.
  const stopped = [];
  for (const id of before) {
    if (now.has(id) || held.has(id)) continue;
    next[id] = cleared(next[id]);
    stopped.push(id);
  }
  return { next, nowActive: now, stopped };
}

export default mergeActiveRuns;
