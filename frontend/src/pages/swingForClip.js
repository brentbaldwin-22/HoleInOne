/* WHICH SAVED SWING A DRAFT IS, OR NONE OF THEM.
 *
 * THE BUG. Editing a draft resolved it against the recording's saved
 * swings like this:
 *
 *     const pos = arr.findIndex((sw) => sw?.clip_id != null
 *                               && sw.clip_id === clip.id);
 *     setEditing({ row, swingPos: pos >= 0 ? pos : 0, addNew: false });
 *
 * `pos >= 0 ? pos : 0`. A lookup that could not find its row opened
 * row zero. So pressing Edit on swing 1002's draft opened swing
 * 1001 — under a header reading swing 1001, with 1001's plotted
 * tracer on the map — and saving would have written 1002's work over
 * 1001's record. The operator sees a map; nothing on it says it is
 * the wrong swing.
 *
 * TWO WAYS TO IDENTIFY A DRAFT, worth different amounts.
 *
 *   `clip_id` is exact. It is the clip the produce wrote this swing
 *   into, stamped at produce time, and it survives a re-cut
 *   renumbering the cuts underneath the saved swings.
 *
 *   The swing NUMBER is what is left when there is no stamp — an
 *   older record, or one whose produce never wrote it. Good enough,
 *   and checkable: the cut goes to the wizard alongside the record so
 *   it can say when the two cannot both be about the same swing.
 *
 * AND WHEN NEITHER ANSWERS, THE ANSWER IS "none". Not zero. The
 * caller opens a new swing that knows its own number, so a save
 * appends under that number rather than one past the highest, which
 * on a hand-cut recording would invent a swing 1003 beside the 1002
 * being edited.
 */

/** The cut a draft was made from, out of the rows the page already has. */
export function cutForClip(cuts, clip) {
  const rows = cuts || [];
  if (!clip) return null;
  const byId = clip.audio_cut_id != null
    ? rows.find((x) => x.id === clip.audio_cut_id) : null;
  if (byId) return byId;
  // UNPOINTED CLIPS STILL HAVE A CUT. `_clear_previous` nulls
  // `audio_cut_id` rather than deleting the clip, so a re-cut leaves
  // drafts whose link is gone while the swing number is still right.
  if (clip.cut_idx == null) return null;
  return rows.find((x) => x.long_upload_id === clip.long_upload_id
                   && Number(x.idx) === Number(clip.cut_idx)) || null;
}

/** What the wizard should be told the cut knew, or null. */
export function seedFromCut(cut, clip) {
  if (cut) {
    return {
      idx: cut.idx,
      impact_frame: cut.impact_frame,
      start_frame: cut.start_frame,
      end_frame: cut.end_frame,
    };
  }
  // NO CUT ROW, BUT STILL THE NUMBER. Without this a new record is
  // appended one past the highest idx, which is a swing nobody asked
  // for sitting beside the one being edited.
  return clip && clip.cut_idx != null ? { idx: clip.cut_idx } : null;
}

/**
 * `{ pos, how, seed }` for this draft.
 *
 * `pos` is -1 when no saved swing is this draft — never 0 as a
 * stand-in for "do not know". `how` is "clip id", "swing number" or
 * "none", which is what lets a caller say why.
 */
export function swingForClip(swings, clip, cuts) {
  const arr = Array.isArray(swings) ? swings : [];
  const cut = cutForClip(cuts, clip);
  const seed = seedFromCut(cut, clip);
  if (!clip) return { pos: -1, how: "none", seed: null };

  let pos = arr.findIndex((sw) => sw && sw.clip_id != null
                          && sw.clip_id === clip.id);
  if (pos >= 0) return { pos, how: "clip id", seed };

  if (clip.cut_idx != null) {
    pos = arr.findIndex((sw) => sw && sw.idx != null
                        && Number(sw.idx) === Number(clip.cut_idx));
    if (pos >= 0) return { pos, how: "swing number", seed };
  }
  return { pos: -1, how: "none", seed };
}

export default swingForClip;
