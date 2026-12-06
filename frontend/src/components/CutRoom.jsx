import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "../api.js";
import { zoneName } from "../zones.js";

/*
 * CUTTING ONE RECORDING: THE MACHINE'S PASS AND THE OPERATOR'S.
 *
 * The audio cutter listens for a strike and takes four seconds before
 * it and eight after. It is right most of the time and wrong in two
 * ways that each cost a clip: a swing it never heard, and a noise it
 * mistook for one. Both are answered here, on one screen -- the pass
 * runs the moment this opens, every cut it makes is listed beside the
 * video with the frame it heard, and the operator watches the same
 * recording and adds the ones it missed or throws away the ones it
 * imagined.
 *
 * THE PASS STARTS ON ITS OWN. An operator who opened this has already
 * decided this recording needs cutting; a button that asks them to
 * say so again is a button that can be forgotten, and a recording
 * that sits uncut looks identical to one with no swings in it.
 *
 * THE CUT DOES NOT BLOCK THE WATCHING. A frame-accurate cut re-encodes
 * and takes a few seconds, and the swings in a three-minute recording
 * do not politely wait that long. So a press records the mark
 * immediately, the video never stops, and the cut lands behind it.
 *
 * THE MARK IS THE STRIKE. "Mark impact frame" is literal: the
 * operator says where the ball is hit, and the server cuts the
 * cutter's own window around it -- four seconds before, eight after.
 * The button used to mean "the clip starts here", which left the
 * strike inside it to be ASSUMED at four seconds in, and the produce
 * anchors on that number. A mark on the ball being hit is a
 * measurement; a mark on a clip boundary was a guess about where the
 * strike was meant to fall inside it.
 */

/* THE CUTTER'S OWN WINDOW, which is what the server takes around a
 * marked strike. Mirrored here only to say what the clip will be
 * before the button is pressed; the server does the cutting and
 * these two numbers live there. */
const PRE_SEC = 4;
const POST_SEC = 8;

/* How far back a press lands, because a human reacts after they see
 * it. Tuned to nothing -- it is zero -- and kept as a named constant
 * so that "my marks all land half a second late" has somewhere
 * obvious to be fixed rather than being hunted through the handler.
 *
 * AND IT STAYS ZERO UNLESS SOMEBODY ASKS FOR IT. "When I manually
 * mark an impact frame, cut it at the moment the impact frame is
 * marked -- don't account for any lag." The operator is not pressing
 * a button as a ball flies past; they are stepping a paused video to
 * a frame and marking THAT frame. There is no reaction time in a
 * paused video to correct for, and a correction applied to a
 * deliberate choice does not improve it -- it moves it. */
const REACTION_LEAD_SEC = 0;

/* How often the pass is asked whether it has finished. */
const POLL_MS = 1500;

export function fmtClock(sec) {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return "—";
  const s = Math.max(0, Number(sec));
  const m = Math.floor(s / 60);
  const r = s - m * 60;
  return `${m}:${String(Math.floor(r)).padStart(2, "0")}`
    + `.${String(Math.floor((r % 1) * 10))}`;
}

/*
 * ONE CUT, WHOEVER MADE IT. The cutter's own and the operator's land
 * in the same list and the same stage: a cut is "a swing-sized piece
 * of the recording", and how the piece was chosen is what `detector`
 * says. Showing them apart would invite the question of which list a
 * swing is in, which is never a useful thing to wonder.
 */
function CutRow({ cut, onDelete, busy, onOpen }) {
  const heard = cut.peak_time_sec;
  const made = cut.detector === "manual";
  return (
    <div className="card tight" style={{ margin: 0 }}>
      <div className="row" style={{ justifyContent: "space-between",
                                    gap: 6, alignItems: "baseline" }}>
        <b className="small">swing {(cut.idx ?? 0) + 1}</b>
        <span className="pill small">{made ? "by hand" : "heard"}</span>
      </div>
      <div className="tiny muted" style={{ marginTop: 2 }}>
        {/* THE FRAME, NOT ONLY THE SECOND. Every number downstream --
            the impact the produce anchors on, the window the wizard
            opens -- is a frame, and "33.48s" cannot be checked
            against any of them without doing arithmetic by hand. */}
        {heard != null && (
          <>strike at {fmtClock(heard)}
            {cut.impact_frame != null && <> · <b>f{cut.impact_frame}</b></>}
            <br /></>
        )}
        {cut.start_sec != null && (
          <>{fmtClock(cut.start_sec)} → {fmtClock(cut.end_sec)}
            {cut.duration_sec != null && ` · ${cut.duration_sec}s`}</>
        )}
        {cut.fps != null && <> · {cut.fps}fps</>}
      </div>
      <div className="row" style={{ gap: 8, marginTop: 4, flexWrap: "wrap" }}>
        {cut.tee_url
          ? <button type="button" className="btn ghost small"
                    style={{ width: "auto" }}
                    onClick={() => onOpen(cut.tee_url, `swing ${
                      (cut.idx ?? 0) + 1} — tee`)}>tee angle</button>
          : <span className="tiny muted">no tee angle</span>}
        {cut.green_url
          ? <button type="button" className="btn ghost small"
                    style={{ width: "auto" }}
                    onClick={() => onOpen(cut.green_url, `swing ${
                      (cut.idx ?? 0) + 1} — green`)}>green angle</button>
          : <span className="tiny muted">no green angle</span>}
      </div>
      {/* ── AND THE WAY BACK ────────────────────────────────────────
          A cut the machine imagined -- a car door, a practice swing --
          is the other half of why this screen exists, and leaving it
          to be deleted from another page would mean watching the
          recording twice. Refused once a draft has been produced from
          it: that draft would be left pointing at a swing that no
          longer exists, which reads as provenance and is not. */}
      <button type="button" className="btn ghost danger small"
              style={{ width: "100%", marginTop: 4 }}
              disabled={busy || !!cut.produced}
              title={cut.produced
                ? "a draft has been produced from this swing — send that "
                  + "back first"
                : "delete this cut and its two angle files; the recording "
                  + "itself is untouched"}
              onClick={() => onDelete(cut)}>
        {busy ? "removing…" : "delete this cut"}
      </button>
    </div>
  );
}

/* A mark the operator has just made, before the server has answered.
   It is a separate thing from a cut ON PURPOSE: the press is what
   happened, the cut is what the server made of it, and only one of
   those two should be able to be lost. */
function PendingRow({ mark, onRetry }) {
  return (
    <div className="card tight" style={{ margin: 0,
                                         background: "var(--warn-bg, #fdf3d7)" }}>
      {/* ── NAMED AND COUNTING, LIKE A PRODUCE ───────────────────
          A cut re-encodes both angles and takes a few seconds, and
          a card that only said "marked" while that happened was
          indistinguishable from a press that had not registered —
          which is the same silence the drafts column was fixed for.
          The swing number is the one it will land as: cuts made by
          hand number from MANUAL_IDX_BASE, so it cannot be known
          until the server answers, and what IS known is which
          strike this is of the ones marked in this sitting. */}
      <div className="small">
        <b>{mark.state === "cutting"
          ? `Swing ${mark.n} is being cut…` : "That cut failed"}</b>
      </div>
      <div className="tiny muted" style={{ marginTop: 2 }}>
        strike at {fmtClock(mark.impact ?? mark.start)}
        {" · "}{fmtClock(mark.start)} → {fmtClock(mark.end)}
      </div>
      {mark.state === "cutting" ? (
        <>
          <div className="tiny muted" style={{ marginTop: 2 }}>
            both angles, frame-accurate — the video keeps playing
          </div>
          <div className="shimmer" style={{ height: 3, marginTop: 6 }} />
        </>
      ) : (
        <div className="tiny err-text" style={{ marginTop: 2 }}>
          {mark.error || "no reason was given"}{" "}
          <button type="button" className="btn ghost small"
                  style={{ width: "auto" }}
                  onClick={() => onRetry(mark)}>try again</button>
        </div>
      )}
    </div>
  );
}

export default function CutRoom({ uploadId, adminPassword, onOpenVideo,
                                  onChanged }) {
  const [row, setRow] = useState(null);
  const [cuts, setCuts] = useState(null);
  const [marks, setMarks] = useState([]);
  const [err, setErr] = useState(null);
  const [note, setNote] = useState(null);
  const [running, setRunning] = useState(false);
  const [stage, setStage] = useState(null);
  const [deleting, setDeleting] = useState(0);
  /* THE DURATION ONLY. `now` lived here too, set from the player's
     `timeupdate` four times a second, and the one thing it was for
     was a sentence under the button saying which seconds a press
     would take -- which is gone. Keeping it would re-render the
     dialog, the cut list and every row in it several times a second
     to compute nothing. */
  const [dur, setDur] = useState(0);

  const video = useRef(null);
  /* THE COUNTER, NOT marks.length. Two presses in the same tick both
     read the same length and both call themselves clip 3. */
  const seq = useRef(0);
  const started = useRef(false);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  /* ── THE CALLER'S CALLBACK, IN A REF ─────────────────────────────
     `loadCuts` is memoised and the effect that first runs it depends
     on that memo. Holding `onChanged` in the dependency list means a
     caller who passes an inline arrow -- the obvious way to write
     `onChanged={() => load()}` -- gets a new identity on every
     render, a new `loadCuts`, a re-run of the effect, a fetch, a
     render: the dialog spinning the network for as long as it is
     open, with nothing on screen to say why. */
  const changed = useRef(onChanged);
  useEffect(() => { changed.current = onChanged; }, [onChanged]);

  const loadCuts = useCallback(async () => {
    try {
      const got = await api.flowCuts(adminPassword, { uploadId, limit: 200 });
      if (!alive.current) return;
      // OLDEST FIRST. The list reads down the recording, which is the
      // order the operator is watching it in; the endpoint serves
      // newest-first because every other page shows a mix of
      // recordings and wants the latest work at the top.
      setCuts([...(got?.cuts || [])].sort(
        (a, b) => (a.start_sec ?? 0) - (b.start_sec ?? 0)));
      // AND THE COLUMNS BEHIND THIS. A cut made here is a card in
      // the Cuts column the moment it lands; waiting for the dialog
      // to close to show it would mean the page and the dialog
      // disagreeing about what exists for as long as it is open.
      if (changed.current) changed.current();
    } catch (e) {
      if (alive.current) setErr(e.message);
    }
  }, [adminPassword, uploadId]);

  useEffect(() => {
    let dead = false;
    api.flowRawOne(adminPassword, uploadId)
      .then((r) => { if (!dead) setRow(r); })
      .catch((e) => { if (!dead) setErr(e.message); });
    return () => { dead = true; };
  }, [adminPassword, uploadId]);

  /* ── THE PASS, WATCHED TO THE END ────────────────────────────────
     `flowStartCuts` returns the moment the job is queued, so the only
     way to know what it found is to keep asking. The columns behind
     this dialog are reloaded when it stops, because what it made is
     new to them too. */
  const watch = useCallback(() => {
    const tick = async () => {
      if (!alive.current) return;
      try {
        const st = await api.flowStatus(adminPassword, uploadId);
        if (!alive.current) return;
        setStage(st?.stage || null);
        if (st?.busy ?? st?.running) {
          setTimeout(tick, POLL_MS);
          return;
        }
        setRunning(false);
        setStage(null);
        await loadCuts();
      } catch {
        // A FAILED ASK IS NOT A FAILED PASS. The job is on the
        // server; stop watching rather than claiming it died.
        if (alive.current) { setRunning(false); setStage(null); }
      }
    };
    setTimeout(tick, 600);
  }, [adminPassword, uploadId, loadCuts]);

  /* ── IT STARTS ITSELF ────────────────────────────────────────────
     Opening this IS the instruction. But not over work that is
     already here: a re-cut deletes the machine's earlier cuts, and an
     operator who opened the dialog to add one swing by hand would
     lose the other four to a pass they never asked for. */
  useEffect(() => {
    if (started.current || cuts === null) return;
    started.current = true;
    if (cuts.length > 0) {
      setNote(`${cuts.length} cut${cuts.length === 1 ? "" : "s"} already `
              + "on this recording, so the listener was not run again — "
              + "“listen again” replaces them.");
      return;
    }
    runPass();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cuts]);

  useEffect(() => { loadCuts(); }, [loadCuts]);

  const runPass = useCallback(async () => {
    setErr(null);
    setNote(null);
    setRunning(true);
    setStage("starting the listener…");
    try {
      await api.flowStartCuts(adminPassword, uploadId);
      watch();
    } catch (e) {
      setRunning(false);
      setStage(null);
      setErr(e.message);
    }
  }, [adminPassword, uploadId, watch]);

  /* ── THE PRESS ───────────────────────────────────────────────────
     Records the mark and fires the cut, in that order, and never
     waits for the second before returning. */
  const cutHere = useCallback(() => {
    const v = video.current;
    if (!v) return;
    const at = Math.max(0, (v.currentTime || 0) - REACTION_LEAD_SEC);
    const total = v.duration || dur || 0;
    if (total && at >= total - 0.05) return;   // nothing left to cut
    seq.current += 1;
    const n = seq.current;
    setMarks((m) => [...m, {
      n, impact: at,
      start: Math.max(0, at - PRE_SEC),
      end: total ? Math.min(at + POST_SEC, total) : at + POST_SEC,
      state: "cutting", error: null,
    }]);
    api.flowManualCut(adminPassword, uploadId, at)
      .then(async () => {
        // THE MARK GOES WHEN THE CUT ARRIVES, not before: the list
        // below is the cuts, and a mark that vanished before its cut
        // appeared would be a swing that flickered out of existence.
        await loadCuts();
        if (alive.current) {
          setMarks((m) => m.filter((x) => x.n !== n));
        }
      })
      .catch((e) => {
        if (!alive.current) return;
        setMarks((m) => m.map((x) => (
          x.n === n ? { ...x, state: "failed", error: e.message } : x)));
      });
  }, [adminPassword, uploadId, dur, loadCuts]);

  const retry = useCallback((mark) => {
    setMarks((m) => m.map((x) => (
      x.n === mark.n ? { ...x, state: "cutting", error: null } : x)));
    api.flowManualCut(adminPassword, uploadId, mark.start)
      .then(async () => {
        await loadCuts();
        if (alive.current) setMarks((m) => m.filter((x) => x.n !== mark.n));
      })
      .catch((e) => {
        if (!alive.current) return;
        setMarks((m) => m.map((x) => (
          x.n === mark.n ? { ...x, state: "failed", error: e.message } : x)));
      });
  }, [adminPassword, uploadId, loadCuts]);

  const removeCut = useCallback(async (cut) => {
    setDeleting(cut.id);
    setErr(null);
    try {
      await api.flowDeleteCut(adminPassword, cut.id);
      await loadCuts();
    } catch (e) {
      setErr(`could not remove swing ${(cut.idx ?? 0) + 1}: ${e.message}`);
    } finally {
      if (alive.current) setDeleting(0);
    }
  }, [adminPassword, loadCuts]);

  /* SPACE CUTS, and does not also scroll the page or play/pause the
     video, which is what it would do left alone. Ignored while the
     focus is in a control that has its own use for it. */
  useEffect(() => {
    const onKey = (e) => {
      if (e.code !== "Space" && e.key !== " ") return;
      const t = e.target;
      const tag = (t?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select"
          || tag === "button" || t?.isContentEditable) return;
      e.preventDefault();
      cutHere();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [cutHere]);

  const open = onOpenVideo || (() => {});

  return (
    <div style={{ display: "grid", gap: 12, minHeight: 0,
                  gridTemplateColumns: "minmax(320px, 2fr) minmax(260px, 1fr)",
                  alignItems: "start" }}>
      {/* ── THE TEE ANGLE, AND THE ONE BUTTON ───────────────────── */}
      <div>
        {row === null && !err && (
          <div className="shimmer" style={{ height: 300 }} />
        )}
        {row && !row.tee_url && (
          <div className="tiny muted" style={{ padding: 10 }}>
            This recording has no tee video — there is nothing to cut.
            {" "}Its source was most likely swept off the disk.
          </div>
        )}
        {row?.tee_url && (
          <>
            {/* NO `loop`. The end of the video is the signal that the
                recording has been gone through, and a video that
                quietly restarts destroys it. */}
            <video
              ref={video}
              src={row.tee_url}
              controls
              playsInline
              preload="auto"
              /* AS TALL AS THE DIALOG ALLOWS. The operator is
                 looking for the frame a ball is struck on, in a
                 video of a tee box thirty yards away; a player at
                 half the window height was the single thing making
                 that hard that did not have to be. */
              style={{ width: "100%", borderRadius: 6, background: "#000",
                       display: "block", maxHeight: "82vh" }}
              onLoadedMetadata={(e) => setDur(e.target.duration || 0)}
            />
            {/* ── THE BUTTON, AND NOTHING UNDER IT ────────────────
                There was a paragraph here: what the button does, the
                window it takes, the seconds that window would be at
                the playhead, that the space bar does the same, and
                how much of the recording was left. All true, and all
                of it read once. After that it was four lines of
                standing text under the only control on the screen,
                pushing the video up and re-rendering the dialog
                every time the playhead moved to keep its seconds
                current.

                WHAT IT SAID IS NOT LOST, it is just not printed. The
                window is on each mark the moment one is made --
                "strike at 1:24.3 · 1:20.3 → 1:32.3", in the list
                beside the video, about a press that actually
                happened. The keyboard shortcut is on the button's
                own tooltip, where a shortcut belongs. And "how much
                is left to watch" is the player's scrubber, which is
                six inches above where this was saying it in
                words. */}
            <button type="button" className="btn"
                    style={{ width: "100%", marginTop: 8,
                             padding: "12px 0", fontSize: "1.05rem" }}
                    title={"Stop on the frame the ball is struck and press "
                           + "this — the clip is cut around it the way the "
                           + `listener cuts one, ${PRE_SEC}s before and `
                           + `${POST_SEC}s after. The space bar does the `
                           + "same thing, and the video keeps playing while "
                           + "each cut is made."}
                    onClick={cutHere}>
              ⌖ Mark impact frame
            </button>
          </>
        )}
      </div>

      {/* ── WHAT THIS RECORDING HAS BEEN CUT INTO ───────────────── */}
      <div style={{ display: "grid", gap: 8 }}>
        <div className="card tight">
          <div className="small">
            <b>Cuts</b>{" "}
            <span className="pill small">{cuts?.length ?? "…"}</span>
          </div>
          <div className="tiny muted" style={{ marginTop: 2 }}>
            {row?.duration_sec ? `${fmtClock(row.duration_sec)} long · ` : ""}
            {row?.trigger_zone == null ? "no tee box recorded"
              : zoneName(row.trigger_zone, row.trigger_zone_label)}
          </div>
          {running ? (
            <>
              <div className="tiny" style={{ marginTop: 6 }}>
                <b>Listening for strikes…</b>
                {stage && <span className="muted"> {stage}</span>}
              </div>
              <div className="shimmer" style={{ height: 3, marginTop: 6 }} />
            </>
          ) : (
            <button type="button" className="btn ghost small"
                    style={{ width: "100%", marginTop: 6 }}
                    title={"Run the listener over this recording again. It "
                           + "replaces the cuts it made last time; the ones "
                           + "marked by hand are left alone."}
                    onClick={runPass}>
              ↻ listen again
            </button>
          )}
        </div>

        {err && <div className="card err-text small">{err}</div>}
        {note && <div className="card tight tiny muted">{note}</div>}

        {marks.map((m) => (
          <PendingRow key={`mk-${m.n}`} mark={m} onRetry={retry} />
        ))}

        {cuts !== null && cuts.length === 0 && !running && (
          <div className="tiny muted" style={{ opacity: 0.6,
                                               padding: "4px 2px" }}>
            Nothing cut from this recording yet. Watch the tee angle and
            {" "}press Start clip at each swing, or run the listener again.
          </div>
        )}
        {(cuts || []).map((c) => (
          <CutRow key={c.id} cut={c} onDelete={removeCut}
                  busy={deleting === c.id} onOpen={open} />
        ))}
      </div>
    </div>
  );
}
